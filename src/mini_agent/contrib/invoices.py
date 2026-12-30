"""``extract_invoice``: run invoice-extractor on one file inside an allowed folder."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePath
from typing import Any

from ..builtins.files import Sandbox, is_hidden
from ..tools import Tool, ToolError, tool
from ._process import ProgramOutput, find_first_program, find_program, run_program

#: The command the invoice-extractor project installs, then its project name as a fallback.
DEFAULT_PROGRAMS = ("invoice-extract", "invoice-extractor")
#: Extra arguments put before the file path. None are needed: ``--json`` is always added.
DEFAULT_ARGS: tuple[str, ...] = ()
#: The output invoice-extractor promises to keep: one object with a status and the failures.
JSON_FLAG = "--json"
#: What is run when a program does not know ``--json``: the output of invoice-extractor 0.3.0.
LEGACY_ARGS = ("--format", "json")
_UNKNOWN_OPTION = re.compile(
    r"(unrecognized arguments?|unknown (option|argument)|no such option)\b[^\n]*--json\b", re.IGNORECASE
)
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


def json_flag_rejected(result: ProgramOutput) -> bool:
    """Whether the program refused ``--json`` as an option it does not know.

    That is what an invoice-extractor older than 0.4.0 does: it exits with a
    usage error, prints nothing on standard output and names the option on
    standard error. Any other failure is not a reason to try the older form.
    """
    return (
        result.returncode != 0
        and not result.stdout.strip()
        and _UNKNOWN_OPTION.search(result.stderr) is not None
    )


def without_folder(text: str, folder: PurePath) -> str:
    """``text`` with the location of ``folder`` replaced by ``<folder>``.

    On Windows a program may print the same path with backslashes, with
    doubled backslashes (a quoted path) or, like invoice-extractor, with
    forward slashes.
    """
    native = str(folder)
    for form in (native.replace("\\", "\\\\"), native, folder.as_posix()):
        text = text.replace(form, "<folder>")
    return text


def _scrubbed(value: Any, scrub: Callable[[str], str]) -> Any:
    """``value`` with ``scrub`` applied to every string in it."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, Mapping):
        return {key: _scrubbed(item, scrub) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrubbed(item, scrub) for item in value]
    return value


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

    The tool runs ``invoice-extract FILE --json`` and reads the object that
    prints: ``status`` is ``ok``, ``partial`` or ``error``. An invoice comes
    back to the model under ``invoice``; a ``partial`` result also carries
    ``status`` and the ``failures`` the program listed, and is not an error.
    ``error`` is a tool error that says why. A program that rejects ``--json``
    as an unknown option (invoice-extractor before 0.4.0) is run once more as
    ``invoice-extract --format json FILE``.

    The tool reads a file, so by default every call waits for the agent's
    approver, like any tool marked ``requires_approval``.

    Args:
        allowed_dir: The only folder the tool may take files from.
        program: The program to run: a name on ``PATH``, a path, or a list
            such as ``[sys.executable, "-m", "invoice_extractor"]``. By
            default ``invoice-extract`` is used, then ``invoice-extractor``.
        timeout: Seconds after which the program is stopped.
        max_output_bytes: The program is stopped if it prints more than this.
        extra_args: Extra arguments put before the file path on every call,
            for example ``["--dayfirst"]``. ``--json`` is added after the path.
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
        totals found in the file, with any warnings the extractor raised. A
        field that was not found is null and named in the warnings.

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
        def run(arguments: Sequence[str]) -> ProgramOutput:
            return run_program(
                [*command, *arguments],
                cwd=box.root,
                timeout=timeout,
                max_output_bytes=max_output_bytes,
                environment=environment,
            )

        # The path is absolute, so it cannot be mistaken for an option.
        result = run([*fixed, str(target), JSON_FLAG])
        if json_flag_rejected(result):
            result = run([*fixed, *LEGACY_ARGS, str(target)])

        def scrub(text: str) -> str:
            """Keep the folder's location on this machine out of what the model sees."""
            return without_folder(text, box.root)

        try:
            data = json.loads(result.stdout)
        except (ValueError, RecursionError) as exc:
            detail = scrub(result.error_text()) or "it printed no JSON"
            raise ToolError(
                f"invoice extraction failed (exit code {result.returncode}): {detail}"
            ) from exc
        # With --json the program says how it went; the older output has no status.
        status = data.get("status") if isinstance(data, Mapping) else None
        status = status if isinstance(status, str) else None
        invoices = [] if status == "error" else invoices_in(data)
        failures = _scrubbed(_failures_in(data), scrub)
        if not invoices:
            reasons = []
            error = data.get("error") if isinstance(data, Mapping) else None
            if status is not None and isinstance(error, str) and error.strip():
                reasons.append(scrub(" ".join(error.split())))
            if failures:
                listed = json.dumps(failures, ensure_ascii=False)
                reasons.append(f"failures: {listed}" if status is not None else listed)
            if not reasons and status is None:
                reasons.append(scrub(result.error_text()))
            detail = "; ".join(reason for reason in reasons if reason)
            raise ToolError(
                f"No invoice could be extracted from {path!r} (exit code {result.returncode})"
                + (f": {detail}" if detail else "")
            )
        answer: dict[str, Any] = {}
        if status == "partial":
            # Something was extracted and something was not: both go to the model.
            answer["status"] = status
        answer["invoice"] = invoices[0]
        if status == "partial":
            answer["failures"] = failures
        notes = [scrub(line.strip()) for line in result.stderr.splitlines() if line.strip()]
        if notes:
            answer["messages"] = notes[:20]
        return json.dumps(answer, ensure_ascii=False)

    return extract_invoice
