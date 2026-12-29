"""Run every scenario in this directory through the command line and score it.

    python examples/scenarios/run_scenarios.py

A scenario is a script for the scripted model (``steps``) with a ``task``, extra
command-line ``options``, the ``answers`` typed at approval prompts, and an
``expect`` block describing the run that must result. Each one is run exactly
as a user would run it:

    mini-agent run TASK --script FILE --sandbox examples/sandbox --json --approve ask OPTIONS

so the tools are really executed. Nothing here needs a network or an API key.
The exit code is 0 when every scenario passes and 1 otherwise.

In ``options``, ``{python}`` stands for the running Python interpreter,
``{fakes}`` for the ``fakes`` directory beside this file and ``{sandbox}`` for
``examples/sandbox``. The scenarios for the optional tools use them to run
stand-in programs written in Python in place of docuquery and
invoice-extractor, which are separate projects and are not installed here.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mini_agent.cli import main

HERE = Path(__file__).resolve().parent
SANDBOX = HERE.parent / "sandbox"
FAKES = HERE / "fakes"


class _Terminal(io.StringIO):
    """Stands in for a keyboard: answers approval prompts from a list."""

    def __init__(self, answers: list[str]) -> None:
        super().__init__()
        self._answers = iter(answers)

    def isatty(self) -> bool:
        return True

    def readline(self, *args: Any) -> str:
        return next(self._answers, "") + "\n"


class _NoTerminal(io.StringIO):
    """Stands in for a pipe or a cron job: there is nobody to ask."""

    def isatty(self) -> bool:
        return False


def scenario_files() -> list[Path]:
    """Every scenario file, in name order."""
    return sorted(HERE.glob("*.json"))


@contextlib.contextmanager
def _stdin(replacement: io.StringIO) -> Iterator[None]:
    original = sys.stdin
    sys.stdin = replacement
    try:
        yield
    finally:
        sys.stdin = original


def run_scenario(path: Path) -> list[str]:
    """Run one scenario and return what differed from its ``expect`` block (empty: it passed)."""
    scenario = json.loads(path.read_text(encoding="utf-8"))
    expect = scenario["expect"]
    # Inside a JSON list the paths need their backslashes doubled, hence json.dumps.
    places = {
        "{python}": json.dumps(sys.executable)[1:-1],
        "{fakes}": json.dumps(FAKES.as_posix())[1:-1],
        "{sandbox}": json.dumps(SANDBOX.as_posix())[1:-1],
    }
    options = []
    for option in scenario.get("options", []):
        for name, value in places.items():
            option = option.replace(name, value)
        options.append(option)
    # --json alone never asks; the scenarios are about what happens when it does.
    policy = [] if "--approve" in options else ["--approve", "ask"]
    arguments = [
        "run", scenario["task"], "--script", str(path), "--sandbox", str(SANDBOX), "--json",
        *policy, *options,
    ]  # fmt: skip
    answers = scenario.get("answers")
    terminal = _NoTerminal() if answers is None else _Terminal(answers)
    stdout, stderr = io.StringIO(), io.StringIO()
    with _stdin(terminal), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        exit_code = main(arguments)

    problems: list[str] = []

    def check(what: str, actual: Any, wanted: Any) -> None:
        if actual != wanted:
            problems.append(f"{what}: expected {wanted!r}, got {actual!r}")

    check("exit code", exit_code, expect["exit_code"])
    try:
        result = json.loads(stdout.getvalue())
        events = result["trace"]
    except (json.JSONDecodeError, TypeError, KeyError):
        return [*problems, f"no JSON result was printed (stderr: {stderr.getvalue().strip()!r})"]

    finish = events[-1]
    # The summary fields must say what the trace says.
    check("result stop_reason", result.get("stop_reason"), finish.get("stopped"))
    check("result answer", result.get("answer"), finish.get("output"))
    check("result steps", result.get("steps"), finish.get("steps"))
    check("result ok", result.get("ok"), exit_code == 0)
    check("last event", finish["kind"], "finish")
    check("stopped", finish.get("stopped"), expect["stopped"])
    check("steps", finish.get("steps"), expect["steps"])
    if "output" in expect:
        check("final answer", finish.get("output"), expect["output"])
    if "output_matches" in expect and not re.fullmatch(expect["output_matches"], finish.get("output", "")):
        problems.append(f"final answer {finish.get('output')!r} does not match {expect['output_matches']!r}")

    results = [event for event in events if event["kind"] == "tool_result"]
    check(
        "result tool_calls",
        [(call["name"], call["is_error"], call["content"]) for call in result.get("tool_calls", [])],
        [(event["name"], event["is_error"], event["content"]) for event in results],
    )
    wanted_results = expect.get("tool_results", [])
    check("number of tool results", len(results), len(wanted_results))
    for number, (actual, wanted) in enumerate(zip(results, wanted_results), start=1):
        where = f"tool result {number}"
        check(f"{where} name", actual["name"], wanted["name"])
        check(f"{where} is_error", actual["is_error"], wanted["is_error"])
        if "content" in wanted:
            check(f"{where} content", actual["content"], wanted["content"])
        if "matches" in wanted and not re.fullmatch(wanted["matches"], actual["content"]):
            problems.append(f"{where} content {actual['content']!r} does not match {wanted['matches']!r}")

    approvals = [event["approved"] for event in events if event["kind"] == "approval"]
    check("approval decisions", approvals, expect.get("approvals", []))
    check("approval questions asked", stderr.getvalue().count("[y/N]"), expect.get("prompts", 0))
    if "error_matches" in expect:
        errors = [event["message"] for event in events if event["kind"] == "error"]
        if not any(re.fullmatch(expect["error_matches"], message) for message in errors):
            problems.append(f"no error event matches {expect['error_matches']!r}: {errors!r}")
    if "dropped" in expect:
        models = [event for event in events if event["kind"] == "model"]
        check("messages dropped on the last model call", models[-1]["dropped"], expect["dropped"])
    return problems


def run_all() -> dict[str, list[str]]:
    """Run every scenario. Maps each file name to its list of problems."""
    return {path.name: run_scenario(path) for path in scenario_files()}


def report() -> int:
    """Print one line per scenario and a total; return a process exit code."""
    outcomes = run_all()
    for name, problems in outcomes.items():
        print(f"{'PASS' if not problems else 'FAIL'}  {name}")
        for problem in problems:
            print(f"      {problem}")
    passed = sum(not problems for problems in outcomes.values())
    print(f"\n{passed} of {len(outcomes)} scenarios passed")
    return 0 if passed == len(outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(report())
