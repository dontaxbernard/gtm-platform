"""`gtm sales-playbook`: a short guide to what a company's own tests taught it, for a new sales leader or rep.

It reads one company's recorded tests, winners and anti-patterns and settles what they add up to: what to do, what
not to do, and what isn't settled. Advice looks across every test on the same channel and contacts, not one test at
a time: a version another test found unsafe, or that lost to a better one, is never recommended. Only a medium or
high confidence result is advice, and a company with little to say gets a short page that says so. The shared brain's
lessons, which come from other companies, are never shown. A workspace whose records fail `gtm validate`'s checks of
its files (a result changed by hand, another company's name, contact details) gets no playbook. It changes nothing.
"""

from __future__ import annotations

import argparse
import functools
import html
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from gtm.brain.maintenance import MaintenanceError, export_rows
from gtm.core.config import config_path, load_config
from gtm.core.schema import validate as schema_validate
from gtm.core.util import parse_date, read_json, segments_overlap, utcnow
from gtm.digest import report
from gtm.digest.report import ReportError
from gtm.experiments import stats
from gtm.safety import anonymize
from gtm.safety.validation import validate_repo

TOP = 5  # "failed" lines in the short version; safety warnings are never cut
SURE = {
    "high": "Strong evidence",
    "medium": "Good evidence",
    "low": "Weak evidence: a hint, not a rule",
    "insufficient": "Too little data to say",
}
SECTIONS = (
    ("worked", "What worked: keep doing this", "The new version clearly did better."),
    ("failed", "What didn't work: don't repeat it", "The new version clearly did worse."),
    ("hurt", "What went over a safety limit: don't use it",
     "Too many bounces, spam complaints or requests to stop. That can damage every later message, so it counts as a "
     "loss whatever the replies were."),
    ("ask", "Not settled: don't act on these alone",
     "A test favored one version, but something else stands in its way. Each one says what."),
    ("hint", "Hints: test again before relying on these",
     "These leaned one way, but the evidence isn't strong enough to act on."),
    ("unclear", "No clear answer",
     "The test ended without telling the versions apart. That doesn't prove they are equally good."),
)  # fmt: skip
AUDIENCE = {"persona": "job role", "vertical": "industry", "geo": "place"}  # plainer words for segment names
LIMITS = {"bounce_rate": "bounces", "spam_complaint_rate": "spam complaints", "unsubscribe_rate": "requests to stop"}


@dataclass(frozen=True)
class Lesson:
    kind: str  # a key of SECTIONS
    advice: str
    avoid: str  # versions this test found over a safety limit, whatever its kind; "" for none
    row: Mapping[str, str]
    sure: str
    scope: str
    facts: tuple[tuple[str, str], ...]
    old: bool


@dataclass(frozen=True)
class _Test:
    """One finished test, read once so tests can be compared with each other."""

    entry: Mapping[str, Any]
    row: Mapping[str, str]
    names: Mapping[str, str]  # arm id -> how the page names it
    said: Mapping[str, str]  # arm id -> its description, to find the same message in another test; "" if none
    keep: str  # the arm that did better
    other: str
    counts: Mapping[str, tuple[int, int]]  # arm id -> (replies, or whatever the metric counts; out of how many)
    over: Mapping[str, Sequence[str]]  # arm id -> safety limits it clearly went over
    unproven: Mapping[str, str]  # arm id -> what isn't known about its safety; "" if all is measured and fine
    hurt: bool
    clear: bool  # medium or high confidence on replies, whatever is known about safety
    retired: bool

    @property
    def named(self) -> bool:
        return bool(self.said[self.keep] and self.said[self.other]) and self.said[self.keep] != self.said[self.other]


