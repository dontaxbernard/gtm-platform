"""The repository's own pre-commit hook and reviewer agent (ENTERPRISE_RULES.md, rule C11). Both ship off; only
the owner turns them on. These tests check they do what the docs say. Kept out of the hook's own test list, since
the hook runs tests and must not run itself. The hook's checks are stubbed here (Simulated); a real run is timed
in docs/CI_CD.md."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".githooks" / "pre-commit"
AGENT = ROOT / "docs" / "agents" / "reviewer.md"
CHECKS = ("ruff check --no-cache .", "mypy gtm", "mypy --strict hooks/*.py", "scripts/quality_gate.py")

# A stand-in Python: the hook's four checks are stubbed (each exits with its env var, ruff also fails when the
# checked copy's marker file says "bad"); anything else goes to the real interpreter.
FAKE_PYTHON = """#!/bin/sh
case "$1 $2" in
  "-m ruff") echo "fake ruff ran" >&2; if [ -f marker ] && grep -q bad marker; then exit 1; fi; exit "${{RUFF:-0}}";;
  "-m mypy") echo "fake mypy ran" >&2; exit "${{MYPY:-0}}";;
  "-m pytest") echo "fake pytest ran" >&2; exit "${{PYTEST:-0}}";;
  "scripts/quality_gate.py ") echo "fake gate ran" >&2; exit "${{GATE:-0}}";;
  "-c import"*) if [ -n "${{MISSING:-}}" ]; then echo "$MISSING"; exit 0; fi;;
esac
exec {real} "$@"
"""


def _fake_python(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    path = where / "python"
    path.write_text(FAKE_PYTHON.format(real=sys.executable))
    path.chmod(0o755)
    return path


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    temp = tmp_path / "temp"
    temp.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GTM_"))}
    return {**env, "PATH": "/usr/bin:/bin", "TMPDIR": str(temp), "GIT_CONFIG_GLOBAL": os.devnull, **extra}


def _hook(tmp_path: Path, cwd: Path = ROOT, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(HOOK)], cwd=cwd, capture_output=True, text=True, env=_env(tmp_path, **extra), check=False
    )


def _git(repo: Path, tmp_path: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo, capture_output=True, text=True, env=_env(tmp_path, **extra), check=False,
    )


def _repo(tmp_path: Path) -> Path:
    """A throwaway repository with the hook turned on, like the owner's clone after they enable it."""
    repo = tmp_path / "clone"
    (repo / ".githooks").mkdir(parents=True)
    (repo / ".githooks" / "pre-commit").write_bytes(HOOK.read_bytes())
    (repo / ".githooks" / "pre-commit").chmod(0o755)
    _git(repo, tmp_path, "init", "-q")
    _git(repo, tmp_path, "config", "core.hooksPath", ".githooks")
    return repo


def test_the_hook_is_executable_strict_and_never_skipped_by_advice() -> None:
    assert HOOK.stat().st_mode & stat.S_IXUSR
    text = HOOK.read_text()
    assert "set -euo pipefail" in text and "--no-verify" in text and "--unset core.hooksPath" in text
    for check in CHECKS:
        assert check in text, check


def test_the_hook_runs_the_checks_claude_md_lists() -> None:
    block = (ROOT / ".claude" / "CLAUDE.md").read_text().split("```")[1]
    for check in ("ruff check .", "mypy gtm", "mypy --strict hooks/*.py", "scripts/quality_gate.py"):
        assert check in block
    assert "pytest" in block and "--cov" in block, "the hook's skipped coverage run must stay in CLAUDE.md's list"


def test_the_hook_does_not_run_its_own_tests() -> None:
    assert "test_dev_hooks" not in HOOK.read_text()


def test_the_stubbed_hook_passes_on_this_repository_and_cleans_up(tmp_path: Path) -> None:
    done = _hook(tmp_path, GTM_PYTHON=str(_fake_python(tmp_path / "bin")))
    assert done.returncode == 0, done.stderr
    assert "pre-commit: all passed" in done.stderr and "NOT made" not in done.stderr
    assert list((tmp_path / "temp").iterdir()) == [], "the staged copy is removed"


@pytest.mark.parametrize(
    ("failing", "stopped_at"),
    [("RUFF", "fake ruff ran"), ("MYPY", "fake mypy ran"), ("GATE", "fake gate ran"), ("PYTEST", "fake pytest ran")],
)
def test_a_failing_check_stops_the_commit_with_what_to_do(tmp_path: Path, failing: str, stopped_at: str) -> None:
    done = _hook(tmp_path, GTM_PYTHON=str(_fake_python(tmp_path / "bin")), **{failing: "3"})
    assert done.returncode == 3, done.stderr
    assert stopped_at in done.stderr and "all passed" not in done.stderr
    assert "the commit was NOT made" in done.stderr and "'git add' the fix" in done.stderr
    assert "Traceback" not in done.stderr
    assert list((tmp_path / "temp").iterdir()) == [], "the staged copy is removed after a failure too"


def test_a_python_missing_a_pinned_package_is_refused_plainly(tmp_path: Path) -> None:
    done = _hook(tmp_path, GTM_PYTHON=str(_fake_python(tmp_path / "bin")), MISSING="autoevals pytest")
    assert done.returncode == 1 and "is missing: autoevals pytest" in done.stderr
    assert "pip install -r requirements.txt" in done.stderr and "Traceback" not in done.stderr
    assert "fake ruff ran" not in done.stderr


