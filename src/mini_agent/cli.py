"""Command-line interface: ``mini-agent run`` and ``mini-agent tools``."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from collections.abc import Sequence
from typing import IO, Any

from . import __version__
from .agent import Agent
from .approval import Decision
from .builtins import default_registry
from .integration import SCHEMA_VERSION, allow_all, deny_all, result_to_dict
from .memory import ConversationMemory
from .models.base import Model, ModelError
from .models.scripted import ScriptedModel
from .tools import ToolRegistry
from .trace import TraceEvent, escape_control, render_event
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
        sub.add_argument(
            "--docuquery-dir",
            metavar="DIR",
            help="Add the search_documents tool, which runs 'docuquery search --json' in DIR "
            "(the directory 'docuquery index' was run in). Off by default.",
        )
        sub.add_argument(
            "--docuquery-index",
            metavar="PATH",
            help="Index file search_documents searches, passed to the program as '--index PATH' "
            "(default: docuquery's own default, inside DIR). A relative PATH is taken from the "
            "current directory. Needs --docuquery-dir.",
        )
        sub.add_argument(
            "--docuquery-program",
            metavar="PROGRAM",
            help="Program search_documents runs (default: docuquery, found on PATH). A JSON "
            'list gives the first arguments too, for example \'["python", "-m", "docuquery"]\'.',
        )
        sub.add_argument(
            "--invoice-dir",
            metavar="DIR",
            help="Add the extract_invoice tool, which runs invoice-extractor on a file inside "
            "DIR. Every call needs approval. Off by default.",
        )
        sub.add_argument(
            "--invoice-program",
            metavar="PROGRAM",
            help="Program extract_invoice runs (default: invoice-extract, found on PATH). "
            "Takes a JSON list like --docuquery-program.",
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
        help="Make each call to TOOL need approval; repeat for several tools, or use 'all'. "
        "What happens then is set by --approve.",
    )
    run.add_argument(
        "--approve",
        choices=["ask", "deny", "allow"],
        default=None,
        help="What to do with calls that need approval: 'ask' on the terminal (denied when "
        "there is none), 'deny' them all, or 'allow' them all. Default: ask, or deny with "
        "--json, which never asks.",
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
        help="Print one JSON object when the run ends (answer, stop reason, steps, tool "
        "calls, usage and the trace) and nothing else on standard output. Never asks a "
        "question unless --approve ask is given.",
    )
    run.add_argument(
        "--base-url",
        metavar="URL",
        help="With --model anthropic: send requests, and the API key, to URL instead of the "
        "default address, for example a local gateway. Default: $ANTHROPIC_BASE_URL.",
    )
    run.add_argument(
        "--trace-out",
        metavar="FILE",
        help="Also write the trace to FILE as JSON Lines, one event per line as it happens, "
        "with a timestamp and the duration of each model and tool call.",
    )
    add_tool_options(run)

    tools = commands.add_parser("tools", help="Print the built-in tool definitions as JSON.")
    tools.add_argument(
        "--json",
        action="store_true",
        help="Print an object with a schema_version and the definitions under 'tools', "
        "instead of the bare list.",
    )
    add_tool_options(tools)
    return parser


def _program(value: str | None) -> str | list[str] | None:
    """Read a ``--*-program`` value: a name or path, or a JSON list of first arguments."""
    if value is None or not value.lstrip().startswith("["):
        return value
    try:
        parts = json.loads(value)
    except ValueError as exc:
        raise ValueError(f"The program list is not valid JSON: {value!r}") from exc
    if not parts or not all(isinstance(part, str) for part in parts):
        raise ValueError(f"The program list must be a non-empty JSON list of strings: {value!r}")
    return list(parts)


def _build_registry(args: argparse.Namespace) -> ToolRegistry:
    """The built-in tools, plus the optional ones the command line asked for."""
    registry = default_registry(
        args.sandbox, notes_path=args.notes, include_hidden=args.include_hidden
    )
    for option, needs in (
        ("docuquery_program", "docuquery_dir"),
        ("docuquery_index", "docuquery_dir"),
        ("invoice_program", "invoice_dir"),
    ):
        if getattr(args, option) is not None and getattr(args, needs) is None:
            first, second = (f"--{name.replace('_', '-')}" for name in (option, needs))
            raise ValueError(f"{first} needs {second}")
    if args.docuquery_dir is not None:
        from .contrib import make_search_documents

        registry.register(
            make_search_documents(
                args.docuquery_dir,
                program=_program(args.docuquery_program) or "docuquery",
                index_path=args.docuquery_index,
            )
        )
    if args.invoice_dir is not None:
        from .contrib import make_extract_invoice

        registry.register(
            make_extract_invoice(
                args.invoice_dir,
                program=_program(args.invoice_program),
                include_hidden=args.include_hidden,
            )
        )
    return registry


def _build_model(args: argparse.Namespace) -> Model:
    if args.model == "scripted":
        if not args.script:
            raise ModelError("--script is required with --model scripted")
        return ScriptedModel.from_file(args.script)
    from .models.anthropic import AnthropicModel

    return AnthropicModel(base_url=args.base_url)


def _model_label(args: argparse.Namespace, model: Model) -> str:
    """What the JSON result calls the model: ``scripted``, or the model ID."""
    return args.model if args.model == "scripted" else str(getattr(model, "model", args.model))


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


def _json_text(data: Any) -> str:
    """Return ``data`` as JSON, falling back to ASCII when the output encoding needs it."""
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except UnicodeEncodeError:
        text = json.dumps(data, indent=2, default=str)
    return text


def _print_json(data: Any) -> None:
    """Print ``data`` as JSON: as UTF-8 on a pipe or in a file, as the console can show it otherwise."""
    stream = sys.stdout
    if not isinstance(stream, io.TextIOWrapper) or stream.isatty():
        print(_json_text(data))
        return
    # Python uses the code page of the machine here on Windows, which the reader cannot know.
    encoding, errors = stream.encoding, stream.errors
    stream.reconfigure(encoding="utf-8")
    try:
        print(_json_text(data))
    finally:
        stream.reconfigure(encoding=encoding, errors=errors)


def _output_failed(exc: OSError) -> int:
    """Report that standard output could not be written; return the exit code for it."""
    if not isinstance(exc, BrokenPipeError):  # a reader that went away needs no message
        reason = exc.strerror or type(exc).__name__
        print(f"error: the output could not be written: {reason}", file=sys.stderr)
    # Point stdout somewhere harmless, or Python fails again when it exits.
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass
    return 1


class _Reporter:
    """Receives trace events as they happen: prints them and writes the trace file."""

    def __init__(self, live: bool, trace_file: IO[str] | None = None) -> None:
        self._live = live
        self._file = trace_file
        self._previous_step = 0
        self.file_error: str | None = None
        self.output_error: OSError | None = None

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
            if lines and self.output_error is None:
                try:
                    print(_printable("\n".join(lines)), flush=True)
                except OSError as exc:  # a closed pipe, a full disk: stop printing
                    self.output_error = exc


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return a process exit code."""
    args = build_parser().parse_args(argv)
    try:
        code = _run_command(args)
        if sys.stdout is not None:
            sys.stdout.flush()
    except OSError as exc:
        return _output_failed(exc)
    return code


