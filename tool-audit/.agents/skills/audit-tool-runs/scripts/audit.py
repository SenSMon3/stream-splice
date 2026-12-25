"""Inspect recorded attempts. Never call tools or open files named inside a log."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
import argparse
import json
from pathlib import Path
import sys


END = {"ok", "error", "cancelled"}
KINDS = END | {"start", "timeout"}


def unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError("duplicate JSON key")
        obj[k] = v
    return obj


def identifier(s):
    if (
        not isinstance(s, str) or not s or not s.isprintable()
        or len(s) > 160 or s != s.strip()
    ):
        raise ValueError("invalid identifier")
    return s


@dataclass(frozen=True)
class Event:
    line: int
    run: str
    agent: str
    call: str
    tool: str
    attempt: int
    event: str
    ms: int

    @property
    def group(self):
        return self.run, self.agent, self.call


def decode(item, line):
    if not isinstance(item, dict):
        raise ValueError("expected an object")
    n, ms, kind = item.get("attempt"), item.get("ms"), item.get("event")
    if type(n) is not int or n < 1:
        raise ValueError("attempt must be a positive integer")
    if type(ms) is not int or ms < 0:
        raise ValueError("ms must be a nonnegative integer")
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("unknown event")
    return Event(
        line, identifier(item.get("run")), identifier(item.get("agent", "default")),
        identifier(item.get("call")), identifier(item.get("tool")), n, kind, ms,
    )


def read(lines):
    events, seen = [], {}
    duplicates = 0
    for n, text in enumerate(lines, 1):
        if not text.strip():
            continue
        try:
            row = json.loads(text, object_pairs_hook=unique)
            e = decode(row, n)
            if "event_id" in row:
                tag = e.run, e.agent, identifier(row["event_id"])
                identity = e.call, e.tool, e.attempt, e.event, e.ms
                if tag in seen:
                    if seen[tag] != identity:
                        raise ValueError("conflicting event_id")
                    duplicates += 1
                    continue
                seen[tag] = identity
            events.append(e)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"line {n}: {exc}") from None
    if not events:
        raise ValueError("empty event log")
    return events, duplicates


def timing(intervals):
    """Sweep half-open intervals so adjacent attempts never count as simultaneous."""
    deltas = Counter()
    summed = 0
    for start, end in intervals:
        if start > end:
            raise ValueError("negative interval")
        deltas[start] += 1
        deltas[end] -= 1
        summed += end - start
    live = peak = busy = last = 0
    for ms in sorted(deltas):
        if live:
            busy += ms - last
        live += deltas[ms]
        peak = max(peak, live)
        last = ms
    return {"duration_sum_ms": summed, "busy_ms": busy, "peak": peak}


def issue(kind, *events):
    return {
        "kind": kind,
        "attempts": sorted({e.attempt for e in events}),
        "lines": sorted(e.line for e in events),
    }


def summarize_call(events):
    issues = []
    intervals = []
    successes = []
    attempts = []
    first = events[0]
    if len({e.tool for e in events}) > 1:
        issues.append(issue("tool_changed", *events))

    ordered = sorted(events, key=lambda e: (e.attempt, e.ms, e.line))
    for index, group in groupby(ordered, key=lambda e: e.attempt):
        rows = list(group)
        starts = [e for e in rows if e.event == "start"]
        ends = [e for e in rows if e.event in END]
        timeouts = [e for e in rows if e.event == "timeout"]
        if not starts:
            issues.append(issue("missing_start", *rows))
        elif len(starts) > 1:
            issues.append(issue("extra_start", *starts))
        if not ends:
            issues.append(issue("no_result", *rows))
        elif len(ends) > 1:
            issues.append(issue("extra_result", *ends))
        attempt = {"attempt": index, "lines": [e.line for e in rows], "duration_ms": None}
        attempts.append(attempt)
        if len(starts) != 1 or len(ends) != 1:
            continue
        start, end = starts[0], ends[0]
        if end.ms < start.ms:
            issues.append(issue("backwards_clock", start, end))
            continue
        if timeouts:
            inside = [e for e in timeouts if start.ms <= e.ms <= end.ms]
            outside = [e for e in timeouts if not start.ms <= e.ms <= end.ms]
            if inside:
                issues.append(issue("result_after_timeout", *inside, end))
            if outside:
                issues.append(issue("timeout_out_of_range", start, end, *outside))
        if end.event == "ok":
            successes.append(end)
        attempt.update(start_ms=start.ms, end_ms=end.ms, duration_ms=end.ms - start.ms, status=end.event)
        intervals.append((start, end))

    if len(successes) > 1:
        issues.append(issue("multiple_successes", *successes))

    # Emit one witness per overlapping attempt instead of every pair in a retry storm.
    furthest = None
    for left, right in sorted(intervals, key=lambda pair: (pair[0].ms, pair[0].attempt)):
        if left.ms == right.ms:
            continue
        if furthest and left.ms < furthest[1].ms:
            issues.append(issue("overlap", *furthest, left, right))
        if not furthest or right.ms > furthest[1].ms:
            furthest = (left, right)
    return {
        "agent": first.agent, "call": first.call, "tool": first.tool,
        "attempts": attempts, "issues": issues,
    }, [(s.ms, e.ms) for s, e in intervals]


def audit(lines, private=False):
    events, duplicates = read(lines)
    grouped = defaultdict(list)
    for e in events:
        grouped[e.group].append(e)
    runs = defaultdict(list)
    periods = defaultdict(list)
    for key in sorted(grouped):
        report, intervals = summarize_call(grouped[key])
        runs[key[0]].append(report)
        periods[key[0]].extend(intervals)
    result = []
    issues = Counter()
    for index, (run, calls) in enumerate(runs.items(), 1):
        aliases = defaultdict(dict)
        for call in calls:
            issues.update(item["kind"] for item in call["issues"])
            if private:
                for field in ("agent", "tool", "call"):
                    labels = aliases[field]
                    call[field] = labels.setdefault(call[field], f"{field}-{len(labels) + 1}")
        count = sum(len(call["attempts"]) for call in calls)
        result.append({
            "run": f"run-{index}" if private else run, "calls": calls,
            "attempts": count, "untimed": count - len(periods[run]), **timing(periods[run]),
        })
    return {"events": len(events), "duplicate_events": duplicates, "issues": dict(issues), "runs": result}


def display(report):
    lines = []
    for run in report["runs"]:
        lines.append(
            f"{run['run']}   {run['attempts']} attempts   total {run['duration_sum_ms']} ms"
            f"   busy {run['busy_ms']} ms   peak {run['peak']}   untimed {run['untimed']}"
        )
        for call in run["calls"]:
            for item in call["issues"]:
                refs = ", ".join(f"L{n}" for n in item["lines"])
                lines.append(f"  {call['agent']}/{call['call']}  {item['kind']}  {refs}")
    if report["duplicate_events"]:
        lines.append(f"Repeated event IDs skipped: {report['duplicate_events']}")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("log", type=Path)
    p.add_argument("--private", action="store_true", help="replace run, call, tool and agent names")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        with args.log.open("r", encoding="utf-8-sig") as f:
            report = audit(f, args.private)
    except (OSError, ValueError) as exc:
        p.error(str(exc))
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else display(report)
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    return int(bool(report["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
