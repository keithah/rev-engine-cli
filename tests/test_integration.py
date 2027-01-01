"""Exercise the CLI and a real REV_ENGINE_HOME checkout against loopback chat providers."""
import csv
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
from threading import Thread
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin" / "rev-engine"
MODEL = "fixture/flash"
FINDING = {
    "file": "limits.ts", "start_line": 1, "end_line": 1, "severity": "high",
    "kind": "defect", "confidence": 1, "title": "Allows an extra request at the limit",
    "detail": "At count == limit the new comparison passes. The next request exceeds the quota.",
}
OBSERVATIONS = [
    "The updated allowed function compares count to limit.",
    "Equality now passes the quota guard for the next request.",
    "A count above the cap still causes a false return value.",
    "Negative counts are not separately rejected at the boundary.",
    "Both parameters retain their numeric annotations.",
    "The exported function remains callable with two arguments.",
    "Zero capacity and zero requests now satisfy the predicate.",
    "The expression returns a boolean with no stored state.",
    "No mutation increments the counter in the guard itself.",
    "No other callers are present in this single-file repository.",
]


def submission(body, finding):
    tool = body["tools"][-1]["function"]["name"]
    if tool == "submit_review":
        prompt = body["messages"][1]["content"]
        count = int(re.search(r"exactly (\d+) checked entries", prompt)[1])
        arguments = {
            "checked": [f"limits.ts:1 {text}" for text in OBSERVATIONS[:count]],
            "findings": [FINDING] if finding else [],
        }
    else:
        arguments = {"verdicts": [{
            "id": "f1", "verdict": "confirmed",
            "reason": "At limits.ts:1 a count of 1 passes a quota of 1, allowing request 2.",
        }]}
    call = {"id": "call", "type": "function", "function": {"name": tool, "arguments": json.dumps(arguments)}}
    return {"message": {"role": "assistant", "content": None, "tool_calls": [call]}, "finish_reason": "tool_calls"}


