"""Remember clean verdicts, outside the checkout, keyed by what decided them.

Only a clean verdict is ever stored, as an empty-handed marker named after the
digest of the scan's inputs (:mod:`.scan_inputs`). Nothing here may fail a
gate or pass one by accident: any trouble with the digest or the store means
that the scan runs.

The store is ``$XDG_CACHE_HOME/df12-python-lints/skylos`` (``~/.cache`` when
that is unset), shared by every checkout whose inputs agree.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import logging
import os
import pathlib
import tempfile
import typing as typ

from . import scan_inputs

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .context import SkylosContext
    from .settings import ScanSettings

_LOG = logging.getLogger("df12_python_lints.skylos")
MAX_ENTRIES = 256
_DIGEST_LENGTH = 64


@dc.dataclass(frozen=True, slots=True)
class Verdict:
    """The place of one set of inputs in the store.

    Attributes
    ----------
    entry : pathlib.Path
        The marker that says these inputs scanned clean.
    digest : collections.abc.Callable[[], str]
        Digests the inputs again, to see that they held during a scan.
    """

    entry: pathlib.Path
    digest: cabc.Callable[[], str]

    def is_clean(self) -> bool:
        """Say whether these inputs are recorded as clean."""
        try:
            return self.entry.read_text(encoding="ascii") == self.entry.name
        except FileNotFoundError:
            return False
        except (OSError, UnicodeDecodeError) as error:
            _log_unavailable("read", error)
            return False

    def mark_used(self) -> None:
        """Freshen the marker, so pruning drops the ones nobody asks for."""
        with _tolerated("mark-used"):
            os.utime(self.entry)

    def record_clean(self) -> None:
        """Store a clean verdict, unless the inputs changed during the scan."""
        with _tolerated("record"):
            if self.digest() == self.entry.name:
                _write(self.entry)
                _prune(self.entry.parent)

    def forget(self) -> None:
        """Drop a stored verdict that a new scan has not borne out."""
        with _tolerated("forget"):
            self.entry.unlink(missing_ok=True)


@dc.dataclass(frozen=True, slots=True)
class Unavailable:
    """Nothing may be reused or stored for the current inputs.

    Attributes
    ----------
    reason : str
        Why, for the log. It never holds a path.
    """

    reason: str

    def record_clean(self) -> None:
        """Do nothing: nothing may be stored."""

    def forget(self) -> None:
        """Do nothing: nothing was stored."""


def locate(
    context: SkylosContext,
    settings: ScanSettings,
    policy: cabc.Mapping[str, object],
) -> Verdict | Unavailable:
    """Locate the verdict for the current inputs, writing nothing.

    Returns
    -------
    Verdict | Unavailable
        :class:`Unavailable`, with the reason, when the store or the inputs
        cannot be trusted.
    """

    def digest() -> str:
        """Digest the inputs as they are now."""
        return scan_inputs.digest(context, settings, policy)

    try:
        directory = _store(context.environment)
        if isinstance(directory, Unavailable):
            return directory
        return Verdict(directory / digest(), digest)
    except scan_inputs.NotReusable as refusal:
        return Unavailable(str(refusal))
    except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - reuse must never fail the gate.
        return Unavailable(type(error).__name__)


def _store(environment: cabc.Mapping[str, str]) -> pathlib.Path | Unavailable:
    """Return the store, if the environment names one that can be cleared."""
    directory = _directory(environment)
    if directory is None:
        return Unavailable("no cache directory is named")
    # A marker that could not be removed must not answer for a later check.
    if directory.exists() and not os.access(directory, os.W_OK | os.X_OK):
        return Unavailable("the store cannot be written")
    return directory


@contextlib.contextmanager
def _tolerated(operation: str) -> cabc.Generator[None]:
    """Turn any trouble into a logged "scan as usual"."""
    try:
        yield
    except Exception as error:  # ruff: ignore[catch-exception-or-base-exception] - reuse must never fail the gate.
        _log_unavailable(operation, error)


def _log_unavailable(operation: str, error: Exception) -> None:
    """Log the kind of trouble the store gave, never a path."""
    _LOG.info(
        "reuse operation=%s unavailable category=%s",
        operation,
        type(error).__name__,
    )


def _directory(environment: cabc.Mapping[str, str]) -> pathlib.Path | None:
    """Return the store, or ``None`` when the environment names no place."""
    cache = pathlib.Path(environment.get("XDG_CACHE_HOME", ""))
    if not cache.is_absolute():
        home = pathlib.Path(environment.get("HOME", ""))
        if not home.is_absolute():
            return None
        cache = home / ".cache"
    return cache / "df12-python-lints" / "skylos"


def _write(entry: pathlib.Path) -> None:
    """Write the marker whole or not at all."""
    entry.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=entry.parent, prefix=".new-")
    temporary = pathlib.Path(name)
    try:
        with os.fdopen(handle, "w", encoding="ascii") as stream:
            stream.write(entry.name)
        temporary.replace(entry)
    finally:
        temporary.unlink(missing_ok=True)


def _prune(directory: pathlib.Path) -> None:
    """Keep only the most recently used markers."""
    entries = [path for path in directory.iterdir() if len(path.name) == _DIGEST_LENGTH]
    entries.sort(key=_used, reverse=True)
    for path in entries[MAX_ENTRIES:]:
        path.unlink(missing_ok=True)


def _used(path: pathlib.Path) -> float:
    """Return when a marker was last used; a vanished one sorts last."""
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return 0.0
