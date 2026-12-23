"""Decision lifecycle (spec §3.3-3.5, §8 `experiment` skill).

plan -> lock -> attach-snapshot -> conclude -> promote-winner | log-anti-pattern
                                            \\-> abandon (any time before conclude)
A win with a guardrail on watch may be re-checked once (`recheck`); `rejudge` lists results the current rules change.

Results are only ever computed here, from hashed snapshots. Nothing in a
`results` block is hand-typed.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, TypeVar

from gtm.brain import index as gindex
from gtm.core.config import client_limits, load_config
from gtm.core.schema import validate as schema_validate
from gtm.core.util import (
    NOW_HELP,
    SCHEMA_VERSION,
    FrontmatterError,
    WorkspaceBusy,
    fmt_ts,
    override_clock,
    rand4,
    read_frontmatter,
    read_json,
    slugify,
    utcnow,
    workspace_lock,
    write_frontmatter,
)
from gtm.experiments import prereg, promotion, provenance, stats
from gtm.safety import anonymize, compliance
from gtm.safety.validation import peeking_error, winner_rule_errors

DECISION_TYPES = (
    "ab_test",
    "multivariate",
    "strategy",
    "targeting",
    "offer",
    "sequence",
    "deliverability",
    "copy",
    "channel",
)
SEGMENT_KEYS = ("vertical", "persona", "company_size", "geo", "offer_type")


class EntryError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Repo helpers
# --------------------------------------------------------------------------- #


class ClientRepo:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        if gindex.repo_kind(self.root) != "client":
            raise EntryError(f"{self.root} is not a client repo (no client.json)")
        self.client = read_json(self.root / "client.json")
        self.config = load_config(self.root)
        self.limits = client_limits(self.client)
        self.banned = compliance.load_banned(self.root)
        self.taxonomy = compliance.load_taxonomy_keys(self.root)
        self.terms = anonymize.denylist_from_clients([self.client])

    def decisions(self) -> dict[str, tuple[Path, dict[str, Any], str]]:
        out: dict[str, tuple[Path, dict[str, Any], str]] = {}
        base = self.root / "decisions"
        for path in sorted(base.glob("*.md")) if base.is_dir() else []:
            try:
                data, body = read_frontmatter(path)
            except FrontmatterError:
                continue
            if isinstance(data.get("id"), str):
                out[data["id"]] = (path, data, body)
        return out

    def decision(self, decision_id: str) -> tuple[Path, dict[str, Any], str]:
        found = self.decisions().get(decision_id)
        if found is None:
            raise EntryError(f"decision '{decision_id}' not found")
        return found

    def check_slug(self, slug: str) -> str:
        try:
            slug = slugify(slug)
        except ValueError as exc:
            raise EntryError(f"invalid slug '{slug}': {exc}") from exc
        hits = anonymize.find_identifiers(slug, self.terms)
        if hits:
            raise EntryError(f"slug contains a client identifier ('{hits[0].match}'); entry ids must not")
        return slug

    def check_keys(self, keys: Sequence[str]) -> None:
        errors = compliance.check_pattern_keys(keys, self.banned, self.taxonomy)
        if errors:
            raise EntryError("; ".join(errors))

    def save_decision(self, path: Path, data: dict[str, Any], body: str) -> None:
        errors = schema_validate("decision", data) + prereg.verify(data)
        if errors:
            raise EntryError("; ".join(errors))
        write_frontmatter(path, data, body)

    def reindex(self) -> None:
        gindex.write_index(self.root)


P = ParamSpec("P")
R = TypeVar("R")


def _one_at_a_time(step: Callable[Concatenate[ClientRepo, P], R]) -> Callable[Concatenate[ClientRepo, P], R]:
    """Run a step that reads the company's tests and then changes one under the workspace lock, so two sessions
    can't both pass a check (overlap, send cap, still running) and then both write."""

    @functools.wraps(step)
    def run(repo: ClientRepo, /, *args: P.args, **kwargs: P.kwargs) -> R:
        try:
            with workspace_lock(repo.root):
                return step(repo, *args, **kwargs)
        except WorkspaceBusy as exc:
            raise EntryError(str(exc)) from None

    return run


def lesson_warnings(repo: ClientRepo, decision: Mapping[str, Any], *, launched: bool = False) -> list[str]:
    """Warnings for the lessons a test relies on that can't be counted on any more (withdrawn, demoted to
    candidate, deprecated or superseded), read from this workspace's copy of the shared brain."""
    # shortcut: the workspace's pinned copy is read, so this only knows what the last `gtm sync` brought. A lesson
    # withdrawn (or promoted back) since then isn't seen here or by `gtm status` until the next sync; the Friday
    # digest reads the operator's latest brain and catches it.
    shared = repo.root / "shared"
    if not (shared / "lessons").is_dir():
        return []
    statuses: dict[str, str] = {}
    for top in ("lessons", "patterns", "anti-patterns"):
        for path in sorted((shared / top).glob("*.md")) if (shared / top).is_dir() else []:
            try:
                data = read_frontmatter(path)[0]
            except (ValueError, OSError):
                statuses[path.stem] = "unreadable"  # unknown, so no warning (validate reports the file)
                continue
            statuses[str(data.get("id"))] = str(data.get("status"))
    out = []
    for lid in (decision.get("prereg") or {}).get("lessons_applied") or []:
        concern = promotion.lesson_concern(statuses.get(str(lid)))
        if concern:
            advice = (
                "it is running now: decide whether it should keep going, or abandon it and plan again without"
                " the lesson"
                if launched
                else "consider planning it without the lesson"
            )
            out.append(f"this test relies on lesson {lid}, which {concern}; {advice}")
    return out


