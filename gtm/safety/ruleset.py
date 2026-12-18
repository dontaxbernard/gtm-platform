"""Ruleset drift: `main` must require the checks this repository's standards depend on.

The hard gates (100% coverage, the quality gate, the security scan, the description check) bind only while their
CI checks are required on `main`. That setting lives in GitHub, outside the code, so it can drift without a pull
request. Two halves:

1. `REQUIRED_CHECKS` names real checks: each is a job some workflow in `.github/workflows/` produces
   (`tests/test_ruleset.py`, offline, on every pull request).
2. `main`'s live rules require every one of them, and nothing no workflow produces (a required check that never
   reports blocks every merge). The "branch rules" CI job (`.github/workflows/branch-rules.yml`) reads them with
   `gh api repos/<repo>/rules/branches/main` and passes the answer to `scripts/check_ruleset.py`.

shortcut: runs on pull requests and pushes to main, not on a schedule (an unattended run may not use the GitHub
token, rule 2 of gtm/safety/workflows.py), so drift between pull requests shows at the next one; revisit if a
setting change ever needs catching the same day.
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
# Changing this list is an owner decision in a reviewed pull request, together with main's ruleset.
REQUIRED_CHECKS = (
    "test (py3.11)",
    "test (py3.12)",
    "test (py3.13)",
    "quality gate",
    "build plugin",
    "security scan",
    "pull request description",
    "branch rules",
)
MATRIX_REF = re.compile(r"\$\{\{\s*matrix\.([A-Za-z_][\w-]*)\s*\}\}")


class RulesetError(ValueError):
    pass


def _job_names(key: str, job: Mapping[str, Any]) -> set[str]:
    """The check names one job reports: its `name:` (or key), once per matrix value it uses."""
    name = str(job.get("name") or key)
    used = sorted(set(MATRIX_REF.findall(name)))
    if not used:
        return {name}
    matrix = (job.get("strategy") or {}).get("matrix") or {}
    values: list[list[Any]] = []
    for k in used:
        value = matrix.get(k)
        if not (isinstance(value, list) and value):
            raise RulesetError(f"job {key}: its name uses a matrix value this check can't expand")
        values.append(value)
    parts = MATRIX_REF.split(name)  # literal, key, literal, key, ..., literal
    out: set[str] = set()
    for combo in itertools.product(*values):
        lookup = dict(zip(used, (str(v) for v in combo), strict=True))
        out.add("".join(lookup[p] if i % 2 else p for i, p in enumerate(parts)))
    return out


def _on_pull_requests(doc: dict[Any, Any]) -> bool:
    on = doc.get("on", doc.get(True))  # YAML 1.1 reads a bare `on:` key as true
    triggers = {on} if isinstance(on, str) else set(on) if isinstance(on, (list, dict)) else set()
    return bool(triggers & {"pull_request", "pull_request_target"})


def workflow_checks(directory: Path) -> set[str]:
    """Every check name a pull request can get from the workflows in `directory` (a job that runs only on a
    schedule or a push never reports on a pull request, so requiring it would block every merge). Unreadable files
    fail closed."""
    files = sorted([*directory.glob("*.yml"), *directory.glob("*.yaml")]) if directory.is_dir() else []
    if not files:
        raise RulesetError(f"{directory}: no workflow files found")
    names: set[str] = set()
    for path in files:
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise RulesetError(f"{path.name}: can't be read ({type(exc).__name__})") from exc
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        if not isinstance(jobs, dict):
            raise RulesetError(f"{path.name}: has no jobs")
        if not _on_pull_requests(doc):
            continue
        for key, job in jobs.items():
            if isinstance(job, dict):
                names |= _job_names(str(key), job)
    return names


def required_by_rules(rules: Any) -> set[str]:
    """The check names `GET /repos/{repo}/rules/branches/main` says are required."""
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        raise RulesetError("the rules answer is not a list of rules (GitHub's reply changed, or the call failed)")
    out: set[str] = set()
    for rule in rules:
        if rule.get("type") == "required_status_checks":
            for check in (rule.get("parameters") or {}).get("required_status_checks") or []:
                if isinstance(check, dict) and isinstance(check.get("context"), str):
                    out.add(check["context"])
    return out


def check_ruleset(rules: Any, produced: set[str]) -> list[str]:
    required = required_by_rules(rules)
    problems = [f"main's rules don't require the check '{c}'" for c in REQUIRED_CHECKS if c not in required]
    problems += [f"main's rules require '{c}', which no workflow reports on a pull request, so every merge would"
                 " wait on it"
                 for c in sorted(required - produced)]  # fmt: skip
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="check_ruleset.py", description="Check main's live branch rules against the required checks."
    )
    ap.add_argument("rules", type=Path, help="JSON from: gh api repos/OWNER/REPO/rules/branches/main")
    ap.add_argument("--workflows", type=Path, default=ROOT / ".github" / "workflows")
    args = ap.parse_args(argv)
    try:
        try:
            rules = json.loads(args.rules.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise RulesetError(f"{args.rules.name}: can't be read as JSON ({type(exc).__name__})") from exc
        problems = check_ruleset(rules, workflow_checks(args.workflows))
    except RulesetError as exc:
        print(f"branch rules: {exc}", file=sys.stderr)
        return 2
    for p in problems:
        print(f"branch rules: {p}")
    if problems:
        print("branch rules: fix it in GitHub (Settings, Rules, Rulesets, the ruleset for main, Require status "
              "checks to pass). On GitHub Free a private repository's rules aren't enforced; this check reports "
              "what GitHub says is enforced.")
        return 1
    print(f"branch rules: main requires all {len(REQUIRED_CHECKS)} checks")
    return 0
