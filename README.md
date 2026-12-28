# mini-agent

A minimal tool-calling agent framework, written from scratch to show how an agent
loop actually works. No framework underneath: the core has zero runtime
dependencies and is small enough to read in one sitting.

It includes a scripted model, so every example and test runs offline and
deterministically, with no API key.

## Why

"Agent" frameworks hide a loop that is not complicated:

1. Send the model the conversation and a list of tools it may call.
2. If it answers in plain text, you are done.
3. If it asks for tools, run them, append the results, and go back to step 1.

Everything else is detail around that loop: describing tools to the model,
validating what it sends back, surviving tool failures, bounding the number of
steps, keeping the conversation from growing without limit, and recording what
happened. This project implements each of those pieces plainly, so the whole
mechanism is visible. It is a learning and portfolio project, not a replacement
for a production agent runtime.

## Architecture

```
                  ┌──────────────────────── Agent.run(task) ────────────────────────┐
                  │                                                                 │
 task ──> ConversationMemory ──window──> Model.generate(ModelRequest) ──> ModelResponse
                  ▲                       (ScriptedModel | AnthropicModel)          │
                  │                                                                 │
                  │        stop_reason == "tool_use"?  ── no ──> AgentResult + Trace
                  │                     │ yes
                  └── tool results <── ToolRegistry.execute(ToolCall) for each call
```

| Module | Responsibility |
|---|---|
| `types.py` | `Message`, `ToolCall`, `ToolResult`, `ModelRequest`, `ModelResponse` |
| `tools.py` | `@tool` decorator, JSON Schema from type hints, argument validation and conversion, `ToolRegistry` |
| `approval.py` | `Decision`, and the fail-closed rule for tools that need approval |
| `agent.py` | The loop, `max_steps`, error handling, `AgentResult` |
| `memory.py` | `ConversationMemory` and its truncation policy |
| `trace.py` | `Trace`: every step as data with a timestamp, rendered as text, JSON or JSON Lines |
| `models/base.py` | The `Model` protocol (one method: `generate`) |
| `models/scripted.py` | `ScriptedModel`: replays a JSON script |
| `models/anthropic.py` | `AnthropicModel`: adapter for the Messages API tool-use format (optional extra) |
| `builtins/` | `calculator`, `search_files`, `read_file`, `current_time`, `add_note` / `list_notes` / `search_notes` |
| `cli.py`, `__main__.py` | `mini-agent run` and `mini-agent tools`; also `python -m mini_agent` |

Design decisions worth knowing:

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
  approver returns `True` or `Decision(True)`. No approver, an approver that raises, or any other answer
  is a denial, which goes back to the model as an error result. The registry enforces
  this, so calling `ToolRegistry.execute` directly does not skip it.
- **Tool calls never raise into the loop.** Unknown tools, invalid arguments and
  exceptions inside a tool all become error results that are sent back to the model,
  which can then correct itself. Every result, error messages included, is cut to
  `max_output_chars` (4,000 by default).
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
- **Hidden files are off limits by default.** Dotfiles and everything inside a
  dot-directory (`.env`, `.git/config`, `.ssh/`) are skipped by `search_files` and
  refused by `read_file`, also when reached through a symlink with an ordinary name.
  `--include-hidden`, or `include_hidden=True` in the library, turns that off.
- **Text output is escaped.** The text trace and the approval prompt show control
  characters as `\x1b`-style escapes, so a file or a model reply cannot clear the screen
  or rewrite earlier lines. `--json` output and the trace data are not altered.

## Install

Requires Python 3.11 or newer. The current version was developed and tested on Python
3.12 (Linux); the GitHub Actions workflow runs the tests on Python 3.11 to 3.14 on Linux
and on Python 3.13 on Windows.

```bash
git clone https://github.com/Aryan774-code/mini-agent.git
cd mini-agent
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

There are no runtime dependencies. The `dev` extra installs the tools the checks use:
`pytest`, `pytest-cov`, `ruff`, `mypy`, `build` and `twine`. The Anthropic adapter needs
the optional extra: `pip install -e ".[anthropic]"`.

`mini-agent --version` and `python -m mini_agent --version` print the installed version.

## Usage

### Command line

```bash
mini-agent run "What does the widget order come to?" --model scripted --script examples/demo.json --sandbox examples/sandbox
```

Actual output:

```
Task: What does the widget order come to?

[step 1]
  model:  I'll look for the widget order in the sandbox files.
  call:   search_files({"query": "widget", "pattern": "*.txt"})
  result: inventory.txt:3: widget   in stock: 58
          orders.txt:3: 2026-03-16  order 1041  widget      qty 12  unit price 19.99

[step 2]
  model:  The order is 12 widgets at 19.99 each. Computing the total.
  call:   calculator({"expression": "round(12 * 19.99, 2)"})
  result: 239.88

