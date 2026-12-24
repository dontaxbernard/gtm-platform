"""Stress test for `gtm sales-playbook`: made-up companies thrown at it, each page read back and checked against rules
written separately from the code.

One run is one made-up company: up to 8 tests in any state, with results the stats engine computed on random counts
(safety breaches, missing counts, a third version), random ages, ideas, contacts, winners, anti-patterns and hostile
text. Versions share a few descriptions, so many companies hold retests, reversals and chains of winners. One run in
five also has a random value broken: that is refused plainly or still gives a well-formed page. A company with the
same content as an earlier one is skipped, not counted. `test_planted_faults_are_caught` breaks the playbook on
purpose and checks that this file notices. CI does a small number. For a long hunt, one process per seed:

    PYTHONPATH=.:hooks:tests python tests/test_stress_sales_playbook.py RUNS SEED
"""

from __future__ import annotations

import copy
import functools
import html
import random
import re
import sys
from collections import Counter
from datetime import date, timedelta
from typing import Any

import pytest

from gtm.core.config import load_config
from gtm.core.util import segments_overlap, sha256_obj
from gtm.digest import report
from gtm.digest import sales_playbook as sp
from gtm.experiments import stats

TODAY = date(2026, 12, 23)
METRIC = {"email": "positive_reply_rate", "linkedin": "linkedin_positive_reply_rate", "phone": "phone_meeting_rate"}
TEXT = ("Short intro", "<zz>bold</zz>", '"><zz onload=x>', "&lt;zz&gt;", "line one\nline two", "\u202eevil", "名前 🎯", "",
        "x" * 400, "</article></body><zz>", "=cmd()", "{braces} %s %d")
JUNK = (None, True, -1, 0, 3.7, float("nan"), float("inf"), "", "junk", [], ["x"], {}, {"x": 1}, "2026-13-45", "\ud800")
MESSAGES = ("Job post", "Product", "Question", "Case study", "job  POST", "product")  # few, so tests meet again
KEYS = ("angle.pain", "angle.peer", "cta.ask")
CONFIG = load_config()
TOP = 5  # failed or worked lines the short version may show
TITLES = {"worked": "What worked: keep doing this", "failed": "What didn't work: don't repeat it",
          "hurt": "What went over a safety limit: don't use it", "ask": "Not settled: don't act on these alone",
          "hint": "Hints: test again before relying on these", "unclear": "No clear answer"}
TAG = re.compile(r"</?(\w+)")
KNOWN = {"html", "head", "meta", "title", "style", "body", "h1", "h2", "h3", "p", "strong", "ul", "li", "a", "article",
         "dl", "dt", "dd"}


