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
     "One test gave a clear answer, but something else stands in its way. Each one says what."),
    ("hint", "Hints: test again before relying on these", "These leaned one way, but the evidence is weak."),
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
    control: str
    over: Mapping[str, Sequence[str]]  # arm id -> safety limits it clearly went over
    unproven: Mapping[str, Sequence[str]]  # arm id -> safety limits on watch or never measured
    hurt: bool
    proven: bool

    @property
    def named(self) -> bool:
        return bool(self.said[self.keep] and self.said[self.other]) and self.said[self.keep] != self.said[self.other]


def _read(entry: Mapping[str, Any], row: Mapping[str, str], retired: bool) -> _Test:
    results = entry["results"]
    where = str(entry.get("path"))
    outcome, confidence = results.get("outcome"), results.get("confidence")
    if outcome not in stats.OUTCOMES or confidence not in SURE:
        raise ReportError(f"{where}: a finished test needs an outcome and a confidence")
    arms = {str(a["id"]): a for a in entry["prereg"]["arms"]}
    control = next((i for i, a in arms.items() if a["role"] == "control"), "")
    judged = str((results.get("lift") or {}).get("arm"))
    if not control or judged not in arms or judged == control or set(arms) != set(results["per_arm"]):
        raise ReportError(f"{where}: the versions compared are not in the test's plan")
    said = {i: " ".join(str(a.get("description") or "").casefold().split()) for i, a in arms.items()}
    names = {
        i: f'"{" ".join(str(a["description"]).split())}" (version {i})' if said[i] else f"version {i} of {row['id']}"
        for i, a in arms.items()
    }
    per_arm = results["per_arm"]
    over = {i: per_arm[i]["guardrail_breaches"] for i in arms if per_arm[i].get("guardrail_breaches")}
    unproven = {i: [*(per_arm[i].get("guardrail_watch") or []), *(per_arm[i].get("guardrails_not_measured") or [])]
                for i in arms}  # fmt: skip
    keep, other = (control, judged) if outcome == "loss" else (judged, control)
    # A loss sends people back to the original, so an original over a limit leaves nothing to recommend.
    hurt = keep in over or all(i in over for i in arms if i != control) or (outcome == "inconclusive" and other in over)
    proven = (not hurt and outcome != "inconclusive" and stats.confidence_at_least(str(confidence), "medium")
              and not retired and not (outcome == "win" and unproven[keep]))  # fmt: skip
    return _Test(entry, row, names, said, keep, other, control, over, unproven, hurt, proven)


def _related(a: _Test, b: _Test) -> bool:
    """Same channel, on contacts that could be the same."""
    return a.entry.get("channel") == b.entry.get("channel") and segments_overlap(
        a.entry["prereg"].get("segment"), b.entry["prereg"].get("segment")
    )


def _unsafe(test: _Test, others: Sequence[_Test]) -> list[str]:
    """The related tests in which the message this test favors went over a safety limit."""
    text = test.said[test.keep]
    return [o.row["id"] for o in others if text and _related(test, o) and any(o.said[i] == text for i in o.over)]


def _beaten(test: _Test, sound: Sequence[_Test]) -> list[_Test]:
    """The proven related tests in which the message this test favors lost.

    shortcut: the same message is found by its description, word for word (case and spacing aside); link tests by id
    if companies turn out to reword a version between tests."""
    text = test.said[test.keep]
    return [o for o in sound if text and o.named and o.said[o.other] == text and _related(test, o)]


