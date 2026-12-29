"""Runs the end-to-end scenarios in examples/scenarios through the command line."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path
from types import ModuleType

import pytest

from mini_agent.builtins import default_registry

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "examples" / "scenarios"


def _load_runner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("run_scenarios", SCENARIOS / "run_scenarios.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = _load_runner()
FILES: list[Path] = runner.scenario_files()


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_scenario(path: Path) -> None:
    assert runner.run_scenario(path) == []


def test_the_scenarios_cover_what_they_are_meant_to() -> None:
    covered: set[str] = set()
    for path in FILES:
        covered.update(json.loads(path.read_text(encoding="utf-8"))["covers"])
    builtin = {item.name for item in default_registry(ROOT / "examples" / "sandbox").tools()}
    assert len(FILES) >= 10
    assert builtin <= covered
    assert {"approval_denied", "tool_error", "step_limit", "unknown_tool"} <= covered


def test_the_runner_notices_a_wrong_expectation(tmp_path: Path) -> None:
    # A scorer that cannot fail would make the pass count meaningless.
    original = SCENARIOS / "09_tool_error_fed_back.json"
    for change in (
        lambda e: e.update(exit_code=1),
        lambda e: e.update(stopped="max_steps"),
        lambda e: e.update(steps=7),
        lambda e: e.update(output="something else"),
        lambda e: e["tool_results"][0].update(is_error=False),
        lambda e: e["tool_results"][1].update(content="0.5"),
        lambda e: e["tool_results"].pop(),
        lambda e: e.update(approvals=[True]),
        lambda e: e.update(prompts=1),
    ):
        scenario = json.loads(original.read_text(encoding="utf-8"))
        change(scenario["expect"])
        copy = tmp_path / original.name
        copy.write_text(json.dumps(scenario), encoding="utf-8")
        assert runner.run_scenario(copy) != []
    shutil.copy(original, tmp_path / "unchanged.json")
    assert runner.run_scenario(tmp_path / "unchanged.json") == []


def test_the_report_counts_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert runner.report() == 0
    out = capsys.readouterr().out
    assert out.count("PASS  ") == len(FILES) and "FAIL" not in out
    assert f"{len(FILES)} of {len(FILES)} scenarios passed" in out


def test_the_readme_reports_the_real_number_of_scenarios() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    match = re.search(r"(\d+) of (\d+) scenarios pass", readme)
    assert match, "the README must report how many scenarios pass"
    assert match.group(1) == match.group(2) == str(len(FILES))