@functools.cache
def pool(seed: int, size: int) -> list[tuple[str, list[dict[str, Any]], dict[str, Any]]]:
    """(channel, arms, results) from the real stats engine. Half are big, safe tests, so clear answers often meet."""
    rng, out = random.Random(seed), []
    while len(out) < size:
        channel = rng.choice(("email", "email", "linkedin", "phone"))
        metric = stats.METRICS[METRIC[channel]]
        ids = ["A", "B", "C"][: rng.choice((2, 2, 3))]
        rng.shuffle(ids)
        control = rng.choice(ids)
        arms, counts, clean = [], {}, rng.random() < 0.5
        for i in ids:
            n = rng.choice((700, 1200, 3000) if clean else (40, 120, 320, 600, 1200, 3000))
            arms.append({"id": i, "role": "control" if i == control else "treatment"})
            c = {metric.denominator: n, metric.numerator: min(n, int(n * rng.choice((.01, .02, .04) if clean else (0, .005, .01, .02, .05, .1)))),
                 "contacted": n + (0 if clean else rng.choice((0, 0, 0, n // 5)))}
            c["bounces"] = c["contacted"] - n
            for k in ("spam_complaints", "unsubscribes"):
                if clean or rng.random() < 0.9:
                    c[k] = 0 if clean else rng.choice((0, 0, 0, 0, 1, 3, n // 20))
            counts[i] = c
        out.append((channel, arms, stats.analyze(counts, arms, metric.name, provenance="api" if clean else rng.choice(("api", "manual")))))
    return out


def company(rng: random.Random, results: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    # One company in three keeps retesting a few ideas on one channel, where advice is most likely to clash.
    clear = [x for x in results if x[0] == "email" and x[2]["confidence"] in ("medium", "high")]
    retests = bool(clear) and rng.random() < 0.34
    if retests:
        results = clear
    words = MESSAGES[:3] if retests and rng.random() < 0.6 else MESSAGES
    for i in range(rng.randrange(9)):
        channel, arms, res = rng.choice(results)
        status = rng.choice(("concluded",) * 5 + ("running", "planned", "abandoned"))
        did = f"dec-{i}"
        segment = rng.choice(({}, {"vertical": "fintech"}, {"vertical": ["retail", "Fintech"]}, {"vertical": "retail"}, {"persona": rng.choice(TEXT)}))
        rows.append({
            "kind": "decision", "id": did, "path": f"decisions/{i}.md", "type": "ab_test", "channel": channel,
            "status": status, "ended": (TODAY - timedelta(days=rng.choice((0, 5, 89, 90, 91, rng.randrange(900))))).isoformat(),
            "provenance": rng.choice(("api", "manual")), "abandon_reason": rng.choice(TEXT),
            "prereg": {"hypothesis": rng.choice(TEXT), "primary_metric": METRIC[channel], "segment": segment,
                       "pattern_keys": rng.sample(KEYS, 1 if retests else rng.choice((0, 1, 1, 2))),
                       "arms": [{**a, "description": rng.choice(words if rng.random() < 0.9 else TEXT)} for a in arms]},
            "results": copy.deepcopy(res) if status != "planned" else None})  # a running test may carry early numbers
        if status == "concluded" and rng.random() < 0.6:
            t = rng.choice(TEXT)
            rows.append({"kind": "winner", "id": f"win-{i}", "decision_ref": did, "status": rng.choice(("active", "active", "retired")),
                         "why_it_won": {"mechanism": t, "boundary": t, "falsifier": t}} if res["outcome"] == "win" else
                        {"kind": "anti_pattern", "id": f"anti-{i}", "decision_ref": did, "failure_mode": t,
                         "suspected_cause": t, "do_instead": t})
    rng.shuffle(rows)
    return rows


def break_one(rng: random.Random, rows: list[dict[str, Any]]) -> None:
    """Replace or drop one random value, however deep."""
    node: Any = rng.choice(rows)
    while True:
        key = rng.choice(list(node)) if isinstance(node, dict) else rng.randrange(len(node))
        if isinstance(node[key], (dict, list)) and node[key] and rng.random() < 0.8:
            node = node[key]
            continue
        if rng.random() < 0.3 and key != "kind":
            del node[key]
        else:
            node[key] = copy.deepcopy(rng.choice(JUNK))
        return


def said(row: dict[str, Any], arm: str) -> str:
    return " ".join(next(a.get("description", "") for a in row["prereg"]["arms"] if a["id"] == arm).split()).casefold()


def expected(rows: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """Test id -> (section, start of its advice), worked out from the rules on the page, not from the code."""
    done = [r for r in rows if r["kind"] == "decision" and r["status"] == "concluded"]
    retired = {r["decision_ref"] for r in rows if r["kind"] == "winner" and r["status"] == "retired"}

    def near(x: dict[str, Any], y: dict[str, Any]) -> bool:
        return bool(x["channel"] == y["channel"] and segments_overlap(x["prereg"]["segment"], y["prereg"]["segment"]))

    better, worse, arms, breached, blocked, strong = {}, {}, {}, {}, {}, {}
    for d in done:
        i, res = d["id"], d["results"]
        arms[i] = res["per_arm"]
        control = next(a["id"] for a in d["prereg"]["arms"] if a["role"] == "control")
        pair = [res["lift"]["arm"], control]
        better[i], worse[i] = reversed(pair) if res["outcome"] == "loss" else pair
        breached[i] = {a for a, x in arms[i].items() if x["guardrail_breaches"]}
        blocked[i] = breached[i] >= set(arms[i]) - {control} or (control in breached[i] and res["outcome"] != "win")
        strong[i] = (not blocked[i] and res["outcome"] != "inconclusive" and res["confidence"] in ("medium", "high")
                     and i not in retired)
    unsafe = {d["id"]: [o["id"] for o in done if near(d, o) and said(d, better[d["id"]])
                        and said(d, better[d["id"]]) in {said(o, a) for a in breached[o["id"]]}] for d in done}
    out = {}
    for d in done:
        i, res = d["id"], d["results"]
        win = res["outcome"] == "win"
        top, low = said(d, better[i]), said(d, worse[i])
        lost_to = [o for o in done if near(d, o) and strong[o["id"]] and not unsafe[o["id"]] and top
                   and said(o, worse[o["id"]]) == top and said(o, better[o["id"]]) not in ("", top)]
        reverse = any(said(o, better[o["id"]]) == low for o in lost_to)
        split = [o for o in done if near(d, o) and d["prereg"]["pattern_keys"]
                 and set(o["prereg"]["pattern_keys"]) == set(d["prereg"]["pattern_keys"])
                 and {o["results"]["outcome"], res["outcome"]} == {"win", "loss"} and (strong[o["id"]] or blocked[o["id"]])
                 and (not top or said(o, better[o["id"]]) != top) and (not low or said(o, worse[o["id"]]) != low)]
        shaky = arms[i][better[i]].get("guardrail_watch") or arms[i][better[i]].get("guardrails_not_measured")
        if blocked[i]:
            out[i] = ("hurt", "Don't use ")
        elif res["outcome"] == "inconclusive":
            out[i] = ("unclear", "No answer yet")
        elif unsafe[i] or (strong[i] and (top == low or not top or not low or reverse or split or (win and lost_to))):
            out[i] = ("ask", label(d, better[i]) + " did better than " + label(d, worse[i]))
        elif not strong[i]:
            out[i] = ("hint", label(d, better[i]) + " looked better than " + label(d, worse[i]))
        elif win:
            out[i] = ("worked", f"Use {label(d, better[i])}, not {label(d, worse[i])}.")
        else:
            stay = "." if lost_to or shaky else f"; stay with {label(d, better[i])}."
            out[i] = ("failed", f"Don't use {label(d, worse[i])}{stay}")
    return out


def label(row: dict[str, Any], arm: str) -> str:
    text = next(a.get("description", "") for a in row["prereg"]["arms"] if a["id"] == arm)
    return f'"{" ".join(text.split())}" (version {arm})' if text.strip() else f"version {arm} of {row['id']}"


def lines(page: str, start: str, end: str) -> list[tuple[str, str, str]]:
    """(test id, advice, the rest of the line) for each linked line of the short version, as a reader sees it."""
    part = page.split(start, 1)[1].split(end, 1)[0]
    found = re.findall(r'<li><a href="#(.*?)">(.*?)</a>(.*?)</li>', part, re.S)
    return [(html.unescape(i), html.unescape(a), html.unescape(rest)) for i, a, rest in found]


def check(rows: list[dict[str, Any]], valid: bool) -> str:
    try:
        found, rest = sp.lessons(rows, TODAY, CONFIG)
        page = sp.to_html("Co <zz>", found, rest, TODAY.isoformat())
        page.encode("utf-8")
    except (report.ReportError, UnicodeEncodeError):
        # Text that can't be saved is refused when the page is written (test_sales_playbook.py).
        assert not valid, "a good company was refused"
        return "refused"
    assert {t.lower() for t in TAG.findall(page)} <= KNOWN, "text became markup"
    for tag in ("article", "ul", "li", "dl", "h3", "p"):
        assert page.count(f"<{tag}>") + page.count(f"<{tag} ") == page.count(f"</{tag}>"), f"unbalanced {tag}"
    if valid:
        check_page(page, rows)
        again = list(reversed(rows))
        assert sp.to_html("Co <zz>", *sp.lessons(again, TODAY, CONFIG), TODAY.isoformat()) == page, "order changed the page"
    return "page"


def check_page(page: str, rows: list[dict[str, Any]]) -> None:
    """Everything here is read from the finished page, the way a new hire reads it."""
    want = expected(rows)
    by_id = {r["id"]: r for r in rows}
    # Every test is in the section it belongs in, with the right advice and strength.
    shown = {}
    for block in page.split("<h2>")[2:]:
        for i, advice, sure in re.findall(r'<article id="(.*?)"><h3>(.*?)</h3><p><strong>(.*?)\.</strong>', block, re.S):
            shown[i] = (block.split("</h2>")[0], html.unescape(advice), sure)
    assert shown.keys() == want.keys(), "a finished test is missing"
    for i, (kind, start) in want.items():
        title, advice, sure = shown[i]
        level = by_id[i]["results"]["confidence"]
        assert title == html.escape(TITLES[kind]), f"{kind} test in the wrong section"
        assert advice.startswith(start), f"{kind} says the wrong thing"
        strength = {"high": "Strong", "medium": "Good"}.get(level, "Strong") if kind in ("worked", "failed") else {
            "hurt": "Clearly over", "ask": "Not settled", "unclear": "No answer",
            "hint": "Too little" if level == "insufficient" else "Weak"}[kind]
        assert sure.startswith(strength), "wrong strength"
    do, dont = lines(page, "<h3>Do</h3>", "<h3>Don't</h3>"), lines(page, "<h3>Don't</h3>", "<h2>")
    # Do holds what worked and nothing else; Don't holds every version over a limit first, then what failed.
    assert [i for i, *_ in do] == newest(by_id, [i for i in want if want[i][0] == "worked"])[: TOP]
    over = {i: {a for a, v in by_id[i]["results"]["per_arm"].items() if v["guardrail_breaches"]} for i in want}
    risky = newest(by_id, [i for i in want if over[i]])
    failed = newest(by_id, [i for i in want if want[i][0] == "failed"])[: TOP]
    assert [i for i, *_ in dont] == risky + failed, "Don't is wrong"
    for i, text, rest in dont[: len(risky)]:
        assert all(f"Don't use {label(by_id[i], a)}" in text for a in over[i]) and "over a safety limit" in rest
        assert text.count("(limit ") == sum(len(by_id[i]["results"]["per_arm"][a]["guardrail_breaches"]) for a in over[i])
    for i, text, rest in do + dont[len(risky):]:
        assert text == want[i][1] and ("Strong evidence" in rest) == (by_id[i]["results"]["confidence"] == "high")
    for i, _, rest in do + dont:
        assert by_id[i]["channel"].capitalize() in rest and by_id[i]["ended"] in rest
        assert ("Old: check first." in rest) == (by_id[i]["ended"] < (TODAY - timedelta(days=90)).isoformat())
    # The two lists never disagree about the same message on contacts that could be the same.
    banned = [(by_id[i], said(by_id[i], a)) for i in risky for a in over[i]]
    banned += [(by_id[i], said(by_id[i], by_id[i]["results"]["lift"]["arm"])) for i in failed]
    for i, *_ in do:
        used = said(by_id[i], by_id[i]["results"]["lift"]["arm"])
        assert used and not any(used == text and o["channel"] == by_id[i]["channel"]
                                and segments_overlap(o["prereg"]["segment"], by_id[i]["prereg"]["segment"])
                                for o, text in banned), "Do and Don't disagree"
    settled = sum(k in ("worked", "failed") or bool(over[i]) for i, (k, _) in want.items())
    assert f"{settled} gave an answer" in page or not want
    others = [r for r in rows if r["kind"] == "decision" and r["id"] not in want]
    assert page.count("We&#x27;re testing whether") + page.count("We're testing whether") == sum(
        r["status"] == "running" for r in others), "a running test reads as fact"


def newest(by_id: dict[str, Any], ids: list[str]) -> list[str]:
    return sorted(ids, key=lambda i: (by_id[i]["ended"], i), reverse=True)


def hunt(runs: int, seed: int, size: int) -> Counter[str]:
    rng = random.Random(seed)
    results = pool(seed, size)
    tally: Counter[str] = Counter()
    seen: set[str] = set()
    while tally["runs"] < runs:
        rows = company(rng, results)
        broken = bool(rows) and rng.random() < 0.2
        if broken:
            break_one(rng, rows)
        mark = sha256_obj([broken, repr(rows)])[:16]
        if mark in seen:  # a copy never counts as a run
            continue
        seen.add(mark)
        tally["runs"] += 1
        try:
            tally[("broken: " if broken else "valid: ") + check(rows, not broken)] += 1
        except Exception as exc:
            tally[f"CRACK {type(exc).__name__}: {str(exc)[:90]}"] += 1
    return tally


def test_made_up_companies_keep_every_rule() -> None:
    tally = hunt(600, 1, 25)
    assert not [k for k in tally if k.startswith("CRACK")], tally
    assert tally["runs"] == 600 and tally["valid: page"] > 400 and tally["broken: refused"] > 5


FAULTS: dict[str, tuple[str, Any]] = {
    "Do and Don't swapped": ("to_html", lambda real: lambda *a: real(*a).replace("<h3>Do</h3>", "<h3>X</h3>").replace(
        "<h3>Don't</h3>", "<h3>Do</h3>").replace("<h3>X</h3>", "<h3>Don't</h3>")),
    "weak shown as strong": ("SURE", lambda real: {**real, "low": real["high"]}),
    "good shown as strong": ("SURE", lambda real: {**real, "medium": real["high"]}),
    "safety warnings dropped": ("_stop", lambda real: lambda *a: ""),
    "safety rates dropped": ("_stop", lambda real: lambda *a: re.sub(r"\(limit .*?\)", "", real(*a))),
    "other tests' safety ignored": ("_unsafe", lambda real: lambda *a: []),
    "later losses ignored": ("_beaten", lambda real: lambda *a: []),
    "conflicts ignored": ("_other_way", lambda real: lambda *a: []),
    "contacts ignored": ("_related", lambda real: lambda a, b: a.entry["channel"] == b.entry["channel"]),
    "short list cut to one": ("TOP", lambda real: 1),
    "text not escaped": ("html", lambda real: type("raw", (), {"escape": staticmethod(str)})),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_planted_faults_are_caught(fault: str, monkeypatch: pytest.MonkeyPatch) -> None:
    name, change = FAULTS[fault]
    monkeypatch.setattr(sp, name, change(getattr(sp, name)))
    assert any(k.startswith("CRACK Assert") for k in hunt(400, 2, 25)), f"nothing noticed: {fault}"


if __name__ == "__main__":
    for name, count in sorted(hunt(int(sys.argv[1]), int(sys.argv[2]), 400).items()):
        print(f"{count:>8}  {name}")
