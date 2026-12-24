"""`gtm sales-playbook`: a short guide to what a company's own tests taught it, for a new sales leader or rep.

It reads one company's recorded tests, winners and anti-patterns and sorts each finished test by what it supports:
keep doing, don't do, hurt the sending, mixed, a hint, or no answer. It never recommends more than the engine
recorded: only a medium or high confidence result is advice, and a company with little to say gets a short page
that says so. Only that company's own tests go in. The shared brain's lessons, which come from other companies,
never do. A workspace that fails `gtm validate` (a result changed by hand, another company's name, contact
details) gets no playbook. It changes nothing.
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
from gtm.core.config import load_config
from gtm.core.schema import validate as schema_validate
from gtm.core.util import parse_date, read_json, segments_overlap, utcnow
from gtm.digest import report
from gtm.digest.report import ReportError
from gtm.experiments import stats
from gtm.safety import anonymize
from gtm.safety.validation import validate_repo

TOP = 5  # lines per list in the short version: a rep reads it in a minute, the rest is below
SURE = {
    "high": "Strong evidence",
    "medium": "Good evidence",
    "low": "Weak evidence: a hint, not a rule",
    "insufficient": "Too little data to say",
}
SECTIONS = (
    ("worked", "What worked: keep doing this", "The new version clearly did better."),
    ("failed", "What didn't work: don't repeat it", "The new version clearly did worse, so the original stays."),
    ("hurt", "What went over a safety limit: don't use it",
     "Too many bounces, spam complaints or requests to stop. That can damage every later message, so it counts as a "
     "loss whatever the replies were. The contact list can be the cause as well as the message."),
    ("mixed", "Mixed results: ask before relying on these",
     "Tests of the same idea on similar contacts pointed in opposite directions."),
    ("hint", "Hints: test again before relying on these", "These leaned one way, but the evidence is weak."),
    ("unclear", "No clear answer",
     "The test ended without telling the versions apart. That doesn't prove they are equally good."),
)  # fmt: skip


@dataclass(frozen=True)
class Lesson:
    kind: str  # a key of SECTIONS
    advice: str
    row: Mapping[str, str]
    sure: str
    facts: tuple[tuple[str, str], ...]
    old: bool


def _versions(entry: Mapping[str, Any]) -> dict[str, str]:
    """Arm id -> how the page names it."""
    arms = (entry.get("prereg") or {}).get("arms") or []
    return {str(a["id"]): f'"{a["description"]}" (version {a["id"]})' if a.get("description") else f"version {a['id']}"
            for a in arms}  # fmt: skip


def _over_limit(results: Mapping[str, Any]) -> dict[str, str]:
    """Arm id -> the safety limits it clearly went over."""
    per_arm = results.get("per_arm") or {}
    return {str(arm): ", ".join(str(b).replace("_", " ") for b in r["guardrail_breaches"])
            for arm, r in per_arm.items() if r.get("guardrail_breaches")}  # fmt: skip


def _opposite(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Two tests of the same idea (channel and pattern keys, as the Friday review groups them) on contacts that
    could be the same, one a win and the other a loss, each with enough data to count."""
    pa, pb = a.get("prereg") or {}, b.get("prereg") or {}
    ra, rb = a["results"], b["results"]
    return (
        {ra["outcome"], rb["outcome"]} == {"win", "loss"}
        and "insufficient" not in (ra["confidence"], rb["confidence"])
        and a.get("channel") == b.get("channel")
        and bool(pa.get("pattern_keys"))
        and set(pa["pattern_keys"]) == set(pb.get("pattern_keys") or [])
        and segments_overlap(pa.get("segment"), pb.get("segment"))
    )


def _segment(segment: Mapping[str, Any]) -> str:
    return "; ".join(
        f"{key.replace('_', ' ')}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
        for key, v in segment.items() if v
    )  # fmt: skip


