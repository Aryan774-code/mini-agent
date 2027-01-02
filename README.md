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
| `integration.py` | `run_task` and `result_to_dict`: one run as one JSON-ready dict, for other programs |
| `memory.py` | `ConversationMemory` and its truncation policy |
| `trace.py` | `Trace`: every step as data with a timestamp, rendered as text, JSON or JSON Lines |
| `models/base.py` | The `Model` protocol (one method: `generate`) |
| `models/scripted.py` | `ScriptedModel`: replays a JSON script |
| `models/anthropic.py` | `AnthropicModel`: adapter for the Messages API tool-use format (optional extra) |
| `builtins/` | `calculator`, `search_files`, `read_file`, `current_time`, `add_note` / `list_notes` / `search_notes` |
| `contrib/` | Optional, off by default: `search_documents` and `extract_invoice`, which run the separate docuquery and invoice-extractor programs |
| `cli.py`, `__main__.py` | `mini-agent run` and `mini-agent tools`; also `python -m mini_agent` |

How each piece behaves, and why, is written up in
[docs/reference.md](docs/reference.md#how-it-behaves).

## Install

Requires Python 3.11 or newer. There are no runtime dependencies. The GitHub Actions
workflow runs the tests on Python 3.11 to 3.14 on Linux and on Python 3.13 on Windows.

### Install a release

Each version is published on the
[Releases page](https://github.com/Aryan774-code/mini-agent/releases) with a wheel and a
source archive attached. Download the wheel and install the file:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install mini_agent-0.4.7-py3-none-any.whl
```

**Do not `pip install mini-agent` by name.** This project is not published on PyPI, so
that name there is not this project.

### Install from a clone

```bash
git clone https://github.com/Aryan774-code/mini-agent.git
cd mini-agent
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

The `dev` extra installs the tools the checks use: `pytest`, `pytest-cov`, `hypothesis`,
`ruff`, `mypy`, `build` and `twine`. The Anthropic adapter needs the optional extra:
`pip install -e ".[anthropic]"`. The examples below use the files in `examples/`, which
come with the clone and the source archive, not with the wheel.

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

### From another program

With `--json`, `mini-agent run` prints one JSON object and nothing else on standard output:
`answer`, `stop_reason`, `steps`, `tool_calls`, `usage`, `error`, the `trace` and a
`schema_version`. It never asks a question: calls that need approval are denied unless
you pass `--approve allow`. `from mini_agent import run_task` returns the same object.
[docs/integration.md](docs/integration.md) has the fields, the exit codes, sending Claude
requests through a gateway (`--base-url` or `ANTHROPIC_BASE_URL`), and the two optional
tools that run docuquery and invoice-extractor.

[docs/tutorial.md](docs/tutorial.md) carries on from here: failures fed back to the
model, approving tool calls, saving the trace to a file, and writing a tool of your own.
Every option and exit code is listed in [docs/reference.md](docs/reference.md).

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

Parallel tool calls, dataclass parameters, approvers, the `on_event` hook and the
Anthropic adapter are shown in [docs/reference.md](docs/reference.md#library). The
adapter has not been run against the live API; it is covered only by tests that use a
stub client or a stub server on `127.0.0.1`.

## How well it works

The repository has 21 scripted end-to-end scenarios in `examples/scenarios/`. Each is run
through the real command line with the real built-in tools, and its exit code, final
answer, every tool result and every approval decision are compared with what the file
says must happen. Together they cover all seven built-in tools, a denied and a granted
approval, tool errors fed back to the model, an unknown tool, invalid arguments, sandbox
refusals, the step limit, a failing model, the memory window and parallel calls. Four
cover the optional `search_documents` and `extract_invoice` tools with stand-in programs
(`examples/scenarios/fakes/`) in place of docuquery and invoice-extractor, so they show
how mini-agent starts a program and reads its output, not that the real ones work with it.

```bash
python examples/scenarios/run_scenarios.py
```

**21 of 21 scenarios pass** (Python 3.11, 3.12 and 3.14 on Linux; the test suite runs
them on every CI leg). Read that number for what it is: the scenarios are synthetic, and
were written alongside the tool by the same author, so they show that the runtime does
what it is documented to do, not how a real model would fare with it. No bug has been
found through them, and nothing was tuned to make them pass.

Separately, property-based tests (`tests/test_properties.py`, using `hypothesis`) check
rules over generated inputs: the calculator against Python's own arithmetic, schema
generation for generated function signatures, the memory window, output truncation and
control-character escaping. They found one bug, which is fixed and listed in the
[changelog](CHANGELOG.md).

## Documentation

| | |
|---|---|
| [docs/tutorial.md](docs/tutorial.md) | A five-minute walk-through using only the bundled files |
| [docs/reference.md](docs/reference.md) | Every command, option, setting and exit code; the script and trace formats; the library |
| [docs/integration.md](docs/integration.md) | Running it from another program: the JSON it prints, exit codes, the Python entry point, a gateway as the Claude address, the optional tools |
| [docs/troubleshooting.md](docs/troubleshooting.md) | The errors a new user is most likely to hit |
| [SECURITY.md](SECURITY.md) | How to report a problem, and what the tool does and does not protect against |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Set-up, the checks to run, and the rule that every fix needs a test |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version |

## Tests

```bash
pip install -e ".[dev]"
python -m pytest
```

The suite is fully offline: nothing leaves the machine and no test needs an API key. The
Claude adapter is tested against stubs only, one a server on `127.0.0.1` for the real SDK. The
examples in this README and in `docs/` are run as tests, so they cannot drift from what
the code does. Tests that need symlinks are skipped where the operating system does not
allow creating them, which is common on Windows.

The same checks run in GitHub Actions (`.github/workflows/tests.yml`) on every pull
request and every push to `main`; [CONTRIBUTING.md](CONTRIBUTING.md) lists them.

## Stability

mini-agent stays at 0.x, and its Python API may change between minor versions. Fixed
within the 0.4.x releases is the contract in [docs/integration.md](docs/integration.md):
the JSON printed by `mini-agent run --json` and `mini-agent tools --json` (fields may be
added, none removed or redefined) and the exit codes. Everything else may change: the
text output, the wording of messages, and what the optional tools hand to the model.

## Limitations

- **The scripted model does not reason.** It replays text and tool calls from a
  file. It demonstrates the runtime, not intelligence.
- **The Anthropic adapter is untested against the real API**, and on Windows the link
  protection for file access is tested with folder junctions, not with symlinks.
- **The base URL setting and the optional tools are untested against the real thing**:
  only against a stub server on `127.0.0.1` and stand-in programs. The API key is sent
  to whatever address is set, and `--approve allow` approves every gated call.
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
