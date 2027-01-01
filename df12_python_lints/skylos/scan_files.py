"""Hash the files of a checkout that the pinned scan reads.

The other half of :mod:`.scan_inputs`: Git's file list, the files under the
production roots, and what stands in the place of each. A path that cannot be
vouched for raises :class:`NotReusable`, so the scan runs.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import stat
import typing as typ

from df12_python_lints._runtime import run_command

from .backend import scan_environment

if typ.TYPE_CHECKING:
    from .context import SkylosContext

_LIST_TIMEOUT_SECONDS = 60
SYNCED_CONFIG = pathlib.PurePath(".skylos", "config.yaml")
# Untracked, usually ignored, files that Skylos reads as evidence of use.
EVIDENCE = (".coverage", ".skylos_trace")
# Directories under a root that Skylos never scans.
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


class Digest:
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


def listed_files(total: Digest, context: SkylosContext) -> list[str]:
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


def root_files(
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


def add_file(total: Digest, repository: pathlib.Path, name: str) -> None:
    """Add one listed file: its content, or what stands in its place."""
    if pathlib.PurePosixPath(name).parts[-2:] == SYNCED_CONFIG.parts:
        msg = "a .skylos/config.yaml applies"
        raise NotReusable(msg)
    path = repository / name
    total.add("file", name)
    if path.is_symlink():
        _add_link(total, repository, path)
    else:
        _add_content(total, path)


def _add_link(total: Digest, repository: pathlib.Path, path: pathlib.Path) -> None:
    """Add a link's target text, and the content when it leads to a file."""
    total.add("link", str(path.readlink()))
    if path.is_dir() and not path.resolve().is_relative_to(repository):
        msg = "a symbolic link leads to a directory outside the checkout"
        raise NotReusable(msg)
    if path.is_file():
        _add_content(total, path)


def _add_content(total: Digest, path: pathlib.Path) -> None:
    """Add what a regular file holds, or that it is gone."""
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


def refuse_synced_config(directory: pathlib.Path) -> None:
    """Refuse a synced configuration, which can lapse by date."""
    if (directory / SYNCED_CONFIG).exists():
        msg = "a .skylos/config.yaml applies"
        raise NotReusable(msg)


def add_evidence(total: Digest, directory: pathlib.Path, label: str) -> None:
    """Add the coverage and trace files of one directory, if it has any."""
    for name in EVIDENCE:
        path = directory / name
        if path.is_file():
            total.add("evidence", label, name, path.read_bytes())
