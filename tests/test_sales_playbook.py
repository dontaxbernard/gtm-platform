"""`gtm sales-playbook`: the guide for a new sales leader or rep. All names and numbers are made up."""

from __future__ import annotations

import html
import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import ARMS_AB, RunExperiment, arm_counts, ts

from gtm.brain import index as gindex
from gtm.core.config import load_config
from gtm.core.util import write_frontmatter, write_json
from gtm.digest import report
from gtm.digest import sales_playbook as sp
from gtm.experiments import entries, stats
from gtm.safety import anonymize, leaks, validation
from gtm.safety.validation import validate_repo

TODAY = date(2026, 12, 23)
CONFIG = load_config()
Q, S = '"Question subject" (version B)', '"Statement subject" (version A)'
WIN, LOSS, FLAT = ((1200, 12), (1200, 30)), ((1200, 30), (1200, 12)), ((1200, 20), (1200, 21))


def company(cid: str, name: str, domain: str) -> dict[str, Any]:
    return {"id": cid, "display_name": name, "domains": [domain], "repo": f"acme-org/gtm-client-{cid}", "owners": ["@alex-operator"],
            "status": "active"}


@pytest.fixture
def registry(tmp_path: Path) -> Path:
    path = tmp_path / "clients.json"
    write_json(path, {"schema_version": 1, "clients": [company("northwind-pay", "Northwind Pay", "northwindpay.test"),
                                                       company("ledgerly", "Ledgerly", "ledgerly.test")]})
    return path


def decision(did: str = "a", a: tuple[int, int] = WIN[0], b: tuple[int, int] = WIN[1], *, more: dict[str, Any] | None = None,
             a_extra: dict[str, int] | None = None, b_extra: dict[str, int] | None = None, **fields: Any) -> dict[str, Any]:
    """A concluded test as export_rows gives it, with results computed by the engine itself."""
    counts = {"A": arm_counts(*a, **(a_extra or {})), "B": arm_counts(*b, **(b_extra or {})), **(more or {})}
    arms = [*({**a} for a in ARMS_AB), *({"id": k, "role": "treatment", "description": f"Idea {k}"} for k in more or {})]
    return {"kind": "decision", "path": f"decisions/{did}.md", "id": f"dec-{did}", "type": "ab_test", "channel": "email",
            "status": "concluded", "started": "2026-12-01", "ended": "2026-12-15", "provenance": "api",
            "prereg": {"hypothesis": f"Idea {did}", "primary_metric": "positive_reply_rate", "arms": arms,
                       "pattern_keys": [f"angle.{did}"], "segment": {}},
            "results": stats.analyze(counts, arms, "positive_reply_rate"), **fields}


def one(*rows: dict[str, Any]) -> sp.Lesson:
    return next(x for x in sp.lessons(rows, TODAY, CONFIG)[0] if x.row["id"] == rows[0]["id"])


def versions(d: dict[str, Any], a: str, b: str, **prereg: Any) -> dict[str, Any]:
    """The same test with its two versions described as `a` (the original) and `b`."""
    arms = [{**d["prereg"]["arms"][0], "description": a}, {**d["prereg"]["arms"][1], "description": b}]
    return {**d, "prereg": {**d["prereg"], "arms": [*arms, *d["prereg"]["arms"][2:]], **prereg}}


def short(*rows: dict[str, Any]) -> tuple[str, str]:
    """(Do, Don't) as the page shows them."""
    page = html.unescape(sp.to_html("X", *sp.lessons(rows, TODAY, CONFIG), "2026-12-23"))
    do, dont = page.split("<h3>Do</h3>")[1].split("<h2>")[0].split("<h3>Don't</h3>")
    return do, dont


def make(repo: entries.ClientRepo, registry: Path, **kw: Any) -> str:
    return sp.playbook(repo.root, registry, TODAY, **kw)[1]


