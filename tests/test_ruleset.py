"""Ruleset drift: main must require the checks the standards depend on, and only checks a workflow reports."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from hook_helpers import REPO

from gtm.safety import ruleset, workflows

WORKFLOWS = REPO / ".github" / "workflows"


def rules(*checks: str, extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The shape `GET /repos/{repo}/rules/branches/main` returns."""
    return [
        {"type": "deletion"},
        {"type": "required_status_checks",
         "parameters": {"required_status_checks": [{"context": c, "integration_id": 15368} for c in checks]}},
        *(extra or []),
    ]  # fmt: skip


def test_every_required_check_is_a_job_the_workflows_report() -> None:
    produced = ruleset.workflow_checks(WORKFLOWS)
    assert set(ruleset.REQUIRED_CHECKS) <= produced, set(ruleset.REQUIRED_CHECKS) - produced
    assert {"test (py3.11)", "test (py3.12)", "test (py3.13)"} <= produced  # the matrix is expanded


def test_the_branch_rules_job_has_the_required_name() -> None:
    assert "branch rules" in ruleset.workflow_checks(WORKFLOWS)


def test_matching_rules_pass() -> None:
    produced = ruleset.workflow_checks(WORKFLOWS)
    assert ruleset.check_ruleset(rules(*ruleset.REQUIRED_CHECKS), produced) == []


def test_a_missing_required_check_is_named() -> None:
    produced = ruleset.workflow_checks(WORKFLOWS)
    loose = [c for c in ruleset.REQUIRED_CHECKS if c != "security scan"]
    gone = ["main's rules no longer require the check 'security scan'"]
    assert ruleset.check_ruleset(rules(*loose), produced) == gone
    assert ruleset.check_ruleset([], produced) == gone  # rules not enforced at all


def test_every_saved_check_is_a_required_one_and_losing_any_of_them_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "security scan" in ruleset.SAVED_CHECKS and set(ruleset.SAVED_CHECKS) <= set(ruleset.REQUIRED_CHECKS)
    produced = ruleset.workflow_checks(WORKFLOWS)
    monkeypatch.setattr(ruleset, "SAVED_CHECKS", ruleset.REQUIRED_CHECKS)  # once the owner has saved all of them
    for lost in ruleset.REQUIRED_CHECKS:
        kept = rules(*(c for c in ruleset.REQUIRED_CHECKS if c != lost))
        assert ruleset.check_ruleset(kept, produced) == [f"main's rules no longer require the check '{lost}'"]


def test_a_check_not_saved_yet_is_a_warning_not_a_failure() -> None:
    today = rules("security scan")
    assert ruleset.check_ruleset(today, ruleset.workflow_checks(WORKFLOWS)) == []
    (warning,) = ruleset.warnings(today)
    assert "does not require 7 of 8 checks" in warning and "security scan" not in warning
    assert all(c in warning for c in ruleset.REQUIRED_CHECKS if c != "security scan")
    assert "does not require 8 of 8 checks" in ruleset.warnings([])[0]  # counts a lost saved check too


def test_a_check_saved_in_github_but_not_listed_is_named_until_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    some = rules("security scan", "quality gate", "build plugin")
    missing, unlisted = ruleset.warnings(some)
    assert "does not require 5 of 8" in missing and "quality gate" not in missing
    assert unlisted.startswith("main now requires quality gate, build plugin: add to SAVED_CHECKS")
    every = rules(*ruleset.REQUIRED_CHECKS)
    assert len(ruleset.warnings(every)) == 1 and "add to SAVED_CHECKS" in ruleset.warnings(every)[0]
    monkeypatch.setattr(ruleset, "SAVED_CHECKS", ruleset.REQUIRED_CHECKS)
    assert ruleset.warnings(every) == []


def test_a_required_check_no_workflow_reports_is_named() -> None:
    produced = ruleset.workflow_checks(WORKFLOWS)
    problems = ruleset.check_ruleset(rules(*ruleset.REQUIRED_CHECKS, "test (py3.10)"), produced)
    assert problems == ["main's rules require 'test (py3.10)', which no workflow reports on a pull request, so every"
                        " merge would wait on it"]


@pytest.mark.parametrize("answer", [{"message": "Not Found"}, "oops", [1, 2], None])
def test_an_unexpected_answer_fails_closed(answer: Any) -> None:
    with pytest.raises(ruleset.RulesetError, match="not a list of rules"):
        ruleset.required_by_rules(answer)


def test_odd_entries_in_the_rules_are_skipped() -> None:
    odd = [{"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": 5}, "x"]}},
           {"type": "required_status_checks"}]  # fmt: skip
    assert ruleset.required_by_rules(odd) == set()


def write(tmp_path: Path, name: str, text: str) -> Path:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / name).write_text(text)
    return tmp_path


def test_job_names_default_to_the_key_and_expand_two_matrix_values(tmp_path: Path) -> None:
    wf = write(tmp_path, "a.yml", """
on: pull_request
jobs:
  lint: {runs-on: ubuntu-latest}
  t:
    name: t (${{ matrix.os }}, py${{matrix.py}})
    strategy: {matrix: {os: [linux, mac], py: ["3.12"]}}
  odd: not-a-job
""")
    assert ruleset.workflow_checks(wf) == {"lint", "t (linux, py3.12)", "t (mac, py3.12)"}


