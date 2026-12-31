"""Digest everything the pinned scan reads, or say why that cannot be done.

A clean verdict may be reused only while nothing that could change it has
changed, so this module errs towards a different digest, or none. It was
written from a trace of every file the pinned Skylos (4.33.2) opens or looks
for; re-trace when the pin moves:

* every file Git lists for the checkout, tracked or untracked, by content.
  Skylos takes its file list from the same listing, and reads templates, MDX
  and FXML from anywhere in it. Hashing the resulting list and not Git's
  configuration covers the global and local exclude files;
* every file under the production roots, ignored ones included;
* ``.coverage``, ``.skylos_trace``, the user's Skylos feedback file and the
  workspace manifests Skylos looks for above the checkout;
* the scan's command line and hash seed, the interpreter, every installed
  distribution, this package's own sources, and the names of parent
  directories that Skylos treats specially.

File times never enter the digest.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import platform
import stat
import sys
import typing as typ

from df12_python_lints._runtime import run_command

from .backend import SCAN_HASH_SEED, build_command, scan_environment

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .context import SkylosContext
    from .settings import ScanSettings

_FORMAT = "1"
_LIST_TIMEOUT_SECONDS = 60
# A table or key outside these may select inputs this module does not know of
# (``addopts``), or make the verdict depend on the date (a temporary whitelist).
_POLICY_KEYS = frozenset({"gate", "exclude", "whitelist", "dead_code"})
_WHITELIST_KEYS = frozenset({"documented", "names"})
# Untracked, usually ignored, files that Skylos reads as evidence of use.
_EVIDENCE = (".coverage", ".skylos_trace")
_SYNCED_CONFIG = pathlib.PurePath(".skylos", "config.yaml")
# Skylos looks for these above the checkout: module naming and TS workspaces.
_ABOVE = (
    "__init__.py",
    "package.json",
    "tsconfig.json",
    "lerna.json",
    "pnpm-workspace.yaml",
    "rush.json",
)
# Skylos judges some paths by the directory names in their absolute form, so two
# checkouts share a result only when these agree.
_TELLING_NAMES = frozenset({
    "benchmarks",
    "build",
    "dist",
    "docs",
    "example",
    "examples",
    "fixtures",
    "lib",
    "migrations",
    "node_modules",
    "python",
    "scripts",
    "src",
    "test",
    "testing",
    "tests",
    "venv",
})
# Skylos never scans these, and they can be very large.
_UNSCANNED = frozenset({
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    "target",
    "venv",
})


class NotReusable(Exception):  # ruff: ignore[exception-class-without-error-suffix] - a decision, not a failure.
    """The scan's inputs cannot be established, so it must run."""


class _Digest:
    """A SHA-256 over labelled records whose boundaries cannot be confused."""

    def __init__(self) -> None:
        """Start an empty digest."""
        self._hash = hashlib.sha256()

    def add(self, *parts: str | bytes) -> None:
        """Feed each part behind its length."""
        for part in parts:
            data = (
                part.encode("utf-8", "surrogateescape")
                if isinstance(part, str)
                else part
            )
            self._hash.update(len(data).to_bytes(8, "big"))
            self._hash.update(data)

    def hexdigest(self) -> str:
        """Return the digest of everything added."""
        return self._hash.hexdigest()


def digest(
    context: SkylosContext,
    settings: ScanSettings,
    policy: cabc.Mapping[str, object],
) -> str:
    """Return the digest of everything that decides the verdict of a scan.

    Parameters
    ----------
    context : SkylosContext
        The run context.
    settings : ScanSettings
        The validated roots and interpreter.
    policy : collections.abc.Mapping[str, object]
        The manifest's ``[tool.skylos]`` table.

    Returns
    -------
    str
        A hexadecimal SHA-256.

    Raises
    ------
    NotReusable
        If an input cannot be pinned down.
    OSError
        If an input cannot be read.
    """
    repository = context.repository
    _refuse_unsafe(context.environment, policy)
    if not (repository / ".git").exists():
        msg = "not the top of a Git checkout"
        raise NotReusable(msg)
    total = _Digest()
    _add_runtime(total, context, settings)
    _add_surroundings(total, context)
    listed = _listed_files(total, context)
    ignored, directories = _root_files(repository, settings.roots)
    # The manifest is added even when Git ignores it.
    for name in sorted({*listed, *ignored, "pyproject.toml"}):
        _add_file(total, repository, name)
    _add_evidence(total, repository, directories)
    return total.hexdigest()


def _refuse_unsafe(
    environment: cabc.Mapping[str, str], policy: cabc.Mapping[str, object]
) -> None:
    """Refuse settings that reach inputs outside the digest."""
    if environment.get("CI"):
        msg = "continuous integration scans every time"
        raise NotReusable(msg)
    if any(name.startswith("SKYLOS_") for name in environment):
        msg = "a SKYLOS_ environment variable is set"
        raise NotReusable(msg)
    whitelist = policy.get("whitelist", {})
    if set(policy) - _POLICY_KEYS or set(typ.cast("dict", whitelist)) - _WHITELIST_KEYS:
        msg = "tool.skylos holds a key whose inputs are unknown"
        raise NotReusable(msg)