@pytest.mark.parametrize("python", ["/nonexistent/python", "no-such-python-here"])
def test_a_python_that_cannot_run_is_refused_plainly(tmp_path: Path, python: str) -> None:
    done = _hook(tmp_path, GTM_PYTHON=python)
    assert done.returncode == 1 and "can't run" in done.stderr and "Traceback" not in done.stderr


def test_the_real_python_with_the_pinned_packages_is_accepted(tmp_path: Path) -> None:
    done = _hook(tmp_path, GTM_PYTHON=sys.executable, RUFF="0")
    assert "is missing" not in done.stderr and "can't run" not in done.stderr, done.stderr


def test_a_broken_staged_file_is_refused_even_when_the_working_copy_is_fixed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    python = str(_fake_python(tmp_path / "bin"))
    (repo / "marker").write_text("bad\n")
    _git(repo, tmp_path, "add", "-A")
    (repo / "marker").write_text("good\n")  # fixed on disk, but not staged
    refused = _git(repo, tmp_path, "commit", "-q", "-m", "x", GTM_PYTHON=python)
    assert refused.returncode != 0 and "the commit was NOT made" in refused.stderr
    assert _git(repo, tmp_path, "rev-parse", "--verify", "HEAD").returncode != 0, "nothing was committed"
    _git(repo, tmp_path, "add", "marker")
    accepted = _git(repo, tmp_path, "commit", "-q", "-m", "x", GTM_PYTHON=python)
    assert accepted.returncode == 0, accepted.stderr
    assert "pre-commit: all passed" in accepted.stderr


def test_the_venv_python_is_used_without_gtm_python(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _fake_python(repo / ".venv" / "bin")
    (repo / "marker").write_text("good\n")
    _git(repo, tmp_path, "add", "marker", ".githooks")
    done = _git(repo, tmp_path, "commit", "-q", "-m", "x")
    assert done.returncode == 0 and "fake ruff ran" in done.stderr, done.stderr


def test_a_relative_gtm_python_still_works_from_the_staged_copy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _fake_python(repo / "tools")
    (repo / "marker").write_text("good\n")
    _git(repo, tmp_path, "add", "marker", ".githooks")
    done = _git(repo, tmp_path, "commit", "-q", "-m", "x", GTM_PYTHON="tools/python")
    assert done.returncode == 0 and "fake ruff ran" in done.stderr, done.stderr


CI_CD = ROOT / "docs" / "CI_CD.md"


def _agent_section(ci_cd: str) -> str:
    """Only the text about the agent: other parts of CI_CD.md may say "read-only" about other things."""
    start = ci_cd.index("**Reviewer agent**")
    end = ci_cd.find("\n## ", start)
    return ci_cd[start:] if end == -1 else ci_cd[start:end]


def _claims_read_only(text: str) -> bool:
    return "read-only" in text or "can't edit" in text


def _agent_fields() -> dict[str, str]:
    front = re.match(r"---\n(.*?)\n---\n", AGENT.read_text(), flags=re.S)
    assert front, "frontmatter missing"
    return dict(line.split(": ", 1) for line in front.group(1).splitlines())


def test_the_reviewer_agent_ships_off() -> None:
    # Claude Code loads agents only from .claude/agents/; the shared copy lives elsewhere and the enabled copy
    # is git-ignored, so no clone gets it without the owner copying it.
    tracked = subprocess.run(
        ["git", "ls-files", ".claude/agents"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    assert tracked == ""
    assert "/.claude/agents/" in (ROOT / ".gitignore").read_text().splitlines()
    fields = _agent_fields()
    assert "only when the user asks" in fields["description"] and "never start it on your own" in fields["description"]
    assert "Use after any change" not in fields["description"]


def test_the_reviewer_agent_has_no_edit_tools_and_the_docs_say_bash_is_not_sandboxed() -> None:
    fields = _agent_fields()
    assert fields["name"] == "gtm-reviewer" and fields["model"] == "inherit"
    tools = {t.strip() for t in fields["tools"].split(",")}
    assert tools == {"Read", "Grep", "Glob", "Bash"}, "no Edit, Write or NotebookEdit"
    for name, text in (("reviewer.md", AGENT.read_text()), ("CI_CD.md", _agent_section(CI_CD.read_text()))):
        assert "not sandboxed" in text and _claims_read_only(text) is False, name


def test_the_agent_section_check_catches_a_planted_read_only_claim() -> None:
    planted = CI_CD.read_text().replace("Turn it off: delete the copy.", "It is read-only. Turn it off: delete the copy.")
    assert _claims_read_only(_agent_section(planted))
    assert "Turn it off: delete the copy." in _agent_section(CI_CD.read_text()), "the agent section is found whole"


def test_the_reviewer_agent_uses_this_repos_checklist() -> None:
    text = AGENT.read_text()
    for must in (".claude/CLAUDE.md", "docs/ENTERPRISE_RULES.md", "BLOCKER", "WARNING", "SUGGESTION", "Ready to propose"):
        assert must in text, must
    for pattern in ("spam re-check", "pasted key", "first sending-tool trial run"):
        assert pattern in text, pattern
    assert "Never review without the diff" in text and "Fix the BLOCKERs, then ask me again" in text
    assert "scripts/check_pr_description.py" in text and (ROOT / "scripts" / "check_pr_description.py").is_file()
