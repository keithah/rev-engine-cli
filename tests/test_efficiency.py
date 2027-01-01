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
from contextlib import redirect_stderr, redirect_stdout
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
if scenario.startswith("exhausted-"):
    scenario = "exhausted" if env["RB_CONFIG_ENGINE"] == "claude-code" else scenario.removeprefix("exhausted-")
ids = [item["model"] for item in json.loads(env.get("REV_ENGINE_API_FALLBACKS", "[]"))]
api_fields = ("REV_ENGINE_API_FALLBACKS", "MODEL_API_KEY", "RB_MODEL_BASE_URL",
              "RB_MODEL_EXTRA_BODY", "OPENROUTER_API_KEY", "CUSTOM_ACCESS",
              "RB_API_KEY", "RB_MODEL_ALIAS", "RB_CONFIG_EFFORT")
fallback_fields = ("RB_CONFIG_FALLBACK", "FALLBACK_API_KEY", "LEGACY_ACCESS")
with open(env["CALLS"], "a") as f:
    f.write(json.dumps({"alternatives": ids, "engine": env["RB_CONFIG_ENGINE"],
                        "model": env["RB_CONFIG_MODEL"], "verifier": env.get("RB_CONFIG_VERIFIER"),
                        "profile": env.get("RB_CONFIG_PROFILE"), "swarm": env.get("RB_CONFIG_SWARM"),
                        "api_fields": sorted(key for key in api_fields if key in env),
                        "fallback_fields": sorted(k for k in env if k in fallback_fields or k.startswith("RB_FALLBACK_")),
                        "selected_primary": env.get("MODEL_API_KEY") == "model-secret",
                        "output": env["RB_OUT"], "has_token": bool(env.get("CLAUDE_CODE_OAUTH_TOKEN"))}) + "\n")
if scenario == "pause":
    deadline = time.monotonic() + 10
    while not Path(env["UNBLOCK"]).exists() and time.monotonic() < deadline:
        time.sleep(0.02)
failed_token = scenario == "retry" and env.get("CLAUDE_CODE_OAUTH_TOKEN")
failed = failed_token or scenario in ("failure", "exhausted")
if env.get("RB_TRANSCRIPT_OUT") and scenario != "missing-transcript":
    transcript = Path(env["RB_TRANSCRIPT_OUT"])
    if scenario == "linked-transcript":
        transcript.symlink_to(env["CALLS"])
    else:
        transcript.write_text(json.dumps({"attempt": "failed" if failed else "successful"}))
if scenario == "exhausted":
    print("out of usage credits", file=sys.stderr)
if failed_token:
    print("token expired", env["CLAUDE_CODE_OAUTH_TOKEN"], file=sys.stderr)
    Path(env["RB_OUT"]).with_name("fit.json").write_text('{"belongs": false}')
if scenario == "fallback":
    for item in json.loads(env["REV_ENGINE_API_FALLBACKS"]):
        print(item["api_key"], file=sys.stderr)
    print(env["MODEL_API_KEY"], env["RB_MODEL_BASE_URL"], env.get("RB_MODEL_EXTRA_BODY"), file=sys.stderr)
findings = [{"title": "test", "severity": "high", "confirmed": True, "file": "file", "start_line": 1}] if failed or scenario == "finding" else []
usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
if scenario == "legacy" and "LEGACY_HITS" in env:
    usage["cached_tokens"] = int(env["LEGACY_HITS"])
Path(env["RB_OUT"]).write_text(json.dumps({"findings": findings, "usage": usage}))
if scenario != "missing":
    Path(env["RB_DETAILS_OUT"]).write_text(json.dumps({"findings": findings}))
if scenario == "malformed":
    Path(env["RB_DETAILS_OUT"]).write_text('{"findings":')
