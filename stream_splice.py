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
