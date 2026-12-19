import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

from render_replay import render
from stream_splice import replay


ROOT = Path(__file__).parent
SAMPLE = (ROOT / "examples/trains.sse").read_text(encoding="utf-8")


def frame(choice=0, *, tool=None, reason=None):
    delta = {"tool_calls": [tool]} if tool is not None else {}
    obj = {"index": choice, "delta": delta, "finish_reason": reason}
    return "data: " + json.dumps({"choices": [obj]}) + "\n\n"


def initial(args, index=0, call_id="call_0"):
    return {"id": call_id, "index": index, "function": {"name": "test", "arguments": args}}


DONE = "data: [DONE]"
FINISH = frame(reason="tool_calls")


class ReplayTest(unittest.TestCase):
    def test_fixture_interleaves_calls(self):
        trace = io.StringIO()
        calls = replay(io.StringIO(SAMPLE), trace)
        self.assertEqual([c["id"] for c in calls], ["call_a", "call_b"])
        self.assertEqual(calls[0]["arguments"], {"from": "杭州", "to": "上海"})
        self.assertEqual(calls[1]["arguments"], {"from": "苏州", "to": "南京"})
        self.assertIn("line 5 choice[0] tool[1]", trace.getvalue())
        self.assertNotIn("南京", trace.getvalue())

    def test_two_choices_with_same_tool_index(self):
        text = (
            frame(1, tool=initial('{"v":', call_id="other"))
            + frame(tool=initial('{"v":false}'))
            + FINISH
            + frame(
                1, tool={"index": 0, "id": None, "function": {"name": None, "arguments": "2}"}}
            )
            + frame(1, reason="tool_calls")
            + DONE
        )
        calls = replay(io.StringIO(text))
        self.assertEqual([c["choice"] for c in calls], [0, 1])
        self.assertIs(calls[0]["arguments"]["v"], False)
        self.assertEqual(calls[1]["arguments"]["v"], 2)

    def test_split_escaped_characters_at_every_offset(self):
        value = {"query": 'hello "你好" 🐈\n', "tags": ["a", "b"]}
        args = json.dumps(value)
        for pos in range(len(args) + 1):
            first = frame(tool=initial(args[:pos]))
            last = frame(tool={"index": 0, "function": {"arguments": args[pos:]}})
            self.assertEqual(
                replay(io.StringIO(first + last + FINISH + DONE))[0]["arguments"], value
            )

    def test_text_only_bom_crlf_multiline_and_comment(self):
        text = (
            '\ufeff: ping\r\nevent: message\r\ndata: {"choices":\r\n'
            'data:[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\r\n'
            "\r\ndata:[DONE]"
        )
        self.assertEqual(replay(io.StringIO(text)), [])

    def test_repeated_argument_in_a_later_fragment(self):
        first = frame(tool=initial('{"route":{"to":"上海",'))
        # Escapes in a JSON key must be resolved before comparing it.
        last = frame(tool={"index": 0, "function": {"arguments": r'"\u0074o":"南京"}}'}})
        text = first + last + FINISH + DONE
        with self.assertRaisesRegex(ValueError, r"choice\[0\] tool\[0\] arguments.*duplicate"):
            replay(io.StringIO(text))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            render(text)

    def test_ambiguous_envelope_and_unrepresentable_number(self):
        text = 'data: {"choices":[],"choices":[{"index":0,"finish_reason":"stop"}]}\n\n'
        with self.assertRaisesRegex(ValueError, "line 1.*duplicate"):
            replay(io.StringIO(text + DONE))
        for value in ("1e999", "-1e999"):
            text = frame(tool=initial('{"n":' + value + '}')) + FINISH + DONE
            with self.assertRaisesRegex(ValueError, "finite"):
                replay(io.StringIO(text))
        valid = frame(tool=initial('{"n":1e-8,"meta":{"n":2}}')) + FINISH + DONE
        self.assertEqual(replay(io.StringIO(valid))[0]["arguments"], {"n": 1e-8, "meta": {"n": 2}})

    def test_invalid_streams(self):
        ok = frame(tool=initial("{}"))
        cases = [
            (ok + FINISH, "missing \\[DONE\\]"),
            (ok + DONE, "missing finish_reason"),
            (ok + frame(reason="length") + DONE, "length"),
            (ok + FINISH + DONE + "\n\n" + ok, "after \\[DONE\\]"),
            (ok + FINISH + ok + DONE, "after finish_reason"),
            (ok + frame(tool=initial("{}", call_id="other")), "conflicting call_id"),
            (frame(tool=initial("{}", index=False)), "integer index"),
            (frame(tool=initial([])), "string argument fragment"),
            (frame(tool={"index": 0}) + FINISH + DONE, "missing id"),
            (frame(tool=initial('{"n":NaN}')) + FINISH + DONE, "invalid JSON"),
            (frame(tool=initial("[]")) + FINISH + DONE, "expected a JSON object"),
            (frame(tool=initial("{")) + FINISH + DONE, r"choice\[0\] tool\[0\] arguments"),
            (FINISH + DONE, "no calls captured"),
            (DONE, "no choices"),
            ('data: {"error":{"message":"oops"}}\n\n', "upstream API error"),
            ("data: {broken\n\n", "line 1: invalid JSON"),
        ]
        for stream, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                replay(io.StringIO(stream))