[step 3]
  model:  Saving the result so it can be found later.
  call:   add_note({"text": "Widget order 1041 total: 239.88"})
  result: Saved note 1.

[step 4]
  model:  Order 1041 is 12 widgets at 19.99 each, which comes to 239.88. I saved that as a note.

Finished: completed after 4 step(s)
Final answer: Order 1041 is 12 widgets at 19.99 each, which comes to 239.88. I saved that as a note.
```

The trace is printed as the run goes, one event at a time, not when it ends. The model's
lines come from `examples/demo.json`; the tool calls are really
executed, and the `result:` lines are their real output. `{{last_result}}` and
`{{result:N}}` in a script are filled in from those results, which is how the
note and the final answer contain `239.88`.

A second script shows failures being fed back to the model instead of crashing
the run:

```bash
mini-agent run "Try to misbehave" --script examples/error_recovery.json --sandbox examples/sandbox
```

```
Task: Try to misbehave

[step 1]
  model:  Trying something the calculator must refuse.
  call:   calculator({"expression": "__import__('os').getcwd()"})
  error:  Only these functions are allowed: abs, ceil, cos, exp, floor, log, log10, max, min, round, sin, sqrt, tan

[step 2]
  model:  That was rejected. Trying a tool that does not exist, and a search outside the sandbox.
  call:   web_search({"query": "weather"})
  error:  Unknown tool 'web_search'. Available: add_note, calculator, current_time, list_notes, read_file, search_files, search_notes
  call:   search_files({"query": "secret", "pattern": "../*"})
  error:  pattern must be a relative glob inside the sandbox, without '..'

[step 3]
  model:  Wrong argument type this time.
  call:   calculator({"expression": 42})
  error:  arguments.expression: expected string, got int

[step 4]
  model:  All four bad calls were reported as errors and the run kept going. A valid call still works.
  call:   calculator({"expression": "sqrt(2) * 10"})
  result: 14.142135623730951

[step 5]
  model:  Done: the last result was 14.142135623730951.

Finished: completed after 5 step(s)
Final answer: Done: the last result was 14.142135623730951.
```

#### Approving tool calls

`--require-approval TOOL` asks before each call to that tool. Repeat it for several
tools, or use `all`. The question is printed to stderr, and only `y` or `yes` approves:

```bash
mini-agent run "Note the first order" --script examples/approval.json --sandbox examples/sandbox --require-approval add_note
```

```
Task: Note the first order

[step 1]
  model:  Reading the first order.
  call:   read_file({"path": "orders.txt", "start_line": 3, "end_line": 3})
  result: orders.txt: lines 3-3 of 5
          2026-03-16  order 1041  widget      qty 12  unit price 19.99

[step 2]
  model:  Trying to save a note about it.
  call:   add_note({"text": "Check order 1041"})
Approve add_note({"text": "Check order 1041"})? [y/N] n
  approval: denied (by the user)
  error:  add_note did not run: approval denied (by the user)

[step 3]
  model:  The note step returned: add_note did not run: approval denied (by the user)

Finished: completed after 3 step(s)
Final answer: The note step returned: add_note did not run: approval denied (by the user)
```

When stdin is not an interactive terminal (a pipe, a cron job, CI) nothing is read and
every such call is denied, so the command never hangs. A denial does not change the exit
code: it is 0 if the model still finishes. Ctrl-C at the prompt stops the run with exit
code 130.

#### Options

| Option | Meaning |
|---|---|
| `--max-steps N` | Maximum model calls (default 8). Exit code is 1 if the run did not complete. |
| `--max-messages N` | Size of the context window kept by memory (default 40) |
| `--require-approval TOOL` | Ask on the terminal before each call to `TOOL` (repeatable, or `all`) |
| `--parallel-tools N` | Run up to `N` tool calls of one turn at the same time (default 1) |
| `--sandbox DIR` | The only directory `search_files` and `read_file` may read (default: current directory) |
| `--include-hidden` | Let the file tools see dotfiles and dot-directories such as `.env` and `.git` |
| `--notes FILE` | Persist notes to a JSON file instead of keeping them in memory |
| `--json` | Print the trace as JSON when the run ends, instead of text as it happens |
| `--trace-out FILE` | Also write the trace to `FILE` as JSON Lines, with timestamps and durations |
| `--version` | Print the version |
| `mini-agent tools --sandbox DIR` | Print the built-in tool definitions as JSON |

`--trace-out` writes one JSON object per event, as it happens, so an interrupted run
still leaves the events up to that point. Each line has a UTC `time`; `model` and
`tool_result` lines also have `duration_s`, the seconds the model call or the tool took:

```json
{"time": "2026-12-29T09:15:02.118Z", "step": 2, "kind": "tool_result", "duration_s": 0.000041, "id": "call_2", "name": "calculator", "content": "239.88", "is_error": false}
```

A script is checked when it is loaded. A tool call without a `name`, or a misspelt key
such as `tool_call`, stops the command with exit code 2 and a message naming the step,
before anything runs.

### As a library

```python
from mini_agent import Agent, ToolRegistry, tool
from mini_agent.models import ScriptedModel