def _owner(value: str | None) -> str:
    owner = value or os.environ.get("GTM_OPERATOR") or ""
    if not owner:
        raise EntryError("owner is required (pass --owner or set GTM_OPERATOR)")
    return owner if owner.startswith("@") else "@" + owner


def _new_ids(now: datetime, slug: str, prefix: str) -> tuple[str, str]:
    suffix = rand4()
    return f"{prefix}-{now.strftime('%Y%m%d')}-{slug}-{suffix}", f"{now.strftime('%Y-%m-%d')}-{slug}-{suffix}.md"


def _ordered_decision(d: Mapping[str, Any]) -> dict[str, Any]:
    order = (
        "schema_version",
        "id",
        "owner",
        "type",
        "channel",
        "status",
        "prereg",
        "rationale",
        "arm_map",
        "provenance",
        "verified_by",
        "results",
        "crm_outcomes",
        "started",
        "ended",
        "concluded_at",
        "abandon_reason",
    )
    out = {k: d[k] for k in order if k in d}
    out.update({k: v for k, v in d.items() if k not in out})
    return out


# --------------------------------------------------------------------------- #
# Lifecycle operations
# --------------------------------------------------------------------------- #


def plan(
    repo: ClientRepo,
    *,
    slug: str,
    hypothesis: str,
    arms: Sequence[Mapping[str, Any]],
    type_: str = "ab_test",
    channel: str = "email",
    owner: str | None = None,
    primary_metric: str | None = None,
    secondary_metrics: Sequence[str] = (),
    min_delivered_per_arm: int | None = None,
    min_days: int | None = None,
    segment: Mapping[str, Any] | None = None,
    pattern_keys: Sequence[str] = (),
    lessons_applied: Sequence[str] = (),
    rationale: str = "",
    audience: str | None = None,
    holdout_pct: float | None = None,
    randomization: Mapping[str, str] | None = None,
    daily_sends: int | None = None,
    planned_per_arm: int | None = None,
    now: datetime | None = None,
) -> Path:
    """Pre-register a decision (status: planned)."""
    now = now or utcnow()
    if type_ not in DECISION_TYPES:
        raise EntryError(f"type must be one of {', '.join(DECISION_TYPES)}")
    if channel not in repo.client.get("channels", []):
        raise EntryError(f"channel '{channel}' is not enabled in client.json")
    slug = repo.check_slug(slug)
    repo.check_keys(pattern_keys)
    th = repo.config["thresholds"]
    is_exp = type_ in prereg.EXPERIMENT_TYPES
    p: dict[str, Any] = {"hypothesis": hypothesis}
    if is_exp and daily_sends is None:
        raise EntryError(
            f"--daily-sends is required for an experiment (the daily cap is {repo.limits['daily_send_cap']})"
        )
    if daily_sends is not None:
        cap = repo.limits["daily_send_cap"]
        if not 0 < daily_sends <= cap:
            raise EntryError(
                f"--daily-sends must be more than 0 and at most the daily cap of {cap} (client.json limits)"
            )
        p["daily_sends"] = int(daily_sends)
    if planned_per_arm is not None and not is_exp:
        raise EntryError("--planned-per-arm is only for experiments")
    if is_exp and (planned_per_arm is None or planned_per_arm <= 0):
        raise EntryError("--planned-per-arm is required for an experiment: how many contacts each arm will be sent to")
    if is_exp:
        p["planned_per_arm"] = int(planned_per_arm or 0)
        p["primary_metric"] = primary_metric or stats.primary_metric_for_channel(channel)
        p["secondary_metrics"] = list(secondary_metrics)
        p["arms"] = [dict(a) for a in arms]
        p["min_delivered_per_arm"] = int(min_delivered_per_arm or th["medium"]["min_delivered_per_arm"])
        p["min_days"] = int(min_days or th["min_days"])
        rnd = dict(randomization or {})
        if rnd and not (rnd.get("unit") and rnd.get("method")):
            raise EntryError(
                "--seed and the randomization flags need both --randomization-unit and --randomization-method"
            )
        if holdout_pct is not None and not 0 < holdout_pct <= 50:
            raise EntryError("--holdout-pct must be more than 0 and at most 50 (leave it out for no holdout)")
        extra = {
            "audience": (audience or "").strip(),
            "holdout_pct": holdout_pct,
            "randomization": dict(randomization or {}),
            "guardrail_min_delivered": repo.limits["guardrail_min_delivered"],
        }
        p.update({k: v for k, v in extra.items() if v})
    seg = {k: v for k, v in (segment or {}).items() if v not in (None, "", [])}
    if not seg:
        cs = repo.client.get("segment") or {}
        for plural, singular in (
            ("verticals", "vertical"),
            ("personas", "persona"),
            ("company_sizes", "company_size"),
            ("geos", "geo"),
        ):
            if cs.get(plural):
                seg[singular] = cs[plural][0] if len(cs[plural]) == 1 else list(cs[plural])
    p["segment"] = seg
    p["pattern_keys"] = list(pattern_keys)
    p["lessons_applied"] = list(lessons_applied)
    p["locked_at"] = None
    p["prereg_hash"] = None
    decision_id, filename = _new_ids(now, slug, "dec")
    d = _ordered_decision(
        {
            "schema_version": SCHEMA_VERSION,
            "id": decision_id,
            "owner": _owner(owner),
            "type": type_,
            "channel": channel,
            "status": "planned",
            "prereg": p,
            "rationale": rationale or None,
            "arm_map": None,
            "provenance": None,
            "verified_by": None,
            "results": None,
            "crm_outcomes": None,
            "started": None,
            "ended": None,
        }
    )
    errors = prereg.check_design(d) + prereg.check_metric_fits(d)
    if errors:
        raise EntryError("; ".join(errors))
    path = repo.root / "decisions" / filename
    if path.exists():
        raise EntryError(f"{filename} already exists")
    repo.save_decision(path, d, "\nNotes.\n")
    repo.reindex()
    return path


