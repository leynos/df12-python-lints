"""Further inputs of a reused verdict, the store's rules, and the whole command."""

from __future__ import annotations

import hashlib
import logging
import os
import pathlib
import re
import tempfile
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from skylos_reuse_support import Checkout, make_checkout
from skylos_support import PIN

from df12_python_lints.skylos import backend, cli, reuse, scan_inputs

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_REUSED = "stored clean result reused"
_USED = "def used() -> None: ...\n\n\nused()\n"
_GUIDE = pathlib.Path(__file__).resolve().parent.parent / "docs" / "users-guide.md"
_BY_PATH = """
[[tool.skylos.dead_code.entrypoints]]
reason = "called by the host"
full_name = "pkg.core.used"
path = "*/pkg/core.py"
"""


@pytest.fixture
def checkout(tmp_path: pathlib.Path) -> Checkout:
    """Return a checkout, two levels down, with one stored clean verdict."""
    made = make_checkout(tmp_path / "outer" / "inner")
    assert made.check()[0] == 0, "expected the first scan to pass"
    assert made.scans() == 1, "expected the first check to scan"
    return made


def _new_distribution(checkout: Checkout, patch: pytest.MonkeyPatch) -> None:
    """Install another distribution."""
    site = checkout.base / "site"
    (site / "extra-1.0.dist-info").mkdir(parents=True)
    patch.syspath_prepend(str(site))


def _other_package_source(checkout: Checkout, patch: pytest.MonkeyPatch) -> None:
    """Run other code of this package."""
    package = checkout.base / "package"
    (package / "skylos").mkdir(parents=True)
    (package / "changed.py").write_text("A = 1\n", encoding="utf-8")
    patch.setattr(scan_inputs, "__file__", str(package / "skylos" / "scan.py"))


def _other_seed(_: Checkout, patch: pytest.MonkeyPatch) -> None:
    """Scan under another hash seed."""
    patch.setattr(scan_inputs, "SCAN_HASH_SEED", "9")


def _other_machine(_: Checkout, patch: pytest.MonkeyPatch) -> None:
    """Run on another architecture."""
    patch.setattr(scan_inputs.platform, "machine", lambda: "other")


def _coverage_above(checkout: Checkout, _: pytest.MonkeyPatch) -> None:
    """Leave coverage data where a workspace above would read it."""
    (checkout.repository.parent / ".coverage").write_bytes(b"data")


def _global_exclude(checkout: Checkout, _: pytest.MonkeyPatch) -> None:
    """Hide an untracked file with the user's global exclude file."""
    ignore = pathlib.Path(checkout.environment["HOME"], ".config", "git", "ignore")
    ignore.parent.mkdir(parents=True)
    ignore.write_text("web/\n", encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [
        _new_distribution,
        _other_package_source,
        _other_seed,
        _other_machine,
        _coverage_above,
    ],
)
def test_a_changed_surrounding_is_scanned_again(
    checkout: Checkout,
    monkeypatch: pytest.MonkeyPatch,
    change: cabc.Callable[[Checkout, pytest.MonkeyPatch], None],
) -> None:
    """Inputs beyond the checkout's files invalidate too."""
    change(checkout, monkeypatch)
    checkout.check()
    assert checkout.scans() == 2, "expected a changed input to be scanned"


