"""``extract_invoice``: run invoice-extractor on one file inside an allowed folder."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..builtins.files import Sandbox, is_hidden
from ..tools import Tool, ToolError, tool
from ._process import find_first_program, find_program, run_program

#: The command the invoice-extractor project installs, then its project name as a fallback.
DEFAULT_PROGRAMS = ("invoice-extract", "invoice-extractor")
DEFAULT_ARGS = ("--format", "json")
_INSTALL_HINT = "Install invoice-extractor, or pass the program to use."
_LIST_KEYS = ("invoices", "results", "documents")
_FAILURE_KEYS = ("failures", "failed", "errors", "skipped")


def invoices_in(data: Any) -> list[Mapping[str, Any]]:
    """Find the extracted invoices in the program's JSON, whichever way it wraps them."""
    if isinstance(data, Mapping):
        wrapped = next((data[key] for key in _LIST_KEYS if isinstance(data.get(key), list)), None)
        if wrapped is None:
            single = data.get("invoice")
            if isinstance(single, Mapping):
                return [single]
            # An object that is itself one invoice, not an envelope around some.
            looks_like_one = any(key in data for key in ("invoice_number", "line_items", "total"))
            return [data] if looks_like_one else []
        data = wrapped
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, Mapping)]


def _failures_in(data: Any) -> list[Any]:
    if not isinstance(data, Mapping):
        return []
    return next((data[key] for key in _FAILURE_KEYS if isinstance(data.get(key), list)), [])


def make_extract_invoice(
    allowed_dir: str | Path,
    *,
    program: str | Sequence[str] | None = None,
    timeout: float = 60.0,
    max_output_bytes: int = 200_000,
    extra_args: Sequence[str] = DEFAULT_ARGS,
    environment: Sequence[str] = (),
    include_hidden: bool = False,
    requires_approval: bool = True,
) -> Tool:
    """Create an ``extract_invoice`` tool that runs invoice-extractor on one file.

    The tool reads a file, so by default every call waits for the agent's
    approver, like any tool marked ``requires_approval``.

    Args:
        allowed_dir: The only folder the tool may take files from.
        program: The program to run: a name on ``PATH``, a path, or a list
            such as ``[sys.executable, "-m", "invoice_extractor"]``. By
            default ``invoice-extract`` is used, then ``invoice-extractor``.
        timeout: Seconds after which the program is stopped.
        max_output_bytes: The program is stopped if it prints more than this.
        extra_args: Arguments put before the file path; they select JSON output.
        environment: Names of environment variables the program may see besides
            the few it needs to start. Nothing else of this
            process's environment is handed on.
        include_hidden: Also allow dotfiles and files in dot-directories.
        requires_approval: Set to ``False`` to let calls run without approval.

    Raises:
        ValueError: if ``allowed_dir`` is not an existing directory.
    """
    if not Path(allowed_dir).is_dir():
        raise ValueError(f"Invoice folder does not exist: {allowed_dir}")
    box = Sandbox(allowed_dir, include_hidden=include_hidden)
    fixed = [str(item) for item in extra_args]

    def checked(path: str) -> Path:
        """The real location of ``path``, after checking it is a file inside the folder."""
        try:
            box.check_relative(path, "path", "path")
        except ToolError as exc:
            raise ToolError(str(exc).replace("inside the sandbox", "inside the allowed folder")) from exc
        try:
            resolved = (box.root / path).resolve()
            inside = resolved.is_relative_to(box.root)
            if inside and not box.include_hidden and (
                is_hidden(resolved.relative_to(box.root)) or is_hidden(Path(path))
            ):
                raise ToolError("hidden files (names starting with '.') are not available")
            if inside and not resolved.is_file():
                raise ToolError("no such file")
        except OSError as exc:
            raise ToolError(exc.strerror or "it cannot be read") from exc
        except (RuntimeError, ValueError) as exc:  # symlink loop, null byte
            raise ToolError("it is not a usable path") from exc
        if not inside:
            raise ToolError("it is outside the allowed folder")
        return resolved

    @tool(requires_approval=requires_approval)
    def extract_invoice(path: str) -> str:
        """Extract the fields of one invoice file as JSON.

        Returns the invoice number, dates, vendor, customer, line items and
        totals found in the file, with any warnings the extractor raised.

        Args:
            path: Invoice file, relative to the allowed folder, for example "acme-1041.txt".
        """
        try:
            target = checked(path)
        except ToolError as exc:
            raise ToolError(f"Cannot read {path!r}: {exc}") from exc
        if program is None:
            command = find_first_program(DEFAULT_PROGRAMS, install_hint=_INSTALL_HINT)
        else:
            command = find_program(program, install_hint=_INSTALL_HINT)
        # The path is absolute, so it cannot be mistaken for an option.
        result = run_program(
            [*command, *fixed, str(target)],
            cwd=box.root,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
            environment=environment,
        )
        def scrub(text: str) -> str:
            """Keep the folder's location on this machine out of what the model sees."""
            return text.replace(str(box.root), "<folder>")

        try:
            data = json.loads(result.stdout)
        except (ValueError, RecursionError) as exc:
            detail = scrub(result.error_text()) or "it printed no JSON"
            raise ToolError(
                f"invoice extraction failed (exit code {result.returncode}): {detail}"
            ) from exc
        invoices = invoices_in(data)
        if not invoices:
            failures = _failures_in(data)
            detail = scrub(json.dumps(failures, ensure_ascii=False) if failures else result.error_text())
            raise ToolError(
                f"No invoice could be extracted from {path!r} (exit code {result.returncode})"
                + (f": {detail}" if detail else "")
            )
        answer: dict[str, Any] = {"invoice": invoices[0]}
        notes = [scrub(line.strip()) for line in result.stderr.splitlines() if line.strip()]
        if notes:
            answer["messages"] = notes[:20]
        return json.dumps(answer, ensure_ascii=False)

    return extract_invoice