if scenario != "legacy":
    summary = {"inputTokens": 10 if failed else 90, "cachedTokens": 1 if failed else 81,
               "uncachedTokens": 9, "outputTokens": 4, "reasoningTokens": 3,
               "actualUsd": None if scenario == "failure" else 0.02, "estimatedUsd": 0.03,
               "confirmedFindings": len(findings),
               "coverage": {"completed": 1 if scenario == "incomplete" else 2, "planned": 2}}
    row = {"request": 1, "provider": "https://example.test", "phase": "review", "caller": "reviewer",
           "inputTokens": summary["inputTokens"], "status": "failed" if failed else "ok"}
    attempts = [None] if scenario == "bad-report" else [row]
    if scenario == "no-calls":
        attempts = []
        summary = {"coverage": {"completed": 2, "planned": 2}}
    Path(env["RB_INFERENCE_OUT"]).write_text(json.dumps({"summary": summary, "attempts": attempts}))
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

    def test_full_review_overrides_configured_reuse_before_validation(self):
        (self.config / "env").write_text("RB_CONFIG_INCREMENTAL=on\nRB_CONFIG_SWARM=on\n")
        for args, reuse in [((), "on"), (("--full-review",), "off")]:
            with self.subTest(args=args):
                meta = json.loads(self.invoke("--engine", "api", "--json", *args).stdout)["meta"]
                env = json.loads((Path(meta["run_dir"]) / "run.json").read_text())["env"]
                self.assertEqual(env["RB_CONFIG_SWARM"], "on")
                self.assertEqual(env["RB_CONFIG_INCREMENTAL"], reuse)
                self.assertEqual(env["RB_CONFIG_PROFILE"], "balanced")
        self.env["RB_CONFIG_SWARM"] = "off"
        self.invoke("--engine", "api", expect=2)
        self.invoke("--engine", "api", "--full-review")
        self.invoke("--engine", "api", "--swarm", "--incremental", "--full-review")
        self.assertEqual(self.records()[-1]["profile"], "balanced")

    def test_upstream_compatible_and_feature_detection(self):
        (self.engine / "src/main.ts").write_text("old engine")
        self.invoke("--swarm", "--profile", "balanced", expect=2)
        self.invoke("--engine", "claude-code", "--swarm-fallback-profile", "balanced", expect=2)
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

    def test_fallback_matches_the_model_before_the_final_focus(self):
        args = ("--engine", "api", "--api-fallback", "same-model", "--model")
        for model in ("org/flash", "org/flash@v2"):
            with self.subTest(model=model):
                seat = f"  {model}@tests  "
                alternate = {"base_url": "https://two.example.test", "api_key": "alternate-secret", "model": model}
                self.env["REV_ENGINE_API_FALLBACKS"] = json.dumps([alternate])
                self.invoke(*args, seat)
                self.assertEqual(self.records()[-1]["model"], seat)
                self.assertEqual(self.records()[-1]["alternatives"], [model])
                self.invoke(*args, "org/other@tests", expect=2)
                self.invoke(*args, f"{model}@tests,org/other@maintainability", expect=2)
        self.assertEqual(len(self.records()), 2)

    def test_only_successful_attempt_replaces_configured_transcript(self):
        (self.config / "claude-oauth-token").write_text("setup-secret")
        (self.config / "env").write_text("RB_TRANSCRIPT_OUT=review.json\n")
        target = self.engine / "review.json"
        target.write_text("previous review")
        target.chmod(0o644)
        self.env["SCENARIO"] = "retry"
        output = json.loads(self.invoke("--engine", "claude-code", "--json").stdout)
        first, second = [Path(row["output"]) / "transcript.json" for row in output["meta"]["attempts"]]
        self.assertEqual(json.loads(first.read_text()), {"attempt": "failed"})
        self.assertEqual(json.loads(target.read_text()), {"attempt": "successful"})
        self.assertEqual(target.read_bytes(), second.read_bytes())
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.repo / target.name).exists())

    def test_transcript_requires_success_and_valid_coverage(self):
        target = self.root / "review.json"
        self.env["RB_TRANSCRIPT_OUT"] = str(target)
        for scenario in ("failure", "legacy", "incomplete", "bad-report", "malformed"):
            with self.subTest(scenario=scenario):
                self.env["SCENARIO"] = scenario
                output = json.loads(self.invoke("--swarm", "--profile", "economy", "--json", expect=1).stdout)
                run = Path(output["meta"]["run_dir"])
                self.assertTrue((Path(output["meta"]["attempts"][0]["output"]) / "transcript.json").is_file())
                self.assertFalse((run / "out/transcript.json").exists())
                self.assertFalse(target.exists())

    def test_transcript_publication_error_keeps_prior_file_and_attempt_usage(self):
        target = self.root / "review.json"
        target.write_text("previous review")
        for scenario in ("missing-transcript", "linked-transcript"):
            with self.subTest(scenario=scenario):
                self.env.update(SCENARIO=scenario, RB_TRANSCRIPT_OUT=str(target))
                result = self.invoke("--swarm", "--profile", "economy", "--json", expect=1)
                self.assertIn("RB_TRANSCRIPT_OUT", result.stderr)
                self.assertEqual(target.read_text(), "previous review")
                meta = json.loads(result.stdout)["meta"]
                self.assertEqual(meta["inference"]["inputTokens"], 90)
                self.assertFalse((Path(meta["run_dir"]) / "out/findings.json").exists())

    def test_transcript_rejects_symlinks_and_incremental_tree_writes(self):
        original = self.root / "original"
        original.write_text("unrelated")
        link = self.root / "link"
        link.symlink_to(original)
        alias = self.root / "alias"
        alias.symlink_to(self.repo)
        for dst in (link, self.repo / "file", alias / "review.json"):
            with self.subTest(destination=dst):
                self.env["RB_TRANSCRIPT_OUT"] = str(dst)
                result = self.invoke("--swarm", "--incremental", expect=2)
                self.assertIn("RB_TRANSCRIPT_OUT", result.stderr)
        self.assertEqual(original.read_text(), "unrelated")
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        self.assertFalse(self.calls.exists())

    def test_transcript_cannot_replace_run_outputs_or_write_to_either_pr_tree(self):
        run = self.root / "run"
        (run / "out").mkdir(parents=True)
        worktree = self.root / "worktree"
        worktree.mkdir()
        env = {"RB_REPO": str(worktree), "RB_CONFIG_INCREMENTAL": "on"}
        for path in (run / "out/inference.csv", worktree / "review.json", self.repo / "review.json"):
            with self.subTest(path=path), self.assertRaisesRegex(cli.Fail, "RB_TRANSCRIPT_OUT"):
                cli.transcript_destination(self.engine, {**env, "RB_TRANSCRIPT_OUT": str(path)}, run, self.repo)

    def test_pinned_transcript_must_resolve_outside_the_checkout_before_review(self):
        pin = self.git(self.engine, "rev-parse", "HEAD")
        with patch.multiple(cli, ENGINE_PIN=pin, ENGINE_FORK=self.engine.as_uri(), CACHE_HOME=self.cache,
                            CONFIG_HOME=self.config, HERMES_HOME=self.root / ".hermes", _NODE_BIN=None), \
                patch.dict(os.environ, self.env, clear=True):
            installed = cli.pinned_engine(install=True)
            alias = self.root / "alias"
            alias.symlink_to(installed)
            args = ["--pinned-engine", "branch", "--repo", str(self.repo), "--engine", "api"]
            for dst in ("review.json", installed / "file", alias / "src/review.json"):
                with self.subTest(destination=dst), redirect_stderr(io.StringIO()) as errors:
                    os.environ["RB_TRANSCRIPT_OUT"] = str(dst)
                    self.assertEqual(cli.main(args), 2)
                    self.assertIn("RB_TRANSCRIPT_OUT", errors.getvalue())
                    self.assertFalse(self.calls.exists())
            target = self.root / "review.json"
            os.environ["RB_TRANSCRIPT_OUT"] = str(target)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(args), 0)
            self.assertEqual(json.loads(target.read_text()), {"attempt": "successful"})
            self.assertEqual(cli.pinned_engine(), installed)

    def test_zero_calls_do_not_hide_usage_but_unknown_calls_do(self):
        (self.root / "out").mkdir()
        login = self.root / "login"
        review = self.root / "review"
        login.mkdir()
        review.mkdir()
        usage = {"inputTokens": 100, "cachedTokens": 90, "actualUsd": 0.10, "confirmedFindings": 1}
        (review / "inference.json").write_text(json.dumps({"summary": usage, "attempts": [usage]}))
        for rows in ([], [{}], None):
            with self.subTest(rows=rows):
                path = login / "inference.json"
                if rows is None:
                    path.unlink()
                else:
                    path.write_text(json.dumps({"summary": {"inputTokens": None, "actualUsd": None}, "attempts": rows}))
                meta = {"requested": {"model": "m"}, "exit": 0, "seconds": 1, "attempts": [
                    {"source": "login", "exit": 1, "seconds": 1, "output": str(login)},
                    {"source": "swarm", "exit": 0, "seconds": 1, "output": str(review)},
                ]}
                summary = cli.write_report(self.root, meta, [])
                self.assertEqual(len(meta["attempts"]), 2)
                self.assertIsNone(meta["attempts"][0]["usage"]["inputTokens"])
                self.assertEqual(summary["inputTokens"], 100 if rows == [] else None)
                self.assertEqual(summary["cacheHitRate"], 0.9 if rows == [] else None)
                self.assertEqual(summary["actualUsd"], 0.10 if rows == [] else None)
                self.assertEqual(summary["costPerConfirmedFindingUsd"], 0.10 if rows == [] else None)
                self.assertEqual(summary["missingReports"], int(rows is None))

    def claude_and_swarm(self):
        self.executable("claude", "raise SystemExit(1)")
        (self.config / "claude-oauth-token").write_text("setup-secret")
        self.env.update(
            OPENROUTER_API_KEY="unused-secret", CUSTOM_ACCESS="alternate-secret",
            REV_ENGINE_API_FALLBACKS=json.dumps([
                {"base_url": "https://two.example.test", "api_key": "wrong-secret", "model": "flash"},
                {"base_url": "https://three.example.test", "api_key": "alternate-secret", "model": "org/flash"},
            ]),
        )

    def test_profiled_swarm_follows_both_credentials_and_owns_failover(self):
        self.claude_and_swarm()
        self.env["SCENARIO"] = "exhausted-fallback"
        args = ("--swarm-fallback-profile", "economy", "--api-fallback", "same-model")
        dry = self.invoke(*args, "--dry-run")
        self.assertIn("one economy swarm on org/flash", dry.stdout)
        self.assertIn("1 same-model alternative", dry.stdout)
        self.assertFalse(self.calls.exists())
        result = self.invoke(*args, "--fail-on", "high", "--json")
        calls = self.records()
        self.assertEqual([row["engine"] for row in calls], ["claude-code", "claude-code", "api"])
        self.assertEqual([row["has_token"] for row in calls], [True, False, False])
        for row in calls[:2]:
            self.assertEqual(row["api_fields"], [])
            self.assertEqual(row["model"], "opus")
            self.assertIsNone(row["profile"])
            self.assertIsNone(row["swarm"])
        swarm = calls[2]
        self.assertTrue(swarm["selected_primary"])
        self.assertEqual((swarm["profile"], swarm["swarm"]), ("economy", "on"))
        self.assertEqual((swarm["model"], swarm["verifier"]), ("org/flash", "org/flash"))
        self.assertEqual(swarm["alternatives"], ["org/flash"])
        self.assertNotIn("OPENROUTER_API_KEY", swarm["api_fields"])
        self.assertNotIn("CUSTOM_ACCESS", swarm["api_fields"])
        meta = json.loads(result.stdout)["meta"]
        self.assertEqual(meta["swarm_fallback"]["attempts"], 1)
        self.assertEqual(meta["swarm_fallback"]["profile"], "economy")
        self.assertEqual(meta["engine"], "api-swarm")
        self.assertEqual(meta["inference"]["inputTokens"], 110)
        self.assertEqual(meta["inference"]["preflights"], 0)
        self.assertAlmostEqual(meta["inference"]["actualUsd"], 0.06)
        run = Path(meta["run_dir"])
        with (run / "out/inference.csv").open() as stream:
            self.assertEqual([r["source"] for r in csv.DictReader(stream)], ["setup-token", "installed-login", "swarm"])
        for text in [dry.stdout, result.stdout, result.stderr, *(p.read_text() for p in run.rglob("*") if p.is_file())]:
            self.assertNotIn("-secret", text)
            self.assertNotIn("private-path", text)

    def test_swarm_strips_private_and_exported_key_aliases(self):
        self.claude_and_swarm()
        self.env.update(SCENARIO="exhausted-fallback", RB_CONFIG_EFFORT="alternate-secret")
        (self.config / "env").write_text(
            f"RB_MODEL_BASE_URL={self.env.pop('RB_MODEL_BASE_URL')}\n"
            f"MODEL_API_KEY={self.env.pop('MODEL_API_KEY')}\n"
            "RB_API_KEY=model-secret\nRB_MODEL_ALIAS=alternate-secret\n"
        )
        result = self.invoke("--swarm-fallback-profile", "economy", "--api-fallback", "same-model", "--json")
        first, second, swarm = self.records()
        self.assertEqual(first["api_fields"], [])
        self.assertEqual(second["api_fields"], [])
        self.assertEqual(swarm["api_fields"], ["MODEL_API_KEY", "RB_MODEL_BASE_URL",
                                               "RB_MODEL_EXTRA_BODY", "REV_ENGINE_API_FALLBACKS"])
        self.assertTrue(swarm["selected_primary"])
        run = Path(json.loads(result.stdout)["meta"]["run_dir"])
        self.assertNotIn("-secret", (run / "run.json").read_text())

    def test_profile_rejects_active_engine_fallback_before_any_calls(self):
        self.claude_and_swarm()
        self.executable("gh", "raise SystemExit('unexpected PR lookup')")
        args = ("--login-only", "--swarm-fallback-profile", "economy")
        (self.config / "env").write_text("RB_CONFIG_FALLBACK=private-model\n")
        for shell, extra, mode in [
            (None, (), ("branch",)),
            (" exported-model ", (), ("pr", "1")),
            ("off", ("--set", "fallback=other-model"), ("branch",)),
        ]:
            with self.subTest(shell=shell, extra=extra):
                if shell is not None:
                    self.env["RB_CONFIG_FALLBACK"] = shell
                result = self.invoke(*args, *extra, mode=mode, expect=2)
                self.assertIn("RB_CONFIG_FALLBACK", result.stderr)
                self.assertIn("--swarm-fallback-profile", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_profile_strips_disabled_fallback_credentials_and_keeps_legacy_behavior(self):
        self.claude_and_swarm()
        (self.config / "env").write_text(
            "RB_CONFIG_FALLBACK=private-model\nFALLBACK_API_KEY=legacy-secret\n"
            "RB_FALLBACK_BASE_URL=https://legacy.example.test\n"
        )
        self.env.update(LEGACY_ACCESS="legacy-secret", RB_FALLBACK_EXTRA_BODY='{"auth":"extra-secret"}')
        self.invoke("--login-only")
        self.assertEqual(self.records()[0]["fallback_fields"], [
            "FALLBACK_API_KEY", "LEGACY_ACCESS", "RB_CONFIG_FALLBACK", "RB_FALLBACK_BASE_URL", "RB_FALLBACK_EXTRA_BODY",
        ])
        self.env["SCENARIO"] = "exhausted-fallback"
        args = ("--login-only", "--swarm-fallback-profile", "economy", "--api-fallback", "same-model")
        self.invoke(*args, "--set", "fallback=off")
        self.env["RB_CONFIG_FALLBACK"] = " off "
        self.invoke(*args)
        attempts = self.records()[1:]
        self.assertEqual([row["engine"] for row in attempts], ["claude-code", "api"] * 2)
        for row in attempts:
            self.assertEqual(row["fallback_fields"], [])

    def test_profile_never_restarts_a_failed_or_incomplete_swarm(self):
        self.claude_and_swarm()
        scenarios = ("failure", "malformed", "bad-report", "incomplete", "legacy")
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                self.env["SCENARIO"] = "exhausted-" + scenario
                result = self.invoke("--login-only", "--swarm-fallback-profile", "maximum-quality",
                                     "--swarm-model", "org/selected", "--json", expect=1)
                meta = json.loads(result.stdout)["meta"]
                self.assertEqual([a["source"] for a in meta["attempts"]], ["installed-login", "swarm"])
                self.assertEqual(meta["attempts"][-1]["model"], "org/selected")
                self.assertEqual(meta["swarm_fallback"]["status"], "failed")
                self.assertEqual(self.records()[-2]["api_fields"], [])
                self.assertEqual(self.records()[-1]["alternatives"], [])
                run = Path(meta["run_dir"])
                self.assertFalse((run / "out/findings.json").exists())
                self.assertEqual(len(json.loads((run / "out/inference.json").read_text())["attempts"]), 2)
                self.assertIsNone(meta["inference"]["confirmedFindings"])
        self.assertEqual(len(self.records()), 2 * len(scenarios))

    def test_preflight_and_whole_swarm_retries_are_legacy_only(self):
        self.claude_and_swarm()
        self.env.update(SCENARIO="exhausted-failure", REV_ENGINE_PREFLIGHT="on")
        with patch.multiple(cli, CONFIG_HOME=self.config, CACHE_HOME=self.cache, HERMES_HOME=self.root / ".hermes",
                            SETUP_TOKEN_FILE=self.config / "claude-oauth-token", _NODE_BIN=None), \
                patch.dict(os.environ, self.env, clear=True), \
                patch.object(cli, "endpoint_ready", return_value=(True, "")) as preflight, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            args = ["branch", "--repo", str(self.repo), "--setup-token"]
            self.assertEqual(cli.main([*args, "--swarm-fallback-profile", "balanced"]), 1)
            preflight.assert_not_called()
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(preflight.call_count, 2)
        self.assertEqual([row["profile"] for row in self.records()], [None, "balanced", None, None, None])

    def test_profile_cannot_replace_claude_or_override_disabled_fallback(self):
        self.claude_and_swarm()
        args = ("--swarm-fallback-profile", "balanced")
        for extra in (("--swarm-fallback", "off"), ("--engine", "api"), ("--swarm",), ("--profile", "economy"),
                      ("--api-fallback", "same-model", "--swarm-model", "org/other")):
            with self.subTest(extra=extra):
                self.invoke(*args, *extra, expect=2)
        self.invoke("--engine", "claude-code", "--api-fallback", "same-model", expect=2)
        self.assertFalse(self.calls.exists())
        self.invoke(*args)
        self.env["SCENARIO"] = "failure"
        self.invoke(*args, expect=1)
        self.assertEqual([row["engine"] for row in self.records()], ["claude-code", "claude-code"])

    def test_failure_records_usage_without_promoting_output(self):
        for scenario in ("failure", "incomplete", "missing", "legacy", "no-calls"):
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
                if scenario == "no-calls":
                    self.assertEqual(json.loads((run / "out/inference.json").read_text())["attempts"], [])
        self.assertEqual(len(self.records()), 5)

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
        self.assertRegex(cli.ENGINE_PIN, r"^[a-f0-9]{40}$")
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

    def test_failed_preflight_preserves_only_valid_usage(self):
        endpoint = {"base_url": "https://test.example", "api_key": "test", "model": "m"}
        for usage, expected in [
            ({"prompt_tokens": 20, "prompt_cache_hit_tokens": 0, "completion_tokens": 1, "cost": 0.01},
             (20, 0, 20, 1, 0.01)),
            ({"prompt_tokens": "secret", "prompt_cache_hit_tokens": True, "completion_tokens": -1,
              "cost": "secret", "prompt_cache_miss_tokens": 1.5}, (None,) * 5),
        ]:
            with self.subTest(usage=usage):
                stream = io.BytesIO(json.dumps({"error": "secret", "usage": usage}).encode())
                error = cli.urllib.error.HTTPError(endpoint["base_url"], 502, "secret", {}, stream)
                row = {}
                with patch.object(cli.urllib.request, "urlopen", side_effect=error):
                    self.assertEqual(cli.endpoint_ready(endpoint, row), (False, "HTTP 502"))
                self.assertEqual((row["httpStatus"], row["status"]), (502, "failed"))
                self.assertNotIn("secret", json.dumps(row))
                self.assertEqual(tuple(row.get(k) for k in ("inputTokens", "cachedTokens", "uncachedTokens",
                                                            "outputTokens", "actualUsd")), expected)
                self.assertTrue(stream.closed)

    def test_legacy_zero_cache_is_unknown_but_derived_zero_misses_are_known(self):
        for hits, expected in [(0, (None, None)), (10, (10, 0))]:
            with self.subTest(hits=hits):
                self.env.update(SCENARIO="legacy", LEGACY_HITS=str(hits))
                usage = json.loads(self.invoke("--engine", "api", "--json").stdout)["meta"]["inference"]
                self.assertEqual((usage["cachedTokens"], usage["uncachedTokens"]), expected)

    def test_original_engine_cost_field(self):
        self.assertEqual(cli.legacy_usage({"cost_usd": 0.02})["actualUsd"], 0.02)


if __name__ == "__main__":
    unittest.main()