def _other_way(test: _Test, others: Sequence[_Test]) -> list[str]:
    """Related tests of the same idea (pattern keys, as the Friday review groups them) that point the other way: one
    a win and the other a loss, unless both favor, or both turn down, the same message."""
    keys = set(test.entry["prereg"].get("pattern_keys") or [])
    way = test.entry["results"]["outcome"]
    return [
        o.row["id"] for o in others
        if (o.proven or o.hurt) and {way, o.entry["results"]["outcome"]} == {"win", "loss"}
        and keys and keys == set(o.entry["prereg"].get("pattern_keys") or []) and _related(test, o)
        and not (test.said[test.keep] and test.said[test.keep] == o.said[o.keep])
        and not (test.said[test.other] and test.said[test.other] == o.said[o.other])
    ]  # fmt: skip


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
    t: _Test, others: Sequence[_Test], sound: Sequence[_Test], notes: Mapping[str, Mapping[str, Any]],
    limits: Mapping[str, Any], stale_before: date, simulated: bool,
) -> Lesson:  # fmt: skip
    results, row = t.entry["results"], t.row
    outcome, confidence = results["outcome"], str(results["confidence"])
    keep, other = t.names[t.keep], t.names[t.other]
    win, anti = notes.get("winner", {}), notes.get("anti_pattern", {})
    avoid = _stop(t, limits)
    beaten = _beaten(t, sound)
    reversal = [o.row["id"] for o in beaten if o.said[o.keep] == t.said[t.other]]
    blocks = []
    if unsafe := _unsafe(t, others):
        blocks.append(f"{keep} went over a safety limit in {', '.join(unsafe)}")
    if t.proven:
        if not t.named:
            blocks.append("nobody wrote down what sets the versions apart: ask who ran it")
        if reversal:
            blocks.append(f"{', '.join(reversal)} found the reverse")
        elif beaten and outcome == "win":
            blocks.append(f"a better version beat {keep} in {', '.join(o.row['id'] for o in beaten)}")
        if clash := _other_way(t, others):
            blocks.append(f"a test of the same idea went the other way: {', '.join(clash)}")
    doubt = [f"it lost to a better version in {', '.join(o.row['id'] for o in beaten)}"] if beaten else []
    if t.unproven[t.keep]:
        doubt.append(f"its safety isn't proven ({', '.join(LIMITS[u] for u in t.unproven[t.keep])})")
    if t.hurt:
        kind, advice = "hurt", avoid
    elif outcome == "inconclusive":
        kind, advice = "unclear", f"No answer yet between {other} and {keep}."
    elif blocks:
        kind, advice = "ask", f"{keep} did better than {other} here, but {'; and '.join(blocks)}."
    elif not t.proven:
        kind, advice = "hint", f"{keep} looked better than {other}. Not proven."
    elif outcome == "win":
        kind, advice = "worked", f"Use {keep}, not {other}."
    else:
        kind, advice = "failed", f"Don't use {other}{'' if doubt else f'; stay with {keep}'}."
    why = win.get("why_it_won") or {}
    old = parse_date(str(row["ended"])) < stale_before
    p = results.get("p_beat_control")
    # Next to weak evidence, "99% chance" would read as proof: the engine called it weak for another reason.
    chance = "" if p is None or kind not in ("worked", "failed") else (
        f"{report._pct(p if outcome == 'win' else 1 - p)} chance {keep} truly does better on this measure")  # fmt: skip
    within = [t.names[i] for i in t.names if i not in t.over and not t.unproven[i]]
    source = "Simulated: not a real result" if simulated else row["data"]
    facts = (
        ("Over a safety limit", avoid if kind != "hurt" else ""),
        ("Within the safety limits in this test", ", ".join(within) if t.over else ""),
        ("Don't lean on the original either", " and ".join(doubt) if kind == "failed" else ""),
        ("Retired", "the company stopped using this result" if win.get("status") == "retired" else ""),
        ("Why we think it worked", str(why.get("mechanism") or "")
         or ("Not written down yet. Ask who ran it." if kind == "worked" else "")),
        ("Where it applies", str(why.get("boundary") or "")),
        ("Stop using it if", str(why.get("falsifier") or "")),
        ("What went wrong", str(anti.get("failure_mode") or "")),
        ("Suspected cause", str(anti.get("suspected_cause") or "")),
        ("Do this instead", str(anti.get("do_instead") or "")),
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
    level = "low" if kind == "hint" and confidence != "insufficient" else confidence
    who = _segment(t.entry["prereg"].get("segment") or {}) or "no particular audience recorded"
    scope = f"{str(t.entry.get('channel')).capitalize()}, {who}"
    return Lesson(kind, advice, avoid, row, sure.get(kind, SURE[level]), scope, tuple(f for f in facts if f[1]), old)


def lessons(entries: Sequence[Mapping[str, Any]], today: date, config: Mapping[str, Any], simulated: bool = False
            ) -> tuple[list[Lesson], list[dict[str, str]]]:  # fmt: skip
    """(what each finished test taught, newest first; the rows of every other test)."""
    notes: dict[str, dict[str, Mapping[str, Any]]] = {}
    for e in entries:
        if e.get("kind") in ("winner", "anti_pattern"):
            notes.setdefault(str(e.get("decision_ref")), {})[str(e["kind"])] = e
    decisions = [(e, report.row(e, simulated=simulated)) for e in entries if e.get("kind") == "decision"]
    done, rest = [], []
    stale_before = date.fromordinal(max(1, today.toordinal() - int(config["lesson_review_days"])))
    where: Any = None
    try:
        for e, r in decisions:
            where = e.get("path")
            if r["status"] == "concluded" and e.get("results"):
                retired = notes.get(r["id"], {}).get("winner", {}).get("status") == "retired"
                done.append(_read(e, r, retired))
            else:
                rest.append(r)
        done.sort(key=lambda t: (t.row["ended"], t.row["id"]), reverse=True)
        # A result that favors a version found unsafe settles nothing, so it can't overrule another test.
        sound = [t for t in done if t.proven and not _unsafe(t, done)]
        found, limits = [], config["thresholds"]
        for t in done:
            where = t.entry.get("path")
            found.append(_lesson(t, done, sound, notes.get(t.row["id"], {}), limits, stale_before, simulated))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:  # a value missing or of the wrong kind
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
    for status, title in (("running", "Being tested now: no answer yet, so don't change these"),
                          ("planned", "Planned next: ideas, not results"),
                          ("concluded", "Decided without a test: a choice, not a finding"),
                          ("abandoned", "Stopped early: nothing learned")):  # fmt: skip
        if rows := [r for r in rest if r["status"] == status]:
            ask = "We're testing whether this is true: " if status == "running" else ""
            why = [ask + esc(r["hypothesis"] or r["id"]) + (f" ({esc(r['outcome'])})" if status == "abandoned" else "")
                   for r in rows]  # fmt: skip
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
prove. A version is recognized in another test only when it was described in the same words.</p>
</body></html>
"""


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
    if problems := schema_validate("registry", companies):
        raise ReportError(f"{registry} can't be used to check for other companies' names: {problems[0]}")
    try:
        client = read_json(workspace / "client.json")
        if not isinstance(client, Mapping):
            raise ReportError(f"{workspace / 'client.json'} must hold a company's details, not {type(client).__name__}")
        found_id = client.get("id")
        if company is not None and found_id != company:
            raise ReportError(f"{workspace} holds the company {found_id!r}, not {company!r}, so no playbook was made")
        if found_id not in [c["id"] for c in companies["clients"]]:
            raise ReportError(f"{found_id!r} is not in the list of companies ({registry}), so that list can't be "
                              "trusted to name every other company; restore the list or run gtm onboard")  # fmt: skip
        names = {*anonymize.denylist_from_registry(companies), *anonymize.denylist_from_env()}
        if issues := validate_repo(workspace, sorted(names)):
            raise ReportError(
                f"the workspace has {len(issues)} problem(s), so no playbook was made. First: {issues[0]}. "
                f"See them all with: gtm validate {workspace}"
            )
        config = load_config(workspace)
        if problems := schema_validate("config", config):
            raise ReportError(f"{config_path(workspace)} has a setting that can't be used: {problems[0]}")
        found, rest = lessons(list(export_rows(workspace)), today, config, simulated)
        name = str(client["display_name"])
    except ReportError:
        raise
    except (AttributeError, KeyError, OSError, TypeError, ValueError, MaintenanceError) as exc:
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
