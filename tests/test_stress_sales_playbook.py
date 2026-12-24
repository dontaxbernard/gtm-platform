"""Stress test for `gtm sales-playbook`: made-up companies thrown at it, each checked against rules written
separately from the code.

One run is one made-up company: up to 8 tests in any state, with results the stats engine computed on random counts
(safety breaches, missing counts, a third version), random ages, ideas, contacts, winners, anti-patterns and hostile
text. One run in five also has a random value broken: the page is then refused plainly or still keeps every rule.
CI does a small number. For a long hunt, one process per seed (each prints its count of distinct companies):

    PYTHONPATH=.:hooks:tests python tests/test_stress_sales_playbook.py RUNS SEED
"""

from __future__ import annotations

import copy
import random
import re
import sys
from collections import Counter
from datetime import date, timedelta
from typing import Any

from gtm.core.util import segments_overlap, sha256_obj
from gtm.digest import report
from gtm.digest import sales_playbook as sp
from gtm.experiments import stats

TODAY = date(2026, 12, 23)
METRIC = {"email": "positive_reply_rate", "linkedin": "linkedin_positive_reply_rate", "phone": "phone_meeting_rate"}
TEXT = ("Short intro", "<zz>bold</zz>", '"><zz onload=x>', "&lt;zz&gt;", "line one\nline two", "\u202eevil", "名前 🎯", "",
        "x" * 400, "</article></body><zz>", "=cmd()", "{braces} %s %d")
JUNK = (None, True, -1, 0, 3.7, float("nan"), float("inf"), "", "junk", [], ["x"], {}, {"x": 1}, "2026-13-45", "\ud800")
KEYS = ("angle.pain", "angle.peer", "cta.ask")
TAG = re.compile(r"</?(\w+)")
KNOWN = {"html", "head", "meta", "title", "style", "body", "h1", "h2", "h3", "p", "strong", "ul", "li", "a", "article",
         "dl", "dt", "dd"}


