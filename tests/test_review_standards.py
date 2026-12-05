"""Review standards as tests (CLAUDE.md, ENTERPRISE_RULES.md rule X3): the standards stay short, and every
file, test or CI check they point to exists, so a rule can't claim a check that isn't there."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STANDARDS = [".claude/CLAUDE.md", "docs/ENTERPRISE_RULES.md", "docs/agents/reviewer.md"]
CODE = re.compile(r"`([^`\n]+)`")
PATHLIKE = re.compile(r"^[\w.-]+(?:/[\w.*-]+)+/?$|^[\w-]+\.(?:py|md|json|yml|txt|in)$")


def _jobs() -> set[str]:
    names = set()
    for wf in (ROOT / ".github" / "workflows").glob("*.yml"):
        names |= set(re.findall(r"^    name: (.+)$", wf.read_text(), flags=re.M))
    return names


def referenced_paths(text: str) -> list[str]:
    """Quoted repo paths (`gtm/core/util.py`, `quality/cases/`), not commands or placeholders."""
    return [s for s in CODE.findall(text) if PATHLIKE.match(s) and "<" not in s]


def missing(paths: list[str], root: Path, base: Path) -> list[str]:
    out = []
    for p in paths:
        hits = list(root.glob(p)) if "*" in p else [root / p]
        if not any(h.exists() for h in hits) and not (base / p).exists():
            out.append(p)
    return out


@pytest.mark.parametrize("doc", STANDARDS)
def test_every_quoted_path_exists(doc: str) -> None:
    path = ROOT / doc
    refs = referenced_paths(path.read_text(encoding="utf-8"))
    assert refs, f"{doc} quotes no paths; the check would pass on nothing"
    assert missing(refs, ROOT, path.parent) == []


@pytest.mark.parametrize("doc", [".claude/CLAUDE.md", "docs/ENTERPRISE_RULES.md"])
def test_every_markdown_link_resolves(doc: str) -> None:
    path = ROOT / doc
    links = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", path.read_text(encoding="utf-8"))
    local = [link for link in links if not re.match(r"[a-z]+:", link)]
    assert local and [link for link in local if not (path.parent / link).exists()] == []


def test_every_ci_check_the_rules_name_is_a_real_job() -> None:
    text = (ROOT / "docs" / "ENTERPRISE_RULES.md").read_text(encoding="utf-8")
    # Short names in "CI (...)" are job names; longer text there describes how CI checks it.
    named = {n for n in re.findall(r"CI \(([a-z ]+)\)", text) if len(n.split()) <= 3}
    assert named == {"quality gate", "security scan", "pull request description", "branch rules"}
    assert named <= _jobs()
    c3 = next(line for line in text.splitlines() if line.startswith("| C3 |"))
    for job in ("test", "build plugin", "security scan", "quality gate", "pull request description", "branch rules"):
        assert job in c3 and any(j.startswith(job) for j in _jobs())


def test_every_rule_says_what_checks_it() -> None:
    rows = [
        line
        for line in (ROOT / "docs" / "ENTERPRISE_RULES.md").read_text().splitlines()
        if re.match(r"\| [A-Z]\d+ \|", line)
    ]
    assert len(rows) >= 50
    ids = [r.split("|")[1].strip() for r in rows]
    assert len(ids) == len(set(ids)), "rule numbers must be unique"
    for row in rows:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        assert len(cells) == 3 and all(cells), row


PRESENT = ["Root cause", "What changed", "Test coverage", "Shortcuts", "Follow-up prediction", "Hook-readiness"]
SHORTCUT = re.compile(r"(?:#\s*|^\s*)shortcut:(.*)", re.M)


def test_claude_md_stays_short_and_points_to_the_rules() -> None:
    text = (ROOT / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 80, "keep CLAUDE.md under 80 lines; detail goes in docs/ENTERPRISE_RULES.md"
    assert "docs/ENTERPRISE_RULES.md" in text and "python3 scripts/quality_gate.py" in text


def test_claude_md_keeps_the_owners_standing_criteria() -> None:
    """Owner, 2026-12-04: named anti-patterns, hard gates, the pre-presentation checklist and the output format."""
    text = (ROOT / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    for must in ("Spam re-check", "Pasted key", "First sending-tool trial run", "100% line and branch coverage"):
        assert must in text
    for step in "ABCDE":
        assert re.search(rf"^{step}\. ", text, flags=re.M), f"checklist step {step} missing"
    assert re.findall(r"^\d\. (.+)$", text.split("## How to present it")[1], flags=re.M) == PRESENT


# The owner's template (2026-12-04), plus Follow-up prediction, Hook-readiness and Review for the six-part format.
TEMPLATE_SECTIONS = [
    "Root cause",
    "What changed",
    "Blast radius",
    "How it was checked (human-verified)",
    "CI (machine-verified)",
    "Safety",
    "Observability",
    "Rollback",
    "Follow-up prediction",
    "Hook-readiness",
    "Council transcript and skipped items",
    "Review",
]


def test_pull_request_template_keeps_its_sections_and_the_six_parts() -> None:
    text = (ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
    assert re.findall(r"^## (.+)$", text, flags=re.M) == TEMPLATE_SECTIONS
    # Each of the six parts has a place: Test coverage and Shortcuts live under "How it was checked".
    for part in PRESENT:
        assert part.lower().split()[0] in text.lower(), part


def shortcuts_without_reason(text: str) -> list[str]:
    """A `shortcut:` note needs at least three words of reason after it."""
    return [m.strip() for m in SHORTCUT.findall(text) if len(m.split()) < 3]


def test_every_shortcut_note_gives_a_reason() -> None:
    bad = []
    for path in [*ROOT.glob("gtm/**/*.py"), *ROOT.glob("hooks/*.py"), *ROOT.glob("scripts/*.py"), ROOT / "cli" / "gtm"]:
        bad += [f"{path.name}: {s!r}" for s in shortcuts_without_reason(path.read_text(encoding="utf-8"))]
    assert bad == []


def test_the_shortcut_audit_catches_a_bare_note() -> None:
    assert shortcuts_without_reason("x = 1  # shortcut: todo\n# shortcut: one fixed wait, revisit if slow") == ["todo"]
    assert shortcuts_without_reason('PATTERN = "shortcut: x"') == []  # not a comment
    assert shortcuts_without_reason('    """\n    shortcut: no') == ["no"]  # a docstring line counts


