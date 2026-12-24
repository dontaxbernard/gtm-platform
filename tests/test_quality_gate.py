"""The quality gate (docs/ENTERPRISE_RULES.md, rules Q1 to Q8): it passes on this repository, and it fails when it should."""

from __future__ import annotations

import ast
import json
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from gtm.quality import gate

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the gate's inputs (cases, config, README and docs); the rest links back, so links resolve."""
    shutil.copytree(ROOT / "quality", tmp_path / "quality")
    shutil.copytree(ROOT / "docs", tmp_path / "docs")
    shutil.copy(ROOT / "README.md", tmp_path / "README.md")
    for entry in ROOT.iterdir():
        if not (tmp_path / entry.name).exists() and entry.name not in (".git", ".venv"):
            (tmp_path / entry.name).symlink_to(entry)
    return tmp_path


def _failed(root: Path) -> list[gate.Check]:
    return [c for c in gate.run_gate(root) if not c.passed]


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_this_repository_passes_the_gate() -> None:
    checks = gate.run_gate()
    assert checks and all(c.passed for c in checks), [c for c in checks if not c.passed]
    assert {c.name for c in checks} >= {"engine: stats-clear-winner", "sections: ENTERPRISE_RULES.md"}


def test_approved_answers_say_what_their_case_is_about() -> None:
    """A wrong answer blessed by mistake is caught: each case's approved outcome is pinned here too."""
    answers = {p.stem: json.loads(p.read_text())["expected"] for p in (ROOT / "quality" / "cases").glob("*.json")}
    playbook = answers.pop("sales-playbook-lessons")  # a proven win is advice, an old, weak one only a hint
    assert [(x["section"], x["sure"].split(" ")[0]) for x in playbook] == [("worked", "Strong"), ("hurt", "Clearly"),
                                                                           ("hint", "Weak")]  # fmt: skip
    assert "bounces 7.7% (limit 3.0%)" in playbook[1]["avoid"] and not playbook[0]["avoid"]
    assert "Old result" in playbook[2]["facts"] and "Chance it's right" not in playbook[2]["facts"]
    outcomes = {k: v.get("outcome") or (v["verdict"], v["reason"]) for k, v in answers.items()}
    assert outcomes == {
        "stats-clear-winner": "win",
        "stats-no-difference": "inconclusive",
        "stats-guardrail-breach": "loss",
        "stats-spam-not-measured": "win",
        "digest-two-companies-promote-segment": ("promote_segment", None),
        "digest-one-company-is-a-candidate": ("candidate", "single_client"),
        "digest-guardrail-failure-rejects": ("reject", "guardrail_failures"),
        "digest-spam-not-measured-is-not-promoted": ("reject", "below_min_confidence"),
        "report-ledger-row": "win",
    }
    # The ledger row says what a manager needs to read it: counts, the version compared, and where numbers came from.
    row = answers["report-ledger-row"]
    assert row["compared"] == "B vs A" and row["p_beat"] == "99.8%" and row["data"].startswith("Real: entered by hand")
    assert row["counts"].startswith("A: 12 positive replies of 1,200 (1.0%)")
    # Missing counts read as not measured, never as a 0% rate (rule H2).
    # A win with a guardrail not measured is capped at low, so the digest can't promote it.
    assert answers["stats-spam-not-measured"]["guardrails_not_measured"] == ["spam_complaint_rate"]
    assert answers["stats-spam-not-measured"]["confidence"] == "low"
    assert answers["stats-spam-not-measured"]["per_arm"]["A"]["spam_complaint_rate"] is None
    assert answers["stats-clear-winner"]["per_arm"]["A"]["spam_complaint_rate"] == 0.0


def test_a_changed_engine_answer_fails(repo: Path) -> None:
    path = repo / "quality" / "cases" / "stats-clear-winner.json"
    case = json.loads(path.read_text())
    case["expected"]["outcome"] = "inconclusive"
    path.write_text(json.dumps(case))
    [bad] = _failed(repo)
    assert bad.name == "engine: stats-clear-winner" and bad.score < 1 and "--bless" in bad.detail


def test_a_tiny_number_drift_fails(repo: Path) -> None:
    path = repo / "quality" / "cases" / "stats-no-difference.json"
    case = json.loads(path.read_text())
    case["expected"]["p_beat_control"] += 0.0001
    path.write_text(json.dumps(case))
    [bad] = _failed(repo)
    assert 0.99 < bad.score < 1


