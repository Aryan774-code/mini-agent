"""Searching and reading text files in one sandbox directory."""

from __future__ import annotations

import fnmatch
import os
import re
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

from ..tools import Tool, ToolError, output_limit, tool

MAX_FILE_BYTES = 1_000_000
MAX_LINE_CHARS = 200
MAX_RESULTS_LIMIT = 100
#: Below the registry's default output limit, so ``read_file`` can say where to continue.
MAX_READ_CHARS = 3500
#: More than the longest header of ``read_file`` takes, without the path.
_HEADER_ROOM = 130
#: ``search_files`` stops after reading this many files, however many match the glob.
MAX_FILES_SCANNED = 2000
_CUT = "..."
_WINDOWS = os.name == "nt"
#: How Windows marks a junction, and a disk that is mounted in a folder.
_MOUNT_POINT = 0xA0000003


def is_hidden(relative: Path | PurePosixPath) -> bool:
    """True if any part of a sandbox-relative path starts with a dot (``.env``, ``.git/``)."""
    return any(part.startswith(".") for part in relative.parts)


class Sandbox:
    """The path checks shared by every tool that touches files.

    Paths are resolved (following symlinks) and refused unless the result is
    still inside the sandbox, so neither a crafted path nor a symlink can make
    a tool read anything outside it.

    Dotfiles and anything inside a dot-directory (``.env``, ``.git/config``,
    ``.ssh/``) are refused as well, because that is where credentials usually
    live. Pass ``include_hidden=True`` to allow them.

    Raises:
        ValueError: if ``directory`` is not an existing directory.
    """

    def __init__(self, directory: str | Path, *, include_hidden: bool = False) -> None:
        self.include_hidden = include_hidden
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
            # Checked on the path as given and on what it resolves to, so a
            # visible symlink cannot be used to reach a hidden file.
            if not self.include_hidden and (
                is_hidden(resolved.relative_to(self.root)) or self._hidden_as_given(candidate)
            ):
                raise ToolError("hidden files (names starting with '.') are not available")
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

    def _hidden_as_given(self, candidate: Path) -> bool:
        try:
            return is_hidden(candidate.relative_to(self.root))
        except ValueError:  # not written relative to the root; the resolved check covers it
            return False


def _fitted(matches: list[str], note: str, capped: str) -> str:
    """``matches`` and ``note`` as one result, with no more matches than the registry lets through.

    The registry cuts a result that is too long at its end, which is where the
    note is. So matches are left out here, as whole lines, and the note says so.
    """
    text = "\n".join([*matches, note] if note else matches)
    if len(text) <= output_limit():
        return text

    def full(count: int) -> str:
        return (
            f"(Stopped after {count} matching lines because the result is full; there are more. "
            f"Use a narrower query or pattern.{' ' + capped if capped else ''})"
        )

    room = output_limit() - len(full(len(matches)))
    shown: list[str] = []
    for match in matches:
        room -= len(match) + 1
        if room < 0:
            break
        shown.append(match)
    return "\n".join([*shown, full(len(shown))])


