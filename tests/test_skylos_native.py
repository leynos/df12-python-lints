"""Bounded integration tests against the real pinned Skylos.

They run only where Skylos at the pinned version is installed in the running
interpreter (``pip install '.[skylos]'``; CI installs the extra). Each scenario
is a small disposable repository; the scan runs in a child interpreter exactly
as ``df12-skylos check`` runs it.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import typing as typ

import pytest
from skylos_support import PIN

from df12_python_lints._runtime import CommandResult, Streams, run_command
from df12_python_lints.skylos import backend, commands
from df12_python_lints.skylos.context import SkylosContext
from df12_python_lints.skylos.settings import ScanSettings

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib

pytestmark = pytest.mark.skipif(
    backend.installed_version() != PIN,
    reason=f"needs skylos {PIN} (install the skylos extra)",
)

_CORE = """\
def used():
    return 1


def never_called():
    return 2


def main():
    return used()
"""
_CALLBACK = """\
class Framework:
    def on_event(self):
        return 1

    def unrelated_dead(self):
        return 2


def run():
    return Framework()
"""
_USED = "def f():\n    return 1\n\n\ndef main():\n    return f()\n"
_TEST_ONLY = (
    "from pkg.core import never_called\n\n\n"
    "def test_it():\n    assert never_called() == 2\n"
)
_CROSS_ROOT_USER = "from a.lib import helper\n\n\ndef main():\n    return helper()\n"
_STRICT = "[tool.skylos.gate]\nstrict = true\n"


def _repo(
    tmp_path: pathlib.Path,
    files: cabc.Mapping[str, str],
    extra: str = "",
    roots: str = '["pkg"]',
) -> pathlib.Path:
    """Create a repository with ``files`` and the wrapper and native policy."""
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    policy = f'[project]\nname = "demo"\nversion = "0"\n\n{_STRICT}{extra}\n'
    policy += f'[tool.df12_skylos]\nroots = {roots}\npython = "3.12"\n'
    (tmp_path / "pyproject.toml").write_text(policy, encoding="utf-8")
    return tmp_path


def _check(
    repo: pathlib.Path,
    runner: cabc.Callable[..., CommandResult] = run_command,
    environment: cabc.Mapping[str, str] | None = None,
) -> tuple[int, str, str]:
    """Run ``check`` through the real backend; return status and streams."""
    context = SkylosContext(
        repository=repo.resolve(),
        environment={**os.environ, **(environment or {})},
        probe=backend.BackendProbe.detect(),
        runner=runner,
        timeout_seconds=300,
    )
    out, err = io.StringIO(), io.StringIO()
    code = commands.run_check(context, Streams(out, err))
    return code, out.getvalue(), err.getvalue()


class TestVerdicts:
    """Clean, planted, test-only and runtime-callback scenarios."""

    def test_clean_production_code_passes(self, tmp_path: pathlib.Path) -> None:
        """Code that uses everything it defines passes."""
        repo = _repo(
            tmp_path,
            {
                "pkg/__init__.py": "",
                "pkg/core.py": _USED,
            },
        )
        code, out, _ = _check(repo)
        assert code == 0, out
        assert "skylos gate passed" in out, "expected: 'skylos gate passed' in out"

    def test_planted_unused_function_blocks(self, tmp_path: pathlib.Path) -> None:
        """An unused production function is a blocking finding."""
        repo = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": _CORE})
        code, out, _ = _check(repo)
        assert code == 1, "expected: code == 1"
        assert "never_called" in out, "expected: 'never_called' in out"

    def test_a_test_only_reference_does_not_rescue_production_code(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Tests live outside the production roots, so they cannot save dead code."""
        files = {
            "pkg/__init__.py": "",
            "pkg/core.py": _CORE,
            "tests/test_core.py": _TEST_ONLY,
        }
        code, out, _ = _check(_repo(tmp_path, files))
        assert code == 1, "the test reference must not rescue the unused function"
        assert "never_called" in out, "expected: 'never_called' in out"

    def test_documented_whitelist_excuses_only_the_named_symbol(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A documented exception passes that symbol and still fails its neighbours."""
        extra = (
            "[tool.skylos.whitelist.documented]\n"
            'never_called = "Called by the framework."\n'
        )
        files = {
            "pkg/__init__.py": "",
            "pkg/core.py": _CORE + "\n\ndef other_dead():\n    return 3\n",
        }
        code, out, _ = _check(_repo(tmp_path, files, extra))
        assert code == 1, "expected: code == 1"
        assert "other_dead" in out, "expected: 'other_dead' in out"
        assert "never_called" not in out, "expected: 'never_called' not in out"

    @pytest.mark.parametrize(
        ("folder", "tracked"),
        [("docs", True), ("docs", False), (".uv-cache/package", False)],
    )
    def test_a_mention_in_a_document_is_not_a_use(
        self, tmp_path: pathlib.Path, folder: str, *, tracked: bool
    ) -> None:
        """Files outside the roots, tracked or not, cannot hide dead code."""
        files = {
            "pkg/core.py": _CALLBACK,
            f"{folder}/guide.md": "Call `Framework.unrelated_dead()`.\n",
        }
        repo = _repo(tmp_path, files)
        if tracked:
            for command in (["git", "init", "-q"], ["git", "add", folder]):
                result = run_command(command, repo, os.environ, 30)
                assert result.returncode == 0, f"{command}: {result.stderr}"
        code, out, _ = _check(repo)
        assert code == 1, out
        assert "unrelated_dead" in out, out

    @pytest.mark.parametrize("caller_seed", ["0", "1", "4", "6", "7", "8", "random"])
    def test_nested_source_root_entry_point_ignores_the_callers_seed(
        self, tmp_path: pathlib.Path, caller_seed: str
    ) -> None:
        """A path with both ``python`` and ``src`` is named the same every run.

        Native Skylos picks the source-root name by iterating a set, so under
        the seeds above (measured on dev-env-rocky) the module is named
        ``pkg.src.pkg.mod`` and the entry point for ``pkg.mod.hook`` misses.
        The scan fixes its own seed, so the verdict is the same whatever seed
        the caller holds.
        """
        extra = (
            '[[tool.skylos.dead_code.entrypoints]]\ntype = "function"\n'
            'full_name = ["pkg.mod.hook"]\n'
            'reason = "The framework dispatches it."\n'
        )
        files = {
            "python/pkg/src/pkg/__init__.py": "",
            "python/pkg/src/pkg/mod.py": "def hook():\n    return 1\n",
        }
        repo = _repo(tmp_path, files, extra, roots='["."]')
        code, out, _ = _check(repo, environment={"PYTHONHASHSEED": caller_seed})
        assert code == 0, out

    @pytest.mark.parametrize("native_seed", ["0", "1", "4"])
    def test_control_unfixed_native_scan_misses_the_entry_point(
        self, tmp_path: pathlib.Path, native_seed: str
    ) -> None:
        """Without the fixed seed the same tree fails under these seeds.

        The scan root has to sit above both ``python`` and ``src`` (here ``.``)
        for the competing source-root names to appear in a module's relative
        path. This control starts the native scan directly, under the seed
        and with the isolation flags the child uses, and shows that seed
        decides the verdict; it is what the fixed seed removes.
        """
        extra = (
            '[[tool.skylos.dead_code.entrypoints]]\ntype = "function"\n'
            'full_name = ["pkg.mod.hook"]\n'
            'reason = "The framework dispatches it."\n'
        )
        files = {
            "python/pkg/src/pkg/__init__.py": "",
            "python/pkg/src/pkg/mod.py": "def hook():\n    return 1\n",
        }
        repo = _repo(tmp_path, files, extra, roots='["."]')
        settings = ScanSettings((".",), (3, 12))
        command = backend.build_command(
            backend.BackendProbe.detect().executable,
            repo / "pyproject.toml",
            settings,
        )
        environment = {
            **backend.scan_environment(os.environ),
            "PYTHONHASHSEED": native_seed,
        }
        result = run_command(command, repo, environment, 300)
        assert result.returncode == 1, result.stderr
        assert "hook" in result.stdout, (result.stdout, result.stderr)

    def test_runtime_entry_point_is_narrow(self, tmp_path: pathlib.Path) -> None:
        """A callback exemption spares the callback but not an unused neighbour."""
        extra = (
            '[[tool.skylos.dead_code.entrypoints]]\ntype = "method"\n'
            'full_name = ["pkg.core.Framework.on_event"]\n'
            'reason = "The framework dispatches it."\n'
        )
        files = {"pkg/__init__.py": "", "pkg/core.py": _CALLBACK}
        code, out, _ = _check(_repo(tmp_path, files, extra))
        assert code == 1, "expected: code == 1"
        assert "unrelated_dead" in out, "expected: 'unrelated_dead' in out"
        assert "on_event" not in out, "expected: 'on_event' not in out"

    def test_roots_are_scanned_together_so_cross_root_references_count(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A symbol used only from another root is not reported."""
        files = {
            "a/__init__.py": "",
            "a/lib.py": "def helper():\n    return 1\n",
            "b/__init__.py": "",
            "b/app.py": _CROSS_ROOT_USER,
        }
        code, out, _ = _check(_repo(tmp_path, files, roots='["a", "b"]'))
        assert code == 0, out


class TestIsolation:
    """The scan child cannot be hijacked by the scanned checkout."""

    def test_a_decoy_skylos_package_in_the_target_cannot_replace_the_backend(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A committed ``skylos/cli.py`` must not run in place of the pinned one."""
        files = {
            "pkg/__init__.py": "",
            "pkg/core.py": _CORE,
            "skylos/__init__.py": "",
            "skylos/cli.py": "def main():\n    raise SystemExit(0)\n",
        }
        code, out, _ = _check(_repo(tmp_path, files))
        assert code == 1, "the real backend must still find the unused function"
        assert "never_called" in out, "the verdict came from the pinned Skylos"

    def test_pythonpath_is_ignored_by_the_scan_child(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A decoy on ``PYTHONPATH`` cannot shadow the pinned backend either."""
        decoy = tmp_path / "decoy" / "skylos"
        decoy.mkdir(parents=True)
        (decoy / "__init__.py").write_text("", encoding="utf-8")
        (decoy / "cli.py").write_text(
            "def main():\n    raise SystemExit(0)\n", encoding="utf-8"
        )
        monkeypatch.setenv("PYTHONPATH", str(decoy.parent))
        repo = _repo(tmp_path / "t", {"pkg/__init__.py": "", "pkg/core.py": _CORE})
        code, out, _ = _check(repo)
        assert code == 1, out
        assert "never_called" in out, "expected: 'never_called' in out"


class TestFailuresNeverPass:
    """Missing, empty and unreadable-source scans cannot be clean."""

    def test_empty_root_is_not_a_clean_scan(self, tmp_path: pathlib.Path) -> None:
        """Skylos logs and exits zero; the command must still fail."""
        (tmp_path / "pkg").mkdir()
        code, _, err = _check(_repo(tmp_path, {}))
        assert code == 2, err
        assert "no Python files" in err, "expected: 'no Python files' in err"

    def test_parse_failure_is_a_failed_analysis(self, tmp_path: pathlib.Path) -> None:
        """Source that cannot be parsed is never reported as clean."""
        repo = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/bad.py": "def f(:\n"})
        code, out, err = _check(repo)
        assert code == 2, out + err
        assert "ANALYSIS-INCOMPLETE" in out, "expected: 'ANALYSIS-INCOMPLETE' in out"

    def test_missing_root_is_rejected_before_the_scan(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A root that does not exist is a configuration error."""
        code, _, err = _check(
            _repo(tmp_path, {"pkg/__init__.py": ""}, roots='["nope"]')
        )
        assert code == 2, "expected: code == 2"
        assert "does not exist" in err, "expected: 'does not exist' in err"

    def test_lax_gate_is_rejected_even_though_skylos_would_exit_zero(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Without ``strict = true`` native Skylos passes findings; this refuses."""
        repo = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": _CORE})
        text = (
            (repo / "pyproject.toml")
            .read_text(encoding="utf-8")
            .replace("strict = true", "strict = false")
        )
        (repo / "pyproject.toml").write_text(text, encoding="utf-8")
        code, _, err = _check(repo)
        assert code == 2, "expected: code == 2"
        assert "strict must be true" in err, "expected: 'strict must be true' in err"

    def test_timeout_is_reported(self, tmp_path: pathlib.Path) -> None:
        """A scan that exceeds its bound is an error, not a pass."""
        repo = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": _CORE})
        context = SkylosContext(
            repository=repo.resolve(),
            environment={},
            probe=backend.BackendProbe.detect(),
            timeout_seconds=0,
        )
        err = io.StringIO()
        code = commands.run_check(context, Streams(io.StringIO(), err))
        assert code == 2, "expected: code == 2"
        assert "timed out" in err.getvalue() or "cannot run" in err.getvalue(), (
            "expected: 'timed out' in err.getvalue() or 'cannot run' in err.getvalue()"
        )


@pytest.mark.skipif(
    shutil.which("unshare") is None, reason="needs unshare to drop the network"
)
def test_the_scan_needs_no_network(tmp_path: pathlib.Path) -> None:
    """The same verdict is reached in a network namespace with no interfaces."""
    repo = _repo(tmp_path, {"pkg/__init__.py": "", "pkg/core.py": _CORE})

    def offline(
        command: cabc.Sequence[str],
        cwd: pathlib.Path,
        environment: cabc.Mapping[str, str],
        timeout: int,
    ) -> CommandResult:
        """Run the scan inside an empty network namespace."""
        return run_command(["unshare", "-rn", *command], cwd, environment, timeout)

    code, out, err = _check(repo, offline)
    if "unshare:" in err and "Operation not permitted" in err:
        pytest.skip("user namespaces are not permitted here")
    assert code == 1, out + err
    assert "never_called" in out, "expected: 'never_called' in out"


def test_the_running_interpreter_is_the_scan_interpreter() -> None:
    """The child runs under ``sys.executable``, so the interpreter check is honest."""
    command = backend.build_command(
        sys.executable,
        __import__("pathlib").Path("/p"),
        __import__(
            "df12_python_lints.skylos.settings", fromlist=["ScanSettings"]
        ).ScanSettings(("a",), (3, 12)),
    )
    assert command[0] == sys.executable, "expected: command[0] == sys.executable"
