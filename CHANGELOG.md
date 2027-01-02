# Changelog

## 0.4.7 - 2027-01-02

### Security

- **A program in the current folder could be run instead of the installed one.** On
  Windows, `search_documents` and `extract_invoice` looked for `docuquery` and
  `invoice-extract` in the current folder before `PATH`, as Windows itself does. Started in a
  folder from somebody else, mini-agent would have run a `docuquery.exe` in it. On
  every system the same happened with an empty entry or a `.` in `PATH`. Only the absolute
  entries of `PATH` count now.

### Fixed

- **`search_files` went into linked folders.** A folder that a Windows junction linked to
  one above it was read again and again: files were listed many times, the limit of 2,000
  files was used up by copies, and with two such links a search did not end in any useful
  time. Symlinks were followed for a pattern such as `*/*`. Linked folders are no longer
  entered, and every file is read once.
- **A match far along a long line was not shown.** A line was cut to its first 200
  characters, whether the match was in them or not. Now the 200 characters around the match
  are shown, with `...` where something was cut.
- **A program given as a relative path could not be started on Linux and macOS**, because it is
  started in another folder. The path is now made absolute first.

### Changes you may notice

- To run a program from the current directory, give its path: `--docuquery-program
  ./docuquery`.
- A folder that is only linked into the sandbox is not searched. `read_file` still opens a
  file through such a link when the file is inside the sandbox.
- When more files match than `search_files` reads, they are now chosen in the order of
  their names, the files of a folder before those below it, and no longer in the
  order of the disk.
- A pattern gives the same result with every Python version. `**` alone also selects files,
  which it did not before Python 3.13.

## 0.4.6 - 2027-01-02

### Fixed

- **The "there are more" line of `search_files` was cut off when the matches were long.**
  A tool result is cut to 4,000 characters at its end, where that line is. So 20 matches
  of 200 characters, or 100 shorter ones, still looked like the whole list. The tool now
  returns only as many whole lines as fit and then says so: `(Stopped after 18 matching
  lines because the result is full; there are more. Use a narrower query or pattern.)`.
  It follows `ToolRegistry(max_output_chars=...)`.
- **The header of `read_file` could name lines that were cut off**, with a very long path
  or a `max_output_chars` below about 3,600. The page is now shorter in these cases.
- **`asyncio.CancelledError` from the model or the `on_event` hook no longer ends the
  program.** 0.4.5 covered tools and approvers only. The run now ends with `model_error`,
  and a hook that raises is ignored, as the reference says. Ctrl-C still stops the run, and
  so does `sys.exit()` in the model or the hook, which a signal handler may call.
- **The `failures` of a partial invoice could be cut off** behind a long invoice. They now
  come before it.

### Security

- **The model was shown where Python is installed**, often with the user name in it, when
  `search_documents` or `extract_invoice` was set up as `["python", "-m", ...]` and the
  module was missing. In the errors of these programs the program's own path is now cut
  to its name and the home folder is shown as `~`. A configured program that does not
  exist is named without its folder too.
- On Windows, a path in such an error is now also hidden when it is written in another
  case or with mixed slashes.

### Changes you may notice

- A search with long matches returns fewer lines than before, all of them whole.

## 0.4.5 - 2027-01-01

### Fixed

- **`--json` writes UTF-8 to a pipe or a file on Windows too**, as
  [docs/integration.md](docs/integration.md) says. Python uses the code page of the
  machine there, so an answer with `é` or `€` in it could not be read by the program
  that had asked for it. The same holds for `mini-agent tools`.
- **`search_documents` and `extract_invoice` read accented text correctly on Windows.**
  A Python program they start is now told to print UTF-8 (`PYTHONIOENCODING=utf-8`,
  unless you have set that variable). The `é` in `Café` used to reach the model as a
  replacement character.
