"""Tests for the Anthropic adapter.

No test here touches the network: the adapter is given a stub client that
records the keyword arguments it would have sent to the Messages API and
replays canned responses.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from mini_agent import Agent, ConversationMemory, ToolRegistry, tool
from mini_agent.models import ModelError
from mini_agent.models.anthropic import AnthropicModel
from mini_agent.types import Message, ModelRequest, ToolCall, ToolResult


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


class StubClient:
    """Stands in for ``anthropic.Anthropic``; ``messages.create`` pops canned replies."""

    def __init__(self, *responses: Any) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs: Any) -> Any:
        # Snapshot the message list: the agent keeps appending to its history.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        reply = self._responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _thinking() -> SimpleNamespace:
    return SimpleNamespace(type="thinking", thinking="", signature="sig")


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


def _tool_use(call_id: str, **arguments: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=call_id, name="add", input=arguments)


def _response(*blocks: Any, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        usage=SimpleNamespace(input_tokens=50, output_tokens=7),
    )


def test_full_tool_loop_against_a_stub_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINI_AGENT_MODEL", raising=False)
    first = _response(_thinking(), _text("Adding."), _tool_use("toolu_1", a=2, b=3), stop_reason="tool_use")
    second = _response(_text("The sum is 5."))
    client = StubClient(first, second)

    agent = Agent(AnthropicModel(client=client), ToolRegistry([add]), system="Be exact.")
    result = agent.run("What is 2 + 3?")

    assert result.ok and result.output == "The sum is 5."
    assert result.usage == {"input_tokens": 100, "output_tokens": 14}

    request_1, request_2 = client.calls
    assert request_1 == {
        "model": "claude-sonnet-5-6",
        "max_tokens": 16000,
        "system": "Be exact.",
        "messages": [{"role": "user", "content": "What is 2 + 3?"}],
        "tools": [add.to_schema()],
        "output_config": {"effort": "medium"},
    }
    # The assistant turn is replayed exactly as received, thinking block included,
    # followed by one user message holding the tool result.
    assert request_2["messages"][1] == {"role": "assistant", "content": first.content}
    assert request_2["messages"][2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "5", "is_error": False}
        ],
    }


def test_tool_errors_are_flagged_in_tool_results() -> None:
    bad_call = _response(_tool_use("toolu_1", a="x", b=1), stop_reason="tool_use")
    client = StubClient(bad_call, _response(_text("Sorry.")))
    Agent(AnthropicModel(client=client), ToolRegistry([add])).run("add")

    (result_block,) = client.calls[1]["messages"][2]["content"]
    assert result_block["is_error"] is True
    assert "expected integer" in result_block["content"]


def test_thinking_blocks_are_dropped_once_history_is_truncated() -> None:
    turns = [
        _response(_thinking(), _tool_use(f"toolu_{n}", a=n, b=0), stop_reason="tool_use")
        for n in range(3)
    ]
    client = StubClient(*turns, _response(_text("done")))
    agent = Agent(
        AnthropicModel(client=client), ToolRegistry([add]), memory=ConversationMemory(max_messages=3)
    )
    assert agent.run("count").ok

    def assistant_block_types(call: dict[str, Any]) -> list[str]:
        return [
            block.type
            for message in call["messages"]
            if message["role"] == "assistant"
            for block in message["content"]
        ]

    # Full history: the turn is replayed untouched.
    assert assistant_block_types(client.calls[1]) == ["thinking", "tool_use"]
    # Truncated history: only the tool call survives.
    assert assistant_block_types(client.calls[2]) == ["tool_use"]
    assert assistant_block_types(client.calls[3]) == ["tool_use"]
    # Stored history is never modified.
    stored = [m for m in agent.memory.messages if m.role == "assistant" and m.tool_calls]
    assert all(m.raw[0].type == "thinking" for m in stored)


def test_messages_without_raw_blocks_are_rebuilt() -> None:
    model = AnthropicModel(client=StubClient(), effort="")
    request = ModelRequest(
        system="",
        messages=(
            Message("user", "hi"),
            Message("assistant", "Adding.", (ToolCall("c1", "add", {"a": 1, "b": 2}),)),
            Message("tool", tool_results=(ToolResult("c1", "add", "3"),)),
            Message("assistant", ""),
        ),
        tools=(),
    )
    params = model.build_params(request)

    assert set(params) == {"model", "max_tokens", "messages"}
    assert params["messages"][1] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Adding."},
            {"type": "tool_use", "id": "c1", "name": "add", "input": {"a": 1, "b": 2}},
        ],
    }
    assert len(params["messages"]) == 3  # the empty assistant turn is not sent


def test_model_id_comes_from_argument_then_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINI_AGENT_MODEL", "env-model")
    assert AnthropicModel(client=StubClient()).model == "env-model"
    assert AnthropicModel("explicit-model", client=StubClient()).model == "explicit-model"
    monkeypatch.delenv("MINI_AGENT_MODEL")
    assert AnthropicModel(client=StubClient()).model == "claude-sonnet-5-6"


def test_refusal_ends_the_run_without_running_tools() -> None:
    client = StubClient(_response(stop_reason="refusal"))
    result = Agent(AnthropicModel(client=client), ToolRegistry([add])).run("task")
    assert (result.stopped, result.ok) == ("refusal", False)


def test_client_errors_become_model_errors() -> None:
    client = StubClient(RuntimeError("connection reset"))
    result = Agent(AnthropicModel(client=client)).run("task")
    assert result.stopped == "model_error"
    assert result.error is not None and result.error.startswith("ModelError: Model call failed")


def test_missing_api_key_is_reported_before_any_client_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ModelError, match="ANTHROPIC_API_KEY is not set"):
        AnthropicModel()
