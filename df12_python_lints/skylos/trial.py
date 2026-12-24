"""Trial scans of the tree under a temporary manifest.

This is the only module of ``prune`` that writes files, and it writes them
outside the repository. The real manifest is never touched here.
"""

from __future__ import annotations

import pathlib
import tempfile
import typing as typ

from df12_python_lints._manifest import load_tomlkit

from .backend import build_command, classify, scan_environment
from .removal import remove
from .report import parse_report

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from .context import SkylosContext
    from .prune import Exemption
    from .report import Finding
    from .settings import ScanSettings


def scan_without(
    context: SkylosContext,
    settings: ScanSettings,
    text: str,
    removed: cabc.Set[Exemption],
) -> tuple[Finding, ...]:
    """Scan the tree under a temporary manifest that lacks ``removed``."""
    with tempfile.TemporaryDirectory(prefix="df12-skylos-") as directory:
        manifest = pathlib.Path(directory, "pyproject.toml")
        manifest.write_text(
            _text_without(text, removed) if removed else text, encoding="utf-8"
        )
        result = context.runner(
            build_command(context.probe.executable, manifest, settings, report=True),
            context.repository,
            scan_environment(context.environment),
            context.timeout_seconds,
        )
    classify(result)
    return parse_report(result.stdout)


def _text_without(text: str, names: cabc.Set[Exemption]) -> str:
    """Return the manifest's text with ``names`` removed."""
    document = load_tomlkit("skylos").parse(text)
    remove(document, names)
    return document.as_string()
