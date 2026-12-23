"""The weekly review's deterministic half (spec §10.2): read concluded experiments, group the evidence,
assign promotion verdicts, measure lesson efficacy, and write `report.json`.

Only companies whose registry entry is `active` with `"share_lessons": true` are read. Companies appear
only as their `client_ref`. The same workspace and the same date give byte-identical output.

`apply()` turns a report into file changes in the shared brain:
- `mode="review"` (the operator's Friday review): new and updated lessons and anti-patterns with
  `TODO(review)` text for the reviewer to write, efficacy, deprecations, review dates, playbook drafts,
  and the no-op review log when there is nothing to do.
- `mode="loop"` (the automated learning loop): only what needs no judgement and adds nothing new:
  efficacy figures, deprecating lessons that hurt or are contradicted by high-confidence evidence, and
  refreshing the review date of lessons that are still supported.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from gtm.brain import index as gindex
from gtm.core.config import load_config
from gtm.core.util import (
    SEGMENT_DIMENSIONS,
    dump_json,
    dump_yaml,
    load_yaml,
    normalize_segment,
    parse_ts,
    read_frontmatter,
    read_json,
    render_frontmatter,
    write_text,
)
from gtm.experiments import efficacy, prereg, promotion, stats
from gtm.safety import anonymize, compliance

SCHEMA_VERSION = 1
TODO = "TODO(review)"
EXPERIMENTS = {"ab_test", "multivariate"}
VALIDATION_ORDER = ("leading", "meetings", "pipeline", "revenue")
ENTRY_DIRS = {"positive": "lessons", "negative": "anti-patterns"}
ENTRY_PREFIX = {"positive": "les", "negative": "anti"}
LIVE_STATUSES = {"candidate", "active", "seed"}
REVIEW_LOG_NAME = r"^\d{4}-\d{2}-\d{2}\.md\Z"


class PrepError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


@dataclass
class Company:
    client_id: str
    client_ref: str
    root: Path
    client: dict[str, Any]
    decisions: list[dict[str, Any]] = field(default_factory=list)
    winners: dict[str, dict[str, Any]] = field(default_factory=dict)
    anti_patterns: dict[str, dict[str, Any]] = field(default_factory=dict)


def workspace_dir(workspace: Path, client_id: str, clients: Path | None = None) -> Path | None:
    for name in (f"gtm-client-{client_id}", client_id):
        candidate = (clients or workspace / "clients") / name
        if (candidate / "client.json").is_file():
            return candidate
    return None


def _ref(entry: Mapping[str, Any]) -> str:
    ref = entry.get("client_ref")
    if not ref and entry.get("former_refs"):
        # Onboarded again: its code is random and recorded. Deriving one would give back the departed code.
        raise PrepError(f"the registry entry for '{entry['id']}' lost its client_ref; restore it from git history")
    return str(ref) if ref else anonymize.client_ref(str(entry["id"]))


def _frontmatters(folder: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        try:
            out.append(read_frontmatter(path)[0])
        except (OSError, ValueError):
            continue
    return out


def _locked_after(d: Mapping[str, Any], since: datetime) -> bool:
    """True if the test was locked at or after ``since``. A test with no lock time is never read."""
    locked = (d.get("prereg") or {}).get("locked_at")
    return bool(locked) and parse_ts(str(locked)) >= since


def load_companies(workspace: Path, clients: Path | None = None) -> tuple[list[Company], int]:
    """(contributing companies, count of active companies that did not opt in)."""
    registry_path = workspace / "registry" / "clients.json"
    if not registry_path.is_file():
        raise PrepError(f"no registry at {registry_path}")
    registry = read_json(registry_path)
    companies: list[Company] = []
    skipped = 0
    for entry in sorted(registry.get("clients", []), key=lambda e: str(e.get("id"))):
        if entry.get("status") != "active":
            continue
        if not entry.get("share_lessons"):
            skipped += 1
            continue
        root = workspace_dir(workspace, str(entry["id"]), clients)
        if root is None:
            where = clients or workspace / "clients"
            raise PrepError(f"'{entry['id']}' shares lessons but its workspace is not under {where}")
        company = Company(str(entry["id"]), _ref(entry), root, read_json(root / "client.json"))
        company.decisions = sorted(_frontmatters(root / "decisions"), key=lambda d: str(d.get("id")))
        if since := entry.get("onboarded_at"):
            # Onboarded again after leaving: a clean start, so tests from the earlier time are never read.
            company.decisions = [d for d in company.decisions if _locked_after(d, parse_ts(str(since)))]
        company.winners = {str(w.get("decision_ref")): w for w in _frontmatters(root / "winners")}
        company.anti_patterns = {str(a.get("decision_ref")): a for a in _frontmatters(root / "anti-patterns")}
        companies.append(company)
    return companies, skipped


@dataclass
class SharedEntry:
    path: Path
    data: dict[str, Any]
    body: str

    @property
    def key(self) -> str:
        return group_key(
            str(self.data.get("channel")), self.data.get("pattern_keys") or [], str(self.data.get("polarity"))
        )


def load_shared_entries(shared: Path) -> list[SharedEntry]:
    out = []
    for top in ("lessons", "patterns", "anti-patterns"):
        for path in sorted((shared / top).glob("*.md")) if (shared / top).is_dir() else []:
            data, body = read_frontmatter(path)
            out.append(SharedEntry(path, data, body))
    return out


def last_review(shared: Path) -> str | None:
    folder = shared / "review-log"
    names = sorted(p.stem for p in folder.glob("*.md") if re.match(REVIEW_LOG_NAME, p.name)) if folder.is_dir() else []
    return names[-1] if names else None


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #


def group_key(channel: str, pattern_keys: Iterable[str], polarity: str) -> str:
    return f"{channel}|{'+'.join(sorted(set(pattern_keys)))}|{polarity}"


def _single(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value.lower()
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
        return value[0].lower()
    return None


def sample_unit(d: Mapping[str, Any]) -> str:
    """What a test's sample is counted in: delivered emails, accepted LinkedIn requests or phone connects."""
    metric = str((d.get("prereg") or {}).get("primary_metric"))
    return stats.METRICS.get(metric, stats.METRICS["positive_reply_rate"]).denominator