@_one_at_a_time
def lock(
    repo: ClientRepo, decision_id: str, now: datetime | None = None, accept_small_sample: str | None = None
) -> dict[str, Any]:
    """Lock the pre-registration at launch (status: running). Refuses an experiment whose planned audience is
    too small to answer it (`prereg.size_problems`) unless `accept_small_sample` gives the operator's reason,
    which is sealed into the plan with the problems it accepts."""
    path, d, body = repo.decision(decision_id)
    if d.get("status") == "planned":
        _check_daily_cap(repo, decision_id, d)
        d = _accept_size(repo, d, accept_small_sample)
    if prereg.is_experiment(d) and d.get("status") == "planned":
        clash = sorted(
            other_id
            for other_id, (_, other, _) in repo.decisions().items()
            if other_id != decision_id
            and other.get("status") == "running"
            and prereg.is_experiment(other)
            and prereg.overlaps(d, other)
        )
        if clash:
            raise EntryError(
                f"overlaps running experiment(s) {', '.join(clash)}: they could reach the same contacts. "
                "Narrow the segment (an experiment planned without --segment covers the company's whole segment), "
                "give each a different --audience, or conclude or abandon the other first"
            )
    try:
        locked = prereg.lock(d, now or utcnow(), repo.config)
    except prereg.PreregError as exc:
        raise EntryError(str(exc)) from exc
    repo.save_decision(path, _ordered_decision(locked), body)
    repo.reindex()
    return locked


def _accept_size(repo: ClientRepo, d: dict[str, Any], reason: str | None) -> dict[str, Any]:
    prereg_ = d.get("prereg") or {}
    metric = str(prereg_.get("primary_metric") or "")
    found = baseline_rate(repo, metric) if metric in stats.METRICS else (None, "none")
    problems = prereg.size_problems(d, *found, repo.config)
    if reason is not None and not reason.strip():
        raise EntryError("--accept-small-sample needs a reason")
    if not problems:
        if reason is not None:
            raise EntryError("--accept-small-sample was given, but the planned audience is large enough")
        return d
    if reason is None:
        raise EntryError(
            "the planned audience is too small to answer this test: " + "; ".join(problems)
            + ". Send to more people per arm (re-plan with a larger --planned-per-arm), or launch it anyway with"
            " --accept-small-sample REASON, which is sealed into the plan"
        )
    return {**d, "prereg": {**prereg_, "small_sample_accepted": {"reason": reason.strip(), "problems": problems}}}


def _detectable(repo: ClientRepo, d: Mapping[str, Any]) -> dict[str, Any] | None:
    metric = str((d.get("prereg") or {}).get("primary_metric") or "")
    if metric not in stats.METRICS:
        return None
    return prereg.detectable(d, *baseline_rate(repo, metric), repo.config)


def baseline_rate(repo: ClientRepo, metric_name: str) -> tuple[float | None, str]:
    """The company's own rate for a metric, pooled over the controls of its concluded tests that measured it,
    else the assumed one. A company whose controls had none of the metric gets 0, not the assumed rate."""
    metric = stats.metric_for(metric_name)
    events = sent = tests = 0
    for _, d, _ in repo.decisions().values():
        r = d.get("results") or {}
        if d.get("status") != "concluded" or (r.get("lift") or {}).get("metric") != metric_name:
            continue
        controls = [a for a in (r.get("per_arm") or {}).values() if a.get("role") == "control"]
        tests += bool(controls)
        events += sum(int(a.get(metric.numerator) or 0) for a in controls)
        sent += sum(int(a.get(metric.denominator) or 0) for a in controls)
    if sent:
        return events / sent, f"this company's {tests} concluded test(s): {events} {metric.numerator} in {sent} sent"
    assumed = stats.ASSUMED_BASELINES.get(metric_name)
    return assumed, "assumed: no concluded test yet" if assumed is not None else "none"


