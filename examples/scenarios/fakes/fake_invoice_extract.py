"""A stand-in for the ``invoice-extract`` command, for scenarios and tests only.

It understands the command line mini-agent's ``extract_invoice`` tool uses:

    fake_invoice_extract.py --format json FILE

and reads "Label: value" lines from a text file. The JSON it prints follows
what invoice-extractor promises for JSON output (the invoices, and a list of
files that failed with reasons). It is not invoice-extractor and shares no
code with it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

LABELS = {
    "invoice number": "invoice_number",
    "invoice date": "invoice_date",
    "vendor": "vendor",
    "customer": "customer",
    "currency": "currency",
    "total": "total",
}


def main() -> int:
    parser = argparse.ArgumentParser(prog="invoice-extract")
    parser.add_argument("path")
    parser.add_argument("--format", choices=["json", "csv"], default="json")
    args = parser.parse_args()
    path = Path(args.path)

    fields: dict[str, object] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        label, _, value = line.partition(":")
        key = LABELS.get(label.strip().lower())
        if key and value.strip():
            fields[key] = float(value) if key == "total" else value.strip()

    if "invoice_number" not in fields:
        failure = {"source": path.name, "reason": "no invoice number was found"}
        print(json.dumps({"schema_version": 1, "invoices": [], "failures": [failure]}, indent=2))
        print(f"error: {path.name}: no invoice number was found", file=sys.stderr)
        return 3

    invoice = {"source": path.name, "document_type": "invoice", **fields, "warnings": []}
    print(json.dumps({"schema_version": 1, "invoices": [invoice], "failures": []}, indent=2))
    print("1 invoice(s) processed, 0 with warnings", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
