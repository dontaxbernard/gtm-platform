"""Property tests for offboarding's zero-data guarantee on the shared brain (gtm/offboarding/offboard.py)."""

from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from conftest import build_shared, examples
from hypothesis import given, settings
from hypothesis import strategies as st
from test_offboard import SALT, ev, lesson

from gtm.core.config import load_config
from gtm.core.util import read_frontmatter, render_frontmatter
from gtm.experiments import promotion
from gtm.offboarding import offboard
from gtm.safety import anonymize

COMPANIES = ("northwind-pay", "ledgerly", "carewell-clinics", "brightpath-health")
TODAY = date(2026, 12, 4)
PROMO = load_config(None)["promotion"]


def ref(cid: str) -> str:
    return anonymize.client_ref(cid, SALT)


evidence_item = st.tuples(
    st.sampled_from(COMPANIES),
    st.floats(-0.9, 2.0).filter(lambda x: abs(x) > 0.01),
    st.sampled_from(["low", "medium", "high"]),
    st.sampled_from(["fintech", "healthtech", "saas"]),
)
brain = st.fixed_dictionaries(
    {
        "lessons": st.lists(
            st.tuples(
                st.lists(evidence_item, min_size=1, max_size=5),
                st.sampled_from(["segment", "universal"]),
                st.sampled_from(["active", "candidate"]),
            ),
            min_size=1,
            max_size=5,
        ),
        "playbooks": st.lists(st.lists(st.sampled_from(COMPANIES), min_size=1, max_size=3, unique=True), max_size=3),
    }
)


def _write(root: Path, spec: dict[str, Any]) -> None:
    for i, (items, scope, status) in enumerate(spec["lessons"]):
        evidence = [ev(cid, round(lift, 3), conf, vertical, n=j + 1) for j, (cid, lift, conf, vertical) in enumerate(items)]
        # Start from a consistent brain: summaries match the evidence, and only entries that meet the bar are active.
        if status == "active" and promotion.scope_problems(evidence, scope, PROMO, "positive"):
            status = "candidate"
        data = lesson(f"les-20261128-prop-{i:04d}", scope, evidence, status=status)
        data["confidence"] = promotion.weakest_confidence(evidence)
        (root / "lessons" / f"prop-{i}.md").write_text(render_frontmatter(data, "\nNotes.\n"))
    pb_dir = root / "playbooks" / "email"
    pb_dir.mkdir(parents=True, exist_ok=True)
    for i, companies in enumerate(spec["playbooks"]):
        body = {"id": f"pb-{i}", "status": "active", "source": {"client_refs": [ref(c) for c in companies]}}
        (pb_dir / f"pb-{i}.yaml").write_text(yaml.safe_dump(body))


def _refs_in_files(root: Path) -> dict[str, int]:
    text = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file())
    return {c: text.count(ref(c)) for c in COMPANIES}


@given(brain, st.sampled_from(COMPANIES))
@settings(max_examples=examples(25))
def test_offboarding_leaves_no_trace_and_keeps_everyone_else(spec: dict[str, Any], leaving: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = build_shared(Path(tmp) / "shared")
        _write(root, spec)
        before = _refs_in_files(root)
        offboard.remove_client(root, ref(leaving), TODAY)
        after = _refs_in_files(root)

        # Zero data: the leaving company's ref is gone from every file, index included.
        assert after[leaving] == 0
        promo = load_config(root)["promotion"]
        for path in (root / "lessons").glob("prop-*.md"):
            data, _ = read_frontmatter(path)
            kept = data["evidence"]
            assert kept, "an entry left with no evidence must be deleted, not kept empty"
            # Summaries are recomputed from what is left.
            assert promotion.summary_problems(data) == []
            # Anything still active meets the bar for the scope it now claims.
            if data["status"] == "active":
                assert promotion.scope_problems(kept, data["scope"], promo, data.get("polarity")) == []
        for path in (root / "playbooks").rglob("*.yaml"):
            assert yaml.safe_load(path.read_text())["source"]["client_refs"]

        # Nobody else's evidence was touched: every other company keeps the same mentions in lessons.
        def lesson_mentions(c: str) -> int:
            return sum(p.read_text().count(ref(c)) for p in (root / "lessons").glob("prop-*.md"))

        expected = {c: sum(1 for items, _, _ in spec["lessons"] for it in items if it[0] == c) for c in COMPANIES}
        for c in COMPANIES:
            if c == leaving:
                continue
            survivors = sum(
                1
                for items, _, _ in spec["lessons"]
                if any(it[0] != leaving for it in items)
                for it in items
                if it[0] == c
            )
            assert lesson_mentions(c) == survivors
            assert survivors <= expected[c]
            assert after[c] <= before[c]

        # Running it again finds nothing more to remove.
        again = offboard.remove_client(root, ref(leaving), TODAY)
        assert again["entries_changed"] == again["playbooks_changed"] == 0
