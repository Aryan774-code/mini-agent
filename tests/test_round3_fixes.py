"""Regression tests for the bugs found when round 2 was reviewed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import pytest

from mini_agent import Agent, ModelRequest, ModelResponse, ToolCall, ToolRegistry, tool
from mini_agent.builtins.notes import NotesStore
from mini_agent.cli import main
from mini_agent.models import ScriptedModel
from mini_agent.models.base import ModelError
from mini_agent.tools import schema_for

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SANDBOX = str(EXAMPLES / "sandbox")
BOM = b"\xef\xbb\xbf"
BASE = ["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", SANDBOX]
_Tagged = Annotated[str, "0", ["extra", "metadata"]]


# --- files written by Windows editors ------------------------------------------


def test_a_script_saved_with_a_byte_order_mark_loads(tmp_path: Path) -> None:
    # Notepad and PowerShell's Out-File write "UTF-8 with BOM".
    script = tmp_path / "script.json"
    script.write_bytes(BOM + b'{"steps": [{"text": "hello"}]}\r\n')
    assert Agent(ScriptedModel.from_file(script)).run("hi").output == "hello"


def test_a_notes_file_saved_with_a_byte_order_mark_loads(tmp_path: Path) -> None:
    notes = tmp_path / "notes.json"
    notes.write_bytes(BOM + b'[{"id": 1, "text": "kept"}]\r\n')
    assert [note.text for note in NotesStore(notes).all()] == ["kept"]


def test_a_script_that_is_not_utf8_is_a_model_error_naming_the_file(tmp_path: Path) -> None:
    script = tmp_path / "latin1.json"
    script.write_bytes(b'{"steps": [{"text": "caf\xe9"}]}')
    with pytest.raises(ModelError, match=r"latin1\.json.*not UTF-8"):
        ScriptedModel.from_file(script)


def test_a_script_nested_too_deeply_is_a_model_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "deep.json"
    script.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(ModelError, match="not valid JSON"):
        ScriptedModel.from_file(script)
    assert main(["run", "task", "--script", str(script), "--sandbox", SANDBOX]) == 2
    assert "not valid JSON" in capsys.readouterr().err


# --- a misbehaving model ends the run, it does not crash it --------------------


class _Returns:
    def __init__(self, value: Any) -> None:
        self.value = value

    def generate(self, request: ModelRequest) -> Any:
        return self.value


@pytest.mark.parametrize(
    "response",
    [
        None,
        "just text",
        ModelResponse(text="x", usage={"input_tokens": None}),  # type: ignore[dict-item]
        ModelResponse(text="x", usage={"input_tokens": "many"}),  # type: ignore[dict-item]
        ModelResponse(text="x", tool_calls=(ToolCall("1", "t", {}), "not a call")),  # type: ignore[arg-type]
    ],
    ids=["none", "string", "usage-none", "usage-text", "bad-tool-call"],
)
def test_a_malformed_model_response_is_a_model_error(response: Any) -> None:
    result = Agent(_Returns(response)).run("go")
    assert result.stopped == "model_error"
    assert result.error and "response" in result.error
    assert [event.kind for event in result.trace.events] == ["task", "error", "finish"]


# --- command line ---------------------------------------------------------------


def test_a_usage_error_does_not_empty_an_existing_trace_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = tmp_path / "trace.jsonl"
    trace.write_text("from an earlier run\n", encoding="utf-8")
    for bad in (["--max-steps", "0"], ["--max-messages", "1"], ["--parallel-tools", "0"]):
        assert main([*BASE, "--trace-out", str(trace), *bad]) == 2
        assert trace.read_text(encoding="utf-8") == "from an earlier run\n"
    capsys.readouterr()


def test_require_approval_all_does_not_hide_a_misspelt_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main([*BASE, "--require-approval", "all", "--require-approval", "ad_note"])
    captured = capsys.readouterr()
    assert code == 2
    assert "Unknown tool 'ad_note'" in captured.err
    assert captured.out == ""


def test_a_tool_called_all_cannot_be_confused_with_the_keyword(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # "all" alone still gates every tool.
    assert main([*BASE, "--require-approval", "all", "--json", "--approve", "ask"]) == 0
    events = json.loads(capsys.readouterr().out)["trace"]
    assert len([e for e in events if e["kind"] == "approval"]) == 3


# --- registry and schemas -------------------------------------------------------


def test_a_negative_output_limit_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_output_chars"):
        ToolRegistry(max_output_chars=-3)


def test_an_output_limit_of_zero_keeps_only_the_notice() -> None:
    @tool
    def ten() -> str:
        """Return ten characters."""
        return "abcdefghij"

    registry = ToolRegistry([ten], max_output_chars=0)
    assert registry.execute(ToolCall("1", "ten", {})).content == "\n... [truncated 10 characters]"


def test_annotated_metadata_that_cannot_be_hashed_is_ignored() -> None:
    assert schema_for(Annotated[int, ["not", "hashable"]]) == {"type": "integer"}
    assert schema_for(Annotated[int, {"unit": "kg"}, "Weight."]) == {
        "type": "integer",
        "description": "Weight.",
    }


def test_unhashable_annotated_metadata_inside_a_container_found_by_hypothesis() -> None:
    # Failing input from tests/test_properties.py: list[Annotated[str, "0", [...]]].
    # Looking the annotation up in a dict hashed the metadata.
    inner = _Tagged
    assert schema_for(list[inner]) == {  # type: ignore[valid-type]
        "type": "array",
        "items": {"type": "string", "description": "0"},
    }
    assert schema_for(dict[str, inner])["additionalProperties"] == {  # type: ignore[valid-type]
        "type": "string",
        "description": "0",
    }

    @tool
    def tag(names: list[_Tagged]) -> str:
        """Join names."""
        return ",".join(names)

    assert tag.invoke({"names": ["a", "b"]}) == "a,b"
