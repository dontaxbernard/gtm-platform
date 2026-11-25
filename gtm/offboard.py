"""Remove an offboarded client's evidence from the shared brain (spec §9.4 step 3).

Runs in the operator's personal gtm-review workspace, which holds `GTM_REF_SALT`, so the company's
`client_ref` can be computed (`gtm offboard <id>`, then `/gtm:offboard-client`). For every shared
lesson, pattern and anti-pattern it drops that client's evidence, recomputes the effect range, and
demotes entries that no longer meet the promotion bar:

- `active` universal → `segment` scope if the remaining evidence meets the segment bar;
- `active` → `candidate` otherwise;
- `candidate` or `active` with no evidence left → `deprecated`.

Shared playbooks lose the ref from `source.client_refs`; a playbook left with none is retired.
The summary contains `client_ref` only, never the client's identity.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from gtm import anonymize, promotion
from gtm.config import load_config
from gtm.index import write_index
from gtm.util import read_frontmatter, utcnow, write_frontmatter

ENTRY_DIRS = ("lessons", "patterns", "anti-patterns")


class OffboardError(ValueError):
    pass


def _remove_from_entry(path: Path, ref: str, promo: dict[str, Any], today: date) -> dict[str, Any] | None:
    data, body = read_frontmatter(path)
    evidence = list(data.get("evidence") or [])
    kept = [ev for ev in evidence if ev.get("client_ref") != ref]
    if len(kept) == len(evidence):
        return None
    change: dict[str, Any] = {
        "id": data.get("id"),
        "path": path.as_posix(),
        "removed": len(evidence) - len(kept),
        "status_before": data.get("status"),
        "scope_before": data.get("scope"),
    }
    data["evidence"] = kept
    rng = promotion.effect_range(kept)
    if rng is None:
        data.pop("effect_range_relative", None)
    else:
        data["effect_range_relative"] = rng
    if kept:
        data["confidence"] = promotion.weakest_confidence(kept)
    status = data.get("status")
    reason = None
    if not kept and status in {"active", "candidate"}:
        data["status"] = "deprecated"
        reason = "all supporting evidence was withdrawn when a client offboarded"
    elif status == "active":
        scope = str(data.get("scope", "segment"))
        if promotion.scope_problems(kept, scope, promo):
            if scope == "universal" and not promotion.scope_problems(kept, "segment", promo):
                data["scope"] = "segment"
            else:
                data["status"] = "candidate"
                reason = "remaining evidence no longer meets the promotion bar after a client offboarded"
    if reason and data["status"] == "deprecated":
        data["deprecation_reason"] = reason
    elif reason:
        # The lesson schema has no field for this; keep the note in the body.
        body = body.rstrip() + f"\n\n> Demoted to candidate on {today.isoformat()}: {reason}.\n"
    data["last_validated"] = today.isoformat()
    write_frontmatter(path, data, body)
    change.update(status_after=data.get("status"), scope_after=data.get("scope"), remaining=len(kept))
    return change


def _remove_from_playbook(path: Path, ref: str) -> dict[str, Any] | None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return None
    source = data.get("source") or {}
    refs = list(source.get("client_refs") or [])
    if ref not in refs:
        return None
    source["client_refs"] = [r for r in refs if r != ref]
    data["source"] = source
    before = data.get("status")
    if not source["client_refs"]:
        data["status"] = "retired"
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {"id": data.get("id"), "path": path.as_posix(), "status_before": before, "status_after": data.get("status")}


def remove_client(shared: Path, ref: str, today: date | None = None) -> dict[str, Any]:
    if not ref.startswith("c-") or len(ref) != 10:
        raise OffboardError(f"'{ref}' is not a client_ref")
    today = today or utcnow().date()
    promo = load_config(shared)["promotion"]
    entries = []
    for d in ENTRY_DIRS:
        for path in sorted((shared / d).glob("*.md")):
            change = _remove_from_entry(path, ref, promo, today)
            if change:
                change["path"] = path.relative_to(shared).as_posix()
                entries.append(change)
    playbooks = []
    for path in sorted((shared / "playbooks").rglob("*.y*ml")):
        change = _remove_from_playbook(path, ref)
        if change:
            change["path"] = path.relative_to(shared).as_posix()
            playbooks.append(change)
    write_index(shared)
    demoted = [e for e in entries if (e["status_before"], e["scope_before"]) != (e["status_after"], e["scope_after"])]
    return {
        "client_ref": ref,
        "date": today.isoformat(),
        "entries_changed": len(entries),
        "entries_demoted": len(demoted),
        "playbooks_changed": len(playbooks),
        "entries": entries,
        "playbooks": playbooks,
    }


def render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Offboarding evidence removal ({summary['date']})",
        "",
        f"- client_ref: `{summary['client_ref']}`",
        f"- Entries changed: {summary['entries_changed']}; demoted: {summary['entries_demoted']}; "
        f"playbooks changed: {summary['playbooks_changed']}",
        "",
    ]
    if summary["entries"]:
        lines += ["| Entry | Evidence removed | Remaining | Status | Scope |", "|---|---|---|---|---|"]
        for e in summary["entries"]:
            lines.append(
                f"| {e['id']} | {e['removed']} | {e['remaining']} | {e['status_before']} → {e['status_after']} "
                f"| {e['scope_before']} → {e['scope_after']} |"
            )
        lines.append("")
    for p in summary["playbooks"]:
        lines.append(f"- Playbook {p['id']}: {p['status_before']} → {p['status_after']}")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Remove an offboarded client's evidence from the shared brain.")
    ap.add_argument("--shared", default="shared", type=Path, help="gtm-shared-brain checkout")
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--client-id", help="client id; the ref is computed with $GTM_REF_SALT")
    who.add_argument("--client-ref", help="precomputed client_ref (c-xxxxxxxx)")
    ap.add_argument("--summary-json", type=Path, help="write the summary as JSON here")
    ap.add_argument("--summary-md", type=Path, help="write the summary as Markdown here")
    args = ap.parse_args(argv)
    try:
        ref = args.client_ref or anonymize.client_ref(args.client_id)
        summary = remove_client(args.shared, ref)
    except (OffboardError, anonymize.AnonymizeError) as exc:
        print(f"offboard_evidence: {exc}", file=sys.stderr)
        return 2
    if args.summary_json:
        args.summary_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    md = render_markdown(summary)
    if args.summary_md:
        args.summary_md.write_text(md, encoding="utf-8")
    print(md, end="")
    return 0