def _smallest_arm(d: Mapping[str, Any]) -> int | None:
    per_arm = ((d.get("results") or {}).get("per_arm") or {}).values()
    counts = [int(a.get(sample_unit(d), 0)) for a in per_arm if isinstance(a, dict)]
    return min(counts) if counts else None


def evidence_for(company: Company, d: Mapping[str, Any]) -> dict[str, Any] | None:
    """One concluded experiment as review evidence, or None if it can't be evidence."""
    if d.get("status") != "concluded" or d.get("type") not in EXPERIMENTS:
        return None
    results = d.get("results") or {}
    outcome = results.get("outcome")
    if outcome not in stats.OUTCOMES:
        return None
    pre = d.get("prereg") or {}
    lift = results.get("lift") or {}
    segment = dict(pre.get("segment") or {})
    vertical = _single(segment.get("vertical")) or _single((company.client.get("segment") or {}).get("verticals"))
    winner = company.winners.get(str(d.get("id"))) or {}
    anti = company.anti_patterns.get(str(d.get("id"))) or {}
    why = winner.get("why_it_won") or {}
    return {
        "client_ref": company.client_ref,
        "decision_id": str(d.get("id")),
        "channel": str(d.get("channel")),
        "pattern_keys": sorted(set(pre.get("pattern_keys") or [])),
        "outcome": outcome,
        "relative_lift": lift.get("relative"),
        "ci95_relative": lift.get("ci95_relative"),
        "delivered_per_arm": _smallest_arm(d),  # on LinkedIn and phone, accepted requests or connects
        "confidence": str(results.get("confidence", "insufficient")),
        "provenance": str(d.get("provenance") or "manual"),
        "verified": bool(d.get("verified_by")),
        "validation_level": str(results.get("validation_level") or "leading"),
        "guardrails_ok": bool(results.get("guardrails_ok", True)),
        "guardrails_not_measured": list(results.get("guardrails_not_measured") or []),
        "vertical": vertical,
        "segment": segment,
        "offer_type": company.client.get("offer_type"),
        "concluded_at": str(d.get("concluded_at") or ""),
        "why_it_won": ({k: why.get(k) for k in ("mechanism", "falsifier", "boundary")} if why else None),
        "failure_mode": anti.get("failure_mode"),
        "suspected_cause": anti.get("suspected_cause"),
        "do_instead": anti.get("do_instead"),
    }


def lesson_evidence(ev: Mapping[str, Any]) -> dict[str, Any]:
    """The subset of an evidence item stored in a shared entry (lesson schema)."""
    out: dict[str, Any] = {
        "client_ref": ev["client_ref"],
        "decision_id": ev["decision_id"],
        "relative_lift": ev.get("relative_lift"),
    }
    if isinstance(ev.get("ci95_relative"), list):
        out["ci95_relative"] = ev["ci95_relative"]
    if isinstance(ev.get("delivered_per_arm"), int):
        out["delivered_per_arm"] = ev["delivered_per_arm"]
    out["confidence"] = ev["confidence"]
    out["provenance"] = ev["provenance"]
    if ev.get("vertical"):
        out["vertical"] = ev["vertical"]
    if ev.get("outcome"):
        out["outcome"] = ev["outcome"]
    return out


