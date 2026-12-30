"""A stand-in for the ``invoice-extract`` command, for scenarios and tests only.

It understands the command line mini-agent's ``extract_invoice`` tool uses,

    fake_invoice_extract.py FILE --json

and prints the one JSON object invoice-extractor promises for ``--json``:
``schema_version``, ``tool``, ``tool_version``, ``status``, ``input``,
``summary``, ``invoices``, ``failures`` and ``error``, with the promised exit
codes: 0 for ``ok``, 3 for ``partial`` (reached only with a folder, where one
file gave an invoice and another did not) and 4 for ``error``. An unknown
option is exit code 2 with nothing on standard output.

The older form, ``fake_invoice_extract.py --format json FILE``, prints a bare
list of invoices as invoice-extractor 0.3.0 did.

The "extraction" is reading "Label: value" lines from a ``.txt`` or ``.text``
file; a label that is missing gives ``null`` and a warning, as the real
program does. A single file with another suffix is a failure of kind
``unsupported``, and a text file that is not UTF-8 one of kind ``unreadable``.
It is not invoice-extractor and shares no code with it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

LABELS = {
    "invoice number": "invoice_number",
    "invoice date": "invoice_date",
    "vendor": "vendor",
    "customer": "customer",
    "currency": "currency",
    "total": "total",
}
SUFFIXES = (".txt", ".text")


def read_invoice(path: Path) -> dict[str, Any]:
    """The labelled fields of one text file; what is missing is ``None`` and warned about."""
    fields: dict[str, Any] = dict.fromkeys(LABELS.values())
    for line in path.read_text(encoding="utf-8").splitlines():
        label, _, value = line.partition(":")
        key = LABELS.get(label.strip().lower())
        if key and value.strip():
            fields[key] = float(value) if key == "total" else value.strip()
    warnings = [f"{key} was not found" for key, value in fields.items() if value is None]
    return {"source": path.name, "document_type": "invoice", **fields, "warnings": warnings}


def main() -> int:
    parser = argparse.ArgumentParser(prog="invoice-extract")
    parser.add_argument("path")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--format", choices=["json", "csv"], default="json")
    args = parser.parse_args()
    given = Path(args.path)

    invoices: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    error: str | None = None
    if not given.exists():
        error = f"No such file or directory: {given.as_posix()}"
    else:
        # A folder: the supported files directly inside it. A single file: whatever it is.
        if given.is_dir():
            files = sorted(item for item in given.iterdir() if item.suffix.lower() in SUFFIXES)
        else:
            files = [given]
        for path in files:
            if path.suffix.lower() not in SUFFIXES:
                reason = f"{path.suffix or 'a file without a suffix'} files are not supported"
                failures.append({"source": path.name, "kind": "unsupported", "reason": reason})
                continue
            try:
                invoices.append(read_invoice(path))
            except (OSError, UnicodeDecodeError):
                reason = "the file cannot be read as text"
                failures.append({"source": path.name, "kind": "unreadable", "reason": reason})
        if not invoices:
            error = f"no invoice could be extracted from {given.as_posix()}"

    for failure in failures:
        print(f"invoice-extract: {failure['source']}: skipped ({failure['reason']})", file=sys.stderr)
    if error is not None:
        print(f"invoice-extract: error: {error}", file=sys.stderr)
    else:
        warned = sum(bool(invoice["warnings"]) for invoice in invoices)
        print(f"{len(invoices)} invoice(s) processed, {warned} with warnings", file=sys.stderr)

    if not args.json:  # the 0.3.0 output: a bare list, and 2 when nothing was written
        if error is not None:
            return 2
        print(json.dumps(invoices, indent=2))
        return 0

    status = "error" if error is not None else "partial" if failures else "ok"
    answer = {
        "schema_version": 1,
        "tool": "invoice-extractor",
        "tool_version": "0.0.0-stand-in",
        "status": status,
        "input": given.as_posix(),
        "summary": {
            "files": len(invoices) + len(failures),
            "extracted": len(invoices),
            "failed": len(failures),
            "with_warnings": sum(bool(invoice["warnings"]) for invoice in invoices),
        },
        "invoices": invoices,
        "failures": failures,
        "error": error,
    }
    print(json.dumps(answer, indent=2))
    return {"ok": 0, "partial": 3, "error": 4}[status]


if __name__ == "__main__":
    raise SystemExit(main())
