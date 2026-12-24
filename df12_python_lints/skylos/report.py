"""Parsing of the native Skylos JSON report into the names it reports.

This is the only module that knows the shape of that report. Each finding is
reduced to the spellings of one symbol's name, which is all that deciding
whether an exception hides it needs.
"""

from __future__ import annotations

import itertools
import json
import typing as typ

from df12_python_lints._errors import ToolExecutionError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_FINDINGS_PREFIX = "unused_"
_NAME_KEYS = ("full_name", "name", "simple_name")

type Finding = frozenset[str]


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
