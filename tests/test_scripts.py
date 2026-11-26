"""The scripts/ wrappers run as standalone CLIs (as hooks, pre-commit and CI call them)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("script", ["validate", "new_entry", "snapshot", "build_index", "scan_leaks", "leads_check"])
def test_script_help(script: str) -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / f"{script}.py"), "--help"], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
    assert "usage:" in proc.stdout


def test_validate_script_on_client_repo(client_repo: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "validate.py"), str(client_repo), "--no-env"],
        capture_output=True, text=True, check=False, cwd=client_repo,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stdout + proc.stderr