def test_a_real_workspace_becomes_a_playbook(
    repo: entries.ClientRepo, run_experiment: RunExperiment, registry: Path
) -> None:
    won, _ = run_experiment(*WIN, slug="question-subjects")
    entries.promote_winner(repo, won, mechanism="Buyers in an audit answer a question about it. " * 3,
                           falsifier="Two losses in a row", boundary="Only companies with an audit due", now=ts(9))
    longer = [{**ARMS_AB[0], "description": "One-line intro"}, {**ARMS_AB[1], "description": "Long intro"}]
    lost, _ = run_experiment(*LOSS, slug="long-intros", start=ts(20), pattern_keys=("angle.peer_proof",), arms=longer)
    entries.log_anti_pattern(repo, lost, failure_mode="Fewer replies than before", suspected_cause="Too long to read",
                             do_instead="Open with one line", now=ts(29))
    run_experiment(slug="short-cta", conclude=False, start=ts(40), pattern_keys=("cta.meeting_ask",))
    page = html.unescape(make(repo, registry))
    assert "2 tests finished; 2 gave an answer you can act on." in page
    do, dont = page.split("<h3>Do</h3>")[1].split("<h3>Don't</h3>")
    assert won in do and lost not in do and lost in dont.split("<h2>")[0]
    assert 'Use "Question subject" (version B), not "Statement subject" (version A).' in page
    assert 'Don\'t use "Long intro" (version B); stay with "One-line intro" (version A).' in page
    for text in ("Only companies with an audit due", "Two losses in a row", "Too long to read", "Open with one line",
                 "Being tested now", '99.8% chance "Question subject" (version B) truly does better', "Strong evidence"):
        assert text in page
    assert "<script" not in page and "http" not in page and "SIMULATED" not in page
    assert make(repo, registry) == make(repo, registry)  # the same tests always give the same page
    assert "SIMULATED DATA" in make(repo, registry, simulated=True)


def test_a_new_company_gets_an_honest_short_page(repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment
                                                 ) -> None:
    page = make(repo, registry)
    assert "No test has finished yet, so there is nothing proven to pass on." in page
    assert page.count("Nothing proven yet.") == 2 and "<article" not in page
    run_experiment(*FLAT)
    page = make(repo, registry)
    assert "1 test finished; 0 gave an answer you can act on. Nothing here is proven" in page
    assert page.count("Nothing proven yet.") == 2 and "No clear answer" in page


def test_another_companys_lessons_never_get_in(repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment
                                               ) -> None:
    """The workspace holds a copy of the shared brain, built from other companies' tests: none of it is used."""
    run_experiment(*WIN)
    write_frontmatter(repo.root / "shared" / "lessons" / "les.md", {"id": "les-planted", "title": "Planted shared lesson",
                                                                    "status": "active", "evidence": []})
    assert "Planted shared lesson" in [e.get("title") for e in sp.export_rows(repo.root / "shared")]
    page = make(repo, registry)
    assert "Planted shared lesson" not in page and "les-planted" not in page and "1 test finished" in page


@pytest.mark.parametrize("name", ["Ledgerly", "ledgerly.test", "LEDGERLY", "L\u200bedgerly"])
def test_another_companys_name_stops_it(repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment, name: str
                                        ) -> None:
    dec_id, _ = run_experiment(*WIN)
    entries.promote_winner(repo, dec_id, mechanism=f"This is what we saw work at {name} last year, with the same buyers. " * 2,
                           falsifier="Two losses in a row", boundary="Only companies with an audit due", now=ts(9))
    with pytest.raises(report.ReportError, match="no playbook was made"):
        make(repo, registry)


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda d: d["results"].update(confidence="high"), "provenance"),  # a hint typed up to proven
        (lambda d: d["results"].update(outcome="win"), "provenance"),
        (lambda d: d.update(ended="2026-12-20"), "'ended' is not the day"),  # an old result made to look new
        (lambda d: d["prereg"].update(hypothesis="Ask pat@ledgerbuyer.com about it, they loved it"), "problem"),
    ],
)
def test_planted_errors_stop_it(repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment, change: Any,
                                said: str) -> None:
    dec_id, _ = run_experiment(*FLAT)
    path, d, body = repo.decision(dec_id)
    change(d)
    write_frontmatter(path, d, body)
    gindex.write_index(repo.root)
    with pytest.raises(report.ReportError, match=said):
        make(repo, registry)


@pytest.mark.parametrize(
    ("rows", "kind", "advice"),
    [
        ([decision()], "worked", f"Use {Q}, not {S}."),
        ([decision("a", *LOSS)], "failed", f"Don't use {Q}; stay with {S}."),
        ([decision("a", *FLAT)], "unclear", f"No answer yet between {S} and {Q}."),
        ([decision("a", (400, 6), (400, 20))], "hint", f"{Q} looked better than {S}. Not proven."),
        ([decision("a", (400, 20), (400, 6))], "hint", f"{S} looked better than {Q}. Not proven."),
        ([decision("a", (60, 0), (60, 5))], "hint", f"{Q} looked better"),
        ([decision(b_extra={"spam_complaints": 30})], "hurt", f"Don't use {Q}: spam complaints 2.5% (limit 0.1%)."),
        # The original went over a limit: never "stay with" it, and never say the other version did.
        ([decision("a", *LOSS, a_extra={"spam_complaints": 30})], "hurt", f"Don't use {S}: spam complaints 2.5% (limit 0.1%)."),
        ([decision("a", *FLAT, a_extra={"spam_complaints": 30})], "hurt", f"Don't use {S}: spam"),
        ([decision(a_extra={"spam_complaints": 30})], "worked", f"Use {Q}, not {S}."),
        # Bounces alone point at the contact list first.
        ([decision(b_extra={"bounces": 100})], "hurt", f"Don't use {Q} until the contact list is checked: bounces 7.7% (limit 3.0%)."),
        ([decision(b_extra={"unsubscribes": 60}, more={"C": arm_counts(1200, 30, unsubscribes=60)})], "hurt",
         f'Don\'t use {Q}: requests to stop 5.0% (limit 1.0%). Don\'t use "Idea C" (version C): requests'),
    ],
)  # fmt: skip
def test_what_each_result_becomes(rows: list[dict[str, Any]], kind: str, advice: str) -> None:
    lesson = one(*rows)
    assert (lesson.kind, lesson.advice[: len(advice)]) == (kind, advice)


