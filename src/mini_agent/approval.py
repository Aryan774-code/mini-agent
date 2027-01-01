"""Asking a human (or a policy) before selected tool calls run.

A tool marked ``requires_approval`` only runs after an *approver* says yes. The
rule is to fail closed: no approver, an approver that raises, or an answer that
is not clearly "yes" all count as a denial.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .types import ToolCall


@dataclass(frozen=True)
class Decision:
    """The answer to one approval request. ``reason`` is shown to the model."""

    approved: bool
    reason: str = ""


#: Receives the pending call and answers ``True``/``False`` or a :class:`Decision`.
Approver = Callable[[ToolCall], bool | Decision]


def failures() -> tuple[type[BaseException], ...]:
    """What a tool or an approver may raise without ending the run. ``KeyboardInterrupt`` is not in it.

    A function, because only code that failed needs asyncio, which is slow to import.
    """
    from asyncio import CancelledError

    return (Exception, SystemExit, CancelledError)


def decide(call: ToolCall, approver: Approver | None) -> Decision:
    """Ask ``approver`` about ``call``. Only Ctrl-C gets through; anything unclear is a denial."""
    if approver is None:
        return Decision(False, "no approver is configured")
    try:
        answer = approver(call)
    except failures() as exc:  # a broken approver must not let the call through
        return Decision(False, f"the approver failed: {type(exc).__name__}: {exc}")
    if isinstance(answer, Decision):
        # Only a real True counts, so Decision("no") cannot approve by being truthy.
        return answer if answer.approved is True else Decision(False, answer.reason)
    return Decision(answer is True)
