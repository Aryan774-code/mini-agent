# Running mini-agent from another program

This page is the contract for programs that start `mini-agent` or import it. The JSON
shapes and exit codes described here do not change within the 0.4.x releases; a change
that removes a field or alters its meaning would raise `schema_version`. New fields may
be added, so read the fields you need and ignore the rest.

- [`mini-agent run --json`](#mini-agent-run---json) · [`mini-agent tools --json`](#mini-agent-tools---json)
- [Exit codes](#exit-codes) · [Approval without a person](#approval-without-a-person) ·
  [From Python](#from-python)
- [Using a gateway as the Claude address](#using-a-gateway-as-the-claude-address)
- [Tools that run docuquery and invoice-extractor](#tools-that-run-docuquery-and-invoice-extractor)

## `mini-agent run --json`

```bash
mini-agent run "What do 40 gaskets at 0.85 come to?" --script examples/scenarios/01_calculator.json --json
```

The task is an argument. With `--json` the command writes one JSON object to standard
output when the run ends and nothing else; warnings and errors go to standard error. It
never asks a question (see [approval](#approval-without-a-person)). The output is UTF-8
on a pipe and in a file, whatever the code page of the machine or `PYTHONIOENCODING`
says. On a console that cannot show a character, every character outside ASCII is
written as a `\uXXXX` escape, which is still valid JSON.

This is the real output of the command above, and a test runs it again and compares.
Only `duration_s` differs from run to run:

```json
{
  "schema_version": 1,
  "ok": true,
  "answer": "40 gaskets come to 34.0.",
  "stop_reason": "completed",
  "steps": 2,
  "tool_calls": [
    {
      "step": 1,
      "id": "call_1",
      "name": "calculator",
      "arguments": {
        "expression": "40 * 0.85"
      },
      "approved": null,
      "is_error": false,
      "content": "34.0",
      "duration_s": 0.000041
    }
  ],
  "usage": {
    "input_tokens": 0,
    "output_tokens": 0
  },
  "error": null,
  "model": "scripted",
  "trace": [
    {
      "step": 0,
      "kind": "task",
      "task": "What do 40 gaskets at 0.85 come to?"
    },
    {
      "step": 1,
      "kind": "model",
      "text": "Multiplying.",
      "tool_calls": [
        "calculator"
      ],
      "stop_reason": "tool_use",
      "dropped": 0
    },
    {
      "step": 1,
      "kind": "tool_call",
      "id": "call_1",
      "name": "calculator",
      "arguments": {
        "expression": "40 * 0.85"
      }
    },
    {
      "step": 1,
      "kind": "tool_result",
      "id": "call_1",
      "name": "calculator",
      "content": "34.0",
      "is_error": false
    },
    {
      "step": 2,
      "kind": "model",
      "text": "40 gaskets come to 34.0.",
      "tool_calls": [],
      "stop_reason": "end_turn",
      "dropped": 0
    },
    {
      "step": 2,
      "kind": "finish",
      "stopped": "completed",
      "steps": 2,
      "output": "40 gaskets come to 34.0.",
      "usage": {}
    }
  ]
}
```

### Result fields

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | `1`. Changes only if a field is removed or changes meaning. |
| `ok` | boolean | `true` exactly when `stop_reason` is `completed`. |
| `answer` | string | The final answer: the text of the model's last turn that had any. Empty if it never wrote text. |
| `stop_reason` | string | `completed`, `max_steps`, `model_error`, `tool_calls_not_run`, or the model's own stop reason such as `max_tokens` or `refusal`. |
| `steps` | integer | How many model calls were made. |
| `tool_calls` | array | Every tool call the model asked for, in order. See below. |
| `usage` | object | Token counts added up over the run. `input_tokens` and `output_tokens` are always there, and are `0` with the scripted model. |
| `error` | string or null | What went wrong when the run did not complete because of an error; otherwise `null`. |
| `model` | string or null | `scripted`, or the model ID used with `--model anthropic`. |
| `trace` | array | Every event of the run, as described under [Trace format](reference.md#trace-format). |

### Fields of each `tool_calls` entry

| Field | Type | Meaning |
|---|---|---|
| `step` | integer | The model call that asked for it, counting from 1. |
| `id` | string | The call's ID, as the model gave it. |
| `name` | string | The tool's name. |
| `arguments` | object | The arguments the model sent. |
| `approved` | boolean or null | The approval decision; `null` when the tool needed none or the call was invalid. |
| `is_error` | boolean or null | Whether the result was an error. `null` if the run was interrupted before the result. |
| `content` | string or null | The result text that went back to the model. |
| `duration_s` | number or null | How long the tool ran, in seconds. |

A denied approval and a failed tool call are part of a normal run: they appear here with
`is_error: true`, and the run can still end with `ok: true`.

## `mini-agent tools --json`

```bash
mini-agent tools --json
```

Prints the definitions of the tools a run would have, in the shape the Messages API
takes them. Without `--json` the command prints the bare list, as it always has. The
real output starts like this (the other built-in tools follow in the same list, and a
test checks this against the command):

```json
{
  "schema_version": 1,
  "tools": [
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
  ]
}
```

### Fields of `tools --json`

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | integer | `1`, as above. |
| `tools` | array | One object per tool, sorted by name, each with `name`, `description` and `input_schema` (a JSON Schema). |

`--docuquery-dir` and `--invoice-dir` add their tools to this list too.

## Exit codes

| Code | Kind | Meaning | Standard output with `--json` |
|---|---|---|---|
| 0 | Success | The run completed. | The result, `ok: true` |
| 1 | Partial result | The run ended early: `max_steps`, `model_error`, `tool_calls_not_run`, or a model stop reason. What was done so far is reported. Also used when the output itself could not be written (a closed pipe, a full disk). | The result, `ok: false` |
| 2 | Bad usage or bad input | Unknown option, missing or invalid script, missing folder, unknown tool name, missing API key, unusable base URL. Nothing was run. | Empty |
| 130 | Interrupted | Ctrl-C. | Empty |

Bad usage and bad input share code 2, as they did in 0.3.0; the message on standard
error says which it was.

## Approval without a person

Some tools need approval before each call: the ones named with `--require-approval`,
and `extract_invoice` always. `--approve` says what happens then:

| `--approve` | Effect |
|---|---|
| `deny` | Every such call is refused and the model is told so. **The default with `--json`.** |
| `allow` | Every such call runs. |
| `ask` | The question is put on standard error and the answer read from standard input; with no terminal the call is refused. The default without `--json`. |

So a program that runs `mini-agent run ... --json` is never left waiting for an answer,
and no gated tool runs unless the caller passed `--approve allow`.

## From Python

`run_task` runs a task and returns the same object as a dict. `result_to_dict` turns an
`AgentResult` you already have into it.

```python
from mini_agent.builtins import default_registry
from mini_agent.integration import run_task
from mini_agent.models import ScriptedModel

model = ScriptedModel([
    {"tool_calls": [{"name": "calculator", "arguments": {"expression": "40 * 0.85"}}]},
    {"text": "40 gaskets come to {{last_result}}."},
])
result = run_task("What do 40 gaskets at 0.85 come to?", model, default_registry("."))

print(result["schema_version"], result["ok"], result["stop_reason"])
print(result["answer"])
print([(call["name"], call["content"]) for call in result["tool_calls"]])
```

Output:

```
1 True completed
40 gaskets come to 34.0.
[('calculator', '34.0')]
```

| Name | What it is |
|---|---|
| `mini_agent.integration.run_task(task, model, registry=None, *, approve="deny", system=..., max_steps=8, max_messages=40, parallel_tools=1, model_label=None)` | Run once and return the result dict. `approve` is `"deny"`, `"allow"` or your own approver function. It never reads standard input. |
| `mini_agent.integration.result_to_dict(result, *, model=None)` | The result dict for an `AgentResult`. |
| `mini_agent.integration.SCHEMA_VERSION` | The number in `schema_version`. |

Both are also importable from `mini_agent` directly.

## Using a gateway as the Claude address

With `--model anthropic`, requests go to the address in `--base-url`, or else in
`ANTHROPIC_BASE_URL`, or else to the SDK's default. In Python it is
`AnthropicModel(base_url=...)`. The address must start with `http://` or `https://` and
must not contain a user name or password.

```bash
export ANTHROPIC_API_KEY=...        # the key the gateway expects, not necessarily a Claude key
mini-agent run "What is 17 * 23?" --model anthropic --base-url http://127.0.0.1:8080 --json
```

- **The key in `ANTHROPIC_API_KEY` is sent to that address**, with every request. Point
  it only at a server you trust with the key.
- The request is the standard Messages API one (`POST /v1/messages`, not streamed), made
  by the official `anthropic` SDK. Current SDK releases send the key as
  `Authorization: Bearer <key>`; older ones sent it as `x-api-key`. A gateway should
  accept both.
- **Errors from the address** end the run with `stop_reason: "model_error"` and exit
  code 1; `error` says which kind. A 401 is `The API rejected the credentials in
  ANTHROPIC_API_KEY.` A 403 is a different thing, a key that was accepted asking for
  something it may not have, and reads `The API did not permit the request (HTTP 403
  permission_error): ` followed by the server's own message, for example a gateway's
  `Model 'claude-sonnet-5-6' is not offered by this gateway`. (0.4.0
  reported a 403 with the 401 sentence.)
- **A 400** reads `The API rejected the request: ` followed by the server's own message.
  In a 400 and a 403 that message is put on one line, control characters are written as
  escapes such as `\x1b`, and it is cut to 300 characters.
- **The key is never printed.** If a server repeats the key in a message that is passed
  on (a 400 or a 403), it is replaced with `[removed]`.
- **This has been tested only against a local stub** that speaks the Messages format,
  on `127.0.0.1`, with the real SDK. It has not been run against the live API or
  against llm-gateway.

## Tools that run docuquery and invoice-extractor

Two optional tools start sibling command-line programs. They are not registered unless
you ask, mini-agent does not depend on those projects, and nothing is imported from
them.

| Tool | Turned on by | Runs |
|---|---|---|
| `search_documents(query, top_k=5)` | `--docuquery-dir DIR`, or `mini_agent.contrib.make_search_documents(DIR)` | `docuquery search --json --top-k N -- QUERY`, started in `DIR` |
| `extract_invoice(path)` | `--invoice-dir DIR`, or `mini_agent.contrib.make_extract_invoice(DIR)` | `invoice-extract FILE --json` for a file inside `DIR` |

`DIR` for `search_documents` is the directory `docuquery index` was run in, the one that
holds `.docuquery/`. For an index kept somewhere else, add `--docuquery-index PATH`
(in Python, `make_search_documents(DIR, index_path=PATH)`): the tool then runs
`docuquery search --json --top-k N --index PATH -- QUERY`, still started in `DIR`. A
relative `PATH` is taken from the directory mini-agent was started in and handed on as
an absolute path. Whether the file exists is left to docuquery, so an index that is
missing is a tool error on each search, not an error when mini-agent starts.
The model does not see where the index is: in error messages its path is replaced with
`<index>` and its folder with `<index folder>` (without `--docuquery-index`, that is `DIR`).
`--docuquery-program` and `--invoice-program` name a different
program: a name on `PATH`, a path, or a JSON list that also gives the first arguments,
such as `'["python", "-m", "docuquery"]'`.

What both tools do:

- **Find the program on `PATH`** each time they are called. If it is missing, the model
  gets a tool error saying so; the run goes on. `extract_invoice` looks for
  `invoice-extract`, then `invoice-extractor`. Only the absolute entries of `PATH` count:
  the current directory is not searched, on Windows either, and neither is an entry that
  is empty or `.`. A program given as a path (`./tools/docuquery`) is taken from the
  current directory.
- **Pass an argument list, never a shell command.** The query is one argument, after
  `--`, so quotes, `$(...)`, `;` or a leading dash in it mean nothing. On Windows a
  program that is a `.bat` or `.cmd` file is refused, because `cmd.exe` would read the
  arguments again.
- **Stop the program** after a timeout (30 seconds for a search, 60 for an invoice) or
  when it prints more than 200,000 bytes. Either is a tool error.
- **Give the program no standard input and none of your secrets.** It sees only the
  environment variables needed to start a program: `PATH`, the home and temporary
  folders, language settings, Python's own settings and the like
  (`PASSED_VARIABLES` in `mini_agent/contrib/_process.py`). API keys, tokens, proxy
  settings and everything else stay behind. To hand over more, name the variables in a
  program: `make_search_documents(DIR, environment=["DOCUQUERY_EMBEDDINGS_API_KEY"])`.
- **Hide where things are.** In the error messages of the program, its own path and that of
  a script or file you named on its command line are cut to their last part
  (`python.exe`), your home folder becomes `~`, and the invoice folder `<folder>`.
- **Read what the program prints as UTF-8.** `PYTHONIOENCODING=utf-8` is set for it
  unless you have set that variable, so a Python program does the same on Windows. A
  program of another kind has to print UTF-8 by itself.
- **`extract_invoice` only takes files inside its folder.** Absolute paths, `..`, links
  that lead outside and dotfiles are refused before anything is started. Because it
  reads a file, every call goes through approval, so with `--json` it runs only with
  `--approve allow`.

What comes back to the model is cut to the registry's usual 4,000 characters. The
`failures` of a `partial` invoice come before the invoice, so a long one does not hide them.

**What these tools expect of the other programs.** They were written against what those
projects document and promise, and are tested here only with stand-in programs
(`examples/scenarios/fakes/`), not with the real ones. The stand-ins print the keys and
use the exit codes those projects' integration pages promise:

- `docuquery search --json` prints JSON holding a list of passages, either at the top
  level or under `results` (also accepted: `passages`, `hits`, `matches`, `chunks`,
  `sources`). Each passage has a source file (`source`, `source_file`, `file`, `path` or
  `document`), a line range (`start_line` and `end_line`, `line_start` and `line_end`,
  or `lines`), a `score`, and its text (`text`, `snippet`, `passage`, `content` or
  `preview`). JSON in another shape is handed to the model as it is.
- `invoice-extract FILE --json` prints one JSON object with `status`, `invoices`,
  `failures` and `error`, and exits with 0 (`ok`), 3 (`partial`), 4 (`error`) or 2 (bad
  usage, no JSON), as invoice-extractor's integration page promises for 0.4.x. The tool
  goes by `status`:

  | `status` | Exit code | What the model gets |
  |---|---|---|
  | `ok` | 0 (1 with `--strict`) | `{"invoice": {...}, "messages": [...]}` |
  | `partial` | 3 | The same, with `"status": "partial"` and the program's `"failures"` list (`source`, `kind`, `reason`). Not a tool error. |
  | `error` | 4 | A tool error: `No invoice could be extracted from 'FILE' (exit code 4): ...` with the program's `error` text and its failures |
  | (no JSON) | 2 or any other | A tool error: `invoice extraction failed (exit code N): ...` with the end of standard error |

  The tool passes one file, for which invoice-extractor reports `ok` or `error`;
  `partial` belongs to folders and is handled in case it is reported. `invoice` is the
  first entry of `invoices`. What the program writes to standard error (the summary
  line, warnings) is passed on under `messages`, as before.
- **Older installs.** If the program rejects `--json` as an option it does not know
  (it exits with an error, prints nothing on standard output and names `--json` in an
  "unrecognized arguments", "unknown option" or "no such option" message), the tool runs
  it once more as `invoice-extract --format json FILE`, the output of invoice-extractor
  0.3.0: a bare list of invoices. No other failure leads to the older form.
  mini-agent 0.4.0 always ran that older form.
- JSON in the other shapes 0.4.0 accepted (a bare list, or an object with the invoices
  under `invoices`, `results` or `documents` and no `status`) is still read.
- For `search_documents`, a non-zero exit code is an error only when no passage came back.

Limits: a program that the started program itself starts is not stopped with it, and
the folder check is a path check made just before the program runs, not an operating
system sandbox.
