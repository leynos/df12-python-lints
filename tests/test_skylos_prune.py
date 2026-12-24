"""``df12-skylos prune``: which exceptions hide nothing, and their removal."""

from __future__ import annotations

import dataclasses as dc
import io
import itertools
import json
import pathlib
import tempfile
import tomllib
import typing as typ

import pytest
import tomlkit
from hypothesis import given
from hypothesis import strategies as st
from skylos_support import PIN, POLICY, context_for, make_repository

from df12_python_lints._errors import ToolConfigError, ToolExecutionError
from df12_python_lints._runtime import CommandResult, Streams
from df12_python_lints.skylos import backend, cli, commands, prune, removal, report
from df12_python_lints.skylos.prune import Exemption

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_EXCEPTIONS = """
[tool.skylos.whitelist]
names = ["plain_live", "plain_dead"]

[tool.skylos.whitelist.documented]
noted_live = "Now called."
noted_dead = "Still needed."
plain_live = "Both."
plain_dead = "Both."

# Why this rule exists.
[[tool.skylos.dead_code.entrypoints]]
type = "method"
full_name = ["pkg.core.A.live", "pkg.core.A.dead"]
reason = "Dispatched at runtime."

[[tool.skylos.dead_code.entrypoints]]
type = "function"
full_name = "pkg.core.live"
reason = "Called by name."

[[tool.skylos.dead_code.entrypoints]]
decorator = "app.route"
reason = "Registered by the framework."
"""
_DEAD = ("pkg.core.plain_dead", "pkg.core.noted_dead", "pkg.core.A.dead")


def _finding(full_name: str) -> dict[str, str]:
    """Build one native finding for a qualified name."""
    return {"full_name": full_name, "simple_name": full_name.rpartition(".")[2]}


@dc.dataclass
class TreeScanner:
    """A stand-in for Skylos that reports the dead names no exception covers.

    Attributes
    ----------
    dead : tuple[str, ...]
        Qualified names that nothing uses.
    masked : collections.abc.Mapping[str, str]
        Names reported only while the named exception is still present.
    before_scan : collections.abc.Callable[[], None]
        Runs at the start of each scan.
    """

    dead: tuple[str, ...] = _DEAD
    masked: cabc.Mapping[str, str] = dc.field(default_factory=dict)
    before_scan: cabc.Callable[[], None] = lambda: None
    scans: int = 0

    def __call__(
        self,
        command: cabc.Sequence[str],
        cwd: pathlib.Path,
        environment: cabc.Mapping[str, str],
        timeout: int,
    ) -> CommandResult:
        """Answer with the JSON report for the manifest in ``command``."""
        del cwd, environment, timeout
        self.before_scan()
        self.scans += 1
        manifest = pathlib.Path(command[command.index("--config-file") + 1])
        table = tomllib.loads(manifest.read_text(encoding="utf-8"))["tool"]["skylos"]
        names, _ = prune.collect(table)
        patterns = {name.pattern for name in names}
        dead = [*self.dead, *(n for n, by in self.masked.items() if by in patterns)]
        found = [
            _finding(name)
            for name in dead
            if not any(e.matches(frozenset(_finding(name).values())) for e in names)
        ]
        return CommandResult(0, json.dumps({"unused_functions": found}), "")


def _prune(
    repo: pathlib.Path, scanner: TreeScanner, *, write: bool = False
) -> tuple[int, str, str]:
    """Run ``prune`` with a scripted scan; return the status and streams."""
    context = dc.replace(context_for(repo), runner=scanner)
    out, err = io.StringIO(), io.StringIO()
    code = commands.run_prune(context, write=write, streams=Streams(out, err))
    return code, out.getvalue(), err.getvalue()