def test_a_reversed_retest_is_never_two_opposite_orders() -> None:
    won = decision("a")
    # The winner became the original, and the old original beat it: the engine calls both a win.
    back = versions(decision("b"), "Question  SUBJECT", "Statement subject")
    assert (one(won, back).kind, one(back, won).kind) == ("ask", "ask")
    assert one(won, back).advice == f"{Q} did better than {S} here, but dec-b found the reverse."
    assert all("Nothing proven yet." in part for part in short(won, back))
    # A retest that agrees, with the roles swapped, backs the result up.
    agrees = versions(decision("b", *LOSS, prereg={**won["prereg"]}), "Question subject", "Statement subject")
    do, dont = short(won, agrees)
    assert f"Use {Q}, not {S}." in do and 'Don\'t use "Statement subject" (version B); stay with' in dont


def test_only_the_last_of_a_chain_of_winners_is_advice() -> None:
    first, second = versions(decision("a"), "Product", "Job post"), versions(decision("b"), "Job post", "Question")
    do, dont = short(first, second)
    assert 'Use "Question"' in do and 'Use "Job post"' not in do and "Nothing proven" in dont
    assert "but a better version beat it in dec-b" in one(first, second).advice
    # A failed idea stays failed, but nobody is sent back to an original that has since been beaten.
    lost = versions(decision("c", *LOSS), "Job post", "Case study")
    assert one(lost).advice == 'Don\'t use "Case study" (version B); stay with "Job post" (version A).'
    assert one(lost, second).advice == 'Don\'t use "Case study" (version B).'
    assert "a better version beat it in dec-b" in dict(one(lost, second).facts)["Don't lean on the original either"]
    # Other contacts, another channel, or a result that isn't proven beats nothing.
    for other in (
        {**second, "channel": "phone"},
        versions(decision("b", (400, 6), (400, 20)), "Job post", "Question"),
        {**second, "prereg": {**second["prereg"], "segment": {"vertical": "retail"}}},
    ):
        apart = {**first, "prereg": {**first["prereg"], "segment": {"vertical": "fintech"}}}
        assert one(apart, other).kind == "worked"


def test_a_version_unsafe_in_any_test_is_never_recommended() -> None:
    won = decision("a")
    later = versions(decision("b", a_extra={"spam_complaints": 30}), "Question subject", "Job post")
    do, dont = short(won, later)
    assert "Use " + Q not in do and 'Use "Job post"' in do
    assert 'Don\'t use "Question subject" (version A): spam complaints 2.5%' in dont
    assert f"but {Q} went over a safety limit in dec-b" in one(won, later).advice
    # What beat another version only by being unsafe can't overrule that version's own win.
    base = versions(decision("c"), "Product", "Statement subject")
    assert one(base, won).kind == "ask" and one(base, won, later).kind == "worked"
    # An unsafe third version that wasn't the one judged is in the warnings too.
    third = decision("d", more={"C": arm_counts(1200, 5, spam_complaints=30)})
    do, dont = short(third)
    assert f"Use {Q}" in do and 'Don\'t use "Idea C" (version C): spam' in dont
    assert "It doesn't rank the others" in dict(one(third).facts)["More than two versions"]


def test_an_original_whose_safety_is_not_proven_is_not_a_place_to_stay() -> None:
    watch = decision("a", *LOSS, a_extra={"spam_complaints": 3})
    assert watch["results"]["per_arm"]["A"]["guardrail_watch"] == ["spam_complaint_rate"]
    assert one(watch).advice == f"Don't use {Q}."
    assert dict(one(watch).facts)["Don't lean on the original either"] == (
        "its spam complaints looked high: check them in the sending tool before using it")
    # A win can't be typed up past the engine's own cap for the same reason.
    typed = decision("a", b_extra={"spam_complaints": 3})
    typed["results"]["confidence"] = "high"
    assert (one(typed).kind, one(typed).sure) == ("ask", "Not settled")


