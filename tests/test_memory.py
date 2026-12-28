"""Tests for conversation memory and its truncation policy."""

from __future__ import annotations

import pytest

from mini_agent.memory import ConversationMemory
from mini_agent.types import Message, ToolCall, ToolResult


def _turn(memory: ConversationMemory, n: int) -> None:
    """Add one assistant tool call and its result."""
    call = ToolCall(f"c{n}", "noop", {})
    memory.add(Message("assistant", f"step {n}", (call,)))
    memory.add(Message("tool", tool_results=(ToolResult(f"c{n}", "noop", f"result {n}"),)))


def test_window_returns_everything_while_under_the_limit() -> None:
    memory = ConversationMemory(max_messages=5)
    memory.add(Message("user", "task"))
    _turn(memory, 1)
    window = memory.window()
    assert window.messages == memory.messages
    assert (window.dropped, window.truncated) == (0, False)


def test_window_keeps_the_task_and_the_most_recent_messages() -> None:
    memory = ConversationMemory(max_messages=5)
    memory.add(Message("user", "task"))
    for n in range(1, 5):
        _turn(memory, n)

    window = memory.window()
    assert [m.role for m in window.messages] == ["user", "assistant", "tool", "assistant", "tool"]
    assert window.messages[0].content == "task"
    assert window.messages[1].content == "step 3"
    assert (window.dropped, window.truncated) == (4, True)
    assert len(memory) == 9  # nothing is deleted from the full history


def test_window_never_starts_with_orphaned_tool_results() -> None:
    memory = ConversationMemory(max_messages=4)
    memory.add(Message("user", "task"))
    for n in range(1, 4):
        _turn(memory, n)

    window = memory.window()
    # The naive tail would be [tool 2, assistant 3, tool 3]; the orphan is dropped.
    assert [m.role for m in window.messages] == ["user", "assistant", "tool"]
    assert window.messages[1].content == "step 3"
    assert window.dropped == 4

    answered = {r.call_id for m in window.messages for r in m.tool_results}
    requested = {c.id for m in window.messages for c in m.tool_calls}
    assert answered == requested


def test_window_always_includes_the_latest_exchange() -> None:
    memory = ConversationMemory(max_messages=2)
    memory.add(Message("user", "task"))
    _turn(memory, 1)
    _turn(memory, 2)
    window = memory.window()
    # Three messages: dropping the exchange would hide the result from the model.
    assert [m.role for m in window.messages] == ["user", "assistant", "tool"]
    assert window.messages[2].tool_results[0].content == "result 2"


def test_window_keeps_the_current_task_when_memory_is_reused() -> None:
    memory = ConversationMemory(max_messages=5)
    memory.add(Message("user", "first task"))
    memory.add(Message("assistant", "first answer"))
    memory.add(Message("user", "second task"))
    for n in range(1, 5):
        _turn(memory, n)

    window = memory.window()
    assert [m.content for m in window.messages if m.role == "user"] == ["first task", "second task"]
    assert [m.role for m in window.messages[2:]] == ["assistant", "tool"]
    assert window.messages[2].content == "step 4"
    assert window.dropped == 7


def test_clear_and_argument_validation() -> None:
    memory = ConversationMemory()
    memory.add(Message("user", "task"))
    memory.clear()
    assert len(memory) == 0
    with pytest.raises(ValueError):
        ConversationMemory(max_messages=1)