def test_bless_approves_the_current_answer(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = repo / "quality" / "cases" / "stats-clear-winner.json"
    case = json.loads(path.read_text())
    approved = case["expected"]
    case["expected"] = {"outcome": "made up"}
    path.write_text(json.dumps(case))
    assert gate.main(["--root", str(repo)]) == 1
    assert gate.main(["--root", str(repo), "--bless", "stats-clear-winner"]) == 0
    assert json.loads(path.read_text())["expected"] == approved
    assert gate.main(["--root", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "FAIL" in out and "approved the current answer" in out and "23 of 23 checks passed" in out


def test_bless_of_a_missing_case_is_refused(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert gate.main(["--root", str(repo), "--bless", "no-such-case"]) == 2
    assert "no-such-case.json" in capsys.readouterr().out


def test_a_missing_section_fails_and_is_named(repo: Path) -> None:
    _edit(repo / "docs" / "ENTERPRISE_RULES.md", "## H. Honest numbers", "## Numbers")
    [bad] = _failed(repo)
    assert bad.name == "sections: ENTERPRISE_RULES.md" and bad.detail == "missing: H. Honest numbers"
    assert 0 < bad.score < 1


def test_a_near_miss_heading_still_fails(repo: Path) -> None:
    _edit(repo / "README.md", "## Known limitations", "## Known limitation")
    [bad] = _failed(repo)
    assert bad.detail == "missing: Known limitations" and bad.score > 0.9


def test_a_heading_inside_a_code_block_does_not_count(repo: Path) -> None:
    _edit(repo / "docs" / "YOUR_DATA.md", "## When I leave", "```\n## When I leave\n```")
    [bad] = _failed(repo)
    assert bad.detail == "missing: When I leave"


def test_a_missing_document_fails(repo: Path) -> None:
    (repo / "docs" / "CI_CD.md").unlink()
    failed = {c.name: c.detail for c in _failed(repo)}
    assert failed["document: docs/CI_CD.md"] == "file is missing"
    assert "CI_CD.md" in failed["links: README.md"]  # and every link to it now points at nothing


@pytest.mark.parametrize("label", ["", "Estimated", "about 5%", "-"])
def test_a_results_row_not_marked_real_or_simulated_fails(repo: Path, label: str) -> None:
    _edit(
        repo / "README.md",
        "| Emails sent to prospects | **0** | Real |",
        f"| Emails sent to prospects | **0** | {label} |",
    )
    [bad] = _failed(repo)
    assert bad.name == "honest numbers: README.md" and "Emails sent to prospects" in bad.detail


@pytest.mark.parametrize("header", ["| What | Number | Source |", "| What | Number | Real |"])
def test_removing_the_real_or_simulated_column_fails_closed(repo: Path, header: str) -> None:
    _edit(repo / "README.md", "| What | Number | Real or simulated |", header)
    [bad] = _failed(repo)
    assert bad.name == "honest numbers: README.md" and "no results table" in bad.detail


def test_the_gate_cannot_be_loosened_quietly() -> None:
    """Dropping a document, a section or the honesty check from the gate has to change this test too."""
    docs = {d["path"]: d for d in json.loads((ROOT / "quality" / "gate.json").read_text())["documents"]}
    assert set(docs) == {
        "docs/ENTERPRISE_RULES.md",
        "README.md",
        "docs/CUSTOMER_GUIDE.md",
        "docs/YOUR_DATA.md",
        "docs/SECURITY.md",
        "docs/CI_CD.md",
    }
    assert docs["README.md"].get("honest_numbers") is True
    assert len(docs["docs/ENTERPRISE_RULES.md"]["sections"]) == 13
    assert gate.PASS == 1.0
    assert len(list((ROOT / "quality" / "cases").glob("*.json"))) == 10
    assert set(gate.RUNNERS) == {"stats.analyze", "digest.verdict", "report.row", "sales_playbook.lessons"}


def test_honesty_reads_only_tables_with_the_column() -> None:
    text = "\n".join(
        [
            "| What | Number |",
            "|---|---|",
            "| Sends | 5 |",  # no Real-or-simulated column: not this check's job
            "",
            "| What | Number | Real or simulated |",
            "|:--|--:|:--|",
            "| A | 1 | **Simulated** (rehearsal) |",
            "| B | 2 | real |",
            "| C | 3 |",  # the cell is missing
            "Prose ends the table.",
            "| D | 4 | Guess |",  # a new table without the header
        ]
    )
    assert gate.unlabeled_rows(text) == ["C"]


@pytest.mark.parametrize(
    "config",
    [
        [],
        {},
        {"documents": "README.md"},
        {"documents": [{"path": "README.md"}]},
        {"documents": [{"path": "README.md", "sections": []}]},
        {"documents": [{"path": 3, "sections": ["Docs"]}]},
    ],
)
def test_a_malformed_config_is_refused(repo: Path, config: Any, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "quality" / "gate.json").write_text(json.dumps(config))
    assert gate.main(["--root", str(repo)]) == 2
    assert "quality/gate.json" in capsys.readouterr().out


def test_unreadable_config_is_refused(repo: Path) -> None:
    (repo / "quality" / "gate.json").write_text("{not json")
    with pytest.raises(gate.GateError, match=r"gate\.json"):
        gate.run_gate(repo)


def test_no_cases_is_refused(repo: Path) -> None:
    for p in (repo / "quality" / "cases").glob("*.json"):
        p.unlink()
    with pytest.raises(gate.GateError, match="no engine cases"):
        gate.run_gate(repo)


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ({"runs": "stats.analyze", "input": {}}, "needs 'runs', 'input' and 'expected'"),
        ([1, 2], "needs 'runs'"),
        ({"runs": "os.system", "input": {}, "expected": {}}, "unknown engine function 'os.system'"),
    ],
)
def test_a_malformed_case_is_refused(repo: Path, case: Any, message: str) -> None:
    (repo / "quality" / "cases" / "bad.json").write_text(json.dumps(case))
    with pytest.raises(gate.GateError, match=re.escape(message)):
        gate.run_gate(repo)


def test_bad_engine_input_is_an_error_not_a_pass(repo: Path) -> None:
    case = {
        "runs": "stats.analyze",
        "input": {"counts": {}, "arms": [], "primary_metric": "reply_rate"},
        "expected": {},
    }
    (repo / "quality" / "cases" / "bad.json").write_text(json.dumps(case))
    with pytest.raises(ValueError, match="at least two arms"):
        gate.run_gate(repo)


def test_the_gate_runs_with_no_network_and_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "BRAINTRUST_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(key, raising=False)

    def no_network(*_: Any, **__: Any) -> None:
        raise AssertionError("the quality gate tried to open a network connection")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    assert all(c.passed for c in gate.run_gate())


def test_the_gate_imports_only_offline_scorers() -> None:
    """Rule Q7: model-graded scorers need a key and send text out; adding one needs the owner's approval."""
    tree = ast.parse((ROOT / "gtm" / "quality" / "gate.py").read_text())
    used = {
        a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "autoevals" for a in n.names
    }
    assert used == {"JSONDiff", "ListContains"}
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not {m for m in imported if m and m.split(".")[0] in {"openai", "anthropic", "litellm", "braintrust"}}
    assert not any(m and m.startswith("autoevals.") for m in imported)


def test_autoevals_is_pinned_to_an_exact_version() -> None:
    assert "autoevals==0.6.2" in (ROOT / "requirements.in").read_text().splitlines()
    assert "autoevals==0.6.2 \\" in (ROOT / "requirements.txt").read_text()


def test_ci_runs_the_gate() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "name: quality gate" in ci and "python scripts/quality_gate.py" in ci


def test_the_script_runs(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "quality_gate.py")], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "quality gate: 23 of 23 checks passed" in done.stdout


def test_a_changed_digest_verdict_fails(repo: Path) -> None:
    _edit(repo / "quality" / "cases" / "digest-one-company-is-a-candidate.json", '"single_client"', '"contested"')
    assert [c.name for c in _failed(repo)] == ["engine: digest-one-company-is-a-candidate"]


def test_a_digest_case_missing_its_evidence_is_an_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    case = repo / "quality" / "cases" / "digest-one-company-is-a-candidate.json"
    data = json.loads(case.read_text())
    del data["input"]["evidence"]
    case.write_text(json.dumps(data))
    with pytest.raises(gate.GateError, match="refused the case's input \\(KeyError: 'evidence'\\)"):
        gate.run_gate(repo)
    assert gate.main(["--root", str(repo)]) == 2
    assert "digest-one-company-is-a-candidate.json: the engine refused" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("line", "broken"),
    [("See [the guide](docs/NOPE.md).", "docs/NOPE.md"),
     ("See [limits](#no-such-section).", "#no-such-section"),
     ("See [rules](docs/ENTERPRISE_RULES.md#no-such-rule).", "docs/ENTERPRISE_RULES.md#no-such-rule"),
     ("The code is in `gtm/sending/nope.py`.", "gtm/sending/nope.py")],
)  # fmt: skip
def test_a_broken_link_or_quoted_path_in_the_readme_fails(repo: Path, line: str, broken: str) -> None:
    _edit(repo / "README.md", "## Known limitations\n", f"## Known limitations\n\n{line}\n")
    failed = _failed(repo)
    assert [c.name for c in failed] == ["links: README.md"] and broken in failed[0].detail


