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
  outside the `--sandbox` directory.
- **Reading dotfiles.** `.env`, `.git/`, `.ssh/` and every other name starting with a
  dot are refused, also through a symlink with an ordinary name, unless
  `--include-hidden` is given.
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
  absolute paths.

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
- **Denial of service by a tool.** A tool that never returns cannot be cancelled.
- **The notes file** is plain JSON, readable by anyone who can read the file.

## Credentials

The only credential the project uses is `ANTHROPIC_API_KEY`, read from the environment
and passed to the SDK client. It is never written to the trace, to notes or to error
messages. Never commit a key; `.env` files are in `.gitignore`.
