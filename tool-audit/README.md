# tool-audit

A draft save times out after 300 ms. The retry succeeds. Then the original request reports success too.

Did the app save two copies? The log can show both replies. You still need a receipt or a record from the storage layer to count the writes.

## Replay the timing from a log

~~~sh
python .agents/skills/audit-tool-runs/scripts/audit.py examples/retry.jsonl
~~~

~~~text
batch-7   4 attempts   total 1320 ms   busy 690 ms   peak 3   untimed 1
  writer/publish  no_result  L9
  writer/save  result_after_timeout  L3, L8
  writer/save  multiple_successes  L6, L8
  writer/save  overlap  L1, L4, L6, L8
Repeated event IDs skipped: 1
~~~

[Lines 6 and 7](examples/retry.jsonl#L6-L7) share an event ID, so they count once. Line 8 belongs to the earlier attempt. Line 9 has no result, so its duration stays unknown.

| Attempt | Start | End | Duration |
| --- | ---: | ---: | ---: |
| Save | 0 ms | 690 ms | 690 ms |
| Read tags | 100 ms | 480 ms | 380 ms |
| Retry save | 320 ms | 570 ms | 250 ms |

The three durations add up to 1,320 ms. Their intervals overlap, so they cover just 690 ms of wall time. Peak concurrency is three. The tool computes those figures separately for each run.

## Inspect your own trace

Use [one event per JSONL line](.agents/skills/audit-tool-runs/references/events.md). Keep `run`, `agent` and `call` stable across retries. Increment `attempt` for each try. Events can arrive out of order. Reports keep the original line numbers.

~~~sh
python .agents/skills/audit-tool-runs/scripts/audit.py examples/clean.jsonl --json --private
python -m unittest -q
~~~

The [clean example](examples/clean.jsonl) contains an explicit failure followed by a successful retry. It exits with 0. The first example exits with 1 for review. Invalid input returns 2. Add `--private` to replace IDs and tool names before sharing a report.

## Use it as a skill

Copy [audit-tool-runs](.agents/skills/audit-tool-runs) into your project's `.agents/skills/` folder and try this request.

> Use $audit-tool-runs on events.jsonl. Which requests succeeded after a timeout? Include the original line numbers.

The script uses only the Python 3.10+ standard library. It reads the trace locally and never invokes the logged tools. Retries that change the call ID appear as separate requests.
