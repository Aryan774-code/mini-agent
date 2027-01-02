"""A step-by-step record of what an agent run did."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .approval import failures

EventKind = Literal["task", "model", "tool_call", "approval", "tool_result", "error", "finish"]

# Characters that can move the cursor, recolour or re-order text on a terminal:
# C0 controls except newline and tab, DEL, C1 controls, the line and paragraph
# separators and the bidirectional overrides.
_UNSAFE = {
    **{code: f"\\x{code:02x}" for code in range(0x20) if code not in (0x09, 0x0A)},
    **{code: f"\\x{code:02x}" for code in range(0x7F, 0xA0)},
    **{code: f"\\u{code:04x}" for code in (0x2028, 0x2029)},
    **{code: f"\\u{code:04x}" for code in range(0x202A, 0x202F)},
    **{code: f"\\u{code:04x}" for code in range(0x2066, 0x206A)},
}


def escape_control(text: object) -> str:
    """Return ``text`` with terminal control characters shown as ``\\xNN`` escapes.

    Newlines and tabs are kept. Everything else in the C0 and C1 ranges, DEL
    and the Unicode bidirectional overrides is replaced, so text taken from a
    model or a tool cannot clear the screen, hide output or rewrite earlier
    lines when the trace is printed.
    """
    return str(text).translate(_UNSAFE)


def _one_line(text: object) -> str:
    """Like :func:`escape_control`, and line breaks are escaped as well."""
    return escape_control(text).replace("\n", "\\n")


def _block(text: object, indent: str) -> str:
    """Escaped text whose continuation lines are indented under the first."""
    return escape_control(text).replace("\n", "\n" + indent)


@dataclass(frozen=True)
class TraceEvent:
    """One thing that happened during a run.

    ``timestamp`` is the wall-clock time (seconds since the epoch) at which the
    event was recorded. ``duration`` is how long the model call or tool call
    behind the event took, in seconds, where that applies.
    """

    step: int
    kind: EventKind
    data: dict[str, Any]
    timestamp: float = 0.0
    duration: float | None = None

    def to_record(self) -> dict[str, Any]:
        """The event as JSON-serialisable data, including its time and duration."""
        moment = datetime.fromtimestamp(self.timestamp, tz=UTC)
        record: dict[str, Any] = {
            "time": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "step": self.step,
            "kind": self.kind,
        }
        if self.duration is not None:
            record["duration_s"] = round(self.duration, 6)
        return {**record, **self.data}


def render_event(event: TraceEvent, previous_step: int = 0) -> list[str]:
    """Return the transcript lines for one event.

    ``previous_step`` is the step of the event rendered before this one; a
    ``[step N]`` heading is added when the step changes. Control characters in
    anything that came from the task, the model or a tool are escaped.
    """
    data = event.data
    lines: list[str] = []
    if event.kind == "task":
        return [f"Task: {_block(data['task'], '      ')}"]
    if event.kind == "finish":
        lines.append("")
        lines.append(f"Finished: {_one_line(data['stopped'])} after {data['steps']} step(s)")
        if data.get("usage"):
            usage = ", ".join(f"{_one_line(k)}={v}" for k, v in sorted(data["usage"].items()))
            lines.append(f"Usage: {usage}")
        lines.append(f"Final answer: {_block(data['output'] or '(none)', '              ')}")
        return lines
    if event.step != previous_step:
        lines.append("")
        lines.append(f"[step {event.step}]")
    if event.kind == "model":
        if data.get("dropped"):
            lines.append(f"  (memory: {data['dropped']} older message(s) not sent)")
        if data.get("text"):
            lines.append(f"  model:  {_block(data['text'], '          ')}")
        elif not data.get("tool_calls"):
            lines.append("  model:  (empty response)")
    elif event.kind == "tool_call":
        arguments = json.dumps(data["arguments"], ensure_ascii=False)
        lines.append(f"  call:   {_one_line(data['name'])}({_one_line(arguments)})")
    elif event.kind == "approval":
        verdict = "approved" if data["approved"] else "denied"
        reason = f" ({_one_line(data['reason'])})" if data["reason"] else ""
        lines.append(f"  approval: {verdict}{reason}")
    elif event.kind == "tool_result":
        label = "error: " if data["is_error"] else "result:"
        lines.append(f"  {label} {_block(data['content'], '          ')}")
    elif event.kind == "error":
        lines.append(f"  error:  {_block(data['message'], '          ')}")
    return lines


@dataclass
class Trace:
    """An ordered list of :class:`TraceEvent` objects with several renderings.

    Args:
        events: Events to start from.
        on_event: Called with each event as soon as it is recorded, so a caller
            can show progress while the run is still going. An exception raised
            by the hook, ``asyncio.CancelledError`` included, is swallowed: a
            broken display must not stop the run. ``KeyboardInterrupt`` and
            ``SystemExit`` are not.
        clock: Source of event timestamps (seconds since the epoch).
    """

    events: list[TraceEvent] = field(default_factory=list)
    on_event: Callable[[TraceEvent], None] | None = field(default=None, repr=False, compare=False)
    clock: Callable[[], float] = field(default=time.time, repr=False, compare=False)

    def add(
        self, step: int, kind: EventKind, *, duration: float | None = None, **data: Any
    ) -> TraceEvent:
        """Append an event, tell the ``on_event`` hook about it, and return it."""
        event = TraceEvent(step, kind, data, self.clock(), duration)
        self.events.append(event)
        if self.on_event is not None:
            try:
                self.on_event(event)
            except failures(exits=False):  # see the class docstring
                pass
        return event

    def of_kind(self, kind: EventKind) -> list[TraceEvent]:
        """Return the events of one kind, in order."""
        return [event for event in self.events if event.kind == kind]

    def to_dict(self) -> list[dict[str, Any]]:
        """Return the trace as plain JSON-serialisable data, without timings."""
        return [{"step": e.step, "kind": e.kind, **e.data} for e in self.events]

    def to_records(self) -> list[dict[str, Any]]:
        """Like :meth:`to_dict`, with a ``time`` and, where known, a ``duration_s`` per event."""
        return [event.to_record() for event in self.events]

    def to_jsonl(self) -> str:
        """Return the trace as JSON Lines: one :meth:`TraceEvent.to_record` per line."""
        return "".join(json.dumps(record, default=str) + "\n" for record in self.to_records())

    def write_jsonl(self, path: str | Path) -> None:
        """Write :meth:`to_jsonl` to ``path``, replacing the file."""
        # newline="\n": the same bytes on every platform, as --trace-out writes them.
        Path(path).write_text(self.to_jsonl(), encoding="utf-8", newline="\n")

    def render(self) -> str:
        """Return a human-readable transcript of the run."""
        lines: list[str] = []
        previous_step = 0
        for event in self.events:
            lines.extend(render_event(event, previous_step))
            if event.kind not in ("task", "finish"):
                previous_step = event.step
        return "\n".join(lines)
