"""Repository validation: schemas plus every cross-check in spec §3.8.

Used by `scripts/validate.py`, pre-commit, and CI in every repo type.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from gtm.brain import index as gindex
from gtm.core.config import client_limits, load_config
from gtm.core.schema import validate as schema_validate
from gtm.core.util import (
    FrontmatterError,
    canonical_json,
    load_yaml,
    parse_date,
    parse_ts,
    read_frontmatter,
    read_json,
)
from gtm.experiments import prereg, promotion, provenance, stats
from gtm.safety import anonymize, compliance
from gtm.sending import connector as sending

TEXT_SUFFIXES = {".md", ".json", ".yaml", ".yml", ".txt", ".csv", ".jsonl"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".gtm", ".pytest_cache"}

DECISION_FILE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-([a-z0-9-]+)-([a-z0-9]{4})\.md\Z")
SNAPSHOT_FILE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{4})Z-([a-z0-9]+)-([a-z0-9]+)\.json\Z")
SHARED_PREFIX = {"lessons": "les", "patterns": "pat", "anti-patterns": "anti"}


@dataclass(frozen=True, order=True)
class Issue:
    path: str
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: [{self.rule}] {self.message}"


class _Ctx:
    def __init__(self, root: Path, display_root: Path, denylist: list[str]) -> None:
        self.root = root
        self.display_root = display_root
        self.denylist = denylist
        self.issues: list[Issue] = []
        try:
            self.config = load_config(root)
            self.banned = compliance.load_banned(root)
            self.taxonomy = compliance.load_taxonomy_keys(root)
        except ValueError as exc:  # report a corrupt config or taxonomy instead of crashing
            self.add(root, "parse", f"config or taxonomy is not valid JSON: {exc}")
            self.config, self.banned, self.taxonomy = load_config(None), compliance.load_banned(None), None

    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.display_root).as_posix()
        except ValueError:
            return path.as_posix()

    def add(self, path: Path, rule: str, message: str) -> None:
        self.issues.append(Issue(self.rel(path), rule, message))

    def add_all(self, path: Path, rule: str, messages: Iterable[str]) -> None:
        for m in messages:
            self.add(path, rule, m)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def iter_text_files(root: Path, exclude: Iterable[str] = ()) -> list[Path]:
    excluded = {root / e for e in exclude}
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        if any(p == e or e in p.parents for e in excluded):
            continue
        if p.is_file() and p.suffix in TEXT_SUFFIXES:
            out.append(p)
    return out


def _load_json(ctx: _Ctx, path: Path) -> Any:
    try:
        return read_json(path)
    except (ValueError, OSError) as exc:
        ctx.add(path, "parse", f"invalid JSON: {exc}")
        return None


def _load_fm(ctx: _Ctx, path: Path) -> dict[str, Any] | None:
    try:
        data, _ = read_frontmatter(path)
    except (FrontmatterError, OSError, UnicodeDecodeError) as exc:
        ctx.add(path, "parse", str(exc))
        return None
    return data


def _scan_pii_and_secrets(ctx: _Ctx, files: Iterable[Path]) -> None:
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for f in anonymize.find_pii(text):
            ctx.add(path, "pii", f"line {f.line}: possible {f.kind} ({f.redacted()})")
        for f in anonymize.find_secrets(text):
            ctx.add(path, "secret", f"line {f.line}: key-like value ({f.redacted()})")


def _scan_identity(ctx: _Ctx, files: Iterable[Path], denylist: list[str]) -> None:
    if not denylist:
        return
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for f in anonymize.find_identifiers(text, denylist):
            ctx.add(path, "identity", f"line {f.line}: client identifier '{f.match}'")


def _check_unique_ids(ctx: _Ctx, items: Sequence[tuple[Path, Mapping[str, Any]]]) -> None:
    seen: dict[str, Path] = {}
    for path, data in items:
        id_ = data.get("id")
        if not isinstance(id_, str):
            continue
        if id_ in seen:
            ctx.add(path, "id", f"duplicate id '{id_}' (also in {ctx.rel(seen[id_])})")
        else:
            seen[id_] = path


def _check_index(ctx: _Ctx) -> None:
    path = ctx.root / gindex.INDEX_NAME
    if not path.is_file():
        ctx.add(path, "index", "index.json is missing; run scripts/build_index.py")
        return
    try:
        fresh = gindex.is_fresh(ctx.root)
    except (ValueError, OSError) as exc:
        ctx.add(path, "index", f"cannot build index: {exc}")
        return
    if not fresh:
        ctx.add(path, "index", "index.json is stale; run scripts/build_index.py (never hand-edit it)")


def _playbook_files(root: Path) -> list[Path]:
    base = root / "playbooks"
    if not base.is_dir():
        return []
    return sorted(p for p in base.rglob("*") if p.is_file() and p.suffix in {".yaml", ".yml"})


def _check_playbook(
    ctx: _Ctx, path: Path, *, shared: bool, decisions: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    try:
        pb = load_yaml(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as exc:
        ctx.add(path, "parse", f"invalid YAML: {exc}")
        return None
    if not isinstance(pb, dict):
        ctx.add(path, "parse", "playbook must be a YAML mapping")
        return None
    errs = schema_validate("playbook", pb)
    ctx.add_all(path, "schema", [e for e in errs if "'compliance' is a required property" not in e])
    if errs:
        ctx.add_all(path, "compliance", compliance.check_playbook_compliance(pb, shared=shared))
        return pb
    expected_scope = "shared" if shared else "client"
    if pb["scope"] != expected_scope:
        ctx.add(path, "schema", f"playbooks in this repo must have scope: {expected_scope}")
    if path.stem != pb["id"]:
        ctx.add(path, "id", f"file name must be {pb['id']}{path.suffix}")
    if path.parent.name != pb["channel"]:
        ctx.add(path, "id", f"playbook must live under playbooks/{pb['channel']}/")
    ctx.add_all(path, "compliance", compliance.check_playbook_compliance(pb, shared=shared))
    ctx.add_all(
        path,
        "compliance",
        compliance.check_pattern_keys(compliance.playbook_pattern_keys(pb), ctx.banned, ctx.taxonomy),
    )
    if not shared:
        for step in pb["sequence"]:
            for variant in step["variants"]:
                ref = variant.get("body_template_ref")
                if ref and not (ctx.root / ref).is_file():
                    ctx.add(path, "reference", f"body_template_ref '{ref}' does not exist")
        for ref in (pb.get("source") or {}).get("decision_refs") or []:
            if ref not in (decisions or {}):
                ctx.add(path, "reference", f"source.decision_refs '{ref}' does not exist")
    elif "{{" not in canonical_json(pb):
        ctx.add(path, "anonymize", "shared playbook text must be generalized with {{placeholders}}")
    return pb


# --------------------------------------------------------------------------- #
# Client repo
# --------------------------------------------------------------------------- #


def _check_decision(
    ctx: _Ctx,
    path: Path,
    d: dict[str, Any],
    snaps: dict[str, tuple[Path, dict[str, Any]]],
    own_terms: list[str],
) -> None:
    errs = schema_validate("decision", d)
    ctx.add_all(path, "schema", errs)
    if errs:
        return
    m = DECISION_FILE_RE.match(path.name)
    if not m:
        ctx.add(path, "id", "file name must be YYYY-MM-DD-<slug>-<rand4>.md")
    else:
        expected = f"dec-{m.group(1)}{m.group(2)}{m.group(3)}-{m.group(4)}-{m.group(5)}"
        if d["id"] != expected:
            ctx.add(path, "id", f"id '{d['id']}' does not match file name (expected '{expected}')")
    for f in anonymize.find_identifiers(d["id"], own_terms):
        ctx.add(path, "identity", f"entry id contains client identifier '{f.match}'")
    ctx.add_all(path, "prereg", prereg.verify(d))
    p = d.get("prereg") or {}
    ctx.add_all(
        path, "compliance", compliance.check_pattern_keys(p.get("pattern_keys") or [], ctx.banned, ctx.taxonomy)
    )
    if d.get("type") not in prereg.EXPERIMENT_TYPES:
        return
    if d.get("status") == "planned" and d.get("results"):
        ctx.add(path, "provenance", "planned decision must not have results")
    if d.get("results") or d.get("status") == "concluded":
        prov_errors = provenance.verify_results(d, snaps, ctx.config)
        ctx.add_all(path, "provenance", prov_errors)
        if not prov_errors and d.get("status") == "concluded":
            _check_peeking(ctx, path, d, snaps)
    if d.get("status") == "concluded" and not d.get("ended"):
        ctx.add(path, "schema", "concluded decision must set 'ended'")
    if d.get("concluded_at") and d.get("ended") and parse_ts(d["concluded_at"]).date().isoformat() != d["ended"]:
        ctx.add(path, "provenance", "'ended' is not the day the test was concluded ('concluded_at')")


def _check_peeking(ctx: _Ctx, path: Path, d: dict[str, Any], snaps: dict[str, tuple[Path, dict[str, Any]]]) -> None:
    err = peeking_error(d, snaps, ctx.config)
    if err:
        ctx.add(path, "peeking", f"concluded too early: {err}")
    if d.get("recheck"):
        ctx.add_all(path, "recheck", recheck_errors(d, snaps, ctx.config))


def peeking_error(
    d: Mapping[str, Any], snaps: Mapping[str, tuple[Path, Mapping[str, Any]]], config: Mapping[str, Any] | None
) -> str | None:
    """Why a concluded decision's results break the peeking rules, or None."""
    counts, _ = provenance.resolve_arm_map(d, snaps)
    if d.get("concluded_at"):
        at = parse_ts(d["concluded_at"])
    elif not d.get("ended"):
        return None  # reported separately ("concluded decision must set 'ended'")
    else:
        ended = parse_date(d["ended"])
        at = parse_ts(f"{ended.isoformat()}T23:59:59Z")
    pulled_at = provenance.earliest_pull(d, snaps)
    blockers, breach = prereg.conclude_blockers(d, counts, at, config, pulled_at)
    return prereg.early_conclusion_error(blockers, breach, (d.get("results") or {}).get("outcome"))


