"""`gtm report`: one ledger of every test a company ran, as HTML or CSV, for a manager to read.

It reads the company's decisions, winners and anti-patterns (the rows `scripts/export_jsonl.py` exports) and shows
what the engine recorded: what each test tried, when, each version's counts and rate, the result and why, the lift
and its 95% range, how sure the engine is of the direction, guardrails, the engine's own warnings, what was done
about it, and where the numbers came from. It reads recorded results only (a result is shown only once a test has
concluded) and changes nothing. A file it can't read, or a recorded value of the wrong kind or an unknown value,
stops it with the file named: a ledger with a silently missing or misread test would mislead.
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import os
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from gtm.brain.maintenance import MaintenanceError, export_rows
from gtm.core.util import read_json, utcnow, write_text
from gtm.experiments import stats

ENGINE_ROOT = Path(__file__).resolve().parents[2]
COLUMNS = (
    ("id", "Test"),
    ("hypothesis", "What it tried"),
    ("status", "Status"),
    ("type", "Kind"),
    ("metric", "Measured by"),
    ("started", "Started"),
    ("ended", "Ended"),
    ("counts", "Each version"),
    ("outcome", "Result"),
    ("compared", "Version vs control"),
    ("lift", "Lift"),
    ("lift_range", "Lift, 95% range"),
    ("p_beat", "Chance it beats the control"),
    ("needed", "Needed for a win"),
    ("confidence", "How sure of the direction"),
    ("guardrails", "Guardrails"),
    ("notes", "Engine notes"),
    ("follow_up", "What was done"),
    ("pipeline", "Pipeline (recorded, not caused)"),
    ("data", "Real or simulated"),
)
STATUSES = ("concluded", "running", "planned", "abandoned")
OUTCOMES = {"win": "win", "loss": "loss", "inconclusive": "no clear difference"}  # = stats.OUTCOMES (tested)
EARLY_SIGNAL = {"leading": "an early signal, not meetings or revenue"}
# Spreadsheet programs run a cell that starts with one of these as a formula: such a cell gets a leading '.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class ReportError(ValueError):
    pass


def _num(value: Any, where: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ReportError(f"{where}: expected a number, found {value!r}")
    return float(value)


def _pct(value: float | None, signed: bool = False) -> str:
    if value is None:
        return ""
    if signed:
        return f"{value * 100:+.1f}%"
    if value > 0.999:
        return ">99.9%"  # never "100.0%": the engine is never certain
    if value < 0.001:
        return "<0.1%"
    return f"{value * 100:.1f}%"


def _map(value: Any, what: str, where: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ReportError(f"{where}: {what} must be a map")
    return value


def _source(entry: Mapping[str, Any], simulated: bool, where: str) -> str:
    source, verifier = entry.get("provenance"), entry.get("verified_by")
    if source not in ("api", "manual", None):
        raise ReportError(f"{where}: unknown provenance {source!r}")
    if source == "api":
        text = "read from the sending tool"
    else:  # none recorded counts as hand-entered, as the Friday digest reads it
        text = f"entered by hand, {f'verified by {verifier}' if verifier else 'not yet verified'}"
    return f"{'Simulated' if simulated else 'Real'}: {text}"


def _counts(per_arm: Mapping[str, Any], metric: stats.Metric | None, where: str) -> str:
    parts: list[str] = []
    if metric is None:  # no results (an unknown metric with results was refused already)
        return ""
    unit = "" if metric.denominator == "delivered" else f" {metric.denominator.replace('_', ' ')}"
    for arm, raw in per_arm.items():
        counts = _map(raw, f"results.per_arm.{arm}", where)
        hits = _num(counts.get(metric.numerator), where)
        base = _num(counts.get(metric.denominator), where)
        if hits is None or base is None:
            parts.append(f"{arm}: not recorded")
            continue
        rate = f" ({hits / base * 100:.1f}%)" if base else ""
        parts.append(f"{arm}: {hits:,.0f} {metric.numerator.replace('_', ' ')} of {base:,.0f}{unit}{rate}")
    return "; ".join(parts)


def row(entry: Mapping[str, Any], follow_up: str = "", simulated: bool = False) -> dict[str, str]:
    """One ledger row from one decision as exported. Results show only for a concluded test."""
    where = str(entry.get("path"))
    status = entry.get("status")
    if status not in STATUSES:
        raise ReportError(f"{where}: unknown status {status!r}")
    prereg = _map(entry.get("prereg"), "prereg", where)
    concluded = status == "concluded"
    results = _map(entry.get("results"), "results", where) if concluded else {}
    lift = _map(results.get("lift"), "results.lift", where)
    per_arm = _map(results.get("per_arm"), "results.per_arm", where)
    metric_name = str(prereg.get("primary_metric") or "")
    if per_arm and metric_name not in stats.METRICS:
        raise ReportError(f"{where}: unknown metric {metric_name!r}")
    span = lift.get("ci95_relative")
    if span is not None and not (isinstance(span, list) and len(span) == 2):
        raise ReportError(f"{where}: results.lift.ci95_relative must be two numbers")
    low, high = (_num(v, where) for v in span) if span else (None, None)
    outcome = results.get("outcome")
    if outcome is not None and outcome not in tuple(OUTCOMES):  # a list or map here is refused too, not a crash
        raise ReportError(f"{where}: unknown outcome {outcome!r}")
    guard_ok = results.get("guardrails_ok")
    if guard_ok not in (True, False, None):
        raise ReportError(f"{where}: results.guardrails_ok must be true or false")
    guards = {True: "ok", False: "breached", None: ""}[guard_ok]
    if guards and results.get("guardrails_not_measured"):
        guards += "; some not measured"
    warnings = results.get("warnings") or []
    if not isinstance(warnings, list):
        raise ReportError(f"{where}: results.warnings must be a list")
    arms = prereg.get("arms") or []
    if not isinstance(arms, list):
        raise ReportError(f"{where}: prereg.arms must be a list")
    control = next((a.get("id") for a in arms if isinstance(a, Mapping) and a.get("role") == "control"), None)
    pipeline = _num(_map(entry.get("crm_outcomes"), "crm_outcomes", where).get("pipeline_usd"), where)
    result = OUTCOMES[outcome] if outcome else ""
    if outcome == "loss" and guard_ok is False:
        result = "loss (a guardrail was breached)"
    if concluded and not results:
        result = "decided (not a measured test)"
    if not concluded:
        why = entry.get("abandon_reason") or "no reason recorded"
        result = {"running": "running: no result until it concludes", "planned": "not started",
                  "abandoned": f"abandoned: {why}"}[str(status)]  # fmt: skip
    signal = EARLY_SIGNAL.get(str(results.get("validation_level")), "")
    return {
        "id": str(entry.get("id") or ""),
        "hypothesis": str(prereg.get("hypothesis") or entry.get("rationale") or ""),
        "status": str(status),
        "type": str(entry.get("type") or "").replace("_", " "),
        "metric": metric_name.replace("_", " ") + (f" ({signal})" if signal else ""),
        "started": str(entry.get("started") or ""),
        "ended": str(entry.get("ended") or ""),
        "counts": _counts(per_arm, stats.METRICS.get(metric_name), where),
        "outcome": result,
        "compared": f"{lift['arm']} vs {control}" if lift.get("arm") and control else "",
        "lift": _pct(_num(lift.get("relative"), where), signed=True),
        "lift_range": f"{_pct(low, True)} to {_pct(high, True)}" if span else "",
        "p_beat": _pct(_num(results.get("p_beat_control"), where)),
        "needed": _pct(_num(results.get("required_p_beat"), where)),
        "confidence": str(results.get("confidence") or ""),
        "guardrails": guards,
        "notes": " | ".join(str(w) for w in warnings),
        "follow_up": follow_up,
        "pipeline": f"${pipeline:,.0f}" if pipeline is not None else "",
        "data": _source(entry, simulated, where) if results else "",
    }


def ledger(workspace: Path, simulated: bool = False) -> tuple[str, list[dict[str, str]]]:
    """(company name, one row per test, oldest first) for a company workspace."""
    if not (workspace / "client.json").is_file():
        raise ReportError(f"{workspace} is not a company workspace (no client.json)")
    try:
        client = read_json(workspace / "client.json")
        entries = list(export_rows(workspace))
    except (OSError, ValueError, MaintenanceError) as exc:
        raise ReportError(f"can't read the company's tests: {exc}") from exc
    done: dict[str, list[str]] = {}
    for e in entries:
        if e.get("kind") in ("winner", "anti_pattern"):
            what = "rolled out as a winner" if e["kind"] == "winner" else "recorded as what not to repeat"
            done.setdefault(str(e.get("decision_ref")), []).append(what)
    name = client.get("display_name") if isinstance(client, Mapping) else None
    rows = [row(e, "; ".join(done.get(str(e.get("id")), [])), simulated)
            for e in entries if e.get("kind") == "decision"]  # fmt: skip
    rows.sort(key=lambda r: (r["started"] or "9999", r["id"]))  # not started yet: last
    return str(name or workspace.name), rows


def summary(rows: Sequence[Mapping[str, str]]) -> str:
    if not rows:
        return "No tests yet"
    status = Counter(r["status"] for r in rows)
    results = Counter(r["outcome"].split(" (")[0] for r in rows if r["status"] == "concluded" and r["outcome"])
    counted = ", ".join(f"{status[s]} {s}" for s in STATUSES if status[s])
    text = f"{len(rows)} test{'s' if len(rows) != 1 else ''}: {counted}"
    if results:
        text += ". Results: " + ", ".join(f"{n} {r}" for r, n in sorted(results.items()))
    return text


def _cell(text: str) -> str:
    return "'" + text if text.startswith(FORMULA_START) else text


def to_csv(rows: Sequence[Mapping[str, str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([label for _, label in COLUMNS])
    for r in rows:
        writer.writerow([_cell(r[key]) for key, _ in COLUMNS])
    return out.getvalue()


def to_html(name: str, rows: Sequence[Mapping[str, str]], today: str, simulated: bool = False) -> str:
    esc = html.escape
    head = "".join(f"<th>{esc(label)}</th>" for _, label in COLUMNS)
    body = "".join("<tr>" + "".join(f"<td>{esc(r[key])}</td>" for key, _ in COLUMNS) + "</tr>\n" for r in rows)
    banner = "<p><strong>SIMULATED DATA: these are not real results.</strong></p>\n" if simulated else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Tests: {esc(name)}</title>
<style>
body{{font-family:-apple-system,"Segoe UI",Roboto,sans-serif;margin:2rem;color:#1a1a1a}}
table{{border-collapse:collapse;font-size:13px}}th,td{{border:1px solid #d0d0d0;padding:4px 8px;vertical-align:top}}
th{{background:#f3f3f3;text-align:left}}p{{max-width:60rem}}
</style></head><body>
<h1>Tests: {esc(name)}</h1>
{banner}<p>{esc(summary(rows))}.</p>
<p>Made {esc(today)} from the tests recorded for this company. Each test sends two or more versions of a
message to similar contacts and compares how many reply. A result is shown only once a test has concluded.
"Chance it beats the control" is the probability that the version's rate is higher than the control's (the version
the test started from); a win needs it at or above "Needed for a win", enough contacts, and no guardrail over its limit
(bounces, spam complaints and unsubscribes for email; people asking to stop for LinkedIn and phone). "How sure of
the direction" is the engine's confidence that the difference goes the way it reads, up or down. A reply rate is an
early signal, not meetings or revenue. Pipeline is what the company's CRM recorded for the test's contacts; it
doesn't show the test caused it. "Real or simulated" says whether the counts were read from the sending tool or
entered by hand.</p>
<table><thead><tr>{head}</tr></thead><tbody>
{body}</tbody></table>
</body></html>
"""


