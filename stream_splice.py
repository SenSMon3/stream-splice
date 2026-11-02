"""Reassemble function calls from a single Chat Completions SSE capture."""

import argparse
import json
import math
import re
import sys
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator, TextIO


_EOL = re.compile(rb"\r\n?|\n")
FragmentHandler = Callable[[int, int, int, str], None]


def _decode_line(raw: bytearray, number: int) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"line {number}: invalid UTF-8 at byte {exc.start + 1}") from exc


def _wire_lines(chunks: Iterable[bytes]) -> Iterator[str]:
    """Split on ASCII CR/LF only. Neither byte can occur inside a UTF-8 code point."""
    pending = bytearray()
    number = 1
    after_cr = False
    for chunk in chunks:
        if not chunk:
            continue
        # A trailing CR already ended a line. Its optional LF may arrive later.
        start = 1 if after_cr and chunk.startswith(b"\n") else 0
        after_cr = chunk.endswith(b"\r")
        for delimiter in _EOL.finditer(chunk, start):
            pending.extend(chunk[start : delimiter.start()])
            yield _decode_line(pending, number)
            pending.clear()
            number += 1
            start = delimiter.end()
        pending.extend(chunk[start:])
    if pending:
        yield _decode_line(pending, number)


def events(lines: Iterable[str]) -> Iterator[tuple[int, str]]:
    """Keep the first data line number so errors point back to the capture."""
    parts = []
    start = 0
    for number, line in enumerate(lines, 1):
        line = line.rstrip("\r\n")
        if number == 1:
            line = line.removeprefix("\ufeff")
        if not line:
            if parts:
                yield start, "\n".join(parts)
                parts.clear()
            continue
        key, _, value = line.partition(":")
        if key == "data":
            if not parts:
                start = number
            parts.append(value.removeprefix(" "))
    if parts:  # Some saved traces omit the last blank line.
        yield start, "\n".join(parts)


def reject_constant(value: str):
    raise ValueError(f"invalid JSON constant {value}")


def finite_float(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("number outside finite float range")
    return number


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    # json.loads otherwise keeps only the last value, even for tool arguments.
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate object key")
        obj[key] = value
    return obj


def parse_object(raw: str, where: str) -> dict:
    try:
        result = json.loads(
            raw,
            parse_constant=reject_constant,
            parse_float=finite_float,
            object_pairs_hook=unique_object,
        )
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{where}: invalid JSON ({exc})") from exc
    if not isinstance(result, dict):
        raise ValueError(f"{where}: expected a JSON object")
    return result


def index_of(item: dict, where: str) -> int:
    index = item.get("index") if isinstance(item, dict) else None
    if type(index) is not int or index < 0:
        raise ValueError(f"{where}: expected a nonnegative integer index")
    return index


@dataclass
class Call:
    call_id: str = ""
    name: str = ""
    pieces: list[str] = field(default_factory=list)

    def add(self, delta: dict, where: str) -> int:
        if delta.get("type") not in (None, "function"):
            raise ValueError(f"{where}: only function tools are supported")
        fn = delta.get("function")
        if fn is None:
            fn = {}
        if not isinstance(fn, dict):
            raise ValueError(f"{where}: expected a function object")
        for key, value in (("call_id", delta.get("id")), ("name", fn.get("name"))):
            if value is None:
                continue
            current = getattr(self, key)
            if not isinstance(value, str) or not value or (current and current != value):
                raise ValueError(f"{where}: invalid or conflicting {key}")
            setattr(self, key, value)
        part = fn.get("arguments")
        if part is None:
            return 0
        if not isinstance(part, str):
            raise ValueError(f"{where}: expected a string argument fragment")
        self.pieces.append(part)
        return len(part)


def replay(
    lines: Iterable[str],
    trace: TextIO | None = None,
    *,
    on_fragment: FragmentHandler | None = None,
) -> list[dict]:
    """Validate the entire capture before returning any reconstructed calls."""
    calls: dict[tuple[int, int], Call] = {}
    pending, finished = set(), set()
    done = False
    for number, data in events(lines):
        line = f"line {number}"
        if done:
            raise ValueError(f"{line}: unexpected data after [DONE]")
        if data.strip() == "[DONE]":
            done = True
            continue
        chunk = parse_object(data, line)
        if "error" in chunk:
            raise ValueError(f"{line}: upstream API error")
        choices = chunk.get("choices")
        if not isinstance(choices, list):
            raise ValueError(f"{line}: missing choices array")
        for choice in choices:  # A final usage-only chunk has choices=[].
            i = index_of(choice, f"{line} choice")
            prefix = f"{line} choice[{i}]"
            if i in finished:
                raise ValueError(f"{prefix}: data after finish_reason")
            pending.add(i)
            delta = choice.get("delta")
            if delta is None:
                delta = {}
            if not isinstance(delta, dict) or delta.get("function_call") is not None:
                raise ValueError(f"{prefix}: expected a Chat Completions tool_calls delta")
            tools = delta.get("tool_calls")
            if tools is None:
                tools = []
            if not isinstance(tools, list):
                raise ValueError(f"{prefix}: expected a tool_calls array")
            for tool in tools:
                j = index_of(tool, f"{prefix} tool")
                where = f"{prefix} tool[{j}]"
                call = calls.setdefault((i, j), Call())
                count = call.add(tool, where)
                if on_fragment is not None:
                    on_fragment(number, i, j, call.pieces[-1] if count else "")
                if trace is not None:
                    print(f"{where} +{count} chars", file=trace)
            reason = choice.get("finish_reason")
            if reason is not None:
                if reason not in ("tool_calls", "stop"):
                    raise ValueError(
                        f"{prefix}: incomplete or unsupported finish_reason {reason!r}"
                    )
                if reason == "tool_calls" and not any(key[0] == i for key in calls):
                    raise ValueError(f"{prefix}: finish_reason=tool_calls but no calls captured")
                pending.remove(i)
                finished.add(i)
    if not done:
        raise ValueError("truncated stream: missing [DONE]")
    if pending:
        raise ValueError(f"truncated stream: choices {sorted(pending)} missing finish_reason")
    if not finished:
        raise ValueError("empty stream: no choices")

    output = []
    for (i, j), call in sorted(calls.items()):
        where = f"choice[{i}] tool[{j}]"
        if not call.call_id or not call.name:
            raise ValueError(f"{where}: missing id or function name")
        args = parse_object("".join(call.pieces), f"{where} arguments")
        output.append(dict(choice=i, index=j, id=call.call_id, name=call.name, arguments=args))
    return output


def replay_bytes(
    chunks: Iterable[bytes],
    trace: TextIO | None = None,
    *,
    on_fragment: FragmentHandler | None = None,
) -> list[dict]:
    """Accept arbitrary byte chunks. As with replay(), callbacks are provisional."""
    return replay(_wire_lines(chunks), trace, on_fragment=on_fragment)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", default="-", help="UTF-8 .sse file, or - for stdin")
    parser.add_argument("--trace", action="store_true", help="print fragment sizes to stderr")
    args = parser.parse_args()
    trace = sys.stderr if args.trace else None
    try:
        source = nullcontext(sys.stdin.buffer) if args.file == "-" else open(args.file, "rb")
        with source as stream:
            result = replay_bytes(iter(lambda: stream.read1(64 * 1024), b""), trace)
        encoded = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        sys.stdout.buffer.write((encoded + "\n").encode("utf-8", "backslashreplace"))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"stream-splice: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