def recheck_errors(
    d: Mapping[str, Any], snaps: Mapping[str, tuple[Path, Mapping[str, Any]]], config: Mapping[str, Any] | None
) -> list[str]:
    """A re-check must start from a watched win and use the pulls the rule picks, never ones chosen by hand."""
    # Runs only once results verify, and they can't verify unless the first numbers recompute too.
    target = prereg.recheck_target(provenance.first_results(d, snaps, config, provenance.recorded_engine(d)))
    if target is None:
        return ["re-checked, but the first result was not a win with a guardrail on watch"]
    try:
        expected, late = provenance.recheck_arm_map(d, d["recheck"]["first_arm_map"], snaps, target)
    except provenance.ProvenanceError as exc:
        return [f"re-checked on numbers the rule doesn't allow: {exc}"]
    if d.get("arm_map") != expected or d["recheck"].get("late_snapshot") != late:
        snap = next(iter(expected.values()))["snapshot"]
        unit = stats.metric_for(str(d["prereg"].get("primary_metric"))).denominator
        return [
            f"a re-check must use {snap} (the first pull with arm {target['arm']} at {target['at_delivered']}"
            f" {unit}) and {late} (the first pull {prereg.RECHECK_SETTLE_DAYS} days after it)"
        ]
    return []


def _decision_for(ctx: _Ctx, path: Path, ref: Any, decisions: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    d = decisions.get(str(ref))
    if d is None:
        ctx.add(path, "reference", f"decision_ref '{ref}' does not exist")
    return d


def _check_winner(ctx: _Ctx, path: Path, w: dict[str, Any], decisions: dict[str, dict[str, Any]]) -> None:
    errs = schema_validate("winner", w)
    ctx.add_all(path, "schema", errs)
    if errs:
        return
    ctx.add_all(path, "winner", winner_rule_errors(w, decisions.get(w["decision_ref"]), ctx.banned, ctx.taxonomy))


def winner_rule_errors(
    w: Mapping[str, Any],
    d: Mapping[str, Any] | None,
    banned: Mapping[str, str],
    taxonomy: set[str] | None = None,
) -> list[str]:
    """Spec §3.4: rules a winner must satisfy (shared with new_entry.py)."""
    errors: list[str] = []
    why = w.get("why_it_won") or {}
    for key in ("mechanism", "pattern_keys", "evidence_refs", "falsifier", "boundary"):
        if not why.get(key):
            errors.append(f"why_it_won.{key} is required")
    if len(str(why.get("mechanism") or "")) < 80:
        errors.append("why_it_won.mechanism must be at least 80 characters and name the buyer-side cause")
    errors.extend(compliance.check_pattern_keys(why.get("pattern_keys") or [], banned, taxonomy))
    if d is None:
        errors.append(f"decision_ref '{w.get('decision_ref')}' does not exist")
        return errors
    results = d.get("results") or {}
    if d.get("status") != "concluded" or results.get("outcome") != "win":
        errors.append("decision must be concluded with outcome 'win'")
    conf = str(results.get("confidence", "insufficient"))
    if not stats.confidence_at_least(conf, "medium"):
        hint = " (manual provenance without verified_by caps at low)" if d.get("provenance") == "manual" else ""
        errors.append(f"decision confidence is '{conf}', below 'medium'{hint}")
    if results.get("guardrails_ok") is not True:
        errors.append("decision failed guardrails")
    if w.get("confidence") != results.get("confidence"):
        errors.append("winner confidence must equal the decision's computed confidence")
    if d.get("id") not in (why.get("evidence_refs") or []):
        errors.append("why_it_won.evidence_refs must include decision_ref")
    # Everything measured is copied from the decision, never typed.
    expected = {
        "channel": d.get("channel"),
        "lift": results.get("lift"),
        "validation_level": results.get("validation_level"),
        "segment": (d.get("prereg") or {}).get("segment") or {},
    }
    for key, value in expected.items():
        if (w.get(key) or ({} if key == "segment" else None)) != value:
            errors.append(f"winner {key} must equal the decision's {key} (it is copied, never edited)")
    return errors


def _check_one_winner_per_decision(ctx: _Ctx, winners: list[tuple[Path, dict[str, Any]]]) -> None:
    first: dict[str, Path] = {}
    for path, w in winners:
        ref = str(w.get("decision_ref"))
        if ref in first:
            ctx.add(path, "winner", f"decision {ref} already has a winner ({first[ref].name}); one per decision")
        else:
            first[ref] = path


def _check_client_anti_pattern(ctx: _Ctx, path: Path, a: dict[str, Any], decisions: dict[str, dict[str, Any]]) -> None:
    errs = schema_validate("client-anti-pattern", a)
    ctx.add_all(path, "schema", errs)
    if errs:
        return
    ctx.add_all(path, "compliance", compliance.check_pattern_keys(a["pattern_keys"], ctx.banned, ctx.taxonomy))
    d = _decision_for(ctx, path, a["decision_ref"], decisions)
    if d is None:
        return
    results = d.get("results") or {}
    if d.get("status") != "concluded" or results.get("outcome") != "loss":
        ctx.add(path, "anti_pattern", "decision must be concluded with outcome 'loss'")
    if a.get("confidence") != results.get("confidence"):
        ctx.add(path, "anti_pattern", "confidence must equal the decision's computed confidence")
    if results.get("guardrails_ok") is False and a.get("failure_class") != "deliverability":
        ctx.add(path, "anti_pattern", "guardrail-driven failures must set failure_class: deliverability")


def _check_adapter_versions(
    ctx: _Ctx, snaps: Sequence[tuple[Path, Mapping[str, Any]]], channel: str, adapter: Mapping[str, Any] | None
) -> None:
    """One adapter version means one mapping per channel: a changed mapping needs a new version (D24)."""
    used: dict[str, set[str]] = {}
    for _, snap in snaps:
        if snap.get("channel") != channel:
            continue
        if snap.get("source") == sending.SOURCE and isinstance(snap.get("adapter_sha256"), str):
            used.setdefault(str(snap.get("connector_version")), set()).add(snap["adapter_sha256"])
    path = ctx.root / sending.adapter_path(ctx.root, channel)
    for version, hashes in sorted(used.items()):
        if len(hashes) > 1:
            ctx.add(path, "provenance", f"snapshots read with adapter {version} used {len(hashes)} different mappings")
    if adapter is not None:
        hashes = used.get(str(adapter["version"]), set())
        if hashes and sending.adapter_sha256(adapter) not in hashes:
            ctx.add(
                path,
                "provenance",
                f"the mapping changed since snapshots were read with version {adapter['version']}; bump the version",
            )


def validate_client(ctx: _Ctx) -> None:
    root = ctx.root
    client = _load_json(ctx, root / "client.json")
    own_terms: list[str] = []
    if client is not None and not isinstance(client, dict):
        ctx.add(root / "client.json", "schema", "must hold the company's details by name (a JSON object)")
    if isinstance(client, dict):
        ctx.add_all(root / "client.json", "schema", schema_validate("client", client))
        for name, conn in (client.get("connectors") or {}).items():
            ref = str((conn or {}).get("secret_ref", ""))
            if not anonymize.is_valid_secret_ref(ref):
                ctx.add(
                    root / "client.json",
                    "secret",
                    f"connectors.{name}.secret_ref must be op://, vault:, env: or keychain:",
                )
        own_terms = anonymize.denylist_from_clients([client])
        conn = (client.get("connectors") or {}).get("sending") or {}
        stray = sorted(set(map(str, conn.get("metrics_tools") or [])) - set(map(str, conn.get("read_tools") or [])))
        if stray:
            ctx.add(root / "client.json", "schema", f"connectors.sending.metrics_tools not in read_tools: {stray}")
        writes = sorted({str(t) for t in conn.get("read_tools") or [] if sending.named_like_write(str(t))})
        if writes:
            ctx.add(
                root / "client.json",
                "schema",
                f"connectors.sending.read_tools names tools that change something, which always ask: {writes}; "
                "remove them from connectors.sending.read_tools in client.json",
            )
    adapters: dict[str, dict[str, Any]] = {}
    mapped, unread = sending.channel_adapters(root)
    for channel, rel in mapped.items():
        try:
            adapters[channel] = sending.load_adapter(root, channel)
        except sending.ConnectorError as exc:
            ctx.add(root / rel, "schema", str(exc))
    for rel in unread:
        names = ", ".join(f"sending-{c}.json" for c in stats.CHANNEL_GUARDRAILS if c != "email")
        ctx.add(root / rel, "schema", f"no channel reads this file: use {names}, or sending.json for email")

    snaps = provenance.load_snapshots(root)
    seen_snaps: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted((root / "snapshots").glob("*.json")) if (root / "snapshots").is_dir() else []:
        data = _load_json(ctx, path)
        if isinstance(data, dict):
            seen_snaps.append((path, data))
        elif data is not None:
            ctx.add(path, "schema", "snapshot must be a JSON object")
    for snap_path, snap in seen_snaps:
        ctx.add_all(snap_path, "schema", schema_validate("snapshot", snap))
        ctx.add_all(snap_path, "provenance", provenance.verify_snapshot(snap))
        m = SNAPSHOT_FILE_RE.match(snap_path.name)
        if m:
            expected = f"snap-{m.group(1)}{m.group(2)}{m.group(3)}T{m.group(4)}Z-{m.group(5)}-{m.group(6)}"
            if snap.get("id") != expected:
                ctx.add(snap_path, "id", f"id '{snap.get('id')}' does not match file name (expected '{expected}')")
        else:
            ctx.add(snap_path, "id", "file name must be YYYY-MM-DDTHHMMZ-<source>-<ref>.json")
    _check_unique_ids(ctx, seen_snaps)
    for channel in sorted({str(s.get("channel")) for _, s in seen_snaps}):
        read_with = channel if channel in mapped else "email"  # a channel with no file of its own reads email's
        _check_adapter_versions(ctx, seen_snaps, channel, adapters.get(read_with))

    decisions: dict[str, dict[str, Any]] = {}
    loaded: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted((root / "decisions").glob("*.md")) if (root / "decisions").is_dir() else []:
        d = _load_fm(ctx, path)
        if d is None:
            continue
        loaded.append((path, d))
        if isinstance(d.get("id"), str):
            decisions[d["id"]] = d
        _check_decision(ctx, path, d, snaps, own_terms)
    _check_unique_ids(ctx, loaded)
    cap = client_limits(client if isinstance(client, dict) else {})["daily_send_cap"]
    sends = sum(int((d.get("prereg") or {}).get("daily_sends") or 0) for _, d in loaded if d.get("status") == "running")
    if sends > cap:
        ctx.add(
            root / "client.json",
            "limits",
            f"running campaigns state {sends} daily sends, over the daily cap of {cap}: "
            "conclude or abandon one, or raise limits.daily_send_cap",
        )
    running = [(p, d) for p, d in loaded if d.get("status") == "running" and prereg.is_experiment(d)]
    for i, (path, d) in enumerate(running):
        for _, other in running[i + 1 :]:
            if prereg.overlaps(d, other):
                ctx.add(path, "prereg", f"runs at the same time as overlapping experiment {other.get('id')}")

    entries: list[tuple[Path, dict[str, Any]]] = []
    for sub, checker in (("winners", _check_winner), ("anti-patterns", _check_client_anti_pattern)):
        for path in sorted((root / sub).glob("*.md")) if (root / sub).is_dir() else []:
            data = _load_fm(ctx, path)
            if data is not None:
                entries.append((path, data))
                checker(ctx, path, data, decisions)
    _check_unique_ids(ctx, entries)
    _check_one_winner_per_decision(ctx, [(p, e) for p, e in entries if p.parent.name == "winners"])

    for path in _playbook_files(root):
        _check_playbook(ctx, path, shared=False, decisions=decisions)

    files = iter_text_files(root, exclude=("shared",))
    _scan_pii_and_secrets(ctx, files)
    others = [t for t in ctx.denylist if t.lower() not in {o.lower() for o in own_terms}]
    _scan_identity(ctx, files, others)
    _check_index(ctx)


# --------------------------------------------------------------------------- #
# Shared brain
# --------------------------------------------------------------------------- #


def _check_shared_entry(ctx: _Ctx, path: Path, top: str, e: dict[str, Any]) -> None:
    errs = schema_validate("lesson", e)
    ctx.add_all(path, "schema", errs)
    if errs:
        return
    prefix = SHARED_PREFIX[top]
    if not str(e["id"]).startswith(prefix + "-"):
        ctx.add(path, "id", f"entries under {top}/ must have ids starting with '{prefix}-'")
    if top == "anti-patterns" and e["polarity"] != "negative":
        ctx.add(path, "schema", "shared anti-patterns must have polarity: negative")
    ctx.add_all(path, "compliance", compliance.check_pattern_keys(e["pattern_keys"], ctx.banned, ctx.taxonomy))
    if e["status"] == "active":
        for problem in promotion.scope_problems(e["evidence"], e["scope"], ctx.config["promotion"], e["polarity"]):
            ctx.add(path, "promotion", f"active {e['scope']} entry: {problem}")
    if e["status"] in {"active", "candidate"}:
        ctx.add_all(path, "promotion", promotion.summary_problems(e))
    if "{{" not in e["mechanism"] and e["status"] in {"active", "candidate"}:
        ctx.add(path, "anonymize", "mechanism must be generalized with {{placeholders}}")


def validate_shared(ctx: _Ctx) -> None:
    root = ctx.root
    for rel, name in (
        ("config/gtm.json", "config"),
        ("taxonomy/patterns.json", "taxonomy-patterns"),
        ("taxonomy/banned.json", "taxonomy-banned"),
    ):
        path = root / rel
        if not path.is_file():
            ctx.add(path, "schema", f"{rel} is required in the shared brain")
            continue
        data = _load_json(ctx, path)
        if data is not None:
            ctx.add_all(path, "schema", schema_validate(name, data))
    banned_keys = set(ctx.banned)
    if ctx.taxonomy is not None:
        overlap = sorted(banned_keys & ctx.taxonomy)
        if overlap:
            ctx.add(
                root / "taxonomy/patterns.json", "compliance", f"banned keys present in taxonomy: {', '.join(overlap)}"
            )
    entries: list[tuple[Path, dict[str, Any]]] = []
    for top in SHARED_PREFIX:
        for path in sorted((root / top).glob("*.md")) if (root / top).is_dir() else []:
            e = _load_fm(ctx, path)
            if e is not None:
                entries.append((path, e))
                _check_shared_entry(ctx, path, top, e)
    for path in sorted((root / "frameworks").glob("*.md")) if (root / "frameworks").is_dir() else []:
        fw = _load_fm(ctx, path)
        if fw is not None:
            entries.append((path, fw))
            ctx.add_all(path, "schema", schema_validate("framework", fw))
    for path in _playbook_files(root):
        pb = _check_playbook(ctx, path, shared=True)
        if pb is not None:
            entries.append((path, pb))
    _check_unique_ids(ctx, entries)
    files = iter_text_files(root)
    for path in files:
        if "TODO(review)" in path.read_text(encoding="utf-8", errors="replace"):
            ctx.add(path, "review", "unfinished weekly-review text: replace every TODO(review)")
    _scan_pii_and_secrets(ctx, files)
    _scan_identity(ctx, files, ctx.denylist)
    _check_index(ctx)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def validate_repo(root: Path, denylist: Iterable[str] | None = None, display_root: Path | None = None) -> list[Issue]:
    """Validate a client repo, shared brain, or review workspace."""
    root = root.resolve()
    display_root = (display_root or root).resolve()
    terms = sorted(set(denylist or []))
    kind = gindex.repo_kind(root)
    if kind == "review":
        issues: list[Issue] = []
        registry_path = root / "registry" / "clients.json"
        if registry_path.is_file():
            registry = read_json(registry_path)
            reg_ctx = _Ctx(root, display_root, terms)
            reg_ctx.add_all(registry_path, "schema", schema_validate("registry", registry))
            issues.extend(reg_ctx.issues)
            terms = sorted(set(terms) | set(anonymize.denylist_from_registry(registry)))
        # A fresh clone of the personal review workspace has only the registry; shared/ and
        # clients/ are local working copies that are never committed.
        if (root / "shared").is_dir():
            issues.extend(validate_repo(root / "shared", terms, display_root))
        for client_dir in sorted((root / "clients").iterdir()) if (root / "clients").is_dir() else []:
            if client_dir.is_dir():
                issues.extend(validate_repo(client_dir, terms, display_root))
        return sorted(issues)
    ctx = _Ctx(root, display_root, terms)
    if kind in ("client", "shared"):
        try:
            (validate_client if kind == "client" else validate_shared)(ctx)
        except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:  # the schema names the file
            ctx.add(root, "schema", "a file holds a value of the wrong kind, so the check couldn't finish "
                    f"({type(exc).__name__}: {exc}). Fix the problems listed with this one, then run it again"
                    )  # fmt: skip
    else:
        ctx.add(root, "kind", "not a client repo, shared brain, or review workspace")
    return sorted(ctx.issues)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="validate.py", description="Schema, prereg, provenance, compliance and leak lint."
    )
    ap.add_argument("root", nargs="?", type=Path, default=Path.cwd())
    ap.add_argument("--registry", type=Path, help="registry/clients.json used as an identity denylist")
    ap.add_argument("--denylist-file", type=Path)
    ap.add_argument("--no-env", action="store_true", help="ignore $CLIENT_DENYLIST")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    terms: set[str] = set()
    try:
        if args.registry:
            terms.update(anonymize.denylist_from_registry(read_json(args.registry)))
        if args.denylist_file:
            terms.update(anonymize.denylist_from_env(args.denylist_file.read_text(encoding="utf-8")))
        if not args.no_env:
            terms.update(anonymize.denylist_from_env())
        issues = validate_repo(args.root, sorted(terms))
    except (OSError, ValueError) as exc:  # the list of companies, or this folder's kind, can't be read
        print(f"validate: error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([i.__dict__ for i in issues], indent=2))
    else:
        for issue in issues:
            print(issue)
        print(f"validate: {len(issues)} issue(s) in {args.root}", file=sys.stderr)
    return 1 if issues else 0