def gtm_folders() -> list[Path]:
    """The engine and gtm's own folders, found the way `gtm` finds them: its home (the shared brain and every
    company's workspace), a review or companies folder moved elsewhere, and the plugin's data."""
    home = Path(os.environ.get("GTM_HOME") or Path.home() / "gtm")
    found = [ENGINE_ROOT, home, Path.home() / ".claude" / "plugins" / "data" / "gtm-gtm-platform"]
    moved = ("GTM_REVIEW_DIR", "GTM_CLIENTS_DIR", "CLAUDE_PLUGIN_DATA")
    found += [Path(os.environ[v]) for v in moved if os.environ.get(v)]
    return found


def check_out(path: Path, forbidden: Sequence[Path] = ()) -> Path:
    """Where the report may go: not inside the engine or any of gtm's folders, which must not hold a company's
    report (offboarding couldn't account for it, and another company's repository would publish it)."""
    target = path.expanduser().resolve()
    for inside in (*gtm_folders(), *forbidden):
        if target.is_relative_to(inside.expanduser().resolve()):
            raise ReportError(f"{path} is inside {inside}, a gtm folder that must not hold a company's report; "
                              "choose a folder outside gtm, such as ~/Desktop")  # fmt: skip
    if target.is_dir():
        raise ReportError(f"{path} is a folder; give a file name such as {path}/tests.html")
    if not target.parent.is_dir():
        raise ReportError(f"the folder {target.parent} does not exist")
    return target


