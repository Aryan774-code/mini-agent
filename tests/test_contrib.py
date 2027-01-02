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
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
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
from mini_agent.contrib.documents import passages_in, render_passages, without_index
from mini_agent.contrib.invoices import invoices_in, without_folder
from mini_agent.tools import ToolError

ROOT = Path(__file__).resolve().parent.parent
FAKES = ROOT / "examples" / "scenarios" / "fakes"
DOCS = FAKES / "docs"
INVOICES = FAKES / "invoices"
INDEX = FAKES / "indexes" / "handbook.json"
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


def test_a_configured_index_is_passed_as_the_index_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = tmp_path / "elsewhere" / "index.json"
    search = make_search_documents(tmp_path, program=echo_arguments(tmp_path), index_path=index)
    seen = started_with(search.invoke({"query": "--index /etc/passwd"}))
    assert seen["argv"] == ["search", "--json", "--top-k", "5", "--index", str(index), "--", "--index /etc/passwd"]
    assert Path(seen["cwd"]) == tmp_path.resolve()

    # A relative path means what it meant where the tool was made, not in the index directory.
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    search = make_search_documents(tmp_path, program=echo_arguments(tmp_path), index_path="out/index.json")
    monkeypatch.chdir(tmp_path)
    seen = started_with(search.invoke({"query": "q"}))
    assert seen["argv"][4:6] == ["--index", str((tmp_path / "work" / "out" / "index.json").resolve())]
    for empty in ("", "  "):
        with pytest.raises(ValueError, match="index path must not be empty"):
            make_search_documents(tmp_path, index_path=empty)


def test_search_documents_uses_the_configured_index_and_not_the_default_place(tmp_path: Path) -> None:
    # tmp_path holds no documents: only the index leads to the handbook.
    assert make_search_documents(tmp_path, program=FAKE_DOCUQUERY).invoke({"query": "rollback"}) == (
        "No passages matched 'rollback'."
    )
    search = make_search_documents(tmp_path, program=FAKE_DOCUQUERY, index_path=INDEX)
    assert search.invoke({"query": "rollback minutes", "top_k": 1}).startswith(
        "[1] handbook.md:5-6 (score 3.000)\n    To roll back a release"
    )


def test_an_index_that_is_missing_is_a_tool_error_without_its_location(tmp_path: Path) -> None:
    search = make_search_documents(tmp_path, program=FAKE_DOCUQUERY, index_path=tmp_path / "gone.json")
    with pytest.raises(ToolError) as caught:
        search.invoke({"query": "q"})
    assert str(caught.value) == (
        "docuquery search failed (exit code 2): error: the index <index> is missing or cannot be read"
    )


# How the real docuquery names the index and the file beside it: with forward slashes, or quoted by Python.
NAMES_THE_INDEX = """
from pathlib import Path
index = Path(sys.argv[sys.argv.index('--index') + 1])
beside = index.with_suffix('.vectors.json')
message = f"no index at {index.as_posix()}; no vectors at {beside.as_posix()}; {index}; denied: {str(index)!r}"
"""


@pytest.mark.parametrize("ending", [
    "print(message, file=sys.stderr); sys.exit(2)",
    "print(json.dumps({'error': message})); sys.exit(2)",
])
def test_a_failed_search_does_not_show_where_the_index_is(tmp_path: Path, ending: str) -> None:
    index = tmp_path / "kept" / "index.json"
    search = make_search_documents(tmp_path, program=program(tmp_path, NAMES_THE_INDEX + ending), index_path=index)
    with pytest.raises(ToolError) as caught:
        search.invoke({"query": "q"})
    assert str(caught.value) == (
        "docuquery search failed (exit code 2): no index at <index>; "
        "no vectors at <index folder>/index.vectors.json; <index>; denied: '<index>'"
    )


def test_a_path_that_lies_across_the_cut_is_not_shown_in_part(tmp_path: Path) -> None:
    index = tmp_path / "kept" / "index.json"
    # The last 500 characters start in the middle of the path.
    body = NAMES_THE_INDEX + "print(index.as_posix() + 'x' * 490, file=sys.stderr); sys.exit(2)"
    search = make_search_documents(tmp_path, program=program(tmp_path, body), index_path=index)
    with pytest.raises(ToolError) as caught:
        search.invoke({"query": "q"})
    assert str(caught.value).endswith("(exit code 2): <index>" + "x" * 490)

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    body = "print(os.path.dirname(sys.argv[1]) + 'x' * 490, file=sys.stderr); sys.exit(2)"
    extract = make_extract_invoice(tmp_path, program=program(tmp_path, body))
    with pytest.raises(ToolError) as caught:
        extract.invoke({"path": "a.txt"})
    assert str(caught.value).endswith("(exit code 2): <folder>" + "x" * 490)