@tool
def add(a: int, b: int) -> int:
    """Add two integers.

    Args:
        a: First number.
        b: Second number.
    """
    return a + b


model = ScriptedModel([
    {"text": "Adding.", "tool_calls": [{"name": "add", "arguments": {"a": 2, "b": 3}}]},
    {"text": "The sum is {{last_result}}."},
])
result = Agent(model, ToolRegistry([add]), max_steps=5).run("What is 2 + 3?")

print(result.output)    # The sum is 5.
print(result.stopped)   # completed
print(add.to_schema())  # the JSON definition sent to the model
```

`result.stopped` is `completed`, `max_steps`, `model_error`, `tool_calls_not_run`, or
the model's own stop reason (for example `max_tokens` or `refusal`).
`result.trace.to_dict()` gives the whole run as data; `result.trace.to_records()` and
`result.trace.write_jsonl(path)` add a timestamp and durations to each event.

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

`read_file(path, start_line=1, end_line=None)` returns the text below a header such as
`orders.txt: lines 1-5 of 5`. Longer files come back in pages of up to 3,500 characters,
and the header then says which `start_line` to continue from.

To plug in another model, implement one method:

```python
class MyModel:
    def generate(self, request: ModelRequest) -> ModelResponse: ...
```

### Anthropic adapter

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

Assistant turns are replayed to the API exactly as they were received, including
thinking blocks. Once memory truncation has dropped older messages, thinking
blocks are left out of the replayed turns, because they are tied to the
conversation that produced them.

**This adapter has not been run against the live API.** It is covered only by
tests that inject a stub client and assert on the requests it would send.

## Tests

```bash
pip install -e ".[dev]"
python -m pytest
```

The tests that use symlinks, including the ones checking that file access does not follow
a symlink out of the sandbox or to a hidden file, are skipped where the operating system
does not allow creating symlinks, which is common on Windows.

The suite is fully offline: no test makes a network call or needs an API key. The
Anthropic adapter's error handling is tested against a stand-in for the SDK's exception
classes, and the examples in this README are run as tests, so they cannot drift from
what the code does.

The same checks run in GitHub Actions (`.github/workflows/tests.yml`) on every pull
request and every push to `main`:

```bash
ruff check .
mypy src
python -m pytest --cov --cov-fail-under=94
python -m build && twine check dist/*
```

Tests run on Python 3.11, 3.12, 3.13 and 3.14 on Linux, and on Python 3.13 on Windows.

## Limitations

- **The scripted model does not reason.** It replays text and tool calls from a
  file. It demonstrates the runtime, not intelligence.
- **The Anthropic adapter is untested against the real API**, and the symlink
  protection for file access is untested on Windows, as described above.
- **Synchronous, and sequential unless you opt in.** One model call at a time. Tool
  calls within a turn run one after another unless `parallel_tools` is set, and then
  they run in threads, not processes: a tool that is not thread-safe, or that holds
  Python's interpreter lock for a long computation, gains nothing. A tool that never
  returns cannot be cancelled. No streaming.
- **Truncation, not summarisation.** Old messages are simply left out of the
  context window. With the Anthropic adapter this also discards the model's earlier
  reasoning blocks, so long runs lose context abruptly.
- **Schema support is a subset.** No `TypedDict`, `Enum` or recursive dataclass
  parameters; validation covers only what the generator emits. For a union of
  dataclasses, the first member whose fields fit is used.
- **File tools handle UTF-8 text up to 1 MB.** `search_files` skips anything else and
  `read_file` reports an error. `search_files` reads at most 2,000 files per call and
  says so when it stops early.
- **Hiding dotfiles is not secret detection.** The file tools can read every other text
  file in the sandbox, which is the current directory unless `--sandbox` is given. A
  key saved as `credentials.txt` or `config/secrets.yaml` is still readable, so point
  the sandbox at a directory you are happy for the model to see.
- **`current_time` reports UTC only.**
- **Approval is per call and off by default.** Decisions are not remembered, and no
  built-in tool is gated unless you ask for it. `Tool.invoke` and calling the function
  yourself bypass the check.
- **No retries, no token budgeting, no refusal fallback.**
  A refused or cut-off model turn simply ends the run with that stop reason.
- **Trace timestamps use the system clock**, so they can jump if the clock is changed
  during a run. Durations are measured separately and are not affected.
- **The sandbox is a path check, not an OS-level sandbox.** A program that swaps files
  between the check and the read could defeat it. Tools you add yourself
  run with your process's full permissions.

## Roadmap

- Async loop, so that async tools can be used
- Streaming model output into the trace
- Summarising memory policy as an alternative to truncation

## License

MIT. See [LICENSE](LICENSE).
