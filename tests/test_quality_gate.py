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
    """A copy of the gate's inputs: the cases, the config and the documents it reads."""
    shutil.copytree(ROOT / "quality", tmp_path / "quality")
    for doc in json.loads((ROOT / "quality" / "gate.json").read_text())["documents"]:
        (tmp_path / doc["path"]).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / doc["path"], tmp_path / doc["path"])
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
    outcomes = {
        p.stem: json.loads(p.read_text())["expected"]["outcome"] for p in (ROOT / "quality" / "cases").glob("*.json")
    }
    assert outcomes == {
        "stats-clear-winner": "win",
        "stats-no-difference": "inconclusive",
        "stats-guardrail-breach": "loss",
    }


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
    assert "FAIL" in out and "approved the current answer" in out and "9 of 9 checks passed" in out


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
    [bad] = _failed(repo)
    assert bad.name == "document: docs/CI_CD.md" and bad.detail == "file is missing"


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
        "docs/YOUR_DATA.md",
        "docs/SECURITY.md",
        "docs/CI_CD.md",
    }
    assert docs["README.md"].get("honest_numbers") is True
    assert len(docs["docs/ENTERPRISE_RULES.md"]["sections"]) == 13
    assert gate.PASS == 1.0
    assert len(list((ROOT / "quality" / "cases").glob("*.json"))) == 3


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
    assert "autoevals==0.6.0" in (ROOT / "requirements.in").read_text().splitlines()
    assert "autoevals==0.6.0 \\" in (ROOT / "requirements.txt").read_text()


def test_ci_runs_the_gate() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "name: quality gate" in ci and "python scripts/quality_gate.py" in ci


def test_the_script_runs(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "quality_gate.py")], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "quality gate: 9 of 9 checks passed" in done.stdout