- **A cancelled asyncio task inside a tool no longer ends the program.**
  `asyncio.CancelledError` is not an ordinary exception in Python, so it passed the place
  that turns a failing tool into an error result. It is now a tool error, like
  `SystemExit`. An approver that raises either of them counts as a "no". Ctrl-C still
  stops the run.

### Security

- **On Windows, a folder with an accent in its name is hidden from the model** like any
  other. The name came back from the started program garbled, was not recognised, and the
  path, Windows user name included, was shown in the error.

### Changes you may notice

- A program on Windows that reads the piped output of `--json` or `mini-agent tools` in
  the code page of the machine has to read UTF-8 now.

## 0.4.4 - 2027-01-01

### Fixed

- **`search_files` says when there are more matches than it returned.** It stopped at
  `max_results` (20 unless the model asks for more) without a word, so the model could
  take 20 lines for all of them and answer from a part. The last line now reads
  `(Stopped after 20 matching lines; there are more. Use a larger max_results (up to
  100) or a narrower query.)`. A complete list looks as before.

## 0.4.3 - 2026-12-31

### Fixed

- **The message of a 400 is cleaned and cut**, as that of a 403 already was: one line,
  control characters escaped, at most 300 characters. A server, or a gateway named with
  `--base-url`, could fill the screen and the trace with a text of any length. Control
  characters were already escaped on the terminal, but reached programs that read
  `error` from `--json` or from Python.
