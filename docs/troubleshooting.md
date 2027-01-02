# Troubleshooting

Messages are shown as the command prints them. Anything starting with `error:` comes
with exit code 2 and means nothing was run.

## Installing

**`mini-agent: command not found`** (or `'mini-agent' is not recognized` on Windows).
The virtual environment is not active, or the package is not installed in it. Activate
it (`source .venv/bin/activate`, or `.venv\Scripts\activate` on Windows) and run
`pip install -e ".[dev]"`. `python -m mini_agent` works wherever the package is
installed, without the script.

**`pip install mini-agent` installed something else.** This project is not on PyPI.
Install from a clone or from a wheel on the
[Releases page](https://github.com/Aryan774-code/mini-agent/releases).

**`requires a different Python`.** Python 3.11 or newer is needed.

## Starting a run

**`error: --script is required with --model scripted`.** The default model replays a
script. Add `--script examples/demo.json`, or use `--model anthropic`.

**`error: Cannot read script 'x.json': No such file or directory`.** The path is
relative to the directory you are in. The examples assume the repository's top
directory. The `examples/` folder is in a clone and in the source archive, not in the
wheel.

**`error: Script '...' is not valid JSON: ...`** The message gives the line and column.
A trailing comma is the usual cause.

**`error: Script '...': step 1: unknown key 'tool_call' (allowed: text, tool_calls)`.**
A misspelt key. The allowed keys are listed in the message; see
[Script format](reference.md#script-format).

**`error: Script '...' is not UTF-8 text`.** Save the file as UTF-8. A byte order mark
("UTF-8 with BOM", which Windows Notepad may write) is accepted.

**`error: Sandbox directory does not exist: ...`** `--sandbox` must name an existing
directory. Without the option, the current directory is used.

**`error: Unknown tool 'ad_note'. Available: ...`** The name given to
`--require-approval` is not a tool. The message lists the real names.

**`error: '...' is not a valid notes file`.** The file given to `--notes` exists but is
not a notes file written by this tool. Use another path, or delete the file if you do
not need it.

**`error: Cannot write trace file '...': ...`** The directory for `--trace-out` must
exist and be writable.

**`error: ANTHROPIC_API_KEY is not set; the anthropic model cannot be used.`** Set the
variable to your own key, or leave `--model` out to use the offline scripted model.

**`error: The 'anthropic' package is not installed.`** Run
`pip install -e ".[anthropic]"`.

**`error: The base URL must be an http:// or https:// address with a host`.** Check
`--base-url` and the `ANTHROPIC_BASE_URL` variable, which may have been set by another
tool. It needs the scheme: `http://127.0.0.1:8080`, not `127.0.0.1:8080`.

**The run ends with `model_error: ... rejected the credentials` when using a gateway.**
The key in `ANTHROPIC_API_KEY` is what is sent to the address in `--base-url`, so it must
be the key that gateway expects. Current `anthropic` SDK releases send it as
`Authorization: Bearer`, older ones as `x-api-key`.

**The run ends with `model_error: ... did not permit the request (HTTP 403 ...)`.** The
key was accepted, and what it asked for was refused: that is a 403, where a key that is
not accepted is a 401. The text after the colon is the server's own message, for example
a gateway saying it does not offer the model. Fix what it names: choose a model the
gateway lists with `MINI_AGENT_MODEL`, or give the key access to it. Before 0.4.1 this
was reported with the same sentence as a rejected key.

## During a run

**Every call to a tool is denied with `approval needs an interactive terminal`.** You
used `--require-approval` where there is nobody to ask: input is piped, or the command
runs from cron or CI. That is deliberate, so the command cannot hang. Run it in a
terminal, drop the option, or state the policy with `--approve allow` or `--approve deny`.

**A call is denied with `the approval policy is 'deny'`.** With `--json` nothing is ever
asked, and calls that need approval (those named with `--require-approval`, and
`extract_invoice` always) are refused unless you pass `--approve allow`.

**`The program 'docuquery' was not found on PATH.`** (or `'invoice-extract'`). The
optional tools start programs from other projects, which are not installed with
mini-agent. Install the project, or name the program with `--docuquery-program` or
`--invoice-program`. On Windows a `.bat` or `.cmd` file is refused; give the real
program, for example `'["python", "-m", "docuquery"]'`. A program in the current directory
is not found by its name alone; give its path, such as `./docuquery`.

**A program reading `--json` output gets an object, not a list.** Since 0.4.0 `--json`
prints one object; the list of events it used to print is under `trace`.

**A tool result ends with `... [truncated N characters]`.** Tool output is cut to 4,000
characters. With `read_file`, ask for a line range; its header says where to continue. `search_files`
stays below the limit and says in its last line when there are more matches.

**`Cannot read '.env': hidden files (names starting with '.') are not available`.**
Dotfiles are refused unless you pass `--include-hidden`. Read
[SECURITY.md](../SECURITY.md) before you do.

**`path must be a relative path inside the sandbox, without '..'`.** The file tools take
paths relative to `--sandbox`. Absolute paths and `..` are refused on purpose.

**`search_files` finds nothing in a file you can see.** Files that are not UTF-8 text,
are larger than 1 MB, or are hidden are skipped without a message, and so are folders that
are only linked (symlinks, Windows junctions). The pattern is a
glob applied at every depth, so `*.txt` also matches `notes/a.txt`.

**`Finished: max_steps after N step(s)` and exit code 1.** The model wanted more calls
than `--max-steps` allows (default 8). Raise it.

**`Finished: model_error ...` with `ModelError: The script has no more steps`.** The
script's last step has tool calls, so the run asked for another turn. End the script
with a step that has only `text`.

**The final answer contains `(no tool result yet)` or `(no tool result 3)`.** A
`{{result:N}}` placeholder points at a result the model cannot see: either there are
fewer than N, or older ones were left out by `--max-messages`.

**Output shows `\x1b[2J` or similar.** A tool result or model reply contained terminal
control characters. They are shown as text so they cannot act on your terminal. `--json`
and `--trace-out` hold the original characters.

**`warning: the trace file is incomplete: ...`** Writing to the `--trace-out` file
failed part-way (for example a full disk). The run itself carried on.

## With parallel tools

**A tool of your own gives wrong results with `--parallel-tools` or
`parallel_tools=`.** Tools then run in worker threads at the same time. A tool that
shares state must protect it with a lock. The built-in tools do.

## Still stuck

Run the same command with `--json` or `--trace-out trace.jsonl` and read the events: the
`tool_call` and `tool_result` pairs show exactly what was asked and answered. Then open
an [issue](https://github.com/Aryan774-code/mini-agent/issues) with the command, the
output and `mini-agent --version`. Do not paste API keys.
