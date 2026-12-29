"""Tests for how the package is run and described."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

import mini_agent
from mini_agent.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_python_dash_m_prints_the_version() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "mini_agent", "--version"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0
    assert done.stdout.strip() == f"mini-agent {mini_agent.__version__}"


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--version"])
    assert caught.value.code == 0
    assert capsys.readouterr().out.strip() == f"mini-agent {mini_agent.__version__}"


def test_the_version_is_written_in_one_place() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in pyproject
    assert not re.search(r'^version\s*=\s*"', pyproject, flags=re.MULTILINE)
    assert re.fullmatch(r"\d+\.\d+\.\d+", mini_agent.__version__)


def test_the_changelog_has_a_section_for_this_version() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {mini_agent.__version__} - " in changelog
    assert "## Unreleased" not in changelog


def test_the_typing_marker_is_shipped() -> None:
    assert (Path(mini_agent.__file__).parent / "py.typed").is_file()


def test_the_source_archive_lists_the_examples_and_documents() -> None:
    # The README says the examples come with the source archive.
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    for needed in ("recursive-include examples", "recursive-include docs", "SECURITY.md"):
        assert needed in manifest
