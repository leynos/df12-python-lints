"""Further inputs of a reused verdict, the store's rules, and the whole command."""

from __future__ import annotations

import dataclasses as dc
import logging
import os
import pathlib
import re
import typing as typ

import pytest
from skylos_reuse_support import Checkout, git, make_checkout
from skylos_support import PIN

from df12_python_lints.skylos import backend, cli, scan_inputs
from df12_python_lints.skylos.context import RuntimeFacts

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


def _other_machine(checkout: Checkout, _: pytest.MonkeyPatch) -> None:
    """Run on another architecture."""
    checkout.runtime = dc.replace(RuntimeFacts.detect(), machine="other")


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


def _link_outside(checkout: Checkout) -> pathlib.Path:
    """Track a link to a directory outside the checkout."""
    external = checkout.base / "external"
    external.mkdir()
    (external / "module.py").write_text("A = 1\n", encoding="utf-8")
    (checkout.repository / "pkg" / "external").symlink_to(external)
    git(checkout.repository, "add", "pkg/external")
    return external


def test_a_tracked_link_to_an_outside_directory_always_scans(
    checkout: Checkout,
) -> None:
    """What lies behind the link is not keyed, so nothing is reused."""
    external = _link_outside(checkout)
    checkout.check()
    checkout.check()
    (external / "module.py").write_text("A = 2\n", encoding="utf-8")
    assert _REUSED not in checkout.check()[1], "expected a scan"
    assert checkout.scans() == 4, "expected every check to scan"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_an_unreadable_directory_under_a_root_always_scans(
    checkout: Checkout,
) -> None:
    """A directory that cannot be listed cannot be vouched for."""
    closed = checkout.repository / "pkg" / "closed"
    closed.mkdir()
    closed.chmod(0)
    try:
        checkout.check()
        checkout.check()
    finally:
        closed.chmod(0o700)
    assert checkout.scans() == 3, "expected every check to scan"


def test_a_relative_home_always_scans(checkout: Checkout) -> None:
    """A home that cannot be resolved gives neither a store nor a key."""
    del checkout.environment["XDG_CACHE_HOME"]
    checkout.environment["HOME"] = "relative/home"
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


def test_a_repository_below_the_checkout_root_always_scans(
    tmp_path: pathlib.Path,
) -> None:
    """Only the top of a checkout has a file list that covers it."""
    made = make_checkout(tmp_path)
    (made.repository / ".git").rename(tmp_path / ".git")
    made.check()
    made.check()
    assert made.scans() == 2, "expected every check to scan"


@pytest.mark.parametrize(
    "excluded", ["{root}/pkg/skipped", "{name}/pkg/skipped"], ids=["absolute", "named"]
)
def test_an_exclusion_by_location_keeps_a_verdict_to_its_checkout(
    tmp_path: pathlib.Path, excluded: str
) -> None:
    """The same entry can exclude in one checkout and not in another."""
    first, second = make_checkout(tmp_path, "one"), make_checkout(tmp_path, "two")
    entry = excluded.format(root=first.repository.resolve(), name="one")
    for made in (first, second):
        text = (made.repository / "pyproject.toml").read_text(encoding="utf-8")
        made.write("pyproject.toml", f'{text}\n[tool.skylos]\nexclude = ["{entry}"]\n')
        made.check()
        assert made.scans() == 1, "expected each checkout to scan for itself"


def test_a_file_under_target_in_a_root_is_keyed(checkout: Checkout) -> None:
    """Skylos's native discovery reads ``target``, so its content counts."""
    checkout.write(".git/info/exclude", "target/\n")
    checkout.write("pkg/target/generated.py", "A = 1\n")
    checkout.check()
    checkout.write("pkg/target/generated.py", "A = 2\n")
    checkout.check()
    assert checkout.scans() == 3, "expected the changed file to be scanned"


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


def test_the_users_guide_shows_what_a_reused_result_prints(
    checkout: Checkout,
) -> None:
    """The example in the guide is the command's own output."""
    guide = _GUIDE.read_text(encoding="utf-8")
    example = guide.split("<!-- example: skylos-reused-result -->")[1]
    assert checkout.check()[1] == example.split("```text\n")[1].split("```")[0], (
        "the guide's reused-result example must match the command's output"
    )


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


@pytest.mark.parametrize(
    "name",
    [
        "package.json",
        "tsconfig.json",
        "lerna.json",
        "pnpm-workspace.yaml",
        "rush.json",
    ],
)
def test_a_workspace_manifest_above_always_scans(checkout: Checkout, name: str) -> None:
    """Skylos may analyse from there, so nothing is reused."""
    (checkout.repository.parent / name).write_text("{}\n", encoding="utf-8")
    checkout.check()
    checkout.check()
    assert checkout.scans() == 3, "expected every check to scan"


def test_a_file_whose_name_git_quotes_is_keyed(checkout: Checkout) -> None:
    """The newline listing quotes the name; its content still counts."""
    checkout.write("web/caf\u00e9.html", "<p>one</p>\n")
    checkout.check()
    checkout.write("web/caf\u00e9.html", "<p>two</p>\n")
    checkout.check()
    assert checkout.scans() == 3, "expected the changed file to be scanned"


@pytest.mark.parametrize(
    ("parents", "scans"), [(("src", "lib"), 1), (("src/a", "src/b"), 0)]
)
def test_telling_parent_names_decide_whether_checkouts_share(
    tmp_path: pathlib.Path, parents: tuple[str, str], scans: int
) -> None:
    """Skylos judges paths by these names, so only equal ones share."""
    first, second = (make_checkout(tmp_path / parent) for parent in parents)
    first.check()
    second.environment["XDG_CACHE_HOME"] = first.environment["XDG_CACHE_HOME"]
    second.check()
    assert (first.scans(), second.scans()) == (1, scans), "unexpected sharing"


def test_an_exclusion_with_a_backslash_keeps_a_verdict_to_its_checkout(
    tmp_path: pathlib.Path,
) -> None:
    """Skylos reads a backslash as a separator."""
    for name in ("one", "two"):
        made = make_checkout(tmp_path, name)
        text = (made.repository / "pyproject.toml").read_text(encoding="utf-8")
        made.write(
            "pyproject.toml", text + "\n[tool.skylos]\nexclude = ['pkg\\skipped']\n"
        )
        made.check()
        assert made.scans() == 1, f"expected {name} to scan for itself"


@pytest.mark.parametrize("name", [".coverage", ".skylos_trace"])
@pytest.mark.parametrize("place", ["", "../"], ids=["in-checkout", "above-checkout"])
def test_a_changed_evidence_file_does_not_cause_a_scan(
    checkout: Checkout, place: str, name: str
) -> None:
    """The scan reads neither file, so neither is part of the key."""
    checkout.write(place + name, "one\n")
    assert checkout.check()[0] == 0, "expected a clean check"
    checkout.write(place + name, "two\n")
    assert _REUSED in checkout.check()[1], "expected the verdict to be reused"
    assert checkout.scans() == 1, "expected no further scan"
