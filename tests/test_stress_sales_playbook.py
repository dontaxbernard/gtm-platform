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
import dataclasses
import functools
import html
import random
import re
import sys
import types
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


@functools.cache
def odds(a: tuple[int, int], b: tuple[int, int]) -> float:
    """The chance that the first version's true rate is the higher one."""
    return round(stats.p_beat_exact(b[0], b[1], a[0], a[1]), 4)


def said(row: dict[str, Any], arm: str) -> str:
    return " ".join(next(a.get("description", "") for a in row["prereg"]["arms"] if a["id"] == arm).split()).casefold()


def expected(rows: list[dict[str, Any]]) -> dict[str, tuple[str, str, str]]:
    """Test id -> (section, start of its advice, strength), worked out from the raw counts and the rules on the page."""
    done = [r for r in rows if r["kind"] == "decision" and r["status"] == "concluded"]
    retired = {r["decision_ref"] for r in rows if r["kind"] == "winner" and r["status"] == "retired"}
    need = CONFIG["thresholds"]

    def near(x: dict[str, Any]) -> list[dict[str, Any]]:
        return [y for y in done if x["channel"] == y["channel"]
                and segments_overlap(x["prereg"]["segment"], y["prereg"]["segment"])]

    def outdone(d: dict[str, Any], top: str, rival: str) -> bool:
        """Does a rival that is safe for the contacts it won with beat this message, in one test or in all together?"""
        return any(any(verdict(o, top, rival, among)[3] for among in ([o], near(o))) and not risky(o, rival)
                   for o in near(d) if o is d or (tally(o, top)[1] and tally(o, rival)[1]))

    def tally(d: dict[str, Any], text: str) -> tuple[int, int]:
        m = stats.METRICS[d["prereg"]["primary_metric"]]
        mine = [v for a, v in d["results"]["per_arm"].items() if said(d, a) == text]
        return sum(v[m.numerator] for v in mine), sum(v[m.denominator] for v in mine)

    def clearly(a: tuple[int, int], b: tuple[int, int], extra: int, tier: str = "medium") -> bool:
        return (a[1] >= need[tier]["min_delivered_per_arm"] <= b[1] and a[0] >= need["min_positive_events_per_arm"]
                and odds(a, b) + 1e-9 >= 1 - (1 - need[tier]["p_beat"]) / extra)

    def verdict(d: dict[str, Any], a: str, b: str, among: list[dict[str, Any]]) -> tuple[bool, bool, bool, bool]:
        """Over the tests that held both messages: (a wins, strongly, b wins in any one test, b wins in all together)."""
        both = [(tally(o, a), tally(o, b), len(o["prereg"]["arms"]) - 1) for o in among if tally(o, a)[1] and tally(o, b)[1]]
        if not both:
            return False, False, False, False
        x, y = [tuple(map(sum, zip(*(t[i] for t in both), strict=True))) for i in (0, 1)]
        extra = max(t[2] for t in both)
        lost = any(clearly(t[1], t[0], t[2]) for t in both)
        return clearly(x, y, extra) and not lost, clearly(x, y, extra, "high"), lost, clearly(y, x, extra)

    pick, drop, stopped, clear = {}, {}, {}, {}
    for d in done:
        i, res = d["id"], d["results"]
        base = next(a["id"] for a in d["prereg"]["arms"] if a["role"] == "control")
        pair = [res["lift"]["arm"], base]
        pick[i], drop[i] = reversed(pair) if res["outcome"] == "loss" else pair
        bad = {a for a, v in res["per_arm"].items() if v["guardrail_breaches"]}
        stopped[i] = bad >= set(res["per_arm"]) - {base} or (base in bad and res["outcome"] != "win")
        v = res["per_arm"][pick[i]]
        m = stats.METRICS[d["prereg"]["primary_metric"]]
        ran = [(res["per_arm"][a][m.numerator], res["per_arm"][a][m.denominator]) for a in (pick[i], drop[i])]
        held_back = (res["outcome"] == "win" and shaky(v) and res["confidence"] == "low"
                     and (d["provenance"] == "api" or d.get("verified_by")))
        clear[i] = not stopped[i] and res["outcome"] != "inconclusive" and (
            res["confidence"] in ("medium", "high") or bool(held_back and clearly(*ran, len(res["per_arm"]) - 1)))

    def risky(d: dict[str, Any], text: str) -> bool:
        return bool(text) and any(said(o, a) == text for o in near(d) for a, v in o["results"]["per_arm"].items()
                                  if v["guardrail_breaches"])

    out = {}
    for d in done:
        i, res = d["id"], d["results"]
        win, top, low = res["outcome"] == "win", said(d, pick[i]), said(d, drop[i])
        words = {said(o, a) for o in near(d) for a in o["results"]["per_arm"]} - {"", top, low}
        named = bool(top and low and top != low)
        wins, strongly = verdict(d, top, low, near(d))[:2] if named else (False, False)
        # Another test's own advice, with the tests near it counted in, may turn this message down.
        wins = wins and not any(verdict(o, top, low, near(o))[3] for o in near(d) if tally(o, top)[1] and tally(o, low)[1])
        beaten = named and any(outdone(d, top, w) for w in words)
        dropped = any(said(o, pick[o["id"]]) == top and o["id"] in retired and o is not d for o in near(d))
        idea = sorted(d["prereg"]["pattern_keys"])
        split = idea and any(
            sorted(o["prereg"]["pattern_keys"]) == idea and {o["results"]["outcome"], res["outcome"]} == {"win", "loss"}
            and (clear[o["id"]] or stopped[o["id"]]) and (not top or said(o, pick[o["id"]]) != top)
            and (not low or said(o, drop[o["id"]]) != low) for o in near(d))
        doubt = beaten or dropped or shaky(res["per_arm"][pick[i]])
        better = f"{label(d, pick[i])} did better than {label(d, drop[i])}"
        if stopped[i]:
            out[i] = ("hurt", "Don't use ", "Clearly over")
        elif res["outcome"] == "inconclusive":
            out[i] = ("unclear", "No answer yet", "No answer")
        elif risky(d, top) or (clear[i] and (not wins or split or i in retired or (win and doubt))):
            out[i] = ("ask", better, "Not settled")
        elif not clear[i]:
            out[i] = ("hint", better.replace("did better", "looked better"),
                      "Too little" if res["confidence"] == "insufficient" else "Weak")
        else:
            strength = "Strong" if strongly and res["confidence"] == "high" else "Good"
            stay = "" if doubt else f"; stay with {label(d, pick[i])}"
            out[i] = (("worked", f"Use {label(d, pick[i])}, not {label(d, drop[i])}.", strength) if win else
                      ("failed", f"Don't use {label(d, drop[i])}{stay}.", strength))
    return out


