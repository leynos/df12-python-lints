"""The store of reused verdicts: what is kept, dropped and never written."""

from __future__ import annotations

import hashlib
import os
import pathlib
import tempfile
import typing as typ

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from skylos_reuse_support import Checkout, make_checkout
from skylos_support import FakeRunner

from df12_python_lints._runtime import CommandResult
from df12_python_lints.skylos import commands, reuse

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_REUSED = "stored clean result reused"


@pytest.fixture
def checkout(tmp_path: pathlib.Path) -> Checkout:
    """Return a checkout with one stored clean verdict."""
    made = make_checkout(tmp_path)
    assert made.check()[0] == 0, "expected the first scan to pass"
    assert made.scans() == 1, "expected the first check to scan"
    return made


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


def test_pruning_drops_the_least_recently_used(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hit keeps an old marker ahead of a newer one that nobody asked for."""
    monkeypatch.setattr(reuse, "MAX_ENTRIES", 2)
    (first,) = checkout.store.iterdir()
    original = (checkout.repository / "pkg" / "core.py").read_text(encoding="utf-8")
    checkout.write("pkg/core.py", "A = 2\n")
    checkout.check()
    (second,) = set(checkout.store.iterdir()) - {first}
    os.utime(first, (1, 1))
    os.utime(second, (2, 2))
    checkout.write("pkg/core.py", original)
    assert _REUSED in checkout.check()[1], "expected the first marker to answer"
    checkout.write("pkg/core.py", "A = 3\n")
    checkout.check()
    kept = set(checkout.store.iterdir())
    assert len(kept) == 2, "expected the store to stay bounded"
    assert first in kept, "expected the reused marker to survive"
    assert second not in kept, "expected the unused marker to be dropped"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_a_cache_directory_that_cannot_be_searched_means_scanning(
    checkout: Checkout,
) -> None:
    """The gate still answers when the store cannot even be looked at."""
    cache = checkout.base / "cache"
    cache.chmod(0)
    try:
        code, out = checkout.check()
    finally:
        cache.chmod(0o700)
    assert code == 0, "expected a pass"
    assert _REUSED not in out, "expected a scan"


@pytest.mark.parametrize("cache_home", [None, "relative/cache"])
def test_without_an_absolute_cache_home_the_store_is_under_home(
    tmp_path: pathlib.Path, cache_home: str | None
) -> None:
    """``$HOME/.cache`` stands in, and reuse works from there."""
    made = make_checkout(tmp_path)
    del made.environment["XDG_CACHE_HOME"]
    if cache_home is not None:
        made.environment["XDG_CACHE_HOME"] = cache_home
    made.check()
    made.check()
    store = tmp_path / "home" / ".cache" / "df12-python-lints" / "skylos"
    assert len(list(store.iterdir())) == 1, "expected a marker under HOME"
    assert made.scans() == 1, "expected the second check to reuse it"


@pytest.mark.parametrize("status", [1, 2], ids=["findings", "failed analysis"])
def test_a_failed_scan_drops_a_pass_recorded_while_it_ran(
    checkout: Checkout, status: int
) -> None:
    """An overlapping clean scan does not survive a scan that did not pass."""
    (entry,) = checkout.store.iterdir()
    stored = entry.read_bytes()

    class Overlapped(FakeRunner):
        """A scan during which another run records a pass."""

        def __call__(
            self,
            command: cabc.Sequence[str],
            cwd: pathlib.Path,
            environment: cabc.Mapping[str, str],
            timeout: int,
        ) -> CommandResult:
            """Restore the marker, then answer."""
            entry.write_bytes(stored)
            return super().__call__(command, cwd, environment, timeout)

    checkout.runner = Overlapped(status=status)
    assert checkout.check(use_cache=False)[0] == status, "expected it not to pass"
    assert not entry.exists(), "expected the overlapping pass to be dropped"


def test_deciding_writes_nothing(checkout: Checkout) -> None:
    """Looking a verdict up neither creates, touches nor removes a marker."""
    (entry,) = checkout.store.iterdir()
    os.utime(entry, (1, 1))
    context = checkout.context()
    settings_, _ = commands.load_policy(context)
    for _ in range(2):
        verdict = reuse.locate(context, settings_, {})
        assert isinstance(verdict, reuse.Verdict), "expected a verdict"
        verdict.is_clean()
    assert list(checkout.store.iterdir()) == [entry], "expected no new marker"
    assert entry.stat().st_mtime == 1, "expected the marker to be left alone"


def test_a_listing_that_fails_makes_reuse_unavailable(checkout: Checkout) -> None:
    """Without a file list there is no key."""

    def refuse(*_: object) -> CommandResult:
        """Stand in for a Git that cannot list the checkout."""
        return CommandResult(128, "", "fatal")

    checkout.git_runner = refuse
    context = checkout.context()
    settings_, _ = commands.load_policy(context)
    verdict = reuse.locate(context, settings_, {})
    assert verdict == reuse.Unavailable("git cannot list the checkout"), "unexpected"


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
