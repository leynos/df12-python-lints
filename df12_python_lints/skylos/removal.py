"""Comment-preserving removal of exempted names from a parsed manifest.

Which names to remove is decided in :mod:`.prune`. This module only edits the
``tomlkit`` document, and drops any rule or table that is left empty.
"""

from __future__ import annotations

import collections
import collections.abc as cabc
import tomllib
import typing as typ

from df12_python_lints._errors import ToolConfigError

from .prune import ENTRY_POINTS, Exemption, as_list, collect, name_key

if typ.TYPE_CHECKING:
    import tomlkit


def remove(document: tomlkit.TOMLDocument, names: cabc.Set[Exemption]) -> None:
    """Remove ``names`` from a parsed manifest, with any entry left empty.

    Raises
    ------
    ToolConfigError
        If the document still holds one of them. ``tomlkit`` merges an array of
        tables that is written in several places into a copy, and deleting a
        rule from that copy does not reach the document.
    """
    skylos: typ.Any = document["tool"]["skylos"]
    present, _ = collect(skylos)
    expected = _patterns(present - names)
    _remove_from_whitelist(skylos, {n.pattern for n in names if n.rule is None})
    _remove_from_rules(skylos, [n for n in names if n.rule is not None])
    written = tomllib.loads(document.as_string())
    if _patterns(collect(written["tool"]["skylos"])[0]) != expected:
        msg = (
            f"cannot edit {ENTRY_POINTS}: its rules are split by other tables; "
            "move them next to each other and run prune again"
        )
        raise ToolConfigError(msg)


def _patterns(names: cabc.Iterable[Exemption]) -> collections.Counter[str]:
    """Count the names, whose rule numbers change when a rule is removed."""
    return collections.Counter(name.pattern for name in names)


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
        _discard_all(entries, pattern)


def _discard_all(array: cabc.MutableSequence[str], pattern: str) -> None:
    """Remove every copy of a name, since any one left would still hide it."""
    while pattern in array:
        array.remove(pattern)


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
    key = typ.cast("str", name_key(rule))
    if patterns >= set(as_list(rule[key])):
        return True
    for pattern in patterns:
        _discard_all(rule[key], pattern)
    return False
