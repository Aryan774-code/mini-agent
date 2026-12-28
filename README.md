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
| `trace.py` | `Trace`: every step as data, rendered as text or JSON |
| `models/base.py` | The `Model` protocol (one method: `generate`) |
| `models/scripted.py` | `ScriptedModel`: replays a JSON script |
| `models/anthropic.py` | `AnthropicModel`: adapter for the Messages API tool-use format (optional extra) |
| `builtins/` | `calculator`, `search_files`, `read_file`, `current_time`, `add_note` / `list_notes` / `search_notes` |
| `cli.py` | `mini-agent run` and `mini-agent tools` |

Design decisions worth knowing:

- **Tools are plain functions.** `@tool` reads the signature and docstring and builds
  the schema. Supported hints: `str`, `int`, `float`, `bool`, `list[T]`, `tuple[...]`,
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
  which can then correct itself.
- **Tools only run when the model stopped for tool use.** If a turn was cut off or
  refused, any tool calls in it may be incomplete, so they are not executed.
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

## Install

Requires Python 3.11 or newer. First developed on Python 3.14.6 (Windows); the current
version was tested on Python 3.11.18 and 3.14.9 (Linux).

```bash
git clone https://github.com/Aryan774-code/mini-agent.git
cd mini-agent
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

The only development dependency is `pytest`. The Anthropic adapter needs the
optional extra: `pip install -e ".[anthropic]"`.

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

The model's lines come from `examples/demo.json`; the tool calls are really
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
Approve add_note({"text": "Check order 1041"})? [y/N] n
Task: Note the first order

[step 1]
  model:  Reading the first order.
  call:   read_file({"path": "orders.txt", "start_line": 3, "end_line": 3})
  result: orders.txt: lines 3-3 of 5
          2026-03-16  order 1041  widget      qty 12  unit price 19.99

[step 2]
  model:  Trying to save a note about it.
  call:   add_note({"text": "Check order 1041"})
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
| `--notes FILE` | Persist notes to a JSON file instead of keeping them in memory |
| `--json` | Print the trace as JSON |
| `mini-agent tools --sandbox DIR` | Print the built-in tool definitions as JSON |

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

`result.stopped` is `completed`, `max_steps`, `model_error`, or the model's own
stop reason (for example `max_tokens` or `refusal`). `result.trace.to_dict()`
gives the whole run as data.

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

Result on Python 3.14.9, Linux (Python 3.11.18 gives the same count):

```
186 passed in 0.28s
```

The tests that use symlinks, including the ones checking that file access does not follow a
symlink out of the sandbox, ran there. They are skipped where the operating system does
not allow creating symlinks, which is common on Windows. The current version has not been
run on Windows.

The suite is fully offline: no test makes a network call or needs an API key.

A GitHub Actions workflow (`.github/workflows/tests.yml`) runs the same command on
every push and pull request for Python 3.11 and 3.13.

## Limitations

- **The scripted model does not reason.** It replays text and tool calls from a
  file. It demonstrates the runtime, not intelligence.
- **The Anthropic adapter is untested against the real API**, and the symlink
  protection for file access is untested on Windows, as described above.
- **Synchronous and sequential.** One model call at a time, and tool calls within a
  turn run one after another. No streaming.
- **Truncation, not summarisation.** Old messages are simply left out of the
  context window. With the Anthropic adapter this also discards the model's earlier
  reasoning blocks, so long runs lose context abruptly.
- **Schema support is a subset.** No `TypedDict`, `Enum` or recursive dataclass
  parameters; validation covers only what the generator emits. For a union of
  dataclasses, the first member whose fields fit is used.
- **File tools handle UTF-8 text up to 1 MB.** `search_files` skips anything else and
  `read_file` reports an error. They can read every such file in the sandbox, which is
  the current directory unless `--sandbox` is given, so do not point it at a directory
  holding secrets such as a `.env` file.
- **`current_time` reports UTC only.**
- **Approval is per call and off by default.** Decisions are not remembered, and no
  built-in tool is gated unless you ask for it. `Tool.invoke` and calling the function
  yourself bypass the check.
- **No retries, no token budgeting, no refusal fallback.**
  A refused or cut-off model turn simply ends the run with that stop reason.
- **The sandbox is a path check, not an OS-level sandbox.** A program that swaps files
  between the check and the read could defeat it. Tools you add yourself
  run with your process's full permissions.

## Roadmap

- Async loop with concurrent tool execution
- Streaming model output into the trace
- Summarising memory policy as an alternative to truncation

## License

MIT. See [LICENSE](LICENSE).
