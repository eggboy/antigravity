"""Shared fixtures for the improve-agy tests.

Isolation: the scripts resolve every default (brain directories, ``~/.gemini/improve-agy`` state, global rules
files) from ``pathlib.Path.home()``, so the CLI runs in a subprocess with ``HOME`` pointing at a temp directory. The
default brain lives inside that home, which keeps snapshots enabled (``--brain`` would disable them).

Run with::

    uv run --no-project --with pytest pytest harness/skills/improve-agy/tests -q
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))


@dataclasses.dataclass(frozen=True, slots=True)
class Run:
    """Result of one CLI invocation.

    Attributes:
        stdout: Captured standard output from the subprocess.
        stderr: Captured standard error from the subprocess.
        out_dir: Output directory where ``summary.json`` and ``digest.md`` were written.
    """

    stdout: str
    stderr: str
    out_dir: pathlib.Path

    @property
    def summary(self) -> dict[str, Any]:
        """Parsed JSON contents of ``summary.json`` in ``out_dir``."""
        return json.loads((self.out_dir / "summary.json").read_text(encoding="utf-8"))

    @property
    def digest(self) -> str:
        """Raw Markdown text of ``digest.md`` in ``out_dir``."""
        return (self.out_dir / "digest.md").read_text(encoding="utf-8")


@pytest.fixture
def home(tmp_path: pathlib.Path) -> pathlib.Path:
    """Create a fake ``$HOME`` directory for the CLI."""
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def brain(home: pathlib.Path) -> pathlib.Path:
    """Create the default Antigravity brain inside the fake home; transcripts written here are discovered."""
    path = home / ".gemini" / "antigravity" / "brain"
    path.mkdir(parents=True)
    return path


@pytest.fixture
def state_dir(home: pathlib.Path) -> pathlib.Path:
    """Return where the scripts keep snapshots, cards, and the action ledger under the fake home."""
    return home / ".gemini" / "improve-agy"


@pytest.fixture
def run_script(home: pathlib.Path, tmp_path: pathlib.Path) -> Callable[..., Run]:
    """Return a runner that executes a script from ``scripts/`` with the fake home."""

    def run(script: str, *args: str, out_dir: pathlib.Path | None = None) -> Run:
        out = out_dir if out_dir is not None else tmp_path / "out"
        env = {**os.environ, "HOME": str(home)}
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / script), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
            timeout=60,
        )
        assert proc.returncode == 0, f"{script} {' '.join(args)} exited {proc.returncode}:\n{proc.stderr}"
        return Run(proc.stdout, proc.stderr, out)

    return run


@pytest.fixture
def run_report(run_script: Callable[..., Run], tmp_path: pathlib.Path) -> Callable[..., Run]:
    """Return a runner for ``analyze_sessions.py report`` over all time writing into a temp directory."""

    def run(*args: str, snapshot: bool = False) -> Run:
        out = tmp_path / "out"
        flags = [] if snapshot else ["--no-snapshot"]
        return run_script("analyze_sessions.py", "report", "--days", "0", "--out-dir", str(out), *flags, *args)

    return run