def _check_daily_cap(repo: ClientRepo, decision_id: str, d: Mapping[str, Any]) -> None:
    """Refuse a launch that would push all running campaigns together over the company's daily send cap."""
    mine = int((d.get("prereg") or {}).get("daily_sends") or 0)
    running = {
        other_id: other
        for other_id, (_, other, _) in repo.decisions().items()
        if other_id != decision_id and other.get("status") == "running"
    }
    unknown = sorted(k for k, o in running.items() if prereg.is_experiment(o) and not o["prereg"].get("daily_sends"))
    if unknown:
        raise EntryError(
            f"running experiment(s) {', '.join(unknown)} state no daily sends, so the daily cap can't count them. "
            "Conclude or abandon them first (plan them again with --daily-sends if they should keep running)"
        )
    if not mine:
        return
    others = {k: int(o["prereg"].get("daily_sends") or 0) for k, o in running.items()}
    used = sum(others.values())
    cap = repo.limits["daily_send_cap"]
    if used + mine > cap:
        listing = ", ".join(f"{k} {v}/day" for k, v in sorted(others.items()) if v)
        raise EntryError(
            f"over the daily send cap: this plan sends {mine}/day and running campaigns already send {used}/day "
            f"({listing}), {used + mine} in all against a cap of {cap} (client.json limits.daily_send_cap). "
            "Plan it again with lower --daily-sends, conclude or abandon a running campaign, "
            "or ask the operator whether to raise the company's cap"
        )


@_one_at_a_time
def attach_snapshot(repo: ClientRepo, decision_id: str, mapping: Mapping[str, tuple[str, str]]) -> dict[str, Any]:
    """Map arms to snapshot arms: {arm_id: (snapshot_id, arm_ref)}."""
    path, d, body = repo.decision(decision_id)
    if d.get("status") != "running":
        raise EntryError("snapshots can only be attached to running decisions")
    snaps = provenance.load_snapshots(repo.root)
    arm_ids = {str(a["id"]) for a in (d.get("prereg") or {}).get("arms") or []}
    arm_map = dict(d.get("arm_map") or {})
    for arm_id, (snap_id, arm_ref) in mapping.items():
        if arm_id not in arm_ids:
            raise EntryError(f"unknown arm '{arm_id}'")
        if snap_id not in snaps:
            raise EntryError(f"snapshot '{snap_id}' not found")
        problems = provenance.verify_snapshot(snaps[snap_id][1])
        if problems:
            raise EntryError(problems[0])
        provenance.arm_counts(snaps[snap_id][1], arm_ref)
        arm_map[arm_id] = {"snapshot": snap_id, "arm_ref": arm_ref}
    d["arm_map"] = {k: arm_map[k] for k in sorted(arm_map)}
    mixed = provenance.pull_problems(d, snaps)
    if mixed:
        raise EntryError("; ".join(mixed))
    sources = {snaps[v["snapshot"]][1].get("source") for v in d["arm_map"].values() if v["snapshot"] in snaps}
    d["provenance"] = "manual" if sources & provenance.MANUAL_SOURCES else "api"
    repo.save_decision(path, d, body)
    repo.reindex()
    return d


@_one_at_a_time
def conclude(repo: ClientRepo, decision_id: str, now: datetime | None = None) -> dict[str, Any]:
    """Compute results from snapshots and conclude. Enforces peeking rules."""
    now = now or utcnow()
    path, d, body = repo.decision(decision_id)
    if d.get("status") != "running":
        raise EntryError(f"only running decisions can be concluded (status is {d.get('status')!r})")
    if d.get("type") not in prereg.EXPERIMENT_TYPES:
        d["status"] = "concluded"
        d["ended"] = now.date().isoformat()
        d["concluded_at"] = fmt_ts(now)
        repo.save_decision(path, d, body)
        repo.reindex()
        return d
    problems = prereg.verify(d)
    if problems:
        raise EntryError("; ".join(problems))
    snaps = provenance.load_snapshots(repo.root)
    stale = provenance.pull_problems(d, snaps, now)
    if stale:
        raise EntryError("; ".join(stale))
    try:
        results, counts, prov = provenance.compute_results(d, snaps, repo.config)
    except (provenance.ProvenanceError, stats.StatsError) as exc:
        raise EntryError(str(exc)) from exc
    pulled_at = provenance.earliest_pull(d, snaps)
    blockers, breach = prereg.conclude_blockers(d, counts, now, repo.config, pulled_at)
    err = prereg.early_conclusion_error(blockers, breach, results["outcome"])
    if err:
        raise EntryError(err)
    d["provenance"] = prov
    d["results"] = results
    d["status"] = "concluded"
    d["ended"] = now.date().isoformat()
    d["concluded_at"] = fmt_ts(now)
    repo.save_decision(path, _ordered_decision(d), body)
    repo.reindex()
    return d


def sample_check(d: Mapping[str, Any], results: Mapping[str, Any], th: Mapping[str, Any]) -> dict[str, Any]:
    """What the result needed per arm against what each arm had, so the call can be checked at a glance."""
    p = d.get("prereg") or {}
    metric = stats.metric_for(str(p.get("primary_metric")))
    required, normal = prereg.result_bars(p, th)
    return {
        "unit": metric.denominator,
        "required_per_arm": required,
        "normal_result_per_arm": normal,
        "had_per_arm": {arm: row.get(metric.denominator) for arm, row in (results.get("per_arm") or {}).items()},
        "required_p_beat": results.get("required_p_beat"),
    }