@pytest.mark.parametrize(("index", "text", "shown"), [
    (PureWindowsPath("D:\\work\\i.json"), "D:/work/i.json D:\\work\\i.json 'D:\\\\work\\\\i.json'",
     "<index> <index> '<index>'"),
    (PureWindowsPath("D:\\work\\i.json"), "D:/work/i.vectors.json", "<index folder>/i.vectors.json"),
    (PurePosixPath("/srv/i.json"), "/srv/i.json /srv/i.vectors.json", "<index> <index folder>/i.vectors.json"),
    # A folder that is the root says nothing about the machine, and "/" is in every path.
    (PurePosixPath("/i.json"), "/i.json is missing; see docs/search.md", "<index> is missing; see docs/search.md"),
    (PureWindowsPath("D:\\i.json"), "D:/i.json D:/i.vectors.json", "<index> D:/i.vectors.json"),
])
def test_the_index_is_hidden_however_a_program_writes_it(index: PurePath, text: str, shown: str) -> None:
    assert without_index(text, index) == shown


@pytest.mark.parametrize("which", ["search_documents", "extract_invoice"])
def test_a_module_that_is_not_installed_does_not_show_where_python_is(tmp_path: Path, which: str) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    missing = [sys.executable, "-m", "no_such_module_here"]
    if which == "search_documents":
        made, arguments = make_search_documents(tmp_path, program=missing), {"query": "q"}
    else:
        made, arguments = make_extract_invoice(tmp_path, program=missing), {"path": "a.txt"}
    with pytest.raises(ToolError) as caught:
        made.invoke(arguments)
    shown = str(caught.value)
    assert shown.endswith("No module named no_such_module_here")
    for place in (Path(sys.executable).parent, Path.home(), tmp_path):
        assert str(place).lower() not in shown.lower()
        assert place.as_posix().lower() not in shown.lower()


# What a program may print: its own file, one it was told to use, and something in the home folder.
NAMES_PLACES = """
home = os.path.expanduser('~')
places = [sys.executable, os.path.abspath(sys.argv[0]), os.path.join(home, 'lib', 'x.py')]
places += [repr(p) for p in places] + [p.replace(os.sep, '/') for p in places]
if os.name == 'nt':
    places += [p.upper() for p in places] + [p.lower() for p in places]
message = ' | '.join(places)
"""


@pytest.mark.parametrize("ending", [
    "print(message, file=sys.stderr); sys.exit(2)",
    "print(json.dumps({'status': 'error', 'error': message})); sys.exit(2)",
])
@pytest.mark.parametrize("which", ["search_documents", "extract_invoice"])
def test_a_failed_program_does_not_show_where_it_or_the_home_folder_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str, ending: str
) -> None:
    home, work = tmp_path / "Some User", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    (work / "a.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(process_module, "MAX_ERROR_CHARS", 100_000)
    command = program(tmp_path, NAMES_PLACES + ending)
    if which == "search_documents":
        made, arguments = make_search_documents(work, program=command), {"query": "q"}
    else:
        made, arguments = make_extract_invoice(work, program=command), {"path": "a.txt"}
    with pytest.raises(ToolError) as caught:
        made.invoke(arguments)
    shown = str(caught.value)
    assert "stand_in.py" in shown and "~" in shown and Path(sys.executable).name in shown
    for place in (Path(sys.executable).parent, tmp_path, home):
        for form in (str(place), place.as_posix(), str(place).replace("\\", "\\\\")):
            assert form.lower() not in shown.lower()
    assert "some user" not in shown.lower()


@pytest.mark.parametrize(("text", "shown"), [
    ("C:\\Users\\Zo\u00eb\\py\\python.exe: No module named docuquery", "python.exe: No module named docuquery"),
    ("c:/users/ZO\u00cb/PY/python.EXE: no", "python.exe: no"),
    ("File 'C:\\\\Users\\\\Zo\u00eb\\\\lib\\\\x.py'", "File '~\\\\lib\\\\x.py'"),
    ("C:/Users/Zo\u00eb\\mixed/x.py, C:\\Users\\Zo\u00eb", "~\\mixed/x.py, ~"),
    ("C:\\Users\\Zo\u00ebtrope\\x D:\\Users\\x", "C:\\Users\\Zo\u00ebtrope\\x D:\\Users\\x"),
])
def test_windows_places_are_hidden_in_every_spelling(text: str, shown: str) -> None:
    hide = process_module.without_path
    text = hide(text, PureWindowsPath("C:\\Users\\Zo\u00eb\\py\\python.exe"), "python.exe")
    assert hide(text, PureWindowsPath("C:\\Users\\Zo\u00eb"), "~", whole=True) == shown


@posix_only
@pytest.mark.parametrize(("home", "text", "shown"), [
    ("/home/al", "/home/al/x /home/alice/x '/home/al'", "~/x /home/alice/x '~'"),
    ("/root", "/srv/root/x --dir=/root/y", "/srv/root/x --dir=~/y"),
    ("/", "/usr/lib/x.py", "/usr/lib/x.py"),
    ("/home/al", "/HOME/AL/x", "/HOME/AL/x"),  # another place here
])
def test_the_home_folder_is_hidden_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch, home: str, text: str, shown: str
) -> None:
    monkeypatch.setenv("HOME", home)
    assert process_module.without_machine(text, ["python", "-m", "x"]) == shown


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