def test_good_links_pass_and_code_blocks_and_web_links_are_skipped(repo: Path) -> None:
    _edit(repo / "README.md", "## Known limitations\n",
          "## Known limitations\n\n[ok](docs/ENTERPRISE_RULES.md#q-the-quality-gate) [web](https://example.com/x) "
          "[here](#known-limitations) `gtm/quality/*.py` `docs/`\n\n```\n[gone](docs/GONE.md) `gtm/gone.py`\n```\n")
    assert _failed(repo) == []


def test_slug_matches_githubs_anchors() -> None:
    assert gate.slug("Q. The quality gate") == "q-the-quality-gate"
    assert gate.slug("What runs where: CI, merge") == "what-runs-where-ci-merge"


def test_stats_cases_only_use_counts_a_snapshot_would_store() -> None:
    # Audit M5: an approved answer for counts the engine refuses to import (bounces plus delivered above
    # contacted) pins behavior no real campaign can reach.
    from gtm.sending import snapshots

    for path in sorted((gate.ROOT / "quality" / "cases").glob("stats-*.json")):
        for arm, counts in json.loads(path.read_text(encoding="utf-8"))["input"]["counts"].items():
            snapshots.normalize_arm({"arm_ref": arm, **counts})  # raises SnapshotError on impossible counts
