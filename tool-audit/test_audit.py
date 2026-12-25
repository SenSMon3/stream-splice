import io
import itertools
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from random import Random

ROOT = Path(__file__).resolve().parent
LIB = ROOT / ".agents/skills/audit-tool-runs/scripts"
sys.path.insert(0, str(LIB))
from audit import audit, timing  # noqa: E402


def row(event, ms, attempt=1, **kw):
    return {"run": "session", "tool": "render", "call": "cover",
            "attempt": attempt, "ms": ms, "event": event, **kw}


def check(events, **kwargs):
    return audit(io.StringIO("\n".join(json.dumps(item) for item in events)), **kwargs)


def first(events):
    return check(events)["runs"][0]


class EventAudit(unittest.TestCase):
    def test_demo(self):
        with (ROOT / "examples/retry.jsonl").open(encoding="utf8") as lines:
            result = audit(lines)
        r = result["runs"][0]
        self.assertEqual(result["duplicate_events"], 1)
        self.assertEqual(result["events"], 8)
        self.assertEqual((r["duration_sum_ms"], r["busy_ms"], r["peak"], r["untimed"]), (1320, 690, 3, 1))
        issues = {i["kind"]: i["lines"] for c in r["calls"] for i in c["issues"]}
        self.assertEqual(issues, {"no_result": [9], "multiple_successes": [6, 8],
                                  "overlap": [1, 4, 6, 8], "result_after_timeout": [3, 8]})

    def test_every_event_order(self):
        events = [row("start", 0), row("timeout", 1), row("start", 2, 2),
                  row("ok", 3, 2), row("ok", 5)]
        for order in itertools.permutations(events):
            data = check(order)
            self.assertEqual(data["issues"], {"overlap": 1, "result_after_timeout": 1, "multiple_successes": 1})
            r = data["runs"][0]
            self.assertEqual((r["busy_ms"], r["duration_sum_ms"]), (5, 6))

    def test_sweep_matches_naive_clock(self):
        rng = Random(53)
        for _ in range(350):
            spans = [tuple(sorted([rng.randrange(32), rng.randrange(32)])) for _ in range(rng.randrange(15))]
            data = timing(spans)
            per_ms = [sum(start <= i < stop for start, stop in spans) for i in range(32)]
            self.assertEqual(data["busy_ms"], sum(x > 0 for x in per_ms))
            self.assertEqual(data["duration_sum_ms"], sum(per_ms))
            self.assertEqual(data["peak"], max(per_ms))

    def test_end_and_retry_at_the_same_time(self):
        log = [row("start", 0), row("error", 40), row("start", 40, 2), row("ok", 81, 2)]
        self.assertEqual(check(log)["issues"], {})
        self.assertEqual(first(log)["peak"], 1)

    def test_zero_length_inside_long_call(self):
        log = [row("start", 0), row("error", 10), row("start", 5, 2), row("cancelled", 5, 2)]
        self.assertEqual(check(log)["issues"], {})
        self.assertEqual(first(log)["peak"], 1)

    def test_enclosing_attempt_is_not_lost(self):
        log = [row("start", 0), row("error", 90), row("start", 10, 2), row("error", 20, 2),
               row("start", 40, 3), row("ok", 70, 3)]
        self.assertEqual(check(log)["issues"], {"overlap": 2})

    def test_untimed(self):
        s = first([row("start", 8), row("timeout", 10)])
        self.assertEqual((s["busy_ms"], s["peak"], s["untimed"]), (0, 0, 1))
        self.assertEqual(s["calls"][0]["issues"][0]["kind"], "no_result")

    def test_malformed_sequences(self):
        for events, kind in (
            ([row("ok", 5)], "missing_start"),
            ([row("ok", 0), row("start", 1)], "backwards_clock"),
            ([row("start", 1), row("ok", 2), row("ok", 3)], "extra_result"),
            ([row("start", 0), row("start", 2), row("ok", 4)], "extra_start"),
        ):
            with self.subTest(kind=kind):
                self.assertEqual(check(events)["issues"], {kind: 1})
                self.assertEqual(first(events)["untimed"], 1)

    def test_colliding_event_ids(self):
        log = [row("start", 1, event_id="e"), row("ok", 2, event_id="e")]
        with self.assertRaisesRegex(ValueError, "line 2"):
            check(log)

    def test_colliding_agent_and_run_ids(self):
        seq = [row(kind, ms, run=r, agent=a, event_id=kind)
               for r in ["one", "two"] for a in ["a", "b"] for kind, ms in [("start", 0), ("ok", 20)]]
        data = check(seq)
        self.assertEqual(data["issues"], {})
        self.assertEqual(len(data["runs"]), 2)
        self.assertEqual([r["peak"] for r in data["runs"]], [2, 2])

    def test_holds_back_input_payloads(self):
        log = [row("start", 3, args="private-data"), row("ok", 11, output="private-result")]
        self.assertNotIn("private", json.dumps(check(log)))
        value = json.dumps(check(log, private=True))
        for label in ["render", "cover", "session", "default", "private"]:
            self.assertNotIn(label, value)

    def test_tool_changed(self):
        log = [row("start", 0), row("error", 1), row("start", 2, 2, tool="x"), row("ok", 4, 2, tool="x")]
        self.assertEqual(check(log)["issues"], {"tool_changed": 1})

    def test_late_timeout(self):
        log = [row("start", 0), row("ok", 1), row("timeout", 2)]
        self.assertEqual(check(log)["issues"], {"timeout_out_of_range": 1})

    def test_input_contract(self):
        for bad in [row("ok", True), row("unknown", 2), row("ok", 1, 0), row("ok", 2, True),
                    row("ok", -1), row("ok", 5, call=""), None, []]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check([bad])
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            audit(['{"ms":3,"ms":4}'])
        with self.assertRaisesRegex(ValueError, "empty"):
            audit([])

    def test_exit_status(self):
        with tempfile.TemporaryDirectory() as folder:
            for file, code in [("clean.jsonl", 0), ("retry.jsonl", 1), ("absent.jsonl", 2)]:
                p = subprocess.run([sys.executable, LIB / "audit.py", ROOT / "examples" / file, "--json"],
                                   cwd=folder, capture_output=True)
                self.assertEqual(p.returncode, code)
                if code < 2:
                    self.assertEqual(bool(json.loads(p.stdout)["issues"]), code == 1)
            self.assertFalse(list(Path(folder).iterdir()))


if __name__ == "__main__":
    unittest.main()
