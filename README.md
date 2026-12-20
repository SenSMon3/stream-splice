# stream-splice

Reassemble function calls from a Chat Completions SSE stream. Input can be a file, stdin or an iterable of byte chunks.

[Jump to step 3](https://sensmon3.github.io/stream-splice/examples/replay.html#step-3). The second train query already has both cities. The first one is still halfway through the name of its departure city.

[![Step 3 of the replay, with one complete route and one partial argument](docs/replay.png)](https://sensmon3.github.io/stream-splice/examples/replay.html#step-3)

Use the arrow keys to step through the fragments, or press End to see the result. Click a line number such as `L5` to jump back to the event that supplied that piece of text. The URL keeps your place.

The [train fixture](examples/trains.sse) is hand-written. You can download the [standalone replay](examples/replay.html) and open it offline.

## Inspect a capture

Python 3.10+ is enough.

~~~sh
python stream_splice.py --trace examples/trains.sse
~~~

~~~text
line 3 choice[0] tool[0] +10 chars
line 3 choice[0] tool[1] +10 chars
line 5 choice[0] tool[1] +13 chars
line 7 choice[0] tool[0] +13 chars
~~~

The trace goes to stderr. Stdout gets the completed calls, sorted by choice and tool index. If you remove `data: [DONE]` from a copy of the fixture, the command exits with 1 and reports `truncated stream: missing [DONE]`.

## Split a character across two reads

~~~python
from pathlib import Path
from stream_splice import replay_bytes

data = Path("examples/trains.sse").read_bytes()
cut = data.index("杭".encode()) + 1
calls = replay_bytes([data[:cut], data[cut:]])
print([call["arguments"]["to"] for call in calls])  # ['上海', '南京']
~~~

The parser buffers complete lines before decoding UTF-8. A blank line ends an SSE event. Fragments are grouped by `(choice.index, tool_call.index)`, so two choices can both use tool 0. Argument JSON is parsed once the pieces are together. Duplicate object keys raise an error.

## Make your own replay

~~~sh
python render_replay.py examples/trains.sse -o replay.local.html
python -m unittest -v
~~~

Use one UTF-8 response per file. The parser reads function calls under `delta.tool_calls`. A plain text response yields `[]`. The generated HTML includes function names, IDs and arguments.

A missing `finish_reason` or `[DONE]` counts as a truncated stream. Treat `on_fragment` as a progress callback and wait for the final return value before using a call. If a lost fragment leaves valid JSON and all end markers intact, the capture alone can't reveal the loss.

## Tests

[Interleaving tests](test_interleavings.py) split three calls into three fragments each and check all 1,680 orderings that preserve the order within each call. [Byte tests](test_wire.py) cut the fixture at every byte boundary with LF, CR and CRLF line endings.

For retries and duplicate success events after a tool actually runs, see [tool-audit](https://github.com/SenSMon3/stream-splice/tree/tool-audit/tool-audit).