- A 400 shows the server's own message, `The API rejected the request: max_tokens: too
  large`, and no longer the SDK's text with the whole reply in it.

## 0.4.2 - 2026-12-31

### Security

- **On Windows, the location of the document index no longer reaches the model.** When
  `index_path` was set and a search failed, the error showed the full path, Windows user
  name included, because docuquery writes it with forward slashes and only the form with
  backslashes was replaced with `<index>`. All forms are replaced now.
- **On every system, the folder of the index is hidden too**, as `<index folder>`:
  docuquery names files beside the index, such as `index.vectors.json`.
- **Paths are removed from an error message before it is cut to 500 characters**, in
  `search_documents` and `extract_invoice`. A path that lay across the cut used to be
  shown in part.

## 0.4.1 - 2026-12-31

Fixes found by running mini-agent next to the real docuquery, invoice-extractor and
llm-gateway. The JSON that `mini-agent run --json` and `mini-agent tools --json` print
has not changed.

### Security

- **Programs started by `search_documents` and `extract_invoice` no longer see your other
  secrets.** Only `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` were held back, so
  variables such as `OPENAI_API_KEY`, `AWS_SECRET_ACCESS_KEY` or `GITHUB_TOKEN` reached
  the program. It now gets a short list of variables that programs need to start, and
  nothing else.

### Fixed

- **On Windows, the location of the invoice folder no longer reaches the model** in
  messages that write it with forward slashes, as invoice-extractor does. Only the
  form with backslashes was replaced with `<folder>`.
- **A 403 from the Claude address is no longer reported as a bad key.** A gateway that
  answered `403 permission_error` ("Model ... is not offered by this gateway") was
  reported as `The API rejected the credentials in ANTHROPIC_API_KEY.`, the sentence for
  a 401. A 403 now reads `The API did not permit the request (HTTP 403
  permission_error): ` followed by the server's own message, on one line and cut to 300
  characters. A 401 reads as before.
- **The key is removed from server messages that are passed on.** If a server repeats
  the value of `ANTHROPIC_API_KEY` (or `ANTHROPIC_AUTH_TOKEN`) in the message of a 400
  or a 403, it is replaced with `[removed]`. Before, the message of a 400 was passed on
  as it came.
- **`extract_invoice` runs the output invoice-extractor promises to keep.** It ran
  `invoice-extract --format json FILE`, the 0.3.0 output; it now runs
  `invoice-extract FILE --json` and goes by the `status` in the object that prints:
  - `ok`: the model gets `{"invoice": ..., "messages": ...}`, as before.
  - `partial` (exit code 3): the model gets the invoice with `"status": "partial"` and
    the program's `"failures"` list. This is a result, not a tool error.
  - `error` (exit code 4): a tool error with the program's `error` text and its
    failures.
  - exit code 2 without JSON: a tool error with the end of standard error.

  A program that rejects `--json` as an unknown option (invoice-extractor before 0.4.0)
  is run once more the old way, `--format json FILE`. Nothing else falls back.

### Added

- `make_search_documents(..., environment=[...])` and `make_extract_invoice(...,
  environment=[...])` name further variables to hand over. You need this if the program
  you configured reads its settings from the environment, for example docuquery's
  `DOCUQUERY_EMBEDDINGS_API_KEY` for a hybrid search, or a proxy address.
- `--docuquery-index PATH`, and `make_search_documents(DIR, index_path=PATH)`: search an
  index file that is not in docuquery's default place. It is passed to the program as
  `--index PATH`. Needs `--docuquery-dir`, which is still where the program is started.

### Changed

- `make_extract_invoice(extra_args=...)` now defaults to no extra arguments, and
  `--json` is added after the file path whatever is passed. In 0.4.0 the default was
  `("--format", "json")` and the arguments selected the output.
- The stand-in programs in `examples/scenarios/fakes/` print the keys and use the exit
  codes that docuquery's and invoice-extractor's integration pages promise. Scenario 19
  shows an `error` status; scenario 21 is new and covers `--docuquery-index`.

### Not verified

- The two optional tools were tried by hand with the real docuquery 0.4.0 and
  invoice-extractor 0.4.0 and 0.3.0. Everything else was tested with the stand-in
  programs and a stub server on `127.0.0.1`, not with a real llm-gateway or the live API.

## 0.4.0 - 2026-12-29

This version makes mini-agent usable from other programs. Installed without extras and
run without the new options it behaves as 0.3.0 did, except for the entries under
"Changed".

### Changed (behaviour you may notice)

- **`mini-agent run --json` prints one JSON object, not a list.** The object has
  `schema_version`, `ok`, `answer`, `stop_reason`, `steps`, `tool_calls`, `usage`,
  `error`, `model` and `trace`. The list of events that 0.3.0 printed is unchanged and
  is now under `trace`. A program that read the list must read `["trace"]` instead.
- **`--json` no longer asks approval questions.** Calls that need approval are denied
  unless `--approve allow` is given. 0.3.0 asked on standard error when standard input
  was a terminal; `--approve ask` brings that back. Without `--json` nothing changes.
- **Output that cannot be written is reported.** When standard output is a full disk the
  command now prints `error: the output could not be written: ...` and exits with code
  1; when the reader of a pipe has gone away (`mini-agent run ... | head -1`) it exits
  with code 1 quietly. Both used to end with Python's own `Exception ignored` message
  and exit code 120.
- `ANTHROPIC_BASE_URL` is now checked before the run starts: a value that is not an
  `http://` or `https://` address, or that contains a user name or password, is exit
  code 2. (The `anthropic` SDK already read this variable; mini-agent now passes the
  address to it explicitly.)

### Added

- **A documented contract for other programs**, in `docs/integration.md`: the JSON shape
  with a real example, the exit codes, and what is fixed within 0.4.x. The README has a
  "Stability" section.
- `--approve {ask,deny,allow}`: what happens to calls that need approval.
- `mini-agent tools --json`: the tool definitions in an object with a `schema_version`.
  Plain `mini-agent tools` still prints the bare list.
- `mini_agent.run_task(task, model, registry)` and `mini_agent.result_to_dict(result)`:
  the same JSON object as a Python dict, for people who would rather import than start a
  process.
- **A base URL for the Claude adapter**: `--base-url`, `ANTHROPIC_BASE_URL` or
  `AnthropicModel(base_url=...)`, so requests can go through a gateway that speaks the
  Messages format. Tested against a stub server on `127.0.0.1` with the real SDK; not
  run against the live API or a real gateway.
