"""Tests for the bugs found when the 0.3.0 changes were reviewed for 0.4.0."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mini_agent.cli import main
from mini_agent.trace import Trace

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
RUN = ["run", "task", "--script", str(EXAMPLES / "demo.json"), "--sandbox", str(EXAMPLES / "sandbox")]
FULL_DISK = Path("/dev/full")
needs_full_disk = pytest.mark.skipif(not FULL_DISK.exists(), reason="needs /dev/full")


def _process(arguments: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "mini_agent", *arguments],
        stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, env=dict(os.environ), check=False, timeout=60,
        **options,
    )  # fmt: skip


@needs_full_disk
def test_a_trace_file_on_a_full_disk_is_a_warning_not_a_crash() -> None:
    # The reference says the run carries on and a warning is printed at the end.
    # It did carry on, and then crashed with a traceback when the file was closed.
    done = _process([*RUN, "--trace-out", str(FULL_DISK)], stdout=subprocess.PIPE)
    error = done.stderr.decode("utf-8")
    assert "Traceback" not in error
    assert error.startswith("warning: the trace file is incomplete: ")
    assert done.returncode == 0
    assert b"Finished: completed after 4 step(s)" in done.stdout


@needs_full_disk
@pytest.mark.parametrize("extra", [["--json"], []])
def test_output_that_cannot_be_written_is_reported(extra: list[str]) -> None:
    # Used to end with "Exception ignored ... OSError" from the interpreter and exit code 120.
    with FULL_DISK.open("wb") as full:
        done = _process([*RUN, *extra], stdout=full)
    error = done.stderr.decode("utf-8")
    assert "Exception ignored" not in error and "Traceback" not in error
    assert error.startswith("error: the output could not be written: ")
    assert done.returncode == 1


@needs_full_disk
def test_tools_output_that_cannot_be_written_is_reported() -> None:
    with FULL_DISK.open("wb") as full:
        done = _process(["tools"], stdout=full)
    assert done.returncode == 1 and b"Traceback" not in done.stderr
    assert done.stderr.startswith(b"error: the output could not be written: ")


class _Broken:
    """A standard output whose reader has gone away."""

    encoding = "utf-8"

    def __init__(self, error: OSError) -> None:
        self.error = error

    def write(self, text: str) -> int:
        raise self.error

    def flush(self) -> None:
        raise self.error


@pytest.mark.parametrize("extra", [["--json"], []])
def test_a_reader_that_went_away_ends_the_command_quietly(
    extra: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # "mini-agent run ... | head -1": no message is wanted, and no traceback.
    monkeypatch.setattr("sys.stdout", _Broken(BrokenPipeError(32, "Broken pipe")))
    assert main([*RUN, *extra]) == 1
    monkeypatch.undo()
    assert capsys.readouterr().err == ""


def test_any_other_output_failure_says_what_happened(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdout", _Broken(OSError(28, "No space left on device")))
    assert main([*RUN, "--json"]) == 1
    monkeypatch.undo()
    assert capsys.readouterr().err == "error: the output could not be written: No space left on device\n"


def test_write_jsonl_uses_plain_newlines_on_every_platform(tmp_path: Path) -> None:
    # --trace-out already did; Trace.write_jsonl translated them on Windows.
    trace = Trace()
    trace.add(0, "task", task="t")
    trace.add(1, "finish", stopped="completed", steps=1, output="", usage={})
    trace.write_jsonl(tmp_path / "t.jsonl")
    data = (tmp_path / "t.jsonl").read_bytes()
    assert data.count(b"\n") == 2 and b"\r" not in data