def applies_to(evidence: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    merged: dict[str, set[str]] = {}
    for ev in evidence:
        seg = dict(ev.get("segment") or {})
        if ev.get("offer_type") and "offer_type" not in seg:
            seg["offer_type"] = ev["offer_type"]
        if ev.get("vertical") and "vertical" not in seg:
            seg["vertical"] = ev["vertical"]
        for dim, values in normalize_segment(seg).items():
            merged.setdefault(dim, set()).update(values)
    return {dim: sorted(merged[dim]) for dim in SEGMENT_DIMENSIONS if merged.get(dim)}


# --------------------------------------------------------------------------- #
# Verdicts
# --------------------------------------------------------------------------- #


def verdict_for(
    evidence: Sequence[Mapping[str, Any]],
    contradictions: Sequence[Mapping[str, Any]],
    polarity: str,
    pattern_keys: Sequence[str],
    promo: Mapping[str, Any],
    banned: Mapping[str, str],
    taxonomy: set[str] | None,
) -> tuple[str, str | None, list[Mapping[str, Any]]]:
    """(verdict, reason code, the evidence the entry is built from)."""
    if compliance.check_pattern_keys(list(pattern_keys), banned, taxonomy):
        return "reject", "banned_pattern", list(evidence)
    if not evidence:
        return "reject", "self_conflicted", []
    if any(c.get("confidence") == "high" for c in contradictions):
        return "reject", "high_contradiction", list(evidence)
    if polarity == "positive" and any(not ev.get("guardrails_ok", True) for ev in evidence):
        return "reject", "guardrail_failures", list(evidence)
    good = promotion.qualifying(evidence, promo)
    if not good:
        weak = [ev for ev in evidence if ev.get("provenance") == "manual" and not ev.get("verified")]
        return (
            "reject",
            "manual_unverified" if weak and len(weak) == len(evidence) else "below_min_confidence",
            list(evidence),
        )
    floor = str(promo.get("min_confidence", "medium"))
    if any(stats.confidence_at_least(str(c.get("confidence")), floor) for c in contradictions):
        return "candidate", "contested", list(evidence)
    universal = promotion.scope_problems(good, "universal", promo, polarity)
    if not universal:
        return "promote_universal", None, good
    if not promotion.scope_problems(good, "segment", promo, polarity):
        if not any("effect sizes differ" in p for p in universal):
            return "promote_segment", None, good
        # Effects too far apart to generalize: keep only the verticals that clear the segment bar on their own.
        need = int(promo.get("min_clients_segment", 2))
        keep = {
            v
            for v in promotion.distinct_verticals(good)
            if len(promotion.distinct_clients([ev for ev in good if str(ev.get("vertical")).lower() == v])) >= need
        }
        narrowed = [ev for ev in good if str(ev.get("vertical")).lower() in keep]
        if narrowed:
            return "promote_segment", "heterogeneous_effect", narrowed
        return "candidate", "heterogeneous_effect", list(evidence)
    signs = {promotion.direction(ev) for ev in evidence}
    if {1, -1} <= signs:
        return "reject", "mixed_direction", list(evidence)
    return "candidate", "single_client", list(evidence)


def _weakest_level(evidence: Sequence[Mapping[str, Any]]) -> str:
    levels = [str(ev.get("validation_level") or "leading") for ev in evidence]
    known = [lv for lv in levels if lv in VALIDATION_ORDER]
    return min(known, key=VALIDATION_ORDER.index) if known else "leading"


def entry_id(key: str, polarity: str, pattern_keys: Sequence[str], today: date) -> str:
    slug = "-".join(k.replace(".", "-").replace("_", "-") for k in sorted(pattern_keys))[:48].strip("-")
    digest = hashlib.sha256(key.encode()).hexdigest()[:4]
    return f"{ENTRY_PREFIX[polarity]}-{today.strftime('%Y%m%d')}-{slug}-{digest}"


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #


def build_report(
    workspace: Path,
    today: date,
    *,
    audit: Path | None = None,
    plugin_data: Path | None = None,
    clients: Path | None = None,
) -> dict[str, Any]:
    shared = workspace / "shared"
    if not (shared / "config" / "gtm.json").is_file():
        raise PrepError(f"no shared brain at {shared}")
    config = load_config(shared)
    promo = config["promotion"]
    banned = compliance.load_banned(shared)
    taxonomy = compliance.load_taxonomy_keys(shared)
    companies, skipped = load_companies(workspace, clients)
    entries = load_shared_entries(shared)
    by_key: dict[str, SharedEntry] = {}
    for e in entries:
        if e.data.get("status") in LIVE_STATUSES:
            by_key.setdefault(e.key, e)

    # Evidence from every concluded experiment of every contributing company.
    evidence: list[dict[str, Any]] = []
    for company in companies:
        for d in company.decisions:
            ev = evidence_for(company, d)
            if ev is not None and ev["pattern_keys"]:
                evidence.append(ev)
    by_group: dict[str, list[dict[str, Any]]] = {}
    for ev in evidence:
        if ev["outcome"] == "inconclusive":
            continue
        polarity = "positive" if ev["outcome"] == "win" else "negative"
        by_group.setdefault(group_key(ev["channel"], ev["pattern_keys"], polarity), []).append(ev)

    groups: list[dict[str, Any]] = []
    for key in sorted(by_group):
        channel, keys_text, polarity = key.split("|")
        pattern_keys = keys_text.split("+")
        fresh = by_group[key]
        existing = by_key.get(key)
        known = (
            {str(x.get("decision_id")): x.get("confidence") for x in (existing.data.get("evidence") or [])}
            if existing
            else {}
        )
        # A listed result whose confidence rose since (a re-check, or numbers verified by a second person) is new
        # again. A drop is not new evidence: counting it would mark a weakened lesson as freshly supported.
        # shortcut: a drop is not shown anywhere yet; add a "weakened" signal if a rejudge ever lowers one.
        new = [
            ev for ev in fresh if ev["decision_id"] not in known or _rose(known[ev["decision_id"]], ev["confidence"])
        ]
        # Evidence already in the entry (possibly from companies no longer read) counts too.
        carried = (
            [
                {**x, "validation_level": existing.data.get("validation_level"), "guardrails_ok": True, "segment": {}}
                for x in (existing.data.get("evidence") or [])
                if str(x.get("decision_id")) not in {ev["decision_id"] for ev in fresh}
            ]
            if existing
            else []
        )
        all_ev = sorted(carried + fresh, key=lambda ev: (str(ev["client_ref"]), str(ev["decision_id"])))
        opposite = "negative" if polarity == "positive" else "positive"
        opposite_key = group_key(channel, pattern_keys, opposite)
        against = list(by_group.get(opposite_key, []))
        # A live entry pointing the other way counts against this group, even from companies no longer read.
        if opposite_key in by_key:
            seen = {ev["decision_id"] for ev in against}
            against += [x for x in by_key[opposite_key].data.get("evidence") or [] if x.get("decision_id") not in seen]
        # A company whose own results point both ways on this idea, the other way at the promotion floor or
        # above, supports neither side; its results still count against both. A weak result elsewhere is no veto.
        floor = str(promo.get("min_confidence", "medium"))
        strong_against = [ev for ev in against if stats.confidence_at_least(str(ev.get("confidence")), floor)]
        both = {str(ev["client_ref"]) for ev in all_ev} & {str(ev.get("client_ref")) for ev in strong_against}
        counted = [ev for ev in all_ev if str(ev["client_ref"]) not in both]
        # Results an entry already lists in contradicted_by count against it only while it is on hold: once
        # the hold is released, or a reviewer sets the entry active again, those results have been ruled on.
        excused = set()
        if existing and not _on_hold(existing.data):
            excused = {str(x) for x in existing.data.get("contradicted_by") or []}
        contradictions = [
            {"client_ref": ev["client_ref"], "decision_id": ev["decision_id"], "confidence": ev["confidence"]}
            for ev in against
        ]
        live = [c for c in contradictions if str(c["decision_id"]) not in excused or c["confidence"] == "high"]
        verdict, reason, used = verdict_for(counted, live, polarity, pattern_keys, promo, banned, taxonomy)
        strong = {str(ev["decision_id"]) for ev in strong_against} - excused
        contested_by = sorted(strong) if reason in {"contested", "self_conflicted"} else []
        if existing and existing.data.get("status") == "active" and verdict == "candidate" and reason != "contested":
            verdict, reason = "candidate", "single_client"
        entry = existing.data if existing else None
        path = (
            existing.path
            if existing
            else shared / ENTRY_DIRS[polarity] / f"{entry_id(key, polarity, pattern_keys, today)}.md"
        )
        groups.append(
            {
                "key": key,
                "channel": channel,
                "pattern_keys": pattern_keys,
                "polarity": polarity,
                "verdict": verdict,
                "reason": reason,
                "new_evidence": len(new),
                "client_count": len(promotion.distinct_clients(counted)),
                "vertical_count": len(promotion.distinct_verticals(counted)),
                "verticals": sorted(promotion.distinct_verticals(counted)),
                "applies_to": applies_to(used),
                "direction_agreement": _agreement(all_ev, polarity),
                "confidence_distribution": {
                    c: sum(1 for ev in all_ev if ev["confidence"] == c) for c in stats.CONFIDENCE_ORDER
                },
                "effect_range_relative": promotion.effect_range(used),
                "effect_ratio": promotion.effect_ratio(used),
                "guardrail_failures": sum(1 for ev in all_ev if not ev.get("guardrails_ok", True)),
                "provenance_mix": {p: sum(1 for ev in all_ev if ev.get("provenance") == p) for p in ("api", "manual")},
                "validation_level": _weakest_level(used),
                "contradictions": contradictions,
                "contested_by": contested_by,
                "self_conflicted_clients": sorted(both),
                "opposite_entry": by_key[opposite_key].data.get("id") if opposite_key in by_key else None,
                "existing_entry": entry.get("id") if entry else None,
                "existing_status": entry.get("status") if entry else None,
                "entry_path": path.relative_to(workspace).as_posix(),
                "used_decisions": sorted(str(ev["decision_id"]) for ev in used),
                "evidence": [_report_evidence(ev) for ev in all_ev],
            }
        )

    # Efficacy of every measured lesson, over every contributing company's concluded tests.
    tests = [
        rec
        for company in companies
        for d in company.decisions
        if (rec := efficacy.record_from_decision(d, company.client_ref, str(promo["min_confidence"]))) is not None
    ]
    measured = [e.data for e in entries]
    eff_rows = []
    for result in efficacy.evaluate_all(measured, tests, config):
        lesson = next(e.data for e in entries if e.data.get("id") == result.lesson_id)
        previous = (lesson.get("efficacy") or {}).get("status")
        eff_rows.append(
            {
                "lesson_id": result.lesson_id,
                **result.efficacy,
                "previous_status": previous,
                "proposal": result.proposal["action"] if result.proposal else None,
                "reason": result.proposal["reason"] if result.proposal else None,
            }
        )

    # Lessons whose review date has passed.
    contradicted = {
        g["existing_entry"]: g for g in groups if g["existing_entry"] and g["reason"] == "high_contradiction"
    }
    supported_ids = {
        g["existing_entry"] for g in groups if g["existing_entry"] and g["new_evidence"] and g["verdict"] != "reject"
    }
    helping = {row["lesson_id"] for row in eff_rows if row["status"] == "helping"}
    due = []
    for e in entries:
        review_by = e.data.get("review_by")
        if (
            e.data.get("status") not in LIVE_STATUSES
            or not isinstance(review_by, str)
            or review_by >= today.isoformat()
        ):
            continue
        lid = e.data.get("id")
        if lid in contradicted:
            due.append({"lesson_id": lid, "review_by": review_by, "supported": False, "reason": "contradicted"})
        elif lid in supported_ids:
            due.append({"lesson_id": lid, "review_by": review_by, "supported": True, "reason": "new_evidence"})
        elif lid in helping:
            due.append({"lesson_id": lid, "review_by": review_by, "supported": True, "reason": "efficacy_helping"})
        else:
            due.append({"lesson_id": lid, "review_by": review_by, "supported": False, "reason": "no_new_evidence"})

    deprecations = []
    for row in eff_rows:
        if row["proposal"] == "deprecate":
            deprecations.append({"lesson_id": row["lesson_id"], "reason": row["reason"], "contradicted_by": []})
    for lid, g in sorted(contradicted.items()):
        status = next((e.data.get("status") for e in entries if e.data.get("id") == lid), None)
        if status in {"active", "candidate"} and lid not in {d["lesson_id"] for d in deprecations}:
            high = [c["decision_id"] for c in g["contradictions"] if c["confidence"] == "high"]
            deprecations.append(
                {
                    "lesson_id": lid,
                    "reason": f"contradicted by high-confidence evidence ({', '.join(high)})",
                    "contradicted_by": high,
                }
            )
    # A live entry whose opposite group has high-confidence evidence is contradicted even when its own
    # group had no new evidence this week.
    for e in entries:
        lid = e.data.get("id")
        if e.data.get("status") not in {"active", "candidate"} or lid in {d["lesson_id"] for d in deprecations}:
            continue
        opposite = "negative" if e.data.get("polarity") == "positive" else "positive"
        against = by_group.get(group_key(str(e.data.get("channel")), e.data.get("pattern_keys") or [], opposite), [])
        high = sorted(ev["decision_id"] for ev in against if ev["confidence"] == "high")
        if high:
            deprecations.append(
                {
                    "lesson_id": lid,
                    "reason": f"contradicted by high-confidence evidence ({', '.join(high)})",
                    "contradicted_by": high,
                }
            )

    # Contested: evidence at or above the promotion floor points both ways. Hold every active entry on
    # either side as a candidate until a person decides; neither is served as settled.
    gone = {d["lesson_id"] for d in deprecations}
    status_of = {e.data.get("id"): e.data.get("status") for e in entries}
    # Results already in an entry's contradicted_by were seen; a reviewer who set it active again has ruled on them.
    seen_by = {e.data.get("id"): set(e.data.get("contradicted_by") or []) for e in entries}
    holds: dict[str, set[str]] = {}
    for g in groups:
        # A self-conflicted group is held too: an active entry whose every supporter now points both ways.
        if g["reason"] not in {"contested", "self_conflicted"}:
            continue
        for lid, by in ((g["existing_entry"], set(g["contested_by"])), (g["opposite_entry"], set(g["used_decisions"]))):
            if lid and by - seen_by.get(lid, set()) and status_of.get(lid) == "active" and lid not in gone:
                holds.setdefault(str(lid), set()).update(by)
    hold_days = int(config["hold_days"])
    until = (today + timedelta(days=hold_days)).isoformat()
    held = [
        {
            "lesson_id": lid,
            "reason": f"contested by evidence pointing the other way ({', '.join(sorted(by))})",
            "contradicted_by": sorted(by),
            "until": until,
        }
        for lid, by in sorted(holds.items())
    ]
    hold_reviews = _hold_reviews(entries, by_group, by_key, promo, today, hold_days)

    playbooks = _playbooks(companies, groups, shared, workspace) if clients is None else []
    ops = _ops_metrics(companies, audit, plugin_data)
    changed_efficacy = any(row["status"] != row["previous_status"] for row in eff_rows)
    actionable = [g for g in groups if g["new_evidence"] and g["verdict"] != "reject"]
    noop = not (actionable or due or deprecations or held or hold_reviews or changed_efficacy or playbooks)
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_for": today.isoformat(),
        "since": last_review(shared),
        "shared_version": (shared / "VERSION").read_text(encoding="utf-8").strip()
        if (shared / "VERSION").is_file()
        else None,
        "noop": noop,
        "noop_reason": "no new concluded evidence and nothing due for review" if noop else None,
        "contributing_clients": sorted(c.client_ref for c in companies),
        "skipped_clients": skipped,
        "groups": groups,
        "efficacy": eff_rows,
        "deprecations": sorted(deprecations, key=lambda d: str(d["lesson_id"])),
        "held": held,
        "hold_reviews": hold_reviews,
        "due_for_review": sorted(due, key=lambda d: str(d["lesson_id"])),
        "playbooks": playbooks,
        "ops_metrics": ops,
        "version_bump": _version_bump(groups, [*deprecations, *held, *hold_reviews], due, changed_efficacy, noop),
    }
    return report


