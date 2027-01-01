"""Offline end-to-end wrapper tests. The fake reviewer never contacts a provider."""
import csv
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "rev-engine"
loader = importlib.machinery.SourceFileLoader("review_cli", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


REVIEWER = r"""
import json, os, sys, time
from pathlib import Path

if "-v" in sys.argv:
    print("v24.1.0")
    sys.exit(0)
env = os.environ
scenario = env.get("SCENARIO", "")
ids = [item["model"] for item in json.loads(env.get("REV_ENGINE_API_FALLBACKS", "[]"))]
with open(env["CALLS"], "a") as f:
    f.write(json.dumps({"alternatives": ids, "engine": env["RB_CONFIG_ENGINE"],
                        "output": env["RB_OUT"], "has_token": bool(env.get("CLAUDE_CODE_OAUTH_TOKEN"))}) + "\n")
if scenario == "pause":
    deadline = time.monotonic() + 10
    while not Path(env["UNBLOCK"]).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
failed_token = scenario == "retry" and env.get("CLAUDE_CODE_OAUTH_TOKEN")
failed = failed_token or scenario == "failure"
if failed_token:
    print("token expired", env["CLAUDE_CODE_OAUTH_TOKEN"], file=sys.stderr)
    Path(env["RB_OUT"]).with_name("fit.json").write_text('{"belongs": false}')
if scenario == "fallback":
    for item in json.loads(env["REV_ENGINE_API_FALLBACKS"]):
        print(item["api_key"], file=sys.stderr)
    print(env["MODEL_API_KEY"], env["RB_MODEL_BASE_URL"], file=sys.stderr)
findings = [{"title": "test", "severity": "high", "confirmed": True, "file": "file", "start_line": 1}] if failed or scenario == "finding" else []
usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
Path(env["RB_OUT"]).write_text(json.dumps({"findings": findings, "usage": usage}))
if scenario != "missing":
    Path(env["RB_DETAILS_OUT"]).write_text(json.dumps({"findings": findings}))
if scenario != "legacy":
    summary = {"inputTokens": 10 if failed else 90, "cachedTokens": 1 if failed else 81,
               "uncachedTokens": 9, "outputTokens": 4, "reasoningTokens": 3,
               "actualUsd": None if scenario == "failure" else 0.02, "estimatedUsd": 0.03,
               "confirmedFindings": len(findings),
               "coverage": {"completed": 1 if scenario == "incomplete" else 2, "planned": 2}}
    row = {"request": 1, "provider": "https://example.test", "phase": "review", "caller": "reviewer",
           "inputTokens": summary["inputTokens"], "status": "failed" if failed else "ok"}
    Path(env["RB_INFERENCE_OUT"]).write_text(json.dumps({"summary": summary, "attempts": [row]}))
sys.exit(1 if failed else 0)
"""


class WrapperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.engine = self.root / "engine"
        self.repo = self.root / "repo"
        self.calls = self.root / "calls"
        self.config = self.root / "config"
        self.cache = self.root / "cache"
        self.config.mkdir()
        self.env = {
            "PATH": str(self.root) + os.pathsep + os.environ["PATH"], "HOME": str(self.root),
            "REV_ENGINE_HOME": str(self.engine), "REV_ENGINE_CONFIG": str(self.config),
            "REV_ENGINE_CACHE": str(self.cache), "CALLS": str(self.calls), "UNBLOCK": str(self.root / "unblock"),
            "RB_MODEL_BASE_URL": "https://one.example.test/v1/private-path", "MODEL_API_KEY": "model-secret",
            "RB_MODEL_EXTRA_BODY": '{"auth": "extra-secret"}', "REV_ENGINE_SWARM_MODEL": "org/flash",
            "GIT_CONFIG_NOSYSTEM": "1", "REV_ENGINE_PREFLIGHT": "off",
        }
        self.executable("node", REVIEWER)
        for repo in (self.engine, self.repo):
            repo.mkdir()
            self.git(repo, "init", "-q", "-b", "main")
            if repo == self.engine:
                (repo / "src").mkdir()
                (repo / "src/main.ts").write_text("RB_INFERENCE_OUT RB_CONFIG_PROFILE\n")
            (repo / "file").write_text("base")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-qm", "base")
        self.git(self.repo, "checkout", "-qb", "topic")
        (self.repo / "file").write_text("head")
        self.git(self.repo, "commit", "-am", "head")

    def executable(self, name, text):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n" + text)
        path.chmod(0o700)

    def git(self, repo, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
            env=self.env, cwd=repo, text=True,
        ).strip()

    def invoke(self, *args, expect=0, mode=("branch",)):
        result = subprocess.run([str(SCRIPT), *mode, *args], env=self.env, cwd=self.repo,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, expect, result.stderr)
        return result

    def records(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_configuration_and_paths(self):
        self.env.update(RB_STATE_DIR=str(self.root / "states"), RB_SCHEDULER_DIR=str(self.root / "scheduler"),
                        RB_CONFIG_PRICING='{"org/flash":{"input":2,"cached":1,"output":3}}')
        result = self.invoke("--swarm", "--incremental", "--swarm-concurrency", "5", "--cache-aware",
                             "--provider-concurrency", "3", "--swarm-hedge", "off", "--rpm", "20", "--tpm", "50000",
                             "--json", "--cost-report", "--token-report")
        meta = json.loads(result.stdout)["meta"]
        run = Path(meta["run_dir"])
        env = json.loads((run / "run.json").read_text())["env"]
        self.assertEqual(env["RB_CONFIG_PROFILE"], "balanced")
        self.assertEqual(env["RB_CONFIG_SWARM_CONCURRENCY"], "5")
        self.assertEqual(env["RB_CONFIG_PROVIDER_CONCURRENCY"], "3")
        self.assertEqual(env["RB_CONFIG_SWARM_HEDGE"], "off")
        self.assertEqual(env["RB_CONFIG_CACHE_AWARE"], "on")
        self.assertEqual(env["RB_CONFIG_RPM"], "20")
        self.assertEqual(env["RB_CONFIG_TPM"], "50000")
        self.assertEqual(env["RB_CONFIG_PRICING"], "[configured]")
        self.assertEqual(Path(env["RB_STATE_DIR"]).parent, self.root / "states")
        self.assertEqual(env["RB_SCHEDULER_DIR"], self.env["RB_SCHEDULER_DIR"])
        for path in [run, self.root / "states", self.root / "scheduler", self.cache / "active"]:
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        self.assertEqual(json.loads(result.stdout)["usage"]["total_tokens"], 14)

    def test_settings_errors_do_not_run(self):
        for args in (("--swarm", "--rpm", "-1"), ("--swarm", "--swarm-concurrency", "0"),
                     ("--engine", "claude-code", "--profile", "economy"), ("--incremental", "--engine", "api"),
                     ("--swarm", "--state-dir", str(self.repo / "state"), "--incremental")):
            with self.subTest(args=args):
                self.invoke(*args, expect=2)
        insecure = self.root / "shared"
        insecure.mkdir(mode=0o755)
        insecure.chmod(0o755)
        self.invoke("--swarm", "--incremental", "--scheduler-dir", str(insecure), expect=2)
        self.assertFalse(self.calls.exists())

    def test_upstream_compatible_and_feature_detection(self):
        (self.engine / "src/main.ts").write_text("old engine")
        self.invoke("--swarm", "--profile", "balanced", expect=2)
        self.env["SCENARIO"] = "legacy"
        result = self.invoke("--engine", "api", "--token-report", "--cost-report")
        self.assertIn("10 in", result.stdout)
        self.assertIn("unknown actual", result.stdout)
        self.assertEqual(len(self.records()), 1)

    def test_fallback_explicit_exact_model_no_preflight_or_secret_output(self):
        self.env["SCENARIO"] = "fallback"
        self.env["REV_ENGINE_API_FALLBACKS"] = json.dumps([
            {"base_url": "https://one.example.test/v1/private-path", "api_key": "same-secret", "model": "org/flash"},
            {"base_url": "https://two.example.test", "api_key": "other-secret", "model": "flash"},
            {"base_url": "https://three.example.test", "api_key": "alternate-secret", "model": "org/flash"},
        ])
        args = ("--swarm", "--profile", "economy", "--api-fallback", "same-model")
        dry = self.invoke(*args, "--dry-run")
        self.assertIn("1 same-model alternative", dry.stdout)
        self.assertFalse(self.calls.exists())
        result = self.invoke(*args, "--json")
        self.assertEqual(self.records()[0]["alternatives"], ["org/flash"])
        run = Path(json.loads(result.stdout)["meta"]["run_dir"])
        for text in (dry.stdout, result.stderr, result.stdout, (run / "run.json").read_text(),
                     (run / "logs/reviewer.log").read_text(), (run / "out/inference.json").read_text()):
            self.assertNotIn("-secret", text)
            self.assertNotIn("private-path", text)
        self.env.pop("SCENARIO")
        self.invoke("--swarm")
        self.assertEqual(self.records()[1]["alternatives"], [])
        self.env["RB_MODEL_API"] = "responses"
        self.invoke(*args, expect=2)
        self.env["RB_MODEL_API"] = "chat"
        self.env["REV_ENGINE_API_FALLBACKS"] = "[invalid"
        self.invoke(*args, expect=2)

    def test_credential_failure_attempts_are_isolated_and_accounted(self):
        (self.config / "claude-oauth-token").write_text("setup-secret")
        self.env["SCENARIO"] = "retry"
        result = self.invoke("--engine", "claude-code", "--fail-on", "high", "--json", "--token-report")
        output = json.loads(result.stdout)
        self.assertEqual(output["findings"], [])
        self.assertIsNone(output["fit"])
        self.assertNotIn("setup-secret", result.stdout + result.stderr)
        records = self.records()
        self.assertEqual([record["has_token"] for record in records], [True, False])
        self.assertNotEqual(records[0]["output"], records[1]["output"])
        run = Path(output["meta"]["run_dir"])
        report = json.loads((run / "out/inference.json").read_text())
        self.assertEqual(len(report["attempts"]), 2)
        with (run / "out/inference.csv").open() as stream:
            self.assertEqual([r["source"] for r in csv.DictReader(stream)], ["setup-token", "installed-login"])
        self.assertEqual(report["summary"]["cacheHitRate"], 0.82)
        self.assertEqual(report["summary"]["actualUsd"], 0.04)
        self.assertIsNone(report["summary"]["costPerConfirmedFindingUsd"])

    def test_failure_records_usage_without_promoting_output(self):
        for scenario in ("failure", "incomplete", "missing", "legacy"):
            with self.subTest(scenario=scenario):
                self.env["SCENARIO"] = scenario
                result = self.invoke("--swarm", "--profile", "maximum-quality", "--json", expect=1)
                meta = json.loads(result.stdout)["meta"]
                run = Path(meta["run_dir"])
                self.assertTrue((run / "out/inference.csv").is_file())
                self.assertFalse((run / "out/findings.json").exists())
                self.assertEqual(meta["exit"], 1)
                self.assertIsNone(meta["inference"]["confirmedFindings"])
                if scenario == "failure":
                    self.assertIsNone(meta["inference"]["actualUsd"])
                    self.assertEqual(meta["inference"]["inputTokens"], 10)
        self.assertEqual(len(self.records()), 4)

    def test_pr_gate_and_prior(self):
        self.env["SCENARIO"] = "finding"
        head = self.git(self.repo, "rev-parse", "HEAD")
        self.executable("gh", f'print({json.dumps({"baseRefName": "main", "headRefOid": head})!r})\n')
        prior = self.root / "prior.json"
        prior.write_text('{"findings":[]}')
        result = self.invoke("--swarm", "--prior", str(prior), "--incremental", "--json", "--fail-on", "high",
                             mode=("pr", "42"), expect=3)
        meta = json.loads(result.stdout)["meta"]
        self.assertEqual(meta["inference"]["costPerConfirmedFindingUsd"], 0.02)
        self.assertEqual(meta["pr"], 42)
        self.assertEqual(list((self.cache / "worktrees").iterdir()), [])

    def test_concurrent_only_and_forced_full_review(self):
        self.env["SCENARIO"] = "pause"
        command = [str(SCRIPT), "branch", "--swarm", "--incremental", "--json"]
        def wait_for(condition):
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                if condition():
                    return
                time.sleep(0.02)
            self.fail("reviewer synchronization timed out")
        log = self.root / "log"
        with log.open("w") as stream:
            def start(*flags):
                return subprocess.Popen([*command, *flags], env=self.env, cwd=self.repo, text=True,
                                        stderr=stream, stdout=subprocess.PIPE)
            with start() as first:
                wait_for(self.calls.exists)
                with start() as second, start("--full-review", "--set", "full_review=off") as full:
                    try:
                        wait_for(lambda: "waiting for an identical review" in log.read_text() and len(self.records()) == 2)
                    finally:
                        Path(self.env["UNBLOCK"]).touch()
                    outputs = [json.loads(p.communicate(timeout=10)[0])["meta"] for p in (first, second, full)]
        self.assertEqual(outputs[0]["run_dir"], outputs[1]["run_dir"])
        self.assertTrue(outputs[1]["coalesced"])
        self.assertNotEqual(outputs[0]["run_dir"], outputs[2]["run_dir"])
        self.invoke("--swarm", "--incremental")
        self.assertEqual(len(self.records()), 3)
        self.assertEqual(list((self.cache / "active").iterdir()), [])

    def test_invocation_identity(self):
        run = self.root / "run"
        (run / "pr").mkdir(parents=True)
        state = self.root / "state"
        state.mkdir()
        env = {"RB_CONFIG_INCREMENTAL": "on", "RB_CONFIG_ENGINE": "api", "MODEL_API_KEY": "first",
               "RB_STATE_DIR": str(state)}
        def key(**extra):
            return cli.invocation_key(self.engine, run, self.repo, "pr", {**env, **extra})
        initial = key()
        self.assertIsNotNone(initial)
        self.assertNotEqual(initial, key(MODEL_API_KEY="second"))
        self.assertNotEqual(initial, key(RB_CONFIG_PROVIDER_CONCURRENCY="5"))
        self.assertIsNone(key(RB_CONFIG_FULL_REVIEW="on"))
        (run / "pr/prior.json").write_text("[]")
        self.assertNotEqual(initial, key())
        prior = key()
        (state / "coverage.json").write_text("{}")
        self.assertNotEqual(prior, key())
        covered = key()
        (run / "pr/pr.json").write_text('{"body": "additional context"}')
        self.assertNotEqual(covered, key())

    def test_pinned_install_stays_separate_and_refuses_changes(self):
        pin = self.git(self.engine, "rev-parse", "HEAD")
        with patch.multiple(cli, ENGINE_PIN=pin, ENGINE_FORK=self.engine.as_uri(), CACHE_HOME=self.cache), \
                patch.dict(os.environ, self.env, clear=True):
            installed = cli.pinned_engine(install=True)
            self.assertEqual(cli.pinned_engine(), installed)
            self.assertEqual(cli.engine_home(), self.engine)
            (installed / "src/main.ts").write_text("modified")
            with self.assertRaises(cli.Fail):
                cli.pinned_engine(install=True)

    def test_preflight_deepseek_accounting(self):
        response = io.BytesIO(b'{"usage":{"prompt_tokens":20,"prompt_cache_hit_tokens":15,"completion_tokens":1}}')
        response.status = 200
        row = {}
        with patch.object(cli.urllib.request, "urlopen", return_value=response):
            ready, _ = cli.endpoint_ready({"base_url": "https://test.example", "api_key": "test", "model": "m"}, row)
        self.assertTrue(ready)
        self.assertEqual(row["cachedTokens"], 15)
        self.assertEqual(row["uncachedTokens"], 5)
        self.assertEqual(row["outputTokens"], 1)


if __name__ == "__main__":
    unittest.main()
