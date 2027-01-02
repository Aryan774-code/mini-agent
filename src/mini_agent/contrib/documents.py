"""``search_documents``: ask a docuquery index for the passages that match a query."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePath
from typing import Any

from ..tools import Tool, ToolError, tool
from ._process import find_program, run_program, without_machine, without_path

DEFAULT_PROGRAM = "docuquery"
MAX_TOP_K = 20
MAX_QUERY_CHARS = 500
MAX_PASSAGE_CHARS = 400
_INSTALL_HINT = "Install docuquery-rag, or pass the program to use."
_LIST_KEYS = ("results", "passages", "hits", "matches", "chunks", "sources")
_SOURCE_KEYS = ("source", "source_file", "file", "path", "document")
_TEXT_KEYS = ("text", "snippet", "passage", "content", "preview")


def _first(item: Mapping[str, Any], keys: Sequence[str]) -> Any:
    return next((item[key] for key in keys if item.get(key) is not None), None)


def _line_range(item: Mapping[str, Any]) -> str:
    """The passage's lines as ``12-17``, from whichever of the usual spellings is there."""
    start = _first(item, ("start_line", "line_start", "first_line"))
    end = _first(item, ("end_line", "line_end", "last_line"))
    span = _first(item, ("lines", "line_range"))
    if start is None and isinstance(span, (list, tuple)) and len(span) == 2:
        start, end = span
    elif start is None and isinstance(span, Mapping):
        start, end = span.get("start"), span.get("end")
    elif start is None and isinstance(span, str):
        return span
    if isinstance(start, bool) or not isinstance(start, int):
        return ""
    if isinstance(end, bool) or not isinstance(end, int) or end == start:
        return str(start)
    return f"{start}-{end}"


def passages_in(data: Any) -> list[Mapping[str, Any]] | None:
    """Find the list of passages in docuquery's JSON; ``None`` when there is no such list."""
    if isinstance(data, Mapping):
        data = next((data[key] for key in _LIST_KEYS if isinstance(data.get(key), list)), None)
    if not isinstance(data, list):
        return None
    return [item for item in data if isinstance(item, Mapping)]


def render_passages(passages: Sequence[Mapping[str, Any]]) -> str:
    """Passages as text for the model: ``[1] file:12-17 (score 4.162)`` and the text below."""
    blocks = []
    for number, item in enumerate(passages, start=1):
        source = _first(item, _SOURCE_KEYS)
        lines = _line_range(item)
        where = str(source) if source is not None else "(unknown source)"
        if lines:
            where = f"{where}:{lines}"
        score = item.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            where = f"{where} (score {score:.3f})"
        text = _first(item, _TEXT_KEYS)
        body = " ".join(str(text).split())[:MAX_PASSAGE_CHARS] if text is not None else ""
        blocks.append(f"[{number}] {where}" + (f"\n    {body}" if body else ""))
    return "\n".join(blocks)


def without_index(text: str, index: PurePath) -> str:
    """``text`` without the location of ``index``: ``<index>``, and ``<index folder>`` for its folder.

    The folder is replaced too because docuquery also names the files it keeps
    beside the index, such as ``index.vectors.json``.
    """
    text = without_path(text, index, "<index>")
    if index.parent == index.parent.parent:  # the root of a drive says nothing, and "/" is everywhere
        return text
    return without_path(text, index.parent, "<index folder>")


def make_search_documents(
    index_dir: str | Path,
    *,
    program: str | Sequence[str] = DEFAULT_PROGRAM,
    timeout: float = 30.0,
    max_output_bytes: int = 200_000,
    extra_args: Sequence[str] = (),
    index_path: str | Path | None = None,
    environment: Sequence[str] = (),
) -> Tool:
    """Create a ``search_documents`` tool that runs ``docuquery search --json``.

    Args:
        index_dir: The directory the program is started in. Without
            ``index_path`` it must be the one ``docuquery index`` was run in,
            which holds its ``.docuquery`` folder.
        program: The program to run: a name on ``PATH``, a path, or a list
            such as ``[sys.executable, "-m", "docuquery"]``.
        timeout: Seconds after which the program is stopped.
        max_output_bytes: The program is stopped if it prints more than this.
        extra_args: Extra arguments put before the query on every call.
        index_path: The index file to search, passed to the program as
            ``--index PATH``, for an index that is not in docuquery's default
            place. A relative path is taken from the current directory when
            this function is called, not from ``index_dir``. Whether the file
            exists is left to the program, each time it runs.
        environment: Names of environment variables the program may see besides
            the few it needs to start, for example
            ``["DOCUQUERY_EMBEDDINGS_API_KEY"]`` with ``--hybrid``. Nothing else
            of this process's environment is handed on.

    Raises:
        ValueError: if ``index_dir`` is not an existing directory, or
            ``index_path`` is empty.
    """
    directory = Path(index_dir).resolve()
    if not directory.is_dir():
        raise ValueError(f"Document index directory does not exist: {index_dir}")
    fixed = [str(item) for item in extra_args]
    index: Path | None = None
    if index_path is not None:
        if not str(index_path).strip():
            raise ValueError("The document index path must not be empty")
        index = Path(index_path).resolve()
        fixed = ["--index", str(index), *fixed]

    @tool
    def search_documents(query: str, top_k: int = 5) -> str:
        """Search the indexed documents and return the best-matching passages.

        Each passage is shown as "[rank] file:first-last line (score)" with
        its text below. Searching is by keywords, so use the words the
        documents are likely to contain.

        Args:
            query: What to look for.
            top_k: How many passages to return (1-20).
        """
        if not query.strip():
            raise ToolError("query must not be empty")
        if len(query) > MAX_QUERY_CHARS:
            raise ToolError(f"query must be at most {MAX_QUERY_CHARS} characters")
        count = max(1, min(int(top_k), MAX_TOP_K))
        command = find_program(program, install_hint=_INSTALL_HINT)
        # "--" ends the options, so a query that starts with a dash is still a query.
        arguments = ["search", "--json", "--top-k", str(count), *fixed, "--", query]
        result = run_program(
            [*command, *arguments],
            cwd=directory,
            timeout=timeout,
            max_output_bytes=max_output_bytes,
            environment=environment,
        )

        def scrub(text: str) -> str:
            """Keep the index's location, and the program's, out of what the model sees."""
            if index is not None:
                text = without_index(text, index)
            elif directory != directory.parent:  # the program looks for the index in there
                text = without_path(text, directory, "<index folder>")
            return without_machine(text, [*command, *fixed])

        try:
            data = json.loads(result.stdout)
        except (ValueError, RecursionError) as exc:
            detail = result.error_text(scrub) or "it printed no JSON"
            raise ToolError(
                f"docuquery search failed (exit code {result.returncode}): {detail}"
            ) from exc
        passages = passages_in(data)
        if result.returncode != 0 and not passages:
            detail = result.error_text(scrub)
            if isinstance(data, Mapping) and isinstance(data.get("error"), str):
                detail = scrub(data["error"])
            raise ToolError(
                f"docuquery search failed (exit code {result.returncode})"
                + (f": {detail}" if detail else "")
            )
        if passages is None:
            # A shape this tool does not know: hand over the JSON as it is.
            return json.dumps(data, ensure_ascii=False)
        if not passages:
            return f"No passages matched {query!r}."
        return render_passages(passages[:count])

    return search_documents