def _read(entry: Mapping[str, Any], row: Mapping[str, str], retired: bool, bars: Mapping[str, Any]) -> _Test:
    results, prereg = entry["results"], entry["prereg"]
    where = str(entry.get("path"))
    outcome, confidence = results.get("outcome"), results.get("confidence")
    if outcome not in stats.OUTCOMES or confidence not in SURE:
        raise ReportError(f"{where}: a finished test needs an outcome and a confidence")
    arms = {str(a["id"]): a for a in prereg["arms"]}
    control = next((i for i, a in arms.items() if a["role"] == "control"), "")
    judged = str((results.get("lift") or {}).get("arm"))
    if not control or judged not in arms or judged == control or set(arms) != set(results["per_arm"]):
        raise ReportError(f"{where}: the versions compared are not in the test's plan")
    said = {i: " ".join(str(a.get("description") or "").casefold().split()) for i, a in arms.items()}
    names = {
        i: f'"{" ".join(str(a["description"]).split())}" (version {i})' if said[i] else f"version {i} of {row['id']}"
        for i, a in arms.items()
    }
    per_arm, metric = results["per_arm"], stats.METRICS[prereg["primary_metric"]]
    counts = {i: (int(per_arm[i][metric.numerator]), int(per_arm[i][metric.denominator])) for i in arms}
    over = {i: per_arm[i]["guardrail_breaches"] for i in arms if per_arm[i].get("guardrail_breaches")}
    unproven = {}
    for i in arms:
        watch, missing = (", ".join(LIMITS[x] for x in per_arm[i].get(k) or [])
                          for k in ("guardrail_watch", "guardrails_not_measured"))  # fmt: skip
        unproven[i] = " and ".join(([f"{watch} looked high"] if watch else []) + (
            [f"{missing} weren't measured"] if missing else []))  # fmt: skip
    keep, other = (control, judged) if outcome == "loss" else (judged, control)
    # A loss sends people back to the original, so an original over a limit leaves nothing to recommend.
    hurt = keep in over or all(i in over for i in arms if i != control) or (outcome == "inconclusive" and other in over)
    # The engine calls a win weak when its safety isn't known. What it says about replies still counts here: it can't
    # be advice, but it can contradict advice.
    checked = entry.get("provenance") == "api" or bool(entry.get("verified_by"))
    capped = outcome == "win" and bool(unproven[keep]) and confidence == "low" and checked
    clear = outcome != "inconclusive" and not hurt and (
        stats.confidence_at_least(str(confidence), "medium")
        or (capped and _beats(counts[keep], counts[other], len(arms) - 1, bars)))  # fmt: skip
    return _Test(entry, row, names, said, keep, other, counts, over, unproven, hurt, clear, retired)


@functools.lru_cache(maxsize=4096)
def _chance(a: tuple[int, int], b: tuple[int, int]) -> float:
    """The chance that `a` truly has the higher rate, as the engine computes and rounds it."""
    return round(stats.p_beat_exact(*b, *a), stats.ROUND)


def _beats(
    a: tuple[int, int], b: tuple[int, int], treatments: int, bars: Mapping[str, Any], tier: str = "medium"
) -> bool:
    """`a` clearly beats `b`: the engine's bar for `tier`, enough contacts on both sides and enough replies for `a`."""
    return (
        min(a[1], b[1]) >= bars[tier]["min_delivered_per_arm"]
        and a[0] >= bars["min_positive_events_per_arm"]
        and _chance(a, b) >= stats.adjusted_bar(float(bars[tier]["p_beat"]), treatments) - 1e-9
    )


def _related(a: _Test, b: _Test) -> bool:
    """Same channel, on contacts that could be the same."""
    return a.entry.get("channel") == b.entry.get("channel") and segments_overlap(
        a.entry["prereg"].get("segment"), b.entry["prereg"].get("segment")
    )


def _unsafe(text: str, near: Sequence[_Test]) -> list[str]:
    """The tests in which this message went over a safety limit."""
    return [t.row["id"] for t in near if text and any(t.said[i] == text for i in t.over)]


def _count(test: _Test, text: str) -> tuple[int, int]:
    """This message's counts in one test (0, 0 if it wasn't in it)."""
    found = [test.counts[i] for i in test.counts if test.said[i] == text]
    return sum(c[0] for c in found), sum(c[1] for c in found)


@dataclass(frozen=True)
class _Pair:
    """Everything the tests say about two messages, `a` and `b`: every version of every test, whatever its result."""

    a: tuple[int, int]
    b: tuple[int, int]
    treatments: int
    tests: tuple[str, ...]