def shaky(arm: dict[str, Any]) -> bool:
    return bool(arm.get("guardrail_watch") or arm.get("guardrails_not_measured"))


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
    for i, (kind, start, strength) in want.items():
        title, advice, sure = shown[i]
        assert title == html.escape(TITLES[kind]), f"{kind} test in the wrong section"
        assert advice.startswith(start), f"{kind} says the wrong thing"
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
        assert text == want[i][1] and f"{want[i][2]} evidence" in rest
    for i, _, rest in do + dont:
        assert by_id[i]["channel"].capitalize() in rest and by_id[i]["ended"] in rest
        assert ("Old: check first." in rest) == (by_id[i]["ended"] < (TODAY - timedelta(days=90)).isoformat())
    # The numbers on each card are the ones recorded, and the chance is never higher than what those numbers give.
    for i, (kind, *_) in want.items():
        card = html.unescape(page.split(f'<article id="{i}">', 1)[1].split("</article>", 1)[0])
        d, m = by_id[i], stats.METRICS[by_id[i]["prereg"]["primary_metric"]]
        for a, v in d["results"]["per_arm"].items():
            unit = "" if m.denominator == "delivered" else f" {m.denominator.replace('_', ' ')}"
            assert f"{a}: {v[m.numerator]:,} {m.numerator.replace('_', ' ')} of {v[m.denominator]:,}{unit}" in card, "wrong numbers"
        if kind in ("worked", "failed"):
            lift = d["results"]["lift"]["arm"]
            ctrl = next(a["id"] for a in d["prereg"]["arms"] if a["role"] == "control")
            up, down = (lift, ctrl) if kind == "worked" else (ctrl, lift)
            own = odds(*((d["results"]["per_arm"][a][m.numerator], d["results"]["per_arm"][a][m.denominator]) for a in (up, down)))
            told = float(re.search(r"right</dt><dd>>?([\d.]+)% chance", card).group(1))  # type: ignore[union-attr]
            assert 85 < told <= own * 100 + 0.06, "claims more than the numbers"
    # The two lists never disagree about the same message on contacts that could be the same.
    banned = [(by_id[i], said(by_id[i], a)) for i in risky for a in over[i]]
    banned += [(by_id[i], said(by_id[i], by_id[i]["results"]["lift"]["arm"])) for i in failed]
    favored = [(i, said(by_id[i], by_id[i]["results"]["lift"]["arm"])) for i, *_ in do]
    for i in (i for i, text, _ in dont[len(risky):] if "stay with" in text):
        control = next(a["id"] for a in by_id[i]["prereg"]["arms"] if a["role"] == "control")
        favored.append((i, said(by_id[i], control)))
    for i, used in favored:
        assert used and not any(used == text and o["channel"] == by_id[i]["channel"]
                                and segments_overlap(o["prereg"]["segment"], by_id[i]["prereg"]["segment"])
                                for o, text in banned), "Do and Don't disagree"
    settled = sum(k in ("worked", "failed") or bool(over[i]) for i, (k, *_) in want.items())
    assert f"{settled} gave an answer" in page or not want
    others = [r for r in rows if r["kind"] == "decision" and r["id"] not in want]
    assert page.count("We're testing whether") == sum(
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
    "better versions ignored": ("_rivals", lambda real: lambda *a: []),
    "conflicts ignored": ("_other_way", lambda real: lambda *a: ([], [])),
    "retests ignored": ("_pair", lambda real: lambda a, b, test, near, bars: real(a, b, test, [test], bars)),
    "small samples count": ("_beats", lambda real: lambda a, b, k, bars, tier="medium": sp._chance(a, b) >= bars[tier]["p_beat"]),
    "retired messages back": ("_read", lambda real: lambda e, r, retired, bars: real(e, r, False, bars)),
    "safety not known, not said": ("_read", lambda real: lambda *a: dataclasses.replace(
        real(*a), unproven=dict.fromkeys(real(*a).unproven, ""))),
    "wrong numbers": ("report", lambda real: types.SimpleNamespace(**{**vars(real), "row": lambda *a, **k: {
        **real.row(*a, **k), "counts": "A: 1 of 2"}})),
    "chance overstated": ("_chance", lambda real: lambda a, b: max(real(a, b), 0.9999)),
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
