"""The ``check``, ``allow`` and ``install`` operations.

Each function takes an explicit :class:`~.context.RunContext`, writes to the
streams it is given, and returns the documented exit status: ``0`` for no
blocking findings, ``1`` for blocking findings, ``2`` for an invalid
invocation or configuration or a failed analysis.
"""

from __future__ import annotations

import contextlib
import logging
import pathlib
import tempfile
import typing as typ

from df12_python_lints._errors import ToolConfigError, ToolExecutionError, describe
from df12_python_lints._log import failure

from .allowlist import load_allowlist, record_allow_entry, validate_allow_request
from .detector import NeutralFiles, resolve_binary, run_detector, write_neutral_files
from .install import InstallBoundary, install_detector
from .policy import covers_a_reported_family, partition_findings
from .settings import load_settings

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from df12_python_lints._runtime import Streams

    from .context import RunContext
    from .policy import AllowEntry
    from .schema import DetectorReport, Finding

_LOG = logging.getLogger("df12_python_lints.duplication")
EXIT_OK = 0
EXIT_BLOCKING = 1
EXIT_ERROR = 2
ALLOW_HINT = (
    "df12-duplication allow --member '<path[::name]>' [--member '<path[::name]>' ...] "
    "--reason '<why this stays>'"
)


@contextlib.contextmanager
def _neutral_files() -> cabc.Generator[NeutralFiles]:
    """Own the lifecycle of the empty native configuration files for one query.

    Yields
    ------
    NeutralFiles
        Empty ``--config`` and ``--ignore-file`` files in a scratch directory
        outside the checkout, removed when the query ends.
    """
    with contextlib.ExitStack() as stack:
        try:
            scratch = stack.enter_context(
                tempfile.TemporaryDirectory(
                    prefix="df12-duplication-", ignore_cleanup_errors=True
                )
            )
            neutral = write_neutral_files(pathlib.Path(scratch))
        except OSError as error:
            msg = f"cannot prepare the scratch files for the detector: {error}"
            raise ToolExecutionError(msg) from error
        yield neutral


