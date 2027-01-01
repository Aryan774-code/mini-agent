"""Tests for the command-line interface."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from mini_agent.cli import main

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SANDBOX = str(EXAMPLES / "sandbox")


def test_run_prints_the_trace_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["run", "Total for the widget order?", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX]
    )
    out = capsys.readouterr().out

    assert code == 0
    assert out.startswith("Task: Total for the widget order?\n")
    assert '  call:   calculator({"expression": "round(12 * 19.99, 2)"})' in out
    assert "  result: 239.88" in out
    assert "Finished: completed after 4 step(s)" in out


def test_error_recovery_script_shows_errors_and_still_completes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    script = str(EXAMPLES / "error_recovery.json")
    assert main(["run", "Try to misbehave", "--script", script, "--sandbox", SANDBOX]) == 0
    out = capsys.readouterr().out
    assert out.count("  error: ") == 4
    assert "Unknown tool 'web_search'" in out
    assert "Finished: completed after 5 step(s)" in out


def test_run_json_output_is_machine_readable(capsys: pytest.CaptureFixture[str]) -> None:
    main(["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX, "--json"])
    events = json.loads(capsys.readouterr().out)["trace"]
    assert events[0] == {"step": 0, "kind": "task", "task": "task"}
    assert events[-1]["kind"] == "finish" and events[-1]["stopped"] == "completed"


def test_run_exits_one_when_the_step_limit_is_hit(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(
        ["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX, "--max-steps", "2"]
    )
    assert code == 1
    assert "Finished: max_steps after 2 step(s)" in capsys.readouterr().out


def test_notes_file_is_written(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    notes = tmp_path / "notes.json"
    main(
        ["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX, "--notes", str(notes)]
    )
    capsys.readouterr()
    assert json.loads(notes.read_text(encoding="utf-8")) == [
        {"id": 1, "text": "Widget order 1041 total: 239.88"}
    ]


def test_usage_errors_exit_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "task", "--sandbox", SANDBOX]) == 2
    assert "--script is required" in capsys.readouterr().err

    assert main(["run", "task", "--script", str(tmp_path / "nope.json"), "--sandbox", SANDBOX]) == 2
    assert "Cannot read script" in capsys.readouterr().err

    assert main(["tools", "--sandbox", str(tmp_path / "missing")]) == 2
    assert "Sandbox directory does not exist" in capsys.readouterr().err


def test_a_damaged_notes_file_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    notes = tmp_path / "notes.json"
    notes.write_text('{"a": 1}', encoding="utf-8")
    assert main(["tools", "--sandbox", SANDBOX, "--notes", str(notes)]) == 2
    assert "is not a valid notes file" in capsys.readouterr().err


class _Console(io.TextIOWrapper):
    """A console with an old code page, as far as the program can tell."""

    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_output_survives_a_console_that_cannot_print_everything(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", _Console(raw, encoding="cp1252"))
    script = str(EXAMPLES / "demo.json")
    assert main(["run", "a → b", "--script", script, "--sandbox", SANDBOX, *extra]) == 0
    sys.stdout.flush()
    text = raw.getvalue().decode("cp1252")
    if extra:
        assert json.loads(text)["trace"][0]["task"] == "a → b"
    else:
        assert text.startswith("Task: a \\u2192 b")


# Half a character pair has no UTF-8 form: then everything is escaped.
@pytest.mark.parametrize(("task", "escaped"), [("Café, 5 €", False), ("Café \udc80", True)])
def test_json_on_a_pipe_is_utf_8_whatever_the_code_page(
    monkeypatch: pytest.MonkeyPatch, task: str, escaped: bool
) -> None:
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="replace")
    monkeypatch.setattr("sys.stdout", stream)
    script = str(EXAMPLES / "demo.json")
    assert main(["run", task, "--script", script, "--sandbox", SANDBOX, "--json"]) == 0
    assert json.loads(raw.getvalue().decode("utf-8"))["trace"][0]["task"] == task
    assert ("Café".encode() in raw.getvalue()) is not escaped
    assert (stream.encoding, stream.errors) == ("cp1252", "replace")  # as the caller had it


def test_anthropic_model_without_a_key_exits_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # No key means the CLI must stop before a client is ever constructed.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["run", "task", "--model", "anthropic", "--sandbox", SANDBOX]) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err


def test_tools_command_prints_schemas(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["tools", "--sandbox", SANDBOX]) == 0
    schemas = json.loads(capsys.readouterr().out)
    assert [schema["name"] for schema in schemas] == [
        "add_note",
        "calculator",
        "current_time",
        "list_notes",
        "read_file",
        "search_files",
        "search_notes",
    ]
    assert schemas[1]["input_schema"]["required"] == ["expression"]


def test_hidden_files_need_the_include_hidden_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".env").write_text("API_TOKEN=hunter2\n", encoding="utf-8")
    script = tmp_path / "script.json"
    step = {"tool_calls": [{"name": "search_files", "arguments": {"query": "hunter2"}}]}
    script.write_text(json.dumps({"steps": [step, {"text": "done"}]}), encoding="utf-8")
    base = ["run", "t", "--script", str(script), "--sandbox", str(tmp_path)]

    assert main(base) == 0
    assert ".env:1" not in capsys.readouterr().out
    assert main([*base, "--include-hidden"]) == 0
    assert ".env:1: API_TOKEN=hunter2" in capsys.readouterr().out
