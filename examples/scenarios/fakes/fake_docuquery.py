"""A stand-in for the ``docuquery`` command, for scenarios and tests only.

It understands one command line, the one mini-agent's ``search_documents``
tool uses:

    fake_docuquery.py search --json --top-k N -- QUERY

and searches the ``.md`` and ``.txt`` files of the current directory by
counting query words in each paragraph. The JSON it prints follows what
docuquery-rag promises for ``search --json`` (ranked passages with a source
file, a line range and a score). It is not docuquery and shares no code with it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def paragraphs(path: Path) -> list[tuple[int, int, str]]:
    """Each paragraph of a file as (first line, last line, text)."""
    found: list[tuple[int, int, str]] = []
    start, lines = 0, []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            if not lines:
                start = number
            lines.append(line.strip())
        elif lines:
            found.append((start, number - 1, " ".join(lines)))
            lines = []
    if lines:
        found.append((start, start + len(lines) - 1, " ".join(lines)))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(prog="docuquery")
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search")
    search.add_argument("query")
    search.add_argument("--json", action="store_true")
    search.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()
    if not args.json:
        print("error: this stand-in only supports --json", file=sys.stderr)
        return 2

    words = set(re.findall(r"[a-z0-9]+", args.query.lower()))
    scored = []
    for path in sorted(Path.cwd().iterdir()):
        if path.suffix not in (".md", ".txt"):
            continue
        for first, last, text in paragraphs(path):
            score = sum(text.lower().count(word) for word in words)
            if score:
                scored.append((-score, path.name, first, last, text))
    results = [
        {
            "rank": rank,
            "source": name,
            "start_line": first,
            "end_line": last,
            "score": float(-negative),
            "text": text,
        }
        for rank, (negative, name, first, last, text) in enumerate(sorted(scored)[: args.top_k], start=1)
    ]
    print(json.dumps({"schema_version": 1, "query": args.query, "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