def unmeasured(did: str, a: tuple[int, int], b: tuple[int, int], arms: str = "AB", **fields: Any) -> dict[str, Any]:
    """A test whose sending tool reports no spam complaints for the versions named in `arms`."""
    d = decision(did, a, b, **fields)
    counts = {"A": arm_counts(*a), "B": arm_counts(*b)}
    for arm in arms:
        del counts[arm]["spam_complaints"]
    manual = {"provenance": "manual"} if fields.get("provenance") == "manual" else {}
    return {**d, "results": stats.analyze(counts, d["prereg"]["arms"], "positive_reply_rate", **manual)}


def test_a_win_whose_complaints_were_never_measured_says_what_to_check() -> None:
    """Some sending tools report no spam complaints: every win there is strong on replies and unknown on safety."""
    won = unmeasured("a", (12000, 120), (12000, 400))
    assert won["results"]["confidence"] == "low"
    assert one(won).kind == "ask" and "Weak" not in one(won).sure
    assert one(won).advice == (f"{Q} did better than {S} here, but its spam complaints weren't measured: check them in the "
                               "sending tool before using it.")
    assert "Nothing proven yet." in short(won)[0]
    # The same for an original that a loss would send people back to.
    lost = unmeasured("a", *LOSS, arms="A")
    assert one(lost).advice == f"Don't use {Q}." and "weren't measured" in dict(one(lost).facts)["Don't lean on the original either"]
    # Weak on replies as well, or numbers nobody checked: a hint, and the page says which.
    assert one(unmeasured("a", (400, 6), (400, 20))).kind == "hint"
    by_hand = one(unmeasured("a", (12000, 120), (12000, 400), provenance="manual"))
    assert by_hand.kind == "hint" and "typed in by hand and nobody has checked them" in by_hand.advice


@pytest.mark.parametrize(
    ("retest", "kind", "said"),
    [
        (decision("b", (20000, 400), (20000, 380)), "ask", "counting every test of these two (dec-b), it isn't clear"),
        (decision("b", (20000, 400), (20000, 400)), "ask", "counting every test of these two (dec-b), it isn't clear"),
        (unmeasured("b", (12000, 400), (12000, 120)), "ask", "dec-b found the reverse"),
        (decision("b", (12000, 400), (12000, 120), provenance="manual"), "ask", "dec-b found the reverse"),
        # Too small to say anything: it must not undo a clear answer.
        (decision("b", (50, 1), (50, 1)), "worked", "Use "),
        (decision("b", (1200, 12), (1200, 30)), "worked", "Use "),
    ],
)
def test_every_test_of_the_same_two_messages_counts(retest: dict[str, Any], kind: str, said: str) -> None:
    lesson = one(decision("a"), retest)
    assert lesson.kind == kind and said in lesson.advice
    if kind == "worked":
        assert dict(lesson.facts)["Other tests of these two"] == "dec-b. Their numbers are counted in the advice"


def test_a_retest_with_another_measure_is_not_added_up_but_a_clear_loss_still_counts() -> None:
    flat, lost = decision("b", (20000, 400), (20000, 400)), decision("b", (12000, 400), (12000, 120))
    for other, kind in ((flat, "worked"), (lost, "ask")):
        other["prereg"]["primary_metric"] = "reply_rate"
        for arm in other["results"]["per_arm"].values():
            arm["replies"] = arm["positive_replies"]
        assert one(decision("a"), other).kind == kind


def test_the_strength_shown_is_the_lower_of_the_test_and_all_tests_together() -> None:
    alone, again = decision("a"), decision("b", (3000, 60), (3000, 62))
    assert one(alone).sure == "Strong evidence" and "99.8% chance" in dict(one(alone).facts)["Chance it's right"]
    both = one(alone, again)
    assert (both.kind, both.sure) == ("worked", "Good evidence")
    assert float(dict(both.facts)["Chance it's right"].split("%")[0]) < 95


def test_a_message_that_lost_as_a_third_version_is_not_recommended() -> None:
    won = versions(decision("a"), "Product", "Job post")
    third = versions(decision("b", (1200, 30), (1200, 60), more={"C": arm_counts(1200, 8)}), "Case study", "Question")
    third["prereg"]["arms"][2]["description"] = "Job post"
    assert one(won, third).kind == "ask" and "a better version beat it in dec-b" in one(won, third).advice
    # The version that beat it was itself over a safety limit: that is no reason to drop a safe one.
    unsafe = versions(decision("b", (1200, 60), (1200, 8), a_extra={"spam_complaints": 30}), "Question", "Job post")
    assert one(won, unsafe).kind == "worked"


