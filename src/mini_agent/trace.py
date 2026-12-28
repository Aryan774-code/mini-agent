"""A step-by-step record of what an agent run did."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

EventKind = Literal["task", "model", "tool_call", "approval", "tool_result", "error", "finish"]


@dataclass(frozen=True)
class TraceEvent:
    """One thing that happened during a run."""

    step: int
    kind: EventKind
    data: dict[str, Any]


@dataclass
class Trace:
    """An ordered list of :class:`TraceEvent` objects with two renderings."""

    events: list[TraceEvent] = field(default_factory=list)

    def add(self, step: int, kind: EventKind, **data: Any) -> None:
        """Append an event."""
        self.events.append(TraceEvent(step, kind, data))

    def of_kind(self, kind: EventKind) -> list[TraceEvent]:
        """Return the events of one kind, in order."""
        return [event for event in self.events if event.kind == kind]

    def to_dict(self) -> list[dict[str, Any]]:
        """Return the trace as plain JSON-serialisable data."""
        return [{"step": e.step, "kind": e.kind, **e.data} for e in self.events]

    def render(self) -> str:
        """Return a human-readable transcript of the run."""
        lines: list[str] = []
        current_step = 0
        for event in self.events:
            data = event.data
            if event.kind == "task":
                lines.append(f"Task: {data['task']}")
                continue
            if event.kind == "finish":
                lines.append("")
                lines.append(f"Finished: {data['stopped']} after {data['steps']} step(s)")
                if data.get("usage"):
                    usage = ", ".join(f"{k}={v}" for k, v in sorted(data["usage"].items()))
                    lines.append(f"Usage: {usage}")
                lines.append(f"Final answer: {data['output'] or '(none)'}")
                continue
            if event.step != current_step:
                current_step = event.step
                lines.append("")
                lines.append(f"[step {current_step}]")
            if event.kind == "model":
                if data.get("dropped"):
                    lines.append(f"  (memory: {data['dropped']} older message(s) not sent)")
                if data.get("text"):
                    lines.append(f"  model:  {data['text']}")
                elif not data.get("tool_calls"):
                    lines.append("  model:  (empty response)")
            elif event.kind == "tool_call":
                arguments = json.dumps(data["arguments"], ensure_ascii=False)
                lines.append(f"  call:   {data['name']}({arguments})")
            elif event.kind == "approval":
                verdict = "approved" if data["approved"] else "denied"
                reason = f" ({data['reason']})" if data["reason"] else ""
                lines.append(f"  approval: {verdict}{reason}")
            elif event.kind == "tool_result":
                label = "error: " if data["is_error"] else "result:"
                body = str(data["content"]).replace("\n", "\n          ")
                lines.append(f"  {label} {body}")
            elif event.kind == "error":
                lines.append(f"  error:  {data['message']}")
        return "\n".join(lines)
