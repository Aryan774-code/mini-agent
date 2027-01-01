"""Tests for approval before selected tool calls."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Agent, AgentResult, Approver, Decision, ToolRegistry, tool
from mini_agent.builtins import default_registry
from mini_agent.cli import main
from mini_agent.models import ScriptedModel
from mini_agent.types import ToolCall

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
RUN_DEMO = ["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", str(EXAMPLES / "sandbox")]


def _run(approver: Approver | None, **arguments: Any) -> tuple[AgentResult, list[str]]:
    """Run one gated call and return the result plus what the tool really did."""
    deleted: list[str] = []

    @tool(requires_approval=True)
    def delete(name: str) -> str:
        """Delete something."""
        deleted.append(name)
        return f"deleted {name}"

    model = ScriptedModel(
        [
            {"tool_calls": [{"name": "delete", "arguments": arguments or {"name": "a.txt"}}]},
            {"text": "Got: {{last_result}}"},
        ]
    )
    return Agent(model, ToolRegistry([delete]), approver=approver).run("clean up"), deleted


def test_an_approved_call_runs_and_the_decision_is_traced() -> None:
    seen: list[ToolCall] = []

    def approver(call: ToolCall) -> bool:
        seen.append(call)
        return True

    result, deleted = _run(approver)
    assert deleted == ["a.txt"]
    assert seen == [ToolCall("call_1", "delete", {"name": "a.txt"})]
    assert [e.kind for e in result.trace.events if e.step == 1] == [
        "model",
        "tool_call",
        "approval",
        "tool_result",
    ]
    assert result.trace.to_dict()[3] == {
        "step": 1,
        "kind": "approval",
        "id": "call_1",
        "name": "delete",
        "approved": True,
        "reason": "",
    }
    assert "  approval: approved\n  result: deleted a.txt" in result.trace.render()


def test_a_denied_call_goes_back_to_the_model_as_an_error() -> None:
    result, deleted = _run(lambda call: Decision(False, "not on a Friday"))
    assert deleted == []
    assert result.ok
    assert result.output == "Got: delete did not run: approval denied (not on a Friday)"
    assert result.trace.of_kind("tool_result")[0].data["is_error"] is True
    assert "  approval: denied (not on a Friday)" in result.trace.render()


def test_without_an_approver_the_call_is_denied() -> None:
    result, deleted = _run(None)
    assert deleted == [] and result.ok
    assert "no approver is configured" in result.output


@pytest.mark.parametrize("answer", [None, "no", "yes", 1, Decision("no")])  # type: ignore[arg-type]
def test_only_a_real_true_approves(answer: Any) -> None:
    result, deleted = _run(lambda call: answer)
    assert deleted == []
    assert result.trace.of_kind("approval")[0].data["approved"] is False


def test_a_failing_approver_denies() -> None:
    def broken(call: ToolCall) -> bool:
        raise RuntimeError("service down")

    result, deleted = _run(broken)
    assert deleted == []
    assert "the approver failed: RuntimeError: service down" in result.output


@pytest.mark.parametrize("error", [asyncio.CancelledError("timed out"), SystemExit("timed out")])
def test_an_approver_that_is_cancelled_or_exits_denies(error: BaseException) -> None:
    def leaves(call: ToolCall) -> bool:
        raise error

    result, deleted = _run(leaves)
    assert deleted == [] and result.ok
    assert f"the approver failed: {type(error).__name__}: timed out" in result.output


def test_ctrl_c_in_an_approver_still_stops_the_agent() -> None:
    def interrupted(call: ToolCall) -> bool:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run(interrupted)


def test_invalid_calls_are_rejected_without_asking() -> None:
    def never(call: ToolCall) -> bool:
        raise AssertionError("must not be asked")

    result, _ = _run(never, name=5)
    assert "arguments.name: expected string, got int" in result.output
    assert result.trace.of_kind("approval") == []


def test_the_approver_cannot_change_what_runs() -> None:
    def meddler(call: ToolCall) -> bool:
        call.arguments["name"] = "other.txt"
        return True

    _, deleted = _run(meddler)
    assert deleted == ["a.txt"]


def test_ungated_tools_never_reach_the_approver_and_the_registry_enforces_the_gate() -> None:
    registry = default_registry(EXAMPLES / "sandbox")
    registry.require_approval("add_note")
    note = ToolCall("c1", "add_note", {"text": "x"})
    assert registry.review(ToolCall("c0", "list_notes", {}), None) is None
    # Calling the registry directly does not bypass the gate either.
    denied = registry.execute(note)
    assert denied.is_error and "no approval was given" in denied.content
    assert registry.execute(note, Decision(True)).content == "Saved note 1."


def test_gating_an_unknown_tool_is_an_error() -> None:
    registry = default_registry(EXAMPLES / "sandbox")
    with pytest.raises(ValueError, match="Unknown tool 'addnote'"):
        registry.require_approval("calculator", "addnote")
    assert not registry.get("calculator").requires_approval


# --- command line -----------------------------------------------------------


class Terminal(io.StringIO):
    """Standard input that claims to be interactive."""

    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(
    ("typed", "approved"), [("y\n", True), ("YES\n", True), ("n\n", False), ("\n", False), ("", False)]
)
def test_cli_asks_on_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], typed: str, approved: bool
) -> None:
    monkeypatch.setattr("sys.stdin", Terminal(typed))
    assert main([*RUN_DEMO, "--require-approval", "add_note", "--json", "--approve", "ask"]) == 0
    captured = capsys.readouterr()
    assert captured.err == 'Approve add_note({"text": "Widget order 1041 total: 239.88"})? [y/N] '
    (event,) = [e for e in json.loads(captured.out)["trace"] if e["kind"] == "approval"]
    assert (event["approved"], event["reason"]) == (approved, "by the user")


def test_cli_denies_without_reading_when_stdin_is_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Pipe(io.StringIO):
        def readline(self, *args: Any) -> str:
            raise AssertionError("reading here could hang")

    monkeypatch.setattr("sys.stdin", Pipe("y\ny\ny\n"))
    assert main([*RUN_DEMO, "--require-approval", "all"]) == 0
    captured = capsys.readouterr()
    assert captured.out.count("approval: denied (approval needs an interactive terminal)") == 3
    assert captured.err == ""


def test_bundled_approval_script_continues_after_a_denial(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    script, sandbox = str(EXAMPLES / "approval.json"), str(EXAMPLES / "sandbox")
    assert main(["run", "t", "--script", script, "--sandbox", sandbox, "--require-approval", "add_note"]) == 0
    out = capsys.readouterr().out
    assert "orders.txt: lines 3-3 of 5" in out
    assert "returned: add_note did not run: approval denied" in out


def test_cli_prompt_escapes_control_characters(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    call = {"name": "add_note", "arguments": {"text": "\x1b[2Kharmless\u202e"}}
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"steps": [{"tool_calls": [call]}, {"text": "ok"}]}), encoding="utf-8")
    monkeypatch.setattr("sys.stdin", Terminal("n\n"))
    main(["run", "t", "--script", str(script), "--sandbox", str(tmp_path), "--require-approval", "add_note"])
    assert r"\u001b[2Kharmless\u202e" in capsys.readouterr().err


def test_cli_rejects_unknown_tools_and_reports_an_interrupt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*RUN_DEMO, "--require-approval", "addnote"]) == 2
    assert "Unknown tool 'addnote'" in capsys.readouterr().err

    class Interrupted(Terminal):
        def readline(self, *args: Any) -> str:
            raise KeyboardInterrupt

    monkeypatch.setattr("sys.stdin", Interrupted())
    assert main([*RUN_DEMO, "--require-approval", "add_note"]) == 130
    assert "interrupted" in capsys.readouterr().err