def run_check(context: RunContext, streams: Streams) -> int:
    """Run the blocking duplication gate.

    Returns
    -------
    int
        ``0`` when nothing blocks, ``1`` for blocking findings, ``2`` when
        the configuration is invalid or the analysis failed.
    """
    try:
        settings = load_settings(context.pyproject)
        allowlist = load_allowlist(context.pyproject)
        with _neutral_files() as neutral:
            report = run_detector(settings, context, neutral)
    except ToolConfigError as error:
        failure("check", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    blocking, allowed, unmatched = partition_findings(report.findings, allowlist)
    _LOG.info(
        "check detector=nose-%s families_total=%d families_shown=%d "
        "blocking=%d allowed=%d unmatched=%d",
        settings.version,
        report.total,
        report.shown,
        len(blocking),
        len(allowed),
        len(unmatched),
    )
    _print_diagnostics(report, unmatched, streams)
    if report.is_saturated and not blocking:
        # A capped report that shows nothing blocking cannot prove the rest is
        # clean: allowed families consume the budget, so unseen ones go
        # unchecked. Fail closed rather than pass.
        print(
            f"error: the gate cannot prove a clean scan: nose reported "
            f"{report.total} families but returned only {report.shown}. Set "
            "tool.nose.top = 0 (every family) or raise it above the total, "
            "adjudicating any newly visible families.",
            file=streams.err,
        )
        return EXIT_ERROR
    return _print_outcome(blocking, allowed, settings.version, streams)


def _print_diagnostics(
    report: DetectorReport, unmatched: cabc.Sequence[AllowEntry], streams: Streams
) -> None:
    """Report unmatched entries and report-budget saturation."""
    for entry in unmatched:
        print(
            f"allow entry ({' ~ '.join(entry.keys)}) is unmatched in this scan: "
            "ranking, the report budget, thresholds, file selection or a changed "
            "family can all cause this. Review it; it is not removed automatically.",
            file=streams.err,
        )
    if report.is_saturated:
        print(
            f"report budget saturated: nose returned {report.shown} of "
            f"{report.total} families, and allowed families consume budget "
            "places, so families beyond the budget are not enforced. Raise "
            "tool.nose.top, or set it to 0 for every family, as a reviewed "
            "policy change.",
            file=streams.err,
        )


def _print_outcome(
    blocking: cabc.Sequence[Finding],
    allowed: cabc.Sequence[Finding],
    version: str,
    streams: Streams,
) -> int:
    """Print the gate verdict and return its exit status."""
    if not blocking:
        suffix = f"; {len(allowed)} allowed by reasoned exceptions" if allowed else ""
        print(f"duplication gate passed (nose {version}){suffix}", file=streams.out)
        return EXIT_OK
    print(
        f"duplicate code: {len(blocking)} unsuppressed family/families",
        file=streams.out,
    )
    for finding in blocking:
        print(
            f"  {finding.label} ({finding.witness}, value {finding.value:.1f})",
            file=streams.out,
        )
    print(
        "Extract the shared logic into one helper, or record a considered "
        f"exception that names every location in the family:\n  {ALLOW_HINT}",
        file=streams.out,
    )
    return EXIT_BLOCKING


def _require_covered(
    findings: cabc.Sequence[Finding], keys: cabc.Sequence[str]
) -> None:
    """Refuse an exception that does not cover a whole reported family.

    Raises
    ------
    ToolConfigError
        If no reported family has every location matched by ``keys``.

    Examples
    --------
    >>> from df12_python_lints.duplication.schema import Finding, Location
    >>> found = Finding(
    ...     witness="exact",
    ...     value=1.0,
    ...     locations=(Location(file="a.py", start=1, end=2, name=None),),
    ... )
    >>> _require_covered([found], ["a.py"])
    >>> _require_covered([found], ["b.py"])
    Traceback (most recent call last):
        ...
    df12_python_lints._errors.ToolConfigError: b.py covers no reported family; \
record an exception only for duplication the detector currently reports, and \
check the key's spelling and its file glob against `df12-duplication check`
    """
    if not covers_a_reported_family(findings, keys):
        msg = (
            f"{' ~ '.join(keys)} covers no reported family; record an exception "
            "only for duplication the detector currently reports, and check the "
            "key's spelling and its file glob against `df12-duplication check`"
        )
        raise ToolConfigError(msg)


def run_allow(
    context: RunContext,
    *,
    members: cabc.Sequence[str],
    reason: str,
    streams: Streams,
) -> int:
    """Record one exception in ``[[tool.duplication_gate.allow]]``.

    The detector runs first, and the exception is recorded only when the keys
    cover every location of a family it currently reports: a misspelled key
    would otherwise be recorded as an exception that silences nothing.

    Returns
    -------
    int
        ``0`` once recorded, ``2`` if the request or manifest is invalid, the
        detector cannot run, or the keys cover no reported family; a refused
        request never modifies the manifest.
    """
    try:
        keys = validate_allow_request(members, reason)
        settings = load_settings(context.pyproject)
        with _neutral_files() as neutral:
            report = run_detector(settings, context, neutral)
        _require_covered(report.findings, keys)
        outcome = record_allow_entry(context.pyproject, members=keys, reason=reason)
    except ToolConfigError as error:
        failure("allow", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    verb = {
        "added": "recorded",
        "updated": "updated the reason of",
        "unchanged": "kept",
    }
    covered = " ~ ".join(dict.fromkeys(members))
    print(f"{verb[outcome]} duplication exception for {covered}", file=streams.out)
    return EXIT_OK


def run_install(
    context: RunContext, *, boundary: InstallBoundary, streams: Streams
) -> int:
    """Install the detector pinned by ``[tool.nose].version``.

    Returns
    -------
    int
        ``0`` once a verified binary is in place, ``2`` otherwise.
    """
    try:
        settings = load_settings(context.pyproject)
        install_detector(context, version=settings.version, boundary=boundary)
    except ToolConfigError as error:
        failure("install", error)
        print(describe(error), file=streams.err)
        return EXIT_ERROR
    return EXIT_OK


def describe_detector(context: RunContext) -> str:
    """Return the verified detector version line, for diagnostics.

    Raises
    ------
    ToolConfigError
        If the settings are invalid or the detector is missing or wrong.
    """
    settings = load_settings(context.pyproject)
    binary = resolve_binary(settings, context)
    return f"nose {settings.version} at {binary}"
