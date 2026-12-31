# Tutorial: five minutes with mini-agent

Everything here runs offline, with the files that come with the repository. You need a
clone with `pip install -e ".[dev]"` done (see the [README](../README.md#install)), and
a terminal in the repository's top directory. All output shown was captured from real
runs.

## 1. See the tools

```console
$ mini-agent --version
mini-agent 0.4.3
```

`mini-agent tools --sandbox examples/sandbox` prints the definitions a model would be
sent: seven tools (`add_note`, `calculator`, `current_time`, `list_notes`, `read_file`,
`search_files`, `search_notes`), each with a description and a JSON Schema built from
the Python function's type hints and docstring. The first one looks like this:

```json
{
  "name": "add_note",
  "description": "Save a short note for later.",
  "input_schema": {
    "type": "object",
    "properties": {
      "text": {
        "type": "string",
        "description": "What to remember."
      }
    },
    "required": [
      "text"
    ],
    "additionalProperties": false
  }
}
```

## 2. Run the agent

There is no real model here. A *script* (`examples/demo.json`) plays the model's part:
it lists what the model says and which tools it asks for. The tools are really run.

```bash
mini-agent run "What does the widget order come to?" --script examples/demo.json --sandbox examples/sandbox
```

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

Each `[step N]` is one model call. `{{last_result}}` in the script was replaced by the
calculator's real answer, which is how the note contains `239.88`. `--sandbox` names the
only directory the file tools may read.

## 3. Watch failures go back to the model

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

No tool call can crash the run. An unknown tool, a refused path, a wrong argument type
and a refused expression each became an `error:` result that the model could read.

## 4. Ask before a tool runs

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

## 5. Hit a limit

`--max-steps` bounds the number of model calls. This script wants four, and gets two:

```bash
mini-agent run "Keep calculating." --script examples/scenarios/11_step_limit.json --sandbox examples/sandbox --max-steps 2
```

```
Task: Keep calculating.

[step 1]
  model:  One.
  call:   calculator({"expression": "1 + 1"})
  result: 2

[step 2]
  model:  Two.
  call:   calculator({"expression": "2 + 2"})
  result: 4

Finished: max_steps after 2 step(s)
Final answer: Two.
```

The exit code of that command is 1, because the run did not complete. `echo $?` (or
`echo %ERRORLEVEL%` on Windows) shows it.

## 6. Keep the trace

`--trace-out FILE` also writes every event to a file, one JSON object per line, as it
happens:

```console
$ mini-agent run "What do 40 gaskets at 0.85 come to?" --script examples/scenarios/01_calculator.json --sandbox examples/sandbox --trace-out trace.jsonl
$ cat trace.jsonl
{"time": "2026-12-29T03:33:21.112Z", "step": 0, "kind": "task", "task": "What do 40 gaskets at 0.85 come to?"}
{"time": "2026-12-29T03:33:21.112Z", "step": 1, "kind": "model", "duration_s": 1.6e-05, "text": "Multiplying.", "tool_calls": ["calculator"], "stop_reason": "tool_use", "dropped": 0}
{"time": "2026-12-29T03:33:21.113Z", "step": 1, "kind": "tool_call", "id": "call_1", "name": "calculator", "arguments": {"expression": "40 * 0.85"}}
{"time": "2026-12-29T03:33:21.113Z", "step": 1, "kind": "tool_result", "duration_s": 4.7e-05, "id": "call_1", "name": "calculator", "content": "34.0", "is_error": false}
{"time": "2026-12-29T03:33:21.113Z", "step": 2, "kind": "model", "duration_s": 1e-05, "text": "40 gaskets come to 34.0.", "tool_calls": [], "stop_reason": "end_turn", "dropped": 0}
{"time": "2026-12-29T03:33:21.113Z", "step": 2, "kind": "finish", "stopped": "completed", "steps": 2, "output": "40 gaskets come to 34.0.", "usage": {}}
```

Your times and durations will differ. The last line of a trace file is always a `finish`
event, whether the run completed, hit a limit, failed, or was stopped with Ctrl-C.

## 7. Run all the scenarios

`examples/scenarios/` holds scripts like the two used above, each with the result it
must produce. One command runs and checks them all:

```console
$ python examples/scenarios/run_scenarios.py
PASS  01_calculator.json
PASS  02_search_then_read.json
PASS  03_read_file_ranges.json
PASS  04_current_time.json
PASS  05_notes.json
PASS  06_approval_denied.json
PASS  07_approval_granted.json
PASS  08_approval_without_terminal.json
PASS  09_tool_error_fed_back.json
PASS  10_unknown_tool.json
PASS  11_step_limit.json
PASS  12_invalid_arguments.json
PASS  13_sandbox_refusals.json
PASS  14_parallel_calls_keep_order.json
PASS  15_script_runs_out.json
PASS  16_memory_window.json
PASS  17_every_tool.json
PASS  18_search_documents.json
PASS  19_extract_invoice.json
PASS  20_extract_invoice_denied.json
PASS  21_search_documents_index.json

21 of 21 scenarios passed
```

## 8. Write a tool of your own

A tool is a plain function with type hints and a docstring. Save this as `add.py` and
run it with `python add.py`:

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
    {"text": "Adding.", "tool_calls": [{"name": "add", "arguments": {"a": 2, "b": "three"}}]},
    {"text": "Oops: {{last_result}}", "tool_calls": [{"name": "add", "arguments": {"a": 2, "b": 3}}]},
    {"text": "The sum is {{last_result}}."},
])
result = Agent(model, ToolRegistry([add])).run("What is 2 + 3?")
print(result.trace.render())
```

```
Task: What is 2 + 3?

[step 1]
  model:  Adding.
  call:   add({"a": 2, "b": "three"})
  error:  arguments.b: expected integer, got str

[step 2]
  model:  Oops: arguments.b: expected integer, got str
  call:   add({"a": 2, "b": 3})
  result: 5

[step 3]
  model:  The sum is 5.

Finished: completed after 3 step(s)
Final answer: The sum is 5.
```

The wrong argument never reached your function: it was checked against the schema built
from `b: int`.

## Where next

- [reference.md](reference.md): every option, the script format, the trace format and
  the library.
- [integration.md](integration.md): running `mini-agent` from another program, the JSON
  it prints, the exit codes, and the two tools that run docuquery and invoice-extractor.
- [troubleshooting.md](troubleshooting.md): when something does not work.
- To use a real model, see [the Anthropic adapter](reference.md#anthropic-adapter). It
  needs your own API key and has not been run against the live API.
