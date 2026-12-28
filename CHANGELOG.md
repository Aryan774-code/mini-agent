# Changelog

## 0.2.0 - 2026-12-29

### Changed (behaviour you may notice)

- **Hidden files are skipped by default.** `search_files` no longer searches dotfiles or
  anything inside a dot-directory (`.env`, `.git/config`), and `read_file` refuses them,
  also through a symlink with an ordinary name. Use `--include-hidden`, or
  `include_hidden=True` in `default_registry`, `make_file_search` and `make_file_reader`,
  to get the old behaviour.
- **`search_files` reads at most 2,000 files per call** and says so when it stops early.
- **Tool descriptions are longer.** The description sent to the model is the docstring up
  to the first section heading (`Args:`, `Returns:`, `Raises:`), not only its first
  paragraph. `mini-agent tools` output changes accordingly.
- **The text trace is printed as the run goes**, so with `--require-approval` the question
  now appears after the `Task:` line and the call it is about, not before everything.
  `--json` still prints once, at the end.
- **Control characters are escaped in the text trace** and in the approval prompt
  (`\x1b` and so on). Text spanning several lines is indented under its first line.
  `--json` output is unchanged.
- **A turn that has tool calls but did not stop for tool use no longer reports
  `completed`.** The run ends with `tool_calls_not_run` (or the model's own stop reason,
  as before) and exit code 1, and the trace names the calls that were not run. A
  `ModelResponse` created without a `stop_reason` now gets `tool_use` when it has tool
  calls, so those calls run.
- **Scripts are checked when loaded.** Unknown keys in a step or a tool call are an error
  where they used to be ignored.

### Added

- `Agent(on_event=...)` and `Trace(on_event=...)`: a hook called with each event as it
  happens. `render_event` renders one event as text.
- Timestamps on every trace event and durations on `model` and `tool_result` events;
  `Trace.to_records()`, `Trace.to_jsonl()`, `Trace.write_jsonl()` and
  `mini-agent run --trace-out FILE` (JSON Lines, written as the run goes).
- Parallel tool calls: `Agent(parallel_tools=N)` and `--parallel-tools N`. Calls that need
  no approval run in a thread pool; results stay in call order. Off by default.
- `python -m mini_agent` and `--version`.
- `--include-hidden`.
- A `py.typed` marker, project URLs and Python 3.11 to 3.14 classifiers.
- CI: Python 3.11 to 3.14 on Linux plus Windows, `ruff`, `mypy`, a coverage floor and a
  package build check.
- Approval before selected tool calls: `@tool(requires_approval=True)`,
  `ToolRegistry.require_approval(...)`, `Agent(approver=...)`, `Decision`, an `approval`
  trace event, and `mini-agent run --require-approval TOOL`. Fails closed.
- `read_file` built-in with line ranges and paging. It shares its sandbox check with
  `search_files`.
- Dataclass and nested tool parameters, converted to instances, with error paths such as
  `arguments.order.items[0].qty`. Dataclass results are returned as JSON.
- `examples/approval.json`.

### Fixed

- Error results were not cut to `max_output_chars`: a long `ToolError`, a long rejected
  argument or a long unknown tool name went to the model in full.
- Tool calls on a turn with the default stop reason were dropped while the run reported
  `completed` (see above).
- Notes: a failed write showed the absolute path of the notes file to the model, and the
  file was rewritten in place. It is now written to a temporary file and moved into
  place, and the error is a short message without the path. Saving notes is thread-safe.
- A script with a tool call that has no `name` crashed mid-run with a `KeyError`, and a
  misspelt key such as `tool_call` was silently ignored. Both now exit with code 2 and a
  message naming the step.
- The docstring parser treated an indented continuation line such as `fast: within a day`
  as a new argument, and read `name: text` lines under `Returns:` or `Raises:` as
  arguments when those sections were indented like `Args:`.
- `search_files` raised a raw `ValueError` for patterns such as `a**b` on Python 3.11 and
  3.12. Every Python version now gives the same short error.
- The approval prompt printed the tool name without escaping control characters.
- Calculator: `round(7, -1000000000)` no longer hangs; overflow is an error instead of
  `inf` or `nan`; results too long to print give a clear message.
- Memory: the current task is no longer dropped when a memory is reused for a second long
  run, and a very small `max_messages` no longer hides the latest tool results.
- Notes: a note that cannot be encoded no longer erases the notes file; a damaged notes
  file is a clear error instead of a traceback.
- Tools can no longer change the trace and history by modifying their arguments.
- `Literal[1, ...]` no longer accepts `true`; `tuple[A, B]` is validated by position, and
  tuple parameters receive tuples.
- `sys.exit()` in a tool no longer ends the program; results with no JSON form are returned
  as text instead of being reported as failures; error results are never empty.
- Interrupting a tool no longer leaves an unanswered tool call in memory.
- Async functions and positional-only parameters are rejected at decoration time; defaults
  with no JSON form no longer break `to_schema()` output.
- `search_files`: one symlink loop or unreadable file no longer fails the whole search on
  Python 3.11; line numbers match editors when a file contains form feeds; a UTF-8 byte
  order mark is ignored.
- The CLI no longer crashes when the console encoding cannot represent the output.

### Internal

- The version is defined once, in `mini_agent.__version__`.
- Tests for every `_translate_error` branch of the Anthropic adapter, and tests that run
  the README examples.

## 0.1.0

First version: the agent loop, `@tool` and JSON Schema from type hints, `ToolRegistry`,
conversation memory with truncation, the trace, the scripted model, the Anthropic adapter,
the built-in calculator, clock, file search and notes tools, and the command line.