@unittest.skipUnless(os.environ.get("REV_ENGINE_HOME"), "set REV_ENGINE_HOME to test an optimized engine")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.requests = []
        self.fail_first = None
        self.primary = self.provider("primary")
        self.alternate = self.provider("alternate")
        # Never inherit a user's endpoints, credentials, git configuration or proxy.
        self.env = {
            "HOME": str(self.root), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
            "REV_ENGINE_HOME": str(Path(os.environ["REV_ENGINE_HOME"]).expanduser().resolve()),
            "RB_MODEL_BASE_URL": self.primary + "/v1", "MODEL_API_KEY": "primary-fixture-key",
            "RB_MODEL_EXTRA_BODY": '{"routing":"primary-only"}',
            "REV_ENGINE_API_FALLBACKS": json.dumps([{
                "base_url": self.alternate + "/v1", "api_key": "alternate-fixture-key", "model": MODEL,
            }]),
            "RB_CONFIG_PRICING": json.dumps({MODEL: {"input": 2, "cached": 1, "output": 3, "allowance": 5000}}),
        }
        self.git("init", "-q", "-b", "main")
        source = self.repo / "limits.ts"
        source.write_text("export const allowed = (count: number, limit: number) => count < limit;\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "topic")
        source.write_text(source.read_text().replace("<", "<="))
        self.git("commit", "-qam", "Allow the next request when below quota")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
                       cwd=self.repo, env=self.env, check=True, capture_output=True)

    def provider(self, name):
        test = self

        class Chat(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fail = not test.requests and test.fail_first
                test.requests.append((name, self.path, self.headers.get("Authorization"), body))
                if fail:
                    payload = {"error": {"message": "primary-fixture-key"}}
                    if fail == 502:
                        payload["usage"] = {"prompt_tokens": 40, "prompt_cache_hit_tokens": 8,
                                            "completion_tokens": 5, "reasoning_tokens": 3, "cost": 0.001}
                else:
                    payload = {
                        "choices": [submission(body, name == "alternate")],
                        "usage": {"prompt_tokens": 100, "prompt_cache_hit_tokens": 90, "prompt_cache_miss_tokens": 10,
                                  "completion_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 4},
                                  "cost": 0.002},
                    }
                self.send_response(fail or 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Chat)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def review(self, *args, expect=0, pinned=False, model=MODEL):
        command = [str(CLI), "--pinned-engine"] if pinned else [str(CLI)]
        result = subprocess.run([
            *command, "branch", "--repo", str(self.repo), "--base", "main", "--swarm", "--model", model,
            "--swarm-concurrency", "5", "--provider-concurrency", "3", "--swarm-hedge", "off",
            "--cache-aware", "--time-budget", "60", "--token-report", "--cost-report", "--json", *args,
        ], cwd=self.root, env=self.env, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, expect, result.stderr[-1800:])
        output = json.loads(result.stdout)
        run = Path(output["meta"]["run_dir"])
        self.assertTrue(run.is_relative_to(self.root))
        for text in [result.stdout, result.stderr, *(p.read_text() for p in run.rglob("*") if p.is_file())]:
            self.assertNotIn("-fixture-key", text)
            self.assertNotIn("primary-only", text)
        self.assertEqual(len(output["meta"]["attempts"]), 1)
        for name, path, auth, body in self.requests:
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(auth, f"Bearer {name}-fixture-key")
            self.assertEqual(body["model"], MODEL)
            self.assertEqual(body.get("routing"), "primary-only" if name == "primary" else None)
        return output, run

    def test_only_failed_request_moves_and_all_usage_counts(self):
        self.fail_first = 502
        transcript = self.root / "review.json"
        self.env["RB_TRANSCRIPT_OUT"] = str(transcript)
        output, run = self.review("--profile", "economy", "--api-fallback", "same-model", "--fail-on", "high",
                                  model=MODEL + "@tests", expect=3)
        self.assertEqual(transcript.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(transcript.read_text())["head"], output["meta"]["head"])
        self.assertEqual(transcript.read_bytes(), (run / "out/transcript.json").read_bytes())
        self.assertEqual(len(output["findings"]), 1)
        self.assertEqual(output["findings"][0]["confirmed"], 3)
        summary = output["meta"]["inference"]
        planned = summary["coverage"]["planned"]
        self.assertEqual(summary["coverage"]["completed"], planned)
        self.assertEqual(len(self.requests), planned + 1)
        self.assertEqual((summary["retries"], summary["hedges"], summary["wasted"]), (1, 0, 1))
        self.assertEqual(summary["inputTokens"], planned * 100 + 40)
        self.assertEqual(summary["uncachedTokens"], planned * 10 + 32)
        self.assertEqual(summary["outputTokens"], planned * 10 + 5)
        self.assertEqual(summary["reasoningTokens"], planned * 4 + 3)
        self.assertEqual(summary["cacheHitRate"], (planned * 90 + 8) / (planned * 100 + 40))
        self.assertAlmostEqual(summary["actualUsd"], planned * 0.002 + 0.001)
        self.assertAlmostEqual(summary["estimatedUsd"], (planned * 140 + 87) / 1_000_000)
        self.assertEqual(summary["costPerConfirmedFindingUsd"], summary["actualUsd"])
        self.assertEqual(output["usage"]["total_tokens"], planned * 110)
        report = json.loads((run / "out/inference.json").read_text())
        rows = report["attempts"]
        self.assertEqual(report["byProvider"][self.alternate]["attempts"], 1)
        self.assertEqual(report["fallback"]["actualUsd"], 0.002)
        self.assertEqual(report["allowances"][0]["used"], planned * 110 + 45)
        failed, = [row for row in rows if row["status"] == "failed"]
        retried, = [row for row in rows if row["fallback"]]
        self.assertEqual((failed["provider"], failed["httpStatus"]), (self.primary, 502))
        self.assertEqual((retried["provider"], retried["request"]), (self.alternate, failed["request"]))
        self.assertEqual(len({r["caller"] for r in rows if r["phase"] == "verifier"}), 3)
        self.assertTrue(any(r["caller"].startswith("global/") for r in rows))
        with (run / "out/inference.csv").open() as stream:
            durations = [int(r["requestLatencyMs"]) for r in csv.DictReader(stream)]
            self.assertEqual(durations, [r["requestLatencyMs"] for r in rows])
            self.assertEqual(len(durations), len(self.requests))

    def test_client_error_leaves_incomplete_review_failed_and_cost_unknown(self):
        self.fail_first = 400
        output, run = self.review("--profile", "economy", "--api-fallback", "same-model", expect=1)
        self.assertTrue(all(name == "primary" for name, *_ in self.requests))
        summary = output["meta"]["inference"]
        self.assertIsNone(summary["actualUsd"])
        self.assertIsNone(summary["inputTokens"])
        self.assertGreater(summary["observed"]["inputTokens"], 0)
        coverage = summary["coverage"]
        self.assertEqual(coverage["completed"], coverage["planned"] - 1)
        self.assertFalse((run / "out/findings.json").exists())
        self.assertTrue((run / "out/inference.json").exists())
        self.assertTrue((Path(output["meta"]["attempts"][0]["output"]) / "swarm.json").exists())

    def test_full_review_preserves_balanced_second_looks(self):
        output, run = self.review("--incremental", "--full-review")
        self.assertEqual(output["findings"], [])
        trace = json.loads((run / "out/swarm.json").read_text())
        self.assertEqual(trace["settings"]["profile"], "balanced")
        self.assertEqual(trace["settings"]["concurrency"], 5)
        self.assertFalse(trace["settings"]["hedge"])
        self.assertTrue(all(a["completion"] == "completed_clean" for a in trace["agents"]))
        report = json.loads((run / "out/inference.json").read_text())
        calls = report["attempts"]
        planned = report["summary"]["coverage"]["planned"]
        self.assertEqual(len(calls), 4 * planned)
        self.assertEqual(sum(r["phase"] == "second look" for r in calls), 3 * planned)

    def test_install_exact_pin_from_local_checkout(self):
        cli = runpy.run_path(str(CLI))
        home = Path(self.env["REV_ENGINE_HOME"])
        pin = cli["ENGINE_PIN"]
        # Exercise the installer unchanged. Only file transport is permitted,
        # including when git is configured to fetch missing objects on demand.
        local = {
            **self.env, "GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{home.as_uri()}.insteadOf", "GIT_CONFIG_VALUE_0": cli["ENGINE_FORK"],
        }
        if subprocess.run(["git", "cat-file", "-e", f"{pin}^{{commit}}"], cwd=home, env=local,
                          capture_output=True).returncode:
            self.skipTest("development checkout does not include the pinned commit")
        path = subprocess.check_output([str(CLI), "install-engine"], cwd=self.root, env=local,
                                       text=True, timeout=30).strip()
        self.assertEqual(Path(path), self.root / ".cache" / "rev-engine" / "engines" / pin)
        self.env["REV_ENGINE_HOME"] = str(self.root / "unavailable")
        output, run = self.review("--profile", "economy", "--incremental", pinned=True)
        coverage = output["meta"]["inference"]["coverage"]
        self.assertTrue(json.loads((run / "out/swarm.json").read_text())["incremental"]["saved"])
        self.assertEqual(json.loads((run / "run.json").read_text())["env"]["RB_CONFIG_INCREMENTAL"], "on")
        _, repeat = self.review("--profile", "economy", "--incremental", pinned=True)
        trace = json.loads((repeat / "out/swarm.json").read_text())
        self.assertEqual(trace["coverage"], coverage)
        self.assertGreater(trace["incremental"]["reused"], 0)
        self.assertTrue(any(call["caller"].startswith("global/") for call in trace["calls"]))
        _, full = self.review("--profile", "economy", "--incremental", "--full-review", pinned=True)
        forced = json.loads((full / "out/swarm.json").read_text())
        self.assertEqual(len(forced["calls"]), coverage["planned"])


if __name__ == "__main__":
    unittest.main()
