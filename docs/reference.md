# Reference

- [Commands](#commands) · [Options of `run`](#options-of-run) · [Exit codes](#exit-codes) ·
  [Settings](#settings)
- [Script format](#script-format) · [Scenario files](#scenario-files) ·
  [Trace format](#trace-format)
- [Built-in tools](#built-in-tools) · [Optional tools](#optional-tools) · [Library](#library) ·
  [Anthropic adapter](#anthropic-adapter) · [How it behaves](#how-it-behaves)

## Commands

| Command | What it does |
|---|---|
| `mini-agent run TASK [options]` | Run the agent on `TASK` and print the trace |
| `mini-agent tools [options]` | Print the tool definitions as JSON: a bare list, or with `--json` an object with a `schema_version` |
| `--version` | `mini-agent --version` prints the version |
| `--help`, `-h` | Print usage. Works after `mini-agent`, `mini-agent run` and `mini-agent tools`. |
| `python -m mini_agent ...` | The same command line, without the installed script |

## Options of `run`

| Option | Default | Meaning |
|---|---|---|
| `--model {scripted,anthropic}` | `scripted` | Model backend. `scripted` is offline and needs `--script`. `anthropic` calls the API and needs the `anthropic` extra and a key. |
| `--script FILE` | none | JSON script for the scripted model. See [Script format](#script-format). |
| `--max-steps N` | 8 | Maximum number of model calls. Must be at least 1. |
| `--max-messages N` | 40 | Messages sent to the model on each step. Must be at least 2. Older ones are left out; see [memory](#how-it-behaves). |
| `--require-approval TOOL` | none | Make each call to `TOOL` need approval. Repeat it for several tools, or use `all`. Every name is checked: an unknown one is an error even next to `all`. |
| `--approve {ask,deny,allow}` | `ask`; `deny` with `--json` | What happens to a call that needs approval: `ask` on the terminal, `deny` every one, or `allow` every one. |
| `--parallel-tools N` | 1 | Run up to `N` tool calls of one model turn at the same time. Calls that need approval are still asked about and run one at a time. Results always come back in call order. |
| `--json` | off | Print one JSON object when the run ends, and nothing else on standard output: the answer, the stop reason, the steps, the tool calls, the usage and the trace. Never asks a question unless `--approve ask` is given. The shape is in [integration.md](integration.md). |
| `--base-url URL` | `$ANTHROPIC_BASE_URL` | With `--model anthropic`: send requests, and the API key, to `URL` instead of the default address. See [integration.md](integration.md#using-a-gateway-as-the-claude-address). |
| `--trace-out FILE` | none | Also write the trace to `FILE` as JSON Lines, as it happens. The file is replaced, but only once the command's other arguments have been accepted. |
| `--sandbox DIR` | `.` | The only directory `search_files` and `read_file` may read. |
| `--include-hidden` | off | Let the file tools see dotfiles and dot-directories such as `.env` and `.git`. |
| `--notes FILE` | in memory | Keep notes in a JSON file, so they survive between runs. |
| `--docuquery-dir DIR` | off | Add the [`search_documents`](#optional-tools) tool, which runs `docuquery search --json` in `DIR`. |
| `--docuquery-index PATH` | docuquery's default, inside `DIR` | The index file `search_documents` searches, passed to the program as its index option (`docuquery search --index PATH`). A relative path is taken from the current directory. Needs `--docuquery-dir`. |
| `--docuquery-program PROGRAM` | `docuquery` | The program `search_documents` runs: a name on `PATH`, a path, or a JSON list that also gives the first arguments. A bare name is never taken from the current directory; write `./NAME` for that. Needs `--docuquery-dir`. |
| `--invoice-dir DIR` | off | Add the [`extract_invoice`](#optional-tools) tool, which runs invoice-extractor on a file inside `DIR`. Every call needs approval. |
| `--invoice-program PROGRAM` | `invoice-extract` | The program `extract_invoice` runs, given like `--docuquery-program`. Needs `--invoice-dir`. |

`mini-agent tools` accepts `--sandbox`, `--include-hidden`, `--notes`, `--docuquery-dir`,
`--docuquery-index`, `--docuquery-program`, `--invoice-dir` and `--invoice-program` with
the same meaning, and has a `--json` of its own.

With `--approve ask`, the question is printed to stderr and only `y` or `yes` approves.
When stdin is not an interactive terminal (a pipe, a cron job, CI) nothing is read and
every such call is denied, so the command never hangs. With `--json` the default is
`deny`: nothing is asked even when there is a terminal.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | The run completed: the model finished on its own. Denied approvals and failed tool calls do not change this. |
| 1 | The run ended early: `max_steps`, `model_error`, `tool_calls_not_run`, or a model stop reason such as `max_tokens` or `refusal`. With `--json` the result is still printed. Also: standard output could not be written (a closed pipe, a full disk). |
| 2 | The command could not start: bad arguments, an unreadable or invalid script, a missing sandbox or tool folder, a damaged notes file, an unknown tool name, a trace file that cannot be written, a missing API key, or an unusable base URL. Nothing was run, and nothing is printed on standard output. |
| 130 | Interrupted with Ctrl-C. Nothing is printed on standard output with `--json`. |

[integration.md](integration.md#exit-codes) says what a calling program can rely on.

## Settings

There is no configuration file. Three environment variables are read, all only with
`--model anthropic`:

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | Your API key. Required; without it the command exits with code 2. |
| `MINI_AGENT_MODEL` | Model ID to use. Default: `claude-sonnet-5-6`. |
| `ANTHROPIC_BASE_URL` | Where requests, and the key, are sent instead of the default address. `--base-url` wins over it. It must be an `http://` or `https://` address without a user name or password; anything else is exit code 2. |

Limits built into the tools:

| Limit | Value |
|---|---|
| Tool output sent to the model | 4,000 characters (`ToolRegistry(max_output_chars=...)`), then a notice saying how much was cut |
| `read_file` page | 3,500 characters, or less with a smaller `max_output_chars`; the header says where to continue |
| File size the file tools will read | 1,000,000 bytes, UTF-8 text only |
| Files `search_files` reads per call | 2,000 |
| `search_files` results | `max_results`, 1 to 100 (default 20), or as many whole lines as fit into the tool output, then a notice if there are more; of a longer line, 200 characters around the match |
| Calculator expression | 200 characters; exponents up to 1,000; results up to 20,000 bits |
| A note | 2,000 characters |

## Script format

A script is a JSON file (UTF-8, with or without a byte order mark) holding an object
with a `steps` list. Other top-level keys, such as `description`, are ignored.

```json
{
  "steps": [
    {"text": "Multiplying.", "tool_calls": [{"name": "calculator", "arguments": {"expression": "6 * 7"}}]},
    {"text": "The answer is {{last_result}}."}
  ]
}
```

- Each step is one model turn, with an optional `text` and an optional `tool_calls` list.
  A step with tool calls stops for tool use; a step without ends the run.
- Each tool call has a `name` and optional `arguments` (an object).
- In any string, `{{last_result}}` is replaced by the most recent tool result the model
  can see and `{{result:N}}` by the N-th, counting from 1.
- A script is checked when it is loaded. A missing `name`, a misspelt key such as
  `tool_call`, or a wrong type stops the command with exit code 2 and a message naming
  the step, before anything runs.
- If the run needs more turns than the script has, it ends with `model_error`.

## Scenario files

The files in `examples/scenarios/` are scripts with extra top-level keys that
`examples/scenarios/run_scenarios.py` reads:

| Key | Meaning |
|---|---|
| `task` | The task given to `mini-agent run` |
| `options` | Extra command-line arguments, for example `["--max-steps", "2"]`. `{python}`, `{fakes}` and `{sandbox}` in them stand for the running Python, `examples/scenarios/fakes` and `examples/sandbox`. |
| `answers` | What is typed at each approval prompt. Leave it out to run without a terminal. The runner passes `--approve ask` unless `options` has its own `--approve`. |
| `covers` | Labels for what the scenario exercises |
| `expect` | `exit_code`, `stopped`, `steps`, `output` (or `output_matches`, a regular expression), `tool_results` (each with `name`, `is_error` and `content` or `matches`), `approvals`, `prompts`, and optionally `error_matches` and `dropped` |

## Trace format

A run is recorded as a list of events. `--json` prints them under `trace` in its
result object; `--trace-out` writes one per line with a UTC `time`, and `duration_s` (seconds) on
`model` and `tool_result` events.

| `kind` | Fields |
|---|---|
| `task` | `task` |
| `model` | `text`, `tool_calls` (names), `stop_reason`, `dropped` (messages left out of the window) |
| `tool_call` | `id`, `name`, `arguments` |
| `approval` | `id`, `name`, `approved`, `reason` |
| `tool_result` | `id`, `name`, `content`, `is_error` |
| `error` | `message` |
| `finish` | `stopped`, `steps`, `output`, `usage` |

`stopped` is `completed`, `max_steps`, `model_error`, `tool_calls_not_run`,
`interrupted`, or the model's own stop reason. A trace file always ends with a `finish`
event; after Ctrl-C it is preceded by an `error` event saying `Interrupted`. If the
file cannot be written part-way through (a full disk, say), the run carries on and a
warning is printed at the end.

## Built-in tools

| Tool | Arguments | Returns |
|---|---|---|
| `calculator` | `expression` | The value of an arithmetic expression: `+ - * / // % **`, parentheses, `pi`, `e`, `tau`, and `abs round min max sqrt floor ceil log log10 exp sin cos tan` |
| `current_time` | none | The time in UTC with the weekday |
| `search_files` | `query`, `pattern="*"`, `max_results=20` | Lines containing `query` (case-insensitive) as `path:line: text`, with a last line in brackets if there are more than `max_results`, or more than fit into the tool output. Of a line longer than 200 characters, the part around the match is shown, with `...` where it was cut |
| `read_file` | `path`, `start_line=1`, `end_line=None` | The lines under a header such as `orders.txt: lines 1-5 of 5` |
| `add_note` | `text` | `Saved note N.` |
| `list_notes` | none | Every note with its number |
| `search_notes` | `query` | Notes containing `query` (case-insensitive) |

`read_file(path, start_line=1, end_line=None)` returns the text below a header such as
`orders.txt: lines 1-5 of 5`. Longer files come back in pages of up to 3,500 characters,
and the header then says which `start_line` to continue from.

The `pattern` of `search_files` is a glob that is applied at every depth: `*.txt` also
finds `notes/a.txt`, and `notes/*.txt` also finds `old/notes/a.txt`. `**` stands for any
number of folders. Upper and lower case differ, except on Windows. Linked folders (symlinks
and Windows junctions) are not entered, so every file is read once; a link to a file is
followed when the file is inside the sandbox.

## Optional tools

Two more tools start sibling command-line programs. They are off unless you turn them
on, and the programs must be installed separately.

| Tool | Arguments | Returns |
|---|---|---|
| `search_documents` | `query`, `top_k=5` | The best-matching passages of a docuquery index, each as `[rank] file:first-last (score N)` with its text below. Runs `docuquery search --json --top-k N -- QUERY`, or `docuquery search --json --top-k N --index PATH -- QUERY` when an index file is configured. |
| `extract_invoice` | `path` | The fields of one invoice file as JSON, under `invoice`, with what the extractor reported under `messages`; a partial result also has `status` and `failures`. Runs `invoice-extract FILE --json`. Needs approval. |

`top_k` is limited to 1-20 and a query to 500 characters. The programs get an argument
list (never a shell command), no standard input and only the environment variables needed
to start a program, so no API keys, and are stopped
after a timeout (30 and 60 seconds) or 200,000 bytes of output. `extract_invoice` only
takes files inside its folder. Everything a calling program or a security review needs
is in [integration.md](integration.md#tools-that-run-docuquery-and-invoice-extractor).

In a program:

```
from mini_agent.contrib import make_extract_invoice, make_search_documents

registry.register(make_search_documents("docs"))  # or, for an index kept elsewhere:
# registry.register(make_search_documents("docs", index_path="build/index.json"))
registry.register(make_extract_invoice("invoices"))
```

These tools have been tested only with stand-in programs, not with the real docuquery
and invoice-extractor.

## Library

The first example is in the [README](../README.md#as-a-library).
`result.stopped` and the trace are as described above.

To follow a run while it is going, pass `on_event`. It is called with each `TraceEvent`
as it is recorded; `render_event` turns one into the same text the command line prints.
`parallel_tools` lets the tool calls of one turn run at the same time:

```python
import time

from mini_agent import Agent, ToolRegistry, tool
from mini_agent.models import ScriptedModel


@tool
def fetch(name: str) -> str:
    """Pretend to fetch something slow."""
    time.sleep(0.2)
    return f"{name} ok"


model = ScriptedModel([
    {"tool_calls": [{"name": "fetch", "arguments": {"name": n}} for n in ("a", "b", "c")]},
    {"text": "Fetched: {{result:1}}, {{result:2}}, {{result:3}}."},
])
agent = Agent(
    model,
    ToolRegistry([fetch]),
    parallel_tools=3,
    on_event=lambda event: print(event.step, event.kind),
)
started = time.perf_counter()
result = agent.run("Fetch a, b and c")
print(result.output)                         # Fetched: a ok, b ok, c ok.
print(time.perf_counter() - started < 0.5)   # True: three 0.2 s calls overlapped
```

Tools that run in parallel are called from worker threads, so they must be safe to call
that way. The built-in tools are. A hook that raises is ignored, so a broken display
cannot stop a run.

Dataclass parameters and an approver together:

```python
from dataclasses import dataclass

from mini_agent import Agent, Decision, ToolCall, ToolRegistry, tool
from mini_agent.models import ScriptedModel


@dataclass
class Item:
    sku: str
    qty: int = 1


@dataclass
class Order:
    customer: str
    items: list[Item]


@tool(requires_approval=True)
def place_order(order: Order) -> str:
    """Place an order."""
    return f"{order.customer}: {sum(item.qty for item in order.items)} unit(s)"


def approver(call: ToolCall) -> bool | Decision:
    total = sum(item.get("qty", 1) for item in call.arguments["order"]["items"])
    return True if total <= 10 else Decision(False, "over 10 units needs a manager")


def order(qty):
    return {"order": {"customer": "Ada", "items": [{"sku": "widget", "qty": qty}]}}


model = ScriptedModel([
    {"tool_calls": [{"name": "place_order", "arguments": order(qty)}]} for qty in ("2", 50, 2)
] + [{"text": "Done."}])
result = Agent(model, ToolRegistry([place_order]), approver=approver).run("Order widgets")
for event in result.trace.of_kind("tool_result"):
    print(event.data["content"])
```

Output:

```
arguments.order.items[0].qty: expected integer, got str
place_order did not run: approval denied (over 10 units needs a manager)
Ada: 2 unit(s)
```

An approver receives the `ToolCall` and returns `True`, `False` or a `Decision` with a
reason for the model. Invalid calls are rejected before anyone is asked, and each decision
is recorded in the trace as an `approval` event. To gate a tool you did not write, call
`registry.require_approval("add_note")`.

To plug in another model, implement one method:

```python
class MyModel:
    def generate(self, request: ModelRequest) -> ModelResponse: ...
```

To run a task from another program and get one JSON-ready dict back, use
`mini_agent.run_task`; see [integration.md](integration.md#from-python).

A model must return a `ModelResponse`. Anything else, or one whose fields have the wrong
types, ends the run with `model_error`, as an exception raised by `generate` does,
`asyncio.CancelledError` included. `SystemExit` is passed on, so a signal handler that
calls `sys.exit()` while the model answers ends the program. While a tool runs it does
not: there it becomes an error result. `KeyboardInterrupt` stops the run everywhere.

`Agent.run` re-raises `KeyboardInterrupt` after recording the `error` and `finish`
events, so a caller's own `on_event` hook sees the run end.

## Anthropic adapter

```bash
pip install -e ".[anthropic]"
export ANTHROPIC_API_KEY=...          # your own key; never commit it
export MINI_AGENT_MODEL=claude-sonnet-5-6   # optional; this is the default
mini-agent run "What is 17 * 23, and what day is it?" --model anthropic
```

`AnthropicModel` converts the conversation to the Messages API tool-use format
(`tool_use` blocks from the model, `tool_result` blocks back in a single user
message, `is_error` set on failures), calls `client.messages.create`, and reports
token usage, which the trace prints as a `Usage:` line. The key is read from
`ANTHROPIC_API_KEY` and passed to the client explicitly; without it the command
exits with an error.

`--base-url`, `ANTHROPIC_BASE_URL` or `AnthropicModel(base_url=...)` sends the requests
somewhere else, for example to a local gateway that speaks the same format. The key goes
to that address with every request.

Assistant turns are replayed to the API exactly as they were received, including
thinking blocks. Once memory truncation has dropped older messages, thinking
blocks are left out of the replayed turns, because they are tied to the
conversation that produced them.

**This adapter has not been run against the live API.** It is covered only by
tests that inject a stub client and assert on the requests it would send, and by tests
that point the real `anthropic` SDK at a stub server on `127.0.0.1`.

## How it behaves

- **Tools are plain functions.** `@tool` reads the signature and docstring and builds
  the schema. The description sent to the model is the whole docstring up to the first
  section heading (`Args:`, `Returns:`, `Raises:`), not only its first line; `Args:`
  entries become parameter descriptions. Supported hints: `str`, `int`, `float`, `bool`, `list[T]`, `tuple[...]`,
  `dict[str, T]`, `Literal[...]`, `Optional[T]`, unions, `Annotated[T, "description"]`,
  and dataclasses made of these, nested as deep as you like. Anything else fails at
  decoration time, not at call time.
- **Arguments are validated, then converted.** A dataclass parameter receives an
  instance, not a dict. Errors name the exact place, such as
  `arguments.order.items[0].qty: expected integer, got str`. A `ValueError` or
  `TypeError` raised in `__post_init__` is reported the same way.
- **Approval fails closed.** A tool marked `requires_approval` runs only after an
  approver returns `True` or `Decision(True)`. No approver, an approver that raises
  (also `SystemExit` or `asyncio.CancelledError`), or any other answer is a denial,
  which goes back to the model as an error result. The registry enforces this, so
  calling `ToolRegistry.execute` directly does not skip it.
- **Tool calls never raise into the loop.** Unknown tools, invalid arguments and
  exceptions inside a tool, `SystemExit` and `asyncio.CancelledError` included, all
  become error results that are sent back to the model, which can then correct itself.
  Ctrl-C (`KeyboardInterrupt`) still stops the run. Every result, error messages
  included, is cut to `max_output_chars` (4,000 by default).
- **Tools only run when the model stopped for tool use.** If a turn was cut off or
  refused, any tool calls in it may be incomplete, so they are not executed. They are
  never dropped silently: the trace gets an `error` entry naming them, and the run does
  not report `completed`. A `ModelResponse` built without a `stop_reason` gets
  `tool_use` when it has tool calls and `end_turn` when it has none.
- **Tool calls can run at the same time, if you ask.** By default the calls of one turn
  run one after another. With `parallel_tools=N` (or `--parallel-tools N`) calls that
  need no approval run in a thread pool; calls that need approval are still asked about
  and run one at a time. Results always go back to the model in call order.
- **Memory truncation is explicit.** The first message and the latest user message
  (the current task) are always kept, followed by the most recent messages up to
  `max_messages`. A tool result is never sent without its call, and the latest exchange
  is always sent whole, even if that exceeds a very small `max_messages`. Full history
  is kept in memory.
- **The calculator does not use `eval`.** It parses with `ast` and walks the tree
  against an allow-list of nodes, operators, names and functions, with limits on
  expression length, exponent size and rounding digits.
- **File access is confined to one directory.** `search_files` and `read_file` share one
  check: paths and patterns containing `..` or an absolute path are rejected, and every
  path is resolved, following symlinks, and must still be inside the sandbox.
  `search_files` does not enter linked folders at all.
- **Hidden files are off limits by default.** Dotfiles and everything inside a
  dot-directory (`.env`, `.git/config`, `.ssh/`) are skipped by `search_files` and
  refused by `read_file`, also when reached through a symlink with an ordinary name.
  `--include-hidden`, or `include_hidden=True` in the library, turns that off.
- **Text output is escaped.** The text trace and the approval prompt show control
  characters as `\x1b`-style escapes, so a file or a model reply cannot clear the screen
  or rewrite earlier lines. `--json` output and the trace data are not altered.
