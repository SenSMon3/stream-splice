"""Turn a saved Chat Completions stream into a standalone, offline HTML replay."""

import argparse
import io
import json
from pathlib import Path

from stream_splice import replay

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "examples/trains.sse"


def render(text: str) -> str:
    parts = []

    def record(line: int, choice: int, index: int, part: str):
        parts.append({"line": line, "key": f"{choice}/{index}", "part": part, "size": len(part)})

    calls = replay(io.StringIO(text, newline=None), on_fragment=record)
    if not calls:
        raise ValueError("nothing to replay: no function calls in this capture")

    # Use the CLI parser's final JSON, including integers too large for JavaScript.
    for call in calls:
        call["key"] = f"{call['choice']}/{call['index']}"
        call["arguments"] = json.dumps(
            call["arguments"], ensure_ascii=False, indent=2, allow_nan=False
        )
    example = SAMPLE.is_file() and text == SAMPLE.read_text(encoding="utf-8")
    payload = json.dumps(
        {"example": example, "calls": calls, "parts": parts}, separators=(",", ":")
    )
    # The HTML parser recognizes </script> even inside a JSON string.
    escaped = payload.translate(str.maketrans({"<": r"\u003c", ">": r"\u003e", "&": r"\u0026"}))
    template = (ROOT / "replay_template.html").read_text(encoding="utf-8")
    return template.replace("CAPTURE_JSON", escaped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="UTF-8 .sse capture")
    parser.add_argument("-o", "--output", type=Path, default=Path("replay.local.html"))
    args = parser.parse_args()
    if args.output.suffix.lower() != ".html" or args.output.resolve() == args.source.resolve():
        parser.error("choose a separate .html file for output")
    try:
        page = render(args.source.read_text(encoding="utf-8"))
        args.output.write_text(page, encoding="utf-8", newline="\n")
    except (OSError, ValueError, RecursionError) as exc:
        parser.exit(1, f"stream-splice: {exc}\n")


if __name__ == "__main__":
    main()