def _pair(a: str, b: str, test: _Test, near: Sequence[_Test], bars: Mapping[str, Any]) -> _Pair:
    """shortcut: the same message is found by its description, word for word (case and spacing aside); link tests by id
    if companies turn out to reword a version between tests."""
    both = [t for t in near if _count(t, a)[1] and _count(t, b)[1]]
    # Counts of two different metrics can't be added up.
    metric = test.entry["prereg"]["primary_metric"]
    same = [t for t in both if t.entry["prereg"]["primary_metric"] == metric]
    sums = [(sum(_count(t, x)[0] for t in same), sum(_count(t, x)[1] for t in same)) for x in (a, b)]
    treatments = max((len(t.names) - 1 for t in same), default=1)
    return _Pair(sums[0], sums[1], treatments, tuple(t.row["id"] for t in same))


def _lost(keep: str, rival: str, test: _Test, done: Sequence[_Test], bars: Mapping[str, Any], safe: bool) -> set[str]:
    """The tests, on any measure, that say `rival` clearly beats `keep`: one alone, or one with every test related to
    it. So a page can't favor a message here that another test's own advice turns down. `safe`: skip a rival that went
    over a limit on that test's contacts (a limit broken on other contacts doesn't undo what it won there)."""
    ids: set[str] = set()
    holds = [t for t in done if _related(test, t) and t is not test and _count(t, keep)[1] and _count(t, rival)[1]]
    for t in (test, *holds):
        near = [o for o in done if _related(t, o)]
        pair = _pair(keep, rival, t, near, bars)
        if safe and _unsafe(rival, near):
            continue
        if _beats(_count(t, rival), _count(t, keep), len(t.names) - 1, bars):
            ids.add(t.row["id"])
        elif _beats(pair.b, pair.a, pair.treatments, bars):
            ids |= set(pair.tests)
    return ids


def _rivals(test: _Test, done: Sequence[_Test], bars: Mapping[str, Any]) -> list[str]:
    """The tests in which a third message, itself within the safety limits, clearly beats the one this test favors."""
    keep = test.said[test.keep]
    others = {x for t in done if _related(test, t) and keep in t.said.values() for x in t.said.values()}
    rivals = others - {"", keep, test.said[test.other]}
    return sorted({i for r in rivals for i in _lost(keep, r, test, done, bars, safe=True)})


def _other_way(test: _Test, near: Sequence[_Test]) -> tuple[list[str], list[str]]:
    """Tests of the same idea (pattern keys, as the Friday review groups them) that got the opposite result, and those
    that went over a safety limit, unless both favor, or both turn down, the same message."""
    keys = set(test.entry["prereg"].get("pattern_keys") or [])
    way = test.entry["results"]["outcome"]
    found = [
        t for t in near
        if (t.clear or t.hurt) and {way, t.entry["results"]["outcome"]} == {"win", "loss"}
        and keys and keys == set(t.entry["prereg"].get("pattern_keys") or [])
        and not (test.said[test.keep] and test.said[test.keep] == t.said[t.keep])
        and not (test.said[test.other] and test.said[test.other] == t.said[t.other])
    ]  # fmt: skip
    return [t.row["id"] for t in found if not t.hurt], [t.row["id"] for t in found if t.hurt]


def _segment(segment: Mapping[str, Any]) -> str:
    return "; ".join(
        f"{AUDIENCE.get(key, key.replace('_', ' '))}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
        for key, v in segment.items() if v
    )  # fmt: skip


def _stop(test: _Test, limits: Mapping[str, Any]) -> str:
    """One warning for each version over a safety limit, with its rate and the limit."""
    lines = []
    for arm, broke in test.over.items():
        rates = ", ".join(f"{LIMITS[b]} {report._pct(test.entry['results']['per_arm'][arm][b])} "
                          f"(limit {report._pct(limits['max_' + b])})" for b in broke)  # fmt: skip
        # Bounces come from the contact list more often than from the words.
        until = " until the contact list is checked" if list(broke) == ["bounce_rate"] else ""
        lines.append(f"Don't use {test.names[arm]}{until}: {rates}.")
    return " ".join(lines)


