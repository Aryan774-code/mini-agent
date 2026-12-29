"""Running the agent from another program: one call in, one JSON-ready dict out.

``mini-agent run --json`` prints exactly what :func:`result_to_dict` returns,
and :func:`run_task` is the same thing for people who would rather import than
start a process. The shape is documented in ``docs/integration.md`` and does
not change within one ``schema_version``.
"""

from __future__ import annotations

from typing import Any, Literal

from .agent import DEFAULT_SYSTEM_PROMPT, Agent, AgentResult
from .approval import Approver, Decision
from .memory import ConversationMemory
from .models.base import Model
from .tools import ToolRegistry
from .types import ToolCall

#: Version of the JSON shape. It changes only when a field is removed or changes meaning.
SCHEMA_VERSION = 1

ApprovalPolicy = Literal["deny", "allow"]


def deny_all(call: ToolCall) -> Decision:
    """Approver that refuses every call that needs approval."""
    return Decision(False, "the approval policy is 'deny'")


def allow_all(call: ToolCall) -> Decision:
    """Approver that lets every call that needs approval run."""
    return Decision(True, "the approval policy is 'allow'")


def approver_for(policy: str) -> Approver:
    """Return the approver for a policy name: ``"deny"`` or ``"allow"``.

    Raises:
        ValueError: for any other name, so a typo cannot approve anything.
    """
    if policy == "deny":
        return deny_all
    if policy == "allow":
        return allow_all
    raise ValueError(f"Unknown approval policy {policy!r}: use 'deny' or 'allow'")


def _whole_numbers(usage: dict[str, int]) -> dict[str, int]:
    """Usage counts with ``input_tokens`` and ``output_tokens`` always present."""
    return {"input_tokens": 0, "output_tokens": 0, **usage}


def result_to_dict(result: AgentResult, *, model: str | None = None) -> dict[str, Any]:
    """Return one run as plain JSON-serialisable data.

    Args:
        result: What :meth:`Agent.run` returned.
        model: A label for the model that was used, for example ``"scripted"``.

    The keys are ``schema_version``, ``ok``, ``answer``, ``stop_reason``,
    ``steps``, ``tool_calls``, ``usage``, ``error``, ``model`` and ``trace``.
    """
    calls: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for event in result.trace.events:
        data = event.data
        if event.kind == "tool_call":
            entry = {
                "step": event.step,
                "id": data["id"],
                "name": data["name"],
                "arguments": data["arguments"],
                "approved": None,
                "is_error": None,
                "content": None,
                "duration_s": None,
            }
            calls[data["id"]] = entry
            ordered.append(entry)
        elif event.kind == "approval" and data["id"] in calls:
            calls[data["id"]]["approved"] = data["approved"]
        elif event.kind == "tool_result" and data["id"] in calls:
            entry = calls[data["id"]]
            entry["is_error"] = data["is_error"]
            entry["content"] = data["content"]
            if event.duration is not None:
                entry["duration_s"] = round(event.duration, 6)
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": result.ok,
        "answer": result.output,
        "stop_reason": result.stopped,
        "steps": result.steps,
        "tool_calls": ordered,
        "usage": _whole_numbers(result.usage),
        "error": result.error,
        "model": model,
        "trace": result.trace.to_dict(),
    }


def run_task(
    task: str,
    model: Model,
    registry: ToolRegistry | None = None,
    *,
    approve: ApprovalPolicy | Approver = "deny",
    system: str = DEFAULT_SYSTEM_PROMPT,
    max_steps: int = 8,
    max_messages: int = 40,
    parallel_tools: int = 1,
    model_label: str | None = None,
) -> dict[str, Any]:
    """Run ``task`` once, never asking anyone anything, and return the result as a dict.

    Args:
        task: What the agent should do.
        model: Anything with a ``generate`` method, for example a ``ScriptedModel``.
        registry: The tools the model may call. Defaults to none.
        approve: What happens to calls of tools that need approval: ``"deny"``
            (the default), ``"allow"``, or your own approver function.
        system: System prompt.
        max_steps: Maximum number of model calls.
        max_messages: Messages sent to the model on each step.
        parallel_tools: How many tool calls of one turn may run at once.
        model_label: Put in the result as ``model``; defaults to the class name.

    Returns:
        The same dict that ``mini-agent run --json`` prints; see
        :func:`result_to_dict`.

    Raises:
        ValueError: for an unknown policy name or an out-of-range limit.
        KeyboardInterrupt: if the run is interrupted.
    """
    approver = approver_for(approve) if isinstance(approve, str) else approve
    agent = Agent(
        model,
        registry,
        system=system,
        max_steps=max_steps,
        memory=ConversationMemory(max_messages),
        approver=approver,
        parallel_tools=parallel_tools,
    )
    label = model_label if model_label is not None else type(model).__name__
    return result_to_dict(agent.run(task), model=label)
