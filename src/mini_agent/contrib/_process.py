"""Starting another program safely: argument lists, a timeout and an output cap."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path, PurePath, PureWindowsPath

from ..tools import ToolError

#: The only variables a started program gets unless the caller names more: what
#: an operating system or a Python interpreter needs to start a program and find
#: its files. It is a list of what may pass, not of what may not, because the
#: names of other people's secrets cannot be listed. Proxy settings are left out
#: on purpose: their address may hold a password.
PASSED_VARIABLES = frozenset(
    {
        # finding and starting programs
        "PATH", "PATHEXT", "COMSPEC", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "OS",
        "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
        # folders
        "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
        "TEMP", "TMP", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
        # language and time
        "LANG", "LANGUAGE", "TZ",
        # Python
        "PYTHONPATH", "PYTHONHOME", "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE",
        "PYTHONNOUSERSITE", "VIRTUAL_ENV",
    }
)  # fmt: skip
_PASSED_PREFIX = "LC_"
#: How much of a failed program's error output is shown to the model.
MAX_ERROR_CHARS = 500
_WINDOWS = os.name == "nt"
_BATCH_SUFFIXES = (".bat", ".cmd")
#: What Windows starts when ``PATHEXT`` is not set.
_USUAL_PATHEXT = ".COM;.EXE;.BAT;.CMD"


@dataclass(frozen=True)
class ProgramOutput:
    """What a finished program printed, decoded as UTF-8."""

    returncode: int
    stdout: str
    stderr: str

    def error_text(self, scrub: Callable[[str], str] | None = None) -> str:
        """The end of the error output on one line, for an error message.

        ``scrub`` is applied before the text is cut: half a path would not be
        recognised any more.
        """
        text = self.stderr if scrub is None else scrub(self.stderr)
        return " ".join(text.split())[-MAX_ERROR_CHARS:]


def without_path(text: str, path: PurePath, name: str, *, whole: bool = False) -> str:
    """``text`` with the location ``path`` replaced by ``name``.

    On Windows a program may print the same path with backslashes, with
    doubled backslashes (a quoted path) or, like docuquery and
    invoice-extractor, with forward slashes, and in upper or lower case.
    With ``whole``, a longer name that only starts or ends like ``path`` is left alone.
    """
    native = str(path)
    if isinstance(path, PureWindowsPath):
        pattern = r"[\\/]+".join(re.escape(part) for part in native.split("\\"))
        flags = re.IGNORECASE
    else:
        pattern = "|".join(re.escape(form) for form in (native.replace("\\", "\\\\"), native))
        flags = re.NOFLAG
    if whole:
        pattern = rf"(?<![\w.-])(?:{pattern})(?![\w-])"
    return re.sub(pattern, lambda _: name, text, flags=flags)


def without_machine(text: str, command: Sequence[str]) -> str:
    """``text`` without where the parts of ``command`` and the home folder are on this machine.

    Python, for one, names itself with its full path in its errors, and that
    often holds the user's name. A program or file named in ``command`` keeps
    its own name only, and the home folder becomes ``~``.
    """
    for part in command:
        path = Path(part)
        if path.is_absolute() and path.name:
            text = without_path(text, path, path.name)
    home = os.path.expanduser("~")
    for place in (Path(home), Path(os.path.realpath(home))):
        if place.is_absolute() and place != place.parent:  # "/" is in every path
            text = without_path(text, place, "~", whole=True)
    return text


def _located(name: str) -> str | None:
    """The absolute path of the program ``name``, or ``None``.

    Not ``shutil.which``: on Windows that looks in the current folder before
    ``PATH``, and it takes an empty or relative entry of ``PATH`` as a place
    below the current folder. That folder may hold files of somebody else, so a
    bare name is looked up in the absolute entries only. A name with a folder in
    it (``./tool``) is a path, taken from the current folder; it is made absolute
    here because the program is started in another one.
    """
    if os.path.dirname(name):
        places = [os.path.abspath(name)]
    else:
        folders = os.environ.get("PATH", os.defpath).split(os.pathsep)
        places = [os.path.join(folder, name) for folder in folders if PurePath(folder).is_absolute()]
    endings = [""]
    if _WINDOWS:
        endings = [ending for ending in os.environ.get("PATHEXT", "").split(os.pathsep) if ending]
        endings = endings or _USUAL_PATHEXT.split(";")
        if name.lower().endswith(tuple(ending.lower() for ending in endings)):
            endings.insert(0, "")
    for place in places:
        for ending in endings:
            try:
                if os.path.isfile(place + ending) and os.access(place + ending, os.X_OK):
                    return place + ending
            except ValueError:  # a null byte
                continue
    return None


def find_program(program: str | Sequence[str], *, install_hint: str = "") -> list[str]:
    """Return the start of the command line for ``program``, with its full path.

    Args:
        program: A program name looked up on ``PATH`` (never in the current
            folder), a path to a program, or a list whose first item is one of
            those and whose other items are arguments that always come first
            (``[sys.executable, "-m", "docuquery"]``).
        install_hint: Added to the error when the program is missing.

    Raises:
        ToolError: if the program is not found, or (on Windows) is a batch
            file. A batch file is run by ``cmd.exe``, which would re-read the
            arguments as commands, so it is refused.
    """
    parts = [program] if isinstance(program, str) else [str(item) for item in program]
    if not parts or not parts[0].strip():
        raise ToolError("no program is configured")
    shown = Path(parts[0]).name or parts[0]  # the model has no use for the rest of a path
    found = _located(parts[0])
    if found is None:
        hint = f" {install_hint}" if install_hint else ""
        raise ToolError(f"The program {shown!r} was not found on PATH.{hint}")
    if _WINDOWS and found.lower().endswith(_BATCH_SUFFIXES):
        raise ToolError(
            f"The program {shown!r} is a batch file, which cannot be given arguments safely. "
            "Configure the real program instead, for example a Python interpreter with '-m'."
        )
    return [found, *parts[1:]]


def find_first_program(candidates: Sequence[str], *, install_hint: str = "") -> list[str]:
    """Like :func:`find_program` for the first of several names that exists."""
    for name in candidates:
        if _located(name) is not None:
            return find_program(name, install_hint=install_hint)
    names = " or ".join(repr(name) for name in candidates)
    hint = f" {install_hint}" if install_hint else ""
    raise ToolError(f"The program {names} was not found on PATH.{hint}")


def child_environment(extra: Sequence[str] = ()) -> dict[str, str]:
    """The environment for a started program: the variables of ours that may pass.

    ``PYTHONIOENCODING`` is added unless it is set: the output is read as UTF-8,
    and a Python program on Windows would print in the code page of the machine.

    Args:
        extra: Names of further variables to hand over, if they are set.
    """
    allowed = PASSED_VARIABLES | {name.upper() for name in extra}
    passed = {
        key: value
        for key, value in os.environ.items()
        if key.upper() in allowed or key.upper().startswith(_PASSED_PREFIX)
    }
    passed.setdefault("PYTHONIOENCODING", "utf-8")
    return passed


def _pump(
    stream: BufferedReader, sink: bytearray, limit: int, overflow: threading.Event, drain: bool
) -> None:
    """Copy ``stream`` into ``sink`` up to ``limit`` bytes; flag anything beyond it.

    With ``drain``, what comes after the limit is read and thrown away, so the
    program is never left waiting for someone to read it.
    """
    try:
        while True:
            chunk = stream.read1(65536)
            if not chunk:
                return
            room = limit - len(sink)
            if room > 0:
                sink.extend(chunk[:room])
            if len(chunk) > room:
                overflow.set()
                if not drain:
                    return
    except (OSError, ValueError):  # the pipe was closed under us after a kill
        return


def run_program(
    command: Sequence[str],
    *,
    cwd: str | Path | None = None,
    timeout: float = 30.0,
    max_output_bytes: int = 200_000,
    environment: Sequence[str] = (),
) -> ProgramOutput:
    """Run ``command`` (an argument list, never a shell string) and return its output.

    The program gets no standard input, and of our environment variables only
    :data:`PASSED_VARIABLES` and those named in ``environment``. It is killed
    when it runs longer than ``timeout`` seconds or prints more than
    ``max_output_bytes`` on standard output.

    Raises:
        ToolError: if the program cannot be started, times out or prints too much.
    """
    name = Path(command[0]).name
    try:
        process = subprocess.Popen(  # an argument list, never a shell string
            list(command),
            cwd=None if cwd is None else str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_environment(environment),
        )
    except OSError as exc:
        raise ToolError(f"{name} could not be started: {exc.strerror or type(exc).__name__}") from exc
    except ValueError as exc:  # a null byte in an argument
        raise ToolError(f"{name} could not be started: an argument is not usable") from exc

    stdout, stderr = process.stdout, process.stderr
    if not isinstance(stdout, BufferedReader) or not isinstance(stderr, BufferedReader):
        process.kill()  # cannot happen: both were requested as pipes
        raise ToolError(f"{name} could not be started: no output pipes")
    out, err = bytearray(), bytearray()
    too_much, ignored = threading.Event(), threading.Event()
    readers = [
        threading.Thread(target=_pump, args=(stdout, out, max_output_bytes, too_much, False), daemon=True),
        threading.Thread(target=_pump, args=(stderr, err, 20_000, ignored, True), daemon=True),
    ]
    for reader in readers:
        reader.start()

    timed_out = False
    try:
        # Poll, so that a program printing without end is stopped at the cap
        # and not only when the timeout is reached.
        deadline = time.monotonic() + timeout
        while process.poll() is None and not too_much.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                process.wait(min(0.02, remaining))
            except subprocess.TimeoutExpired:
                continue
    finally:
        # Also reached on Ctrl-C: never leave the program running behind us.
        if process.poll() is None:
            process.kill()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            pass
        for reader in readers:
            reader.join(2)
        # A reader is still busy only when something the program started has
        # kept the pipe open; closing under it could block, so it is left alone.
        if not any(reader.is_alive() for reader in readers):
            stdout.close()
            stderr.close()

    if timed_out:
        raise ToolError(f"{name} did not finish within {timeout:g} seconds and was stopped")
    if too_much.is_set():
        raise ToolError(f"{name} printed more than {max_output_bytes} bytes and was stopped")
    return ProgramOutput(
        process.returncode,
        bytes(out).decode("utf-8", "replace"),
        bytes(err).decode("utf-8", "replace"),
    )