def save(path: Path, text: str) -> None:
    try:
        write_text(path, text)
    except OSError as exc:
        raise ReportError(f"can't write {path}: {exc.strerror or exc}") from exc


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gtm report", description="One ledger of a company's tests.",
                                 allow_abbrev=False)  # fmt: skip
    ap.add_argument("workspace", type=Path)
    ap.add_argument("--csv", action="store_true", help="CSV instead of HTML")
    ap.add_argument("--out", type=Path, help="file to write (default: standard output)")
    ap.add_argument("--simulated", action="store_true", help="label every result Simulated (demo or test data)")
    ap.add_argument("--forbid", type=Path, action="append", default=[], help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        out = check_out(args.out, args.forbid) if args.out else None
        name, rows = ledger(args.workspace, args.simulated)
        today = utcnow().astimezone().date().isoformat()  # the operator's own date
        text = to_csv(rows) if args.csv else to_html(name, rows, today, args.simulated)
        if out is not None:
            save(out, text)
    except ReportError as exc:
        print(f"gtm report: {exc}", file=sys.stderr)
        return 1
    if out is None:
        sys.stdout.write(text)
        print("gtm report: this holds the company's test results; keep it with the company", file=sys.stderr)
        return 0
    print(f"wrote {out} ({summary(rows)}). It holds the company's test results: send it to them, then delete it.")
    return 0
