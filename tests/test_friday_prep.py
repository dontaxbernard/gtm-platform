"""The weekly review's deterministic half: report.json and applying it."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import ARMS_AB, add_snapshot, arm_counts, ts
from test_bootstrap import COMPANIES, SALT, doc

from gtm.core.util import parse_ts, read_frontmatter, read_json, render_frontmatter
from gtm.digest import friday_prep
from gtm.experiments import entries
from gtm.offboarding import offboard
from gtm.safety import anonymize
from gtm.safety.validation import validate_repo
from gtm.setup import bootstrap, registry

TODAY = date(2026, 12, 4)
START = parse_ts("2026-11-10T17:00:00Z")
MEDIUM_WIN = ((1170, 14), (1150, 23))
HIGH_WIN = ((2000, 20), (2000, 48))
MEDIUM_LOSS = ((1150, 23), (1170, 9))
HIGH_LOSS = ((2000, 48), (2000, 20))
MEDIUM_LOSS_ONLY = ((1150, 23), (1170, 14))  # MEDIUM_LOSS concludes at high


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for var, value in (
        ("GIT_AUTHOR_NAME", "Test"),
        ("GIT_COMMITTER_NAME", "Test"),
        ("GIT_AUTHOR_EMAIL", "test@noreply.test"),
        ("GIT_COMMITTER_EMAIL", "test@noreply.test"),
    ):
        monkeypatch.setenv(var, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")


def ref(cid: str) -> str:
    return anonymize.client_ref(cid, SALT)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """Three companies; Northwind and Ledgerly (fintech) share lessons, Carewell (healthtech) doesn't yet."""
    review = bootstrap.create_review(tmp_path / "gtm-review")
    bootstrap.create_shared(review / "shared")
    for cid in COMPANIES:
        bootstrap.create_client(review / "clients" / f"gtm-client-{cid}", doc(cid), shared_src=review / "shared")
        bootstrap.register(
            review, doc(cid), repo=f"example-org/gtm-client-{cid}", salt=SALT, share_lessons=cid != "carewell-clinics"
        )
    return review


def experiment(
    home: Path,
    cid: str,
    counts: tuple[tuple[int, int], tuple[int, int]],
    *,
    slug: str = "question-subjects",
    keys: tuple[str, ...] = ("subject_line.question",),
    lessons: tuple[str, ...] = (),
    start: datetime = START,
    conclude: bool = True,
    root: Path | None = None,
    source: str = "sending",
) -> str:
    repo = entries.ClientRepo(root or home / "clients" / f"gtm-client-{cid}")
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug=slug,
        hypothesis="Question subjects lift positive replies for technical buyers.",
        arms=ARMS_AB,
        pattern_keys=list(keys),
        lessons_applied=list(lessons),
        now=start,
    )
    dec_id = read_frontmatter(path)[0]["id"]
    entries.lock(repo, dec_id, start)
    a, b = counts
    snap = add_snapshot(
        repo.root,
        {"arm-a": arm_counts(*a), "arm-b": arm_counts(*b)},
        ts(8, start),
        source=source,
        campaign_ref=f"camp-{slug[:6]}{int(start.timestamp()) % 1000}",
    )
    entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], "arm-a"), "B": (snap["id"], "arm-b")})
    if conclude:
        entries.conclude(repo, dec_id, ts(8, start))
    return str(dec_id)


def report(home: Path, today: date = TODAY) -> dict[str, Any]:
    out = friday_prep.build_report(home, today)
    # Deterministic: the same inputs give the same bytes.
    assert friday_prep.render_report(out) == friday_prep.render_report(friday_prep.build_report(home, today))
    return out


def group(rep: dict[str, Any], keys: str = "subject_line.question", polarity: str = "positive") -> dict[str, Any]:
    return next(g for g in rep["groups"] if g["key"] == f"email|{keys}|{polarity}")


def test_empty_week_is_a_noop_and_writes_the_noop_log(home: Path) -> None:
    rep = report(home)
    assert rep["noop"] and rep["groups"] == [] and rep["skipped_clients"] == 1
    assert rep["contributing_clients"] == sorted([ref("northwind-pay"), ref("ledgerly")])
    assert rep["version_bump"]["level"] is None
    done = friday_prep.apply(home, rep, TODAY)
    assert done.review_log == "shared/review-log/2026-12-04.md"
    assert "nothing to review" in (home / done.review_log).read_text()
    assert friday_prep.last_review(home / "shared") == "2026-12-04"


