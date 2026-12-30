"""Tests for the optional tools that run sibling programs.

No real docuquery or invoice-extractor is involved: every test starts a small
stand-in program written in Python, by giving the tool ``[sys.executable,
script]`` as its program. That form works the same on every platform.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from mini_agent import Decision, ToolCall, ToolRegistry
from mini_agent.builtins import default_registry
from mini_agent.cli import main
from mini_agent.contrib import _process as process_module
from mini_agent.contrib import (
    find_program,
    make_extract_invoice,
    make_search_documents,
    run_program,
)
from mini_agent.contrib.documents import passages_in, render_passages
from mini_agent.contrib.invoices import invoices_in
from mini_agent.tools import ToolError

ROOT = Path(__file__).resolve().parent.parent
FAKES = ROOT / "examples" / "scenarios" / "fakes"
DOCS = FAKES / "docs"
INVOICES = FAKES / "invoices"
FAKE_DOCUQUERY = [sys.executable, str(FAKES / "fake_docuquery.py")]
FAKE_EXTRACT = [sys.executable, str(FAKES / "fake_invoice_extract.py")]
posix_only = pytest.mark.skipif(os.name == "nt", reason="a script cannot be put on PATH as a program")


def program(tmp_path: Path, body: str, name: str = "stand_in.py") -> list[str]:
    """A stand-in program: a Python script, started with this interpreter."""
    script = tmp_path / name
    script.write_text("import json, os, sys, time\n" + body, encoding="utf-8")
    return [sys.executable, str(script)]


def echo_arguments(tmp_path: Path) -> list[str]:
    """A program that reports how it was started.

    Its JSON has no list of passages, so the search tool hands it over as it
    is; the total makes it an invoice for the invoice tool.
    """
    return program(
        tmp_path,
        "print(json.dumps({'total': 0, 'seen': {'argv': sys.argv[1:], 'cwd': os.getcwd(), 'stdin': sys.stdin.read(),"
        " 'environment': {k.upper(): v for k, v in os.environ.items()}}}))\n",
    )


def started_with(output: str) -> dict[str, Any]:
    return json.loads(output)["seen"]


# --- search_documents -----------------------------------------------------------


def test_search_documents_returns_ranked_passages() -> None:
    search = make_search_documents(DOCS, program=FAKE_DOCUQUERY)
    assert search.name == "search_documents" and not search.requires_approval
    assert search.invoke({"query": "logs kept", "top_k": 2}) == (
        "[1] handbook.md:10-11 (score 4.000)\n"
        "    Application logs are kept for fourteen days in the central log store. "
        "Audit logs are kept for one year.\n"
        "[2] handbook.md:8 (score 1.000)\n"
        "    ## Logs"
    )
    assert search.invoke({"query": "zebra"}) == "No passages matched 'zebra'."


def test_the_query_is_one_argument_after_a_double_dash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-secret")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:1")
    search = make_search_documents(tmp_path, program=echo_arguments(tmp_path), extra_args=["--source", "a*"])
    nasty = '--index /etc/passwd; echo "$(id)" `id` & del *.* %PATH% \'x\''
    seen = started_with(search.invoke({"query": nasty, "top_k": 99}))
    assert seen["argv"] == ["search", "--json", "--top-k", "20", "--source", "a*", "--", nasty]
    assert Path(seen["cwd"]) == tmp_path.resolve()
    assert seen["stdin"] == ""
    assert not [name for name in seen["environment"] if name.startswith("ANTHROPIC_")]
    assert started_with(search.invoke({"query": "x", "top_k": -3}))["argv"][3] == "1"


SECRETS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN",
           "DATABASE_URL", "HTTPS_PROXY", "SOMETHING_NOBODY_LISTED")


@pytest.mark.parametrize("which", ["search_documents", "extract_invoice"])
def test_a_started_program_sees_only_the_variables_it_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    for name in SECRETS:
        monkeypatch.setenv(name, "secret-value")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")

    def environment_with(**options: Any) -> dict[str, str]:
        if which == "search_documents":
            searcher = make_search_documents(tmp_path, program=echo_arguments(tmp_path), **options)
            return started_with(searcher.invoke({"query": "x"}))["environment"]
        extractor = make_extract_invoice(tmp_path, program=echo_arguments(tmp_path), **options)
        return json.loads(extractor.invoke({"path": "a.txt"}))["invoice"]["seen"]["environment"]

    seen = environment_with()
    assert not set(SECRETS) & set(seen) and "secret-value" not in seen.values()
    assert seen["PATH"] == os.environ["PATH"] and seen["LC_ALL"] == "C.UTF-8"

    # Only what the caller names is added, and naming an unset variable is not an error.
    monkeypatch.delenv("DATABASE_URL")
    seen = environment_with(environment=["OPENAI_API_KEY", "DATABASE_URL"])
    assert set(SECRETS) & set(seen) == {"OPENAI_API_KEY"}


def test_search_documents_refuses_unusable_queries_without_starting_anything(tmp_path: Path) -> None:
    marker = tmp_path / "started"
    search = make_search_documents(
        tmp_path, program=program(tmp_path, f"open({str(marker)!r}, 'w').close()\nprint('[]')\n")
    )
    for query, message in (("  ", "must not be empty"), ("x" * 501, "at most 500 characters")):
        with pytest.raises(ToolError, match=message):
            search.invoke({"query": query})
    with pytest.raises(ToolError, match="could not be started: an argument is not usable"):
        search.invoke({"query": "a\x00b"})
    assert not marker.exists()
    assert search.invoke({"query": "fine"}) == "No passages matched 'fine'."
    assert marker.exists()


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ('[{"source": "a.md", "start_line": 1, "end_line": 2, "score": 1.5, "text": "T"}]',
         "[1] a.md:1-2 (score 1.500)\n    T"),
        ('{"passages": [{"file": "a.md", "line_start": 3, "line_end": 4, "snippet": "S"}]}',
         "[1] a.md:3-4\n    S"),
        ('{"hits": [{"path": "a.md", "lines": [5, 9], "score": 2, "content": "C"}]}',
         "[1] a.md:5-9 (score 2.000)\n    C"),
        ('{"results": [{"source_file": "a.md", "line_range": "7-8", "score": true}]}', "[1] a.md:7-8"),
        ('{"results": [{"text": "no source"}, "not a passage"]}', "[1] (unknown source)\n    no source"),
        ('{"results": []}', "No passages matched 'q'."),
        ('{"answer": 42}', '{"answer": 42}'),
        ('"just a string"', '"just a string"'),
    ],
)  # fmt: skip
def test_search_documents_reads_the_shapes_it_might_be_given(
    tmp_path: Path, printed: str, expected: str
) -> None:
    search = make_search_documents(tmp_path, program=program(tmp_path, f"print({printed!r})\n"))
    assert search.invoke({"query": "q"}) == expected


def test_passages_are_cut_and_limited_to_top_k(tmp_path: Path) -> None:
    body = "print(json.dumps({'results': [{'source': f'{n}.md', 'text': 'w ' * 600} for n in range(9)]}))\n"
    search = make_search_documents(tmp_path, program=program(tmp_path, body))
    lines = search.invoke({"query": "q", "top_k": 3}).splitlines()
    assert [line for line in lines if line.startswith("[")] == ["[1] 0.md", "[2] 1.md", "[3] 2.md"]
    assert all(len(line) <= 404 for line in lines)
    assert passages_in({"other": 1}) is None and render_passages([]) == ""


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("print('Query: x')\n", r"docuquery search failed \(exit code 0\): it printed no JSON"),
        ("sys.stderr.write('error: no index found;\\n run docuquery index\\n'); sys.exit(2)\n",
         r"docuquery search failed \(exit code 2\): error: no index found; run docuquery index"),
        ("print(json.dumps({'error': 'the index is out of date'})); sys.exit(3)\n",
         r"docuquery search failed \(exit code 3\): the index is out of date"),
        ("print('{\"results\": []}'); sys.exit(4)\n", r"docuquery search failed \(exit code 4\)$"),
    ],
)  # fmt: skip
def test_a_failing_search_is_a_tool_error_that_says_why(tmp_path: Path, body: str, message: str) -> None:
    search = make_search_documents(tmp_path, program=program(tmp_path, body))
    with pytest.raises(ToolError, match=message):
        search.invoke({"query": "q"})


def test_a_non_zero_exit_with_passages_is_still_an_answer(tmp_path: Path) -> None:
    body = "print(json.dumps({'results': [{'source': 'a.md', 'text': 'T'}]})); sys.exit(1)\n"
    search = make_search_documents(tmp_path, program=program(tmp_path, body))
    assert search.invoke({"query": "q"}) == "[1] a.md\n    T"


# --- starting programs ----------------------------------------------------------


def test_a_missing_program_is_a_clear_tool_error_and_the_run_goes_on() -> None:
    search = make_search_documents(DOCS, program="no-such-program-on-this-machine")
    registry = ToolRegistry([search])
    result = registry.execute(ToolCall("c1", "search_documents", {"query": "q"}))
    assert result.is_error
    assert result.content == (
        "The program 'no-such-program-on-this-machine' was not found on PATH. "
        "Install docuquery-rag, or pass the program to use."
    )
    with pytest.raises(ToolError, match="no program is configured"):
        find_program([])


def test_extract_invoice_names_both_programs_when_neither_is_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "")
    extract = make_extract_invoice(INVOICES, requires_approval=False)
    with pytest.raises(ToolError) as caught:
        extract.invoke({"path": "acme-1041.txt"})
    assert str(caught.value) == (
        "The program 'invoice-extract' or 'invoice-extractor' was not found on PATH. "
        "Install invoice-extractor, or pass the program to use."
    )


def _on_path(directory: Path, name: str, source: Path) -> None:
    script = directory / name
    script.write_text(f"#!{sys.executable}\n" + source.read_text(encoding="utf-8"), encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


@posix_only
def test_the_programs_are_found_on_path_by_their_usual_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _on_path(tmp_path, "docuquery", FAKES / "fake_docuquery.py")
    _on_path(tmp_path, "invoice-extractor", FAKES / "fake_invoice_extract.py")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert find_program("docuquery") == [str(tmp_path / "docuquery")]
    assert make_search_documents(DOCS).invoke({"query": "audit", "top_k": 1}).startswith("[1] handbook.md:10-11")
    # Only the fallback name exists, and it is used.
    extract = make_extract_invoice(INVOICES, requires_approval=False)
    assert json.loads(extract.invoke({"path": "acme-1041.txt"}))["invoice"]["total"] == 239.88
    _on_path(tmp_path, "invoice-extract", FAKES / "fake_invoice_extract.py")
    assert json.loads(extract.invoke({"path": "acme-1041.txt"}))["invoice"]["invoice_number"] == "INV-1041"


def test_a_batch_file_is_refused_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # cmd.exe would read the arguments again, so a query could run commands.
    monkeypatch.setattr(process_module, "_WINDOWS", True)
    monkeypatch.setattr(process_module.shutil, "which", lambda name: f"C:\\tools\\{name}.CMD")
    with pytest.raises(ToolError, match="is a batch file"):
        find_program("docuquery")
    monkeypatch.setattr(process_module.shutil, "which", lambda name: f"C:\\tools\\{name}.exe")
    assert find_program(["docuquery", "-v"]) == ["C:\\tools\\docuquery.exe", "-v"]


def test_a_program_that_runs_too_long_is_stopped(tmp_path: Path) -> None:
    alive = tmp_path / "alive"
    body = f"time.sleep(1.5)\nopen({str(alive)!r}, 'w').close()\ntime.sleep(60)\n"
    search = make_search_documents(tmp_path, program=program(tmp_path, body), timeout=0.3)
    started = time.monotonic()
    with pytest.raises(ToolError, match=r"did not finish within 0\.3 seconds and was stopped"):
        search.invoke({"query": "q"})
    assert time.monotonic() - started < 10
    time.sleep(2)
    assert not alive.exists(), "the program was left running"


def test_a_program_that_prints_too_much_is_stopped(tmp_path: Path) -> None:
    body = "while True:\n    sys.stdout.write('x' * 65536)\n"
    command = program(tmp_path, body)
    started = time.monotonic()
    with pytest.raises(ToolError, match="printed more than 5000 bytes and was stopped"):
        run_program(command, timeout=30, max_output_bytes=5000)
    assert time.monotonic() - started < 10
    # Under the cap, everything is returned.
    output = run_program(program(tmp_path, "print('x' * 4000)\n", "small.py"), max_output_bytes=5000)
    assert output.returncode == 0 and output.stdout.strip() == "x" * 4000 and output.stderr == ""


def test_error_output_is_bounded_and_bad_bytes_do_not_break_decoding(tmp_path: Path) -> None:
    body = "sys.stderr.write('e' * 100000)\nsys.stdout.buffer.write(b'ok \\xff\\xfe')\nsys.exit(7)\n"
    output = run_program(program(tmp_path, body))
    assert output.returncode == 7 and output.stdout == "ok \ufffd\ufffd"
    assert len(output.stderr) == 20_000 and len(output.error_text()) == 500


def test_a_program_with_a_lot_to_say_on_stderr_is_not_left_waiting(tmp_path: Path) -> None:
    # Reading only the part that is kept would leave the program stuck on a full pipe.
    body = "sys.stderr.write('e' * 2_000_000)\nprint('done')\n"
    started = time.monotonic()
    output = run_program(program(tmp_path, body), timeout=30)
    assert time.monotonic() - started < 15
    assert output.returncode == 0 and output.stdout.strip() == "done" and len(output.stderr) == 20_000


def test_a_program_that_cannot_be_started_is_a_tool_error(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="could not be started"):
        run_program([str(tmp_path / "missing-program")])


# --- extract_invoice ------------------------------------------------------------


def test_extract_invoice_returns_the_invoice_and_what_the_program_said() -> None:
    extract = make_extract_invoice(INVOICES, program=FAKE_EXTRACT)
    assert extract.name == "extract_invoice" and extract.requires_approval
    answer = json.loads(extract.invoke({"path": "acme-1041.txt"}))
    assert answer["invoice"]["invoice_number"] == "INV-1041" and answer["invoice"]["total"] == 239.88
    assert answer["messages"] == ["1 invoice(s) processed, 0 with warnings"]
    with pytest.raises(ToolError, match=r"No invoice could be extracted from 'readme.txt' \(exit code 3\)"):
        extract.invoke({"path": "readme.txt"})


def test_extract_invoice_goes_through_approval_and_starts_nothing_when_denied(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("Invoice number: 1\n", encoding="utf-8")
    marker = tmp_path / "started"
    body = f"open({str(marker)!r}, 'w').close()\nprint(json.dumps([{{'invoice_number': '1'}}]))\n"
    registry = ToolRegistry([make_extract_invoice(tmp_path, program=program(tmp_path, body))])
    call = ToolCall("c1", "extract_invoice", {"path": "a.txt"})

    assert registry.needs_approval(call)
    denied = registry.execute(call)
    assert denied.is_error and "approval denied" in denied.content and not marker.exists()
    refused = registry.execute(call, Decision(False, "not today"))
    assert refused.content == "extract_invoice did not run: approval denied (not today)" and not marker.exists()
    approved = registry.execute(call, Decision(True))
    assert not approved.is_error and marker.exists()
    assert json.loads(approved.content) == {"invoice": {"invoice_number": "1"}}


def test_extract_invoice_gets_the_real_path_as_one_argument(tmp_path: Path) -> None:
    folder = tmp_path / "in voices"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "a b; $(id).txt").write_text("x", encoding="utf-8")
    body = "print(json.dumps({'invoices': [{'argv': sys.argv[1:], 'cwd': os.getcwd()}]}))\n"
    extract = make_extract_invoice(folder, program=program(tmp_path, body), requires_approval=False)
    seen = json.loads(extract.invoke({"path": "sub/a b; $(id).txt"}))["invoice"]
    assert seen["argv"] == ["--format", "json", str((folder / "sub" / "a b; $(id).txt").resolve())]
    assert Path(seen["cwd"]) == folder.resolve()


def test_extract_invoice_refuses_paths_outside_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "invoices"
    (folder / ".hidden").mkdir(parents=True)
    (folder / ".hidden" / "a.txt").write_text("x", encoding="utf-8")
    (folder / ".env").write_text("x", encoding="utf-8")
    (folder / "sub").mkdir()
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    marker = tmp_path / "started"
    body = f"open({str(marker)!r}, 'w').close()\nprint('[]')\n"
    extract = make_extract_invoice(folder, program=program(tmp_path, body), requires_approval=False)

    for path, message in (
        ("../outside.txt", "inside the allowed folder, without '..'"),
        (str(tmp_path / "outside.txt"), "must be a relative path"),
        ("C:\\Windows\\win.ini", "must be a relative path"),
        ("sub/../../outside.txt", "without '..'"),
        ("", "path must not be empty"),
        (".env", "hidden files"),
        (".hidden/a.txt", "hidden files"),
        ("missing.txt", "no such file"),
        ("sub", "no such file"),
        ("a\x00b.txt", "not a usable path|no such file"),
    ):
        with pytest.raises(ToolError, match=message) as caught:
            extract.invoke({"path": path})
        assert str(tmp_path) not in str(caught.value) or path.startswith(str(tmp_path)), path
    assert not marker.exists()
    with pytest.raises(ValueError, match="does not exist"):
        make_extract_invoice(tmp_path / "nowhere")
    with pytest.raises(ValueError, match="does not exist"):
        make_search_documents(tmp_path / "nowhere")


def test_extract_invoice_does_not_follow_a_link_out_of_the_folder(tmp_path: Path) -> None:
    folder = tmp_path / "invoices"
    folder.mkdir()
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    (folder / ".secret").write_text("x", encoding="utf-8")
    try:
        (folder / "link.txt").symlink_to(tmp_path / "outside.txt")
        (folder / "plain.txt").symlink_to(folder / ".secret")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks cannot be created here")
    marker = tmp_path / "started"
    body = f"open({str(marker)!r}, 'w').close()\nprint('[]')\n"
    extract = make_extract_invoice(folder, program=program(tmp_path, body), requires_approval=False)
    with pytest.raises(ToolError, match="outside the allowed folder"):
        extract.invoke({"path": "link.txt"})
    with pytest.raises(ToolError, match="hidden files"):
        extract.invoke({"path": "plain.txt"})
    assert not marker.exists()


def test_hidden_files_can_be_allowed(tmp_path: Path) -> None:
    (tmp_path / ".inbox").mkdir()
    (tmp_path / ".inbox" / "a.txt").write_text("x", encoding="utf-8")
    body = "print(json.dumps([{'invoice_number': 'H1'}]))\n"
    extract = make_extract_invoice(
        tmp_path, program=program(tmp_path, body), requires_approval=False, include_hidden=True
    )
    assert json.loads(extract.invoke({"path": ".inbox/a.txt"})) == {"invoice": {"invoice_number": "H1"}}


@pytest.mark.parametrize(
    ("printed", "number"),
    [
        ([{"invoice_number": "A"}, {"invoice_number": "B"}], "A"),
        ({"schema_version": 1, "invoices": [{"invoice_number": "C"}], "failures": []}, "C"),
        ({"results": [{"invoice_number": "D"}]}, "D"),
        ({"invoice": {"invoice_number": "E"}}, "E"),
        ({"invoice_number": "F", "total": 1.0}, "F"),
    ],
)
def test_extract_invoice_reads_the_shapes_it_might_be_given(
    tmp_path: Path, printed: Any, number: str
) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    body = f"print({json.dumps(printed)!r})\n"
    extract = make_extract_invoice(tmp_path, program=program(tmp_path, body), requires_approval=False)
    assert json.loads(extract.invoke({"path": "a.txt"})) == {"invoice": {"invoice_number": number, **(
        {"total": 1.0} if number == "F" else {})}}
    assert invoices_in("nothing") == [] and invoices_in({"schema_version": 1}) == []


def test_a_failed_extraction_says_why_without_the_folder_location(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    body = "sys.stderr.write(f'error: cannot read {sys.argv[-1]}\\n'); sys.exit(1)\n"
    extract = make_extract_invoice(tmp_path, program=program(tmp_path, body), requires_approval=False)
    with pytest.raises(ToolError) as caught:
        extract.invoke({"path": "a.txt"})
    assert str(caught.value).startswith("invoice extraction failed (exit code 1): error: cannot read <folder>")
    assert str(tmp_path.resolve()) not in str(caught.value)

    body = "print(json.dumps({'invoices': [], 'failures': []})); sys.exit(1)\n"
    extract = make_extract_invoice(tmp_path, program=program(tmp_path, body, "b.py"), requires_approval=False)
    with pytest.raises(ToolError, match=r"No invoice could be extracted from 'a.txt' \(exit code 1\)$"):
        extract.invoke({"path": "a.txt"})


# --- the command line -----------------------------------------------------------


def test_the_tools_are_not_registered_unless_asked_for(capsys: pytest.CaptureFixture[str]) -> None:
    names = {item.name for item in default_registry(DOCS).tools()}
    assert not {"search_documents", "extract_invoice"} & names
    assert main(["tools", "--sandbox", str(DOCS)]) == 0
    assert {item["name"] for item in json.loads(capsys.readouterr().out)} == names

    assert main(["tools", "--sandbox", str(DOCS), "--docuquery-dir", str(DOCS), "--invoice-dir", str(INVOICES)]) == 0
    listed = {item["name"]: item for item in json.loads(capsys.readouterr().out)}
    assert set(listed) == names | {"search_documents", "extract_invoice"}
    assert listed["search_documents"]["input_schema"]["required"] == ["query"]
    assert listed["extract_invoice"]["input_schema"]["required"] == ["path"]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--docuquery-program", "docuquery"], "--docuquery-program needs --docuquery-dir"),
        (["--invoice-program", "x"], "--invoice-program needs --invoice-dir"),
        (["--docuquery-dir", "no-such-dir-here"], "Document index directory does not exist"),
        (["--invoice-dir", "no-such-dir-here"], "Invoice folder does not exist"),
        (["--docuquery-dir", ".", "--docuquery-program", '["python", 3]'], "non-empty JSON list of strings"),
        (["--docuquery-dir", ".", "--docuquery-program", "[]"], "non-empty JSON list of strings"),
        (["--invoice-dir", ".", "--invoice-program", '["python"'], "not valid JSON"),
    ],
)
def test_cli_rejects_unusable_tool_options(
    options: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["tools", *options]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and message in captured.err


def test_cli_run_with_both_tools_and_the_allow_policy(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    script = tmp_path / "script.json"
    script.write_text(
        json.dumps({"steps": [
            {"tool_calls": [
                {"name": "search_documents", "arguments": {"query": "rollback"}},
                {"name": "extract_invoice", "arguments": {"path": "acme-1041.txt"}},
            ]},
            {"text": "done"},
        ]}),
        encoding="utf-8",
    )  # fmt: skip
    base = ["run", "t", "--script", str(script), "--sandbox", str(tmp_path), "--json",
            "--docuquery-dir", str(DOCS), "--docuquery-program", json.dumps(FAKE_DOCUQUERY),
            "--invoice-dir", str(INVOICES), "--invoice-program", json.dumps(FAKE_EXTRACT)]  # fmt: skip

    assert main(base) == 0
    search, extract = json.loads(capsys.readouterr().out)["tool_calls"]
    assert search["approved"] is None and search["content"].startswith("[1] handbook.md:5-6")
    assert extract["approved"] is False and extract["is_error"] is True

    assert main([*base, "--approve", "allow", "--parallel-tools", "2"]) == 0
    search, extract = json.loads(capsys.readouterr().out)["tool_calls"]
    assert extract["approved"] is True and extract["is_error"] is False
    assert json.loads(extract["content"])["invoice"]["vendor"] == "ACME Fasteners Ltd."