def _lesson(
    t: _Test, done: Sequence[_Test], notes: Mapping[str, Mapping[str, Any]], bars: Mapping[str, Any],
    stale_before: date, simulated: bool,
) -> Lesson:  # fmt: skip
    results, row = t.entry["results"], t.row
    outcome, confidence = results["outcome"], str(results["confidence"])
    keep, other = t.names[t.keep], t.names[t.other]
    win, anti = notes.get("winner", {}), notes.get("anti_pattern", {})
    near = [o for o in done if _related(t, o)]
    pair = _pair(t.said[t.keep], t.said[t.other], t, near, bars)
    avoid = _stop(t, bars)
    p = results["p_beat_control"] if outcome == "win" else round(1 - results["p_beat_control"], stats.ROUND)
    blocks, doubt = [], []  # what stops this from being advice; what stops the original from being a place to stay
    if unsafe := _unsafe(t.said[t.keep], near):
        blocks.append(f"{keep} went over a safety limit in {', '.join(unsafe)}")
    if t.clear:
        if t.retired:
            blocks.append("the company stopped using this result")
        if t.unproven[t.keep]:
            doubt.append(f"its {t.unproven[t.keep]}: check them in the sending tool before using it")
        if stopped := [o.row["id"] for o in near if o.retired and o is not t and o.said[o.keep] == t.said[t.keep]]:
            doubt.append(f"the company stopped using it after {', '.join(stopped)}")
        if not t.named:
            blocks.append("nobody wrote down what sets the versions apart: ask who ran it")
        else:
            others = ", ".join(i for i in pair.tests if i != row["id"])
            p = min(p, _chance(pair.a, pair.b))
            if lost := _lost(t.said[t.keep], t.said[t.other], t, done, bars, safe=False) - {row["id"]}:
                blocks.append(f"{', '.join(sorted(lost))} found the reverse")
            elif not _beats(pair.a, pair.b, pair.treatments, bars):
                blocks.append(f"counting every test of these two ({others or 'only this one'}), it isn't clear")
            elif not _beats(pair.a, pair.b, pair.treatments, bars, "high"):
                confidence = "medium"
            if rivals := _rivals(t, done, bars):
                doubt.append(f"a better version beat it in {', '.join(rivals)}")
        reverse, stops = _other_way(t, near)
        if reverse:
            blocks.append(f"a test of the same idea went the other way: {', '.join(reverse)}")
        if stops:
            blocks.append(f"the same idea went over a safety limit in {', '.join(stops)}")
    if outcome == "win":  # the version that won is the advice, so any doubt about it stops the advice
        blocks += doubt
    if t.hurt:
        kind, advice = "hurt", avoid
    elif outcome == "inconclusive":
        kind, advice = "unclear", f"No answer yet between {other} and {keep}."
    elif blocks:
        kind, advice = "ask", f"{keep} did better than {other} here, but {'; and '.join(blocks)}."
    elif not t.clear:
        by_hand = t.entry.get("provenance") != "api" and not t.entry.get("verified_by")
        kind = "hint"
        advice = f"{keep} looked better than {other}. Not proven" + (
            ": the numbers were typed in by hand and nobody has checked them." if by_hand else ".")  # fmt: skip
    elif outcome == "win":
        kind, advice = "worked", f"Use {keep}, not {other}."
    else:
        kind, advice = "failed", f"Don't use {other}{'' if doubt else f'; stay with {keep}'}."
    why = win.get("why_it_won") or {}
    old = parse_date(str(row["ended"])) < stale_before
    # Next to weak evidence, "99% chance" would read as proof: the engine called it weak for another reason.
    chance = f"{report._pct(p)} chance {keep} truly does better on this measure" if kind in ("worked", "failed") else ""
    also = [i for i in pair.tests if i != row["id"]] if t.named else []
    within = [t.names[i] for i in t.names if i not in t.over and not t.unproven[i]]
    source = "Simulated: not a real result" if simulated else row["data"]
    facts = (
        ("Over a safety limit", avoid if kind != "hurt" else ""),
        ("Within the safety limits in this test", ", ".join(within) if t.over else ""),
        ("Don't lean on the original either", "; and ".join(doubt) if kind == "failed" else ""),
        ("Retired", "the company stopped using this result" if t.retired else ""),
        ("Other tests of these two", f"{', '.join(also)}. Their numbers are counted in the advice" if also else ""),
        ("Why we think it worked", str(why.get("mechanism") or "")
         or ("Not written down yet. Ask who ran it." if kind == "worked" else "")),
        ("Where it applies", str(why.get("boundary") or "")),
        ("Stop using it if", str(why.get("falsifier") or "")),
        ("What went wrong", str(anti.get("failure_mode") or "")),
        ("Suspected cause", str(anti.get("suspected_cause") or "")),
        ("What the team wrote to do instead", str(anti.get("do_instead") or "")),
        ("Chance it's right", chance),
        ("More than two versions", f"This compares only {t.names[t.keep]} and {t.names[t.other]}. It doesn't rank the "
         "others: see the numbers" if len(t.names) > 2 else ""),
        ("Measured by", row["metric"]),
        ("The numbers", row["counts"]),
        ("Watch out", row["notes"]),
        ("Old result", f"ended before {stale_before}: check it still holds" if old else ""),
        ("Source", f"{source}. {str(t.entry.get('channel')).capitalize()} test {row['id']}, ended {row['ended']}"),
    )
    # The engine's confidence is about which version gets more replies, which isn't what these sections say.
    sure = {"hurt": "Clearly over a safety limit", "unclear": "No answer", "ask": "Not settled"}
    who = _segment(t.entry["prereg"].get("segment") or {}) or "no particular audience recorded"
    scope = f"{str(t.entry.get('channel')).capitalize()}, {who}"
    known = tuple(f for f in facts if f[1])
    return Lesson(kind, advice, avoid, row, sure.get(kind, SURE[confidence]), scope, known, old)