def pool(rng: random.Random, size: int) -> list[tuple[str, list[dict[str, Any]], dict[str, Any]]]:
    """(channel, arms, results) from the real stats engine."""
    out = []
    while len(out) < size:
        channel = rng.choice(("email", "email", "linkedin", "phone"))
        metric = stats.METRICS[METRIC[channel]]
        ids = ["A", "B", "C"][: rng.choice((2, 2, 3))]
        rng.shuffle(ids)
        control = rng.choice(ids)
        arms, counts = [], {}
        for i in ids:
            n = rng.choice((40, 120, 320, 600, 1200, 3000))
            arms.append({"id": i, "role": "control" if i == control else "treatment"})
            c = {metric.denominator: n, metric.numerator: min(n, int(n * rng.choice((0, .005, .01, .02, .05, .1)))),
                 "contacted": n + rng.choice((0, 0, 0, n // 5))}
            c["bounces"] = c["contacted"] - n
            for k in ("spam_complaints", "unsubscribes"):
                if rng.random() < 0.9:
                    c[k] = rng.choice((0, 0, 0, 0, 1, 3, n // 20))
            counts[i] = c
        out.append((channel, arms, stats.analyze(counts, arms, metric.name, provenance=rng.choice(("api", "manual")))))
    return out


def company(rng: random.Random, results: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i in range(rng.randrange(9)):
        channel, arms, res = rng.choice(results)
        status = rng.choice(("concluded",) * 5 + ("running", "planned", "abandoned"))
        did = f"dec-{i}-{rng.randrange(10**6)}"
        segment = rng.choice(({}, {"vertical": "fintech"}, {"vertical": ["retail", "Fintech"]}, {"persona": rng.choice(TEXT)}))
        rows.append({
            "kind": "decision", "id": did, "path": f"decisions/{i}.md", "type": "ab_test", "channel": channel,
            "status": status, "ended": (TODAY - timedelta(days=rng.choice((0, 5, 89, 90, 91, rng.randrange(900))))).isoformat(),
            "provenance": rng.choice(("api", "manual")), "abandon_reason": rng.choice(TEXT),
            "prereg": {"hypothesis": rng.choice(TEXT), "primary_metric": METRIC[channel], "segment": segment,
                       "pattern_keys": rng.sample(KEYS, rng.choice((0, 1, 1, 2))),
                       "arms": [{**a, "description": rng.choice(TEXT)} for a in arms]},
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


def expected(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Test id -> the section it belongs in, worked out from the rules, not from the code."""
    done = [r for r in rows if r["kind"] == "decision" and r["status"] == "concluded"]
    retired = {r["decision_ref"] for r in rows if r["kind"] == "winner" and r["status"] == "retired"}
    out = {}
    for d in done:
        r, p = d["results"], d["prereg"]
        breached = {a for a, x in r["per_arm"].items() if x["guardrail_breaches"]}
        control = next(a["id"] for a in p["arms"] if a["role"] == "control")
        clash = any(
            {o["results"]["outcome"], r["outcome"]} == {"win", "loss"} and o["channel"] == d["channel"]
            and p["pattern_keys"] and sorted(o["prereg"]["pattern_keys"]) == sorted(p["pattern_keys"])
            and segments_overlap(o["prereg"]["segment"], p["segment"])
            and "insufficient" not in (o["results"]["confidence"], r["confidence"])
            for o in done
        )
        if breached >= set(r["per_arm"]) - {control} or (control in breached and r["outcome"] != "win"):
            out[d["id"]] = "hurt"
        elif r["outcome"] == "inconclusive":
            out[d["id"]] = "unclear"
        elif clash:
            out[d["id"]] = "mixed"
        elif r["confidence"] in ("low", "insufficient") or d["id"] in retired:
            out[d["id"]] = "hint"
        else:
            out[d["id"]] = {"win": "worked", "loss": "failed"}[r["outcome"]]
    return out


def check(rows: list[dict[str, Any]], valid: bool) -> str:
    try:
        found, rest = sp.lessons(rows, TODAY, 90)
        page = sp.to_html("Co <zz>", found, rest, TODAY.isoformat())
        page.encode("utf-8")
    except (report.ReportError, UnicodeEncodeError):
        # Text that can't be saved is refused when the page is written (test_sales_playbook.py).
        assert not valid, "a good company was refused"
        return "refused"
    assert {t.lower() for t in TAG.findall(page)} <= KNOWN, "text became markup"
    for tag in ("article", "ul", "li", "dl", "h3", "p"):
        assert page.count(f"<{tag}>") + page.count(f"<{tag} ") == page.count(f"</{tag}>"), f"unbalanced {tag}"
    for x in found:  # advice never points at a version over a safety limit, however the rest was broken
        if x.kind == "worked":
            assert x.sure in ("Strong evidence", "Good evidence")
    ends = [x.row["ended"] for x in found]
    assert ends == sorted(ends, reverse=True)
    if valid:
        want = expected(rows)
        assert {x.row["id"]: x.kind for x in found} == want
        by_id = {r["id"]: r for r in rows}
        for x in found:
            r = by_id[x.row["id"]]
            over = {a for a, v in r["results"]["per_arm"].items() if v["guardrail_breaches"]}
            named = re.match(r"(?:Use|Stay with) .*?version (\w)", x.advice, re.S)
            assert (named is not None) == (x.kind in ("worked", "failed"))
            assert named is None or named.group(1) not in over, "advised a version over a safety limit"
            assert x.old == (r["ended"] < (TODAY - timedelta(days=90)).isoformat())
        assert f"{sum(k in ('worked', 'failed', 'hurt') for k in want.values())} gave an answer" in page or not want
        assert len(rest) == sum(r["kind"] == "decision" for r in rows) - len(want)
        again = list(reversed(rows))
        assert sp.to_html("Co <zz>", *sp.lessons(again, TODAY, 90), TODAY.isoformat()) == page, "order changed the page"
    return "page"


def hunt(runs: int, seed: int, size: int) -> Counter[str]:
    rng = random.Random(seed)
    results = pool(rng, size)
    tally: Counter[str] = Counter()
    seen: set[str] = set()
    while tally["runs"] < runs:
        rows = company(rng, results)
        broken = bool(rows) and rng.random() < 0.2
        if broken:
            break_one(rng, rows)
        mark = sha256_obj([broken, repr(rows)])[:16]
        if mark in seen:  # the empty company, mostly: a copy never counts as a run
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


if __name__ == "__main__":
    for name, count in sorted(hunt(int(sys.argv[1]), int(sys.argv[2]), 400).items()):
        print(f"{count:>8}  {name}")