def _rose(stored: Any, now: str) -> bool:
    """True if `now` is a higher confidence than `stored`; an unknown stored value never counts as a rise."""
    order = stats.CONFIDENCE_ORDER
    return stored in order and order.index(now) > order.index(stored)


def _on_hold(data: Mapping[str, Any]) -> bool:
    return data.get("status") == "candidate" and isinstance(data.get("hold"), dict)


def _hold_reviews(
    entries: Sequence[SharedEntry],
    by_group: Mapping[str, Sequence[Mapping[str, Any]]],
    by_key: Mapping[str, SharedEntry],
    promo: Mapping[str, Any],
    today: date,
    hold_days: int,
) -> list[dict[str, Any]]:
    """What happens to each hold this week.

    One company's result at the promotion floor is enough to start a hold, which runs out on its `until`
    date. A new result pointing the other way during the hold `extend`s it once: `hold_days` from that
    week, but never past twice `hold_days` from the start. While at least `min_clients_segment` companies
    point the other way it is `sustain`ed (kept past `until`, until a person decides); if it drops below
    that it is `unsustain`ed and runs out on its date. A hold that runs out is `release`d, so one noisy
    company can't freeze a lesson for good.
    """
    days = int(hold_days)
    floor = str(promo.get("min_confidence", "medium"))
    need = int(promo.get("min_clients_segment", 2))
    out: list[dict[str, Any]] = []
    for e in entries:
        if not _on_hold(e.data):
            continue
        hold = e.data["hold"]
        opposite = "negative" if e.data.get("polarity") == "positive" else "positive"
        opp = group_key(str(e.data.get("channel")), e.data.get("pattern_keys") or [], opposite)
        against = list(by_group.get(opp, []))
        if opp in by_key:
            seen = {ev["decision_id"] for ev in against}
            against += [x for x in by_key[opp].data.get("evidence") or [] if x.get("decision_id") not in seen]
        # Results released from an earlier hold were ruled on: they don't count towards this one.
        ruled = {str(x) for x in e.data.get("contradicted_by") or []} - {str(x) for x in hold.get("by") or []}
        strong = [
            ev
            for ev in against
            if stats.confidence_at_least(str(ev.get("confidence")), floor) and str(ev["decision_id"]) not in ruled
        ]
        ids = sorted({str(ev["decision_id"]) for ev in strong} | set(hold.get("by") or []))
        companies = len({str(ev.get("client_ref")) for ev in strong})
        new = set(ids) - set(hold.get("by") or [])
        cap = (date.fromisoformat(str(hold["since"])) + timedelta(days=2 * days)).isoformat()
        until_now = str(hold.get("until"))
        if companies >= need:
            action = None if hold.get("sustained") else "sustain"
        elif new and not hold.get("extended") and until_now > today.isoformat():
            action = "extend"  # backed up by a new result during the hold: once, capped
            until_now = min((today + timedelta(days=days)).isoformat(), cap)
        elif until_now <= today.isoformat():
            action = "release"
        elif hold.get("sustained"):
            action = "unsustain"  # lost its second company: back to running out on its date
        else:
            action = None
        if action:
            out.append(
                {
                    "lesson_id": e.data.get("id"),
                    "action": action,
                    "companies_against": companies,
                    "by": ids,
                    "until": until_now,
                    "return_to": hold.get("return_to", "candidate"),
                }
            )
    return out


