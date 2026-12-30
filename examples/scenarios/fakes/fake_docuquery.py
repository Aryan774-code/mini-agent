"""A stand-in for the ``docuquery`` command, for scenarios and tests only.

It understands the command lines mini-agent's ``search_documents`` tool uses:

    fake_docuquery.py search --json --top-k N -- QUERY
    fake_docuquery.py search --json --top-k N --index PATH -- QUERY

and searches ``.md`` and ``.txt`` files by counting query words in each
paragraph. Without ``--index`` the files of the current directory are
searched. With it, ``PATH`` is a small JSON file whose ``root`` names the
folder to search, relative to that file; it stands in for a docuquery index,
which is a different file with a format of its own.

The JSON it prints has the keys docuquery-rag promises for ``search --json``
(``schema_version``, ``query``, ``mode`` and ``results``, each result with
``rank``, ``score``, ``citation``, ``chunk_id``, ``source``, ``start_line``,
``end_line``, ``heading`` and ``text``), and it follows the promised exit
codes: 0 also when nothing matched, and 2 with nothing on standard output
when the index cannot be read. It is not docuquery and shares no code with it.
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


def documents_of(index: str | None) -> Path:
    """The folder to search: the current one, or the one the index file names."""
    if index is None:
        return Path.cwd()
    path = Path(index)
    root = json.loads(path.read_text(encoding="utf-8"))["root"]
    return (path.parent / root).resolve()


def main() -> int:
    parser = argparse.ArgumentParser(prog="docuquery")
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search")
    search.add_argument("query")
    search.add_argument("--json", action="store_true")
    search.add_argument("--top-k", type=int, default=5)
    search.add_argument("--index", metavar="PATH")
    args = parser.parse_args()
    if not args.json:
        print("error: this stand-in only supports --json", file=sys.stderr)
        return 2
    try:
        folder = documents_of(args.index)
        files = sorted(folder.iterdir())
    except (OSError, ValueError, KeyError, TypeError):
        print(f"error: the index {args.index} is missing or cannot be read", file=sys.stderr)
        return 2

    words = set(re.findall(r"[a-z0-9]+", args.query.lower()))
    scored = []
    for path in files:
        if path.suffix not in (".md", ".txt"):
            continue
        for number, (first, last, text) in enumerate(paragraphs(path)):
            score = sum(text.lower().count(word) for word in words)
            if score:
                scored.append((-score, path.name, first, last, text, number))
    results = [
        {
            "rank": rank,
            "score": float(-negative),
            "citation": f"{name}:{first}-{last}",
            "chunk_id": f"{name}#{number}",
            "source": name,
            "start_line": first,
            "end_line": last,
            "heading": "",
            "text": text,
        }
        for rank, (negative, name, first, last, text, number) in enumerate(
            sorted(scored)[: args.top_k], start=1
        )
    ]
    answer = {"schema_version": 1, "query": args.query, "mode": "bm25", "results": results}
    print(json.dumps(answer, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