def _run_command(args: argparse.Namespace) -> int:
    """Carry out a parsed command. An ``OSError`` from here means stdout could not be written."""
    try:
        registry = _build_registry(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.command == "tools":
        schemas = registry.schemas()
        _print_json({"schema_version": SCHEMA_VERSION, "tools": schemas} if args.json else schemas)
        return 0

    # --json is for other programs, which nobody can answer for: it never asks
    # unless told to.
    policy = args.approve or ("deny" if args.json else "ask")
    approver = {"ask": ask_on_terminal, "deny": deny_all, "allow": allow_all}[policy]
    trace_file: IO[str] | None = None
    try:
        # Every name is checked, so "all" cannot hide a misspelt one beside it.
        registry.require_approval(*(name for name in args.require_approval if name != "all"))
        if "all" in args.require_approval:
            registry.require_approval(*(item.name for item in registry.tools()))
        if args.base_url is not None and args.model != "anthropic":
            raise ValueError("--base-url needs --model anthropic")
        model = _build_model(args)
        reporter = _Reporter(live=not args.json)
        agent = Agent(
            model,
            registry,
            max_steps=args.max_steps,
            memory=ConversationMemory(args.max_messages),
            approver=approver,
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
            try:
                trace_file.close()
            except OSError as exc:  # what could not be written earlier fails again here
                reporter.file_error = reporter.file_error or exc.strerror or type(exc).__name__
    if reporter.file_error:
        print(f"warning: the trace file is incomplete: {reporter.file_error}", file=sys.stderr)
    if reporter.output_error is not None:
        raise reporter.output_error
    if args.json:
        _print_json(result_to_dict(result, model=_model_label(args, model)))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
