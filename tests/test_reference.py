"""Checks docs/reference.md against the command line it documents."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from mini_agent.builtins import default_registry
from mini_agent.cli import build_parser

ROOT = Path(__file__).resolve().parent.parent
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")


def _commands_and_options() -> tuple[set[str], set[str]]:
    """Every subcommand and every option string the parser accepts, at any level."""
    commands: set[str] = set()
    options: set[str] = set()

    def walk(parser: argparse.ArgumentParser) -> None:
        for action in parser._actions:
            options.update(action.option_strings)
            if isinstance(action, argparse._SubParsersAction):
                for name, sub in action.choices.items():
                    commands.add(name)
                    walk(sub)

    walk(build_parser())
    return commands, options


def test_the_parser_has_the_options_this_test_expects_to_find() -> None:
    commands, options = _commands_and_options()
    assert commands == {"run", "tools"}
    assert {"--script", "--trace-out", "--require-approval", "--version", "-h", "--help"} <= options


def test_every_command_and_option_is_in_the_reference() -> None:
    commands, options = _commands_and_options()
    missing = [option for option in sorted(options) if f"`{option}" not in REFERENCE]
    assert missing == [], f"options missing from docs/reference.md: {missing}"
    for command in commands:
        assert f"`mini-agent {command} " in REFERENCE, command


def test_the_reference_documents_no_option_that_does_not_exist() -> None:
    _, options = _commands_and_options()
    documented = set(re.findall(r"`(--[a-z][a-z-]*)", REFERENCE))
    assert documented <= options, documented - options


def test_every_choice_exit_code_and_setting_is_in_the_reference() -> None:
    for choice in ("scripted", "anthropic", "ask", "deny", "allow"):
        assert choice in REFERENCE
    for code in (0, 1, 2, 130):
        assert f"\n| {code} |" in REFERENCE
    for setting in ("ANTHROPIC_API_KEY", "MINI_AGENT_MODEL", "ANTHROPIC_BASE_URL"):
        assert f"`{setting}`" in REFERENCE
    for stopped in ("completed", "max_steps", "model_error", "tool_calls_not_run", "interrupted"):
        assert f"`{stopped}`" in REFERENCE


def test_every_built_in_tool_and_trace_event_is_in_the_reference() -> None:
    for item in default_registry(ROOT / "examples" / "sandbox").tools():
        assert f"\n| `{item.name}` |" in REFERENCE, item.name
        for parameter in item.parameters["properties"]:
            assert parameter in REFERENCE
    for name in ("search_documents", "extract_invoice"):
        assert f"\n| `{name}` |" in REFERENCE, name
    for kind in ("task", "model", "tool_call", "approval", "tool_result", "error", "finish"):
        assert f"\n| `{kind}` |" in REFERENCE, kind
