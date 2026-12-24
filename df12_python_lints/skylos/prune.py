"""Find Skylos exceptions that no longer hide a finding.

An exception outlives its cause without anyone noticing: the code changes, or
another rule starts to cover it, and the entry stays as a hole in the gate.
Skylos alone decides what is dead. This module only compares its reports for
the same tree under different sets of exceptions:

1. With every exception that names a symbol removed, a name that matches no
   finding is a *candidate*.
2. With only the candidates removed, a finding means one of them was needed
   after all. One scan is not proof, because an exception on a class can change
   how Skylos treats its methods. The candidates that match the finding are
   restored and the scan is repeated until it is clean.

Only names are judged. A rule that selects by decorator, base class or parent
stays in place for every scan and is reported as not judged.
"""

from __future__ import annotations

import collections.abc as cabc
import dataclasses as dc
import fnmatch
import itertools
import json
import typing as typ

from df12_python_lints._errors import ToolConfigError, ToolExecutionError

if typ.TYPE_CHECKING:
    import tomlkit

ENTRY_POINTS = "tool.skylos.dead_code.entrypoints"
WHITELIST = "tool.skylos.whitelist"
_FINDINGS_PREFIX = "unused_"
_NAME_KEYS = ("full_name", "name", "simple_name")


@dc.dataclass(frozen=True, slots=True, order=True)
class Exemption:
    """One name that an exception exempts.

    Attributes
    ----------
    rule : int | None
        Index of the entry-point rule, or ``None`` for a whitelist entry.
    pattern : str
        The name as written, which Skylos matches with ``fnmatch``.
    """

    rule: int | None
    pattern: str

    def __str__(self) -> str:
        """Name the entry the way the manifest spells it."""
        if self.rule is None:
            return f"{WHITELIST}: {self.pattern}"
        return f"{ENTRY_POINTS}[{self.rule}]: {self.pattern}"

    def matches(self, finding: Finding) -> bool:
        """Say whether this name could be what hides ``finding``.

        Examples
        --------
        >>> finding = frozenset({"pkg.core.Handler.on_event", "on_event"})
        >>> Exemption(None, "on_*").matches(finding)
        True
        >>> Exemption(0, "pkg.core.Handler").matches(finding)
        False
        """
        return any(fnmatch.fnmatchcase(name, self.pattern) for name in finding)


type Finding = frozenset[str]
type Scan = cabc.Callable[[frozenset[Exemption]], tuple[Finding, ...]]


def collect(
    skylos: cabc.Mapping[str, typ.Any],
) -> tuple[frozenset[Exemption], tuple[int, ...]]:
    """List the exempted names, and the rules that name nothing.

    Parameters
    ----------
    skylos : collections.abc.Mapping[str, typing.Any]
        A ``[tool.skylos]`` table that ``validate_native`` accepted.

    Returns
    -------
    tuple[frozenset[Exemption], tuple[int, ...]]
        Every name to judge, and the indexes of the rules that cannot be.

    Examples
    --------
    >>> rules = [{"full_name": ["a.b"]}, {"decorator": "app.route"}]
    >>> names, unjudged = collect({"dead_code": {"entrypoints": rules}})
    >>> [str(name) for name in names], unjudged
    (['tool.skylos.dead_code.entrypoints[0]: a.b'], (1,))
    """
    whitelist = skylos.get("whitelist", {})
    names = {*whitelist.get("names", ()), *whitelist.get("documented", {})}
    found = {Exemption(None, name) for name in names}
    unjudged: list[int] = []
    for index, rule in enumerate(skylos.get("dead_code", {}).get("entrypoints", ())):
        key = _name_key(rule)
        if key is None:
            unjudged.append(index)
        else:
            found.update(Exemption(index, name) for name in _as_list(rule[key]))
    return frozenset(found), tuple(unjudged)


def find_stale(names: frozenset[Exemption], scan: Scan) -> frozenset[Exemption]:
    """Return the names whose removal leaves the scan clean.

    Parameters
    ----------
    names : frozenset[Exemption]
        Every name to judge.
    scan : Scan
        Scans the tree with the given names removed from the manifest.

    Returns
    -------
    frozenset[Exemption]
        Names that hide nothing, confirmed by a clean scan without them.

    Raises
    ------
    ToolConfigError
        If the gate already has findings, so there is no clean state to keep.
    """
    if not names:
        return names
    if scan(frozenset()):
        msg = "the gate has findings: make `df12-skylos check` pass before pruning"
        raise ToolConfigError(msg)
    stale = _without_needed(names, scan(names))
    while stale:
        findings = scan(stale)
        if not findings:
            break
        kept = _without_needed(stale, findings)
        # A finding that no candidate names cannot be traced to one of them, so
        # none of them has been shown to be safe to remove.
        stale = kept if kept < stale else frozenset()
    return stale