def test_a_retired_message_is_not_recommended_by_another_test() -> None:
    note = {"kind": "winner", "decision_ref": "dec-a", "status": "retired"}
    old, new = versions(decision("a"), "Job post", "Question"), versions(decision("b"), "Case study", "Question")
    assert one(new, old, note).kind == "ask" and "stopped using it after dec-a" in one(new, old, note).advice
    lost = versions(decision("c", *LOSS), "Question", "Long intro")
    assert one(lost, old, note).advice == 'Don\'t use "Long intro" (version B).'


def test_versions_nobody_described_are_not_advice() -> None:
    bare = decision()
    bare["prereg"]["arms"] = [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}]
    assert one(bare).kind == "ask" and "version B of dec-a" in one(bare).advice and "ask who ran it" in one(bare).advice
    assert one(versions(decision(), "Same words", "same  WORDS")).kind == "ask"


def test_two_tests_of_one_idea_that_disagree_are_not_advice() -> None:
    keys = {"pattern_keys": ["angle.pain"]}
    won = versions(decision("a"), "Plain", "Pain", **keys)
    lost = versions(decision("b", *LOSS), "Short", "Pain, longer", **keys)
    assert one(won, lost).kind == one(lost, won).kind == "ask" and "went the other way: dec-b" in one(won, lost).advice
    unsafe = versions(decision("b", b_extra={"spam_complaints": 30}), "Short", "Pain, longer", **keys)
    assert one(won, unsafe).kind == "ask" and one(unsafe, won).kind == "hurt"
    assert "the same idea went over a safety limit in dec-b" in one(won, unsafe).advice
    for other in (
        versions(decision("b", *LOSS), "Pain", "Pain, longer", **keys),  # both favor the same message
        versions(decision("b", *LOSS), "Short", "Pain, longer"),  # another idea
        {**lost, "channel": "phone"},
        {**lost, "results": {**lost["results"], "confidence": "low"}},  # too weak to undo a clear answer
    ):
        assert one(won, other).kind == "worked"


def test_short_lines_say_who_where_and_when() -> None:
    owner = versions(decision("a"), "Statement", "Question", segment={"persona": "Owner"})
    cfo = versions(decision("b", *LOSS), "Statement", "Question", segment={"persona": "CFO", "vertical": ["retail"]})
    note = {"kind": "winner", "decision_ref": "dec-a", "status": "active", "why_it_won": {"boundary": "Only if hiring."}}
    do, dont = short(owner, cfo, note)
    assert "For: Email, job role: Owner. Only where: Only if hiring. Strong evidence, test ended 2026-12-15." in do
    assert "For: Email, job role: CFO; industry: retail. Strong" in dont
    assert "no particular audience recorded" in short(decision())[0]


def test_safety_warnings_are_never_cut_from_the_short_list() -> None:
    old = decision("old", b_extra={"spam_complaints": 30}, ended="2026-10-01")
    failed = [decision(f"t{i}", *LOSS) for i in range(7)]
    rows = [versions(d, f"Plain {i}", f"Idea {i}") for i, d in enumerate([*failed, old])]
    _, dont = short(*rows)
    assert dont.index('"Idea 7"') < dont.index('"Idea 6"') and "2 more below." in dont and dont.count("<a ") == 6


def test_a_retired_winner_is_not_advice_and_a_missing_reason_is_said() -> None:
    won = decision()
    note = {"kind": "winner", "decision_ref": "dec-a", "status": "retired"}
    assert one(won, note).kind == "ask" and "but the company stopped using this result" in one(won, note).advice
    weak = decision("a", (400, 6), (400, 20))
    assert one(weak, note).kind == "hint" and "stopped using" in dict(one(weak, note).facts)["Retired"]
    assert "Not written down yet" in dict(one(won).facts)["Why we think it worked"]


def test_age_order_and_the_short_list() -> None:
    edge = (TODAY - timedelta(days=90)).isoformat()
    past = (TODAY - timedelta(days=91)).isoformat()
    assert not one(decision(ended=edge)).old and one(decision(ended=past)).old
    many = [versions(decision(f"t{i}", ended=f"2026-12-0{i + 1}"), f"Plain {i}", f"Idea {i}") for i in range(7)]
    many[0]["ended"] = "2026-01-01"
    found, rest = sp.lessons(many, TODAY, CONFIG)
    assert [x.row["id"] for x in found] == [f"dec-t{i}" for i in (6, 5, 4, 3, 2, 1, 0)] and rest == []
    page = sp.to_html("X", found, rest, "2026-12-23")
    top = page.split("<h3>Do</h3>")[1].split("</ul>")[0]
    assert top.count("<a ") == sp.TOP and "2 more below." in top
    assert "Old: check first." in sp.to_html("X", found[-1:], [], "2026-12-23")


