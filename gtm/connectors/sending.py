"""Vendor-neutral sending-tool connector (spec §11, D24): the `sending/1` contract.

The brain asks a sending tool for two things it stores: per-arm counts (a metric snapshot) and a
sequence's structure and copy (a playbook). Each company workspace declares how its tool's output
maps onto the contract in `connectors/sending.json` (the *adapter*), so the numbers in a snapshot
come from a declared, versioned mapping, never from a judgment made in conversation.

Adapter (`connectors/sending.json`, schema `sending-adapter`):

    {
      "schema_version": 1,
      "contract": "sending/1",
      "version": "1.0.0",                      # bump whenever the mapping changes
      "metrics": {
        "campaign_ref": "campaign.id",          # dotted path in the tool's output (optional)
        "arms": "arms",                         # path to the list of per-arm rows ("" = the output itself)
        "arm_ref": "id",                        # path inside one row
        "counters": {                           # contract counter -> how to read it from one row
          "contacted": "sent",                                  # a path
          "bounces": {"sum": ["hard_bounces", "soft_bounces"]}, # a sum of paths
          "delivered": {"difference": ["contacted", "bounces"]},# counter minus counter
          "positive_replies": {"labels": "reply_labels", "count": ["interested", "referral"]}
        }
      }
    }

`labels` reads a mapping of label -> count and sums the listed labels; matching ignores case. A path
that is missing from the output is an error naming the path, so a wrong mapping surfaces at once,
unless the counter is listed in `metrics.optional` (then it is left out of the arm, and so is any
difference that needs it).

The sequence side is the contract's own neutral shape (`SEQUENCE_KEYS`): Claude transcribes the
tool's sequence into it and `build_playbook` turns it into an A1 playbook plus body files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from gtm import index as gindex
from gtm.schema import validate as schema_validate
from gtm.snapshots import NUMERIC_FIELDS, SnapshotError, normalize, store
from gtm.util import dump_yaml, is_slug, parse_date, parse_ts, rand4, utcnow

CONTRACT = "sending/1"
SOURCE = "sending"
ADAPTER_PATH = Path("connectors") / "sending.json"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
STOP_ON = ("reply", "bounce", "unsubscribe", "meeting", "positive_reply")
VARIANT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}$")
TRACKING = ("opens", "links")

IDENTITY_ADAPTER: dict[str, Any] = {
    "schema_version": 1,
    "contract": CONTRACT,
    "version": "1.0.0",
    "metrics": {
        "campaign_ref": "campaign_ref",
        "arms": "arms",
        "arm_ref": "arm_ref",
        "optional": ["replies", "meetings", "bounces", "spam_complaints", "unsubscribes"],
        "counters": {
            name: name
            for name in (
                "contacted",
                "delivered",
                "positive_replies",
                "replies",
                "meetings",
                "bounces",
                "spam_complaints",
                "unsubscribes",
            )
        },
    },
}


class ConnectorError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Adapter
# --------------------------------------------------------------------------- #


def check_adapter(adapter: Mapping[str, Any]) -> dict[str, Any]:
    errors = schema_validate("sending-adapter", adapter)
    if errors:
        raise ConnectorError("connectors/sending.json: " + "; ".join(errors))
    counters = adapter["metrics"]["counters"]
    unknown = sorted(set(counters) - set(NUMERIC_FIELDS))
    if unknown:
        raise ConnectorError(f"connectors/sending.json: unknown counters {', '.join(unknown)}")
    stray = sorted(set(adapter["metrics"].get("optional", [])) - set(counters))
    if stray:
        raise ConnectorError(f"connectors/sending.json: optional lists unmapped counters {', '.join(stray)}")
    for name, spec in counters.items():
        if isinstance(spec, Mapping) and "difference" in spec:
            missing = [c for c in spec["difference"] if c not in counters or c == name]
            if missing:
                raise ConnectorError(f"counter '{name}': difference refers to unmapped counters {missing}")
            if any(isinstance(counters[c], Mapping) and "difference" in counters[c] for c in spec["difference"]):
                raise ConnectorError(f"counter '{name}': a difference can only use directly mapped counters")
    return dict(adapter)


def load_adapter(root: Path) -> dict[str, Any]:
    """The workspace's adapter, or the identity adapter when the tool already speaks the contract."""
    path = root / ADAPTER_PATH
    if not path.is_file():
        return check_adapter(IDENTITY_ADAPTER)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConnectorError(f"connectors/sending.json is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ConnectorError("connectors/sending.json must be a JSON object")
    return check_adapter(data)


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #

_MISSING = object()


def _get(data: Any, path: str) -> Any:
    if path == "":
        return data
    cur = data
    for part in path.split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _need(row: Any, path: str, where: str) -> Any:
    value = _get(row, path)
    if value is _MISSING:
        raise ConnectorError(f"{where}: the tool's output has no '{path}' (check connectors/sending.json)")
    return value


def _present(row: Any, spec: Any) -> bool:
    paths = [spec] if isinstance(spec, str) else spec.get("sum") or [spec.get("labels", "")]
    return all(_get(row, p) is not _MISSING for p in paths)


def _num(value: Any, where: str) -> int:
    if isinstance(value, bool):
        raise ConnectorError(f"{where} must be a count, got {value!r}")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or value < 0:
        raise ConnectorError(f"{where} must be a non-negative count, got {value!r}")
    return value


def _counter(row: Any, name: str, spec: Any, done: Mapping[str, int], where: str) -> int:
    label = f"{where} {name}"
    if isinstance(spec, str):
        return _num(_need(row, spec, label), label)
    if "sum" in spec:
        return sum(_num(_need(row, p, label), f"{label} ({p})") for p in spec["sum"])
    if "labels" in spec:
        table = _need(row, spec["labels"], label)
        if not isinstance(table, Mapping):
            raise ConnectorError(f"{label}: '{spec['labels']}' must map labels to counts")
        wanted = {str(x).lower() for x in spec["count"]}
        return sum(_num(v, f"{label} ({k})") for k, v in table.items() if str(k).lower() in wanted)
    first, second = spec["difference"]
    value = done[first] - done[second]
    if value < 0:
        raise ConnectorError(f"{label}: {first} minus {second} is negative")
    return value


def map_metrics(adapter: Mapping[str, Any], raw: Any, campaign_ref: str | None = None) -> dict[str, Any]:
    """The tool's raw output -> `{campaign_ref, arms}` holding only contract counters."""
    m = adapter["metrics"]
    rows = _need(raw, m.get("arms", "arms"), "arms")
    if not isinstance(rows, list) or not rows:
        raise ConnectorError(f"'{m.get('arms', 'arms')}' must be a non-empty list of arms")
    cref = campaign_ref
    if cref is None and m.get("campaign_ref"):
        found = _get(raw, m["campaign_ref"])
        cref = None if found is _MISSING else str(found)
    if not cref:
        raise ConnectorError("no campaign ref: pass --campaign-ref or map metrics.campaign_ref")
    counters: Mapping[str, Any] = m["counters"]
    direct = [n for n, s in counters.items() if not (isinstance(s, Mapping) and "difference" in s)]
    derived = [n for n in counters if n not in direct]
    optional = set(m.get("optional", []))
    arms = []
    for i, row in enumerate(rows):
        where = f"arm {i + 1}"
        arm: dict[str, Any] = {"arm_ref": str(_need(row, m["arm_ref"], f"{where} arm_ref"))}
        values: dict[str, int] = {}
        for name in direct + derived:
            spec = counters[name]
            needs = spec["difference"] if isinstance(spec, Mapping) and "difference" in spec else []
            if name in optional and (any(c not in values for c in needs) or not (needs or _present(row, spec))):
                continue
            if any(c not in values for c in needs):
                raise ConnectorError(f"{where} {name}: the tool returned no {' or '.join(needs)}")
            values[name] = _counter(row, name, spec, values, where)
        arm.update(values)
        arms.append(arm)
    return {"campaign_ref": cref, "arms": arms}


# --------------------------------------------------------------------------- #
# Sequences -> playbooks
# --------------------------------------------------------------------------- #

SEQUENCE_KEYS = ("campaign_ref", "steps", "tracking", "daily_cap_per_inbox", "warmup_required")


def check_sequence(seq: Mapping[str, Any]) -> list[str]:
    """Problems with a neutral sequence description (the contract's sequence shape)."""
    problems: list[str] = []
    extra = sorted(set(seq) - set(SEQUENCE_KEYS))
    if extra:
        problems.append(f"unknown sequence fields: {', '.join(extra)}")
    steps = seq.get("steps")
    if not isinstance(steps, list) or not steps:
        return [*problems, "steps must be a non-empty list"]
    for n, step in enumerate(steps, start=1):
        if not isinstance(step, Mapping):
            problems.append(f"step {n} must be an object")
            continue
        delay = step.get("delay_days", 0)
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            problems.append(f"step {n}: delay_days must be a non-negative integer")
        variants = step.get("variants")
        if not isinstance(variants, list) or not variants:
            problems.append(f"step {n}: variants must be a non-empty list")
            continue
        ids = [v.get("id") for v in variants if isinstance(v, Mapping)]
        if len(ids) != len(variants) or any(not isinstance(i, str) or not VARIANT_ID_RE.match(i) for i in ids):
            problems.append(f"step {n}: every variant needs an id of 1-16 letters, digits, - or _")
        elif len(set(ids)) != len(ids):
            problems.append(f"step {n}: variant ids must be unique")
        for v in variants:
            if isinstance(v, Mapping) and not isinstance(v.get("body", ""), str):
                problems.append(f"step {n}: variant bodies must be text")
        window = step.get("send_window") or {}
        if not isinstance(window, Mapping) or any(d not in WEEKDAYS for d in window.get("days", [])):
            problems.append(f"step {n}: send_window.days must use {', '.join(WEEKDAYS)}")
        elif any(k in window and not TIME_RE.match(str(window[k])) for k in ("local_start", "local_end")):
            problems.append(f"step {n}: send_window times must be HH:MM")
        if any(s not in STOP_ON for s in step.get("stop_on", [])):
            problems.append(f"step {n}: stop_on may only use {', '.join(STOP_ON)}")
    tracking = seq.get("tracking", {})
    if not isinstance(tracking, Mapping) or any(not isinstance(tracking.get(k, False), bool) for k in TRACKING):
        problems.append("tracking must give opens and links as true or false")
    cap = seq.get("daily_cap_per_inbox")
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
        problems.append("daily_cap_per_inbox must be a positive integer")
    return problems


def build_playbook(
    seq: Mapping[str, Any],
    *,
    slug: str,
    title: str,
    today: date,
    compliance: Mapping[str, bool],
    adapter_version: str = "1.0.0",
    pattern_keys: Sequence[str] = (),
    applies_to: Mapping[str, Sequence[str]] | None = None,
    playbook_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Neutral sequence -> (client playbook, {body path: body text}). Bodies are referenced, never inlined.

    `compliance` is the operator's attestation of opt-out, physical address and suppression; a tool's
    output can't attest to those.
    """
    problems = check_sequence(seq)
    if problems:
        raise ConnectorError("; ".join(problems))
    if not is_slug(slug):
        raise ConnectorError(f"'{slug}' is not a slug (lowercase letters, digits, single hyphens)")
    pid = playbook_id or f"pb-{today.strftime('%Y%m%d')}-{slug}-{rand4()}"
    tracking = {k: bool((seq.get("tracking") or {}).get(k, False)) for k in ("opens", "links")}
    bodies: dict[str, str] = {}
    sequence = []
    for n, step in enumerate(seq["steps"], start=1):
        variants = []
        for v in step["variants"]:
            ref = f"bodies/{pid}-s{n}-{v['id']}.md"
            bodies[ref] = str(v.get("body") or "")
            variants.append({"id": v["id"], "subject": v.get("subject") or None, "body_template_ref": ref})
        entry: dict[str, Any] = {"step": n, "delay_days": int(step.get("delay_days", 0)), "variants": variants}
        if step.get("send_window"):
            entry["send_window"] = dict(step["send_window"])
        if step.get("stop_on"):
            entry["stop_on"] = list(dict.fromkeys(step["stop_on"]))
        sequence.append(entry)
    playbook: dict[str, Any] = {
        "schema_version": 1,
        "id": pid,
        "title": title,
        "scope": "client",
        "status": "draft",
        "channel": "email",
        "connector": SOURCE,
        "connector_version": adapter_version,
        "source": {"campaign_ref": str(seq["campaign_ref"])} if seq.get("campaign_ref") else {},
        "applies_to": {k: list(v) for k, v in (applies_to or {}).items()},
        "pattern_keys": list(pattern_keys),
        "sequence": sequence,
        "deliverability": {"tracking": tracking},
        "compliance": {
            "opt_out_mechanism": bool(compliance.get("opt_out_mechanism")),
            "physical_address": bool(compliance.get("physical_address")),
            "suppression_honored": bool(compliance.get("suppression_honored")),
            "tracking": dict(tracking),
        },
        "created": today.isoformat(),
        "updated": today.isoformat(),
    }
    if seq.get("daily_cap_per_inbox"):
        playbook["deliverability"]["daily_cap_per_inbox"] = int(seq["daily_cap_per_inbox"])
    if "warmup_required" in seq:
        playbook["deliverability"]["warmup_required"] = bool(seq["warmup_required"])
    errors = schema_validate("playbook", playbook)
    if errors:
        raise ConnectorError("; ".join(errors))
    return playbook, bodies


# --------------------------------------------------------------------------- #
# CLI (scripts/sending_import.py)
# --------------------------------------------------------------------------- #

SCRATCH = ".gtm"


def _read_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConnectorError(f"{path.name} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConnectorError(f"{path.name} must hold a JSON object")
    return data


def _discard_raw(root: Path, path: Path, keep: bool) -> bool:
    """Remove the tool's raw output once it is imported, but only from the git-ignored scratch folder."""
    if keep:
        return False
    try:
        path.resolve().relative_to((root / SCRATCH).resolve())
    except ValueError:
        return False
    path.unlink(missing_ok=True)
    return True


def _operator(value: str | None) -> str:
    handle = value or os.environ.get("GTM_OPERATOR") or ""
    return handle if not handle or handle.startswith("@") else "@" + handle


def import_metrics(
    root: Path,
    raw: Any,
    *,
    pulled_by: str,
    campaign_ref: str | None = None,
    channel: str = "email",
    now: str | None = None,
    reindex: bool = True,
) -> tuple[dict[str, Any], Path]:
    adapter = load_adapter(root)
    mapped = map_metrics(adapter, raw, campaign_ref)
    snap = normalize(
        mapped,
        source=SOURCE,
        pulled_by=pulled_by,
        connector_version=str(adapter["version"]),
        channel=channel,
        pulled_at=parse_ts(now) if now else utcnow(),
    )
    path = store(root, snap)
    if reindex and gindex.repo_kind(root) == "client":
        gindex.write_index(root)
    return snap, path


def import_sequence(
    root: Path,
    seq: Mapping[str, Any],
    *,
    slug: str,
    title: str,
    compliance: Mapping[str, bool],
    pattern_keys: Sequence[str] = (),
    today: date | None = None,
) -> tuple[dict[str, Any], Path]:
    """Write the playbook and its bodies, then validate; a write that adds any problem is rolled back."""
    from gtm.validation import validate_repo  # local import: validation imports this module

    adapter = load_adapter(root)
    playbook, bodies = build_playbook(
        seq,
        slug=slug,
        title=title,
        today=today or utcnow().date(),
        compliance=compliance,
        adapter_version=str(adapter["version"]),
        pattern_keys=pattern_keys,
    )
    target = root / "playbooks" / "email" / f"{playbook['id']}.yaml"
    written = [target, *(root / ref for ref in bodies)]
    clash = [p for p in written if p.exists()]
    if clash:
        raise ConnectorError(f"{clash[0].relative_to(root).as_posix()} already exists")
    index_path = root / gindex.INDEX_NAME
    index_before = index_path.read_text(encoding="utf-8") if index_path.is_file() else None
    before = {str(i) for i in validate_repo(root)}
    added: list[str] = ["interrupted"]
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dump_yaml(playbook), encoding="utf-8")
        for ref, text in bodies.items():
            body = root / ref
            body.parent.mkdir(parents=True, exist_ok=True)
            body.write_text(text if text.endswith("\n") or not text else text + "\n", encoding="utf-8")
        gindex.write_index(root)
        added = [str(i) for i in validate_repo(root) if str(i) not in before]
    finally:
        if added:
            for p in written:
                p.unlink(missing_ok=True)
            if index_before is None:
                index_path.unlink(missing_ok=True)
            else:
                index_path.write_text(index_before, encoding="utf-8")
    if added:
        raise ConnectorError("the playbook was not saved: " + "; ".join(added))
    return playbook, target


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="sending_import.py",
        description="Import sending-tool output through the workspace adapter (contract sending/1).",
    )
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="company workspace root")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("metrics", help="per-arm counts -> a sealed snapshot")
    m.add_argument("--file", type=Path, required=True, help="the tool's raw JSON output (keep it under .gtm/)")
    m.add_argument("--campaign-ref")
    m.add_argument("--channel", default="email")
    m.add_argument("--pulled-by", help="GitHub handle (default: $GTM_OPERATOR)")
    m.add_argument("--now", help="ISO timestamp (testing)")
    m.add_argument("--keep-raw", action="store_true", help="keep the raw file after import")
    m.add_argument("--no-index", action="store_true")
    s = sub.add_parser("sequence", help="a neutral sequence description -> a draft playbook plus bodies")
    s.add_argument("--file", type=Path, required=True, help="sequence JSON in the contract shape")
    s.add_argument("--slug", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--opt-out", action="store_true", help="operator attests every email has an opt-out")
    s.add_argument("--physical-address", action="store_true", help="operator attests the footer has an address")
    s.add_argument("--suppression", action="store_true", help="operator attests the suppression list is honored")
    s.add_argument("--pattern-key", action="append", default=[], help="taxonomy key, repeatable")
    s.add_argument("--today", help="YYYY-MM-DD (testing)")
    s.add_argument("--keep-raw", action="store_true")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        data = _read_object(args.file)
        if args.cmd == "metrics":
            snap, path = import_metrics(
                root,
                data,
                pulled_by=_operator(args.pulled_by),
                campaign_ref=args.campaign_ref,
                channel=args.channel,
                now=args.now,
                reindex=not args.no_index,
            )
            out = {"id": snap["id"], "path": path.relative_to(root).as_posix(), "sha256": snap["sha256"]}
        else:
            playbook, path = import_sequence(
                root,
                data,
                slug=args.slug,
                title=args.title,
                compliance={
                    "opt_out_mechanism": args.opt_out,
                    "physical_address": args.physical_address,
                    "suppression_honored": args.suppression,
                },
                pattern_keys=args.pattern_key,
                today=parse_date(args.today) if args.today else None,
            )
            out = {"id": playbook["id"], "path": path.relative_to(root).as_posix(), "status": playbook["status"]}
        out["raw_removed"] = _discard_raw(root, args.file, args.keep_raw)
    except (ConnectorError, SnapshotError, OSError) as exc:
        print(f"sending_import: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
