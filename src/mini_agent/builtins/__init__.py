"""Built-in tools that are safe to hand to a model."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from ..tools import ToolRegistry
from .calculator import calculator, evaluate
from .clock import make_current_time
from .files import make_file_reader, make_file_search
from .notes import NotesStore, make_notes_tools

__all__ = [
    "NotesStore",
    "calculator",
    "default_registry",
    "evaluate",
    "make_current_time",
    "make_file_reader",
    "make_file_search",
    "make_notes_tools",
]


def default_registry(
    sandbox: str | Path,
    *,
    notes_path: str | Path | None = None,
    clock: Callable[[], datetime] | None = None,
    include_hidden: bool = False,
) -> ToolRegistry:
    """Return a registry holding every built-in tool.

    Args:
        sandbox: The only directory ``search_files`` and ``read_file`` may read.
        notes_path: Optional JSON file for persisting notes between runs.
        clock: Optional time source for ``current_time``.
        include_hidden: Let the file tools see dotfiles and dot-directories
            such as ``.env`` and ``.git``. Off by default.
    """
    return ToolRegistry(
        [
            calculator,
            make_current_time(clock),
            make_file_search(sandbox, include_hidden=include_hidden),
            make_file_reader(sandbox, include_hidden=include_hidden),
            *make_notes_tools(NotesStore(notes_path)),
        ]
    )
