"""The ``check``, ``validate-config``, ``allow`` and ``prune`` operations.

Each function takes an explicit :class:`~.context.SkylosContext`, writes to the
streams it is given, and returns the documented exit status: ``0`` for a
completed clean gate (or a valid configuration), ``1`` for blocking findings,
``2`` for invalid configuration or a failed analysis. Where native Skylos
cannot distinguish the causes of ``2`` the limitation is reported rather than
guessed from prose.
"""

from __future__ import annotations

import logging
import tomllib
import typing as typ

from df12_python_lints._errors import ToolConfigError, describe
from df12_python_lints._log import failure
from df12_python_lints._manifest import edit_manifest

from . import prune, removal, reuse, trial
from .allow import record_whitelist_entry
from .backend import build_command, classify, scan_environment, verify_backend
from .config import validate_native
from .settings import ScanSettings, load_scan_settings

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import tomlkit

    from df12_python_lints._runtime import Streams

    from .context import SkylosContext

_LOG = logging.getLogger("df12_python_lints.skylos")
EXIT_OK = 0
EXIT_BLOCKING = 1
EXIT_ERROR = 2
ALLOW_HINT = "df12-skylos allow --symbol '<name>' --reason '<why this stays>'"
PRUNE_HINT = "df12-skylos prune --write"


def _read_manifest(context: SkylosContext) -> str:
    """Return the manifest's text.

    Raises
    ------
    ToolConfigError
        If the manifest is unreadable.
    """
    try:
        return context.pyproject.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        msg = f"cannot read {context.pyproject}: {error}"
        raise ToolConfigError(msg) from error


def load_policy(
    context: SkylosContext, text: str | None = None
) -> tuple[ScanSettings, tuple[str, ...]]:
    """Read and fully validate the manifest without touching the backend.

    Parameters
    ----------
    context : SkylosContext
        The run context.
    text : str | None
        The manifest's text when the caller has already read it, so that one
        operation never mixes two versions of the file.

    Returns
    -------
    tuple[ScanSettings, tuple[str, ...]]
        The execution metadata and the advisory warnings.

    Raises
    ------
    ToolConfigError
        If the manifest is unreadable or any consumed table is invalid.
    """
    data = _parse_manifest(context, _read_manifest(context) if text is None else text)
    return _validate_policy(context, data)


def _parse_manifest(context: SkylosContext, text: str) -> dict[str, typ.Any]:
    """Parse the manifest's text.

    Raises
    ------
    ToolConfigError
        If it is not TOML.
    """
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        msg = f"cannot read {context.pyproject}: {error}"
        raise ToolConfigError(msg) from error


def _validate_policy(
    context: SkylosContext, data: dict[str, typ.Any]
) -> tuple[ScanSettings, tuple[str, ...]]:
    """Validate every consumed table of a parsed manifest."""
    warnings = validate_native(data)
    return load_scan_settings(data, repository=context.repository), warnings


def _warn(warnings: cabc.Iterable[str], streams: Streams) -> None:
    """Print advisory warnings to the diagnostic stream."""
    for warning in warnings:
        print(f"warning: {warning}", file=streams.err)


