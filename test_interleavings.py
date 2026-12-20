"""Exhaust the valid orders of three independent calls, three parts each."""

from itertools import combinations
import json
import math
import unittest

from stream_splice import replay_bytes


def schedules():
    # Choose the positions of A, then B. C occupies the remaining three slots.
    for a in combinations(range(9), 3):
        for b in combinations([i for i in range(9) if i not in a], 3):
            yield tuple(0 if i in a else 1 if i in b else 2 for i in range(9))


EXPECTED = [
    dict(choice=0, index=0, id="a", name="train", arguments={"from": "杭州", "to": "上海"}),
    dict(choice=0, index=1, id="b", name="train", arguments={"from": "苏州", "to": "南京"}),
    dict(choice=1, index=0, id="c", name="search", arguments={"query": '站名含"南"'}),
]


def event(choice, **fields):
    payload = {"choices": [{"index": choice, **fields}]}
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\r\n\r\n"


def call_events(call):
    # Split inside both strings and escape sequences, independently of byte chunks.
    raw = json.dumps(call["arguments"], ensure_ascii=False)
    first = raw.index(":") + 4
    second = raw.index("\\") + 1 if "\\" in raw else len(raw) - 3
    for i, piece in enumerate((raw[:first], raw[first:second], raw[second:])):
        tool = {"index": call["index"], "function": {"arguments": piece}}
        if i == 0:
            tool["id"] = call["id"]
            tool["function"]["name"] = call["name"]
        yield event(call["choice"], delta={"tool_calls": [tool]})


EVENTS = [list(call_events(call)) for call in EXPECTED]
END = (
    event(1, finish_reason="tool_calls")
    + event(0, finish_reason="tool_calls")
    + b"data: [DONE]\r\n\r\n"
)


def byte_chunks(order, width):
    sources = [iter(events) for events in EVENTS]
    data = b"".join(next(sources[n]) for n in order) + END
    for start in range(0, len(data), width):
        yield data[start : start + width]


class OrderTest(unittest.TestCase):
    def test_all_legal_orders(self):
        count = 0
        for order in schedules():
            width = 1 + count % 127
            with self.subTest(order="".join("ABC"[n] for n in order), width=width):
                self.assertEqual(replay_bytes(byte_chunks(order, width)), EXPECTED)
            count += 1
        self.assertEqual(count, math.factorial(9) // math.factorial(3) ** 3)


if __name__ == "__main__":
    unittest.main()
