"""The machine contract: what docs/integration.md promises, checked against real runs."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import mini_agent
from mini_agent import Agent, ToolRegistry, tool
from mini_agent.builtins import default_registry
from mini_agent.cli import main
from mini_agent.integration import SCHEMA_VERSION, approver_for, result_to_dict, run_task
from mini_agent.models import ScriptedModel

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
SANDBOX = str(EXAMPLES / "sandbox")
DOC = (ROOT / "docs" / "integration.md").read_text(encoding="utf-8").replace("\r\n", "\n")
RUN = ["run", "What do 40 gaskets at 0.85 come to?", "--script",
       str(EXAMPLES / "scenarios" / "01_calculator.json"), "--sandbox", SANDBOX]  # fmt: skip
_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}


def _section(heading: str) -> str:
    """The text of one section of the page, up to the next heading of any level."""
    start = DOC.index(f"\n{heading}\n")
    end = re.search(r"\n#{2,3} ", DOC[start + len(heading) + 2 :])
    return DOC[start : start + len(heading) + 2 + end.start()] if end else DOC[start:]


def _documented_fields(heading: str) -> dict[str, list[str]]:
    """Field name to allowed type names, read from the table under ``heading``."""
    rows = re.findall(r"^\| `(\w+)` \| ([a-z ]+) \|", _section(heading), flags=re.MULTILINE)
    assert rows, heading
    return {name: kinds.split(" or ") for name, kinds in rows}


def _check_shape(value: dict[str, Any], heading: str) -> None:
    fields = _documented_fields(heading)
    assert set(value) == set(fields), heading
    for name, kinds in fields.items():
        item = value[name]
        allowed = tuple(kind for name_ in kinds for kind in _TYPES[name_])
        assert isinstance(item, allowed), (name, item)
        if isinstance(item, bool):  # bool is an int in Python, but not in JSON
            assert "boolean" in kinds, (name, item)


def _json_block_after(command: str) -> Any:
    """The first ``json`` block that follows a command line shown on the page."""
    rest = DOC[DOC.index(command) :]
    match = re.search(r"```json\n(.*?)\n```", rest, flags=re.DOTALL)
    assert match is not None
    return json.loads(match.group(1))


def _without_durations(result: dict[str, Any]) -> dict[str, Any]:
    for call in result["tool_calls"]:
        assert call["duration_s"] is None or call["duration_s"] >= 0
        call["duration_s"] = None
    return result


def _run_json(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, Any, str]:
    code = main(arguments)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


# --- run --json -----------------------------------------------------------------


def test_run_json_matches_the_documented_example_and_shape(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    command = 'mini-agent run "What do 40 gaskets at 0.85 come to?" --script examples/scenarios/01_calculator.json --json'
    assert command in DOC
    monkeypatch.chdir(ROOT)
    code, result, err = _run_json(
        ["run", "What do 40 gaskets at 0.85 come to?", "--script",
         "examples/scenarios/01_calculator.json", "--json"],
        capsys,
    )  # fmt: skip
    assert code == 0 and err == ""
    _check_shape(result, "### Result fields")
    for call in result["tool_calls"]:
        _check_shape(call, "### Fields of each `tool_calls` entry")
    assert result["schema_version"] == SCHEMA_VERSION == 1
    assert _without_durations(result) == _without_durations(_json_block_after(command))


def test_the_shape_holds_for_a_run_that_fails_and_one_with_approvals(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Ends early: the result is still one whole object.
    code, result, _ = _run_json(
        ["run", "t", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX, "--json", "--max-steps", "2"],
        capsys,
    )
    assert code == 1 and result["ok"] is False and result["stop_reason"] == "max_steps"
    _check_shape(result, "### Result fields")
    assert result["steps"] == 2 and len(result["tool_calls"]) == 2

    code, result, _ = _run_json(
        ["run", "t", "--script", str(EXAMPLES / "scenarios" / "15_script_runs_out.json"),
         "--sandbox", SANDBOX, "--json"],
        capsys,
    )  # fmt: skip
    assert code == 1 and result["stop_reason"] == "model_error"
    assert isinstance(result["error"], str) and result["error"]
    _check_shape(result, "### Result fields")

    code, result, _ = _run_json(
        ["run", "t", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX, "--json",
         "--require-approval", "add_note"],
        capsys,
    )  # fmt: skip
    assert code == 0
    for call in result["tool_calls"]:
        _check_shape(call, "### Fields of each `tool_calls` entry")
    assert [(c["name"], c["approved"], c["is_error"]) for c in result["tool_calls"]] == [
        ("search_files", None, False),
        ("calculator", None, False),
        ("add_note", False, True),
    ]


@pytest.mark.parametrize("code_page", [None, "cp1252"])  # None: what this machine uses by itself
def test_json_mode_writes_only_json_to_stdout_in_a_real_process(tmp_path: Path, code_page: str | None) -> None:
    env = {name: value for name, value in os.environ.items() if name not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    if code_page is not None:
        env["PYTHONIOENCODING"] = code_page
    command = ["run", "What do 40 gaskets at 0.85 € come to, José?", *RUN[2:], "--json"]
    done = subprocess.run(
        [sys.executable, "-m", "mini_agent", *command, "--trace-out", str(tmp_path / "t.jsonl")],
        capture_output=True, stdin=subprocess.DEVNULL, env=env, check=False, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0 and done.stderr == b""
    result = json.loads(done.stdout.decode("utf-8"))
    assert result["trace"][0]["task"] == "What do 40 gaskets at 0.85 € come to, José?"
    assert "0.85 € come to, José?".encode() in done.stdout
    assert result["answer"] == "40 gaskets come to 34.0."


def test_tools_json_matches_the_documented_example_and_shape(capsys: pytest.CaptureFixture[str]) -> None:
    code, listing, err = _run_json(["tools", "--json", "--sandbox", SANDBOX], capsys)
    assert code == 0 and err == ""
    _check_shape(listing, "### Fields of `tools --json`")
    assert listing["tools"] == default_registry(SANDBOX).schemas()
    documented = _json_block_after("mini-agent tools --json\n```")
    assert documented == {**listing, "tools": listing["tools"][:1]}
    # Without --json the bare list is printed, as in 0.3.0.
    assert main(["tools", "--sandbox", SANDBOX]) == 0
    assert json.loads(capsys.readouterr().out) == listing["tools"]


# --- exit codes -----------------------------------------------------------------


def test_every_documented_exit_code_is_in_the_table() -> None:
    table = _section("## Exit codes")
    for code in (0, 1, 2, 130):
        assert f"\n| {code} |" in table


def test_exit_code_2_for_bad_usage_and_bad_input_leaves_stdout_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:  # argparse: an option that does not exist
        main([*RUN, "--json", "--no-such-option"])
    assert caught.value.code == 2
    assert capsys.readouterr().out == ""
    with pytest.raises(SystemExit) as caught:
        main([*RUN, "--json", "--approve", "maybe"])
    assert caught.value.code == 2
    capsys.readouterr()

    bad_script = tmp_path / "bad.json"
    bad_script.write_text("{not json", encoding="utf-8")
    for arguments in (
        ["run", "t", "--script", str(tmp_path / "missing.json"), "--json"],
        ["run", "t", "--script", str(bad_script), "--json"],
        ["run", "t", "--json"],
        [*RUN[:-1], str(tmp_path / "no-such-dir"), "--json"],
        [*RUN, "--json", "--require-approval", "no_such_tool"],
        ["run", "t", "--model", "anthropic", "--json"],
        ["tools", "--json", "--sandbox", str(tmp_path / "no-such-dir")],
    ):
        assert main(arguments) == 2, arguments
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err.startswith("error: "), arguments


def test_exit_code_130_when_interrupted_leaves_stdout_empty(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(self: ScriptedModel, request: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(ScriptedModel, "generate", interrupted)
    assert main([*RUN, "--json"]) == 130
    captured = capsys.readouterr()
    assert captured.out == "" and "interrupted" in captured.err


# --- approval policy ------------------------------------------------------------


class _Terminal(io.StringIO):
    """A terminal with someone at it who would say yes, if asked."""

    asked = 0

    def isatty(self) -> bool:
        return True

    def readline(self, *args: Any) -> str:
        self.asked += 1
        return "y\n"


def _note_calls(arguments: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[Any, str]:
    code = main(["run", "t", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX,
                 "--require-approval", "add_note", *arguments])  # fmt: skip
    captured = capsys.readouterr()
    assert code == 0
    return captured.out, captured.err


def test_json_mode_never_asks_even_with_someone_at_the_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal = _Terminal()
    monkeypatch.setattr("sys.stdin", terminal)
    out, err = _note_calls(["--json"], capsys)
    (note,) = [call for call in json.loads(out)["tool_calls"] if call["name"] == "add_note"]
    assert terminal.asked == 0 and err == ""
    assert note["approved"] is False and note["is_error"] is True
    assert note["content"] == "add_note did not run: approval denied (the approval policy is 'deny')"


def test_approve_allow_runs_gated_calls_without_asking(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal = _Terminal()
    monkeypatch.setattr("sys.stdin", terminal)
    out, err = _note_calls(["--json", "--approve", "allow"], capsys)
    (note,) = [call for call in json.loads(out)["tool_calls"] if call["name"] == "add_note"]
    assert terminal.asked == 0 and err == ""
    assert note["approved"] is True and note["content"] == "Saved note 1."


def test_text_mode_still_asks_by_default_and_obeys_the_policy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal = _Terminal()
    monkeypatch.setattr("sys.stdin", terminal)
    out, err = _note_calls([], capsys)
    assert terminal.asked == 1 and "[y/N]" in err and "approval: approved (by the user)" in out
    out, err = _note_calls(["--approve", "deny"], capsys)
    assert terminal.asked == 1 and err == "" and "approval: denied" in out
    out, err = _note_calls(["--approve", "ask", "--json"], capsys)
    assert terminal.asked == 2 and "[y/N]" in err


def test_an_unknown_policy_name_approves_nothing() -> None:
    with pytest.raises(ValueError, match="Unknown approval policy"):
        approver_for("yes")
    with pytest.raises(ValueError, match="Unknown approval policy"):
        run_task("t", ScriptedModel([{"text": "hi"}]), approve="always")  # type: ignore[arg-type]


# --- the Python entry point -----------------------------------------------------


def test_run_task_returns_what_the_command_prints(capsys: pytest.CaptureFixture[str]) -> None:
    _, printed, _ = _run_json([*RUN, "--json"], capsys)
    script = json.loads((EXAMPLES / "scenarios" / "01_calculator.json").read_text(encoding="utf-8"))
    returned = run_task(
        "What do 40 gaskets at 0.85 come to?",
        ScriptedModel(script["steps"]),
        default_registry(SANDBOX),
        model_label="scripted",
    )
    assert _without_durations(returned) == _without_durations(printed)
    assert json.loads(json.dumps(returned)) == returned
    assert mini_agent.run_task is run_task and mini_agent.result_to_dict is result_to_dict
    assert mini_agent.SCHEMA_VERSION == SCHEMA_VERSION


def test_run_task_denies_by_default_and_takes_a_policy_or_a_function() -> None:
    ran: list[str] = []

    @tool(requires_approval=True)
    def send(text: str) -> str:
        """Send something."""
        ran.append(text)
        return "sent"

    def fresh() -> ScriptedModel:
        return ScriptedModel([{"tool_calls": [{"name": "send", "arguments": {"text": "x"}}]}, {"text": "ok"}])

    denied = run_task("t", fresh(), ToolRegistry([send]))
    assert ran == [] and denied["tool_calls"][0]["approved"] is False and denied["ok"] is True
    assert denied["model"] == "ScriptedModel" and denied["usage"] == {"input_tokens": 0, "output_tokens": 0}
    allowed = run_task("t", fresh(), ToolRegistry([send]), approve="allow")
    assert ran == ["x"] and allowed["tool_calls"][0]["content"] == "sent"
    chosen = run_task("t", fresh(), ToolRegistry([send]), approve=lambda call: call.arguments["text"] == "x")
    assert ran == ["x", "x"] and chosen["tool_calls"][0]["approved"] is True


def test_result_to_dict_marks_a_call_that_never_got_its_result() -> None:
    @tool
    def stop() -> str:
        """Interrupt the run."""
        raise KeyboardInterrupt

    agent = Agent(ScriptedModel([{"tool_calls": [{"name": "stop"}]}]), ToolRegistry([stop]))
    captured = []
    agent.on_event = captured.append
    with pytest.raises(KeyboardInterrupt):
        agent.run("t")
    from mini_agent.agent import AgentResult
    from mini_agent.trace import Trace

    result = result_to_dict(AgentResult("", "interrupted", 1, Trace(captured)))
    assert result["ok"] is False and result["stop_reason"] == "interrupted"
    assert result["tool_calls"] == [
        {"step": 1, "id": "call_1", "name": "stop", "arguments": {}, "approved": None,
         "is_error": None, "content": None, "duration_s": None}
    ]  # fmt: skip


def test_the_python_example_on_the_page_prints_what_the_page_shows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    section = _section("## From Python")
    code = re.search(r"```python\n(.*?)\n```", section, flags=re.DOTALL)
    shown = re.search(r"Output:\n\n```\n(.*?)\n```", section, flags=re.DOTALL)
    assert code is not None and shown is not None
    monkeypatch.chdir(ROOT)
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(compile(code.group(1), "integration.md", "exec"), {"__name__": "example"})  # noqa: S102
    assert printed.getvalue().rstrip("\n") == shown.group(1)


def test_the_page_lists_every_policy_and_the_readme_links_to_it() -> None:
    for policy in ("deny", "allow", "ask"):
        assert f"\n| `{policy}` |" in _section("## Approval without a person")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/integration.md" in readme and "## Stability" in readme