@_one_at_a_time
def reseal(repo: ClientRepo, decision_id: str, now: datetime | None = None) -> dict[str, Any]:
    """Upgrade a decision locked before seal v2 (which also covers type and channel), or seal a running
    non-experiment from before such decisions had to be locked."""
    path, d, body = repo.decision(decision_id)
    try:
        sealed = prereg.reseal(d, now or utcnow())
    except prereg.PreregError as exc:
        raise EntryError(str(exc)) from exc
    repo.save_decision(path, _ordered_decision(sealed), body)
    repo.reindex()
    return sealed


@_one_at_a_time
def verify_manual(repo: ClientRepo, decision_id: str, verifier: str) -> dict[str, Any]:
    """A second person verifies hand-entered numbers; recomputes results if concluded."""
    path, d, body = repo.decision(decision_id)
    verifier = _owner(verifier)
    if verifier == d.get("owner"):
        raise EntryError("the verifier must be a different person than the owner")
    if d.get("provenance") != "manual":
        raise EntryError("only decisions with manual provenance need verification")
    d["verified_by"] = verifier
    if d.get("results"):
        snaps = provenance.load_snapshots(repo.root)
        d["results"], _, _ = provenance.compute_results(d, snaps, repo.config)
    repo.save_decision(path, d, body)
    repo.reindex()
    return d


@_one_at_a_time
def abandon(repo: ClientRepo, decision_id: str, reason: str, now: datetime | None = None) -> dict[str, Any]:
    path, d, body = repo.decision(decision_id)
    if d.get("status") not in ("planned", "running"):
        raise EntryError(f"cannot abandon a decision with status {d.get('status')!r}")
    if not reason.strip():
        raise EntryError("a reason is required")
    if d.get("status") == "planned" and prereg.is_experiment(d):
        # Lock first so the design that was abandoned is on record.
        floors = {"thresholds": {"min_delivered_per_arm": 1, "min_days": 1}}
        d = prereg.lock(d, now or utcnow(), floors, to_abandon=True)
    d["status"] = "abandoned"
    d["ended"] = (now or utcnow()).date().isoformat()
    d["abandon_reason"] = reason.strip()
    repo.save_decision(path, _ordered_decision(d), body)
    repo.reindex()
    return d


@_one_at_a_time
def promote_winner(
    repo: ClientRepo,
    decision_id: str,
    *,
    mechanism: str,
    falsifier: str,
    boundary: str,
    pattern_keys: Sequence[str] = (),
    title: str | None = None,
    now: datetime | None = None,
) -> Path:
    now = now or utcnow()
    _, d, _ = repo.decision(decision_id)
    for existing in sorted((repo.root / "winners").glob("*.md")) if (repo.root / "winners").is_dir() else []:
        if read_frontmatter(existing)[0].get("decision_ref") == decision_id:
            raise EntryError(f"{decision_id} already has a winner ({existing.name})")
    keys = list(pattern_keys) or list((d.get("prereg") or {}).get("pattern_keys") or [])
    results = d.get("results") or {}
    slug = repo.check_slug(decision_id.split("-", 2)[2].rsplit("-", 1)[0])
    win_id, filename = _new_ids(now, slug, "win")
    w: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": win_id,
        "decision_ref": decision_id,
        "title": title or (d.get("prereg") or {}).get("hypothesis", "")[:120],
        "channel": d.get("channel"),
        "confidence": results.get("confidence"),
        "validation_level": results.get("validation_level"),
        "segment": (d.get("prereg") or {}).get("segment") or {},
        "lift": results.get("lift"),
        "why_it_won": {
            "mechanism": mechanism.strip(),
            "pattern_keys": keys,
            "evidence_refs": [decision_id],
            "falsifier": falsifier.strip(),
            "boundary": boundary.strip(),
        },
        "created": now.date().isoformat(),
        "status": "active",
    }
    errors = winner_rule_errors(w, d, repo.banned, repo.taxonomy) + schema_validate("winner", w)
    if errors:
        raise EntryError("; ".join(dict.fromkeys(errors)))
    path = repo.root / "winners" / filename
    write_frontmatter(path, w, "\n")
    repo.reindex()
    return path


