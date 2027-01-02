# Security

## Reporting a problem

Please report security problems privately, not in a public issue. Use GitHub's private
vulnerability reporting: on the
[repository page](https://github.com/Aryan774-code/mini-agent), open the **Security**
tab and choose **Report a vulnerability**. Say what you did, what happened, and which
version (`mini-agent --version`) you used. Do not include real API keys or private
files.

This is a learning and portfolio project maintained by one person. There is no
guaranteed response time. Only the latest release is fixed.

## What the tool protects against

These are tested behaviours, not promises of a hardened product.

- **Reading outside the sandbox.** `search_files` and `read_file` refuse absolute paths
  and `..`, resolve every path including symlinks, and refuse anything that ends up
  outside the `--sandbox` directory. `search_files` does not enter linked folders.
- **Reading dotfiles.** `.env`, `.git/`, `.ssh/` and every other name starting with a
  dot are refused, also through a symlink with an ordinary name, unless
  `--include-hidden` is given.
- **Running a planted program.** The programs behind `search_documents` and
  `extract_invoice` are looked up in the absolute entries of `PATH` only, not in the
  current directory, which may hold files of somebody else.
- **Code in calculator input.** The calculator does not use `eval`. It accepts only
  numbers, arithmetic operators and a fixed list of functions, with limits on size.
- **Unapproved calls to gated tools.** A tool marked as needing approval runs only after
  an explicit yes. No approver, no terminal, an approver that fails, or any other answer
  is a denial.
- **Terminal escape sequences.** Control characters in model text, tool results and tool
  names are shown as visible escapes in the text trace and the approval prompt, so they
  cannot clear the screen, rewrite earlier lines or disguise what you are approving.
- **A flood of tool output.** Every tool result is cut to a fixed length before it goes
  back to the model.
- **Bad arguments.** Arguments from the model are checked against the tool's schema
  before the tool runs.
- **Leaking paths to the model.** File and notes errors sent to the model do not contain
  absolute paths. In the errors of the programs behind `search_documents` and
  `extract_invoice`, the places mini-agent knows are replaced: the index, the invoice
  folder, the program itself and your home folder. Another path they print is shown.

## What it does not protect against

- **It is not an operating-system sandbox.** The sandbox is a path check inside the
  Python process. A program that swaps files between the check and the read could
  defeat it. Do not rely on it against a hostile local user.
- **Tools you write run with your full permissions.** Nothing restricts what a tool
  function does. A tool that runs shell commands or sends email will do so whenever the
  model asks, unless you gate it with approval.
- **Prompt injection.** Text in a file the model reads can tell the model to call tools.
  The runtime cannot tell an instruction from data. Gate any tool whose effect matters,
  and point the sandbox only at files you are happy for the model to see.
- **Secrets in ordinary files.** Hiding dotfiles is not secret detection. A key saved as
  `credentials.txt` inside the sandbox is readable.
- **What a model provider sees.** With `--model anthropic`, the task, tool results
  (including file contents the model reads) and notes are sent to the API.
- **Approval is per call.** Nothing is remembered, no built-in tool is gated unless you
  ask, and `Tool.invoke` or calling the function directly skips the check.
- **Trace files and `--json` output are not escaped or redacted.** They hold exactly
  what the model and the tools produced. Treat them as you would the data itself.
- **Denial of service by a tool.** A tool that never returns cannot be cancelled. The
  two optional tools that start other programs do stop them, after a timeout or too much
  output, but not anything those programs start themselves.
- **What the optional tools' programs do.** `search_documents` and `extract_invoice` run
  docuquery and invoice-extractor with your permissions. mini-agent passes them an
  argument list (no shell), no standard input and only the environment variables a
  program needs to start, so no API credentials unless your code names one, and
  `extract_invoice` checks that the file is inside its folder first; what the programs
  then do with their input is up to them.
- **`--approve allow` approves everything that needs approval**, without asking. Use it
  only for tools you would let the model call freely.
- **The notes file** is plain JSON, readable by anyone who can read the file.

## Credentials

The only credential the project uses is `ANTHROPIC_API_KEY`, read from the environment
and passed to the SDK client. It is never written to the trace, to notes, to `--json`
output or to error messages, and it is not passed on to programs the optional tools
start. It is sent to one address: the SDK's default, or the one you set with
`--base-url` or `ANTHROPIC_BASE_URL`. Whoever runs that address receives the key, so set
it only to a server you trust. An address containing a user name or password is refused. Never commit a key; `.env` files are in `.gitignore`.
