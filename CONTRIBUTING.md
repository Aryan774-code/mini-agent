# Contributing

Thank you for looking. This is a small project meant to be read, so changes that keep it
small and plain are the most welcome.

## Set-up

Python 3.11 or newer.

```bash
git clone https://github.com/Aryan774-code/mini-agent.git
cd mini-agent
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

Nothing needs a network or an API key after that.

## The checks

Run all of these before you push. GitHub Actions runs the same ones on Python 3.11 to
3.14 on Linux and on Python 3.13 on Windows.

```bash
ruff check .
mypy src
python -m pytest --cov --cov-fail-under=94
python examples/scenarios/run_scenarios.py
python -m build && twine check dist/*
```

The type-check job in CI also installs the `anthropic` extra, so that the adapter is
checked against the real SDK types: `pip install -e ".[dev,anthropic]"` does the same
locally. With the extra installed, `tests/test_base_url.py` also points the real SDK at
a stub server on `127.0.0.1`; without it those tests are skipped. CI runs them in a job
of their own (`sdk`). The suite passes either way.

## Rules

- **Every fix needs a test, and the test must fail first.** Write the test, run it
  against the unfixed code, see it fail for the right reason, then fix. A fix without
  such a test is not accepted.
- **No new runtime dependencies.** The core has none, and that is the point of the
  project. Development tools go in the `dev` extra.
- **Tests stay offline.** No test may leave the machine or need a key. The Anthropic
  adapter is tested with a stub client and with a stub server on `127.0.0.1`; the tools
  that run other programs are tested with stand-ins written in Python.
- **Keep the documents true.** A change users can see needs a line in `CHANGELOG.md`
  and, where it applies, in `README.md` or `docs/`. Examples in those files are run as
  tests, and `docs/reference.md` is checked against the command line: a new option
  without an entry there fails the suite.
- **Think about Windows.** Pass `encoding=` to every `open`, do not assume `/` or `\n`,
  and close files you open.
- **Property-based tests** live in `tests/test_properties.py`. They run with a fixed,
  repeatable set of examples. To search for new failures with random ones:
  `HYPOTHESIS_PROFILE=explore python -m pytest tests/test_properties.py`. A failure
  found that way becomes an ordinary test with the failing input written out.
- **New scenarios** go in `examples/scenarios/` as one JSON file each; the format is in
  [docs/reference.md](docs/reference.md#scenario-files). Write the `expect` block from
  what should happen, then run it.

## Scope

These are deliberately out of scope: streaming model output, and operating-system-level
sandboxing. Please open an issue before starting anything large.

## Releases

Maintainer only. Set `__version__` in `src/mini_agent/__init__.py`, close the changelog
section with the date, and push a tag `vX.Y.Z` that matches. The release workflow runs
the whole test workflow on the tag, stops if anything fails, checks the tag against the
version, builds the wheel and source archive, and publishes them on
the GitHub Releases page with that changelog section as the notes. Nothing is uploaded
to PyPI. If that release was already published by hand, the workflow leaves it as it is
and only adds the files it lacks.
