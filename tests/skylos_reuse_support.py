"""A disposable checkout with its own home and cache, for the reuse tests."""

from __future__ import annotations

import dataclasses as dc
import io
import os
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import] - builds test checkouts.
import typing as typ

from skylos_support import FakeRunner, context_for, make_repository

from df12_python_lints._runtime import Streams
from df12_python_lints.skylos import commands

if typ.TYPE_CHECKING:
    import pathlib

    from df12_python_lints._runtime import CommandRunner
    from df12_python_lints.skylos.backend import BackendProbe
    from df12_python_lints.skylos.context import RuntimeFacts, SkylosContext

_GIT = shutil.which("git") or "git"


def git(repository: pathlib.Path, *arguments: str) -> None:
    """Run git in ``repository``."""
    subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed program, test arguments.
        [_GIT, "-C", str(repository), *arguments], check=True, capture_output=True
    )


@dc.dataclass
class Checkout:
    """A Git checkout under ``base``, checked with a scripted scan."""

    base: pathlib.Path
    repository: pathlib.Path
    environment: dict[str, str]
    runner: FakeRunner = dc.field(default_factory=FakeRunner)
    backend_probe: BackendProbe | None = None
    git_runner: CommandRunner | None = None
    runtime: RuntimeFacts | None = None

    @property
    def store(self) -> pathlib.Path:
        """Where the clean verdicts are kept."""
        return self.base / "cache" / "df12-python-lints" / "skylos"

    def write(self, name: str, text: str) -> None:
        """Write a file of the checkout."""
        target = self.repository / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def context(self) -> SkylosContext:
        """Build the context of one run."""
        context = context_for(
            self.repository,
            self.runner,
            backend_probe=self.backend_probe,
            environment=self.environment,
        )
        return dc.replace(
            context,
            git_runner=self.git_runner or context.git_runner,
            runtime=self.runtime or context.runtime,
        )

    def check(self, *, use_cache: bool = True) -> tuple[int, str]:
        """Run ``check``; return the exit status and standard output."""
        context = self.context()
        out = io.StringIO()
        streams = Streams(out, io.StringIO())
        return commands.run_check(context, streams, use_cache=use_cache), out.getvalue()

    def scans(self) -> int:
        """Count the scans that were started."""
        return len(self.runner.calls)


def make_checkout(base: pathlib.Path, name: str = "work") -> Checkout:
    """Create a checkout with a tracked module, an ignore file and a template."""
    repository = base / name
    repository.mkdir(parents=True)
    make_repository(
        repository,
        files={
            ".gitignore": "ignored.py\n.coverage\n.skylos_trace\n",
            "pkg/core.py": "def used() -> None: ...\n",
            "web/page.html": "<p>hello</p>\n",
        },
    )
    git(repository, "init", "--quiet")
    git(repository, "add", "--all")
    (base / "home").mkdir(exist_ok=True)
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(base / "home"),
        "XDG_CACHE_HOME": str(base / "cache"),
    }
    return Checkout(base, repository, environment)