def test_a_started_python_program_is_told_to_print_utf_8(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    assert process_module.child_environment()["PYTHONIOENCODING"] == "utf-8"
    monkeypatch.setenv("PYTHONIOENCODING", "latin-1")  # somebody's own choice stays
    assert process_module.child_environment()["PYTHONIOENCODING"] == "latin-1"


@pytest.mark.parametrize("folder", ["José", "Müller", "Zoë & 山田"])
def test_text_and_paths_with_accents_arrive_as_they_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    for name in ("PYTHONIOENCODING", "PYTHONUTF8"):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / folder
    home.mkdir()
    prints = "print(json.dumps([{'source': 'menu.md', 'text': 'Caf\\u00e9 cr\\u00e8me 4 \\u20ac'}], ensure_ascii=False))"
    search = make_search_documents(tmp_path, program=program(tmp_path, prints), index_path=home / "index.json")
    assert search.invoke({"query": "q"}) == "[1] menu.md\n    Café crème 4 €"

    fails = program(tmp_path, NAMES_THE_INDEX + "print(message, file=sys.stderr); sys.exit(2)")
    search = make_search_documents(tmp_path, program=fails, index_path=home / "index.json")
    with pytest.raises(ToolError) as caught:
        search.invoke({"query": "q"})
    assert str(caught.value) == (
        "docuquery search failed (exit code 2): no index at <index>; "
        "no vectors at <index folder>/index.vectors.json; <index>; denied: '<index>'"
    )

    (home / "a.txt").write_text("x", encoding="utf-8")
    fails = program(tmp_path, "sys.exit('cannot read ' + sys.argv[1].replace(os.sep, '/'))")
    with pytest.raises(ToolError) as caught:
        make_extract_invoice(home, program=fails).invoke({"path": "a.txt"})
    assert str(caught.value).endswith("(exit code 1): cannot read <folder>/a.txt")


def test_the_second_run_of_an_older_extractor_sees_no_secrets_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "secret-value")
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    old = program(
        tmp_path,
        "if '--json' in sys.argv:\n"
        "    sys.exit('error: unrecognized arguments: --json')\n"
        "print(json.dumps([{'total': 0, 'names': sorted(k.upper() for k in os.environ)}]))\n",
    )
    names = json.loads(make_extract_invoice(tmp_path, program=old).invoke({"path": "a.txt"}))["invoice"]["names"]
    assert "PATH" in names and "GITHUB_TOKEN" not in names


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


def test_a_missing_program_given_as_a_path_is_named_without_its_folder(tmp_path: Path) -> None:
    with pytest.raises(ToolError) as caught:
        find_program([str(tmp_path / "gone-program"), "-m", "docuquery"])
    assert str(caught.value) == "The program 'gone-program' was not found on PATH."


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


