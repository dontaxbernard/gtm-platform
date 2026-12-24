"""The quality gate (docs/ENTERPRISE_RULES.md, rule Q1): scores engine answers and shipped documents.

Three kinds of check, all offline and deterministic:

- Engine answers: each `quality/cases/*.json` runs one engine function on fixed, made-up input and
  compares the answer with the approved one using autoevals' JSONDiff. Anything below 1.0 fails, so a
  change to any number, label or field is caught and has to be approved on purpose (`--bless`).
- Required sections: each document in `quality/gate.json` must have every heading it lists, scored
  with autoevals' ListContains (Levenshtein pairing).
- Honest numbers: every row of a results table must say Real or Simulated.
- Links (the README lint): every relative link and every repository path quoted in backticks in a listed
  document points at a file that exists, and a `#section` link at a real heading.

Every check needs a score of 1.0, so the scorers work as exact-match checks: the gate catches an unplanned change
to what it lists; it does not prove an answer is right or grade writing. Only autoevals' rule-based scorers are
used. Its model-graded scorers need an API key and send text to a model provider, so this module never imports
them (a test enforces that).
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from autoevals import JSONDiff, ListContains

from gtm.core.config import DEFAULT_CONFIG
from gtm.core.util import dump_json, write_text
from gtm.digest import friday_prep, report, sales_playbook
from gtm.experiments import stats

ROOT = Path(__file__).resolve().parents[2]
PASS = 1.0



def _digest_verdict(inp: Mapping[str, Any]) -> dict[str, Any]:
    """The Friday digest's judgement for one group of results, under the default promotion rules."""
    verdict, reason, used = friday_prep.verdict_for(
        inp["evidence"], inp.get("contradictions", []), inp["polarity"], inp["pattern_keys"],
        DEFAULT_CONFIG["promotion"], {}, None,
    )  # fmt: skip
    return {"verdict": verdict, "reason": reason, "built_from": [ev["decision_id"] for ev in used]}


