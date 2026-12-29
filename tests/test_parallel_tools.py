"""Tests for running the tool calls of one turn at the same time."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Agent, Decision, ToolCall, ToolRegistry, tool
from mini_agent.builtins.notes import NotesStore, make_notes_tools
from mini_agent.cli import main
from mini_agent.models import ScriptedModel

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _calls(*specs: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"name": name, "arguments": arguments} for name, arguments in specs]


def _agent(tools: list[Any], calls: list[dict[str, Any]], **options: Any) -> Agent:
    model = ScriptedModel([{"tool_calls": calls}, {"text": "done"}])
    return Agent(model, ToolRegistry(tools), **options)


def test_ungated_calls_overlap_and_results_keep_call_order() -> None:
    barrier = threading.Barrier(3, timeout=5)
    threads: set[str] = set()

    @tool
    def meet(label: str, delay: float) -> str:
        """Wait until all three calls are running at once."""
        barrier.wait()
        threads.add(threading.current_thread().name)
        time.sleep(delay)
        return label

    calls = _calls(
        ("meet", {"label": "a", "delay": 0.06}),
        ("meet", {"label": "b", "delay": 0.03}),
        ("meet", {"label": "c", "delay": 0.0}),
    )
    agent = _agent([meet], calls, parallel_tools=3)
    result = agent.run("go")

    assert result.ok
    assert len(threads) == 3  # a broken barrier would have produced errors instead
    assert [e.data["content"] for e in result.trace.of_kind("tool_result")] == ["a", "b", "c"]
    tool_message = agent.memory.messages[2]
    assert [r.call_id for r in tool_message.tool_results] == ["call_1", "call_2", "call_3"]
    kinds = [e.kind for e in result.trace.events if e.step == 1]
    assert kinds == ["model", *["tool_call"] * 3, *["tool_result"] * 3]


def test_the_default_runs_calls_one_after_another() -> None:
    running = 0
    peak = 0
    lock = threading.Lock()

    @tool
    def work() -> str:
        """Notice whether another call is running."""
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.01)
        with lock:
            running -= 1
        return threading.current_thread().name

    result = _agent([work], _calls(("work", {}), ("work", {}), ("work", {}))).run("go")
    assert peak == 1
    assert {e.data["content"] for e in result.trace.of_kind("tool_result")} == {
        threading.current_thread().name
    }
    kinds = [e.kind for e in result.trace.events if e.step == 1]
    assert kinds == ["model", *["tool_call", "tool_result"] * 3]


def test_parallel_is_faster_than_sequential() -> None:
    @tool
    def nap() -> str:
        """Sleep briefly."""
        time.sleep(0.2)
        return "ok"

    calls = _calls(*[("nap", {})] * 4)
    started = time.perf_counter()
    assert _agent([nap], calls, parallel_tools=4).run("go").ok
    assert time.perf_counter() - started < 0.7  # four in a row would take 0.8 s


def test_calls_needing_approval_run_on_the_calling_thread_in_order() -> None:
    main_thread = threading.current_thread().name
    asked: list[str] = []
    ran: dict[str, str] = {}

    @tool(requires_approval=True)
    def delete(name: str) -> str:
        """Delete something."""
        ran[name] = threading.current_thread().name
        return f"deleted {name}"

    @tool
    def look(name: str) -> str:
        """Look at something."""
        ran[name] = threading.current_thread().name
        return f"saw {name}"

    def approver(call: ToolCall) -> Decision:
        asked.append(threading.current_thread().name)
        return Decision(call.arguments["name"] != "b", "policy")

    calls = _calls(
        ("look", {"name": "x"}),
        ("delete", {"name": "a"}),
        ("look", {"name": "y"}),
        ("delete", {"name": "b"}),
        ("nope", {}),
    )
    result = _agent([delete, look], calls, approver=approver, parallel_tools=4).run("go")

    assert asked == [main_thread, main_thread]
    assert ran["a"] == main_thread and "b" not in ran
    assert ran["x"] != main_thread and ran["y"] != main_thread
    results = result.trace.of_kind("tool_result")
    assert [e.data["content"] for e in results] == [
        "saw x",
        "deleted a",
        "saw y",
        "delete did not run: approval denied (policy)",
        "Unknown tool 'nope'. Available: delete, look",
    ]
    assert [e.data["is_error"] for e in results] == [False, False, False, True, True]
    assert [e.data["approved"] for e in result.trace.of_kind("approval")] == [True, False]


def test_a_failing_tool_does_not_affect_the_others() -> None:
    @tool
    def maybe(fail: bool) -> str:
        """Fail on request."""
        if fail:
            raise RuntimeError("boom")
        return "fine"

    calls = _calls(("maybe", {"fail": True}), ("maybe", {"fail": False}), ("maybe", {"fail": "x"}))
    result = _agent([maybe], calls, parallel_tools=2).run("go")
    contents = [e.data["content"] for e in result.trace.of_kind("tool_result")]
    assert contents == [
        "maybe failed: RuntimeError: boom",
        "fine",
        "arguments.fail: expected boolean, got str",
    ]
    assert result.ok


def test_parallel_notes_get_distinct_numbers(tmp_path: Path) -> None:
    store = NotesStore(tmp_path / "notes.json")
    calls = _calls(*[("add_note", {"text": f"note {i}"}) for i in range(12)])
    result = _agent(make_notes_tools(store), calls, parallel_tools=6).run("go")

    assert all(not e.data["is_error"] for e in result.trace.of_kind("tool_result"))
    assert sorted(note.id for note in store.all()) == list(range(1, 13))
    assert len(NotesStore(tmp_path / "notes.json")) == 12


def test_parallel_tools_must_be_positive(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(ValueError, match="parallel_tools"):
        Agent(ScriptedModel([]), parallel_tools=0)
    script = str(EXAMPLES / "demo.json")
    sandbox = str(EXAMPLES / "sandbox")
    assert main(["run", "t", "--script", script, "--sandbox", sandbox, "--parallel-tools", "0"]) == 2
    assert "parallel_tools must be at least 1" in capsys.readouterr().err


def test_cli_parallel_run_gives_the_same_results(capsys: pytest.CaptureFixture[str]) -> None:
    script = str(EXAMPLES / "error_recovery.json")
    sandbox = str(EXAMPLES / "sandbox")
    assert main(["run", "t", "--script", script, "--sandbox", sandbox, "--json"]) == 0
    sequential = capsys.readouterr().out
    assert main(["run", "t", "--script", script, "--sandbox", sandbox, "--json", "--parallel-tools", "4"]) == 0
    parallel = capsys.readouterr().out


    def results(text: str) -> list[Any]:
        return [e["content"] for e in json.loads(text)["trace"] if e["kind"] == "tool_result"]

    assert results(parallel) == results(sequential)