def run_validate_config(context: SkylosContext, streams: Streams) -> int:
    """Validate the configuration; invoke nothing, install nothing, edit nothing.

    Returns
    -------
    int
        ``0`` when valid, ``2`` otherwise.
    """
    try:
        settings, warnings = load_policy(context)
    except ToolConfigError as error:
        failure("validate-config", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    _warn(warnings, streams)
    print(
        f"skylos configuration valid: roots {', '.join(settings.roots)}; "
        f"scan needs Python {settings.python_text}+",
        file=streams.out,
    )
    return EXIT_OK


def run_check(
    context: SkylosContext, streams: Streams, *, use_cache: bool = True
) -> int:
    """Validate, verify the backend, then run the native gate at most once.

    A clean verdict is reused while nothing the scan reads has changed.

    Parameters
    ----------
    context : SkylosContext
        The run context.
    streams : Streams
        Where the report and diagnostics go.
    use_cache : bool
        ``False`` scans even when a clean verdict is stored.

    Returns
    -------
    int
        ``0`` clean, ``1`` blocking findings, ``2`` invalid configuration or a
        failed analysis.
    """
    try:
        data = _parse_manifest(context, _read_manifest(context))
        settings, warnings = _validate_policy(context, data)
        backend = verify_backend(settings, context.probe)
        verdict = reuse.locate(context, settings, data["tool"]["skylos"])
        decision = _reuse_decision(verdict, use_cache=use_cache)
        _note_reuse(verdict, decision)
        if decision == "hit":
            _warn(warnings, streams)
            return _report_reused(backend, streams)
        # Before the scan, so that one which fails or dies leaves no old pass.
        verdict.forget()
        outcome = None
        try:
            outcome = _scan(context, settings, warnings, streams)
        finally:
            # An overlapping scan of the same inputs may have recorded a pass.
            if outcome != "clean":
                verdict.forget()
    except ToolConfigError as error:
        failure("check", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    _LOG.info(
        "check backend=%s outcome=%s",
        backend.split(" under", maxsplit=1)[0].replace(" ", "-"),
        outcome,
    )
    if outcome == "clean":
        verdict.record_clean()
    if outcome == "blocking":
        print(
            f"Remove the dead code, or record a considered exception:\n  {ALLOW_HINT}",
            file=streams.out,
        )
        return EXIT_BLOCKING
    print(f"skylos gate passed ({backend})", file=streams.out)
    return EXIT_OK


def _reuse_decision(
    verdict: reuse.Verdict | reuse.Unavailable, *, use_cache: bool
) -> typ.Literal["unavailable", "bypass", "hit", "miss"]:
    """Decide whether a stored pass answers this check; change nothing."""
    if isinstance(verdict, reuse.Unavailable):
        return "unavailable"
    if not use_cache:
        return "bypass"
    return "hit" if verdict.is_clean() else "miss"


def _note_reuse(verdict: reuse.Verdict | reuse.Unavailable, decision: str) -> None:
    """Log the decision, and freshen a marker that is about to answer."""
    if isinstance(verdict, reuse.Unavailable):
        _LOG.info("reuse outcome=%s reason=%r", decision, verdict.reason)
        return
    _LOG.info("reuse outcome=%s", decision)
    if decision == "hit":
        verdict.mark_used()


def _scan(
    context: SkylosContext,
    settings: ScanSettings,
    warnings: cabc.Iterable[str],
    streams: Streams,
) -> str:
    """Run the native gate, pass its report through and classify it."""
    result = context.runner(
        build_command(context.probe.executable, context.pyproject, settings),
        context.repository,
        scan_environment(context.environment),
        context.timeout_seconds,
    )
    _warn(warnings, streams)
    # Native findings and logs are the report; pass them through untouched.
    print(result.stdout, end="", file=streams.out)
    print(result.stderr, end="", file=streams.err)
    return classify(result)


def _report_reused(backend: str, streams: Streams) -> int:
    """Say that no scan ran, and how to force one."""
    _LOG.info("check outcome=reused")
    print(
        f"skylos gate passed ({backend}): stored clean result reused; "
        "--no-cache scans again",
        file=streams.out,
    )
    return EXIT_OK


def run_allow(
    context: SkylosContext, *, symbol: str, reason: str, streams: Streams
) -> int:
    """Record one documented whitelist exception.

    Returns
    -------
    int
        ``0`` once recorded, ``2`` when the request or manifest is invalid;
        an invalid request never modifies the manifest.
    """
    try:
        outcome = record_whitelist_entry(
            context.pyproject, symbol=symbol, reason=reason
        )
    except ToolConfigError as error:
        failure("allow", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    verb = {
        "added": "recorded",
        "updated": "updated the reason of",
        "unchanged": "kept",
    }
    print(f"{verb[outcome]} documented Skylos exception for {symbol}", file=streams.out)
    return EXIT_OK


def run_prune(context: SkylosContext, *, write: bool, streams: Streams) -> int:
    """List the exceptions that hide nothing, or remove them.

    Returns
    -------
    int
        ``0`` when none is stale, or once ``write`` removed them; ``1`` when
        stale exceptions are listed; ``2`` for invalid configuration, a gate
        that already has findings, or a failed analysis.
    """
    try:
        text = _read_manifest(context)
        settings, _ = load_policy(context, text)
        verify_backend(settings, context.probe)
        names, unjudged = prune.collect(tomllib.loads(text)["tool"]["skylos"])
        stale = prune.find_stale(
            names, lambda removed: trial.scan_without(context, settings, text, removed)
        )
        if stale and write:
            _write_pruned(context, text, stale)
    except ToolConfigError as error:
        failure("prune", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    _report_unjudged(unjudged, streams)
    return _report_stale(stale, write=write, streams=streams)


def _report_unjudged(unjudged: cabc.Iterable[int], streams: Streams) -> None:
    """Name the rules that were left alone because they name no symbol."""
    for index in unjudged:
        print(
            f"not judged: {prune.ENTRY_POINTS}[{index}] names no symbol",
            file=streams.err,
        )


def _report_stale(
    stale: cabc.Set[prune.Exemption], *, write: bool, streams: Streams
) -> int:
    """Print the outcome of a prune and return its exit status."""
    if not stale:
        print("every Skylos exception judged still hides a finding", file=streams.out)
        return EXIT_OK
    for line in sorted(str(name) for name in stale):
        print(line, file=streams.out)
    count = f"{len(stale)} exempted name{'s' if len(stale) > 1 else ''}"
    if write:
        print(f"removed {count} that hid nothing", file=streams.out)
        return EXIT_OK
    print(f"stale: {count}; remove with:\n  {PRUNE_HINT}", file=streams.out)
    return EXIT_BLOCKING


def _write_pruned(
    context: SkylosContext, text: str, stale: cabc.Set[prune.Exemption]
) -> None:
    """Remove ``stale`` from the manifest, unless it changed during the scans.

    Raises
    ------
    ToolConfigError
        If the manifest is no longer the one that was judged.
    """
    judged = tomllib.loads(text)

    def edit(document: tomlkit.TOMLDocument) -> bool:
        """Apply the removal inside the locked transaction."""
        if document.unwrap() != judged:
            msg = f"{context.pyproject} changed during the scans; run prune again"
            raise ToolConfigError(msg)
        removal.remove(document, stale)
        return True

    edit_manifest(context.pyproject, edit, extra="skylos")