def _agreement(evidence: Sequence[Mapping[str, Any]], polarity: str) -> float:
    if not evidence:
        return 0.0
    want = 1 if polarity == "positive" else -1
    return round(sum(1 for ev in evidence if promotion.direction(ev) == want) / len(evidence), 4)


def _report_evidence(ev: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "client_ref",
        "decision_id",
        "outcome",
        "relative_lift",
        "ci95_relative",
        "delivered_per_arm",
        "confidence",
        "provenance",
        "validation_level",
        "guardrails_not_measured",
        "vertical",
        "segment",
        "why_it_won",
        "failure_mode",
        "suspected_cause",
        "do_instead",
    )
    return {k: ev.get(k) for k in keys}


def _playbooks(
    companies: Sequence[Company], groups: Sequence[Mapping[str, Any]], shared: Path, workspace: Path
) -> list[dict[str, Any]]:
    winning = {
        d
        for g in groups
        if g["verdict"].startswith("promote_") and g["polarity"] == "positive"
        for d in g["used_decisions"]
    }
    existing_sources: set[str] = set()
    for path in sorted((shared / "playbooks").rglob("*.yaml")) if (shared / "playbooks").is_dir() else []:
        pb = load_yaml(path.read_text(encoding="utf-8")) or {}
        existing_sources.update(str(x) for x in ((pb.get("source") or {}).get("decision_refs") or []))
    out = []
    for company in companies:
        base = company.root / "playbooks"
        for path in sorted(base.rglob("*.yaml")) if base.is_dir() else []:
            pb = load_yaml(path.read_text(encoding="utf-8")) or {}
            refs = [str(x) for x in ((pb.get("source") or {}).get("decision_refs") or [])]
            for dec in refs:
                if dec in winning and dec not in existing_sources:
                    draft = shared / "playbooks" / str(pb.get("channel") or "email") / f"{pb.get('id')}.yaml"
                    out.append(
                        {
                            "decision_id": dec,
                            "client_ref": company.client_ref,
                            "source_path": path.relative_to(workspace).as_posix(),
                            "draft_path": draft.relative_to(workspace).as_posix(),
                        }
                    )
                    break
    return sorted(out, key=lambda p: (p["decision_id"], p["source_path"]))


