"""Text search over files in one sandbox directory."""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

from ..tools import Tool, ToolError, tool

MAX_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 200
MAX_RESULTS_LIMIT = 100


def _check_pattern(pattern: str) -> None:
    """Reject glob patterns that try to leave the sandbox."""
    if not pattern.strip():
        raise ToolError("pattern must not be empty")
    for flavour in (PurePosixPath, PureWindowsPath):
        path = flavour(pattern)
        if path.is_absolute() or path.anchor or ".." in path.parts:
            raise ToolError("pattern must be a relative glob inside the sandbox, without '..'")


def make_file_search(sandbox: str | Path) -> Tool:
    """Create a ``search_files`` tool confined to ``sandbox``.

    Every candidate path is resolved (following symlinks) and discarded unless
    it is still inside the sandbox, so neither a crafted pattern nor a symlink
    can make the tool read anything outside it.

    Raises:
        ValueError: if ``sandbox`` is not an existing directory.
    """
    root = Path(sandbox).resolve()
    if not root.is_dir():
        raise ValueError(f"Sandbox directory does not exist: {sandbox}")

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
        _check_pattern(pattern)
        limit = max(1, min(int(max_results), MAX_RESULTS_LIMIT))
        needle = query.casefold()

        matches: list[str] = []
        searched = 0
        for candidate in sorted(root.rglob(pattern)):
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root) or not resolved.is_file():
                continue
            if resolved.stat().st_size > MAX_FILE_BYTES:
                continue
            try:
                text = resolved.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue  # binary or unreadable: skip quietly
            searched += 1
            relative = candidate.relative_to(root).as_posix()
            for number, line in enumerate(text.splitlines(), start=1):
                if needle in line.casefold():
                    matches.append(f"{relative}:{number}: {line.strip()[:MAX_LINE_CHARS]}")
                    if len(matches) >= limit:
                        return "\n".join(matches)

        if not matches:
            return f"No matches for {query!r} in {searched} file(s)."
        return "\n".join(matches)

    return search_files
