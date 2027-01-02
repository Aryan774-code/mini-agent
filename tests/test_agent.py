"""Tests for the agent loop, driven by scripted and hand-written fake models."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Agent, ConversationMemory, ToolRegistry, tool
from mini_agent.builtins import default_registry
from mini_agent.models import ModelError, ScriptedModel
from mini_agent.types import ModelRequest, ModelResponse, ToolCall


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


def _call(name: str, **arguments: object) -> dict[str, object]:
    return {"name": name, "arguments": arguments}


def test_runs_tools_and_feeds_results_back() -> None:
    model = ScriptedModel(
        [
            {"text": "Adding.", "tool_calls": [_call("add", a=2, b=3)]},
            {"text": "The sum is {{last_result}}."},
        ]
    )
    agent = Agent(model, ToolRegistry([add]))

    result = agent.run("What is 2 + 3?")

    assert result.ok
    assert result.output == "The sum is 5."
    assert (result.stopped, result.steps) == ("completed", 2)
    assert [m.role for m in agent.memory.messages] == ["user", "assistant", "tool", "assistant"]
    (tool_message,) = [m for m in agent.memory.messages if m.role == "tool"]
    assert tool_message.tool_results[0].content == "5"
    assert tool_message.tool_results[0].call_id == "call_1"


def test_trace_records_every_step_in_order() -> None:
    model = ScriptedModel(
        [{"text": "Adding.", "tool_calls": [_call("add", a=2, b=3)]}, {"text": "Five."}]
    )
    result = Agent(model, ToolRegistry([add])).run("2 + 3?")

    assert [(e.step, e.kind) for e in result.trace.events] == [
        (0, "task"),
        (1, "model"),
        (1, "tool_call"),
        (1, "tool_result"),
        (2, "model"),
        (2, "finish"),
    ]
    assert result.trace.render() == "\n".join(
        [
            "Task: 2 + 3?",
            "",
            "[step 1]",
            "  model:  Adding.",
            '  call:   add({"a": 2, "b": 3})',
            "  result: 5",
            "",
            "[step 2]",
            "  model:  Five.",
            "",
            "Finished: completed after 2 step(s)",
            "Final answer: Five.",
        ]
    )
    assert result.trace.to_dict()[2] == {
        "step": 1,
        "kind": "tool_call",
        "id": "call_1",
        "name": "add",
        "arguments": {"a": 2, "b": 3},
    }


def test_parallel_tool_calls_return_in_one_message() -> None:
    model = ScriptedModel(
        [
            {"tool_calls": [_call("add", a=1, b=1), _call("add", a=2, b=2)]},
            {"text": "{{result:1}} and {{result:2}}"},
        ]
    )
    agent = Agent(model, ToolRegistry([add]))
    result = agent.run("two sums")

    assert result.output == "2 and 4"
    tool_messages = [m for m in agent.memory.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    assert [r.call_id for r in tool_messages[0].tool_results] == ["call_1", "call_2"]


def test_tool_errors_are_fed_back_instead_of_raising() -> None:
    model = ScriptedModel(
        [
            {"tool_calls": [_call("add", a="two", b=3)]},
            {"tool_calls": [_call("missing_tool")]},
            {"text": "Recovered after: {{last_result}}"},
        ]
    )
    result = Agent(model, ToolRegistry([add])).run("break things")

    assert result.ok
    errors = [e.data for e in result.trace.of_kind("tool_result")]
    assert [e["is_error"] for e in errors] == [True, True]
    assert "expected integer" in errors[0]["content"]
    assert "Unknown tool 'missing_tool'" in result.output


def test_stops_at_max_steps() -> None:
    model = ScriptedModel([{"text": f"try {n}", "tool_calls": [_call("add", a=n, b=n)]} for n in range(10)])
    result = Agent(model, ToolRegistry([add]), max_steps=3).run("loop forever")

    assert not result.ok
    assert (result.stopped, result.steps) == ("max_steps", 3)
    assert result.output == "try 2"
    assert len(result.trace.of_kind("tool_call")) == 3
    assert model.remaining == 7
    assert "Finished: max_steps after 3 step(s)" in result.trace.render()


def test_model_failure_ends_the_run_cleanly() -> None:
    model = ScriptedModel([{"tool_calls": [_call("add", a=1, b=2)]}])  # runs out after one step
    result = Agent(model, ToolRegistry([add])).run("needs two steps")

    assert (result.stopped, result.steps) == ("model_error", 2)
    assert result.error == "ModelError: The script has no more steps"
    assert result.trace.of_kind("error")[0].data["message"] == result.error


class FailingModel:
    """Raises the given error instead of answering."""

    def __init__(self, error: BaseException) -> None:
        self.error = error

    def generate(self, request: ModelRequest) -> ModelResponse:
        raise self.error


@pytest.mark.parametrize("error", [asyncio.CancelledError("gave up"), RuntimeError("gave up")])
def test_a_model_that_is_cancelled_ends_the_run_cleanly(error: BaseException) -> None:
    result = Agent(FailingModel(error)).run("go")
    assert (result.stopped, result.steps) == ("model_error", 1)
    assert result.error == f"{type(error).__name__}: gave up"
    assert [event.kind for event in result.trace.events] == ["task", "error", "finish"]


def test_a_signal_handler_can_still_exit_while_the_model_answers() -> None:
    with pytest.raises(SystemExit):
        Agent(FailingModel(SystemExit(143))).run("go")


def test_ctrl_c_while_the_model_answers_still_stops_the_run() -> None:
    seen: list[dict[str, Any]] = []
    agent = Agent(FailingModel(KeyboardInterrupt()), on_event=lambda event: seen.append(event.data))
    with pytest.raises(KeyboardInterrupt):
        agent.run("go")
    assert seen[-1]["stopped"] == "interrupted"


def test_cancelling_the_task_an_agent_runs_in_still_cancels_that_task() -> None:
    async def main() -> list[str]:
        ended: list[str] = []

        async def work() -> None:
            task = asyncio.current_task()
            assert task is not None

            class Cancelling(FailingModel):
                def generate(self, request: ModelRequest) -> ModelResponse:
                    task.cancel()  # as a timeout would, while the run is going
                    return ModelResponse(text="done")

            ended.append(Agent(Cancelling(RuntimeError())).run("go").stopped)
            await asyncio.sleep(0)
            ended.append("not cancelled")

        running = asyncio.ensure_future(work())
        with pytest.raises(asyncio.CancelledError):
            await running
        return ended

    assert asyncio.run(main()) == ["completed"]


class OneShotModel:
    """Returns a single fixed response and records the request it was given."""

    def __init__(self, response: ModelResponse) -> None:
        self.response = response
        self.requests: list[ModelRequest] = []

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return self.response


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_tools_are_not_run_unless_the_model_stopped_for_tool_use(stop_reason: str) -> None:
    ran: list[int] = []

    @tool
    def side_effect() -> str:
        """Record that it ran."""
        ran.append(1)
        return "ran"

    response = ModelResponse(
        text="partial", tool_calls=(ToolCall("c1", "side_effect", {}),), stop_reason=stop_reason
    )
    agent = Agent(OneShotModel(response), ToolRegistry([side_effect]))
    result = agent.run("task")

    assert ran == []
    assert (result.stopped, result.ok) == (stop_reason, False)
    # The unexecuted call is not left dangling in memory.
    assert agent.memory.messages[-1].tool_calls == ()


def test_tool_use_stop_without_calls_is_an_error() -> None:
    result = Agent(OneShotModel(ModelResponse(stop_reason="tool_use"))).run("task")
    assert result.stopped == "model_error"


def test_request_carries_system_prompt_tools_and_usage_is_summed() -> None:
    class CountingModel:
        def __init__(self) -> None:
            self.requests: list[ModelRequest] = []

        def generate(self, request: ModelRequest) -> ModelResponse:
            self.requests.append(request)
            usage = {"input_tokens": 10, "output_tokens": 2}
            if len(self.requests) == 1:
                return ModelResponse(
                    tool_calls=(ToolCall("c1", "add", {"a": 1, "b": 1}),),
                    stop_reason="tool_use",
                    usage=usage,
                )
            return ModelResponse(text="2", usage=usage)

    model = CountingModel()
    result = Agent(model, ToolRegistry([add]), system="Be exact.").run("1 + 1")

    assert result.usage == {"input_tokens": 20, "output_tokens": 4}
    assert "Usage: input_tokens=20, output_tokens=4" in result.trace.render()
    first, second = model.requests
    assert first.system == "Be exact."
    assert [item.name for item in first.tools] == ["add"]
    assert [m.role for m in second.messages] == ["user", "assistant", "tool"]
    assert second.history_truncated is False


def test_long_runs_send_a_truncated_window_and_say_so() -> None:
    seen: list[ModelRequest] = []

    class Recorder(ScriptedModel):
        def generate(self, request: ModelRequest) -> ModelResponse:
            seen.append(request)
            return super().generate(request)

    steps = [{"tool_calls": [_call("add", a=n, b=0)]} for n in range(5)] + [{"text": "done"}]
    agent = Agent(Recorder(steps), ToolRegistry([add]), memory=ConversationMemory(max_messages=5))
    result = agent.run("count")

    assert result.ok
    assert [len(r.messages) for r in seen] == [1, 3, 5, 5, 5, 5]
    assert [r.history_truncated for r in seen] == [False, False, False, True, True, True]
    assert all(r.messages[0].content == "count" for r in seen)
    assert "(memory: 6 older message(s) not sent)" in result.trace.render()
    assert len(agent.memory) == 12


def test_memory_carries_over_between_runs() -> None:
    model = ScriptedModel([{"text": "first answer"}, {"text": "second answer"}])
    agent = Agent(model)
    agent.run("first question")
    agent.run("second question")
    assert [m.content for m in agent.memory.messages] == [
        "first question",
        "first answer",
        "second question",
        "second answer",
    ]


def test_tools_cannot_rewrite_history_by_modifying_their_arguments() -> None:
    @tool
    def drain(items: list[int], extra: Any) -> int:
        """Empty the list it was given."""
        extra["touched"] = True
        total = sum(items)
        items.clear()
        return total

    arguments = {"items": [1, 2, 3], "extra": {}}
    model = ScriptedModel([{"tool_calls": [_call("drain", **arguments)]}, {"text": "{{last_result}}"}])
    agent = Agent(model, ToolRegistry([drain]))
    result = agent.run("sum")

    assert result.output == "6"
    assert result.trace.of_kind("tool_call")[0].data["arguments"] == {"items": [1, 2, 3], "extra": {}}
    assert agent.memory.messages[1].tool_calls[0].arguments == {"items": [1, 2, 3], "extra": {}}


def test_an_interrupted_tool_leaves_no_unanswered_call_in_memory() -> None:
    @tool
    def interrupted() -> str:
        """Simulate Ctrl-C while a tool runs."""
        raise KeyboardInterrupt

    agent = Agent(ScriptedModel([{"tool_calls": [_call("interrupted")]}]), ToolRegistry([interrupted]))
    with pytest.raises(KeyboardInterrupt):
        agent.run("task")
    assert [m.role for m in agent.memory.messages] == ["user"]


def test_max_steps_must_be_positive() -> None:
    with pytest.raises(ValueError):
        Agent(ScriptedModel([]), max_steps=0)


# --- ScriptedModel ----------------------------------------------------------


def test_scripted_model_loads_json_and_reports_bad_files(tmp_path: Path) -> None:
    good = tmp_path / "script.json"
    good.write_text('{"steps": [{"text": "hi"}]}', encoding="utf-8")
    assert ScriptedModel.from_file(good).remaining == 1

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ModelError, match="not valid JSON"):
        ScriptedModel.from_file(bad)

    wrong_shape = tmp_path / "shape.json"
    wrong_shape.write_text('["a"]', encoding="utf-8")
    with pytest.raises(ModelError, match="'steps' list"):
        ScriptedModel.from_file(wrong_shape)

    with pytest.raises(ModelError, match="Cannot read script"):
        ScriptedModel.from_file(tmp_path / "missing.json")


def test_scripted_placeholders_without_results_are_explicit() -> None:
    model = ScriptedModel([{"text": "{{last_result}} / {{result:3}}"}])
    assert Agent(model).run("task").output == "(no tool result yet) / (no tool result yet)"


def test_bundled_demo_script_runs_end_to_end() -> None:
    examples = Path(__file__).resolve().parent.parent / "examples"
    agent = Agent(
        ScriptedModel.from_file(examples / "demo.json"), default_registry(examples / "sandbox")
    )
    result = agent.run("What does the widget order come to?")

    assert result.ok and result.steps == 4
    assert "comes to 239.88" in result.output
    results = [e.data["content"] for e in result.trace.of_kind("tool_result")]
    assert results == [
        (
            "inventory.txt:3: widget   in stock: 58\n"
            "orders.txt:3: 2026-03-16  order 1041  widget      qty 12  unit price 19.99"
        ),
        "239.88",
        "Saved note 1.",
    ]


# --- tool calls are never dropped silently ---


class _OneTurn:
    def __init__(self, *responses: ModelResponse) -> None:
        self._responses = list(responses)

    def generate(self, request: ModelRequest) -> ModelResponse:
        return self._responses.pop(0)


def test_tool_calls_with_the_default_stop_reason_are_run() -> None:
    call = ToolCall("c1", "add", {"a": 2, "b": 3})
    model = _OneTurn(ModelResponse(tool_calls=(call,)), ModelResponse(text="done"))
    result = Agent(model, ToolRegistry([add])).run("add")

    assert result.ok
    assert [e.data["content"] for e in result.trace.of_kind("tool_result")] == ["5"]


def test_default_stop_reason_without_tool_calls_is_end_turn() -> None:
    assert ModelResponse(text="hi").stop_reason == "end_turn"
    assert ModelResponse(tool_calls=(ToolCall("1", "add", {}),)).stop_reason == "tool_use"


@pytest.mark.parametrize(
    ("stop_reason", "stopped"),
    [("end_turn", "tool_calls_not_run"), ("stop_sequence", "tool_calls_not_run"), ("max_tokens", "max_tokens")],
)
def test_tool_calls_on_a_finished_turn_do_not_report_completed(stop_reason: str, stopped: str) -> None:
    call = ToolCall("c1", "add", {"a": 2, "b": 3})
    model = _OneTurn(ModelResponse(text="bye", tool_calls=(call,), stop_reason=stop_reason))
    result = Agent(model, ToolRegistry([add])).run("add")

    assert not result.ok
    assert result.stopped == stopped
    assert result.trace.of_kind("tool_result") == []
    [error] = result.trace.of_kind("error")
    assert "1 tool call(s) not run" in error.data["message"] and "add" in error.data["message"]
    assert result.error == error.data["message"]