@_one_at_a_time
def recheck(repo: ClientRepo, decision_id: str, now: datetime | None = None) -> dict[str, Any]:
    """The one re-check of a watched win, on numbers picked by rule (`provenance.recheck_arm_map`): sends counted
    when the winning arm reached the sample set at conclusion, complaints a week later. They replace the results,
    whatever they say, but confidence can't rise above what the numbers at conclusion supported."""
    now = now or utcnow()
    path, d, body = repo.decision(decision_id)
    target = prereg.recheck_target(d.get("results") or {})
    if d.get("status") != "concluded" or target is None:
        raise EntryError("only a concluded win with a guardrail on watch can be re-checked")
    if d.get("recheck"):
        raise EntryError(f"{decision_id} was already re-checked at {d['recheck']['rechecked_at']}; it can't be again")
    snaps = provenance.load_snapshots(repo.root)
    read = {p for p, _ in snaps.values()}
    unread = [p.name for p in sorted((repo.root / "snapshots").glob("*.json")) if p not in read]
    if unread:
        raise EntryError(
            f"snapshots/{', '.join(unread)} can't be read as a snapshot, so the re-check can't tell whether it was one"
            " of this test's pulls. Restore it from git. Nothing was changed"
        )
    try:
        # The new results are judged by today's engine, so its reading of the first numbers must set the same re-check:
        # an older engine watched a LinkedIn or phone win on email's guardrails.
        older = provenance.recorded_engine(d) != stats.ENGINE
        if older and prereg.recheck_target(provenance.compute_results(d, snaps, repo.config)[0]) != target:
            raise EntryError(
                f"{decision_id} was judged by an older engine, and the current rules don't put it on watch in the same"
                f" way. Apply them first, with the operator's yes: new_entry.py rejudge {decision_id} --apply. Nothing"
                " was changed"
            )
        arm_map, late = provenance.recheck_arm_map(d, d["arm_map"], snaps, target)
    except provenance.ProvenanceError as exc:
        raise EntryError(f"{exc}. Nothing was changed") from exc
    record = {"first_arm_map": d["arm_map"], "late_snapshot": late, "rechecked_at": fmt_ts(now)}
    new = {**d, "arm_map": arm_map, "recheck": record}
    new.pop("verified_by", None)  # the new numbers get their own second-person check if they were typed by hand
    new["results"], _, new["provenance"] = provenance.compute_results(new, snaps, repo.config)
    repo.save_decision(path, _ordered_decision(new), body)
    repo.reindex()
    return new


@_one_at_a_time
def rejudge(
    repo: ClientRepo, decision_id: str | None = None, *, apply: bool = False, now: datetime | None = None
) -> list[dict[str, Any]]:
    """Concluded experiments whose recorded results differ from what the current rules give. Changes nothing,
    unless `apply` is set for one named decision the operator approved."""
    if apply and not decision_id:
        raise EntryError("--apply needs the id of the one decision you approved")
    snaps = provenance.load_snapshots(repo.root)
    linked = {
        read_frontmatter(f)[0].get("decision_ref"): f.relative_to(repo.root).as_posix()
        for kind in ("winners", "anti-patterns")
        for f in sorted((repo.root / kind).glob("*.md"))
    }
    rows: list[dict[str, Any]] = []
    for dec_id, (path, d, body) in sorted(repo.decisions().items()):
        if (decision_id and dec_id != decision_id) or d.get("status") != "concluded" or not d.get("results"):
            continue
        try:
            results, _, prov = provenance.compute_results(d, snaps, repo.config)
        except (provenance.ProvenanceError, stats.StatsError) as exc:
            rows.append({"id": dec_id, "error": str(exc)})
            continue
        # The engine's label alone is no difference: /3 changed nothing for an email test judged by /2.
        if {**results, "method": None} == {**d["results"], "method": None}:
            continue
        brief = ("outcome", "confidence")
        row: dict[str, Any] = {"id": dec_id, "was": {k: d["results"].get(k) for k in brief}}
        early = peeking_error({**d, "results": results}, snaps, repo.config)
        row["now"] = {"status": "abandoned", "reason": early} if early else {k: results.get(k) for k in brief}
        if not early and prereg.recheck_target(results):
            row["recheck"] = prereg.recheck_target(results)
        if dec_id in linked:
            row["blocked_by"] = linked[dec_id]
        rows.append(row)
        if apply:
            if "blocked_by" in row:
                raise EntryError(f"{row['blocked_by']} was built from this result; delete it first, then apply")
            was = {"at": fmt_ts(now or utcnow()), "was": row["was"], "results": d["results"]}
            d["rejudged"] = [*(d.get("rejudged") or []), was]
            if early:  # the test stopped on a breach the current rule doesn't count, so it has no valid result
                d.update(
                    status="abandoned",
                    abandon_reason="stopped early on a guardrail breach the current rule doesn't count, so these"
                    " numbers can't give a result",
                )
                for key in ("results", "concluded_at"):
                    d.pop(key, None)
            else:
                d.update(results=results, provenance=prov)
            repo.save_decision(path, _ordered_decision(d), body)
            repo.reindex()
    if apply and not rows:
        raise EntryError(f"{decision_id} is not a concluded decision whose result changes; nothing to apply")
    return rows