def _lesson(
    entry: Mapping[str, Any], row: Mapping[str, str], notes: Mapping[str, Mapping[str, Any]], mixed: Sequence[str],
    stale_before: date,
) -> Lesson:  # fmt: skip
    results = entry["results"]
    where = str(entry.get("path"))
    outcome, confidence = results.get("outcome"), results.get("confidence")
    if outcome not in stats.OUTCOMES or confidence not in SURE:
        raise ReportError(f"{where}: a finished test needs an outcome and a confidence")
    names, over = _versions(entry), _over_limit(results)
    control = next((str(a["id"]) for a in entry["prereg"]["arms"] if a["role"] == "control"), "")
    judged = str((results.get("lift") or {}).get("arm"))
    if control not in names or judged not in names:
        raise ReportError(f"{where}: the versions compared are not in the test's plan")
    keep = control if outcome == "loss" else judged
    win, anti = notes.get("winner", {}), notes.get("anti_pattern", {})
    if results.get("guardrails_ok") is False or (outcome != "win" and control in over):
        # A loss sends people back to the original, so an original over a limit makes the whole test a warning.
        bad = [a for a in names if a in over or (a == judged and outcome == "loss")]
        kind, advice = "hurt", f"Don't use {' or '.join(names[a] for a in bad)}."
    elif outcome == "inconclusive":
        kind, advice = "unclear", f"Nothing to change yet between {names[control]} and {names[judged]}."
    else:
        proven = stats.confidence_at_least(str(confidence), "medium") and win.get("status") != "retired"
        kind = "mixed" if mixed else ("worked" if outcome == "win" else "failed") if proven else "hint"
        other = judged if keep == control else control
        advice = {
            "worked": f"Use {names[keep]}, not {names[other]}.",
            "failed": f"Stay with {names[keep]}, not {names[other]}.",
            "mixed": f"Not settled: this test favored {names[keep]} over {names[other]}.",
            "hint": f"Worth another test: {names[keep]} looked better than {names[other]}.",
        }[kind]
    why = win.get("why_it_won") or {}
    old = parse_date(str(row["ended"])) < stale_before
    p = results.get("p_beat_control")
    # Next to weak evidence, "99% chance" would read as proof: the engine called it weak for another reason.
    chance = "" if p is None or kind not in ("worked", "failed") else (
        f"{report._pct(p if outcome == 'win' else 1 - p)} chance {names[keep]} is the better one")  # fmt: skip
    facts = (
        ("Pointed the other way", ", ".join(mixed)),
        ("Over a safety limit", "; ".join(f"{names.get(a, a)}: {what}" for a, what in over.items())),
        ("Retired", "the company stopped using this result" if win.get("status") == "retired" else ""),
        ("Why we think it worked", str(why.get("mechanism") or "")
         or ("Not written down yet. Ask who ran it." if kind == "worked" else "")),
        ("Where it applies", str(why.get("boundary") or "")),
        ("Stop using it if", str(why.get("falsifier") or "")),
        ("What went wrong", str(anti.get("failure_mode") or "")),
        ("Suspected cause", str(anti.get("suspected_cause") or "")),
        ("Do this instead", str(anti.get("do_instead") or "")),
        ("Tested on", _segment(entry["prereg"].get("segment") or {})),
        ("Chance it's right", chance),
        ("Measured by", row["metric"]),
        ("The numbers", row["counts"]),
        ("Watch out", row["notes"]),
        ("Old result", f"ended before {stale_before}: check it still holds" if old else ""),
        ("Source", f"{row['data']}. {str(entry.get('channel')).capitalize()} test {row['id']}, ended {row['ended']}"),
    )
    # The engine's confidence is about which version gets more replies, which isn't what these two sections say.
    sure = {"hurt": "Clearly over a safety limit", "unclear": "No answer"}.get(kind, SURE[str(confidence)])
    return Lesson(kind, advice, row, sure, tuple(f for f in facts if f[1]), old)


def lessons(entries: Sequence[Mapping[str, Any]], today: date, review_days: int, simulated: bool = False
            ) -> tuple[list[Lesson], list[dict[str, str]]]:  # fmt: skip
    """(what each finished test taught, newest first; the rows of every other test)."""
    notes: dict[str, dict[str, Mapping[str, Any]]] = {}
    for e in entries:
        if e.get("kind") in ("winner", "anti_pattern"):
            notes.setdefault(str(e.get("decision_ref")), {})[str(e["kind"])] = e
    decisions = [(e, report.row(e, simulated=simulated)) for e in entries if e.get("kind") == "decision"]
    done = [(e, r) for e, r in decisions if r["status"] == "concluded" and e.get("results")]
    stale_before = date.fromordinal(max(1, today.toordinal() - review_days))
    found = []
    for e, r in done:
        try:
            mixed = sorted(str(o["id"]) for o, _ in done if _opposite(e, o))
            found.append(_lesson(e, r, notes.get(r["id"], {}), mixed, stale_before))
        except (AttributeError, KeyError, TypeError, ValueError) as exc:  # a value missing or of the wrong kind
            if isinstance(exc, ReportError):
                raise
            why = f"{type(exc).__name__}: {exc}"
            raise ReportError(f"{e.get('path')}: can't be read as a finished test ({why})") from exc
    found.sort(key=lambda x: (x.row["ended"], x.row["id"]), reverse=True)
    rest = [r for e, r in decisions if not (r["status"] == "concluded" and e.get("results"))]
    return found, sorted(rest, key=lambda r: (r["status"], r["id"]))


def _bottom_line(found: Sequence[Lesson]) -> str:
    if not found:
        return "No test has finished yet, so there is nothing to pass on. This page fills in as tests finish."
    n = len(found)
    settled = sum(x.kind in ("worked", "failed", "hurt") for x in found)
    text = f"{n} test{'s' if n != 1 else ''} finished; {settled} gave an answer you can act on."
    if not settled:
        text += " Nothing here is proven, so don't treat any of it as a rule."
    return text