def test_unfinished_and_untested_work_is_listed_without_results() -> None:
    plan = {"hypothesis": "Later idea", "arms": ARMS_AB}
    rows = [{**decision("r"), "status": "running"}, {**decision("p"), "status": "planned", "prereg": plan},
            {**decision("s"), "status": "abandoned", "abandon_reason": "spam complaints on version B"},
            {**decision("d"), "type": "strategy", "results": None, "prereg": {}, "rationale": "Go west first"}]
    found, rest = sp.lessons(rows, TODAY, CONFIG)
    page = html.unescape(sp.to_html("X", found, rest, "2026-12-23"))
    assert found == [] and "%" not in page.split("<h1>")[1]
    for text in ("We're testing whether this is true: ", "Planned next: ideas, not results", "Later idea", "Stopped early: no result. Ask why before reusing any of it",
                 "abandoned: spam complaints on version B", "Versions: Statement subject; Question subject",
                 "Ask who runs the test before contacting anyone in it",
                 "Decided without a test", "Go west first"):
        assert text in page


def test_free_text_cannot_become_markup() -> None:
    bad = decision()
    bad["prereg"]["hypothesis"] = "<script>alert(1)</script>"
    bad["prereg"]["arms"] = [{**ARMS_AB[0], "description": '"><img src=x>'}, {"id": "B", "role": "treatment", "description": "ok"}]
    bad["prereg"]["segment"] = {"vertical": ["<b>x</b>", "y"], "company_size": "1-10", "geo": []}
    page = sp.to_html("<i>Co</i>", *sp.lessons([bad], TODAY, CONFIG), "2026-12-23")
    assert not re.search(r"<(script|img|b|i)\b", page)
    assert "industry: &lt;b&gt;x&lt;/b&gt;, y; company size: 1-10" in page and "Use &quot;ok&quot; (version B), not &quot;" in page


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda d: d["results"].update(outcome=None), "needs an outcome and a confidence"),
        (lambda d: d["results"].update(confidence="certain"), "needs an outcome and a confidence"),
        (lambda d: d["results"]["lift"].update(arm="Z"), "not in the test's plan"),
        (lambda d: d["prereg"].update(arms=[ARMS_AB[1]]), "not in the test's plan"),
        (lambda d: d["results"]["per_arm"].pop("A"), "not in the test's plan"),
        (lambda d: d["prereg"].update(arms=["A", "B"]), "decisions/a.md: can't be read as a finished test (TypeError"),
        (lambda d: d.update(ended="2026-13-45"), "decisions/a.md: can't be read as a finished test (ValueError"),
    ],
)
def test_results_that_do_not_add_up_are_refused(change: Any, said: str) -> None:
    d = decision()
    change(d)
    with pytest.raises(report.ReportError, match=re.escape(said)):
        one(d)


def test_the_command(repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment, tmp_path: Path,
                     capsys: pytest.CaptureFixture[str]) -> None:
    run_experiment(*WIN)
    base = [str(repo.root), "--registry", str(registry)]
    assert sp.main(base) == 0
    shown = capsys.readouterr()
    assert shown.out.startswith("<!DOCTYPE html>") and "keep it with the company" in shown.err
    out = tmp_path / "playbook.html"
    for _ in range(2):
        assert sp.main([*base, "--simulated", "--out", str(out)]) == 0
        assert "for Northwind Pay. 1 test finished; 1 gave an answer" in capsys.readouterr().out
    assert "SIMULATED DATA" in out.read_text()
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    write_json(tmp_path / "shape.json", "ledgerly")
    write_json(tmp_path / "empty.json", {"schema_version": 1, "clients": []})
    for args, said in (
        ([str(tmp_path / "nowhere"), "--registry", str(registry)], "is not a company workspace"),
        ([str(repo.root), "--registry", str(tmp_path / "missing.json")], "restore it from its git history"),
        ([str(repo.root), "--registry", str(broken)], "can't read the list of companies"),
        ([str(repo.root), "--registry", str(tmp_path / "empty.json")], "restore empty.json"),
        ([str(repo.root), "--registry", str(tmp_path / "shape.json")], "can't be used to check"),
        ([*base, "--company", "ledgerly"], "holds the company 'northwind-pay', not 'ledgerly'"),
        ([*base, "--out", str(report.ENGINE_ROOT / "p.html")], "a gtm folder"),
        ([*base, "--out", str(tmp_path)], "is a folder"),
    ):
        assert sp.main(args) == 1
        err = capsys.readouterr().err
        assert said in err and "Traceback" not in err
    before = {p: p.read_bytes() for p in repo.root.rglob("*") if p.is_file()}
    sp.main(base)
    assert before == {p: p.read_bytes() for p in repo.root.rglob("*") if p.is_file()}  # it changes nothing


