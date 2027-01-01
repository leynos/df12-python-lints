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

import itertools
import pathlib
import typing as typ

from .backend import SCAN_HASH_SEED, build_command
from .scan_files import (
    Digest,
    NotReusable,
    add_evidence,
    add_file,
    listed_files,
    refuse_synced_config,
    root_files,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .context import SkylosContext
    from .settings import ScanSettings

__all__ = ["Digest", "NotReusable", "digest"]

_FORMAT = "2"
# A table or key outside these may select inputs this module does not know of
# (``addopts``), or make the verdict depend on the date (a temporary whitelist).
_POLICY_KEYS = frozenset({"gate", "exclude", "whitelist", "dead_code"})
_WHITELIST_KEYS = frozenset({"documented", "names"})
# One of these above the checkout can make Skylos analyse from there instead,
# with that directory's settings, so nothing is reused.
_WORKSPACES = (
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
    _refuse_environment(context.environment)
    _refuse_policy(policy)
    if not (repository / ".git").exists():
        msg = "not the top of a Git checkout"
        raise NotReusable(msg)
    return _hash_inputs(context, settings, policy)


def _hash_inputs(
    context: SkylosContext,
    settings: ScanSettings,
    policy: cabc.Mapping[str, object],
) -> str:
    """Hash the inputs of a checkout that may be answered from the store."""
    repository = context.repository
    total = Digest()
    _add_runtime(total, context, settings)
    _add_checkout_path(total, repository, policy)
    _add_names(total, repository)
    _add_ancestors(total, repository)
    _add_feedback(total, context.environment)
    listed = listed_files(total, context)
    ignored, directories = root_files(repository, settings.roots)
    # The manifest is added even when Git ignores it.
    for name in sorted({*listed, *ignored, "pyproject.toml"}):
        add_file(total, repository, name)
    for directory in sorted(directories):
        refuse_synced_config(directory)
        add_evidence(total, directory, directory.relative_to(repository).as_posix())
    return total.hexdigest()


def _refuse_environment(environment: cabc.Mapping[str, str]) -> None:
    """Refuse environments whose scans must not be answered from the store."""
    if environment.get("CI"):
        msg = "continuous integration scans every time"
        raise NotReusable(msg)
    if any(name.startswith("SKYLOS_") for name in environment):
        msg = "a SKYLOS_ environment variable is set"
        raise NotReusable(msg)
    # Without it Skylos asks the password database where its feedback file is.
    if not pathlib.Path(environment.get("HOME", "")).is_absolute():
        msg = "HOME does not name the home directory"
        raise NotReusable(msg)


def _refuse_policy(policy: cabc.Mapping[str, object]) -> None:
    """Refuse settings that reach inputs outside the digest."""
    whitelist = typ.cast("dict", policy.get("whitelist", {}))
    if set(policy) - _POLICY_KEYS or set(whitelist) - _WHITELIST_KEYS:
        msg = "tool.skylos holds a key whose inputs are unknown"
        raise NotReusable(msg)


def _names_a_path(value: object) -> bool:
    """Say whether any rule within ``value`` selects by path."""
    if isinstance(value, dict):
        return "path" in value or _names_a_path(list(value.values()))
    return isinstance(value, list) and any(map(_names_a_path, value))


def _selects_by_location(policy: cabc.Mapping[str, object]) -> bool:
    """Say whether a setting can match differently from another checkout.

    A ``dead_code`` rule can select by absolute path. Skylos also resolves an
    exclusion that holds a separator against the scan root, whether it is
    absolute or begins with the root's name.
    """
    exclusions = typ.cast("cabc.Iterable[object]", policy.get("exclude", ()))
    return _names_a_path(policy.get("dead_code")) or any(
        "/" in str(entry) or "\\" in str(entry) for entry in exclusions
    )


def _add_checkout_path(
    total: Digest, repository: pathlib.Path, policy: cabc.Mapping[str, object]
) -> None:
    """Keep a verdict to this checkout when a setting matches on its location."""
    if _selects_by_location(policy):
        total.add("checkout", str(repository))


def _add_runtime(total: Digest, context: SkylosContext, settings: ScanSettings) -> None:
    """Add the command, the interpreter and every piece of installed code."""
    # Placeholders keep the paths of this checkout and environment out.
    command = build_command("python", pathlib.Path("pyproject.toml"), settings)
    total.add("format", _FORMAT, "command", *command, "seed", SCAN_HASH_SEED)
    probe = context.probe
    total.add(
        "runtime",
        context.runtime.version,
        context.runtime.machine,
        context.runtime.platform,
        repr(probe.interpreter),
        str(probe.installed()),
        "distributions",
        *_distributions(context.runtime.path),
    )
    package = pathlib.Path(__file__).resolve().parent.parent
    for source in sorted(package.rglob("*.py")):
        total.add(source.relative_to(package).as_posix(), source.read_bytes())


def _distributions(path: cabc.Iterable[str]) -> list[str]:
    """Name every installed distribution with its version, without reading each."""
    found: set[str] = set()
    for entry in path:
        directory = pathlib.Path(entry or ".")
        if directory.is_dir():
            found.update(
                child.name
                for child in directory.iterdir()
                if child.suffix in {".dist-info", ".egg-info", ".pth"}
            )
    return sorted(found)


def _add_names(total: Digest, repository: pathlib.Path) -> None:
    """Add the directory names that change what Skylos makes of a file."""
    names = [part for part in repository.parts[:-1] if part in _TELLING_NAMES]
    if repository.name in _TELLING_NAMES:
        names.append(repository.name)
    total.add("names", *names)
    # Skylos names modules after the unbroken chain of packages above them.
    chain = itertools.takewhile(
        lambda directory: (directory / "__init__.py").exists(),
        (repository, *repository.parents),
    )
    total.add("packages", *(directory.name for directory in chain))


def _add_ancestors(total: Digest, repository: pathlib.Path) -> None:
    """Add what Skylos looks for above the checkout, and how far above."""
    for depth, parent in enumerate(repository.parents):
        refuse_synced_config(parent)
        _refuse_workspace(parent)
        # Keyed as a precaution: Skylos reads evidence from its analysis root.
        add_evidence(total, parent, f"above {depth}")
        # Module names come from the chain of packages.
        if (parent / "__init__.py").is_file():
            total.add("above", str(depth), (parent / "__init__.py").read_bytes())


def _refuse_workspace(directory: pathlib.Path) -> None:
    """Refuse a manifest that can move the analysis root above the checkout."""
    if any((directory / name).exists() for name in _WORKSPACES):
        msg = "a workspace manifest lies above the checkout"
        raise NotReusable(msg)


def _add_feedback(total: Digest, environment: cabc.Mapping[str, str]) -> None:
    """Add the user's Skylos feedback, which tunes its heuristics."""
    feedback = pathlib.Path(environment["HOME"], ".skylos", "feedback.json")
    if feedback.exists():
        total.add("feedback", feedback.read_bytes())
