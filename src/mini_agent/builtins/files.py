"""Searching and reading text files in one sandbox directory."""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

from ..tools import Tool, ToolError, tool

MAX_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 200
MAX_RESULTS_LIMIT = 100
#: Below the registry's default output limit, so ``read_file`` can say where to continue.
MAX_READ_CHARS = 3500


class Sandbox:
    """The path checks shared by every tool that touches files.

    Paths are resolved (following symlinks) and refused unless the result is
    still inside the sandbox, so neither a crafted path nor a symlink can make
    a tool read anything outside it.

    Raises:
        ValueError: if ``directory`` is not an existing directory.
    """

    def __init__(self, directory: str | Path) -> None:
        self.root = Path(directory).resolve()
        if not self.root.is_dir():
            raise ValueError(f"Sandbox directory does not exist: {directory}")

    @staticmethod
    def check_relative(value: str, name: str, kind: str) -> None:
        """Reject a path or glob that is absolute or contains ``..`` on any platform."""
        if not value.strip():
            raise ToolError(f"{name} must not be empty")
        for flavour in (PurePosixPath, PureWindowsPath):
            path = flavour(value)
            if path.is_absolute() or path.anchor or ".." in path.parts:
                raise ToolError(f"{name} must be a relative {kind} inside the sandbox, without '..'")

    def read_lines(self, candidate: Path) -> list[str]:
        """Return the lines of a UTF-8 text file inside the sandbox.

        Raises:
            ToolError: saying why the file was refused. The message never
                contains the absolute path.
        """
        try:
            resolved = candidate.resolve()
            if not resolved.is_relative_to(self.root):
                raise ToolError("it is outside the sandbox")
            if not resolved.is_file():
                raise ToolError("no such file")
            with resolved.open("rb") as handle:
                data = handle.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            raise ToolError(exc.strerror or "it cannot be read") from exc
        except (RuntimeError, ValueError) as exc:  # symlink loop (Python < 3.13), null byte
            raise ToolError("it is not a usable path") from exc
        if len(data) > MAX_FILE_BYTES:
            raise ToolError(f"it is larger than {MAX_FILE_BYTES} bytes")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ToolError("it is not UTF-8 text") from exc
        # Not splitlines(): that also splits on form feeds and other characters
        # which editors do not count as line breaks.
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if lines[-1] == "":
            lines.pop()
        return lines


def make_file_search(sandbox: str | Path) -> Tool:
    """Create a ``search_files`` tool confined to ``sandbox``.

    Raises:
        ValueError: if ``sandbox`` is not an existing directory.
    """
    box = Sandbox(sandbox)

    @tool
    def search_files(query: str, pattern: str = "*", max_results: int = 20) -> str:
        """Search text files in the sandbox directory for a case-insensitive substring.

        Returns matching lines as "path:line: text".

        Args:
            query: Text to look for.
            pattern: Glob selecting which files to search, for example "*.txt".
            max_results: Maximum number of matching lines to return (1-100).
        """
        if not query.strip():
            raise ToolError("query must not be empty")
        box.check_relative(pattern, "pattern", "glob")
        limit = max(1, min(int(max_results), MAX_RESULTS_LIMIT))
        needle = query.casefold()

        matches: list[str] = []
        searched = 0
        for candidate in sorted(box.root.rglob(pattern)):
            try:
                lines = box.read_lines(candidate)
            except ToolError:
                continue  # outside, too large, binary or unreadable: skip quietly
            searched += 1
            relative = candidate.relative_to(box.root).as_posix()
            for number, line in enumerate(lines, start=1):
                if needle in line.casefold():
                    matches.append(f"{relative}:{number}: {line.strip()[:MAX_LINE_CHARS]}")
                    if len(matches) >= limit:
                        return "\n".join(matches)

        if not matches:
            return f"No matches for {query!r} in {searched} file(s)."
        return "\n".join(matches)

    return search_files


def make_file_reader(sandbox: str | Path) -> Tool:
    """Create a ``read_file`` tool confined to ``sandbox``.

    Raises:
        ValueError: if ``sandbox`` is not an existing directory.
    """
    box = Sandbox(sandbox)

    @tool
    def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
        """Read a text file in the sandbox directory, or a range of its lines.

        The first line of the result says which lines follow, and where to
        continue when the file is too long to return at once.

        Args:
            path: File path relative to the sandbox, for example "notes/shipping.md".
            start_line: First line to return, counting from 1.
            end_line: Last line to return, inclusive. Omit to read to the end.
        """
        box.check_relative(path, "path", "path")
        if start_line < 1:
            raise ToolError("start_line must be at least 1")
        if end_line is not None and end_line < start_line:
            raise ToolError("end_line must not be before start_line")
        try:
            lines = box.read_lines(box.root / path)
        except ToolError as exc:
            raise ToolError(f"Cannot read {path!r}: {exc}") from exc

        total = len(lines)
        if total == 0:
            return f"{path}: empty file"
        if start_line > total:
            raise ToolError(f"start_line {start_line} is past the end: {path!r} has {total} line(s)")

        wanted = lines[start_line - 1 : end_line]
        shown: list[str] = []
        size = 0
        for line in wanted:
            size += len(line) + 1
            if size > MAX_READ_CHARS:
                break
            shown.append(line)
        notes = []
        if not shown:  # even one line is too long: cut it rather than return nothing
            shown = [wanted[0][:MAX_READ_CHARS]]
            notes.append(f"line cut from {len(wanted[0])} to {MAX_READ_CHARS} characters")
        last = start_line + len(shown) - 1
        if len(shown) < len(wanted):
            notes.append(f"continue with start_line={last + 1}")
        suffix = f" ({'; '.join(notes)})" if notes else ""
        return "\n".join([f"{path}: lines {start_line}-{last} of {total}{suffix}", *shown])

    return read_file