@pytest.mark.parametrize(
    ("text", "message"),
    [("on: pull_request\njobs:\n  t:\n    name: t (${{ matrix.py }})\n", "can't expand"),
     ("on: [pull_request]\njobs:\n  t:\n    name: t (${{ matrix.py }})\n    strategy: {matrix: {py: []}}\n",
      "can't expand"),
     ("on: push\n", "has no jobs"),
     ("on: [push\n", "can't be read"),
     ("- a list\n", "has no jobs")],
)  # fmt: skip
def test_unreadable_workflows_fail_closed(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ruleset.RulesetError, match=message):
        ruleset.workflow_checks(write(tmp_path, "a.yml", text))


def test_no_workflows_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(ruleset.RulesetError, match="no workflow files"):
        ruleset.workflow_checks(tmp_path / "missing")


def test_main(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps(rules(*ruleset.REQUIRED_CHECKS)))
    assert ruleset.main([str(good)]) == 0
    assert "::warning title=branch rules::main now requires test (py3.11)" in capsys.readouterr().out
    with monkeypatch.context() as m:
        m.setattr(ruleset, "SAVED_CHECKS", ruleset.REQUIRED_CHECKS)
        assert ruleset.main([str(good)]) == 0
        assert capsys.readouterr().out == "branch rules: main requires all 8 checks\n"
    today = tmp_path / "today.json"
    today.write_text(json.dumps(rules("security scan")))
    assert ruleset.main([str(today)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("::warning title=branch rules::main does not require 7 of 8 checks")
    assert "passed with a warning; main still requires every check in SAVED_CHECKS (security scan)" in out
    loose = tmp_path / "loose.json"
    loose.write_text(json.dumps(rules("test (py3.11)")))
    assert ruleset.main([str(loose)]) == 1
    out = capsys.readouterr().out
    assert "no longer require the check 'security scan'" in out and "Require status checks to pass" in out
    assert "::warning" in out and "quality gate" in out and "passed" not in out  # the warning doesn't hide the failure
    unreported = tmp_path / "unreported.json"
    unreported.write_text(json.dumps(rules("security scan", "test (py3.10)")))
    assert ruleset.main([str(unreported)]) == 1
    assert "which no workflow reports" in capsys.readouterr().out
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    assert ruleset.main([str(broken)]) == 2
    assert "broken.json: can't be read as JSON" in capsys.readouterr().err
    assert ruleset.main([str(tmp_path / "none.json")]) == 2
    assert ruleset.main([str(good), "--workflows", str(tmp_path / "nowhere")]) == 2
    assert "no workflow files" in capsys.readouterr().err


def test_the_script_runs_standalone(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps(rules(*ruleset.REQUIRED_CHECKS)))
    run = subprocess.run([sys.executable, str(REPO / "scripts" / "check_ruleset.py"), str(good)],
                         capture_output=True, text=True, check=False)  # fmt: skip
    assert run.returncode == 0, run.stderr


def test_the_workflow_reads_the_rules_and_runs_the_check(tmp_path: Path) -> None:
    text = (WORKFLOWS / "branch-rules.yml").read_text()
    assert "gh api \"repos/$REPO/rules/branches/main\"" in text and "scripts/check_ruleset.py" in text
    assert workflows.check_workflow(WORKFLOWS / "branch-rules.yml") == []
    # Put it on a schedule and the no-send check refuses it: an unattended run may not use the token.
    scheduled = write(tmp_path, "branch-rules.yml", text.replace("  workflow_dispatch:", "  schedule:\n    - cron: '0 9 * * *'"))
    assert any("uses the GitHub token" in p for p in workflows.check_workflow(scheduled / "branch-rules.yml"))


def test_a_job_that_never_runs_on_a_pull_request_is_not_a_check_a_pull_request_gets(tmp_path: Path) -> None:
    wf = write(tmp_path, "a.yml", "on: {schedule: [{cron: '0 9 * * 1'}]}\njobs:\n  scan: {name: weekly scan}\n")
    write(wf, "b.yml", "on: [push, pull_request_target]\njobs:\n  t: {name: pr job}\n")
    write(wf, "c.yml", "on: workflow_dispatch\njobs:\n  t: {name: manual}\n")
    write(wf, "d.yml", "true: pull_request\njobs:\n  t: {name: bare on key}\n")
    write(wf, "e.yml", "on: 5\njobs:\n  t: {name: odd trigger}\n")
    assert ruleset.workflow_checks(wf) == {"pr job", "bare on key"}
    assert "sonarqube" not in ruleset.workflow_checks(WORKFLOWS)  # weekly only
    problems = ruleset.check_ruleset(rules(*ruleset.REQUIRED_CHECKS, "weekly scan"), ruleset.workflow_checks(wf))
    assert "main's rules require 'weekly scan', which no workflow reports on a pull request" in problems[-1]


def test_the_workflow_explains_a_failed_read() -> None:
    text = (WORKFLOWS / "branch-rules.yml").read_text()
    assert "sleep 10; read_rules" in text and "rulesets aren't available there" in text and "exit 1" in text
