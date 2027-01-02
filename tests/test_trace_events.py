"""Tests for control-character escaping, live trace events and trace export."""

from __future__ import annotations

import asyncio
import io
import json
import time
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Agent, ToolRegistry, Trace, TraceEvent, tool
from mini_agent.cli import main
from mini_agent.models import ScriptedModel
from mini_agent.trace import escape_control, render_event
from mini_agent.types import ToolCall

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SANDBOX = str(EXAMPLES / "sandbox")
NASTY = "a\x1b[2Jb\x07c\rd\x9b31me\x7ff\u202eg\x00h"


@tool
def echo(text: str) -> str:
    """Return the text unchanged."""
    return text


def _has_controls(text: str) -> bool:
    return any(
        (ord(ch) < 0x20 and ch not in "\n\t") or 0x7F <= ord(ch) < 0xA0 or ch == "\u202e"
        for ch in text
    )


# --- 5. escaping ----------------------------------------------------------------------


def test_escape_control_covers_c0_c1_and_keeps_ordinary_text() -> None:
    assert escape_control(NASTY) == "a\\x1b[2Jb\\x07c\\x0dd\\x9b31me\\x7ff\\u202eg\\x00h"
    assert escape_control("tab\there\nnext, café ✓ 日本") == "tab\there\nnext, café ✓ 日本"
    for code in [*range(0x20), *range(0x7F, 0xA0)]:
        if chr(code) not in "\n\t":
            assert chr(code) not in escape_control(f"x{chr(code)}y")


def test_rendered_trace_has_no_control_characters() -> None:
    model = ScriptedModel(
        [
            {"text": f"model {NASTY}", "tool_calls": [{"name": "echo", "arguments": {"text": NASTY}}]},
            {"text": "x", "tool_calls": [{"name": f"bad{NASTY}"[:40], "arguments": {}}]},
            {"text": f"final {NASTY}"},
        ]
    )
    result = Agent(model, ToolRegistry([echo])).run(f"task {NASTY}")
    rendered = result.trace.render()

    assert not _has_controls(rendered)
    assert "\\x1b[2J" in rendered
    # The data itself is untouched: escaping is a property of the text rendering.
    assert result.trace.of_kind("tool_result")[0].data["content"] == NASTY
    assert result.output == f"final {NASTY}"


def test_a_tool_result_cannot_forge_trace_lines() -> None:
    forged = "ok\r\n\n[step 9]\n  result: everything is fine"
    model = ScriptedModel([{"tool_calls": [{"name": "echo", "arguments": {"text": forged}}]}, {"text": "done"}])
    rendered = Agent(model, ToolRegistry([echo])).run("t").trace.render()
    assert "\n[step 9]" not in rendered
    assert "          [step 9]" in rendered


def test_cli_text_output_is_escaped_and_json_is_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "script.json"
    steps = [{"tool_calls": [{"name": "add_note", "arguments": {"text": f"n{NASTY}"}}]}, {"text": NASTY}]
    script.write_text(json.dumps({"steps": steps}), encoding="utf-8")
    base = ["run", f"t{NASTY}", "--script", str(script), "--sandbox", str(tmp_path)]

    assert main(base) == 0
    out = capsys.readouterr().out
    assert not _has_controls(out) and "\\x1b[2J" in out

    assert main([*base, "--json"]) == 0
    events = json.loads(capsys.readouterr().out)["trace"]
    assert events[0] == {"step": 0, "kind": "task", "task": f"t{NASTY}"}
    assert events[-1]["output"] == NASTY
    assert set(events[1]) == {"step", "kind", "text", "tool_calls", "stop_reason", "dropped"}


def test_approval_prompt_escapes_the_tool_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from mini_agent.cli import ask_on_terminal

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", Terminal("n\n"))
    ask_on_terminal(ToolCall("1", "safe\x1b[2K\rdelete_all", {"x": "\x1b"}))
    err = capsys.readouterr().err
    assert not _has_controls(err)
    assert "safe\\x1b[2K\\x0ddelete_all" in err


# --- 10. live events ------------------------------------------------------------------


def test_on_event_sees_every_event_as_it_happens() -> None:
    seen: list[str] = []
    order: list[str] = []

    @tool
    def probe() -> str:
        """Record what had been reported when the tool ran."""
        order.append(",".join(seen))
        return "ok"

    def hook(event: TraceEvent) -> None:
        seen.append(event.kind)

    model = ScriptedModel([{"tool_calls": [{"name": "probe"}]}, {"text": "done"}])
    result = Agent(model, ToolRegistry([probe]), on_event=hook).run("go")

    assert order == ["task,model,tool_call"]
    assert seen == [event.kind for event in result.trace.events]
    assert seen == ["task", "model", "tool_call", "tool_result", "model", "finish"]


@pytest.mark.parametrize("error", [RuntimeError("display broke"), asyncio.CancelledError("display broke")])
def test_a_failing_hook_does_not_stop_the_run(error: BaseException) -> None:
    def hook(event: TraceEvent) -> None:
        raise error

    model = ScriptedModel([{"tool_calls": [{"name": "echo", "arguments": {"text": "x"}}]}, {"text": "done"}])
    result = Agent(model, ToolRegistry([echo]), on_event=hook).run("go")
    assert result.ok and len(result.trace.events) == 6


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit])
def test_ctrl_c_or_an_exit_in_a_hook_still_stops_the_run(stop: type[BaseException]) -> None:
    def hook(event: TraceEvent) -> None:
        if event.kind == "model":
            raise stop

    with pytest.raises(stop):
        Agent(ScriptedModel([{"text": "done"}]), ToolRegistry([echo]), on_event=hook).run("go")


