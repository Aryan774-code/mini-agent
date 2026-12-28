"""A tiny notes store the agent can write to and read from."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from ..tools import Tool, ToolError, tool

MAX_NOTE_CHARS = 2000


@dataclass(frozen=True)
class Note:
    """One saved note."""

    id: int
    text: str


class NotesStore:
    """Numbered notes, kept in memory and optionally mirrored to a JSON file.

    Args:
        path: File to load from and save to. ``None`` keeps notes in memory only.

    Raises:
        ValueError: if ``path`` exists but is not a readable notes file.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else None
        self._notes: list[Note] = []
        self._lock = threading.Lock()  # tools may run in parallel
        if self._path is not None and self._path.exists():
            try:
                # utf-8-sig: Windows editors often save "UTF-8 with BOM".
                raw = json.loads(self._path.read_text(encoding="utf-8-sig"))
                self._notes = [Note(int(item["id"]), str(item["text"])) for item in raw]
            except OSError as exc:
                reason = exc.strerror or type(exc).__name__
                raise ValueError(f"Cannot read notes file {str(path)!r}: {reason}") from exc
            except (ValueError, TypeError, KeyError, RecursionError) as exc:
                raise ValueError(f"{str(path)!r} is not a valid notes file") from exc

    def __len__(self) -> int:
        return len(self._notes)

    def add(self, text: str) -> Note:
        """Save a note and return it with its new ID."""
        text = text.strip()
        if not text:
            raise ToolError("A note cannot be empty")
        if len(text) > MAX_NOTE_CHARS:
            raise ToolError(f"A note cannot be longer than {MAX_NOTE_CHARS} characters")
        with self._lock:
            note = Note(max((n.id for n in self._notes), default=0) + 1, text)
            self._save([*self._notes, note])
            self._notes.append(note)
            return note

    def all(self) -> list[Note]:
        """Return every note, oldest first."""
        return list(self._notes)

    def search(self, query: str) -> list[Note]:
        """Return notes containing ``query``, ignoring case."""
        needle = query.casefold()
        return [note for note in self._notes if needle in note.text.casefold()]

    def _save(self, notes: list[Note]) -> None:
        if self._path is None:
            return
        payload = json.dumps([asdict(note) for note in notes], indent=2, ensure_ascii=False)
        # Encode before opening: opening truncates the file, so a failure after
        # that point would lose every note already saved.
        try:
            data = (payload + "\n").encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ToolError("The note contains characters that cannot be stored") from exc
        # Written to a temporary file beside the target and moved into place, so
        # a crash or a full disk part-way through leaves the old notes intact.
        # The error message leaves the path out: the model has no use for it.
        temporary: str | None = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                dir=self._path.parent, prefix=f".{self._path.name}.", suffix=".tmp"
            )
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            os.replace(temporary, self._path)
        except OSError as exc:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
            reason = exc.strerror or type(exc).__name__
            raise ToolError(f"The note could not be saved: {reason}") from exc


def _format(notes: list[Note], empty: str) -> str:
    return "\n".join(f"{note.id}. {note.text}" for note in notes) if notes else empty


def make_notes_tools(store: NotesStore) -> list[Tool]:
    """Create ``add_note``, ``list_notes`` and ``search_notes`` tools bound to ``store``."""

    @tool
    def add_note(text: str) -> str:
        """Save a short note for later.

        Args:
            text: What to remember.
        """
        return f"Saved note {store.add(text).id}."

    @tool
    def list_notes() -> str:
        """List every saved note with its number."""
        return _format(store.all(), "No notes yet.")

    @tool
    def search_notes(query: str) -> str:
        """Find saved notes containing some text, ignoring case.

        Args:
            query: Text to look for.
        """
        if not query.strip():
            raise ToolError("query must not be empty")
        return _format(store.search(query), f"No notes match {query!r}.")

    return [add_note, list_notes, search_notes]
