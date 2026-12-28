# Changelog

## Unreleased

### Added

- Approval before selected tool calls: `@tool(requires_approval=True)`,
  `ToolRegistry.require_approval(...)`, `Agent(approver=...)`, `Decision`, an `approval`
  trace event, and `mini-agent run --require-approval TOOL`. Fails closed.
- `read_file` built-in with line ranges and paging. It shares its sandbox check with
  `search_files`.
- Dataclass and nested tool parameters, converted to instances, with error paths such as
  `arguments.order.items[0].qty`. Dataclass results are returned as JSON.
- `examples/approval.json`.

### Fixed

- Calculator: `round(7, -1000000000)` no longer hangs; overflow is an error instead of
  `inf` or `nan`; results too long to print give a clear message.
- Memory: the current task is no longer dropped when a memory is reused for a second long
  run, and a very small `max_messages` no longer hides the latest tool results.
- Notes: a note that cannot be encoded no longer erases the notes file; a damaged notes
  file is a clear error instead of a traceback.
- Tools can no longer change the trace and history by modifying their arguments.
- `Literal[1, ...]` no longer accepts `true`; `tuple[A, B]` is validated by position, and
  tuple parameters receive tuples.
- `sys.exit()` in a tool no longer ends the program; results with no JSON form are returned
  as text instead of being reported as failures; error results are never empty.
- Interrupting a tool no longer leaves an unanswered tool call in memory.
- Async functions and positional-only parameters are rejected at decoration time; defaults
  with no JSON form no longer break `to_schema()` output.
- `search_files`: one symlink loop or unreadable file no longer fails the whole search on
  Python 3.11; line numbers match editors when a file contains form feeds; a UTF-8 byte
  order mark is ignored.
- The CLI no longer crashes when the console encoding cannot represent the output.