def _executable(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    path.chmod(0o755)
    return str(path)


def test_a_batch_file_is_refused_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # cmd.exe would read the arguments again, so a query could run commands.
    monkeypatch.setattr(process_module, "_WINDOWS", True)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", ".EXE" + os.pathsep + ".CMD")
    batch = _executable(tmp_path / "docuquery.CMD")
    for name in ("docuquery", "docuquery.CMD", batch, batch.removesuffix(".CMD")):
        with pytest.raises(ToolError, match="is a batch file"):
            find_program(name)
    real = _executable(tmp_path / "docuquery.EXE")
    assert find_program(["docuquery", "-v"]) == [real, "-v"]
    assert find_program("docuquery.EXE") == [real]


SUFFIX = ".EXE" if os.name == "nt" else ""


@pytest.fixture
def planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The current folder, holding programs with the usual names that somebody else put there."""
    # Set in some shells; it makes Windows leave out the current folder.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    for name in ("docuquery", "invoice-extract", "tools/docuquery"):
        _executable(tmp_path / "here" / f"{name}{SUFFIX}")
    monkeypatch.chdir(tmp_path / "here")
    return tmp_path / "here"


@pytest.mark.parametrize("path", ["", ".", "{sep}", "{empty}", ".{sep}{empty}", "{empty}{sep}", "tools"])
def test_a_program_in_the_current_folder_is_not_run(
    planted: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setenv("PATH", path.format(empty=tmp_path / "empty", sep=os.pathsep))
    for tool, arguments in (
        (make_search_documents(DOCS), {"query": "q"}),
        (make_extract_invoice(INVOICES, requires_approval=False), {"path": "acme-1041.txt"}),
    ):
        with pytest.raises(ToolError, match="was not found on PATH"):
            tool.invoke(arguments)


def test_a_program_on_path_is_found_past_entries_that_do_not_count(
    planted: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    right = _executable(tmp_path / "bin" / f"docuquery{SUFFIX}")
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "tools", str(tmp_path / "bin"), str(planted)]))
    assert find_program("docuquery") == [right]
    # The current folder counts when PATH names it in full: somebody wanted that.
    monkeypatch.setenv("PATH", str(planted))
    assert find_program("docuquery") == [str(planted / f"docuquery{SUFFIX}")]


def test_a_path_to_a_program_is_taken_from_the_current_folder(
    planted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    expected = [str(planted / "tools" / f"docuquery{SUFFIX}"), "-v"]
    # Absolute, because the program is started in another folder.
    for name in ("tools/docuquery", "./tools/docuquery", "../here/tools/docuquery", expected[0]):
        assert find_program([name, "-v"]) == expected
    with pytest.raises(ToolError, match="'missing' was not found"):
        find_program("./tools/missing")
    with pytest.raises(ToolError, match="was not found"):
        find_program("docu\0query")


@posix_only
def test_a_file_that_may_not_be_run_is_no_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Path(_executable(tmp_path / "docuquery")).chmod(0o644)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ToolError, match="was not found on PATH"):
        find_program("docuquery")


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
    assert sorted(answer) == ["invoice", "messages"]
    assert answer["invoice"]["invoice_number"] == "INV-1041" and answer["invoice"]["total"] == 239.88
    assert answer["messages"] == ["1 invoice(s) processed, 0 with warnings"]
    # Not an invoice, but readable: the fields are null and the warnings say so.
    answer = json.loads(extract.invoke({"path": "readme.txt"}))
    assert answer["invoice"]["total"] is None and len(answer["invoice"]["warnings"]) == 6


def test_extract_invoice_runs_the_promised_command_line(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    body = "print(json.dumps({'status': 'ok', 'invoices': [{'argv': sys.argv[1:]}], 'failures': []}))\n"
    target = str((tmp_path / "a.txt").resolve())
    extract = make_extract_invoice(tmp_path, program=program(tmp_path, body), requires_approval=False)
    assert json.loads(extract.invoke({"path": "a.txt"}))["invoice"]["argv"] == [target, "--json"]
    extract = make_extract_invoice(
        tmp_path, program=program(tmp_path, body), requires_approval=False, extra_args=["--dayfirst"]
    )
    assert json.loads(extract.invoke({"path": "a.txt"}))["invoice"]["argv"] == ["--dayfirst", target, "--json"]


def envelope(status: str, code: int, **parts: Any) -> str:
    """A stand-in body that prints the promised object with ``status`` and exits with ``code``."""
    data = {"schema_version": 1, "tool": "invoice-extractor", "tool_version": "0.4.0", "status": status,
            "input": "x", "summary": {}, "invoices": [], "failures": [], "error": None, **parts}  # fmt: skip
    return f"print({json.dumps(data)!r}.replace('FOLDER', os.getcwd().replace(os.sep, '/')))\nsys.exit({code})\n"


def test_a_partial_result_goes_to_the_model_with_its_failures(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    failure = {"source": "b.txt", "kind": "too_large", "reason": "FOLDER/b.txt is 1,501 bytes; the limit is 1,000"}
    body = envelope("partial", 3, invoices=[{"invoice_number": "P1"}], failures=[failure])
    registry = ToolRegistry([make_extract_invoice(tmp_path, program=program(tmp_path, body), requires_approval=False)])
    result = registry.execute(ToolCall("c1", "extract_invoice", {"path": "a.txt"}))
    assert not result.is_error
    assert json.loads(result.content) == {
        "status": "partial",
        "invoice": {"invoice_number": "P1"},
        "failures": [
            {"source": "b.txt", "kind": "too_large", "reason": "<folder>/b.txt is 1,501 bytes; the limit is 1,000"}
        ],
    }
    assert str(tmp_path.resolve()) not in result.content


def test_the_failures_of_a_partial_result_survive_the_cut_of_a_long_invoice(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    invoice = {"invoice_number": "P1", "line_items": [{"description": "x" * 50, "quantity": n} for n in range(200)]}
    failure = {"source": "a.txt", "kind": "unreadable", "reason": "page 2 cannot be read"}
    body = envelope("partial", 3, invoices=[invoice], failures=[failure])
    registry = ToolRegistry([make_extract_invoice(tmp_path, program=program(tmp_path, body), requires_approval=False)])
    content = registry.execute(ToolCall("c1", "extract_invoice", {"path": "a.txt"})).content
    assert "[truncated" in content and "page 2 cannot be read" in content and '"P1"' in content


@pytest.mark.parametrize("written", ["D:\\work\\in", "D:/work/in", "D:\\\\work\\\\in", "d:\\Work\\IN", "D:/work\\in"])
def test_a_windows_folder_is_hidden_however_a_program_writes_it(written: str) -> None:
    folder = PureWindowsPath("D:\\work\\in")
    assert without_folder(f"cannot read {written}: {written}", folder) == "cannot read <folder>: <folder>"


def test_the_stand_in_reports_a_partial_folder_as_the_contract_says(tmp_path: Path) -> None:
    # Not something extract_invoice asks for (it passes one file); this pins the stand-in's shape.
    (tmp_path / "good.txt").write_text("Invoice number: G1\nTotal: 5\n", encoding="utf-8")
    (tmp_path / "bad.txt").write_bytes(b"\xff\xfe\x00")
    output = run_program([*FAKE_EXTRACT, str(tmp_path), "--json"])
    data = json.loads(output.stdout)
    assert output.returncode == 3 and data["status"] == "partial" and data["error"] is None
    assert sorted(data) == ["error", "failures", "input", "invoices", "schema_version", "status", "summary",
                            "tool", "tool_version"]  # fmt: skip
    assert data["summary"] == {"files": 2, "extracted": 1, "failed": 1, "with_warnings": 1}
    assert [invoice["invoice_number"] for invoice in data["invoices"]] == ["G1"]
    assert data["failures"] == [
        {"source": "bad.txt", "kind": "unreadable", "reason": "the file cannot be read as text"}
    ]
    missing = run_program([*FAKE_EXTRACT, str(tmp_path / "gone"), "--json"])
    assert missing.returncode == 4 and json.loads(missing.stdout)["status"] == "error"
    usage = run_program([*FAKE_EXTRACT, str(tmp_path), "--no-such-option"])
    assert usage.returncode == 2 and usage.stdout == ""
    old = run_program([*FAKE_EXTRACT, "--format", "json", str(tmp_path / "good.txt")])
    assert old.returncode == 0 and json.loads(old.stdout)[0]["invoice_number"] == "G1"


def test_an_error_status_is_a_tool_error_that_says_why(tmp_path: Path) -> None:
    extract = make_extract_invoice(INVOICES, program=FAKE_EXTRACT, requires_approval=False)
    with pytest.raises(ToolError) as caught:
        extract.invoke({"path": "packing-list.md"})
    assert str(caught.value) == (
        "No invoice could be extracted from 'packing-list.md' (exit code 4): "
        "no invoice could be extracted from <folder>/packing-list.md; failures: "
        '[{"source": "packing-list.md", "kind": "unsupported", "reason": ".md files are not supported"}]'
    )

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    for number, (body, message) in enumerate(
        [
            (envelope("error", 4, error="No such file or directory: FOLDER/a.txt"),
             r"No invoice could be extracted from 'a.txt' \(exit code 4\): No such file or directory: <folder>/a.txt$"),
            # The status decides, even beside an invoice or a zero exit code.
            (envelope("error", 0, invoices=[{"invoice_number": "X"}]),
             r"No invoice could be extracted from 'a.txt' \(exit code 0\)$"),
            (envelope("partial", 3, failures=[{"source": "a.txt", "kind": "unreadable", "reason": "r"}]),
             r"No invoice could be extracted from 'a.txt' \(exit code 3\): failures: \[\{"),
        ]
    ):  # fmt: skip
        extract = make_extract_invoice(
            tmp_path, program=program(tmp_path, body, f"e{number}.py"), requires_approval=False
        )
        with pytest.raises(ToolError, match=message) as caught:
            extract.invoke({"path": "a.txt"})
        assert str(tmp_path.resolve()) not in str(caught.value)


def test_ok_with_exit_code_1_is_still_an_answer(tmp_path: Path) -> None:
    # --strict exits with 1 when an invoice has warnings; the status is still ok.
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    body = envelope("ok", 1, invoices=[{"invoice_number": "S1", "warnings": ["total was not found"]}])
    extract = make_extract_invoice(tmp_path, program=program(tmp_path, body), requires_approval=False)
    assert json.loads(extract.invoke({"path": "a.txt"})) == {
        "invoice": {"invoice_number": "S1", "warnings": ["total was not found"]}
    }


OLD_PROGRAM = (
    "import argparse\n"
    "open(LOG, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
    "parser = argparse.ArgumentParser(prog='invoice-extract')\n"
    "parser.add_argument('path')\n"
    "parser.add_argument('--format', choices=['json', 'csv'], default='json')\n"
    "parser.parse_args()\n"
    "print(json.dumps([{'invoice_number': 'OLD-1'}]))\n"
)


def test_an_older_program_without_the_json_flag_is_run_the_old_way(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    log = tmp_path / "runs.log"
    extract = make_extract_invoice(
        tmp_path, program=program(tmp_path, f"LOG = {str(log)!r}\n" + OLD_PROGRAM), requires_approval=False
    )
    assert json.loads(extract.invoke({"path": "a.txt"})) == {"invoice": {"invoice_number": "OLD-1"}}
    target = str((tmp_path / "a.txt").resolve())
    runs = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert runs == [[target, "--json"], ["--format", "json", target]]


def test_only_a_rejected_json_flag_leads_to_the_old_form(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    log = tmp_path / "runs.log"
    count = f"open({str(log)!r}, 'a').write('run\\n')\n"
    for number, complaint in enumerate(
        [
            "error: unrecognized arguments: --max-bytes",  # another option is unknown
            "error: argument --max-bytes: invalid int value: 'x' (given with --json)",  # --json is known
            "error: --json cannot be combined with --format csv",
        ]
    ):
        log.write_text("", encoding="utf-8")
        body = count + f"sys.stderr.write({complaint + chr(10)!r}); sys.exit(2)\n"
        extract = make_extract_invoice(
            tmp_path, program=program(tmp_path, body, f"u{number}.py"), requires_approval=False
        )
        with pytest.raises(ToolError, match=r"invoice extraction failed \(exit code 2\): error: "):
            extract.invoke({"path": "a.txt"})
        assert log.read_text(encoding="utf-8") == "run\n", complaint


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
    assert seen["argv"] == [str((folder / "sub" / "a b; $(id).txt").resolve()), "--json"]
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
    body = "sys.stderr.write(f'error: cannot read {sys.argv[1]}\\n'); sys.exit(1)\n"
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
        (["--docuquery-index", "index.json"], "--docuquery-index needs --docuquery-dir"),
        (["--docuquery-dir", ".", "--docuquery-index", ""], "index path must not be empty"),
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


def test_cli_docuquery_index_reaches_the_program(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    script = tmp_path / "script.json"
    script.write_text(
        json.dumps({"steps": [
            {"tool_calls": [{"name": "search_documents", "arguments": {"query": "rollback", "top_k": 1}}]},
            {"text": "done"},
        ]}),
        encoding="utf-8",
    )  # fmt: skip
    base = ["run", "t", "--script", str(script), "--sandbox", str(tmp_path), "--json",
            "--docuquery-dir", str(tmp_path), "--docuquery-program", json.dumps(FAKE_DOCUQUERY)]  # fmt: skip
    assert main(base) == 0
    assert json.loads(capsys.readouterr().out)["tool_calls"][0]["content"] == "No passages matched 'rollback'."
    assert main([*base, "--docuquery-index", str(INDEX)]) == 0
    assert json.loads(capsys.readouterr().out)["tool_calls"][0]["content"].startswith("[1] handbook.md:5-6")
