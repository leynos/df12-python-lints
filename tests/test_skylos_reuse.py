"""``check`` reuses a clean verdict only while nothing the scan reads changed."""

from __future__ import annotations

import io
import typing as typ

import pytest
from hypothesis import given
from hypothesis import strategies as st
from skylos_reuse_support import Checkout, git, make_checkout
from skylos_support import PIN, FakeRunner, probe

from df12_python_lints._runtime import Streams
from df12_python_lints.skylos import backend, cli, commands, reuse, scan_inputs
from df12_python_lints.skylos.backend import BackendProbe
from df12_python_lints.skylos.context import SkylosContext

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

    from df12_python_lints._runtime import CommandResult

_REUSED = "stored clean result reused"
_USED = "def used() -> None: ...\n\n\nused()\n"
_PLANTED = f"def planted() -> None: ...\n\n\n{_USED}"


@pytest.fixture
def checkout(tmp_path: pathlib.Path) -> Checkout:
    """Return a checkout that has one stored clean verdict."""
    made = make_checkout(tmp_path)
    assert made.check()[0] == 0, "expected the first scan to pass"
    assert made.scans() == 1, "expected the first check to scan"
    return made


def test_unchanged_inputs_are_not_scanned_again(checkout: Checkout) -> None:
    """The stored verdict answers, says so, and names the way to force a scan."""
    code, out = checkout.check()
    assert code == 0, "expected a pass"
    assert checkout.scans() == 1, "Skylos must not start for an unchanged tree"
    assert _REUSED in out, "expected the output to say that a result was reused"
    assert "--no-cache" in out, "expected the output to say how to force a scan"


def test_checkouts_with_equal_inputs_share_a_verdict(
    checkout: Checkout, tmp_path: pathlib.Path
) -> None:
    """Another worktree of the same content does not scan."""
    other = make_checkout(tmp_path, "other")
    assert other.check()[0] == 0, "expected a pass"
    assert other.scans() == 0, "expected the other checkout to reuse the verdict"


def _delete(checkout: Checkout) -> None:
    """Delete a tracked module."""
    (checkout.repository / "pkg" / "core.py").unlink()


def _stage_nothing_but_exclude(checkout: Checkout) -> None:
    """Hide the template from Git's listing."""
    exclude = checkout.repository / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("web/\n", encoding="utf-8")
    git(checkout.repository, "rm", "--quiet", "--cached", "web/page.html")


def _other_skylos(checkout: Checkout) -> None:
    """Run another Skylos release."""
    checkout.backend_probe = probe(installed="4.34.0", pinned="4.34.0")


def _other_python(checkout: Checkout) -> None:
    """Run another interpreter."""
    checkout.backend_probe = probe(interpreter=(3, 15))


def _setting(checkout: Checkout) -> None:
    """Change a setting."""
    text = (checkout.repository / "pyproject.toml").read_text(encoding="utf-8")
    checkout.write("pyproject.toml", text + '\n[tool.skylos]\nexclude = ["x"]\n')


def _outside_link(checkout: Checkout) -> None:
    """Link to a file outside the checkout."""
    target = checkout.base / "shared.py"
    target.write_text("A = 1\n", encoding="utf-8")
    (checkout.repository / "pkg" / "linked.py").symlink_to(target)


def _writes(
    name: str, text: str = "changed = True\n"
) -> cabc.Callable[[Checkout], None]:
    """Return a change that writes ``name`` in the checkout."""
    return lambda checkout: checkout.write(name, text)


def _outside(name: str) -> cabc.Callable[[Checkout], None]:
    """Return a change that writes ``name`` above the checkout."""

    def change(checkout: Checkout) -> None:
        """Write the file."""
        target = checkout.base / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}\n", encoding="utf-8")

    return change


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_writes("pkg/core.py"), id="changed root file"),
        pytest.param(_writes("pkg/new.py"), id="new root file"),
        pytest.param(_delete, id="deleted file"),
        pytest.param(_writes("pkg/ignored.py"), id="ignored file under a root"),
        pytest.param(_writes("web/page.html"), id="template outside the roots"),
        pytest.param(_writes("tests/test_core.py"), id="file outside the roots"),
        pytest.param(_stage_nothing_but_exclude, id="git exclusion"),
        pytest.param(_writes(".coverage"), id="coverage data"),
        pytest.param(_writes(".skylos_trace"), id="trace data"),
        pytest.param(_outside("package.json"), id="manifest above the checkout"),
        pytest.param(_outside("home/.skylos/feedback.json"), id="user feedback"),
        pytest.param(_outside_link, id="link leading outside"),
        pytest.param(_setting, id="changed setting"),
        pytest.param(_other_skylos, id="another Skylos"),
        pytest.param(_other_python, id="another interpreter"),
    ],
)
def test_a_changed_input_is_scanned_again(
    checkout: Checkout, change: cabc.Callable[[Checkout], None]
) -> None:
    """Every class of input invalidates the stored verdict."""
    change(checkout)
    checkout.check()
    assert checkout.scans() == 2, "expected a changed input to be scanned"