def _around(line: str, needle: str) -> str:
    """``line`` without the space around it, or the part of it that shows ``needle``.

    The part has at most ``MAX_LINE_CHARS`` characters, with dots where
    something was cut off. ``needle`` is casefolded and found in ``line``.
    """
    text = line.strip()
    if len(text) <= MAX_LINE_CHARS:
        return text
    found = line.casefold().index(needle)
    start = _before_folding(line, found)
    end = _before_folding(line, found + len(needle) - 1) + 1
    indent = len(line) - len(line.lstrip())
    start, end = max(0, start - indent), min(len(text), end - indent)

    room = MAX_LINE_CHARS - len(_CUT)
    if end <= room:
        return text[:room] + _CUT
    if start >= len(text) - room:
        return _CUT + text[-room:]
    room -= len(_CUT)
    start -= max(0, (room - (end - start)) // 2)  # of a match that is too long, the beginning
    return _CUT + text[start : start + room] + _CUT


def _before_folding(line: str, position: int) -> int:
    """Where the character at ``position`` of ``line.casefold()`` is in ``line``.

    Folding makes some characters longer (the German sharp s becomes "ss"), none shorter.
    """
    low, high = 0, len(line) - 1
    while low < high:
        middle = (low + high) // 2
        if len(line[: middle + 1].casefold()) > position:
            high = middle
        else:
            low = middle + 1
    return low


_BAD_RECURSIVE = re.compile(r"[^/\\]\*\*|\*\*[^/\\]")


def _is_folder(entry: os.DirEntry[str]) -> bool:
    """True for a folder that is really here, not a symlink or a junction to one.

    ``DirEntry.is_junction`` only exists since Python 3.12.
    """
    if not entry.is_dir(follow_symlinks=False):
        return False
    status = entry.stat(follow_symlinks=False)
    return getattr(status, "st_reparse_tag", 0) != _MOUNT_POINT


def _name_test(part: str) -> Callable[[os.DirEntry[str]], bool]:
    """Whether the name of a folder entry matches one component of a glob."""
    if _WINDOWS or any(char in part for char in "*?["):
        regex = re.compile(fnmatch.translate(part), re.IGNORECASE if _WINDOWS else 0)
        return lambda entry: regex.match(entry.name) is not None

    def plain(name: str) -> str:
        return unicodedata.normalize("NFC", name).casefold()

    def same(entry: os.DirEntry[str]) -> bool:
        if entry.name == part:
            return True
        if plain(entry.name) != plain(part):
            return False
        try:  # most Macs ignore case, and how an accent is stored: then it is the same file
            return os.path.samefile(entry.path, os.path.join(os.path.dirname(entry.path), part))
        except OSError:
            return False

    return same


def _walk(root: Path, pattern: str, *, hidden: bool) -> Iterator[Path]:
    """The files below ``root`` that match ``pattern`` at any depth, each of them once.

    ``Path.rglob`` is not used: it goes through junctions, and for a pattern
    such as ``*/*`` through symlinks as well, so a folder linked into itself is
    read over and over. This enters no linked folder, and no hidden one unless
    ``hidden`` is set. A folder that cannot be read is left out.
    """
    parts = PurePath(pattern).parts
    tests = [None if part == "**" else _name_test(part) for part in ("**", *parts)]
    if not parts:  # "." is everything, like "**"
        tests = [None]
    # Where the "**" at the end of the pattern begins, which takes files as well.
    rest = max((index + 1 for index, test in enumerate(tests) if test is not None), default=0)

    def opened(positions: set[int]) -> set[int]:
        """``positions`` in the pattern, and those behind a ``**``, which may stand for nothing."""
        result: set[int] = set()
        for position in positions:
            result.add(position)
            while position < len(tests) and tests[position] is None:
                position += 1
                result.add(position)
        return result

    waiting = [(str(root), opened({0}))]
    while waiting:
        folder, positions = waiting.pop()
        try:
            with os.scandir(folder) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
        except OSError:
            continue
        below = []
        for entry in entries:
            if not hidden and entry.name.startswith("."):
                continue
            reached: set[int] = set()
            whole = False  # the pattern ends here
            for position in positions:
                if position == len(tests):
                    continue
                test = tests[position]
                if test is None:
                    reached.add(position)
                    whole = whole or position >= rest
                elif test(entry):
                    reached.add(position + 1)
                    whole = whole or position + 1 == len(tests)
            if not reached:
                continue
            try:
                if _is_folder(entry):
                    below.append((entry.path, opened(reached)))
                elif whole and entry.is_file():
                    yield Path(entry.path)
            except OSError:
                continue
        waiting.extend(reversed(below))


def make_file_search(
    sandbox: str | Path, *, include_hidden: bool = False, max_files: int = MAX_FILES_SCANNED
) -> Tool:
    """Create a ``search_files`` tool confined to ``sandbox``.

    Args:
        sandbox: The only directory the tool may read.
        include_hidden: Also search dotfiles and dot-directories. Off by default.
        max_files: Stop after reading this many files.

    Raises:
        ValueError: if ``sandbox`` is not an existing directory, or ``max_files`` is below 1.
    """
    if max_files < 1:
        raise ValueError("max_files must be at least 1")
    box = Sandbox(sandbox, include_hidden=include_hidden)

    def candidates(pattern: str) -> tuple[list[Path], bool]:
        """Up to ``max_files`` files matching ``pattern``, and whether there were more."""
        if _BAD_RECURSIVE.search(pattern):
            raise ToolError("pattern: '**' must be a whole path component, as in '**/*.txt'")
        if pattern.endswith(("/", os.sep)):  # only folders, and these are not searched
            return [], False
        found: list[Path] = []
        for candidate in _walk(box.root, pattern, hidden=box.include_hidden):
            if len(found) >= max_files:
                return sorted(found), True
            found.append(candidate)
        return sorted(found), False

    @tool
    def search_files(query: str, pattern: str = "*", max_results: int = 20) -> str:
        """Search text files in the sandbox directory for a case-insensitive substring.

        Returns matching lines as "path:line: text". A last line in brackets
        says so when there are more than max_results, or more than fit into
        one result. Hidden files and directories (names starting with ".")
        are not searched unless the tool was set up to include them.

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

        files, more = candidates(pattern)
        capped = f"Stopped after {max_files} files; use a narrower pattern." if more else ""
        matches: list[str] = []
        searched = 0
        for candidate in files:
            try:
                lines = box.read_lines(candidate)
            except ToolError:
                continue  # outside, too large, binary or unreadable: skip quietly
            searched += 1
            relative = candidate.relative_to(box.root).as_posix()
            for number, line in enumerate(lines, start=1):
                if needle not in line.casefold():
                    continue
                if len(matches) == limit:  # one more than asked for: say so, or the list looks complete
                    note = f"Stopped after {limit} matching lines; there are more. Use "
                    if limit < MAX_RESULTS_LIMIT:
                        note += f"a larger max_results (up to {MAX_RESULTS_LIMIT}) or "
                    note += "a narrower query." + (f" {capped}" if capped else "")
                    return _fitted(matches, f"({note})", capped)
                matches.append(f"{relative}:{number}: {_around(line, needle)}")

        if not matches:
            return f"No matches for {query!r} in {searched} file(s).{' ' + capped if capped else ''}"
        return _fitted(matches, f"({capped})" if capped else "", capped)

    return search_files


def make_file_reader(sandbox: str | Path, *, include_hidden: bool = False) -> Tool:
    """Create a ``read_file`` tool confined to ``sandbox``.

    Args:
        sandbox: The only directory the tool may read.
        include_hidden: Also allow dotfiles and files in dot-directories. Off by default.

    Raises:
        ValueError: if ``sandbox`` is not an existing directory.
    """
    box = Sandbox(sandbox, include_hidden=include_hidden)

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

        # The header has to be true after the registry's cut as well, so a long
        # path or a small ``max_output_chars`` makes the page shorter.
        page = max(1, min(MAX_READ_CHARS, output_limit() - len(path) - _HEADER_ROOM))
        wanted = lines[start_line - 1 : end_line]
        shown: list[str] = []
        size = 0
        for line in wanted:
            size += len(line) + 1
            if size > page:
                break
            shown.append(line)
        notes = []
        if not shown:  # even one line is too long: cut it rather than return nothing
            shown = [wanted[0][:page]]
            notes.append(f"line cut from {len(wanted[0])} to {page} characters")
        last = start_line + len(shown) - 1
        if len(shown) < len(wanted):
            notes.append(f"continue with start_line={last + 1}")
        suffix = f" ({'; '.join(notes)})" if notes else ""
        return "\n".join([f"{path}: lines {start_line}-{last} of {total}{suffix}", *shown])

    return read_file
