"""The adapter around native Skylos.

Native Skylos decides what is dead code and whether the gate fails. This
module owns only the invocation and a small, documented translation of its
outcome, so that a failed analysis can never read as a clean one.

Pin
---
The one authoritative Skylos pin is the ``skylos`` extra in this package's
own metadata (``skylos==X.Y.Z``). The installed backend must equal it, so a
Makefile, a workflow and the package cannot drift apart: provisioning installs
the extra, and ``check`` verifies the result.

Exit statuses of the pinned Skylos (4.33.2) with ``--gate``
-----------------------------------------------------------
``0`` the gate passed; ``1`` blocking findings; ``2`` an invalid or missing
configuration file or an incomplete analysis (``SKY-ANALYSIS-INCOMPLETE``,
for example source the running interpreter cannot parse). Native Skylos
cannot tell the causes of ``2`` apart, so they are reported together rather
than inferred from prose. One failure it reports on a ``0`` exit: a root with
no Python files only logs ``No Python files found in <root>``; that warning is
treated as a failed scan.
"""

from __future__ import annotations

import dataclasses as dc
import importlib.metadata
import re
import sys
import typing as typ

from df12_python_lints._errors import ToolConfigError, ToolExecutionError

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from df12_python_lints._runtime import CommandResult

    from .settings import ScanSettings

DISTRIBUTION = "df12-python-lints"
BACKEND = "skylos"
INSTALL_HINT = (
    "provision the pinned backend with `pip install 'df12-python-lints[skylos]'` "
    "or an isolated `uv tool run --python <version> --with skylos==<pin> ...`"
)
EXIT_FAILED_ANALYSIS = 2
EXIT_BLOCKING = 1
_PIN = re.compile(r"\s*skylos\s*==\s*([0-9A-Za-z.+!-]+)\s*")
_EMPTY_MARKER = "No Python files found in"
# Skylos exposes `skylos.cli:main` and has no `__main__`, so the scan runs it
# in a child interpreter with no current-directory entry on `sys.path` (`-P`),
# no user site (`-s`) and no `PYTHON*` variable except the fixed hash seed
# (see `scan_environment`), so a `skylos` package committed in the scanned
# checkout can never shadow the pinned installation. `-I` would do the same but
# also ignores `PYTHONHASHSEED`, which the scan needs. The child is
# `sys.executable`, so the scan uses the very interpreter this command was
# started under.
_ISOLATION_FLAGS = ("-P", "-s")
# Native Skylos names a module by stripping its path at the first source-root
# name (`src`, `lib`, `python`) it meets while iterating a set, so with a random
# string hash seed the same tree can be named differently from run to run and
# an entry point match or miss. The scan therefore always runs under one seed.
# Seed 2 is the one repositories that hit this (dev-env-rocky) already
# authored their entry points against: it iterates `src` first, so
# `python/pkg/src/pkg/x.py` is named `pkg.x`. Seeds 0, 1, 4, 6, 7 and 8 name it
# `pkg.src.pkg.x` there instead.
SCAN_HASH_SEED = "2"
# Native Skylos counts a public method as used when a document names it, and
# reads the first 2 MB of documentation it meets anywhere in the repository,
# untracked files such as a uv cache included. The verdict would then depend on
# more than the code, so the scan is given no documentation to read.
# It likewise counts a definition as used when `.coverage` or `.skylos_trace`
# records its `def` line, which an import alone does. Git ignores both files and
# continuous integration has neither, so the scan reads neither.
_BOOTSTRAP = (
    "import sys; from skylos.deadcode import liveness; "
    "liveness._read_public_docs = lambda root: ''; "
    "from skylos.analysis.implicit_refs import ImplicitRefTracker as tracker; "
    "tracker.load_coverage = tracker.load_trace = lambda *a: False; "
    "from skylos.cli import main; sys.argv[0] = 'skylos'; main()"
)
# Local-only intent: no cloud upload, no provenance lookup, no grep
# verification; dead-code analysis only. Nothing here contacts an AI service.
_CATEGORY_FLAGS = ("--category", "dead_code")
_LOCAL_FLAGS = ("--no-upload", "--no-provenance", "--no-grep-verify")
_GATE_FLAGS = ("--gate", "--format", "concise")
# Without `--gate` the scan reports every finding and exits 0.
_REPORT_FLAGS = ("--format", "json")


@dc.dataclass(frozen=True, slots=True)
class BackendProbe:
    """What the scan can learn about its own runtime and backend.

    Attributes
    ----------
    executable : str
        The interpreter that runs the scan.
    interpreter : tuple[int, int]
        Its ``(major, minor)`` version.
    pinned : collections.abc.Callable[[], str]
        Returns the authoritative Skylos pin from package metadata.
    installed : collections.abc.Callable[[], str | None]
        Returns the installed Skylos version, or ``None`` when absent.
    """

    executable: str
    interpreter: tuple[int, int]
    pinned: cabc.Callable[[], str]
    installed: cabc.Callable[[], str | None]

    @classmethod
    def detect(cls) -> BackendProbe:
        """Probe the running interpreter and the installed distributions."""
        return cls(
            executable=sys.executable,
            interpreter=(sys.version_info.major, sys.version_info.minor),
            pinned=pinned_version,
            installed=installed_version,
        )