def lessons(entries: Sequence[Mapping[str, Any]], today: date, config: Mapping[str, Any], simulated: bool = False
            ) -> tuple[list[Lesson], list[dict[str, str]]]:  # fmt: skip
    """(what each finished test taught, newest first; the rows of every other test)."""
    notes: dict[str, dict[str, Mapping[str, Any]]] = {}
    for e in entries:
        if e.get("kind") in ("winner", "anti_pattern"):
            notes.setdefault(str(e.get("decision_ref")), {})[str(e["kind"])] = e
    decisions = [(e, report.row(e, simulated=simulated)) for e in entries if e.get("kind") == "decision"]
    done, rest, bars = [], [], config["thresholds"]
    stale_before = date.fromordinal(max(1, today.toordinal() - int(config["lesson_review_days"])))
    where: Any = None
    try:
        for e, r in decisions:
            where = e.get("path")
            if r["status"] == "concluded" and e.get("results"):
                retired = notes.get(r["id"], {}).get("winner", {}).get("status") == "retired"
                done.append(_read(e, r, retired, bars))
            else:
                arms = (e.get("prereg") or {}).get("arms") or []
                rest.append({**r, "versions": "; ".join(str(a["description"]) for a in arms if a.get("description"))})
        done.sort(key=lambda t: (t.row["ended"], t.row["id"]), reverse=True)
        found = []
        for t in done:
            where = t.entry.get("path")
            found.append(_lesson(t, done, notes.get(t.row["id"], {}), bars, stale_before, simulated))
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:  # a missing or wrong value
        if isinstance(exc, ReportError):
            raise
        raise ReportError(f"{where}: can't be read as a finished test ({type(exc).__name__}: {exc})") from exc
    return found, sorted(rest, key=lambda r: (r["status"], r["id"]))


def _bottom_line(found: Sequence[Lesson]) -> str:
    if not found:
        return ("No test has finished yet, so there is nothing proven to pass on. Until one does, keep to the message "
                "the company already uses and ask what is being tested.")  # fmt: skip
    n = len(found)
    settled = sum(x.kind in ("worked", "failed") or bool(x.avoid) for x in found)
    text = f"{n} test{'s' if n != 1 else ''} finished; {settled} gave an answer you can act on."
    if not settled:
        text += " Nothing here is proven, so don't treat any of it as a rule."
    return text


def _short(x: Lesson, text: str, sure: str) -> str:
    """One line of the short version: the advice, who it is for, where it stops applying, how sure and how old."""
    esc = html.escape
    limit = dict(x.facts).get("Where it applies", "").rstrip(". ")
    return (f'<a href="#{esc(x.row["id"])}">{esc(text)}</a> For: {esc(x.scope)}. '
            + (f"Only where: {esc(limit)}. " if limit else "")
            + f"{esc(sure)}, test ended {esc(x.row['ended'])}." + " Old: check first." * x.old)  # fmt: skip


def _items(items: Sequence[str]) -> str:
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def _card(lesson: Lesson) -> str:
    esc = html.escape
    facts = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in lesson.facts)
    idea = esc(lesson.row["hypothesis"])
    return (
        f'<article id="{esc(lesson.row["id"])}"><h3>{esc(lesson.advice)}</h3>'
        f"<p><strong>{esc(lesson.sure)}.</strong> For: {esc(lesson.scope)}. The idea tested: {idea}</p>"
        f"<dl>{facts}</dl></article>\n"
    )


