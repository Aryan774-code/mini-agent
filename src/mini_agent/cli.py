"""Command-line interface: ``mini-agent run`` and ``mini-agent tools``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .agent import Agent
from .approval import Decision
from .builtins import default_registry
from .memory import ConversationMemory
from .models.base import Model, ModelError
from .models.scripted import ScriptedModel
from .trace import Trace
from .types import ToolCall


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for the ``mini-agent`` command."""
    parser = argparse.ArgumentParser(
        prog="mini-agent", description="A minimal tool-calling agent."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add_tool_options(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--sandbox",
            default=".",
            help="Directory search_files and read_file may read (default: current directory).",
        )
        sub.add_argument(
            "--notes", default=None, help="JSON file for persisting notes (default: in memory)."
        )

    run = commands.add_parser("run", help="Run the agent on a task and print the trace.")
    run.add_argument("task", help="What the agent should do.")
    run.add_argument(
        "--model",
        choices=["scripted", "anthropic"],
        default="scripted",
        help="Model backend (default: scripted, which is offline).",
    )
    run.add_argument("--script", help="JSON script for the scripted model.")
    run.add_argument("--max-steps", type=int, default=8, help="Maximum model calls (default: 8).")
    run.add_argument(
        "--max-messages",
        type=int,
        default=40,
        help="Messages kept in the model's context window (default: 40).",
    )
    run.add_argument(
        "--require-approval",
        action="append",
        default=[],
        metavar="TOOL",
        help="Ask on the terminal before each call to TOOL; repeat for several tools, or "
        "use 'all'. Without an interactive terminal these calls are denied.",
    )
    run.add_argument("--json", action="store_true", help="Print the trace as JSON.")
    add_tool_options(run)

    tools = commands.add_parser("tools", help="Print the built-in tool definitions as JSON.")
    add_tool_options(tools)
    return parser


def _build_model(args: argparse.Namespace) -> Model:
    if args.model == "scripted":
        if not args.script:
            raise ModelError("--script is required with --model scripted")
        return ScriptedModel.from_file(args.script)
    from .models.anthropic import AnthropicModel

    return AnthropicModel()


def ask_on_terminal(call: ToolCall) -> Decision:
    """Approver that asks the person at the terminal; denies when there is none.

    The question goes to stderr so that ``--json`` output stays clean. Arguments
    are shown as ASCII-only JSON, so control characters in them cannot disguise
    what is being approved.
    """
    if sys.stdin is None or not sys.stdin.isatty():
        return Decision(False, "approval needs an interactive terminal")
    print(f"Approve {call.name}({json.dumps(call.arguments)})? [y/N] ", end="", file=sys.stderr)
    sys.stderr.flush()
    if sys.stdin.readline().strip().lower() in ("y", "yes"):
        return Decision(True, "by the user")
    return Decision(False, "by the user")


def _print_trace(trace: Trace, as_json: bool) -> None:
    """Print the trace, escaping what the output encoding cannot represent."""
    text = json.dumps(trace.to_dict(), indent=2, ensure_ascii=False) if as_json else trace.render()
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        if as_json:
            text = json.dumps(trace.to_dict(), indent=2)
        else:
            text = text.encode(encoding, "backslashreplace").decode(encoding)
    print(text)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = build_parser().parse_args(argv)
    try:
        registry = default_registry(args.sandbox, notes_path=args.notes)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.command == "tools":
        print(json.dumps(registry.schemas(), indent=2))
        return 0

    try:
        names = [item.name for item in registry.tools()]
        gated = names if "all" in args.require_approval else args.require_approval
        registry.require_approval(*gated)
        model = _build_model(args)
        agent = Agent(
            model,
            registry,
            max_steps=args.max_steps,
            memory=ConversationMemory(args.max_messages),
            approver=ask_on_terminal,
        )
    except (ModelError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        result = agent.run(args.task)
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    _print_trace(result.trace, args.json)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