def test_the_content_behind_an_outside_link_counts(checkout: Checkout) -> None:
    """Editing the target of a link out of the checkout invalidates."""
    _outside_link(checkout)
    checkout.check()
    (checkout.base / "shared.py").write_text("A = 2\n", encoding="utf-8")
    checkout.check()
    assert checkout.scans() == 3, "expected the linked content to be scanned again"


@pytest.mark.parametrize(
    ("name", "value"),
    [("CI", "true"), ("SKYLOS_CUSTOM_RULES", "[]")],
)
def test_some_environments_always_scan(
    checkout: Checkout, name: str, value: str
) -> None:
    """Continuous integration and Skylos overrides never reuse."""
    checkout.environment[name] = value
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


@pytest.mark.parametrize(
    "policy",
    [
        '[tool.skylos]\naddopts = ["--quality"]\n',
        '[tool.skylos.whitelist.temporary.x]\nreason = "r"\nexpires = "2000-01-01"\n',
    ],
    ids=["addopts", "expiring whitelist"],
)
def test_settings_with_unknown_inputs_always_scan(
    checkout: Checkout, policy: str
) -> None:
    """A setting that may read more, or lapse, is never answered from the store."""
    text = (checkout.repository / "pyproject.toml").read_text(encoding="utf-8")
    checkout.write("pyproject.toml", f"{text}\n{policy}")
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


@pytest.mark.parametrize(
    "name",
    [".skylos/config.yaml", "pkg/.skylos/config.yaml", "docs/.skylos/config.yaml"],
)
def test_a_synced_configuration_always_scans(checkout: Checkout, name: str) -> None:
    """A synced policy can lapse by date, so it is never answered from the store."""
    checkout.write(name, "{}\n")
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


def test_a_nested_repository_always_scans(checkout: Checkout) -> None:
    """Files that the listing cannot see cannot be vouched for."""
    nested = checkout.repository / "vendor"
    nested.mkdir()
    git(nested, "init", "--quiet")
    checkout.write("vendor/module.py", "A = 1\n")
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


def test_a_directory_that_is_not_a_checkout_always_scans(
    tmp_path: pathlib.Path,
) -> None:
    """Without Git there is no file list to trust."""
    made = make_checkout(tmp_path)
    (made.repository / ".git").rename(tmp_path / "moved-git")
    made.check()
    made.check()
    assert made.scans() == 2, "expected every check to scan"


@pytest.mark.parametrize("status", [1, 2], ids=["findings", "failed analysis"])
def test_a_scan_that_did_not_pass_is_never_stored(
    tmp_path: pathlib.Path, status: int
) -> None:
    """Only a clean verdict is remembered."""
    made = make_checkout(tmp_path)
    made.runner.status = status
    made.check()
    code, out = made.check()
    assert made.scans() == 2, "expected the failure to be scanned again"
    assert code == status, "expected the failure to be reported again"
    assert _REUSED not in out, "a failure must not be reported as reused"


@pytest.mark.parametrize("corrupt", [b"", b"not the digest", b"\xff\xfe"])
def test_a_corrupt_entry_is_scanned_again(checkout: Checkout, corrupt: bytes) -> None:
    """An unreadable marker means a scan, never an error."""
    (entry,) = checkout.store.iterdir()
    entry.write_bytes(corrupt)
    assert checkout.check()[0] == 0, "expected a pass"
    assert checkout.scans() == 2, "expected a scan"


def test_an_unusable_store_means_scanning(tmp_path: pathlib.Path) -> None:
    """A store that cannot be written never fails the gate."""
    made = make_checkout(tmp_path)
    (tmp_path / "cache").write_text("a file where a directory belongs", "utf-8")
    assert made.check()[0] == 0, "expected a pass"
    assert made.check()[0] == 0, "expected a pass"
    assert made.scans() == 2, "expected every check to scan"