def to_html(
    name: str, found: Sequence[Lesson], rest: Sequence[Mapping[str, str]], today: str, simulated: bool = False
) -> str:
    esc = html.escape
    do = [_short(x, x.advice, x.sure) for x in found if x.kind == "worked"]
    unsafe = [_short(x, x.avoid, "Clearly over a safety limit") for x in found if x.avoid]
    dont = [_short(x, x.advice, x.sure) for x in found if x.kind == "failed"]
    short = ""
    for title, first, lines in (("Do", [], do), ("Don't", unsafe, dont)):
        more = [f"{len(lines) - TOP} more below."] if len(lines) > TOP else []
        items = first + lines[:TOP] + more
        short += f"<h3>{title}</h3>\n{_items(items) if items else '<p>Nothing proven yet.</p>'}\n"
    body = ""
    for kind, title, meaning in SECTIONS:
        if cards := "".join(_card(x) for x in found if x.kind == kind):
            body += f"<h2>{esc(title)}</h2>\n<p>{esc(meaning)}</p>\n{cards}"
    for status, title in (("running",
                           "Being tested now: no answer yet. Ask who runs the test before contacting anyone in it"),
                          ("planned", "Planned next: ideas, not results"),
                          ("concluded", "Decided without a test: a choice, not a finding"),
                          ("abandoned", "Stopped early: no result. Ask why before reusing any of it")):  # fmt: skip
        if rows := [r for r in rest if r["status"] == status]:
            ask = "We're testing whether this is true: " if status == "running" else ""
            why = [ask + esc(r["hypothesis"] or r["id"]) for r in rows]
            if status == "abandoned":
                why = [f"{w} ({esc(r['outcome'])}). Versions: {esc(r['versions'] or 'not written down')}"
                       for w, r in zip(why, rows, strict=True)]  # fmt: skip
            body += f"<h2>{esc(title)}</h2>\n{_items(why)}\n"
    banner = "<p><strong>SIMULATED DATA: these are not real results.</strong></p>\n" if simulated else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Sales playbook: {esc(name)}</title>