def pinned_version() -> str:
    """Return the Skylos version pinned by this package's ``skylos`` extra.

    Raises
    ------
    ToolExecutionError
        If the extra does not pin an exact ``==`` version.
    """
    for requirement in importlib.metadata.requires(DISTRIBUTION) or ():
        spec, _, marker = requirement.partition(";")
        if "skylos" not in marker.replace("'", '"'):
            continue
        match = _PIN.fullmatch(spec)
        if match:
            return match.group(1)
    msg = f"the {BACKEND} extra of {DISTRIBUTION} does not pin an exact version"
    raise ToolExecutionError(msg)


def installed_version() -> str | None:
    """Return the installed Skylos version, or ``None`` when it is absent."""
    try:
        return importlib.metadata.version(BACKEND)
    except importlib.metadata.PackageNotFoundError:
        return None


def verify_backend(settings: ScanSettings, probe: BackendProbe) -> str:
    """Check the interpreter and backend before any analysis.

    Returns
    -------
    str
        A one-line description, for example ``skylos 4.33.2 under Python 3.14``.

    Raises
    ------
    ToolExecutionError
        If the interpreter is older than the consumer requires, Skylos is not
        installed, or it differs from the authoritative pin.
    """
    if probe.interpreter < settings.python:
        running = f"{probe.interpreter[0]}.{probe.interpreter[1]}"
        msg = (
            f"the scan runs under Python {running} but tool.df12_skylos.python "
            f"requires {settings.python_text} or newer: run the command in an "
            f"isolated environment on that interpreter (for example "
            f"`uv tool run --python {settings.python_text} ...`)"
        )
        raise ToolExecutionError(msg)
    pinned, installed = probe.pinned(), probe.installed()
    if installed is None:
        msg = f"{BACKEND} is not installed in this environment: {INSTALL_HINT}"
        raise ToolExecutionError(msg)
    if installed != pinned:
        msg = (
            f"{BACKEND} {installed} is installed but this package pins "
            f"{pinned}: {INSTALL_HINT}"
        )
        raise ToolExecutionError(msg)
    return f"{BACKEND} {installed} under Python {settings.python_text}+"


def build_command(
    executable: str,
    pyproject: pathlib.Path,
    settings: ScanSettings,
    *,
    report: bool = False,
) -> list[str]:
    """Build the single scan argument vector.

    The order is the pinned release's: ``--config-file`` precedes the roots
    and every scan option follows them. All roots share one invocation so
    references across roots are seen. ``report`` asks for every finding as
    JSON instead of a gate verdict.

    Examples
    --------
    >>> import pathlib
    >>> from df12_python_lints.skylos.settings import ScanSettings
    >>> settings = ScanSettings(("a", "b"), (3, 14))
    >>> command = build_command("py", pathlib.Path("/r/pyproject.toml"), settings)
    >>> command[5:10]
    ['--config-file', '/r/pyproject.toml', 'a', 'b', '--category']
    """
    return [
        executable,
        *_ISOLATION_FLAGS,
        "-c",
        _BOOTSTRAP,
        "--config-file",
        str(pyproject),
        *settings.roots,
        *_CATEGORY_FLAGS,
        *(_REPORT_FLAGS if report else _GATE_FLAGS),
        *_LOCAL_FLAGS,
    ]


def scan_environment(environment: cabc.Mapping[str, str]) -> dict[str, str]:
    """Return the scan child's environment.

    Every ``PYTHON*`` variable is dropped, so none can redirect the import
    system, and the hash seed is fixed; everything else passes through.

    Examples
    --------
    >>> scan_environment({"PATH": "/bin", "PYTHONPATH": "/x", "PYTHONHASHSEED": "5"})
    {'PATH': '/bin', 'PYTHONHASHSEED': '2'}
    """
    kept = {k: v for k, v in environment.items() if not k.startswith("PYTHON")}
    return {**kept, "PYTHONHASHSEED": SCAN_HASH_SEED}


def classify(result: CommandResult) -> str:
    """Translate a native outcome into ``clean`` or ``blocking``.

    Raises
    ------
    ToolConfigError
        If a ``0`` exit logged that a root held no Python files.
    ToolExecutionError
        If the analysis failed or ended with an unexpected status.
    """
    if result.returncode == EXIT_BLOCKING:
        return "blocking"
    if result.returncode != 0:
        raise _failed_analysis(result.returncode)
    _reject_empty_root(result.stderr)
    return "clean"


def _failed_analysis(status: int) -> ToolExecutionError:
    """Describe a non-pass, non-blocking native status."""
    if status == EXIT_FAILED_ANALYSIS:
        msg = (
            "skylos reported an invalid configuration or an incomplete analysis "
            "(exit status 2); a failed analysis is never a clean gate"
        )
    else:
        msg = f"skylos exited with unexpected status {status}"
    return ToolExecutionError(msg)


def _reject_empty_root(stderr: str) -> None:
    """Fail when Skylos logged that a configured root held no Python files."""
    empty = [line for line in stderr.splitlines() if _EMPTY_MARKER in line]
    if empty:
        msg = (
            f"skylos found no Python files in a configured root "
            f"({empty[0].split(_EMPTY_MARKER)[-1].strip()}): check "
            "tool.df12_skylos.roots and tool.skylos.exclude"
        )
        raise ToolConfigError(msg)
