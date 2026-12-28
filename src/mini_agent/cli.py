"""Command-line interface: ``mini-agent run`` and ``mini-agent tools``."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import IO

from . import __version__
from .agent import Agent
from .approval import Decision
from .builtins import default_registry
from .memory import ConversationMemory
from .models.base import Model, ModelError
from .models.scripted import ScriptedModel
from .trace import Trace, TraceEvent, escape_control, render_event
from .types import ToolCall


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for the ``mini-agent`` command."""
    parser = argparse.ArgumentParser(
        prog="mini-agent", description="A minimal tool-calling agent."
    )
    parser.add_argument("--version", action="version", version=f"mini-agent {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def add_tool_options(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--sandbox",
            default=".",
            help="Directory search_files and read_file may read (default: current directory).",
        )
        sub.add_argument(
            "--include-hidden",
            action="store_true",
            help="Let search_files and read_file see dotfiles and dot-directories such as "
            ".env and .git. They are skipped by default because they often hold secrets.",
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
    run.add_argument(
        "--parallel-tools",
        type=int,
        default=1,
        metavar="N",
        help="Run up to N tool calls of one model turn at the same time (default: 1, one "
        "after another). Calls that need approval are always run one at a time.",
    )
    run.add_argument(
        "--json",
        action="store_true",
        help="Print the trace as JSON when the run ends, instead of text as it happens.",
    )
    run.add_argument(
        "--trace-out",
        metavar="FILE",
        help="Also write the trace to FILE as JSON Lines, one event per line as it happens, "
        "with a timestamp and the duration of each model and tool call.",
    )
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

    The question goes to stderr so that ``--json`` output stays clean. The tool
    name has its control characters escaped and the arguments are shown as
    ASCII-only JSON, so neither can disguise what is being approved.
    """
    if sys.stdin is None or not sys.stdin.isatty():
        return Decision(False, "approval needs an interactive terminal")
    name = escape_control(call.name).replace("\n", "\\n")
    print(f"Approve {name}({json.dumps(call.arguments)})? [y/N] ", end="", file=sys.stderr)
    sys.stderr.flush()
    if sys.stdin.readline().strip().lower() in ("y", "yes"):
        return Decision(True, "by the user")
    return Decision(False, "by the user")


def _printable(text: str) -> str:
    """Return ``text`` with what the output encoding cannot represent backslash-escaped."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        return text.encode(encoding, "backslashreplace").decode(encoding)
    return text


def _print_json(trace: Trace) -> None:
    """Print the trace as JSON, falling back to ASCII when the console needs it."""
    text = json.dumps(trace.to_dict(), indent=2, ensure_ascii=False)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        text = json.dumps(trace.to_dict(), indent=2)
    print(text)


class _Reporter:
    """Receives trace events as they happen: prints them and writes the trace file."""

    def __init__(self, live: bool, trace_file: IO[str] | None = None) -> None:
        self._live = live
        self._file = trace_file
        self._previous_step = 0
        self.file_error: str | None = None

    def write_to(self, trace_file: IO[str]) -> None:
        """Start writing each event to ``trace_file`` as a line of JSON."""
        self._file = trace_file

    def __call__(self, event: TraceEvent) -> None:
        if self._file is not None and self.file_error is None:
            try:
                self._file.write(json.dumps(event.to_record(), default=str) + "\n")
                self._file.flush()
            except OSError as exc:
                self.file_error = exc.strerror or type(exc).__name__
        if self._live:
            lines = render_event(event, self._previous_step)
            if event.kind not in ("task", "finish"):
                self._previous_step = event.step
            if lines:
                print(_printable("\n".join(lines)), flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = build_parser().parse_args(argv)
    try:
        registry = default_registry(
            args.sandbox, notes_path=args.notes, include_hidden=args.include_hidden
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.command == "tools":
        print(json.dumps(registry.schemas(), indent=2))
        return 0

    trace_file: IO[str] | None = None
    try:
        # Every name is checked, so "all" cannot hide a misspelt one beside it.
        registry.require_approval(*(name for name in args.require_approval if name != "all"))
        if "all" in args.require_approval:
            registry.require_approval(*(item.name for item in registry.tools()))
        model = _build_model(args)
        reporter = _Reporter(live=not args.json)
        agent = Agent(
            model,
            registry,
            max_steps=args.max_steps,
            memory=ConversationMemory(args.max_messages),
            approver=ask_on_terminal,
            on_event=reporter,
            parallel_tools=args.parallel_tools,
        )
        # Opened last: opening empties the file, which a command that is about
        # to be rejected must not do to the trace of an earlier run.
        if args.trace_out:
            try:
                trace_file = open(args.trace_out, "w", encoding="utf-8", newline="\n")  # noqa: SIM115
            except OSError as exc:
                reason = exc.strerror or type(exc).__name__
                raise ValueError(f"Cannot write trace file {args.trace_out!r}: {reason}") from exc
            reporter.write_to(trace_file)
    except (ModelError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        result = agent.run(args.task)
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    finally:
        if trace_file is not None:
            trace_file.close()
    if args.json:
        _print_json(result.trace)
    if reporter.file_error:
        print(f"warning: the trace file is incomplete: {reporter.file_error}", file=sys.stderr)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
