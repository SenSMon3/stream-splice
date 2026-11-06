"""Network chunk boundaries must be invisible to the SSE and tool layers."""

import io
import itertools
import unittest
from pathlib import Path

from stream_splice import _wire_lines, replay, replay_bytes

SAMPLE = (Path(__file__).parent / "examples/trains.sse").read_bytes()


def bytes_with_gaps(data):
    for byte in data:
        yield bytes([byte])
        yield b""


class WireTests(unittest.TestCase):
    def test_every_two_chunk_cut_preserves_calls_trace_and_fragment_order(self):
        text = SAMPLE.decode("utf-8").replace("\r\n", "\n")
        expected_parts = []
        expected_trace = io.StringIO()
        expected = replay(
            io.StringIO(text),
            expected_trace,
            on_fragment=lambda *args: expected_parts.append(args),
        )
        for newline in ("\n", "\r", "\r\n"):
            data = b"\xef\xbb\xbf" + text.replace("\n", newline).encode()
            for split in range(len(data) + 1):
                with self.subTest(newline=newline, split=split):
                    trace = io.StringIO()
                    parts = []
                    result = replay_bytes(
                        [data[:split], b"", data[split:]],
                        trace,
                        on_fragment=lambda *args: parts.append(args),
                    )
                    self.assertEqual(result, expected)
                    self.assertEqual(parts, expected_parts)
                    self.assertEqual(trace.getvalue(), expected_trace.getvalue())

    def test_all_short_line_endings_match_universal_newlines(self):
        for length in range(6):
            for pieces in itertools.product((b"x", b"\r", b"\n"), repeat=length):
                data = b"".join(pieces)
                expected = [s.removesuffix("\n") for s in io.StringIO(data.decode(), newline=None)]
                self.assertEqual(list(_wire_lines(bytes_with_gaps(data))), expected, data)

    def test_unicode_line_separator_is_data(self):
        value = "杭州\u2028上海\u0085🚆"
        data = SAMPLE.replace("杭".encode(), value.encode(), 1)
        call = replay_bytes(bytes_with_gaps(data))[0]
        self.assertEqual(call["arguments"]["from"], value + "州")

    def test_malformed_or_incomplete_utf8_has_stable_location(self):
        for tail in (b"\xe6", b"\xe6\xff\n", b"\xe6\r\n", b"\x80"):
            data = b": ping\r\n\r\ndata: " + tail
            for split in range(len(data) + 1):
                with self.assertRaisesRegex(ValueError, r"line 3: invalid UTF-8 at byte 7"):
                    replay_bytes([data[:split], data[split:]])

    def test_all_prefixes_before_done_fail(self):
        end = SAMPLE.index(b"[DONE]") + len(b"[DONE]")
        for stop in range(end):
            with self.assertRaises(ValueError, msg=f"accepted incomplete prefix of {stop} bytes"):
                replay_bytes([SAMPLE[:stop]])
        self.assertEqual(len(replay_bytes([SAMPLE[:end]])), 2)

    def test_progress_does_not_wait_for_eof_or_promise_a_valid_result(self):
        progress = []

        def source():
            yield SAMPLE.split(b"data: [DONE]")[0]
            self.assertEqual([part[2] for part in progress], [0, 1, 1, 0])
            yield b"data: [DO"

        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            replay_bytes(source(), on_fragment=lambda *args: progress.append(args))


if __name__ == "__main__":
    unittest.main()