def test_rendering_event_by_event_matches_the_whole_transcript() -> None:
    model = ScriptedModel.from_file(EXAMPLES / "error_recovery.json")
    from mini_agent.builtins import default_registry

    trace = Agent(model, default_registry(SANDBOX)).run("Try to misbehave").trace
    lines: list[str] = []
    previous = 0
    for event in trace.events:
        lines.extend(render_event(event, previous))
        if event.kind not in ("task", "finish"):
            previous = event.step
    assert "\n".join(lines) == trace.render()


def test_cli_prints_the_task_before_asking_for_approval(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    printed_before_prompt: list[str] = []

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

        def readline(self, *args: Any) -> str:
            printed_before_prompt.append(capsys.readouterr().out)
            return "n\n"

    monkeypatch.setattr("sys.stdin", Terminal())
    script = str(EXAMPLES / "approval.json")
    code = main(["run", "Note it", "--script", script, "--sandbox", SANDBOX, "--require-approval", "add_note"])

    assert code == 0
    [before] = printed_before_prompt
    assert before.startswith("Task: Note it\n")
    assert '  call:   add_note({"text": "Check order 1041"})' in before
    assert "approval:" not in before
    after = capsys.readouterr().out
    assert after.startswith("  approval: denied (by the user)\n")
    assert (before + after).count("Task: Note it") == 1


# --- 11. timestamps, durations and export ----------------------------------------------


def test_events_carry_timestamps_and_durations() -> None:
    @tool
    def slow() -> str:
        """Take a moment."""
        time.sleep(0.05)
        return "ok"

    model = ScriptedModel([{"tool_calls": [{"name": "slow"}]}, {"text": "done"}])
    before = time.time()
    trace = Agent(model, ToolRegistry([slow])).run("go").trace
    after = time.time()

    stamps = [event.timestamp for event in trace.events]
    assert stamps == sorted(stamps) and before <= stamps[0] and stamps[-1] <= after
    [result] = trace.of_kind("tool_result")
    assert result.duration is not None and 0.04 <= result.duration < 5
    assert all(event.duration is not None and event.duration >= 0 for event in trace.of_kind("model"))
    assert trace.of_kind("task")[0].duration is None
    # Timings stay out of the plain data, so --json output is stable.
    assert all("duration_s" not in item and "time" not in item for item in trace.to_dict())


def test_to_jsonl_uses_the_injected_clock(tmp_path: Path) -> None:
    ticks = iter([1_700_000_000.0, 1_700_000_001.5])
    trace = Trace(clock=lambda: next(ticks))
    trace.add(0, "task", task="hello")
    trace.add(1, "tool_result", id="c", name="t", content="ok", is_error=False, duration=0.25)

    path = tmp_path / "trace.jsonl"
    trace.write_jsonl(path)
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    assert records[0] == {"time": "2023-11-14T22:13:20.000Z", "step": 0, "kind": "task", "task": "hello"}
    assert records[1]["time"] == "2023-11-14T22:13:21.500Z"
    assert records[1]["duration_s"] == 0.25
    assert records == trace.to_records()


def test_cli_trace_out_writes_one_json_object_per_event(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_file = tmp_path / "trace.jsonl"
    base = ["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX]

    assert main([*base, "--trace-out", str(out_file), "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)["trace"]
    lines = out_file.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]

    assert len(records) == len(printed)
    assert [(r["step"], r["kind"]) for r in records] == [(p["step"], p["kind"]) for p in printed]
    assert all(r["time"].endswith("Z") for r in records)
    assert all("duration_s" in r for r in records if r["kind"] in ("model", "tool_result"))
    assert all("duration_s" not in r for r in records if r["kind"] in ("task", "tool_call", "finish"))


def test_cli_trace_out_that_cannot_be_written_exits_two_before_running(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    notes = tmp_path / "notes.json"
    code = main(
        [
            "run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX,
            "--notes", str(notes), "--trace-out", str(tmp_path / "missing" / "trace.jsonl"),
        ]
    )  # fmt: skip
    captured = capsys.readouterr()
    assert code == 2
    assert "Cannot write trace file" in captured.err
    assert captured.out == "" and not notes.exists()


def test_trace_file_is_written_while_the_run_is_going(tmp_path: Path) -> None:
    out_file = tmp_path / "trace.jsonl"
    seen: list[int] = []

    from mini_agent import cli

    @tool
    def peek() -> str:
        """Count the trace lines written so far."""
        seen.append(len(out_file.read_text(encoding="utf-8").splitlines()))
        return "ok"

    with open(out_file, "w", encoding="utf-8") as handle:
        reporter = cli._Reporter(live=False, trace_file=handle)
        model = ScriptedModel([{"tool_calls": [{"name": "peek"}]}, {"text": "done"}])
        Agent(model, ToolRegistry([peek]), on_event=reporter).run("go")
    assert seen == [3]