- **Two optional tools in `mini_agent.contrib`, not registered by default**:
  `search_documents` runs `docuquery search --json` and `extract_invoice` runs
  invoice-extractor on a file inside an allowed folder (and needs approval). On the
  command line they are turned on with `--docuquery-dir` and `--invoice-dir`;
  `--docuquery-program` and `--invoice-program` name the program. They pass argument
  lists, enforce a timeout and an output cap, give the program no API credentials, and
  report a missing program as a tool error. Tested with stand-in programs only.
- Three more scenarios (20 in all) for those tools, with the stand-in programs in
  `examples/scenarios/fakes/`.

### Fixed

- **A `--trace-out` file on a full disk crashed the command at the end of the run** with
  a traceback and exit code 1, although the reference said the run carries on and a
  warning is printed. It now does what the reference says.
- `Trace.write_jsonl` writes `\n` line endings on every platform, as `--trace-out`
  already did; on Windows it wrote `\r\n`.

## 0.3.0 - 2026-12-29

### Changed (behaviour you may notice)

- **Ctrl-C is recorded.** An interrupted run now adds an `error` event (`Interrupted`)
  and a `finish` event with `stopped: "interrupted"` before it stops, so the text trace
  ends with `Finished: interrupted after N step(s)` and a `--trace-out` file always ends
  with a `finish` line. The exit code is still 130, and `Agent.run` still raises
  `KeyboardInterrupt`.
- **`--require-approval all` no longer hides a misspelt name.** `--require-approval all
  --require-approval ad_note` used to run with every tool gated; it is now exit code 2
  with `Unknown tool 'ad_note'`.
- **A malformed reply from a model ends the run with `model_error`.** A custom model
  that returns something other than a `ModelResponse`, or one whose usage counts are not
  numbers, used to crash `Agent.run` with a `TypeError` or `AttributeError`.
- **`ToolRegistry(max_output_chars=...)` rejects a negative number** with `ValueError`.
  It used to cut output at the wrong place and report the wrong count.
- **`--trace-out` files use `\n` line endings on every platform**, Windows included.

### Added

- `examples/scenarios/`: 17 scripted end-to-end scenarios with the results they must
  produce, and `examples/scenarios/run_scenarios.py`, which runs them through the command
  line and reports how many pass.
- Property-based tests (`hypothesis`, new in the `dev` extra) for the calculator, schema
  generation, the memory window, output truncation and control-character escaping.
- `docs/tutorial.md`, `docs/reference.md`, `docs/troubleshooting.md`, `SECURITY.md` and
  `CONTRIBUTING.md`. The README is shorter and links to them.
- A release workflow: pushing a tag `vX.Y.Z` builds the wheel and source archive and
  publishes them on the GitHub Releases page.

### Fixed

- A script or notes file saved as "UTF-8 with BOM", as Windows Notepad may do, was
  rejected as invalid JSON.
- A script that is not UTF-8, or is nested too deeply, escaped as a raw
  `UnicodeDecodeError` or `RecursionError` instead of a `ModelError` naming the file.
- A command rejected for a bad `--max-steps`, `--max-messages` or `--parallel-tools`
  had already emptied the `--trace-out` file left by an earlier run. The file is now
  opened only after the other arguments are accepted.
- `Annotated[...]` metadata that cannot be hashed, such as a list, broke schema
  generation with `unhashable type`, also when nested as in
  `list[Annotated[str, "text", [...]]]`. The nested case was found by the property tests.

### Internal

- Tests that results stay in call order with parallel tools when calls fail and when
  approvals are asked, and that the trace file is complete for runs that end in an error.
- A test that fails when a command-line option is missing from `docs/reference.md`.
- CI: failing tests are annotated in the run summary, the type-check job installs the
  `anthropic` extra, the coverage floor applies on Linux only, and the checkout and
  setup-python actions are on their current major versions.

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