def test_no_new_coverage_exclusions() -> None:
    """Hard gate 1: a new `pragma: no cover` needs the owner's yes, and then this list changes in the same PR."""
    found = sorted(
        f"{p.relative_to(ROOT)}"
        for p in [*ROOT.glob("gtm/**/*.py"), *ROOT.glob("hooks/*.py"), *ROOT.glob("scripts/*.py")]
        for line in p.read_text(encoding="utf-8").splitlines()
        if "pragma: no cover" in line
    )
    assert found == ["gtm/digest/review.py", "gtm/offboarding/claude_history.py"]


def test_the_path_check_catches_a_missing_file(tmp_path: Path) -> None:
    (tmp_path / "real.py").write_text("")
    refs = referenced_paths("see `real.py`, `gone/away.py`, `quality/*.json`, `gtm start <id>` and `a/<b>.py`")
    assert refs == ["real.py", "gone/away.py", "quality/*.json"]
    assert missing(refs, tmp_path, tmp_path) == ["gone/away.py", "quality/*.json"]


def test_claude_md_is_not_at_the_plugin_root() -> None:
    # The repository root is also the plugin root, and `plugin validate --strict` (CI, build plugin) fails on a
    # CLAUDE.md there. Claude Code reads .claude/CLAUDE.md as project instructions just the same.
    assert not (ROOT / "CLAUDE.md").exists(), "move it to .claude/CLAUDE.md; a root CLAUDE.md fails the plugin build"


def test_the_local_checks_include_the_plugin_build_ci_runs() -> None:
    block = (ROOT / ".claude" / "CLAUDE.md").read_text(encoding="utf-8").split("```")[1]
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    validate = re.findall(r"npx --yes @anthropic-ai/claude-code@[\d.]+ plugin validate \. --strict", ci)
    assert validate, "ci.yml no longer validates the plugin; update this test and .claude/CLAUDE.md together"
    assert validate[0] in block, "CLAUDE.md's checks must run the same plugin validation as CI, same version"