class TestReport:
    """What ``prune`` lists, and its exit status."""

    def test_lists_only_the_names_that_hide_nothing(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Stale names are listed, needed ones are not, and nothing is edited."""
        repo = make_repository(tmp_path, policy=POLICY + _EXCEPTIONS)
        before = (repo / "pyproject.toml").read_text(encoding="utf-8")
        code, out, err = _prune(repo, TreeScanner())
        assert code == 1, err
        assert out.splitlines()[:4] == [
            "tool.skylos.dead_code.entrypoints[0]: pkg.core.A.live",
            "tool.skylos.dead_code.entrypoints[1]: pkg.core.live",
            "tool.skylos.whitelist: noted_live",
            "tool.skylos.whitelist: plain_live",
        ], out
        assert "entrypoints[2] names no symbol" in err, err
        after = (repo / "pyproject.toml").read_text(encoding="utf-8")
        assert after == before, "a report must not edit the manifest"

    def test_a_name_needed_once_others_go_is_kept(self, tmp_path: pathlib.Path) -> None:
        """One scan is not proof: a later finding restores the name behind it."""
        repo = make_repository(tmp_path, policy=POLICY + _EXCEPTIONS)
        scanner = TreeScanner(masked={"pkg.core.live": "plain_dead"})
        code, out, err = _prune(repo, scanner)
        assert code == 1, err
        assert "pkg.core.live\n" not in out, out
        assert "noted_live" in out, out

    def test_an_untraceable_finding_keeps_every_exception(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A finding no candidate names leaves none of them proved stale."""
        repo = make_repository(tmp_path, policy=POLICY + _EXCEPTIONS)

        scanner = TreeScanner()

        def shift() -> None:
            """Report an unrelated name only once the candidates are gone."""
            scanner.dead = (*_DEAD, "pkg.other.odd") if scanner.scans == 2 else _DEAD

        scanner.before_scan = shift

        code, out, err = _prune(repo, scanner)
        assert code == 0, err
        assert "still hides a finding" in out, out

    def test_no_exceptions_needs_no_scan(self, tmp_path: pathlib.Path) -> None:
        """A manifest without exceptions is answered without the backend."""
        scanner = TreeScanner()
        code, _, err = _prune(make_repository(tmp_path), scanner)
        assert code == 0, err
        assert scanner.scans == 0, "nothing to judge, so nothing to scan"

    def test_a_failing_gate_is_refused(self, tmp_path: pathlib.Path) -> None:
        """Without a clean state to keep, no name can be proved stale."""
        repo = make_repository(tmp_path, policy=POLICY + _EXCEPTIONS)
        code, _, err = _prune(repo, TreeScanner(dead=("pkg.core.new_dead",)))
        assert code == 2, "a gate with findings cannot be pruned"
        assert "df12-skylos check" in err, err


class TestWrite:
    """What ``--write`` removes, and what it leaves alone."""

    def test_removes_stale_names_and_keeps_the_rest(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Needed names, reasons and comments survive; a second run is clean."""
        repo = make_repository(tmp_path, policy=POLICY + _EXCEPTIONS)
        code, out, err = _prune(repo, TreeScanner(), write=True)
        assert code == 0, err
        assert "removed 4 exempted names" in out, out
        text = (repo / "pyproject.toml").read_text(encoding="utf-8")
        assert "# Why this rule exists." in text, text
        skylos = tomllib.loads(text)["tool"]["skylos"]
        assert skylos["whitelist"] == {
            "names": ["plain_dead"],
            "documented": {"noted_dead": "Still needed.", "plain_dead": "Both."},
        }, skylos
        rules = skylos["dead_code"]["entrypoints"]
        assert [r.get("full_name") for r in rules] == [["pkg.core.A.dead"], None], rules
        assert _prune(repo, TreeScanner())[0] == 0, "nothing may be left to prune"

    def test_a_manifest_changed_during_the_scans_is_left_alone(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Rule numbers from the judged manifest must not touch a newer one."""
        repo = make_repository(tmp_path, policy=POLICY + _EXCEPTIONS)
        manifest = repo / "pyproject.toml"
        newer = manifest.read_text(encoding="utf-8").replace("Now called.", "Edited.")

        def edit() -> None:
            """Change the manifest as another process might."""
            manifest.write_text(newer, encoding="utf-8")

        scanner = TreeScanner(before_scan=edit)
        code, _, err = _prune(repo, scanner, write=True)
        assert code == 2, "a changed manifest must be refused"
        assert "changed during the scans" in err, err
        assert manifest.read_text(encoding="utf-8") == newer, "the edit must survive"

    def test_tables_split_around_others_are_edited(self) -> None:
        """TOML lets unrelated tables sit between the parts of one table."""
        rule = '[[tool.skylos.dead_code.entrypoints]]\nname = "f"\nreason = "r"\n'
        listed = '[tool.skylos.whitelist.documented]\ng = "r"\nh = "r"\n'
        other = "[tool.other]\nkept = 1\n"
        document = tomlkit.parse(
            f"{POLICY}{listed}{other}{rule}[tool.last]\nkept = 2\n"
        )
        removal.remove(document, {Exemption(0, "f"), Exemption(None, "g")})
        tool = tomllib.loads(tomlkit.dumps(document))["tool"]
        assert not tool["skylos"].get("dead_code"), tool
        assert tool["skylos"]["whitelist"] == {"documented": {"h": "r"}}, tool
        assert (tool["other"], tool["last"]) == ({"kept": 1}, {"kept": 2}), tool

    def test_rules_split_by_other_tables_are_refused(
        self, tmp_path: pathlib.Path
    ) -> None:
        """An edit that cannot reach the file fails; it is never reported done."""
        split = (
            '[[tool.skylos.dead_code.entrypoints]]\nname = "kept"\nreason = "r"\n'
            '[tool.skylos.whitelist.documented]\nplain_dead = "r"\n'
            '[[tool.skylos.dead_code.entrypoints]]\nname = "gone"\nreason = "r"\n'
        )
        repo = make_repository(tmp_path, policy=POLICY + split)
        before = (repo / "pyproject.toml").read_text(encoding="utf-8")
        scanner = TreeScanner(dead=("pkg.core.plain_dead", "pkg.core.kept"))
        code, _, err = _prune(repo, scanner, write=True)
        assert code == 2, "an edit that did not happen must fail"
        assert "next to each other" in err, err
        after = (repo / "pyproject.toml").read_text(encoding="utf-8")
        assert after == before, "a refused edit must not touch the manifest"

    def test_every_copy_of_a_repeated_name_is_removed(self) -> None:
        """A second copy would go on hiding the symbol."""
        document = tomlkit.parse(
            f'{POLICY}[tool.skylos.whitelist]\nnames = ["g", "h", "g"]\n'
            "[[tool.skylos.dead_code.entrypoints]]\n"
            'full_name = ["f", "k", "f"]\nreason = "r"\n'
        )
        removal.remove(document, {Exemption(0, "f"), Exemption(None, "g")})
        skylos = document.unwrap()["tool"]["skylos"]
        assert skylos["whitelist"]["names"] == ["h"], skylos
        assert skylos["dead_code"]["entrypoints"][0]["full_name"] == ["k"], skylos

    def test_emptied_tables_are_removed(self) -> None:
        """No empty rule list or whitelist table is left behind."""
        document = tomlkit.parse(POLICY + _EXCEPTIONS)
        names, _ = prune.collect(document["tool"]["skylos"])
        removal.remove(document, names)
        skylos = document.unwrap()["tool"]["skylos"]
        assert not skylos.get("whitelist"), skylos
        assert len(skylos["dead_code"]["entrypoints"]) == 1, skylos


_NAMES = st.sampled_from([f"pkg.m{i}.f{j}" for i in range(3) for j in range(3)])


class TestFindStale:
    """The search itself, over arbitrary trees."""

    @given(dead=st.frozensets(_NAMES), excepted=st.frozensets(_NAMES))
    def test_removes_exactly_the_live_names(
        self, dead: frozenset[str], excepted: frozenset[str]
    ) -> None:
        """When findings depend only on their own exception, the answer is exact."""
        names = frozenset(itertools.starmap(Exemption, enumerate(sorted(excepted))))
        hidden = dead & excepted

        def scan(removed: frozenset[Exemption]) -> tuple[report.Finding, ...]:
            """Report each hidden name whose exception was removed."""
            gone = {name.pattern for name in removed}
            return tuple(frozenset({name}) for name in sorted(hidden & gone))

        stale = prune.find_stale(names, scan)
        assert {name.pattern for name in stale} == excepted - dead, stale

    def test_judging_writes_nothing(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The search only asks for scans; the caller decides what to edit."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        live, needed = Exemption(None, "live"), Exemption(None, "needed")
        asked: list[frozenset[Exemption]] = []

        def scan(removed: frozenset[Exemption]) -> tuple[report.Finding, ...]:
            """Record the request, and report the name that is needed."""
            asked.append(removed)
            return (frozenset({"needed"}),) if needed in removed else ()

        stale = prune.find_stale(frozenset({live, needed}), scan)
        assert stale == {live}, stale
        assert asked == [frozenset(), {live, needed}, {live}], asked
        assert not list(tmp_path.iterdir()), "judging must not write files"

    def test_a_failed_scan_is_not_a_result(self) -> None:
        """An analysis that did not finish stops the search."""

        def scan(removed: frozenset[Exemption]) -> tuple[report.Finding, ...]:
            """Fail once names have been removed."""
            if removed:
                msg = "incomplete"
                raise ToolExecutionError(msg)
            return ()

        with pytest.raises(ToolExecutionError, match="incomplete"):
            prune.find_stale(frozenset({Exemption(None, "x")}), scan)

    @given(
        excepted=st.frozensets(_NAMES, min_size=1),
        reports=st.lists(st.frozensets(_NAMES, max_size=2), max_size=6),
    )
    def test_a_result_is_always_confirmed_by_a_clean_scan(
        self, excepted: frozenset[str], reports: list[frozenset[str]]
    ) -> None:
        """However the backend behaves, names are only dropped after a clean scan."""
        names = frozenset(Exemption(None, name) for name in excepted)
        answers = iter(reports)
        clean: list[frozenset[Exemption]] = []

        def scan(removed: frozenset[Exemption]) -> tuple[report.Finding, ...]:
            """Answer from the script, after a clean baseline."""
            found = next(answers, frozenset()) if removed else frozenset()
            if not found:
                clean.append(removed)
            return tuple(frozenset({name}) for name in found)

        stale = prune.find_stale(names, scan)
        assert not stale or stale in clean, stale


class TestParseReport:
    """Reports that cannot be trusted are refused."""

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "[]",
            '{"analysis_errors": [{"file": "x.py"}]}',
            '{"unused_count": 1}',
            '{"unused_functions": null}',
            '{"unused_functions": ["f"]}',
        ],
    )
    def test_unusable_reports_fail(self, text: str) -> None:
        """No report, the wrong shape and an incomplete analysis all fail."""
        with pytest.raises(ToolExecutionError):
            report.parse_report(text)

    def test_an_unreadable_gate_is_a_configuration_error(self) -> None:
        """The baseline refusal tells the caller what to do next."""
        names = frozenset({Exemption(None, "x")})
        with pytest.raises(ToolConfigError, match="df12-skylos check"):
            prune.find_stale(names, lambda _: (frozenset({"y"}),))


@pytest.mark.skipif(
    backend.installed_version() != PIN,
    reason=f"needs skylos {PIN} (install the skylos extra)",
)
def test_native_prune_keeps_the_gate_green(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With real Skylos, ``--write`` drops the stale name and the gate passes."""
    core = (
        "def used():\n    return 1\n\n\n"
        "def never_called():\n    return 2\n\n\n"
        "def main():\n    return used()\n"
    )
    policy = (
        f'{POLICY}\n[tool.skylos.whitelist.documented]\nused = "Was dynamic."\n'
        'never_called = "Looked up by name."\n'
    )
    repo = make_repository(tmp_path, policy=policy, files={"pkg/core.py": core})
    assert cli.main(["prune", "--repository", str(repo)]) == 1, capsys.readouterr()
    assert cli.main(["prune", "--repository", str(repo), "--write"]) == 0, (
        capsys.readouterr()
    )
    table = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    documented = table["tool"]["skylos"]["whitelist"]["documented"]
    assert documented == {"never_called": "Looked up by name."}, documented
    assert cli.main(["check", "--repository", str(repo)]) == 0, capsys.readouterr()