def test_a_global_exclude_counts(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file list is keyed, so the user's exclusions are too."""
    checkout.write("web/extra.html", "<p>untracked</p>\n")
    _global_exclude(checkout, monkeypatch)
    checkout.check()
    assert checkout.scans() == 1, "an excluded file is not an input"
    pathlib.Path(checkout.environment["HOME"], ".config", "git", "ignore").unlink()
    checkout.check()
    assert checkout.scans() == 2, "expected the longer list to be scanned"


def test_a_package_marker_that_moves_up_is_scanned_again(checkout: Checkout) -> None:
    """How far above a file lies decides how Skylos names modules."""
    near = checkout.repository.parent / "__init__.py"
    near.touch()
    checkout.check()
    near.rename(checkout.repository.parent.parent / "__init__.py")
    checkout.check()
    assert checkout.scans() == 3, "expected the moved marker to be scanned"


def test_packages_of_other_names_do_not_share(tmp_path: pathlib.Path) -> None:
    """A checkout that is a package is judged under its own name."""
    for name in ("one", "two"):
        made = make_checkout(tmp_path, name)
        made.write("__init__.py", "")
        made.check()
        assert made.scans() == 1, f"expected {name} to be scanned"


@pytest.mark.parametrize(("rule", "scans"), [("", 0), (_BY_PATH, 1)])
def test_a_rule_that_selects_by_path_keeps_a_verdict_to_its_checkout(
    tmp_path: pathlib.Path, rule: str, scans: int
) -> None:
    """Equal content elsewhere may match such a rule differently."""
    results = []
    for name in ("one", "two"):
        made = make_checkout(tmp_path, name)
        text = (made.repository / "pyproject.toml").read_text(encoding="utf-8")
        made.write("pyproject.toml", text + rule)
        made.check()
        results.append(made.scans())
    assert results == [1, scans], "unexpected sharing between checkouts"


def test_without_a_home_every_check_scans(checkout: Checkout) -> None:
    """Skylos would find a home this key could not see."""
    del checkout.environment["HOME"]
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_a_store_that_cannot_be_cleared_is_not_trusted(checkout: Checkout) -> None:
    """A marker that cannot be removed must not answer."""
    checkout.store.chmod(0o500)
    try:
        _, out = checkout.check()
    finally:
        checkout.store.chmod(0o700)
    assert _REUSED not in out, "expected a scan"
    assert checkout.scans() == 2, "expected a scan"


def test_a_reused_verdict_is_kept_ahead_of_unused_ones(checkout: Checkout) -> None:
    """A hit freshens the marker that pruning sorts by."""
    (entry,) = checkout.store.iterdir()
    os.utime(entry, (0, 0))
    checkout.check()
    assert entry.stat().st_mtime > 0, "expected the hit to freshen the marker"


def test_a_failed_write_leaves_nothing_behind(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marker is written whole or not at all."""
    made = make_checkout(tmp_path)

    def refuse(*_: object) -> None:
        """Stand in for a replacement that fails."""
        msg = "refused"
        raise PermissionError(msg)

    monkeypatch.setattr(pathlib.Path, "replace", refuse)
    assert made.check()[0] == 0, "a store failure must not fail the gate"
    assert not list(made.store.iterdir()), "expected no partial marker"


def test_each_decision_is_logged(
    checkout: Checkout, caplog: pytest.LogCaptureFixture
) -> None:
    """Miss, hit, bypass and refusal can each be told apart."""
    caplog.set_level(logging.INFO, logger="df12_python_lints.skylos")
    checkout.write("pkg/core.py", "A = 1\n")
    checkout.check()
    checkout.check()
    checkout.check(use_cache=False)
    checkout.environment["CI"] = "true"
    checkout.check()
    found = re.findall(r"reuse outcome=(\w+)", caplog.text)
    assert found == ["miss", "hit", "bypass", "unavailable"], caplog.text


_OPERATIONS = st.lists(
    st.tuples(
        st.sampled_from(["edit", "record", "record-stale", "forget"]),
        st.integers(min_value=0, max_value=3),
    ),
    max_size=20,
)


def _name(value: int) -> str:
    """Name the marker of one state of the inputs."""
    return hashlib.sha256(bytes([value])).hexdigest()


class _Model:
    """A store and what it ought to hold."""

    def __init__(self, store: pathlib.Path) -> None:
        """Start with inputs in state 0 and nothing recorded."""
        self.store = store
        self.current = 0
        self.recorded: set[int] = set()

    def apply(self, operation: str, value: int) -> None:
        """Do one operation on the store, and the same on the model."""
        before = self.current
        verdict = reuse.Verdict(self.store / _name(before), lambda: _name(self.current))
        if operation in {"edit", "record-stale"}:
            self.current = value
        if operation == "forget":
            verdict.forget()
            self.recorded.discard(before)
        elif operation != "edit":
            verdict.record_clean()
            self.recorded.update({before} & {self.current})

    def clean(self) -> set[int]:
        """Say which states the store answers clean for."""
        return {
            state
            for state in range(4)
            if reuse.Verdict(self.store / _name(state), str).is_clean()
        }


@settings(max_examples=40, deadline=None)
@given(_OPERATIONS)
def test_only_inputs_recorded_as_they_held_are_clean(
    operations: list[tuple[str, int]],
) -> None:
    """The store never answers clean for inputs it was not given."""
    with tempfile.TemporaryDirectory() as directory:
        model = _Model(pathlib.Path(directory))
        for operation, value in operations:
            model.apply(operation, value)
            assert model.clean() == model.recorded, "unexpected verdict"


def test_the_users_guide_shows_what_a_reused_result_prints(
    checkout: Checkout,
) -> None:
    """The example in the guide is the command's own output."""
    guide = _GUIDE.read_text(encoding="utf-8")
    example = guide.split("<!-- example: skylos-reused-result -->")[1]
    assert checkout.check()[1] == example.split("```text\n")[1].split("```")[0]


@pytest.mark.skipif(
    backend.installed_version() != PIN,
    reason=f"needs skylos {PIN} (install the skylos extra)",
)
def test_the_command_reuses_forces_and_reports(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Through the real entry point and the real Skylos."""
    made = make_checkout(tmp_path)
    made.write("pkg/core.py", _USED)
    for variable in [n for n in os.environ if n.startswith("SKYLOS_")] + ["CI"]:
        monkeypatch.delenv(variable, raising=False)
    for variable, value in made.environment.items():
        monkeypatch.setenv(variable, value)

    def check(*flags: str) -> tuple[int, str]:
        """Run the command line."""
        code = cli.main(["check", "--repository", str(made.repository), *flags])
        return code, capsys.readouterr().out

    assert check()[0] == 0, "expected the first scan to pass"
    assert _REUSED in check()[1], "expected the second run to reuse it"
    assert _REUSED not in check("--no-cache")[1], "expected a forced scan"
    made.write("pkg/core.py", f"def planted() -> None: ...\n\n\n{_USED}")
    code, out = check()
    assert code == 1, "expected the planted finding to block"
    assert "planted" in out, "expected the finding to be named"
