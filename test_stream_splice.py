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
