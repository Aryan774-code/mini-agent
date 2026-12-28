"""A tiny notes store the agent can write to and read from."""

from __future__ import annotations

import json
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
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else None
        self._notes: list[Note] = []
        if self._path is not None and self._path.exists():
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            self._notes = [Note(int(item["id"]), str(item["text"])) for item in raw]

    def __len__(self) -> int:
        return len(self._notes)

    def add(self, text: str) -> Note:
        """Save a note and return it with its new ID."""
        text = text.strip()
        if not text:
            raise ToolError("A note cannot be empty")
        if len(text) > MAX_NOTE_CHARS:
            raise ToolError(f"A note cannot be longer than {MAX_NOTE_CHARS} characters")
        note = Note(max((n.id for n in self._notes), default=0) + 1, text)
        self._notes.append(note)
        self._save()
        return note

    def all(self) -> list[Note]:
        """Return every note, oldest first."""
        return list(self._notes)

    def search(self, query: str) -> list[Note]:
        """Return notes containing ``query``, ignoring case."""
        needle = query.casefold()
        return [note for note in self._notes if needle in note.text.casefold()]

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([asdict(note) for note in self._notes], indent=2, ensure_ascii=False)
        self._path.write_text(payload + "\n", encoding="utf-8")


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
