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
| `tools.py` | `@tool` decorator, JSON Schema from type hints, argument validation, `ToolRegistry` |
| `agent.py` | The loop, `max_steps`, error handling, `AgentResult` |
| `memory.py` | `ConversationMemory` and its truncation policy |
| `trace.py` | `Trace`: every step as data, rendered as text or JSON |
| `models/base.py` | The `Model` protocol (one method: `generate`) |
| `models/scripted.py` | `ScriptedModel`: replays a JSON script |
| `models/anthropic.py` | `AnthropicModel`: adapter for the Messages API tool-use format (optional extra) |
| `builtins/` | `calculator`, `search_files`, `current_time`, `add_note` / `list_notes` / `search_notes` |
| `cli.py` | `mini-agent run` and `mini-agent tools` |

Design decisions worth knowing:

- **Tools are plain functions.** `@tool` reads the signature and docstring and builds
  the schema. Supported hints: `str`, `int`, `float`, `bool`, `list[T]`,
  `dict[str, T]`, `Literal[...]`, `Optional[T]`, unions, and
  `Annotated[T, "description"]`. Anything else fails at decoration time, not at call time.
- **Tool calls never raise into the loop.** Unknown tools, invalid arguments and
  exceptions inside a tool all become error results that are sent back to the model,
  which can then correct itself.
- **Tools only run when the model stopped for tool use.** If a turn was cut off or
  refused, any tool calls in it may be incomplete, so they are not executed.
- **Memory truncation is explicit.** The first message (the task) is always kept,
  followed by the most recent messages up to `max_messages`. The window never starts
  with a tool result whose call has been dropped. Full history is kept for the trace.
- **The calculator does not use `eval`.** It parses with `ast` and walks the tree
  against an allow-list of nodes, operators, names and functions, with limits on
  expression length and exponent size.
- **File search is confined to one directory.** Patterns containing `..` or an
  absolute path are rejected, and every candidate path is resolved and checked to
  still be inside the sandbox.

## Install

Requires Python 3.11 or newer. Developed and tested on Python 3.14.6 (Windows).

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
  error:  Unknown tool 'web_search'. Available: add_note, calculator, current_time, list_notes, search_files, search_notes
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

Other options:

| Option | Meaning |
|---|---|
| `--max-steps N` | Maximum model calls (default 8). Exit code is 1 if the run did not complete. |
| `--max-messages N` | Size of the context window kept by memory (default 40) |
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

Result on Python 3.14.6, Windows 11:

```
106 passed, 1 skipped in 0.39s
```

The skipped test checks that file search does not follow a symlink out of the
sandbox; it is skipped where the operating system does not allow creating
symlinks, which was the case on the development machine. So that specific
protection is implemented but was not exercised there.

The suite is fully offline: no test makes a network call or needs an API key.

A GitHub Actions workflow (`.github/workflows/tests.yml`) runs the same command on
push for Python 3.11 and 3.13. It has not run yet, because this repository has
not been pushed anywhere.

## Limitations

- **The scripted model does not reason.** It replays text and tool calls from a
  file. It demonstrates the runtime, not intelligence.
- **The Anthropic adapter is untested against the real API**, and the symlink
  protection in file search is untested on Windows, as described above.
- **Synchronous and sequential.** One model call at a time, and tool calls within a
  turn run one after another. No streaming.
- **Truncation, not summarisation.** Old messages are simply left out of the
  context window. With the Anthropic adapter this also discards the model's earlier
  reasoning blocks, so long runs lose context abruptly.
- **Schema support is a subset.** No nested object models, dataclasses or
  `TypedDict` parameters; validation covers only what the generator emits.
- **`search_files` only searches.** It returns matching lines; there is no tool to
  read a whole file, and files over 1 MB or not valid UTF-8 are skipped.
- **`current_time` reports UTC only.**
- **No human approval step, no retries, no token budgeting, no refusal fallback.**
  A refused or cut-off model turn simply ends the run with that stop reason.
- **The sandbox is a path check, not an OS-level sandbox.** Tools you add yourself
  run with your process's full permissions.

## Roadmap

- Async loop with concurrent tool execution
- Streaming model output into the trace
- Summarising memory policy as an alternative to truncation
- An approval hook before selected tool calls
- Nested and dataclass parameter schemas
- A `read_file` tool with the same sandbox checks

## License

MIT. See [LICENSE](LICENSE).