def _playbook_lessons(inp: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What the sales playbook tells a new hire about each finished test: its section, advice and evidence."""
    found, _ = sales_playbook.lessons(inp["entries"], date.fromisoformat(inp["today"]), DEFAULT_CONFIG)
    return [{"section": x.kind, "advice": x.advice, "sure": x.sure, "avoid": x.avoid, "scope": x.scope,
             "facts": dict(x.facts)} for x in found]  # fmt: skip


# The engine functions a case may run. A new kind of output adds one line here and a case file.
# shortcut: the digest is gated on its verdicts (promote, hold, reject and why), not on a whole report.json built
# from a fixture workspace; revisit when a digest change slips past the verdict cases (rule Q5).
RUNNERS: dict[str, Callable[[Mapping[str, Any]], Any]] = {
    "stats.analyze": lambda inp: stats.analyze(**inp),
    "digest.verdict": _digest_verdict,
    "report.row": report.row,
    "sales_playbook.lessons": _playbook_lessons,
}

HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*\Z")
HONESTY_COLUMN = "real or simulated"
HONEST_LABELS = ("real", "simulated")
LINK = re.compile(r"\]\(([^)\s]+)\)")
REPO_PATH = re.compile(r"`((?:\.github|cli|docs|gtm|hooks|quality|scripts|skills|templates|tests)/[\w./*-]+)`")


class GateError(ValueError):
    pass


@dataclass(frozen=True)
class Check:
    name: str
    score: float
    detail: str = ""

    @property
    def passed(self) -> bool:
        return self.score >= PASS


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError(f"{path}: {exc}") from exc


def run_case(case: Mapping[str, Any]) -> Any:
    runner = RUNNERS.get(str(case.get("runs")))
    if runner is None:
        raise GateError(f"unknown engine function {case.get('runs')!r}; known: {', '.join(sorted(RUNNERS))}")
    # Round-trip through JSON so the answer compares in the form it is stored in (tuples become lists).
    return json.loads(dump_json(runner(case["input"])))


def check_case(path: Path) -> Check:
    case = _load(path)
    if not isinstance(case, dict) or not {"runs", "input", "expected"} <= case.keys():
        raise GateError(f"{path}: a case needs 'runs', 'input' and 'expected'")
    try:
        actual = run_case(case)
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, GateError):
            raise
        raise GateError(f"{path.name}: the engine refused the case's input ({type(exc).__name__}: {exc})") from exc
    # Every engine function is deterministic, so any difference from the approved answer is a change.
    # shortcut: exact match only, add a tolerance per case if an output may vary.
    score = float(JSONDiff()(output=actual, expected=case["expected"]).score or 0)
    detail = "" if score >= PASS else "answer changed from the approved one; if intended, run --bless and say why"
    return Check(f"engine: {path.stem}", score, detail)


def headings(text: str) -> list[str]:
    out, fenced = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and (m := HEADING.match(line)):
            out.append(m.group(1))
    return out


def check_sections(path: Path, required: Sequence[str]) -> Check:
    found = headings(path.read_text(encoding="utf-8"))
    score = float(ListContains(allow_extra_entities=True)(output=found, expected=list(required)).score or 0)
    missing = [s for s in required if s not in found]
    return Check(f"sections: {path.name}", score, f"missing: {'; '.join(missing)}" if missing else "")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def unlabeled_rows(text: str) -> list[str]:
    """Rows of every table with a 'Real or simulated' column whose cell doesn't start with Real or Simulated."""
    # A number in plain prose is left to the reviewer (rule H2).
    # shortcut: only "Real or simulated" tables are read, revisit if results appear in prose.
    bad: list[str] = []
    col: int | None = None
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            col = None
            continue
        cells = _cells(line)
        lowered = [c.lower() for c in cells]
        if HONESTY_COLUMN in lowered:
            col = lowered.index(HONESTY_COLUMN)
        elif col is not None and not set(line) <= set("|-: "):
            label = cells[col].strip("* ").lower() if col < len(cells) else ""
            if not label.startswith(HONEST_LABELS):
                bad.append(cells[0])
    return bad


def check_honesty(path: Path) -> Check:
    text = path.read_text(encoding="utf-8")
    if not re.search(r"^\s*\|.*\|\s*real or simulated\s*\|", text, flags=re.I | re.M):
        # Fails closed: removing or renaming the column must not switch the check off.
        return Check(f"honest numbers: {path.name}", 0.0, "no results table with a 'Real or simulated' column")
    bad = unlabeled_rows(text)
    detail = f"not marked Real or Simulated: {bad}" if bad else ""
    return Check(f"honest numbers: {path.name}", 0.0 if bad else PASS, detail)


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to hyphens."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def broken_links(path: Path, root: Path) -> list[str]:
    """Relative links and quoted repository paths in one document that point at nothing."""
    text = "\n".join(line for i, line in enumerate(re.split(r"^```.*$", path.read_text(encoding="utf-8"), flags=re.M))
                     if i % 2 == 0)  # fmt: skip
    bad: list[str] = []
    for target in LINK.findall(text):
        if re.match(r"[a-z][a-z0-9+.-]*:", target):  # https:, mailto: and other schemes are not files
            continue
        file_part, _, anchor = target.partition("#")
        dest = (path.parent / file_part).resolve() if file_part else path
        if not dest.exists() or (
            anchor and dest.suffix == ".md" and anchor not in {slug(h) for h in headings(dest.read_text("utf-8"))}
        ):
            bad.append(target)
    for quoted in REPO_PATH.findall(text):
        if not any(root.glob(quoted.rstrip("/"))):
            bad.append(quoted)
    return bad


def check_links(path: Path, root: Path) -> Check:
    bad = broken_links(path, root)
    return Check(f"links: {path.name}", 0.0 if bad else PASS, f"point at nothing: {bad}" if bad else "")


def _documents(config: Any) -> list[dict[str, Any]]:
    docs = config.get("documents") if isinstance(config, dict) else None
    if not isinstance(docs, list) or not all(
        isinstance(d, dict) and isinstance(d.get("path"), str) and isinstance(d.get("sections"), list) and d["sections"]
        for d in docs
    ):
        raise GateError("quality/gate.json: 'documents' must list {path, sections} with at least one section each")
    return docs


def run_gate(root: Path = ROOT) -> list[Check]:
    docs = _documents(_load(root / "quality" / "gate.json"))
    cases = sorted((root / "quality" / "cases").glob("*.json"))
    if not cases:
        raise GateError("no engine cases in quality/cases/")
    checks = [check_case(p) for p in cases]
    for doc in docs:
        path = root / doc["path"]
        if not path.is_file():
            checks.append(Check(f"document: {doc['path']}", 0.0, "file is missing"))
            continue
        checks.append(check_sections(path, doc["sections"]))
        checks.append(check_links(path, root))
        if doc.get("honest_numbers"):
            checks.append(check_honesty(path))
    return checks


def bless(path: Path) -> None:
    """Store the engine's current answer as the approved one. The pull request must say why it changed."""
    case = _load(path)
    case["expected"] = run_case(case)
    write_text(path, dump_json(case))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score engine answers and shipped documents; exit 1 if any check fails.")
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--bless", metavar="CASE", help="approve the current answer for quality/cases/CASE.json")
    args = ap.parse_args(argv)
    try:
        if args.bless:
            bless(args.root / "quality" / "cases" / f"{args.bless}.json")
            print(f"approved the current answer for {args.bless}; explain the change in the pull request")
            return 0
        checks = run_gate(args.root)
    except GateError as exc:
        print(f"quality gate: {exc}")
        return 2
    for c in checks:
        print(f"{'PASS' if c.passed else 'FAIL'}  {c.score:.3f}  {c.name}" + (f"  ({c.detail})" if c.detail else ""))
    failed = sum(not c.passed for c in checks)
    print(f"quality gate: {len(checks) - failed} of {len(checks)} checks passed")
    return 1 if failed else 0
