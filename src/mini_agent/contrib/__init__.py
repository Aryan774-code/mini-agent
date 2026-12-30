"""Optional tools that run sibling command-line programs.

Nothing here is registered by default. Create a tool with one of the factories
and add it to a registry yourself, or use the ``--docuquery-dir`` (with
``--docuquery-index`` for an index kept elsewhere) and ``--invoice-dir``
options of ``mini-agent run``:

    from mini_agent import ToolRegistry
    from mini_agent.contrib import make_extract_invoice, make_search_documents

    registry = ToolRegistry([
        make_search_documents("docs"),          # runs: docuquery search --json
        make_extract_invoice("invoices"),       # runs: invoice-extract FILE --json
    ])

The programs are separate projects that must already be installed; mini-agent
does not depend on them and imports nothing from them.
"""

from __future__ import annotations

from ._process import ProgramOutput, find_program, run_program
from .documents import make_search_documents
from .invoices import make_extract_invoice

__all__ = [
    "ProgramOutput",
    "find_program",
    "make_extract_invoice",
    "make_search_documents",
    "run_program",
]
