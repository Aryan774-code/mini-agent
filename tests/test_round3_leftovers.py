"""Round 3, part B: call order under failure and approval, and trace files of failed runs."""

from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Agent, Decision, ModelRequest, ModelResponse, ToolCall, ToolRegistry, tool
from mini_agent.cli import _Reporter, main
from mini_agent.models import ScriptedModel
from mini_agent.tools import ToolError

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SANDBOX = str(EXAMPLES / "sandbox")


def _calls(*specs: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": name, "arguments": arguments} for name, arguments in specs]


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --- parallel calls: order under failure ---------------------------------------


@pytest.mark.parametrize("workers", [2, 3, 8])
def test_results_stay_in_call_order_when_later_calls_fail_first(workers: int) -> None:
    @tool
    def job(label: str, delay: float, how: str = "ok") -> str:
        """Finish after ``delay`` seconds, in one of several ways."""
        time.sleep(delay)
        if how == "raise":
            raise RuntimeError(f"{label} broke")
        if how == "tool_error":
            raise ToolError(f"{label} refused")
        if how == "exit":
            raise SystemExit(3)
        return f"{label} ok"

    # The slowest call is first, and the failures are the fastest, so any
    # ordering by completion time would put them in front.
    calls = _calls(
        ("job", {"label": "a", "delay": 0.12}),
        ("job", {"label": "b", "delay": 0.0, "how": "raise"}),
        ("missing", {}),
        ("job", {"label": "d", "delay": 0.06}),
        ("job", {"label": "e", "delay": 0.0, "how": "tool_error"}),
        ("job", {"label": "f", "delay": "soon"}),
        ("job", {"label": "g", "delay": 0.0, "how": "exit"}),
        ("job", {"label": "h", "delay": 0.03}),
    )
    model = ScriptedModel([{"tool_calls": calls}, {"text": "done"}])
    agent = Agent(model, ToolRegistry([job]), parallel_tools=workers)
    result = agent.run("go")

    expected = [
        ("call_1", "a ok", False),
        ("call_2", "job failed: RuntimeError: b broke", True),
        ("call_3", "Unknown tool 'missing'. Available: job", True),
        ("call_4", "d ok", False),
        ("call_5", "e refused", True),
        ("call_6", "arguments.delay: expected number, got str", True),
        ("call_7", "job failed: SystemExit: 3", True),
        ("call_8", "h ok", False),
    ]
    assert result.ok
    in_memory = agent.memory.messages[2].tool_results
    assert [(r.call_id, r.content, r.is_error) for r in in_memory] == expected
    in_trace = result.trace.of_kind("tool_result")
    assert [(e.data["id"], e.data["content"], e.data["is_error"]) for e in in_trace] == expected
    assert [e.data["id"] for e in result.trace.of_kind("tool_call")] == [x[0] for x in expected]


# --- parallel calls: order under approval prompts ------------------------------


def test_results_stay_in_call_order_around_slow_and_failing_approvals() -> None:
    running = threading.Event()
    overlapped: list[bool] = []
    asked: list[str] = []

    @tool
    def look(name: str) -> str:
        """Needs no approval; slower than the approver."""
        running.set()
        time.sleep(0.05)
        return f"saw {name}"

    @tool(requires_approval=True)
    def change(name: str) -> str:
        """Needs approval."""
        return f"changed {name}"

    def approver(call: ToolCall) -> bool | Decision:
        name = call.arguments["name"]
        asked.append(name)
        # No sleeping and hoping: wait until an ungated call is really running.
        overlapped.append(running.wait(timeout=10))
        if name == "broken":
            raise RuntimeError("approver crashed")
        return Decision(name != "no", "policy")

    calls = _calls(
        ("change", {"name": "yes"}),
        ("look", {"name": "x"}),
        ("change", {"name": "no"}),
        ("look", {"name": "y"}),
        ("change", {"name": "broken"}),
        ("change", {"name": 7}),
        ("look", {"name": "z"}),
    )
    model = ScriptedModel([{"tool_calls": calls}, {"text": "done"}])
    agent = Agent(model, ToolRegistry([look, change]), approver=approver, parallel_tools=3)
    result = agent.run("go")

    assert [r.call_id for r in agent.memory.messages[2].tool_results] == [
        f"call_{n}" for n in range(1, 8)
    ]
    assert [e.data["content"] for e in result.trace.of_kind("tool_result")] == [
        "changed yes",
        "saw x",
        "change did not run: approval denied (policy)",
        "saw y",
        "change did not run: approval denied (the approver failed: RuntimeError: approver crashed)",
        "arguments.name: expected string, got int",
        "saw z",
    ]
    # Approvals are asked in call order, one at a time; the invalid call is never asked about.
    assert asked == ["yes", "no", "broken"]
    approvals = result.trace.of_kind("approval")
    assert [(e.data["id"], e.data["approved"]) for e in approvals] == [
        ("call_1", True),
        ("call_3", False),
        ("call_5", False),
    ]
    # The ungated calls were already running while the first question was open.
    assert overlapped == [True, True, True]
    kinds = [e.kind for e in result.trace.events if e.step == 1]
    assert kinds == ["model", *["tool_call"] * 7, *["approval"] * 3, *["tool_result"] * 7]


def test_cli_asks_in_call_order_with_parallel_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "script.json"
    calls = _calls(
        ("add_note", {"text": "first"}),
        ("calculator", {"expression": "1 + 1"}),
        ("add_note", {"text": "second"}),
        ("calculator", {"expression": "1 / 0"}),
        ("add_note", {"text": "third"}),
    )
    script.write_text(json.dumps({"steps": [{"tool_calls": calls}, {"text": "ok"}]}), encoding="utf-8")

    class Terminal(io.StringIO):
        answers = iter(["y\n", "n\n", "y\n"])

        def isatty(self) -> bool:
            return True

        def readline(self, *args: Any) -> str:
            return next(self.answers)

    monkeypatch.setattr("sys.stdin", Terminal())
    code = main(
        ["run", "t", "--script", str(script), "--sandbox", SANDBOX, "--json", "--approve", "ask",
         "--require-approval", "add_note", "--parallel-tools", "4"]
    )  # fmt: skip
    captured = capsys.readouterr()
    assert code == 0
    assert [line.split("?")[0] for line in captured.err.split("[y/N] ") if line] == [
        'Approve add_note({"text": "first"})',
        'Approve add_note({"text": "second"})',
        'Approve add_note({"text": "third"})',
    ]
    results = [e["content"] for e in json.loads(captured.out)["trace"] if e["kind"] == "tool_result"]
    assert results == [
        "Saved note 1.",
        "2",
        "add_note did not run: approval denied (by the user)",
        "Division by zero",
        "Saved note 2.",
    ]


# --- the trace file of a run that ends in an error -----------------------------


def test_trace_file_of_a_run_that_hits_the_step_limit_ends_with_finish(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "trace.jsonl"
    code = main(
        ["run", "t", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX,
         "--max-steps", "2", "--trace-out", str(out), "--json"]
    )  # fmt: skip
    printed = json.loads(capsys.readouterr().out)["trace"]
    records = _records(out)
    assert code == 1
    assert [(r["step"], r["kind"]) for r in records] == [(p["step"], p["kind"]) for p in printed]
    assert records[-1]["kind"] == "finish" and records[-1]["stopped"] == "max_steps"
    # Both tool calls that ran have their results in the file.
    assert [r["id"] for r in records if r["kind"] == "tool_result"] == ["call_1", "call_2"]


def test_trace_file_of_a_run_whose_model_fails_has_the_error_and_finish(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "short.json"
    steps = [{"tool_calls": _calls(("calculator", {"expression": "2 * 21"}))}]
    script.write_text(json.dumps({"steps": steps}), encoding="utf-8")
    out = tmp_path / "trace.jsonl"

    code = main(["run", "t", "--script", str(script), "--sandbox", SANDBOX, "--trace-out", str(out)])
    capsys.readouterr()
    records = _records(out)

    assert code == 1
    assert [r["kind"] for r in records] == [
        "task", "model", "tool_call", "tool_result", "error", "finish",
    ]  # fmt: skip
    assert records[3]["content"] == "42"
    assert records[4]["message"] == "ModelError: The script has no more steps"
    assert records[5]["stopped"] == "model_error" and records[5]["steps"] == 2


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal", "end_turn"])
def test_trace_file_names_tool_calls_that_were_not_run(tmp_path: Path, stop_reason: str) -> None:
    class CutOff:
        def generate(self, request: ModelRequest) -> ModelResponse:
            call = ToolCall("call_1", "calculator", {"expression": "1 +"})
            return ModelResponse(text="partial", tool_calls=(call,), stop_reason=stop_reason)

    out = tmp_path / "trace.jsonl"
    with open(out, "w", encoding="utf-8") as handle:
        reporter = _Reporter(live=False, trace_file=handle)
        result = Agent(CutOff(), on_event=reporter).run("go")

    records = _records(out)
    assert not result.ok
    assert [r["kind"] for r in records] == ["task", "model", "error", "finish"]
    assert "calculator" in records[2]["message"]
    assert records[3]["stopped"] == result.stopped
    assert len(records) == len(result.trace.events)


@pytest.mark.parametrize("parallel", [1, 3])
def test_trace_file_of_an_interrupted_run_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], parallel: int
) -> None:
    from mini_agent import cli

    @tool
    def calculator(expression: str) -> str:
        """Stand-in that is interrupted on its second call."""
        if expression == "stop":
            raise KeyboardInterrupt
        return "42"

    script = tmp_path / "script.json"
    steps = [
        {"text": "first", "tool_calls": _calls(("calculator", {"expression": "ok"}))},
        {
            "text": "second",
            "tool_calls": _calls(
                ("calculator", {"expression": "ok"}), ("calculator", {"expression": "stop"})
            ),
        },
        {"text": "never reached"},
    ]
    script.write_text(json.dumps({"steps": steps}), encoding="utf-8")
    out = tmp_path / "trace.jsonl"

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "default_registry", lambda *a, **k: ToolRegistry([calculator]))
        code = main(
            ["run", "t", "--script", str(script), "--trace-out", str(out),
             "--parallel-tools", str(parallel)]
        )  # fmt: skip
    captured = capsys.readouterr()
    records = _records(out)

    assert code == 130
    assert "interrupted" in captured.err
    assert records[-2]["kind"] == "error" and records[-2]["message"] == "Interrupted"
    assert records[-1]["kind"] == "finish"
    assert records[-1]["stopped"] == "interrupted" and records[-1]["steps"] == 2
    assert records[-1]["output"] == "second"
    assert "Finished: interrupted after 2 step(s)" in captured.out


def test_an_interrupted_run_still_raises_and_keeps_memory_consistent() -> None:
    @tool
    def stop() -> str:
        """Interrupted."""
        raise KeyboardInterrupt

    seen: list[str] = []
    model = ScriptedModel([{"tool_calls": [{"name": "stop"}]}])
    agent = Agent(model, ToolRegistry([stop]), on_event=lambda event: seen.append(event.kind))
    with pytest.raises(KeyboardInterrupt):
        agent.run("go")
    assert seen == ["task", "model", "tool_call", "error", "finish"]
    assert [m.role for m in agent.memory.messages] == ["user"]


def test_the_trace_file_is_not_left_open_after_an_error(tmp_path: Path) -> None:
    # On Windows an open handle would stop the file being deleted or replaced.
    out = tmp_path / "trace.jsonl"
    code = main(
        ["run", "t", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX,
         "--max-steps", "1", "--trace-out", str(out), "--json"]
    )  # fmt: skip
    assert code == 1
    out.unlink()
    assert not out.exists()