def _ops_metrics(companies: Sequence[Company], audit: Path | None, plugin_data: Path | None) -> dict[str, Any]:
    decisions = [d for c in companies for d in c.decisions if d.get("type") in EXPERIMENTS]
    counts = Counter(str(d.get("status")) for d in decisions)
    concluded = [d for d in decisions if d.get("status") == "concluded"]
    wins = sum(1 for d in concluded if (d.get("results") or {}).get("outcome") == "win")
    sizes = [n for d in concluded if sample_unit(d) == "delivered" and (n := _smallest_arm(d)) is not None]
    manual = sum(1 for d in concluded if d.get("provenance") == "manual")
    violations = sum(1 for c in companies for d in c.decisions if prereg.verify(d))
    refs = {c.client_ref for c in companies}
    guard: dict[str, dict[str, int]] = {"deny": {}, "ask": {}}
    if audit is not None and audit.is_dir():
        for path in sorted(audit.glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("client_ref") not in refs:
                    continue
                kind, rule = row.get("decision"), row.get("rule")
                if kind in guard and isinstance(rule, str):
                    guard[kind][rule] = guard[kind].get(rule, 0) + 1
    suggestions = 0
    if plugin_data is not None and (plugin_data / "workflow").is_dir():
        for path in sorted((plugin_data / "workflow").glob("*.json")):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            suggested = state.get("suggested") if isinstance(state, dict) else None
            if isinstance(suggested, dict):
                suggestions += sum(1 for v in suggested.values() if v)
    return {
        "experiments": {s: counts.get(s, 0) for s in ("planned", "running", "concluded", "abandoned")},
        "win_rate": round(wins / len(concluded), 4) if concluded else None,
        "median_delivered_per_arm": int(statistics.median(sizes)) if sizes else None,
        "manual_provenance_pct": round(manual / len(concluded), 4) if concluded else None,
        "prereg_violations": violations,
        "guard": {k: dict(sorted(v.items())) for k, v in guard.items()},
        "crystallize_suggestions": suggestions,
    }


def _version_bump(
    groups: Sequence[Mapping[str, Any]], deprecations: Sequence[Any], due: Sequence[Any], changed: bool, noop: bool
) -> dict[str, Any]:
    if noop:
        return {"level": None, "reason": "nothing changed"}
    if any(
        g["verdict"].startswith("promote_") and g["existing_status"] != "active" and g["new_evidence"] for g in groups
    ):
        return {"level": "MINOR", "reason": "new active lesson(s)"}
    reasons = []
    if deprecations:
        reasons.append("deprecations or contested holds")
    if any(g["verdict"] == "candidate" and g["new_evidence"] for g in groups):
        reasons.append("new or updated candidates")
    if any(g["verdict"].startswith("promote_") and g["new_evidence"] for g in groups):
        reasons.append("new evidence for active lessons")
    if changed:
        reasons.append("efficacy updates")
    if due:
        reasons.append("review dates")
    return {"level": "PATCH", "reason": ", ".join(reasons) or "review log"}


def render_report(report: Mapping[str, Any]) -> str:
    return dump_json(report)


# --------------------------------------------------------------------------- #
# Apply
# --------------------------------------------------------------------------- #


@dataclass
class Applied:
    written: list[str] = field(default_factory=list)
    deprecated: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    hold_updated: list[str] = field(default_factory=list)
    efficacy_updated: list[str] = field(default_factory=list)
    refreshed: list[str] = field(default_factory=list)
    playbooks: list[str] = field(default_factory=list)
    playbooks_skipped: list[str] = field(default_factory=list)
    review_log: str | None = None

    @property
    def changed(self) -> bool:
        return bool(
            self.written
            or self.deprecated
            or self.held
            or self.released
            or self.hold_updated
            or self.efficacy_updated
            or self.refreshed
            or self.playbooks
            or self.review_log
        )


def _hold(by: Sequence[str], today: date, until: str, return_to: str) -> dict[str, Any]:
    return {
        "since": today.isoformat(),
        "until": until,
        "by": sorted(by),
        "sustained": False,
        "return_to": return_to,
    }


def _save(path: Path, data: Mapping[str, Any], body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, render_frontmatter(data, body))


def _new_entry(
    group: Mapping[str, Any], evidence: list[dict[str, Any]], status: str, today: date, review_days: int
) -> dict[str, Any]:
    scope = "universal" if group["verdict"] == "promote_universal" else "segment"
    entry_name = Path(group["entry_path"]).stem
    return {
        "schema_version": 1,
        "id": entry_name,
        "title": f"{TODO}: name this {'lesson' if group['polarity'] == 'positive' else 'anti-pattern'}",
        "status": status,
        "scope": scope,
        "polarity": group["polarity"],
        "channel": group["channel"],
        "applies_to": group["applies_to"],
        "pattern_keys": list(group["pattern_keys"]),
        "confidence": promotion.weakest_confidence(evidence),
        "validation_level": group["validation_level"],
        "evidence": evidence,
        "effect_range_relative": promotion.effect_range(evidence),
        "mechanism": f"{TODO}: why it works for {{{{persona}}}}, generalized from the evidence",
        "how_to_apply": f"{TODO}: concrete steps, citing the pattern keys",
        "boundary": f"{TODO}: where it probably does not apply",
        "efficacy": {"applications": 0, "wins_when_applied": 0, "baseline_win_rate": None, "status": "unmeasured"},
        "first_promoted": today.isoformat(),
        "last_validated": today.isoformat(),
        "review_by": (today + timedelta(days=review_days)).isoformat(),
        "released_in": None,
    }


def apply(workspace: Path, report: Mapping[str, Any], today: date, *, mode: str = "review") -> Applied:
    """Write the report's deterministic changes into the shared brain (see module docstring)."""
    if mode not in {"review", "loop"}:
        raise PrepError(f"unknown mode {mode!r}")
    shared = workspace / "shared"
    config = load_config(shared)
    review_days = int(config["lesson_review_days"])
    until = (today + timedelta(days=int(config["hold_days"]))).isoformat()
    done = Applied()
    entries = {str(e.data.get("id")): e for e in load_shared_entries(shared)}

    if mode == "review":
        for group in report.get("groups", []):
            if (
                group["verdict"] not in {"promote_universal", "promote_segment", "candidate"}
                or not group["new_evidence"]
            ):
                continue
            used = set(group["used_decisions"])
            evidence = [lesson_evidence(ev) for ev in group["evidence"] if ev["decision_id"] in used]
            status = "candidate" if group["verdict"] == "candidate" else "active"
            existing = entries.get(str(group["existing_entry"])) if group["existing_entry"] else None
            if existing is None:
                data = _new_entry(group, evidence, status, today, review_days)
                body = "\n"
                path = workspace / group["entry_path"]
            else:
                data, body, path = dict(existing.data), existing.body, existing.path
                if not (data.get("status") == "active" and status == "candidate"):
                    data["status"] = status
                data["scope"] = "universal" if group["verdict"] == "promote_universal" else data.get("scope", "segment")
                if group["verdict"] == "promote_segment":
                    data["scope"] = "segment"
                data["evidence"] = evidence
                data["applies_to"] = group["applies_to"]
                data["confidence"] = promotion.weakest_confidence(evidence)
                data["validation_level"] = group["validation_level"]
                data["effect_range_relative"] = promotion.effect_range(evidence)
                data["last_validated"] = today.isoformat()
                data["review_by"] = (today + timedelta(days=review_days)).isoformat()
                if status == "active" and data.get("status") == "active" and existing.data.get("status") != "active":
                    data["first_promoted"] = today.isoformat()
            if group.get("contested_by"):
                data["contradicted_by"] = sorted(set(data.get("contradicted_by") or []) | set(group["contested_by"]))
                if data.get("status") == "candidate" and not isinstance(data.get("hold"), dict):
                    data["hold"] = _hold(group["contested_by"], today, until, "candidate")
            _save(path, data, body)
            entries[str(data["id"])] = SharedEntry(path, data, body)
            done.written.append(path.relative_to(workspace).as_posix())

    for row in report.get("efficacy", []):
        e = entries.get(str(row["lesson_id"]))
        if e is None:
            continue
        new_eff = {
            k: row[k]
            for k in ("applications", "wins_when_applied", "baseline_win_rate", "baseline_tests", "p_better", "status")
        }
        if e.data.get("efficacy") != new_eff:
            e.data["efficacy"] = new_eff
            _save(e.path, e.data, e.body)
            done.efficacy_updated.append(str(row["lesson_id"]))

    for dep in report.get("deprecations", []):
        e = entries.get(str(dep["lesson_id"]))
        if e is None or e.data.get("status") == "deprecated":
            continue
        e.data["status"] = "deprecated"
        e.data["deprecation_reason"] = dep["reason"]
        if dep.get("contradicted_by"):
            e.data["contradicted_by"] = sorted(set(e.data.get("contradicted_by") or []) | set(dep["contradicted_by"]))
        _save(e.path, e.data, e.body)
        done.deprecated.append(str(dep["lesson_id"]))

    for hold in report.get("held", []):
        e = entries.get(str(hold["lesson_id"]))
        if e is None or e.data.get("status") != "active":
            continue
        e.data["status"] = "candidate"
        e.data["contradicted_by"] = sorted(set(e.data.get("contradicted_by") or []) | set(hold["contradicted_by"]))
        e.data["hold"] = _hold(hold["contradicted_by"], today, str(hold.get("until") or until), "active")
        _save(e.path, e.data, e.body)
        done.held.append(str(hold["lesson_id"]))

    for review in report.get("hold_reviews", []):
        e = entries.get(str(review["lesson_id"]))
        if e is None or not _on_hold(e.data):
            continue
        hold = dict(e.data["hold"])
        if review["action"] == "release":
            del e.data["hold"]
            # Back to active only if what's left still clears the bar (a company may have left meanwhile).
            scope, polarity = str(e.data.get("scope", "segment")), e.data.get("polarity")
            if review["return_to"] == "active" and not promotion.scope_problems(
                e.data.get("evidence") or [], scope, config["promotion"], polarity
            ):
                e.data["status"] = "active"
            done.released.append(str(review["lesson_id"]))
        else:
            hold["by"] = list(review["by"])
            hold["sustained"] = review["action"] == "sustain"
            if review["action"] == "extend":
                hold["extended"] = True
                hold["until"] = review["until"]
            e.data["hold"] = hold
            e.data["contradicted_by"] = sorted(set(e.data.get("contradicted_by") or []) | set(review["by"]))
            done.hold_updated.append(str(review["lesson_id"]))
        _save(e.path, e.data, e.body)

    # A hold only means something on a candidate: drop one left on an entry a person set active (or that a
    # review promoted), so a later hand demotion can't be flipped back by an old hold.
    for e in list(entries.values()):
        if "hold" in e.data and e.data.get("status") != "candidate":
            del e.data["hold"]
            _save(e.path, e.data, e.body)

    for item in report.get("due_for_review", []):
        e = entries.get(str(item["lesson_id"]))
        if e is None or not item["supported"] or e.data.get("status") == "deprecated":
            continue
        e.data["last_validated"] = today.isoformat()
        e.data["review_by"] = (today + timedelta(days=review_days)).isoformat()
        _save(e.path, e.data, e.body)
        done.refreshed.append(str(item["lesson_id"]))

    if mode == "review":
        done.playbooks = _draft_playbooks(workspace, report, done.playbooks_skipped)
        if report.get("noop"):
            done.review_log = write_noop_log(shared, report, today).relative_to(workspace).as_posix()
    gindex.write_index(shared)  # the session (and its own validate runs) sees a consistent brain
    return done


def _draft_playbooks(workspace: Path, report: Mapping[str, Any], skipped: list[str]) -> list[str]:
    registry = read_json(workspace / "registry" / "clients.json")
    denylist = anonymize.denylist_from_registry(registry)
    by_ref = {_ref(e): e for e in registry.get("clients", [])}
    written = []
    for item in report.get("playbooks", []):
        source = workspace / item["source_path"]
        target = workspace / item["draft_path"]
        if target.exists() or not source.is_file():
            continue
        entry = by_ref.get(item["client_ref"])
        if entry is None:
            continue
        pb = load_yaml(source.read_text(encoding="utf-8")) or {}
        company_root = workspace_dir(workspace, str(entry["id"]))
        bodies = {}
        for step in pb.get("sequence") or []:
            for variant in step.get("variants") or []:
                ref = variant.get("body_template_ref")
                if ref and company_root is not None and (company_root / ref).is_file():
                    bodies[ref] = (company_root / ref).read_text(encoding="utf-8")
        try:
            shared_pb = anonymize.anonymize_playbook(
                pb, client_id=str(entry["id"]), denylist=denylist, bodies=bodies, ref=item["client_ref"]
            )
        except anonymize.AnonymizeError as exc:
            skipped.append(f"{item['source_path']}: {exc}")  # the reviewer writes it by hand or leaves it out
            continue
        shared_pb["title"] = f"{TODO}: {shared_pb.get('title', 'playbook')}"
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text(target, dump_yaml(shared_pb))
        written.append(target.relative_to(workspace).as_posix())
    return written


def write_noop_log(shared: Path, report: Mapping[str, Any], today: date) -> Path:
    path = shared / "review-log" / f"{today.isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Weekly review ({today.isoformat()}): nothing to review",
        "",
        f"- {report.get('noop_reason') or 'no changes'}",
        f"- Contributing companies: {len(report.get('contributing_clients') or [])}; "
        f"not sharing: {report.get('skipped_clients', 0)}",
        f"- Shared brain version: {report.get('shared_version')}",
    ]
    write_text(path, "\n".join(lines) + "\n")
    return path


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    import sys

    from gtm.core.util import NOW_HELP, override_clock, utcnow

    ap = argparse.ArgumentParser(prog="friday_prep.py", description=__doc__.splitlines()[0])
    ap.add_argument("--workspace", type=Path, required=True, help="review workspace: registry/, shared/, clients/")
    out = ap.add_mutually_exclusive_group(required=True)
    out.add_argument("--out", type=Path, help="write report.json here")
    out.add_argument("--apply", type=Path, metavar="REPORT", help="apply a report to the shared brain")
    ap.add_argument("--mode", choices=("review", "loop"), default="review", help="what --apply may change")
    ap.add_argument("--audit", type=Path, help="the plugin's audit folder, for guard counts")
    ap.add_argument("--plugin-data", type=Path, help="the plugin's data folder, for workflow suggestions")
    ap.add_argument("--now", help=NOW_HELP)
    args = ap.parse_args(argv)
    today = (override_clock(args.now) or utcnow()).date()
    try:
        if args.out:
            report = build_report(args.workspace, today, audit=args.audit, plugin_data=args.plugin_data)
            write_text(args.out, render_report(report))
            print(
                json.dumps(
                    {
                        "noop": report["noop"],
                        "groups": len(report["groups"]),
                        "deprecations": len(report["deprecations"]),
                        "due_for_review": len(report["due_for_review"]),
                        "contributing_clients": len(report["contributing_clients"]),
                        "skipped_clients": report["skipped_clients"],
                    }
                )
            )
            return 0
        report = read_json(args.apply)
        if report.get("schema_version") != SCHEMA_VERSION:
            raise PrepError(f"{args.apply} is not a report.json this version can apply")
        done = apply(args.workspace, report, today, mode=args.mode)
        print(json.dumps(done.__dict__, indent=2))
        return 0
    except (PrepError, anonymize.AnonymizeError, OSError, ValueError) as exc:
        print(f"friday_prep: {exc}", file=sys.stderr)
        return 1
