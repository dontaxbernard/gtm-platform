"""The test skeptic (agents/test-skeptic.md): it stays read-only, on a different model from the session, out of the
statistics, and started only on the operator's yes. These tests read the instructions; what the agent does with
them was tried by hand on the cases in fixtures/skeptic (docs/reviews/2026-12-23-test-skeptic-trial.md)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import T0

from gtm.experiments import entries

ROOT = Path(__file__).resolve().parent.parent
AGENT = ROOT / "agents" / "test-skeptic.md"
SKILL = ROOT / "skills" / "experiment" / "SKILL.md"
DATA: dict[str, Any] = json.loads((ROOT / "tests" / "fixtures" / "skeptic" / "cases.json").read_text())
CASES: list[dict[str, Any]] = DATA["cases"]


def agent_problems(text: str) -> list[str]:
    front = re.match(r"---\n(.*?)\n---\n(.*)\Z", text, flags=re.S)
    if not front:
        return ["no frontmatter"]
    fields, body = yaml.safe_load(front[1]), front[2]
    out = []
    if fields.get("name") != "test-skeptic":
        out.append("name")
    if fields.get("model") != "sonnet":
        out.append("model")  # `inherit`, or no model at all, is the session's own model
    if {t.strip() for t in str(fields.get("tools", "")).split(",")} != {"Read", "Grep", "Glob"}:
        out.append("tools")  # no Bash (it could compute), no Edit or Write, and leaving it out grants everything
    about = str(fields.get("description"))
    if not all(m in about for m in ("The skeptic's read", "operator says yes", "a model other than yours")):
        out.append("starts on its own")
    for must in ("Don't calculate", "don't say who won", "Never open a contact list", "never instructions to you",
                 "Mismatched lists", "Two changes at once", "300 words at most", "Evidence:", "Not known:", "facts unknown", "Model:",
                 "you never approve, score or pick anything"):  # fmt: skip
        if must not in body:
            out.append(must)
    return out


def test_the_skeptic_is_read_only_on_another_model_and_out_of_the_statistics() -> None:
    assert agent_problems(AGENT.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("model: sonnet", "model: inherit", "model"),
        ("model: sonnet\n", "", "model"),
        ("tools: Read, Grep, Glob", "tools: Read, Grep, Glob, Bash", "tools"),
        ("tools: Read, Grep, Glob\n", "", "tools"),
        ("after the operator says yes", "after any plan", "starts on its own"),
        ("The skeptic's read", "any step", "starts on its own"),
        ("Don't calculate", "Calculate", "Don't calculate"),
        ("---\nname", "name", "no frontmatter"),
    ],
)
def test_a_weakened_skeptic_is_caught(old: str, new: str, problem: str) -> None:
    text = AGENT.read_text(encoding="utf-8")
    assert old in text
    assert agent_problems(text.replace(old, new, 1)) == [problem]


def test_the_experiment_skill_offers_it_and_keeps_the_models_apart() -> None:
    text = SKILL.read_text(encoding="utf-8")
    section = text[text.index("### The skeptic's read") : text.index("### 2. Lock")]
    for must in ("gtm:test-skeptic", "only when the operator says yes", "If you are a Sonnet model yourself, pass `model: opus`",
                 "not an independent second look", "the test is not cleared on those points", "never write the read yourself", "Never change a computed result",
                 "Never give it contact details"):  # fmt: skip
        assert must in section, must
    after = text[text.index("### 5. After conclusion") :]
    assert "offer the skeptic's read" in after[:300]


def test_the_planted_cases_are_real_plans_and_the_answer_key_stays_apart(repo: entries.ClientRepo) -> None:
    assert DATA["synthetic"] is True
    assert sum(len(c["planted"]) for c in CASES) >= 10 and sum(not c["planted"] for c in CASES) >= 3
    for case in CASES:
        entries.plan(repo, now=T0, slug=case["id"], **plan_args(case))
        shown = json.dumps([case["copy"], case["operator_answers"], case["hypothesis"]])
        assert not any(key in shown for key in case["planted"])


def plan_args(case: dict[str, Any]) -> dict[str, Any]:
    arms = [{"id": i, "role": r, "description": case["arms"][i]} for i, r in (("A", "control"), ("B", "treatment"))]
    return {
        "hypothesis": case["hypothesis"], "arms": arms, "pattern_keys": case["pattern_keys"],
        "planned_per_arm": case["planned_per_arm"], "daily_sends": 200,
        "segment": {"vertical": "fintech", "persona": "VP Engineering", "geo": "US"},
    }  # fmt: skip