@pytest.mark.parametrize(
    ("file", "text", "said"),
    [
        ("client.json", "[1]", "must hold a company's details, not list"),
        ("client.json", "{", "can't read the company's files: "),
        ("config/gtm.json", "[]", "problem(s), so no playbook was made"),
        ("config/gtm.json", '{"schema_version": 1, "lesson_review_days": null}', "has a setting that can't be used"),
    ],
)
def test_damaged_files_are_refused_plainly(repo: entries.ClientRepo, registry: Path, file: str, text: str, said: str) -> None:
    (repo.root / "config").mkdir(exist_ok=True)
    (repo.root / file).write_text(text)
    with pytest.raises(report.ReportError, match=re.escape(said)):
        make(repo, registry)


def test_another_companys_name_is_found_in_every_form_the_page_would_show(
    repo: entries.ClientRepo, tmp_path: Path, run_experiment: RunExperiment
) -> None:
    listed = tmp_path / "clients.json"
    write_json(listed, {"schema_version": 1, "clients": [company("northwind-pay", "Northwind Pay", "northwindpay.test"),
                                                         company("oreilly", "O'Reilly\u00a0Roofing", "oreilly.test")]})
    dec_id, _ = run_experiment(*WIN)
    entries.promote_winner(repo, dec_id, mechanism="Seen at O'Reilly Roofing last year: the same buyers answered. " * 2,
                           falsifier="Two losses in a row", boundary="Only companies with an audit due", now=ts(9))
    assert not validate_repo(repo.root, ["O'Reilly Roofing"])  # the file doubles the apostrophe, so its check can't see it
    with pytest.raises(report.ReportError, match=r"winners/.* holds another company's name"):
        make(repo, listed)


def test_a_company_cannot_claim_another_companys_name_as_its_own(
    repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment
) -> None:
    dec_id, _ = run_experiment(*WIN)
    entries.promote_winner(repo, dec_id, mechanism="We saw this at ledgerly.test with the very same kind of buyers. " * 2,
                           falsifier="Two losses in a row", boundary="Only companies with an audit due", now=ts(9))
    client = json.loads((repo.root / "client.json").read_text())
    write_json(repo.root / "client.json", {**client, "domains": [*client["domains"], "ledgerly.test"]})
    gindex.write_index(repo.root)
    with pytest.raises(report.ReportError, match="holds another company's name"):
        make(repo, registry)