def _without_needed(
    names: frozenset[Exemption], findings: cabc.Iterable[Finding]
) -> frozenset[Exemption]:
    """Drop every name that matches one of ``findings``."""
    reported = tuple(findings)
    return frozenset(
        name for name in names if not any(name.matches(item) for item in reported)
    )


def parse_report(text: str) -> tuple[Finding, ...]:
    """Read the names of every finding in a native JSON report.

    Raises
    ------
    ToolExecutionError
        If the text is not a report, or it records an incomplete analysis.

    Examples
    --------
    >>> report = '{"unused_functions": [{"full_name": "a.f", "simple_name": "f"}]}'
    >>> [sorted(names) for names in parse_report(report)]
    [['a.f', 'f']]
    """
    try:
        report = json.loads(text)
    except json.JSONDecodeError as error:
        msg = f"skylos did not write a JSON report: {error}"
        raise ToolExecutionError(msg) from error
    if not isinstance(report, dict) or report.get("analysis_errors"):
        msg = "skylos reported an incomplete analysis; run `df12-skylos check`"
        raise ToolExecutionError(msg)
    findings = itertools.chain.from_iterable(
        items
        for category, items in report.items()
        if category.startswith(_FINDINGS_PREFIX)
    )
    return tuple(_finding(item) for item in findings)


def _finding(item: cabc.Mapping[str, object]) -> Finding:
    """Collect the spellings of one reported symbol's name."""
    return frozenset(str(item[key]) for key in _NAME_KEYS if item.get(key))


def remove(document: tomlkit.TOMLDocument, names: cabc.Set[Exemption]) -> None:
    """Remove ``names`` from a parsed manifest, with any entry left empty."""
    skylos: typ.Any = document["tool"]["skylos"]
    _remove_from_whitelist(skylos, {n.pattern for n in names if n.rule is None})
    _remove_from_rules(skylos, [n for n in names if n.rule is not None])


def _remove_from_whitelist(skylos: typ.Any, patterns: set[str]) -> None:  # ruff: ignore[any-type] - tomlkit container.
    """Remove whitelist entries from both native tables."""
    whitelist = skylos.get("whitelist", {})
    for table in ("names", "documented"):
        entries = whitelist.get(table)
        if entries is None or patterns.isdisjoint(entries):
            continue
        for pattern in patterns.intersection(entries):
            _discard(entries, pattern)
        if not entries:
            del whitelist[table]


def _discard(entries: typ.Any, pattern: str) -> None:  # ruff: ignore[any-type] - tomlkit container.
    """Remove one name from an array or a table of reasons."""
    if isinstance(entries, cabc.MutableMapping):
        del entries[pattern]
    else:
        entries.remove(pattern)


def _remove_from_rules(skylos: typ.Any, names: cabc.Sequence[Exemption]) -> None:  # ruff: ignore[any-type] - tomlkit container.
    """Remove names from their rules, last rule first so that indexes hold."""
    if not names:
        return
    rules = skylos["dead_code"]["entrypoints"]
    by_rule: dict[int, set[str]] = {}
    for name in names:
        by_rule.setdefault(typ.cast("int", name.rule), set()).add(name.pattern)
    for index in sorted(by_rule, reverse=True):
        if _strip_rule(rules[index], by_rule[index]):
            del rules[index]
    if not rules:
        del skylos["dead_code"]["entrypoints"]


def _strip_rule(rule: typ.Any, patterns: cabc.Set[str]) -> bool:  # ruff: ignore[any-type] - tomlkit container.
    """Remove names from one rule; return whether it then names nothing."""
    key = typ.cast("str", _name_key(rule))
    if patterns >= set(_as_list(rule[key])):
        return True
    for pattern in patterns:
        rule[key].remove(pattern)
    return False


def _name_key(rule: cabc.Mapping[str, object]) -> str | None:
    """Return the selector that names symbols; the qualified one is stricter."""
    return next((key for key in ("full_name", "name") if rule.get(key)), None)


def _as_list(value: str | cabc.Iterable[str]) -> list[str]:
    """Return a string-or-array selector as a list."""
    return [value] if isinstance(value, str) else list(value)