def _items(items: Sequence[str]) -> str:
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def _card(lesson: Lesson) -> str:
    esc = html.escape
    facts = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in lesson.facts)
    idea = esc(lesson.row["hypothesis"])
    return (
        f'<article id="{esc(lesson.row["id"])}"><h3>{esc(lesson.advice)}</h3>'
        f"<p><strong>{esc(lesson.sure)}.</strong> The idea tested: {idea}</p><dl>{facts}</dl></article>\n"
    )


def to_html(
    name: str, found: Sequence[Lesson], rest: Sequence[Mapping[str, str]], today: str, simulated: bool = False
) -> str:
    esc = html.escape
    short = ""
    for title, kinds in (("Do", ("worked",)), ("Don't", ("failed", "hurt"))):
        lines = [f'<a href="#{esc(x.row["id"])}">{esc(x.advice)}</a> {esc(x.sure)}.' + " Old: check first." * x.old
                 for x in found if x.kind in kinds]  # fmt: skip
        more = [f"{len(lines) - TOP} more below."] if len(lines) > TOP else []
        short += f"<h3>{title}</h3>\n{_items(lines[:TOP] + more) if lines else '<p>Nothing proven yet.</p>'}\n"
    body = ""
    for kind, title, meaning in SECTIONS:
        if cards := "".join(_card(x) for x in found if x.kind == kind):
            body += f"<h2>{esc(title)}</h2>\n<p>{esc(meaning)}</p>\n{cards}"
    for status, title in (("running", "Being tested now: don't change these"), ("planned", "Planned next"),
                          ("concluded", "Decided without a test"),
                          ("abandoned", "Stopped early: nothing learned")):  # fmt: skip
        if rows := [r for r in rest if r["status"] == status]:
            why = [f"{esc(r['hypothesis'] or r['id'])}" + (f" ({esc(r['outcome'])})" if status == "abandoned" else "")
                   for r in rows]  # fmt: skip
            body += f"<h2>{title}</h2>\n{_items(why)}\n"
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
{banner}<p>For a new sales leader or rep. Made {esc(today)} from this company's own tests and nobody else's.</p>
<h2>The short version</h2>
<p><strong>{esc(_bottom_line(found))}</strong></p>
{short}{body}<h2>How to read this</h2>
<p>Each test sent two or more versions of a message to similar contacts and compared the results. Newest tests come
first: if two disagree, trust the newer one and ask. "Strong" and "good" evidence passed the engine's bar; "weak"
evidence did not. More replies are an early signal, not meetings or revenue. Why a version worked is the team's best
explanation, which the test itself doesn't prove.</p>
</body></html>
"""


def playbook(workspace: Path, registry: Path, today: date, simulated: bool = False) -> tuple[str, list[Lesson]]:
    """(the page, its lessons) for one company workspace that passes validation."""
    if not (workspace / "client.json").is_file():
        raise ReportError(f"{workspace} is not a company workspace (no client.json)")
    try:
        companies = read_json(registry)
    except (OSError, ValueError) as exc:
        raise ReportError(f"can't read the list of companies whose names must not appear ({registry}): {exc}. "
                          "gtm setup creates it") from exc  # fmt: skip
    try:
        if problems := schema_validate("registry", companies):
            raise ReportError(f"{registry} can't be used to check for other companies' names: {problems[0]}")
        issues = validate_repo(workspace, anonymize.denylist_from_registry(companies))
        if issues:
            raise ReportError(
                f"the workspace has {len(issues)} problem(s), so no playbook was made. First: {issues[0]}. "
                f"See them all with: gtm validate {workspace}"
            )
        found, rest = lessons(list(export_rows(workspace)), today, int(load_config(workspace)["lesson_review_days"]),
                              simulated)  # fmt: skip
        name = str(read_json(workspace / "client.json")["display_name"])
    except ReportError:
        raise
    except (OSError, ValueError, MaintenanceError) as exc:
        raise ReportError(f"can't read the company's tests: {exc}") from exc
    return to_html(name, found, rest, today.isoformat(), simulated), found


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gtm sales-playbook", description="What a company's own tests taught it.",
                                 allow_abbrev=False)  # fmt: skip
    ap.add_argument("workspace", type=Path)
    ap.add_argument("--registry", type=Path, required=True, help="registry/clients.json: names that must not appear")
    ap.add_argument("--out", type=Path, help="file to write (default: standard output)")
    ap.add_argument("--simulated", action="store_true", help="label every result Simulated (demo or test data)")
    args = ap.parse_args(argv)
    try:
        out = report.check_out(args.out) if args.out else None
        text, found = playbook(args.workspace, args.registry, utcnow().astimezone().date(), args.simulated)
        if out is not None:
            report.save(out, text)
    except ReportError as exc:
        print(f"gtm sales-playbook: {exc}", file=sys.stderr)
        return 1
    if out is None:
        sys.stdout.write(text)
        print("gtm sales-playbook: this holds the company's test results; keep it with the company", file=sys.stderr)
        return 0
    print(f"wrote {out}. {_bottom_line(found)} It holds the company's test results: send it to them, then delete it.")
    return 0
