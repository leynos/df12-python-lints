"""Coverage and trace files do not count as use (ADR 004), with real Skylos."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import typing as typ

import pytest
from skylos_reuse_support import make_checkout
from skylos_support import PIN

from df12_python_lints._runtime import Streams
from df12_python_lints.skylos import backend, commands
from df12_python_lints.skylos.backend import BackendProbe
from df12_python_lints.skylos.context import SkylosContext

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

pytestmark = pytest.mark.skipif(
    backend.installed_version() != PIN,
    reason=f"needs skylos {PIN} (install the skylos extra)",
)

_DEAD = "def never_called() -> None: ...\n"


def _coverage_data(module: pathlib.Path, path: pathlib.Path) -> None:
    """Record line 1 of ``module`` as executed, as an import would."""
    with contextlib.closing(sqlite3.connect(path)) as data:
        data.execute("CREATE TABLE file (id integer, path text)")
        data.execute("CREATE TABLE line_bits (file_id integer, numbits blob)")
        data.execute("INSERT INTO file VALUES (1, ?)", (str(module),))
        data.execute("INSERT INTO line_bits VALUES (1, ?)", (bytes([0b10]),))
        data.commit()


def _trace_data(module: pathlib.Path, path: pathlib.Path) -> None:
    """Record a call of the function in ``module``."""
    call = {"file": str(module), "function": "never_called", "line": 1}
    path.write_text(json.dumps({"calls": [call]}), encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "write"),
    [(".coverage", _coverage_data), (".skylos_trace", _trace_data)],
)
def test_recorded_execution_does_not_hide_dead_code(
    tmp_path: pathlib.Path,
    name: str,
    write: cabc.Callable[[pathlib.Path, pathlib.Path], None],
) -> None:
    """A local test run cannot pass what a fresh checkout reports."""
    made = make_checkout(tmp_path)
    made.write("pkg/core.py", _DEAD)
    repository = made.repository.resolve()
    write(repository / "pkg/core.py", repository / name)
    context = SkylosContext(
        repository=repository,
        environment=made.environment,
        probe=BackendProbe.detect(),
    )
    out = io.StringIO()

    code = commands.run_check(context, Streams(out, io.StringIO()))

    assert code == 1, f"expected {name} to hide nothing"
    assert "never_called" in out.getvalue(), "expected the finding to be named"
