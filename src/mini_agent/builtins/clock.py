"""A tool that reports the current time."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from ..tools import Tool, tool


def make_current_time(clock: Callable[[], datetime] | None = None) -> Tool:
    """Create a ``current_time`` tool.

    Args:
        clock: Returns the current time as an aware ``datetime``. Injectable so
            tests can pin the time; defaults to the system clock in UTC.
    """
    now = clock or (lambda: datetime.now(timezone.utc))

    @tool
    def current_time() -> str:
        """Return the current date and time in UTC as an ISO 8601 string with the weekday."""
        moment = now().astimezone(timezone.utc).replace(microsecond=0)
        return f"{moment.isoformat()} ({moment:%A})"

    return current_time
