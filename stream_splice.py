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