def test_an_unreadable_input_means_scanning(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A digest that cannot be completed is a scan, not a failure."""

    def fail(*_: object) -> str:
        """Stand in for a digest that cannot read its input."""
        msg = "unreadable"
        raise PermissionError(msg)

    monkeypatch.setattr(scan_inputs, "digest", fail)
    assert checkout.check()[0] == 0, "expected a pass"
    assert checkout.scans() == 2, "expected a scan"


def test_inputs_that_change_during_a_scan_are_not_stored(
    tmp_path: pathlib.Path,
) -> None:
    """A verdict is kept only for inputs that held while it was reached."""
    made = make_checkout(tmp_path)

    class Editing(FakeRunner):
        """A scan during which a source file is edited."""

        def __call__(
            self,
            command: cabc.Sequence[str],
            cwd: pathlib.Path,
            environment: cabc.Mapping[str, str],
            timeout: int,
        ) -> CommandResult:
            """Edit the module, then answer as a clean scan."""
            made.write("pkg/core.py", "def late() -> None: ...\n")
            return super().__call__(command, cwd, environment, timeout)

    made.runner = Editing()
    made.check()
    assert not made.store.exists(), "expected nothing to be stored"


@pytest.mark.parametrize("status", [1, 2])
def test_no_cache_scans_and_drops_a_verdict_it_contradicts(
    checkout: Checkout, status: int
) -> None:
    """A forced scan that finds something, or fails, removes the stored pass."""
    checkout.check()
    checkout.runner.status = status
    assert checkout.check(use_cache=False)[0] == status, "expected it to block"
    checkout.runner.status = 0
    assert _REUSED not in checkout.check()[1], "expected the old pass to be gone"
    assert checkout.scans() == 3, "expected three scans"


@pytest.mark.parametrize("flags", [[], ["--no-cache"]])
def test_the_command_line_passes_no_cache_on(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch, flags: list[str]
) -> None:
    """``check --no-cache`` reaches the command as ``use_cache=False``."""
    seen = []

    def run_check(*_: object, use_cache: bool) -> int:
        """Record what the command line asked for."""
        seen.append(use_cache)
        return 0

    monkeypatch.setattr(commands, "run_check", run_check)
    cli.main(["check", "--repository", str(checkout.repository), *flags])
    assert seen == [not flags], "expected the flag to be passed on"


def test_the_store_is_bounded(
    checkout: Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Old verdicts are dropped beyond the bound."""
    monkeypatch.setattr(reuse, "MAX_ENTRIES", 2)
    for number in range(4):
        checkout.write("pkg/core.py", f"A = {number}\n")
        checkout.check()
    assert len(list(checkout.store.iterdir())) == 2, "expected two entries"


@pytest.mark.skipif(
    backend.installed_version() != PIN,
    reason=f"needs skylos {PIN} (install the skylos extra)",
)
def test_dead_code_added_after_a_stored_pass_is_reported(
    tmp_path: pathlib.Path,
) -> None:
    """With the real Skylos: pass, reuse, then report what was added."""
    made = make_checkout(tmp_path)
    made.write("pkg/core.py", _USED)
    context = SkylosContext(
        repository=made.repository.resolve(),
        environment=made.environment,
        probe=BackendProbe.detect(),
    )

    def check() -> tuple[int, str]:
        """Run ``check`` with the real backend."""
        out = io.StringIO()
        streams = Streams(out, io.StringIO())
        return commands.run_check(context, streams), out.getvalue()

    assert check()[0] == 0, "expected the first scan to pass"
    assert _REUSED in check()[1], "expected the second check to reuse it"
    made.write("pkg/core.py", _PLANTED)
    code, out = check()
    assert code == 1, "expected the planted finding to block"
    assert "planted" in out, "expected the finding to be named"


@given(st.lists(st.binary(max_size=8)), st.lists(st.binary(max_size=8)))
def test_different_records_never_share_a_digest(
    first: list[bytes], second: list[bytes]
) -> None:
    """Moving bytes between records changes the digest."""
    digests = []
    for parts in (first, second):
        total = scan_inputs._Digest()
        total.add(*parts)
        digests.append(total.hexdigest())
    assert (digests[0] == digests[1]) == (first == second), "expected equal digests"
