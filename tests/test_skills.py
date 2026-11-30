"""Skill packaging checks (spec §5) and the shared-brain query helper."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_offboard import ev, lesson

from gtm.brain import index as gindex
from gtm.core.util import render_frontmatter

REPO = Path(__file__).resolve().parents[1]
SKILLS = REPO / "skills"
EXPECTED = {
    "client-brain",
    "crystallize",
    "experiment",
    "friday-review",
    "sending-tool",
    "new-client",
    "offboard-client",
    "shared-brain",
}
USER_ONLY = {"friday-review", "new-client", "offboard-client"}
QUERY = SKILLS / "shared-brain" / "query.py"


def frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    assert m, f"{path} has no frontmatter"
    data = yaml.safe_load(m.group(1))
    assert isinstance(data, dict)
    return data, m.group(2)


def test_expected_skills_present() -> None:
    assert {p.name for p in SKILLS.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))} == EXPECTED


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_skill_frontmatter(name: str) -> None:
    path = SKILLS / name / "SKILL.md"
    data, body = frontmatter(path)
    assert data["name"] == name
    assert set(data) <= {"name", "description", "when_to_use", "disable-model-invocation", "allowed-tools"}
    listing = data["description"] + data.get("when_to_use", "")
    assert 0 < len(listing) <= 1536
    assert len(path.read_text().splitlines()) < 200
    assert body.lstrip().startswith(f"# /gtm:{name}")
    if name in USER_ONLY:
        assert data.get("disable-model-invocation") is True
    else:
        assert "disable-model-invocation" not in data and data.get("when_to_use")
    if "allowed-tools" in data:
        assert (
            "Bash(*)" not in data["allowed-tools"]
            and "Bash(python3 ${CLAUDE_PLUGIN_ROOT}/scripts/*)" in data["allowed-tools"]
        )


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_referenced_files_exist(name: str) -> None:
    text = (SKILLS / name / "SKILL.md").read_text()
    for link in re.findall(r"\]\(([^)#:]+)\)", text):
        assert (SKILLS / name / link).is_file(), f"{name}: broken link {link}"
    for script in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/((?:scripts|skills)/[\w./-]+\.py)", text):
        assert (REPO / script).is_file() or script.startswith("scripts/friday_prep"), f"{name}: missing {script}"


def test_skills_never_reference_agency_admins() -> None:
    for path in SKILLS.rglob("*.md"):
        text = path.read_text().lower()
        assert "platform admin" not in text and "maintainer approvals" not in text, path


def query(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(QUERY), *args], capture_output=True, text=True, cwd=cwd, check=False, timeout=60
    )


@pytest.fixture
def brain(shared_brain: Path) -> Path:
    def write(name: str, data: dict[str, Any]) -> None:
        (shared_brain / "lessons" / f"{name}.md").write_text(render_frontmatter(data, "\nNotes.\n"))

    write("question", lesson("les-20261128-question-q1q1", "segment", [ev("a", 0.5, n=1), ev("b", 0.6, n=2)]))
    other = lesson("les-20261128-retail-r1r1", "segment", [ev("a", 0.3, n=1), ev("b", 0.4, n=2)])
    other["applies_to"]["verticals"] = ["retail"]
    other["pattern_keys"] = ["cta.soft_ask"]
    write("retail", other)
    write("cand", lesson("les-20261128-cand-c1c1", "segment", [ev("a", 0.5)], status="candidate"))
    gindex.write_index(shared_brain)
    return shared_brain


def test_query_ranks_in_segment_first(brain: Path) -> None:
    proc = query("--shared", str(brain), "--vertical", "fintech", "--json")
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout)
    assert [(r["id"], r["in_segment"]) for r in rows] == [
        ("les-20261128-question-q1q1", True),
        ("les-20261128-retail-r1r1", False),
    ]
    inactive = json.loads(query("--shared", str(brain), "--include-inactive", "--json").stdout)
    assert "les-20261128-cand-c1c1" in {r["id"] for r in inactive}


def test_query_filters_and_text_output(brain: Path, tmp_path: Path) -> None:
    out = query("--shared", str(brain), "--pattern-key", "cta.soft_ask", "--vertical", "fintech").stdout
    assert "les-20261128-retail-r1r1" in out and "OUT-OF-SEGMENT" in out and "question-q1q1" not in out
    assert "les-20261128-question-q1q1" in query("--shared", str(brain), "--family", "subject_line").stdout
    assert "new hypothesis" in query("--shared", str(brain), "--channel", "linkedin").stdout
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"segment": {"verticals": ["retail"]}, "channels": ["email"]}))
    rows = json.loads(query("--shared", str(brain), "--client-json", str(client), "--json").stdout)
    assert rows[0]["id"] == "les-20261128-retail-r1r1" and rows[0]["in_segment"]
    missing = query("--shared", str(tmp_path / "nope"), cwd=tmp_path)
    assert missing.returncode == 2 and "build_index.py" in missing.stderr