def _add_runtime(
    total: _Digest, context: SkylosContext, settings: ScanSettings
) -> None:
    """Add the command, the interpreter and every piece of installed code."""
    # Placeholders keep the paths of this checkout and environment out.
    command = build_command("python", pathlib.Path("pyproject.toml"), settings)
    total.add("format", _FORMAT, "command", *command, "seed", SCAN_HASH_SEED)
    probe = context.probe
    total.add(
        "runtime",
        sys.version,
        platform.machine(),
        sys.platform,
        repr(probe.interpreter),
        str(probe.installed()),
        "distributions",
        *_distributions(),
    )
    package = pathlib.Path(__file__).resolve().parent.parent
    for source in sorted(package.rglob("*.py")):
        total.add(source.relative_to(package).as_posix(), source.read_bytes())


def _distributions() -> list[str]:
    """Name every installed distribution with its version, without reading each."""
    found: set[str] = set()
    for entry in sys.path:
        directory = pathlib.Path(entry or ".")
        if directory.is_dir():
            found.update(
                child.name
                for child in directory.iterdir()
                if child.suffix in {".dist-info", ".egg-info", ".pth"}
            )
    return sorted(found)


def _add_surroundings(total: _Digest, context: SkylosContext) -> None:
    """Add what Skylos reads or notices outside the checkout."""
    repository = context.repository
    names = [part for part in repository.parts[:-1] if part in _TELLING_NAMES]
    # The checkout's own name matters when it is telling or names a package.
    if repository.name in _TELLING_NAMES or (repository / "__init__.py").exists():
        names.append(repository.name)
    total.add("names", *names)
    for parent in repository.parents:
        if (parent / _SYNCED_CONFIG).exists():
            msg = "a .skylos/config.yaml applies"
            raise NotReusable(msg)
        for name in _ABOVE:
            if (parent / name).is_file():
                total.add("above", name, (parent / name).read_bytes())
    home = context.environment.get("HOME")
    feedback = pathlib.Path(home or "/nonexistent", ".skylos", "feedback.json")
    if home and feedback.exists():
        total.add("feedback", feedback.read_bytes())


def _listed_files(total: _Digest, context: SkylosContext) -> list[str]:
    """Add Git's file list as Skylos receives it, and return the names in it."""
    command = ["git", "ls-files", "-co", "--exclude-standard"]
    environment = scan_environment(context.environment)
    outputs = []
    # Skylos reads the newline form, where `core.quotePath` can hide a file from
    # it; the NUL form gives the exact names to hash.
    for arguments in (command, [*command, "-z"]):
        result = run_command(
            arguments, context.repository, environment, _LIST_TIMEOUT_SECONDS
        )
        if result.returncode != 0:
            msg = "git cannot list the checkout"
            raise NotReusable(msg)
        total.add("listing", result.stdout)
        outputs.append(result.stdout)
    return [name for name in outputs[1].split("\0") if name]


def _root_files(
    repository: pathlib.Path, roots: tuple[str, ...]
) -> tuple[list[str], set[pathlib.Path]]:
    """List every file under the roots, and the directories that hold them."""
    files: list[str] = []
    directories = {repository}
    for root in roots:
        top = repository / root
        directories.update(
            parent for parent in top.parents if parent.is_relative_to(repository)
        )
        if not top.is_dir():
            files.append(root)
            continue
        for current, children, names in os.walk(top, onerror=_unreadable):
            children[:] = sorted(set(children) - _UNSCANNED)
            here = pathlib.Path(current)
            directories.add(here)
            files.extend(
                (here / name).relative_to(repository).as_posix()
                for name in names
                if not name.endswith(".pyc")
            )
    return files, directories


def _unreadable(error: OSError) -> None:
    """Stop rather than skip a directory that cannot be listed."""
    raise error


def _add_file(total: _Digest, repository: pathlib.Path, name: str) -> None:
    """Add one listed file: its content, or what stands in its place."""
    if pathlib.PurePosixPath(name).parts[-2:] == _SYNCED_CONFIG.parts:
        msg = "a .skylos/config.yaml applies"
        raise NotReusable(msg)
    path = repository / name
    total.add("file", name)
    if path.is_symlink():
        total.add("link", str(path.readlink()))
        if path.is_dir() and not path.resolve().is_relative_to(repository):
            msg = "a symbolic link leads to a directory outside the checkout"
            raise NotReusable(msg)
        if not path.is_file():
            return
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        # Deleted but still in the index; a race is caught after the scan.
        total.add("absent")
        return
    if not stat.S_ISREG(mode):
        msg = "a listed path is not a file: a submodule or nested repository"
        raise NotReusable(msg)
    total.add("content", path.read_bytes())


def _add_evidence(
    total: _Digest, repository: pathlib.Path, directories: set[pathlib.Path]
) -> None:
    """Add the coverage and trace files, and refuse a synced configuration."""
    for directory in sorted(directories):
        if (directory / _SYNCED_CONFIG).exists():
            msg = "a .skylos/config.yaml applies"
            raise NotReusable(msg)
        for name in _EVIDENCE:
            path = directory / name
            if path.is_file():
                total.add(
                    "evidence",
                    path.relative_to(repository).as_posix(),
                    path.read_bytes(),
                )