<style>
body{{font:16px/1.5 -apple-system,"Segoe UI",Roboto,sans-serif;margin:2rem auto;padding:0 1rem;max-width:46rem;
color:#1a1a1a;background:#fff;overflow-wrap:anywhere}}
h2{{margin-top:2.5rem;border-bottom:1px solid #d0d0d0}}h3{{margin-bottom:.3rem}}a{{color:#0b57a4}}
article{{border:1px solid #d0d0d0;border-radius:6px;padding:0 1rem;margin:1rem 0;break-inside:avoid}}
dl{{font-size:14px}}dt{{font-weight:600}}dd{{margin:0 0 .5rem}}
</style></head><body>
<h1>Sales playbook: {esc(name)}</h1>
{banner}<p>For a new sales leader or rep. A snapshot made {esc(today)} from the tests recorded for this company:
it doesn't update itself, so ask for a new copy after each test. The results are this company's own; an
idea it tested may have come from an anonymized lesson learned elsewhere.</p>
<h2>The short version</h2>
<p><strong>{esc(_bottom_line(found))}</strong></p>
{short}{body}<h2>How to read this</h2>
<p>Each test sent two or more versions of a message to similar contacts and compared the results. "Strong" and
"good" evidence is sure enough to act on; "weak" evidence isn't. Advice holds only for the channel and contacts it
names. If something here doesn't match what you see, ask the person who gave you this page. More replies are an early
signal, not meetings or revenue. Why a version worked is the team's best explanation, which the test itself doesn't
prove. Tests of the same message are counted together only when it was described in the same words each time.</p>
</body></html>
"""


def _words(value: Any) -> str:
    """Every piece of text in a record, one per line, spacing evened out."""
    if isinstance(value, Mapping):
        return "\n".join(_words(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(_words(v) for v in value)
    return " ".join(str(value).split())


def playbook(workspace: Path, registry: Path, today: date, simulated: bool = False, company: str | None = None
             ) -> tuple[str, str, list[Lesson]]:  # fmt: skip
    """(the company's name, the page, its lessons) for one company workspace that passes validation."""
    if not (workspace / "client.json").is_file():
        raise ReportError(f"{workspace} is not a company workspace (no client.json)")
    try:
        companies = read_json(registry)
    except (OSError, ValueError) as exc:
        raise ReportError(
            f"can't read the list of companies whose names must not appear ({registry}): {exc}. If gtm was already set "
            f"up here, restore it from its git history: git -C {registry.parent} restore {registry.name}. "
            "If not, run gtm setup"
        ) from exc
    restore = f"git -C {registry.parent} restore {registry.name}"
    if problems := schema_validate("registry", companies):
        raise ReportError(f"{registry} can't be used to check for other companies' names: {problems[0]}")
    try:
        client = read_json(workspace / "client.json")
        if not isinstance(client, Mapping):
            raise ReportError(f"{workspace / 'client.json'} must hold a company's details, not {type(client).__name__}")
        found_id = client.get("id")
        if company is not None and found_id != company:
            raise ReportError(f"{workspace} holds the company {found_id!r}, not {company!r}, so no playbook was made")
        own = [c for c in companies["clients"] if c["id"] == found_id]
        if not own:
            raise ReportError(f"{found_id!r} is not in the list of companies ({registry}), so that list can't be "
                              f"trusted to name every other company. Restore it from its git history: {restore}"
                              )  # fmt: skip
        others = (*anonymize.denylist_from_registry(companies), *anonymize.denylist_from_env())
        names = {" ".join(n.split()) for n in others}  # a no-break space in a listed name must not hide it
        if issues := validate_repo(workspace, sorted(names)):
            raise ReportError(
                f"the workspace has {len(issues)} problem(s), so no playbook was made. First: {issues[0]}. "
                f"See them all with: gtm validate {workspace}"
            )
        config = load_config(workspace)
        if problems := schema_validate("config", config):
            raise ReportError(f"{config_path(workspace)} has a setting that can't be used: {problems[0]}")
        entries = [e for e in export_rows(workspace) if e["kind"] in ("decision", "winner", "anti_pattern")]
        # Again on the text as the page will show it: a file can hold a name in a form the check above misses
        # (O''Reilly for O'Reilly), or claim another company's name as its own.
        ours = {" ".join(n.lower().split()) for n in anonymize.denylist_from_clients(own)}
        for text in [{"path": "client.json", "name": client["display_name"]}, *entries]:
            if anonymize.find_identifiers(_words(text), [n for n in names if n.lower() not in ours]):
                raise ReportError(f"{text['path']} holds another company's name, so no playbook was made")
        found, rest = lessons(entries, today, config, simulated)
        name = str(client["display_name"])
    except ReportError:
        raise
    except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError, MaintenanceError) as exc:
        raise ReportError(f"can't read the company's files: {type(exc).__name__}: {exc}. "
                          f"Look for the damaged file with: gtm validate {workspace}") from exc  # fmt: skip
    return name, to_html(name, found, rest, today.isoformat(), simulated), found


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gtm sales-playbook", description="What a company's own tests taught it.", allow_abbrev=False,
        usage="gtm sales-playbook <company-id> [--out FILE] [--simulated]")  # fmt: skip
    ap.add_argument("workspace", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--registry", type=Path, required=True, help=argparse.SUPPRESS)  # cli/gtm passes these three
    ap.add_argument("--company", help=argparse.SUPPRESS)
    ap.add_argument("--out", type=Path, help="file to write (default: standard output)")
    ap.add_argument("--simulated", action="store_true", help="label every result Simulated (demo or test data)")
    args = ap.parse_args(argv)
    try:
        out = report.check_out(args.out) if args.out else None
        today = utcnow().astimezone().date()
        name, text, found = playbook(args.workspace, args.registry, today, args.simulated, args.company)
        if out is not None:
            report.save(out, text)
    except ReportError as exc:
        print(f"gtm sales-playbook: {exc}", file=sys.stderr)
        return 1
    if out is None:
        sys.stdout.write(text)
        print("gtm sales-playbook: this holds the company's test results; keep it with the company", file=sys.stderr)
        return 0
    print(f"wrote {out} for {name}. {_bottom_line(found)} "
          "It holds the company's test results: send it to them, then delete it.")  # fmt: skip
    return 0