def log_anti_pattern(
    repo: ClientRepo,
    decision_id: str,
    *,
    failure_mode: str,
    suspected_cause: str,
    do_instead: str,
    pattern_keys: Sequence[str] = (),
    title: str | None = None,
    now: datetime | None = None,
) -> Path:
    now = now or utcnow()
    _, d, _ = repo.decision(decision_id)
    results = d.get("results") or {}
    if d.get("status") != "concluded" or results.get("outcome") != "loss":
        raise EntryError("anti-patterns can only be logged from a concluded decision with outcome 'loss'")
    keys = list(pattern_keys) or list((d.get("prereg") or {}).get("pattern_keys") or [])
    repo.check_keys(keys)
    slug = repo.check_slug(decision_id.split("-", 2)[2].rsplit("-", 1)[0])
    anti_id, filename = _new_ids(now, slug, "anti")
    a: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": anti_id,
        "decision_ref": decision_id,
        "title": title or (d.get("prereg") or {}).get("hypothesis", "")[:120],
        "channel": d.get("channel"),
        "failure_mode": failure_mode.strip(),
        "suspected_cause": suspected_cause.strip(),
        "do_instead": do_instead.strip(),
        "pattern_keys": keys,
        "confidence": results.get("confidence"),
        "failure_class": "performance" if results.get("guardrails_ok") else "deliverability",
        "segment": (d.get("prereg") or {}).get("segment") or {},
        "created": now.date().isoformat(),
    }
    errors = schema_validate("client-anti-pattern", a)
    if errors:
        raise EntryError("; ".join(errors))
    path = repo.root / "anti-patterns" / filename
    write_frontmatter(path, a, "\n")
    repo.reindex()
    return path


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _parse_arm(text: str) -> dict[str, Any]:
    parts = text.split(":", 2)
    if len(parts) < 2 or parts[1] not in ("control", "treatment"):
        raise argparse.ArgumentTypeError("arm must be ID:control|treatment[:description]")
    arm: dict[str, Any] = {"id": parts[0], "role": parts[1]}
    if len(parts) == 3 and parts[2]:
        arm["description"] = parts[2]
    return arm


def _parse_kv(text: str) -> tuple[str, str]:
    if "=" not in text:
        raise argparse.ArgumentTypeError("expected KEY=VALUE")
    k, v = text.split("=", 1)
    return k.strip(), v.strip()