def test_a_name_listed_only_in_the_environment_stops_it(repo: entries.ClientRepo, registry: Path, run_experiment: RunExperiment,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    dec_id, _ = run_experiment(*WIN)
    entries.promote_winner(repo, dec_id, mechanism="This is what we saw work at Tidewater last year, with the same buyers. " * 2,
                           falsifier="Two losses in a row", boundary="Only companies with an audit due", now=ts(9))
    assert "Tidewater" in make(repo, registry)
    monkeypatch.setenv("CLIENT_DENYLIST", "Tidewater")
    with pytest.raises(report.ReportError, match="no playbook was made"):
        make(repo, registry)


@pytest.mark.parametrize("text", ["[1]", '{"id": "northwind-pay", "connectors": [1]}', '{"connectors": {"sending": "x"}}',
                                  '{"id": "northwind-pay", "limits": "350 a day"}', '{"limits": {"daily_send_cap": "350"}}'])
def test_validate_names_a_damaged_company_file_instead_of_crashing(repo: entries.ClientRepo, text: str) -> None:
    (repo.root / "client.json").write_text(text)
    assert any(i.path == "client.json" and i.rule == "schema" for i in validate_repo(repo.root))


def test_validate_reports_a_decision_it_cannot_read(repo: entries.ClientRepo, run_experiment: RunExperiment) -> None:
    dec_id, _ = run_experiment(*WIN)
    path, d, body = repo.decision(dec_id)
    write_frontmatter(path, {**d, "arm_map": "lost"}, body)
    found = [str(i) for i in validate_repo(repo.root)]
    assert any(path.name in i for i in found) and any("the check couldn't finish" in i for i in found)


def test_a_rival_unsafe_for_other_contacts_still_counts_where_it_won() -> None:
    """Found in the re-check: retail bounces hid a fintech win, so the page said both "Use" and "Don't use"."""
    everyone = versions(decision("a"), "Product", "Question", segment={"vertical": ["retail", "fintech"]})
    retail = versions(decision("b", (1200, 20), (1200, 20), b_extra={"bounces": 100}),
                      "Statement", "Case study", segment={"vertical": "retail"})
    fintech = versions(decision("c", *LOSS), "Case study", "Question", segment={"vertical": "fintech"})
    assert one(everyone, fintech, retail).kind == "ask" and "beat it in dec-c" in one(everyone, fintech, retail).advice
    assert one(fintech, everyone, retail).advice.startswith("Don't use \"Question\"")
    # Over the limit for the same contacts, its win is no reason to drop a safe message.
    unsafe = versions(decision("d", *LOSS, a_extra={"bounces": 100}), "Case study", "Question",
                      segment={"vertical": "fintech"})
    assert one(everyone, unsafe).kind == "worked"


@pytest.mark.parametrize("broken", ["[1]", '"x"', "{", '{"domains": 5}', '{"domains": "northwindpay.test"}', '{"aliases": 7}'])
def test_every_validate_step_reports_a_damaged_client_file(
    repo: entries.ClientRepo, registry: Path, capsys: pytest.CaptureFixture[str], broken: str
) -> None:
    (repo.root / "client.json").write_text(broken)
    assert validation.main([str(repo.root), "--registry", str(registry)]) == 1
    assert leaks.main(["--root", str(repo.root), "--registry", str(registry)]) == 2
    assert "scan_leaks: error:" in capsys.readouterr().err
    assert gindex.main(["--root", str(repo.root), "--check"]) in (1, 2)


def test_every_validate_step_reports_a_damaged_decision(
    repo: entries.ClientRepo, run_experiment: RunExperiment, capsys: pytest.CaptureFixture[str]
) -> None:
    dec_id, _ = run_experiment(*WIN)
    path, d, body = repo.decision(dec_id)
    write_frontmatter(path, {**d, "arm_map": "lost"}, body)
    assert gindex.main(["--root", str(repo.root), "--check"]) == 2
    assert "value of the wrong kind" in capsys.readouterr().err


@pytest.mark.parametrize("broken", ["{", '{"clients": 5}', '{"clients": [{"id": "a", "domains": 5}]}'])
def test_a_damaged_list_of_companies_stops_validate(
    repo: entries.ClientRepo, tmp_path: Path, capsys: pytest.CaptureFixture[str], broken: str
) -> None:
    (tmp_path / "bad.json").write_text(broken)
    assert validation.main([str(repo.root), "--registry", str(tmp_path / "bad.json")]) == 2
    assert "validate: error:" in capsys.readouterr().err
    with pytest.raises(anonymize.AnonymizeError):
        anonymize.denylist_from_clients([["a"]])  # type: ignore[list-item]


def test_a_message_another_tests_advice_turns_down_is_never_recommended() -> None:
    """Found by the stress run: "Case study" was sent twice in one test, so that test alone didn't settle it, but its
    advice, which counts the test near it, did. The line that says "Use" has to see that too."""
    won = versions(decision("a", (700, 7), (1200, 48)), "Question", "Case study", segment={"vertical": "fintech"})
    retail = versions(decision("b", (3000, 60), (1200, 48)), "Case study", "Job post", segment={"vertical": "retail"})
    twice = versions(decision("c", (3000, 120), (700, 14), more={"C": arm_counts(3000, 30)}), "Job post", "Case study")
    twice["prereg"]["arms"][2]["description"] = "Job post"
    assert one(twice, won, retail).advice.startswith("Don't use \"Case study\"")
    assert one(won, twice, retail).kind == "ask" and "a better version beat it in dec-b, dec-c" in one(won, twice, retail).advice
    # The same when it is the two versions of this very test that another test's advice puts the other way round.
    here = versions(decision("d", (700, 7), (1200, 48)), "Question", "Case study", segment={"vertical": "fintech"})
    between = versions(decision("e", (700, 17), (700, 14)), "Question", "Case study")
    there = versions(decision("f", (3000, 240), (3000, 30)), "Question", "Case study", segment={"vertical": "retail"})
    assert one(here, between).kind == "worked"
    assert one(here, between, there).kind == "ask" and "found the reverse" in one(here, between, there).advice


def test_a_number_too_big_to_be_real_is_refused() -> None:
    huge = decision("a")
    huge["results"]["per_arm"]["A"]["delivered"] = float("inf")
    with pytest.raises(report.ReportError, match="can't be read as a finished test"):
        sp.lessons([huge], TODAY, CONFIG)