def test_two_fintech_wins_promote_to_a_segment_lesson(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    experiment(home, "carewell-clinics", MEDIUM_WIN)  # opted out: not read
    rep = report(home)
    g = group(rep)
    assert g["verdict"] == "promote_segment" and g["client_count"] == 2 and g["verticals"] == ["fintech"]
    assert {ev["client_ref"] for ev in g["evidence"]} == {ref("northwind-pay"), ref("ledgerly")}
    assert g["applies_to"]["verticals"] == ["fintech"] and g["new_evidence"] == 2
    assert rep["version_bump"]["level"] == "MINOR" and not rep["noop"]
    text = friday_prep.render_report(rep)
    for name in ("Northwind", "Ledgerly", "Carewell", "northwind", "ledgerly", "carewell"):
        assert name not in text

    done = friday_prep.apply(home, rep, TODAY)
    assert done.written == [g["entry_path"]]
    data, _ = read_frontmatter(home / g["entry_path"])
    assert data["status"] == "active" and data["scope"] == "segment" and data["confidence"] == "medium"
    assert data["effect_range_relative"] == g["effect_range_relative"]
    assert data["mechanism"].startswith("TODO(review)")
    # Validation fails until the reviewer writes the text.
    problems = [i.message for i in validate_repo(home / "shared")]
    assert any("TODO(review)" in p for p in problems)
    finish(home / g["entry_path"])
    assert validate_repo(home / "shared") == []

    # Next week, the same evidence is already in the lesson: nothing new.
    again = report(home, date(2026, 12, 11))
    assert group(again)["new_evidence"] == 0 and group(again)["existing_entry"] == data["id"]


def finish(path: Path) -> None:
    data, body = read_frontmatter(path)
    data["title"] = "Question subjects for technical buyers"
    data["mechanism"] = "A question invites {{persona}} to answer from their own context."
    data["how_to_apply"] = "Phrase the subject as a question about {{trigger_event}}."
    data["boundary"] = "Untested outside fintech engineering buyers."
    path.write_text(render_frontmatter(data, body))
    from gtm.brain import index as gindex

    gindex.write_index(path.parents[1])


def test_three_companies_in_two_verticals_promote_universal(home: Path) -> None:
    registry.update(home, "carewell-clinics", share_lessons=True)
    for cid in COMPANIES:
        experiment(home, cid, MEDIUM_WIN)
    g = group(report(home))
    assert g["verdict"] == "promote_universal" and g["vertical_count"] == 2 and g["client_count"] == 3


def test_one_company_is_a_candidate_and_a_loss_is_an_anti_pattern(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_LOSS, slug="trial-offer", keys=("offer.trial",))
    rep = report(home)
    win, loss = group(rep), group(rep, "offer.trial", "negative")
    assert (win["verdict"], win["reason"]) == ("candidate", "single_client")
    assert loss["verdict"] == "candidate" and loss["entry_path"].startswith("shared/anti-patterns/anti-")
    assert rep["version_bump"]["level"] == "PATCH"
    friday_prep.apply(home, rep, TODAY)
    anti, _ = read_frontmatter(home / loss["entry_path"])
    assert anti["polarity"] == "negative" and anti["status"] == "candidate"


def test_high_confidence_contradiction_rejects_and_deprecates(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    finish(home / group(rep)["entry_path"])
    lesson_id = group(rep)["entry_path"].split("/")[-1][:-3]
    experiment(home, "ledgerly", HIGH_LOSS, slug="question-again", start=parse_ts("2026-11-20T17:00:00Z"))
    later = report(home, date(2026, 12, 11))
    win = group(later)
    assert (win["verdict"], win["reason"]) == ("reject", "high_contradiction")
    dep = next(d for d in later["deprecations"] if d["lesson_id"] == lesson_id)
    assert dep["contradicted_by"] and "high-confidence" in dep["reason"]
    done = friday_prep.apply(home, later, date(2026, 12, 11), mode="loop")
    assert done.deprecated == [lesson_id] and done.written == []
    data, _ = read_frontmatter(home / group(rep)["entry_path"])
    assert data["status"] == "deprecated" and data["contradicted_by"] == dep["contradicted_by"]


def test_a_medium_contradiction_holds_both_sides_as_contested(home: Path) -> None:
    # Stress trial 2, problem 1: two medium wins used to promote over a medium loss elsewhere.
    registry.update(home, "carewell-clinics", share_lessons=True)
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    loss_id = experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY)
    rep = report(home)
    win, loss = group(rep), group(rep, polarity="negative")
    assert (win["verdict"], win["reason"]) == ("candidate", "contested")
    assert [c["decision_id"] for c in win["contradictions"]] == [loss_id]
    assert (loss["verdict"], loss["reason"]) == ("candidate", "contested")
    assert rep["held"] == []  # nothing active yet
    assert win["contested_by"] == [loss_id] and loss["contested_by"] == sorted(win["used_decisions"])
    friday_prep.apply(home, rep, TODAY)
    for g in (win, loss):  # both held, each linked to the tests on the other side
        data = read_frontmatter(home / g["entry_path"])[0]
        assert data["status"] == "candidate" and data["contradicted_by"] == g["contested_by"]
        assert data["hold"] == {
            "since": "2026-12-04", "until": "2026-12-18", "by": g["contested_by"], "sustained": False,
            "return_to": "candidate",
        }  # fmt: skip
    # Two companies stand behind the win, so the loss's hold is kept; one stands behind the loss, so the
    # win's hold runs out and the next review promotes it.
    week2 = report(home, date(2026, 12, 18))
    assert {r["lesson_id"]: r["action"] for r in week2["hold_reviews"]} == {
        win["entry_path"].split("/")[-1][:-3]: "release",
        loss["entry_path"].split("/")[-1][:-3]: "sustain",
    }
    done = friday_prep.apply(home, week2, date(2026, 12, 18))
    assert len(done.released) == 1 and len(done.hold_updated) == 1
    assert group(report(home, date(2026, 12, 25)))["verdict"] == "promote_segment"


def test_an_active_lesson_and_its_opposite_are_held_when_results_disagree(home: Path) -> None:
    # Stress trial 2, problem 2: a lesson and its exact opposite could both be active.
    experiment(home, "northwind-pay", MEDIUM_LOSS_ONLY)
    experiment(home, "ledgerly", MEDIUM_LOSS_ONLY)
    week1 = report(home)
    anti = group(week1, polarity="negative")
    assert anti["verdict"] == "promote_segment"
    friday_prep.apply(home, week1, TODAY)
    finish(home / anti["entry_path"])
    anti_id = anti["entry_path"].split("/")[-1][:-3]
    # The losing companies stop sharing; their anti-pattern stays active and still counts.
    for cid in ("northwind-pay", "ledgerly"):
        registry.update(home, cid, share_lessons=False)
    registry.update(home, "carewell-clinics", share_lessons=True)
    win_id = experiment(home, "carewell-clinics", MEDIUM_WIN, start=parse_ts("2026-11-20T17:00:00Z"))
    later = report(home, date(2026, 12, 11))
    win = group(later)
    assert (win["verdict"], win["reason"], win["opposite_entry"]) == ("candidate", "contested", anti_id)
    assert {c["client_ref"] for c in win["contradictions"]} == {ref("northwind-pay"), ref("ledgerly")}
    assert later["held"] == [
        {"lesson_id": anti_id, "reason": f"contested by evidence pointing the other way ({win_id})",
         "contradicted_by": [win_id], "until": "2026-12-25"}
    ]  # fmt: skip
    assert later["version_bump"]["level"] == "PATCH" and not later["noop"]
    done = friday_prep.apply(home, later, date(2026, 12, 11), mode="loop")
    assert done.held == [anti_id] and done.written == []
    data, _ = read_frontmatter(home / anti["entry_path"])
    assert data["status"] == "candidate" and data["contradicted_by"] == [win_id]
    # Holding is idempotent: an entry already held is left alone.
    assert friday_prep.apply(home, later, date(2026, 12, 11), mode="loop").held == []
    # A reviewer who sets it active again has ruled on those results: they don't hold it a second time.
    data["status"] = "active"
    (home / anti["entry_path"]).write_text(render_frontmatter(data, read_frontmatter(home / anti["entry_path"])[1]))
    assert report(home, date(2026, 12, 11))["held"] == []


def test_an_active_lessons_own_group_is_held_when_contested(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    finish(home / group(rep)["entry_path"])
    lesson_id = group(rep)["entry_path"].split("/")[-1][:-3]
    registry.update(home, "carewell-clinics", share_lessons=True)
    loss_id = experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    later = report(home, date(2026, 12, 11))
    win = group(later)
    assert (win["verdict"], win["reason"], win["existing_status"]) == ("candidate", "contested", "active")
    assert [h["lesson_id"] for h in later["held"]] == [lesson_id]
    friday_prep.apply(home, later, date(2026, 12, 11))
    data, _ = read_frontmatter(home / group(rep)["entry_path"])
    assert data["status"] == "candidate" and data["contradicted_by"] == [loss_id]


def test_a_company_that_won_and_lost_on_the_same_idea_supports_neither_side(home: Path) -> None:
    # Stress trial 2, problem 3: such a company used to count as one of the two supporting companies.
    registry.update(home, "carewell-clinics", share_lessons=True)
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "northwind-pay", MEDIUM_LOSS_ONLY, slug="question-again", start=parse_ts("2026-11-12T17:00:00Z"))
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    win, loss = group(rep), group(rep, polarity="negative")
    assert win["self_conflicted_clients"] == [ref("northwind-pay")] and win["client_count"] == 1
    assert win["verdict"] == "candidate"
    assert ref("northwind-pay") not in {
        ev["client_ref"] for ev in win["evidence"] if ev["decision_id"] in win["used_decisions"]
    }
    assert (loss["verdict"], loss["reason"], loss["used_decisions"]) == ("reject", "self_conflicted", [])


def test_an_active_lesson_whose_supporters_all_turn_both_ways_is_held(home: Path) -> None:
    # Council: with every supporter self-conflicted the group is rejected, and the entry must not stay active.
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    finish(home / group(rep)["entry_path"])
    lesson_id = group(rep)["entry_path"].split("/")[-1][:-3]
    later_start = parse_ts("2026-11-20T17:00:00Z")
    losses = sorted(
        experiment(home, cid, MEDIUM_LOSS_ONLY, slug="question-again", start=later_start)
        for cid in ("northwind-pay", "ledgerly")
    )
    later = report(home, date(2026, 12, 11))
    win, loss = group(later), group(later, polarity="negative")
    assert (win["verdict"], win["reason"], win["contested_by"]) == ("reject", "self_conflicted", losses)
    assert (loss["verdict"], loss["reason"], loss["opposite_entry"]) == ("reject", "self_conflicted", lesson_id)
    assert later["held"] == [
        {"lesson_id": lesson_id, "reason": f"contested by evidence pointing the other way ({', '.join(losses)})",
         "contradicted_by": losses, "until": "2026-12-25"}
    ]  # fmt: skip
    assert friday_prep.apply(home, later, date(2026, 12, 11), mode="loop").held == [lesson_id]
    assert read_frontmatter(home / group(rep)["entry_path"])[0]["status"] == "candidate"


def _active_lesson(home: Path) -> tuple[Path, str]:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    path = home / group(rep)["entry_path"]
    finish(path)
    registry.update(home, "carewell-clinics", share_lessons=True)
    return path, path.stem


def test_one_noisy_result_cannot_freeze_a_good_lesson_for_good(home: Path) -> None:
    # The hold rule: one company can start a hold; it runs out unless a second company backs it up.
    path, lesson_id = _active_lesson(home)
    noisy = experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    week1 = report(home, date(2026, 12, 11))
    assert [h["lesson_id"] for h in week1["held"]] == [lesson_id]
    friday_prep.apply(home, week1, date(2026, 12, 11), mode="loop")
    data, _ = read_frontmatter(path)
    assert data["status"] == "candidate" and data["hold"]["until"] == "2026-12-25"
    # A week on, nothing new: the hold stands. No report change, so the loop has nothing to do.
    assert report(home, date(2026, 12, 18))["hold_reviews"] == []
    # When it runs out with only one company against, the lesson goes back to active by itself.
    expiry = report(home, date(2026, 12, 25))
    assert expiry["hold_reviews"] == [
        {"lesson_id": lesson_id, "action": "release", "companies_against": 1, "by": [noisy],
         "until": "2026-12-25", "return_to": "active"}
    ]  # fmt: skip
    done = friday_prep.apply(home, expiry, date(2026, 12, 25), mode="loop")
    assert done.released == [lesson_id]
    data, _ = read_frontmatter(path)
    assert data["status"] == "active" and "hold" not in data and data["contradicted_by"] == [noisy]
    # The same result never holds it again, and no longer blocks it.
    after = report(home, date(2026, 12, 26))
    assert after["held"] == [] and after["hold_reviews"] == []
    assert group(after)["verdict"] == "promote_segment"


def test_a_new_result_extends_a_hold_once_and_two_companies_keep_it(home: Path) -> None:
    path, lesson_id = _active_lesson(home)
    first = experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    friday_prep.apply(home, report(home, date(2026, 12, 11)), date(2026, 12, 11), mode="loop")
    assert read_frontmatter(path)[0]["hold"]["until"] == "2026-12-25"
    # A new loss from the same company during the hold extends it once: 14 days from this week.
    again = experiment(
        home, "carewell-clinics", MEDIUM_LOSS_ONLY, slug="question-third", start=parse_ts("2026-11-27T17:00:00Z")
    )
    week2 = report(home, date(2026, 12, 18))
    assert [(r["action"], r["until"]) for r in week2["hold_reviews"]] == [("extend", "2027-01-01")]
    friday_prep.apply(home, week2, date(2026, 12, 18), mode="loop")
    hold = read_frontmatter(path)[0]["hold"]
    assert hold["extended"] and hold["until"] == "2027-01-01" and hold["by"] == sorted([first, again])
    # Only once: another loss from the same company doesn't move it again (and never past 28 days).
    experiment(
        home, "carewell-clinics", MEDIUM_LOSS_ONLY, slug="question-fourth", start=parse_ts("2026-11-29T17:00:00Z")
    )
    assert report(home, date(2026, 12, 20))["hold_reviews"] == []
    # A second company points the other way too: the hold is kept past its date until a person decides.
    second = experiment(
        home, "ledgerly", MEDIUM_LOSS_ONLY, slug="question-again", start=parse_ts("2026-11-28T17:00:00Z")
    )
    week3 = report(home, date(2026, 12, 25))
    assert [(r["action"], r["companies_against"]) for r in week3["hold_reviews"]] == [("sustain", 2)]
    friday_prep.apply(home, week3, date(2026, 12, 25), mode="loop")
    hold = read_frontmatter(path)[0]["hold"]
    assert hold["sustained"] and second in hold["by"]
    assert report(home, date(2027, 3, 1))["hold_reviews"] == []  # never runs out on its own
    # If the second company stops sharing, the hold runs out on its date.
    registry.update(home, "ledgerly", share_lessons=False)
    friday_prep.apply(home, report(home, date(2026, 12, 28)), date(2026, 12, 28), mode="loop")
    hold = read_frontmatter(path)[0]["hold"]
    assert not hold["sustained"] and hold["until"] == "2027-01-01"
    expiry = report(home, date(2027, 1, 1))
    assert [r["action"] for r in expiry["hold_reviews"]] == ["release"]
    assert friday_prep.apply(home, expiry, date(2027, 1, 1), mode="loop").released == [lesson_id]


def test_an_extension_never_runs_past_twice_the_hold(home: Path) -> None:
    path, _ = _active_lesson(home)
    experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    friday_prep.apply(home, report(home, date(2026, 12, 11)), date(2026, 12, 11), mode="loop")
    data, body = read_frontmatter(path)
    data["hold"]["since"] = "2026-11-30"  # a hold that started earlier
    path.write_text(render_frontmatter(data, body))
    experiment(
        home, "carewell-clinics", MEDIUM_LOSS_ONLY, slug="question-third", start=parse_ts("2026-11-27T17:00:00Z")
    )
    assert [r["until"] for r in report(home, date(2026, 12, 24))["hold_reviews"]] == ["2026-12-28"]


def test_a_release_restores_active_only_if_the_lesson_still_clears_the_bar(home: Path) -> None:
    path, lesson_id = _active_lesson(home)
    noisy = experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    friday_prep.apply(home, report(home, date(2026, 12, 11)), date(2026, 12, 11), mode="loop")
    # A supporting company offboards while the lesson is on hold: its evidence and test ids go.
    summary = offboard.remove_client(home / "shared", ref("ledgerly"), date(2026, 12, 12))
    registry.update(home, "ledgerly", share_lessons=False)
    data, _ = read_frontmatter(path)
    assert summary["entries_changed"] and [ev["client_ref"] for ev in data["evidence"]] == [ref("northwind-pay")]
    assert data["hold"]["by"] == [noisy]
    expiry = report(home, date(2026, 12, 25))
    assert friday_prep.apply(home, expiry, date(2026, 12, 25), mode="loop").released == [lesson_id]
    data, _ = read_frontmatter(path)
    assert data["status"] == "candidate" and "hold" not in data  # one company left: not active again


def test_offboarding_takes_its_tests_out_of_other_entries_holds(home: Path) -> None:
    path, _ = _active_lesson(home)
    noisy = experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    friday_prep.apply(home, report(home, date(2026, 12, 11)), date(2026, 12, 11))
    anti = next((home / "shared" / "anti-patterns").glob("anti-*.md"))
    assert read_frontmatter(anti)[0]["evidence"][0]["decision_id"] == noisy
    offboard.remove_client(home / "shared", ref("carewell-clinics"), date(2026, 12, 12))
    data, _ = read_frontmatter(path)
    assert data["contradicted_by"] == [] and data["hold"]["by"] == []
    assert not anti.exists()  # built only from the company that left


def test_new_support_for_a_held_lesson_keeps_its_hold_and_a_stale_report_changes_nothing(home: Path) -> None:
    path, lesson_id = _active_lesson(home)
    experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    friday_prep.apply(home, report(home, date(2026, 12, 11)), date(2026, 12, 11))
    hold = read_frontmatter(path)[0]["hold"]
    # More support while on hold: the entry is updated but the hold stays as it was.
    experiment(home, "northwind-pay", MEDIUM_WIN, slug="question-more", start=parse_ts("2026-11-21T17:00:00Z"))
    week2 = report(home, date(2026, 12, 18))
    assert group(week2)["reason"] == "contested" and group(week2)["new_evidence"] == 1
    friday_prep.apply(home, week2, date(2026, 12, 18))
    data, _ = read_frontmatter(path)
    assert data["hold"] == hold and len(data["evidence"]) == 3
    # Applying the expiry report twice releases once.
    expiry = report(home, date(2026, 12, 25))
    assert friday_prep.apply(home, expiry, date(2026, 12, 25), mode="loop").released == [lesson_id]
    assert friday_prep.apply(home, expiry, date(2026, 12, 25), mode="loop").released == []


def test_setting_a_held_lesson_active_by_hand_ends_the_hold(home: Path) -> None:
    path, _ = _active_lesson(home)
    experiment(home, "carewell-clinics", MEDIUM_LOSS_ONLY, start=parse_ts("2026-11-20T17:00:00Z"))
    friday_prep.apply(home, report(home, date(2026, 12, 11)), date(2026, 12, 11), mode="loop")
    data, body = read_frontmatter(path)
    data["status"] = "active"  # the reviewer's call
    path.write_text(render_frontmatter(data, body))
    later = report(home, date(2026, 12, 18))
    assert later["held"] == [] and later["hold_reviews"] == [] and group(later)["verdict"] == "promote_segment"
    friday_prep.apply(home, later, date(2026, 12, 18), mode="loop")
    data, _ = read_frontmatter(path)
    assert data["status"] == "active" and "hold" not in data


def test_efficacy_and_review_dates(home: Path) -> None:
    shared = home / "shared"
    config = read_json(shared / "config" / "gtm.json")
    config["efficacy_min_applications"] = 2
    (shared / "config" / "gtm.json").write_text(json.dumps(config))
    lesson_id = "les-20261001-question-subjects-ab12"
    lesson = {
        "schema_version": 1,
        "id": lesson_id,
        "title": "Seeded lesson",
        "status": "active",
        "scope": "segment",
        "polarity": "positive",
        "channel": "email",
        "applies_to": {"verticals": ["fintech"]},
        "pattern_keys": ["angle.trigger_event"],
        "confidence": "medium",
        "validation_level": "leading",
        "evidence": [],
        "mechanism": "A seeded mechanism for {{persona}} buyers.",
        "how_to_apply": "Seeded steps.",
        "boundary": "Seeded boundary.",
        "efficacy": {"applications": 0, "wins_when_applied": 0, "baseline_win_rate": None, "status": "unmeasured"},
        "first_promoted": "2026-10-01",
        "last_validated": "2026-10-01",
        "review_by": "2026-11-30",
    }
    (shared / "lessons" / f"{lesson_id}.md").write_text(render_frontmatter(lesson, "\n"))
    # Applied twice, lost both times; the comparable tests without it won.
    for i, cid in enumerate(("northwind-pay", "ledgerly")):
        experiment(home, cid, MEDIUM_LOSS, slug=f"applied-{i}", keys=("offer.trial",), lessons=(lesson_id,))
        experiment(home, cid, HIGH_WIN, slug=f"baseline-{i}", keys=("offer.benchmark",))
    rep = report(home)
    row = next(r for r in rep["efficacy"] if r["lesson_id"] == lesson_id)
    assert row["status"] == "hurting" and row["proposal"] == "deprecate" and row["applications"] == 2
    due = next(d for d in rep["due_for_review"] if d["lesson_id"] == lesson_id)
    assert due == {"lesson_id": lesson_id, "review_by": "2026-11-30", "supported": False, "reason": "no_new_evidence"}
    done = friday_prep.apply(home, rep, TODAY, mode="loop")
    assert lesson_id in done.efficacy_updated and done.deprecated == [lesson_id] and done.refreshed == []
    data, _ = read_frontmatter(shared / "lessons" / f"{lesson_id}.md")
    assert data["status"] == "deprecated" and data["efficacy"]["status"] == "hurting"
    assert "efficacy hurting" in data["deprecation_reason"]
    ops = rep["ops_metrics"]
    assert ops["experiments"]["concluded"] == 4 and ops["win_rate"] == 0.5 and ops["prereg_violations"] == 0


def test_supported_lesson_gets_a_new_review_date(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    path = home / group(rep)["entry_path"]
    finish(path)
    data, body = read_frontmatter(path)
    data["review_by"] = "2026-12-01"
    path.write_text(render_frontmatter(data, body))
    experiment(home, "ledgerly", MEDIUM_WIN, slug="question-repeat", start=parse_ts("2026-11-20T17:00:00Z"))
    later = report(home, date(2027, 1, 8))
    due = next(d for d in later["due_for_review"] if d["lesson_id"] == data["id"])
    assert due["supported"] and due["reason"] == "new_evidence"
    friday_prep.apply(home, later, date(2027, 1, 8), mode="loop")
    assert read_frontmatter(path)[0]["review_by"] == "2027-04-08"
    # The loop never adds evidence: that waits for the operator's review.
    assert len(read_frontmatter(path)[0]["evidence"]) == 2


def test_banned_guardrail_and_manual_reasons() -> None:
    promo = {"min_clients_segment": 2, "min_confidence": "medium"}
    ev = {
        "client_ref": "c-00000001",
        "decision_id": "d",
        "relative_lift": 0.4,
        "confidence": "medium",
        "outcome": "win",
    }
    banned = {"subject_line.fake_reply": "deceptive"}
    assert friday_prep.verdict_for([ev], [], "positive", ["subject_line.fake_reply"], promo, banned, None)[1] == (
        "banned_pattern"
    )
    assert friday_prep.verdict_for([{**ev, "guardrails_ok": False}], [], "positive", ["a.b"], promo, {}, None)[1] == (
        "guardrail_failures"
    )
    manual = {**ev, "confidence": "low", "provenance": "manual", "verified": False}
    assert friday_prep.verdict_for([manual], [], "positive", ["a.b"], promo, {}, None)[:2] == (
        "reject",
        "manual_unverified",
    )
    assert friday_prep.verdict_for([{**ev, "confidence": "low"}], [], "positive", ["a.b"], promo, {}, None)[1] == (
        "below_min_confidence"
    )


def test_missing_workspace_and_cli(home: Path, tmp_path: Path, capsys: Any) -> None:
    out = tmp_path / "report.json"
    assert friday_prep.main(["--workspace", str(home), "--out", str(out), "--now", "2026-12-04T21:00:00Z"]) == 0
    assert json.loads(capsys.readouterr().out)["noop"] is True
    assert friday_prep.main(["--workspace", str(home), "--apply", str(out), "--now", "2026-12-04T21:00:00Z"]) == 0
    assert '"review_log": "shared/review-log/2026-12-04.md"' in capsys.readouterr().out
    out.write_text('{"schema_version": 99}')
    assert friday_prep.main(["--workspace", str(home), "--apply", str(out)]) == 1
    registry.update(home, "carewell-clinics", share_lessons=True)
    import shutil

    shutil.rmtree(home / "clients" / "gtm-client-carewell-clinics")
    assert friday_prep.main(["--workspace", str(home), "--out", str(out)]) == 1
    assert "workspace is not under" in capsys.readouterr().err
    assert friday_prep.main(["--workspace", str(tmp_path / "nowhere"), "--out", str(out)]) == 1


def test_a_listed_result_whose_confidence_rises_counts_as_new_evidence(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    dec_id = experiment(home, "ledgerly", MEDIUM_WIN, source="manual")  # unverified hand numbers: capped at low
    first = report(home)
    assert group(first)["verdict"] == "candidate" and group(first)["new_evidence"] == 2
    friday_prep.apply(home, first, TODAY)
    path = home / group(first)["entry_path"]
    finish(path)
    assert read_frontmatter(path)[0]["status"] == "candidate"
    # Nothing changed: the listed results are not new.
    assert group(report(home, date(2026, 12, 11)))["new_evidence"] == 0
    entries.verify_manual(entries.ClientRepo(home / "clients" / "gtm-client-ledgerly"), dec_id, "@second-person")
    later = report(home, date(2026, 12, 11))
    g = group(later)
    assert g["existing_entry"] == path.stem and g["verdict"] == "promote_segment" and g["new_evidence"] == 1
    friday_prep.apply(home, later, date(2026, 12, 11))
    data, _ = read_frontmatter(path)
    assert data["status"] == "active" and sorted(ev["confidence"] for ev in data["evidence"]) == ["medium", "medium"]
    # Stored at its new confidence, it is not new again the week after.
    assert group(report(home, date(2026, 12, 18)))["new_evidence"] == 0


def test_a_listed_result_whose_confidence_drops_is_not_new_evidence(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    dec_id = experiment(home, "ledgerly", MEDIUM_WIN)
    first = report(home)
    friday_prep.apply(home, first, TODAY)
    path = home / group(first)["entry_path"]
    finish(path)
    before = read_frontmatter(path)[0]
    assert before["status"] == "active"
    # A later re-judgement lowers one result: that is not support, so the lesson is not re-validated.
    repo = entries.ClientRepo(home / "clients" / "gtm-client-ledgerly")
    dpath, d, body = repo.decision(dec_id)
    d["results"]["confidence"] = "low"
    repo.save_decision(dpath, d, body)
    later = report(home, date(2026, 12, 11))
    assert group(later)["new_evidence"] == 0 and later["version_bump"]["level"] != "MINOR"
    done = friday_prep.apply(home, later, date(2026, 12, 11))
    after = read_frontmatter(path)[0]
    assert group(later)["entry_path"] not in done.written
    assert (after["review_by"], after["last_validated"], after["evidence"]) == (
        before["review_by"],
        before["last_validated"],
        before["evidence"],
    )


def test_a_listed_result_with_no_stored_confidence_is_not_new_evidence(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    first = report(home)
    friday_prep.apply(home, first, TODAY)
    path = home / group(first)["entry_path"]
    finish(path)
    data, body = read_frontmatter(path)
    for ev in data["evidence"]:
        del ev["confidence"]  # an entry edited by hand, or written before confidence was stored
    path.write_text(render_frontmatter(data, body))
    assert group(report(home, date(2026, 12, 11)))["new_evidence"] == 0


def test_candidate_becomes_active_when_a_second_company_agrees(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    first = report(home)
    friday_prep.apply(home, first, TODAY)
    path = home / group(first)["entry_path"]
    finish(path)
    assert read_frontmatter(path)[0]["status"] == "candidate"
    experiment(home, "ledgerly", MEDIUM_WIN, start=parse_ts("2026-11-20T17:00:00Z"))
    later = report(home, date(2026, 12, 11))
    g = group(later)
    assert g["existing_entry"] == path.stem and g["verdict"] == "promote_segment" and g["new_evidence"] == 1
    friday_prep.apply(home, later, date(2026, 12, 11))
    data, _ = read_frontmatter(path)
    assert data["status"] == "active" and len(data["evidence"]) == 2 and data["first_promoted"] == "2026-12-11"
    assert data["title"] == "Question subjects for technical buyers"  # the reviewer's text is kept


def test_winning_playbook_is_drafted_anonymized(home: Path) -> None:
    from test_sending_connector import ATTESTED, SEQUENCE

    from gtm.core.util import dump_yaml, load_yaml
    from gtm.sending import connector as sending

    dec = experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    ws = home / "clients" / "gtm-client-northwind-pay"
    seq = {**SEQUENCE, "steps": [{**SEQUENCE["steps"][0], "variants": [
        {"id": "a", "subject": "Northwind {{first_name}}?", "body": "Hi {{first_name}}, Northwind Pay here."}]}]}  # fmt: skip
    pb, bodies = sending.build_playbook(
        seq, slug="question-opener", title="Northwind question opener", today=TODAY, compliance=ATTESTED,
        playbook_id="pb-20261204-question-opener-ab12", pattern_keys=["subject_line.question"],
    )  # fmt: skip
    pb["source"]["decision_refs"] = [dec]
    (ws / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    (ws / "playbooks" / "email" / f"{pb['id']}.yaml").write_text(dump_yaml(pb))
    for rel, text in bodies.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text)
    rep = report(home)
    assert rep["playbooks"] == [
        {
            "decision_id": dec,
            "client_ref": ref("northwind-pay"),
            "source_path": f"clients/gtm-client-northwind-pay/playbooks/email/{pb['id']}.yaml",
            "draft_path": f"shared/playbooks/email/{pb['id']}.yaml",
        }
    ]
    done = friday_prep.apply(home, rep, TODAY)
    assert done.playbooks == [f"shared/playbooks/email/{pb['id']}.yaml"]
    text = (home / done.playbooks[0]).read_text()
    assert "Northwind" not in text and "{{company}}" in text and "TODO(review)" in text
    shared_pb = load_yaml(text)
    assert shared_pb["source"]["client_refs"] == [ref("northwind-pay")] and "campaign_ref" not in shared_pb["source"]
    # Already drafted: not listed again.
    assert report(home)["playbooks"] == []


def test_guard_counts_come_from_the_audit_of_contributing_companies(home: Path, tmp_path: Path) -> None:
    audit = tmp_path / "audit"
    audit.mkdir()
    rows = [
        {"client_ref": ref("northwind-pay"), "decision": "deny", "rule": "G4"},
        {"client_ref": ref("northwind-pay"), "decision": "ask", "rule": "G10"},
        {"client_ref": ref("carewell-clinics"), "decision": "deny", "rule": "G4"},  # opted out
    ]
    (audit / "2026-12.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    data = tmp_path / "plugin-data"
    (data / "workflow").mkdir(parents=True)
    (data / "workflow" / "x.json").write_text(json.dumps({"suggested": {"pull": True, "plan": False}}))
    (data / "workflow" / "bad.json").write_text("{")
    ops = friday_prep.build_report(home, TODAY, audit=audit, plugin_data=data)["ops_metrics"]
    assert ops["guard"] == {"deny": {"G4": 1}, "ask": {"G10": 1}} and ops["crystallize_suggestions"] == 1


def test_apply_rejects_unknown_mode(home: Path) -> None:
    with pytest.raises(friday_prep.PrepError):
        friday_prep.apply(home, {}, TODAY, mode="auto")
    assert friday_prep.workspace_dir(home, "ghost") is None


def test_release_marks_new_lessons(home: Path) -> None:
    from gtm.brain import release

    experiment(home, "northwind-pay", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    path = home / group(rep)["entry_path"]
    finish(path)
    version = release.release(home / "shared", "minor", ["Weekly review."], TODAY)
    assert read_frontmatter(path)[0]["released_in"] == f"v{version}"
    release.release(home / "shared", "patch", ["Again."], TODAY)
    assert read_frontmatter(path)[0]["released_in"] == f"v{version}"  # set once


def test_effects_too_far_apart_narrow_to_the_vertical_that_clears_the_bar(home: Path) -> None:
    registry.update(home, "carewell-clinics", share_lessons=True)
    experiment(home, "ledgerly", MEDIUM_WIN)
    experiment(home, "carewell-clinics", ((1000, 5), (1000, 40)))  # +700% against +67%
    g = group(report(home))
    # Two companies in two verticals, no vertical with two on its own: not promoted anywhere.
    assert (g["verdict"], g["reason"]) == ("candidate", "heterogeneous_effect")


# --------------------------------------------------------------------------- #
# Helper edge cases
# --------------------------------------------------------------------------- #


def _ev(cid: str, lift: float, vertical: str) -> dict[str, Any]:
    return {"client_ref": cid, "decision_id": f"dec-{cid}", "relative_lift": lift, "confidence": "medium",
            "provenance": "api", "vertical": vertical, "outcome": "win" if lift > 0 else "loss",
            "delivered_per_arm": 1000, "ci95_relative": [lift - 0.1, lift + 0.1]}  # fmt: skip


def test_helper_edge_cases(tmp_path: Path) -> None:
    from gtm.core.config import DEFAULT_CONFIG

    (tmp_path / "broken.md").write_text("---\n: [\n---\n")
    assert friday_prep._frontmatters(tmp_path) == []
    with pytest.raises(friday_prep.PrepError, match="no registry"):
        friday_prep.load_companies(tmp_path)
    assert friday_prep._single(["Fintech"]) == "fintech" and friday_prep._single(["a", "b"]) is None
    company = friday_prep.Company("acme-co", "c-1", tmp_path, {})
    assert friday_prep.evidence_for(company, {"status": "running", "type": "ab_test"}) is None
    assert friday_prep.evidence_for(company, {"status": "concluded", "type": "ab_test", "results": {}}) is None
    bare = {"client_ref": "c-1", "decision_id": "d-1", "confidence": "low", "provenance": "api"}
    assert set(friday_prep.lesson_evidence(bare)) == {"client_ref", "decision_id", "relative_lift", "confidence",
                                                       "provenance"}  # fmt: skip
    assert friday_prep.applies_to([{"offer_type": "Audit", "vertical": "Fintech"}]) == {
        "verticals": ["fintech"],
        "offer_types": ["audit"],
    }
    promo = DEFAULT_CONFIG["promotion"]
    far_apart = [_ev("c-1", 0.5, "fintech"), _ev("c-2", 0.6, "fintech"), _ev("c-3", 5.0, "healthtech")]
    verdict, reason, used = friday_prep.verdict_for(far_apart, [], "positive", ["x.y"], promo, {}, None)
    assert (verdict, reason) == ("promote_segment", "heterogeneous_effect") and len(used) == 2
    mixed = [_ev("c-1", 0.5, "fintech"), _ev("c-2", -0.6, "fintech")]
    assert friday_prep.verdict_for(mixed, [], "positive", ["x.y"], promo, {}, None)[:2] == ("reject", "mixed_direction")
    assert friday_prep._agreement([], "positive") == 0.0
    assert friday_prep._version_bump([], [], [], True, False) == {"level": "PATCH", "reason": "efficacy updates"}


def test_ops_metrics_ignore_other_rows_and_states(tmp_path: Path) -> None:
    company = friday_prep.Company("acme-co", "c-1", tmp_path, {})
    (tmp_path / "audit").mkdir()
    (tmp_path / "audit" / "a.jsonl").write_text('{"client_ref": "c-1", "decision": "allow", "rule": "G1"}\n')
    (tmp_path / "plugin" / "workflow").mkdir(parents=True)
    (tmp_path / "plugin" / "workflow" / "s.json").write_text('{"suggested": ["not", "a", "map"]}')
    ops = friday_prep._ops_metrics([company], tmp_path / "audit", tmp_path / "plugin")
    assert ops["guard"] == {"deny": {}, "ask": {}} and ops["crystallize_suggestions"] == 0


def test_apply_edge_cases(home: Path) -> None:
    from gtm.core.util import dump_yaml

    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    g = group(rep)
    path = home / g["entry_path"]
    finish(path)
    lesson_id = read_frontmatter(path)[0]["id"]
    # Re-applied to an active lesson: universal scope, then a candidate verdict that never demotes it.
    for verdict in ("promote_universal", "candidate"):
        friday_prep.apply(home, {"groups": [{**g, "existing_entry": lesson_id, "verdict": verdict}]}, TODAY)
        data = read_frontmatter(path)[0]
        assert data["status"] == "active" and data["scope"] == "universal"
    # Rows for unknown lessons, unchanged efficacy and an unknown deprecation change nothing.
    eff = {**read_frontmatter(path)[0]["efficacy"], "lesson_id": lesson_id}
    eff.setdefault("baseline_tests", None)
    eff.setdefault("p_better", None)
    friday_prep.apply(home, {"efficacy": [eff, {**eff, "lesson_id": "les-unknown"}]}, TODAY)
    done = friday_prep.apply(home, {"efficacy": [eff], "deprecations": [{"lesson_id": "les-unknown", "reason": "x"}]},
                             TODAY)  # fmt: skip
    assert done.deprecated == [] and done.efficacy_updated == []
    # Playbook drafts: a missing source, an unknown company, and one that still names the company.
    ws = home / "clients" / "gtm-client-northwind-pay"
    (ws / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    source = ws / "playbooks" / "email" / "pb-leaky.yaml"
    source.write_text(dump_yaml({"id": "pb-leaky", "title": "t", "applies_to": {"verticals": ["Northwind Pay"]},
                                 "sequence": [{"variants": [{"id": "a"}]}], "source": {}}))  # fmt: skip
    rel = source.relative_to(home).as_posix()
    items = [
        {"source_path": "clients/missing.yaml", "draft_path": "shared/playbooks/email/a.yaml", "client_ref": "c-1"},
        {"source_path": rel, "draft_path": "shared/playbooks/email/b.yaml", "client_ref": "c-00000000"},
        {"source_path": rel, "draft_path": "shared/playbooks/email/c.yaml", "client_ref": ref("northwind-pay")},
    ]
    done = friday_prep.apply(home, {"playbooks": items}, TODAY)
    assert done.playbooks == [] and len(done.playbooks_skipped) == 1 and "pb-leaky" in done.playbooks_skipped[0]


def _seed(shared: Path, lesson_id: str, keys: list[str], status: str, review_by: str = "2027-06-01") -> None:
    data = {
        "schema_version": 1, "id": lesson_id, "title": "Seeded lesson", "status": status, "scope": "segment",
        "polarity": "positive", "channel": "email", "applies_to": {"verticals": ["fintech"]}, "pattern_keys": keys,
        "confidence": "medium", "validation_level": "leading", "evidence": [],
        "mechanism": "A seeded mechanism for {{persona}} buyers.", "how_to_apply": "Seeded steps.",
        "boundary": "Seeded boundary.",
        "efficacy": {"applications": 0, "wins_when_applied": 0, "baseline_win_rate": None, "status": "unmeasured"},
        "first_promoted": "2026-10-01", "last_validated": "2026-10-01", "review_by": review_by,
    }  # fmt: skip
    (shared / "lessons" / f"{lesson_id}.md").write_text(render_frontmatter(data, "\n"))


def test_report_edge_cases(home: Path) -> None:
    shared = home / "shared"
    config = read_json(shared / "config" / "gtm.json")
    config["efficacy_min_applications"] = 2
    (shared / "config" / "gtm.json").write_text(json.dumps(config))
    registry.update(home, "carewell-clinics", status="inactive")
    seed_id, quiet_id, helper_id = (
        "les-20261001-seeded-s1s1", "les-20261001-quiet-q1q1", "les-20261001-helper-h1h1"
    )  # fmt: skip
    # A seed contradicted by a high-confidence loss is due for review but not deprecated.
    _seed(shared, seed_id, ["subject_line.question"], "seed", review_by="2026-11-30")
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", HIGH_LOSS, slug="question-loss")
    # An active lesson with no evidence this week, contradicted by a high-confidence loss.
    _seed(shared, quiet_id, ["offer.trial"], "active")
    experiment(home, "ledgerly", HIGH_LOSS, slug="trial-loss", keys=("offer.trial",))
    # A lesson that helps where it is applied, due for review.
    _seed(shared, helper_id, ["angle.trigger_event"], "active", review_by="2026-11-30")
    for i, cid in enumerate(("northwind-pay", "ledgerly")):
        experiment(home, cid, HIGH_WIN, slug=f"applied-{i}", keys=("offer.benchmark",), lessons=(helper_id,))
        experiment(home, cid, MEDIUM_LOSS, slug=f"baseline-{i}", keys=("offer.benchmark",))
    # An inconclusive test, and one whose pattern keys were removed, are not evidence.
    experiment(home, "northwind-pay", ((1170, 14), (1150, 14)), slug="flat-test", keys=("angle.peer_proof",))
    no_keys = experiment(home, "northwind-pay", MEDIUM_WIN, slug="no-keys", keys=("angle.peer_proof",))
    ws = home / "clients" / "gtm-client-northwind-pay"
    path = next((ws / "decisions").glob("*no-keys*.md"))
    data, body = read_frontmatter(path)
    data["prereg"]["pattern_keys"] = []
    path.write_text(render_frontmatter(data, body))
    rep = report(home)
    due = {d["lesson_id"]: d["reason"] for d in rep["due_for_review"]}
    assert due[seed_id] == "contradicted" and due[helper_id] == "efficacy_helping"
    deprecated = {d["lesson_id"] for d in rep["deprecations"]}
    assert quiet_id in deprecated and seed_id not in deprecated
    assert all(no_keys not in [e["decision_id"] for e in g["evidence"]] for g in rep["groups"])


def test_active_lesson_stays_active_when_a_company_stops_sharing(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = report(home)
    friday_prep.apply(home, rep, TODAY)
    path = home / group(rep)["entry_path"]
    finish(path)
    # Ledgerly stops sharing and its evidence leaves the lesson; one company is left.
    registry.update(home, "ledgerly", share_lessons=False)
    data, body = read_frontmatter(path)
    data["evidence"] = [e for e in data["evidence"] if e["client_ref"] == ref("northwind-pay")]
    path.write_text(render_frontmatter(data, body))
    later = group(report(home, date(2026, 12, 11)))
    assert later["verdict"] == "candidate" and later["reason"] == "single_client"


def test_tests_from_before_onboarding_again_are_never_read(home: Path) -> None:
    experiment(home, "ledgerly", MEDIUM_WIN)  # locked 2026-11-10
    registry.update(home, "ledgerly", onboarded_at="2026-11-20T00:00:00Z")
    companies, _ = friday_prep.load_companies(home)
    assert next(c for c in companies if c.client_id == "ledgerly").decisions == []
    experiment(home, "ledgerly", MEDIUM_WIN, slug="after-again", start=parse_ts("2026-11-21T17:00:00Z"))
    companies, _ = friday_prep.load_companies(home)
    assert [d["prereg"]["locked_at"][:10] for d in next(c for c in companies if c.client_id == "ledgerly").decisions] == [
        "2026-11-21"
    ]
    since = parse_ts("2026-11-10T18:00:00Z")
    assert not friday_prep._locked_after({"prereg": {}}, since) and not friday_prep._locked_after({}, since)
    # Same day, an hour earlier: still from before onboarding again, so never read.
    assert not friday_prep._locked_after({"prereg": {"locked_at": "2026-11-10T17:00:00Z"}}, since)
    assert friday_prep._locked_after({"prereg": {"locked_at": "2026-11-10T18:00:00Z"}}, since)
    # An entry that was onboarded again and lost its code never falls back to the old derived one.
    registry.update(home, "ledgerly", former_refs=["c-0000aaaa"])
    data = registry.load(home)
    next(e for e in data["clients"] if e["id"] == "ledgerly").pop("client_ref")
    registry.save(home, data)
    with pytest.raises(friday_prep.PrepError, match="lost its client_ref"):
        friday_prep.load_companies(home)
    with pytest.raises(offboard.OffboardError, match="lost its client_ref"):
        offboard.plan_company(home, "ledgerly")
