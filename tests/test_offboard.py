"""Offboarding evidence removal (spec §9.4 step 3)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from gtm import anonymize, offboard, promotion
from gtm.util import read_frontmatter, render_frontmatter
from gtm.validation import validate_repo

SALT = "test-salt-not-secret"
TODAY = date(2026, 12, 4)


def ref(cid: str) -> str:
    return anonymize.client_ref(cid, SALT)


def ev(cid: str, lift: float, conf: str = "medium", vertical: str = "fintech", n: int = 1) -> dict[str, Any]:
    return {
        "client_ref": ref(cid),
        "decision_id": f"dec-2026110{n}-question-subjects-a{n}b2",
        "relative_lift": lift,
        "ci95_relative": [0.05, 1.2],
        "delivered_per_arm": 1150,
        "confidence": conf,
        "provenance": "api",
        "vertical": vertical,
        "outcome": "win",
    }


def lesson(lesson_id: str, scope: str, evidence: list[dict[str, Any]], status: str = "active") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "id": lesson_id,
        "title": "Question subjects for technical buyers",
        "status": status,
        "scope": scope,
        "polarity": "positive",
        "channel": "email",
        "applies_to": {
            "verticals": ["fintech", "healthtech"],
            "personas": ["VP Engineering"],
            "company_sizes": [],
            "offer_types": [],
            "geos": [],
        },
        "pattern_keys": ["subject_line.question"],
        "confidence": "medium",
        "validation_level": "leading",
        "evidence": evidence,
        "effect_range_relative": promotion.effect_range(evidence),
        "mechanism": "A question about {{trigger_event}} lets a time-poor technical buyer self-qualify in one read.",
        "how_to_apply": "Phrase the subject as a yes/no question about the trigger.",
        "boundary": "Non-technical buyers.",
        "efficacy": {"applications": 0, "wins_when_applied": 0, "baseline_win_rate": None, "status": "unmeasured"},
        "first_promoted": "2026-11-28",
        "last_validated": "2026-11-28",
        "review_by": "2027-02-26",
    }


@pytest.fixture
def shared(shared_brain: Path) -> Path:
    write = lambda name, data: (shared_brain / "lessons" / f"{name}.md").write_text(  # noqa: E731
        render_frontmatter(data, "\nNotes.\n")
    )
    a, b, c = "northwind-pay", "ledgerly", "carewell-clinics"
    write(
        "universal",
        lesson(
            "les-20261128-universal-u1u1",
            "universal",
            [ev(a, 0.5, n=1), ev(b, 0.6, n=2), ev(c, 0.4, vertical="healthtech", n=3)],
        ),
    )
    write(
        "universal-drops",
        lesson(
            "les-20261128-universal-drop-u2u2",
            "universal",
            [ev(a, 0.5, n=1), ev(c, 0.4, vertical="healthtech", n=3), ev(b, 0.3, n=4)],
        ),
    )
    write("segment", lesson("les-20261128-segment-s1s1", "segment", [ev(a, 0.5, n=1), ev(b, 0.6, n=2)]))
    write("candidate", lesson("les-20261128-candidate-c1c1", "segment", [ev(a, 0.5, n=1)], status="candidate"))
    write("untouched", lesson("les-20261128-untouched-t1t1", "segment", [ev(b, 0.5, n=2), ev(c, 0.6, n=3)]))
    pb_dir = shared_brain / "playbooks" / "email"
    pb_dir.mkdir(parents=True)
    (pb_dir / "pb-1.yaml").write_text(
        yaml.safe_dump({"id": "pb-1", "status": "active", "source": {"client_refs": [ref(a)], "decision_refs": []}})
    )
    (pb_dir / "pb-2.yaml").write_text(
        yaml.safe_dump({"id": "pb-2", "status": "active", "source": {"client_refs": [ref(a), ref(b)]}})
    )
    return shared_brain


def fm(shared: Path, name: str) -> dict[str, Any]:
    return read_frontmatter(shared / "lessons" / f"{name}.md")[0]


def test_remove_client(shared: Path) -> None:
    summary = offboard.remove_client(shared, ref("carewell-clinics"), TODAY)
    assert summary["client_ref"] == ref("carewell-clinics")
    universal = fm(shared, "universal")
    assert universal["status"] == "active" and universal["scope"] == "segment"  # 2 fintech clients remain
    assert universal["effect_range_relative"] == [0.5, 0.6]
    assert len(universal["evidence"]) == 2 and universal["last_validated"] == "2026-12-04"
    untouched = fm(shared, "untouched")
    assert untouched["status"] == "candidate"
    assert "Demoted to candidate on 2026-12-04" in read_frontmatter(shared / "lessons" / "untouched.md")[1]
    assert fm(shared, "segment")["evidence"][0]["client_ref"] == ref("northwind-pay")  # not this client
    assert summary["entries_changed"] == 3 and summary["entries_demoted"] == 3
    issues = validate_repo(shared)
    assert not [i for i in issues if i.path.endswith(".md") and "lessons" in i.path], issues


def test_remove_client_deletes_what_only_it_supported(shared: Path) -> None:
    summary = offboard.remove_client(shared, ref("northwind-pay"), TODAY)
    # A lesson and a playbook built only from this company are deleted, text and all.
    assert not (shared / "lessons" / "candidate.md").exists()
    assert not (shared / "playbooks" / "email" / "pb-1.yaml").exists()
    deleted = [e for e in summary["entries"] if e["status_after"] == "deleted"]
    assert [e["id"] for e in deleted] == ["les-20261128-candidate-c1c1"]
    assert {p["id"]: p["status_after"] for p in summary["playbooks"]}["pb-1"] == "deleted"
    assert fm(shared, "segment")["status"] == "candidate"
    pb2 = yaml.safe_load((shared / "playbooks" / "email" / "pb-2.yaml").read_text())
    assert pb2["status"] == "active" and pb2["source"]["client_refs"] == [ref("ledgerly")]
    assert "deleted" in offboard.render_markdown(summary)
    index = json.loads((shared / "index.json").read_text())
    assert "les-20261128-candidate-c1c1" not in {e["id"] for e in index["entries"]["lessons"]}


def test_unknown_ref_changes_nothing(shared: Path) -> None:
    before = {p.name: p.read_text() for p in (shared / "lessons").glob("*.md")}
    summary = offboard.remove_client(shared, "c-00000000", TODAY)
    assert summary["entries_changed"] == 0
    assert before == {p.name: p.read_text() for p in (shared / "lessons").glob("*.md")}


def test_rejects_non_refs(shared: Path) -> None:
    with pytest.raises(offboard.OffboardError):
        offboard.remove_client(shared, "northwind-pay", TODAY)


def test_cli_with_salt(shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    monkeypatch.setenv("GTM_REF_SALT", SALT)
    out_json, out_md = tmp_path / "s.json", tmp_path / "s.md"
    assert (
        offboard.main(
            [
                "--shared",
                str(shared),
                "--client-id",
                "carewell-clinics",
                "--summary-json",
                str(out_json),
                "--summary-md",
                str(out_md),
            ]
        )
        == 0
    )
    text = out_md.read_text()
    assert (
        ref("carewell-clinics") in text and "carewell" not in text.lower() and "Carewell" not in capsys.readouterr().out
    )
    assert json.loads(out_json.read_text())["entries_demoted"] == 3


def test_cli_without_salt(shared: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GTM_REF_SALT", raising=False)
    assert offboard.main(["--shared", str(shared), "--client-id", "carewell-clinics"]) == 2
    assert offboard.main(["--shared", str(shared), "--client-ref", "bad"]) == 2


def test_promotion_helpers() -> None:
    evs = [ev("a", 0.2), ev("b", -0.1, conf="low"), {"client_ref": "c-1", "relative_lift": None}]
    assert promotion.effect_range(evs) == [-0.1, 0.2]
    assert promotion.effect_ratio(evs[:2]) is None  # opposite signs: a direction problem, not a ratio
    assert promotion.effect_ratio([ev("a", 0.2), ev("b", 0.1)]) == 2.0
    assert promotion.effect_ratio([ev("a", -0.5), ev("b", -0.1)]) == 5.0
    assert promotion.effect_ratio([ev("a", 0.0)]) is None and promotion.effect_range([]) is None
    assert promotion.weakest_confidence(evs[:2]) == "low" and promotion.weakest_confidence([]) == "insufficient"
    promo = {
        "min_confidence": "medium",
        "min_clients_segment": 2,
        "min_clients_universal": 3,
        "min_verticals_universal": 2,
    }
    assert promotion.scope_problems([ev("a", 0.2), ev("b", 0.3)], "segment", promo) == []
    assert "needs 2 verticals, has 1" in promotion.scope_problems(
        [ev("a", 0.2), ev("b", 0.3), ev("c", 0.1)], "universal", promo
    )
    assert promotion.scope_problems(evs[:2], "segment", promo)[0].startswith("evidence below medium")
    wide = [ev("a", 0.05), ev("b", 0.5, vertical="health"), ev("c", 0.3)]
    assert any("differ 10x" in p for p in promotion.scope_problems(wide, "universal", {**promo, "max_effect_ratio": 5}))
    assert "evidence points the opposite way to polarity 'negative'" in promotion.scope_problems(
        [ev("a", 0.2), ev("b", 0.3)], "segment", promo, "negative"
    )
    assert any(
        "no direction" in p for p in promotion.scope_problems([ev("a", 0.0) | {"outcome": None}], "segment", promo)
    )


def test_remove_client_edge_cases(shared: Path) -> None:
    a, b, c = "northwind-pay", "ledgerly", "carewell-clinics"
    write = lambda name, data: (shared / "lessons" / f"{name}.md").write_text(  # noqa: E731
        render_frontmatter(data, "\nNotes.\n")
    )
    # Still clears the segment bar after one company goes: stays active, unchanged scope.
    write("strong", lesson("les-20261128-strong-k1k1", "segment", [ev(a, 0.5, n=1), ev(b, 0.6, n=2), ev(c, 0.4, n=3)]))
    # A candidate stays a candidate; the remaining evidence has no lift, so the range is dropped.
    no_lift = {**ev(b, 0.6, n=2), "relative_lift": None}
    write("cand2", lesson("les-20261128-cand-two-k2k2", "segment", [ev(c, 0.5, n=1), no_lift], status="candidate"))
    (shared / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    (shared / "playbooks" / "email" / "list.yaml").write_text("- not a mapping\n")
    offboard.remove_client(shared, ref(c), TODAY)
    assert fm(shared, "strong")["status"] == "active" and fm(shared, "strong")["scope"] == "segment"
    assert fm(shared, "cand2")["status"] == "candidate" and "effect_range_relative" not in fm(shared, "cand2")


def test_markdown_without_entries_and_cli_without_files(shared: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    summary = offboard.remove_client(shared, "c-00000000", TODAY)
    assert "| Entry |" not in offboard.render_markdown(summary)
    monkeypatch.setenv("GTM_REF_SALT", SALT)
    assert offboard.main(["--shared", str(shared), "--client-id", "carewell-clinics"]) == 0


def test_history_left_reports_entries_and_errors() -> None:
    lines = offboard._history_left({"claude_settings_entries_left": 2, "claude_settings_error": "/x/.claude.json"})
    assert any("2 settings entries" in line for line in lines) and any("could not update" in line for line in lines)