def _parse_attach(text: str) -> tuple[str, tuple[str, str]]:
    # A=snap-...:arm-a
    arm, _, rest = text.partition("=")
    snap, _, ref = rest.partition(":")
    if not (arm and snap and ref):
        raise argparse.ArgumentTypeError("expected ARM=SNAPSHOT_ID:ARM_REF")
    return arm, (snap, ref)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="new_entry.py", description="Create and advance decisions. Never hand-type results."
    )
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="client repo root")
    ap.add_argument("--now", help=NOW_HELP)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="pre-register a decision")
    p.add_argument("--slug", required=True)
    p.add_argument("--hypothesis", required=True)
    p.add_argument("--type", dest="type_", default="ab_test", choices=DECISION_TYPES)
    p.add_argument("--channel", default="email")
    p.add_argument("--owner")
    p.add_argument("--primary-metric")
    p.add_argument("--secondary-metric", action="append", default=[])
    p.add_argument("--arm", action="append", type=_parse_arm, default=[], help="ID:control|treatment[:description]")
    p.add_argument("--min-delivered", type=int)
    p.add_argument("--min-days", type=int)
    p.add_argument("--segment", action="append", type=_parse_kv, default=[], help=f"KEY=VALUE, KEY in {SEGMENT_KEYS}")
    p.add_argument("--pattern-key", action="append", default=[])
    p.add_argument("--lesson", action="append", default=[], help="shared lesson id applied in the design")
    p.add_argument("--rationale", default="")
    p.add_argument(
        "--audience",
        help="name of the list in the sending tool; two different names count as no shared contacts, "
        "so only use them for lists that really don't overlap",
    )
    p.add_argument(
        "--daily-sends",
        type=int,
        help="most emails this campaign sends per day; required for experiments, checked against the "
        "company's daily cap (client.json limits.daily_send_cap)",
    )
    p.add_argument(
        "--planned-per-arm",
        type=int,
        help="contacts each arm will be sent to (the list size divided by the arms); required for experiments. "
        "Lock refuses a plan too small to answer the test",
    )
    p.add_argument("--holdout-pct", type=float, help="percent of the audience held back and sent nothing (max 50)")
    p.add_argument("--randomization-unit", choices=("contact", "account"))
    p.add_argument("--randomization-method", choices=("sending_tool", "hash", "manual"))
    p.add_argument("--seed", help="seed for a hash split, so it can be rebuilt")

    for name, helptext in (
        ("lock", "lock the pre-registration at launch"),
        ("conclude", "compute results and conclude"),
    ):
        q = sub.add_parser(name, help=helptext)
        q.add_argument("id")
        if name == "lock":
            q.add_argument(
                "--accept-small-sample",
                metavar="REASON",
                help="launch a plan whose audience is too small to answer the test; the reason and the problems"
                " it accepts are sealed into the plan",
            )

    q = sub.add_parser("attach-snapshot", help="map arms to snapshot arms")
    q.add_argument("id")
    q.add_argument("--arm", action="append", type=_parse_attach, required=True, help="ARM=SNAPSHOT_ID:ARM_REF")

    q = sub.add_parser("recheck", help="the one re-check of a win with a guardrail on watch, at its pre-set sample")
    q.add_argument("id")

    q = sub.add_parser("rejudge", help="list concluded results the current rules would change; changes nothing")
    q.add_argument("id", nargs="?")
    q.add_argument("--apply", action="store_true", help="rewrite the one named decision, after the operator approves")

    q = sub.add_parser("verify", help="second-person verification of manual numbers")
    q.add_argument("id")
    q.add_argument("--by", required=True)

    q = sub.add_parser(
        "reseal", help="upgrade a decision locked before seal v2, or seal an unlocked running non-experiment"
    )
    q.add_argument("id")

    q = sub.add_parser("abandon")
    q.add_argument("id")
    q.add_argument("--reason", required=True)

    q = sub.add_parser("promote-winner")
    q.add_argument("id")
    q.add_argument("--mechanism", required=True)
    q.add_argument("--falsifier", required=True)
    q.add_argument("--boundary", required=True)
    q.add_argument("--pattern-key", action="append", default=[])
    q.add_argument("--title")

    q = sub.add_parser("log-anti-pattern")
    q.add_argument("id")
    q.add_argument("--failure-mode", required=True)
    q.add_argument("--suspected-cause", required=True)
    q.add_argument("--do-instead", required=True)
    q.add_argument("--pattern-key", action="append", default=[])
    q.add_argument("--title")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    now = override_clock(args.now)
    try:
        repo = ClientRepo(args.root)
        out: dict[str, Any]
        if args.cmd == "plan":
            seg_keys = {k for k, _ in args.segment}
            if seg_keys - set(SEGMENT_KEYS):
                raise EntryError(f"unknown segment key(s): {', '.join(sorted(seg_keys - set(SEGMENT_KEYS)))}")
            path = plan(
                repo,
                slug=args.slug,
                hypothesis=args.hypothesis,
                arms=args.arm,
                type_=args.type_,
                channel=args.channel,
                owner=args.owner,
                primary_metric=args.primary_metric,
                secondary_metrics=args.secondary_metric,
                min_delivered_per_arm=args.min_delivered,
                min_days=args.min_days,
                segment=dict(args.segment),
                pattern_keys=args.pattern_key,
                lessons_applied=args.lesson,
                rationale=args.rationale,
                audience=args.audience,
                holdout_pct=args.holdout_pct,
                daily_sends=args.daily_sends,
                planned_per_arm=args.planned_per_arm,
                randomization={
                    k: v
                    for k, v in (
                        ("unit", args.randomization_unit),
                        ("method", args.randomization_method),
                        ("seed", args.seed),
                    )
                    if v
                },
                now=now,
            )
            planned = read_frontmatter(path)[0]
            out = {"path": path.relative_to(repo.root).as_posix(), "id": planned["id"]}
            if found := _detectable(repo, planned):
                out["detectable"] = found
            if warnings := lesson_warnings(repo, planned):
                out["warnings"] = warnings
        elif args.cmd == "lock":
            locked = lock(repo, args.id, now, args.accept_small_sample)
            out = {"id": args.id, "status": locked["status"]}
            try:
                earliest = prereg.milestones(locked, repo.config)
            except (KeyError, TypeError, ValueError) as exc:  # the plan is sealed; the display must not say it failed
                earliest = {"none": f"no estimate ({exc!r}); the plan is sealed"}
            if earliest:
                out["earliest"] = earliest
            if found := _detectable(repo, locked):
                out["detectable"] = found
            if warnings := lesson_warnings(repo, locked, launched=True):
                out["warnings"] = warnings
        elif args.cmd == "attach-snapshot":
            out = {"id": args.id, "arm_map": attach_snapshot(repo, args.id, dict(args.arm))["arm_map"]}
        elif args.cmd == "conclude":
            d = conclude(repo, args.id, now)
            r = d.get("results") or {}
            out = {
                "id": args.id,
                "status": d["status"],
                **{k: r.get(k) for k in ("outcome", "confidence", "p_beat_control")},
            }
            if r:
                out["sample"] = sample_check(d, r, repo.config["thresholds"])
            if prereg.recheck_target(r):
                out["recheck"] = prereg.recheck_target(r)
        elif args.cmd == "recheck":
            r = recheck(repo, args.id, now)["results"]
            out = {"id": args.id, **{k: r.get(k) for k in ("outcome", "confidence", "p_beat_control", "warnings")}}
        elif args.cmd == "rejudge":
            out = {"changed": rejudge(repo, args.id, apply=args.apply, now=now), "applied": args.apply}
        elif args.cmd == "verify":
            out = {"id": args.id, "verified_by": verify_manual(repo, args.id, args.by)["verified_by"]}
        elif args.cmd == "reseal":
            out = {"id": args.id, "prereg_hash": reseal(repo, args.id, now)["prereg"]["prereg_hash"]}
        elif args.cmd == "abandon":
            out = {"id": args.id, "status": abandon(repo, args.id, args.reason, now)["status"]}
        elif args.cmd == "promote-winner":
            path = promote_winner(
                repo,
                args.id,
                mechanism=args.mechanism,
                falsifier=args.falsifier,
                boundary=args.boundary,
                pattern_keys=args.pattern_key,
                title=args.title,
                now=now,
            )
            out = {"path": path.relative_to(repo.root).as_posix()}
        else:
            path = log_anti_pattern(
                repo,
                args.id,
                failure_mode=args.failure_mode,
                suspected_cause=args.suspected_cause,
                do_instead=args.do_instead,
                pattern_keys=args.pattern_key,
                title=args.title,
                now=now,
            )
            out = {"path": path.relative_to(repo.root).as_posix()}
    except (EntryError, prereg.PreregError, provenance.ProvenanceError, stats.StatsError, ValueError) as exc:
        print(f"new_entry: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
