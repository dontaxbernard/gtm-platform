"""Vendor-neutral sending-tool connector (spec §11, D24): the `sending/1` contract.

The brain asks a sending tool for two things it stores: per-arm counts (a metric snapshot) and a
sequence's structure and copy (a playbook).

Numbers come only from *captures*: `hooks/pull_capture.py` saves each metrics tool's response
verbatim to `~/.config/gtm/pulls/<company>/<sha256>.json`, outside every workspace, and the importer
reads those files, checks each one's hash, and records the hashes in the snapshot. Each company
workspace declares how its tool's output maps onto the contract in `connectors/sending.json` (the
*adapter*), and the snapshot records the adapter's version and hash. So a snapshot's numbers come
from what the tool returned, read by a declared mapping, never from a judgment made in conversation.

Adapter (`connectors/sending.json`, schema `sending-adapter`; docs/SENDING_ADAPTER.md has a worked
example):

    {
      "schema_version": 1,                     # the file format; never edit
      "contract": "sending/1",                 # what the brain asks for; never edit
      "version": "1.0.0",                      # this mapping; bump on every change
      "metrics": {
        "counts": "cumulative",                # counters are campaign-to-date totals
        "campaign_ref": "campaign.id",         # dotted path in the tool's output (optional)
        "arms": "arms",                        # path to the list of per-arm rows ("" = the output itself)
        "arm_ref": "id",                       # path inside one row
        "counters": {                          # contract counter -> how to read it from one row
          "contacted": "sent",                                  # a path
          "bounces": {"sum": ["hard_bounces", "soft_bounces"]}, # a sum of paths
          "delivered": {"difference": ["contacted", "bounces"]},# counter minus counter
          "positive_replies": {"labels": "reply_labels",        # a label -> count table
                               "count": ["interested", "referral"], "ignore": ["not_interested"]}
        }
      }
    }

A company that tests on more than one channel gives each its own file with the same shape:
`connectors/sending.json` for email, `connectors/sending-linkedin.json`, `connectors/sending-phone.json`. A
channel without its own file is read with `connectors/sending.json`.

Every mapped counter must be found in every row: a missing path is an error naming the path, so a
wrong mapping surfaces at once. A counter the tool doesn't report is simply not mapped. A label
table must classify every label it holds as counted or ignored, so a renamed label fails the import
instead of quietly counting zero. Labels match without regard to case.

Counts are cumulative, so a later pull of the same campaign with the same adapter can't report a
lower count for an arm: that means a partial pull (one page, or a date window) and is refused.

The sequence side is the contract's own neutral shape (`SEQUENCE_KEYS`): Claude transcribes the
tool's sequence into it and `build_playbook` turns it into an A1 playbook plus body files, which
the full validator then checks.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from gtm.brain import index as gindex
from gtm.core.schema import validate as schema_validate
from gtm.core.util import (
    NOW_HELP,
    dump_yaml,
    is_slug,
    override_clock,
    parse_date,
    parse_ts,
    rand4,
    read_json,
    sha256_obj,
    utcnow,
    write_text,
)
from gtm.experiments import provenance
from gtm.experiments.stats import CHANNEL_GUARDRAILS, channel_guardrails
from gtm.sending.snapshots import NUMERIC_FIELDS, SnapshotError, normalize, over_limit, stop_limits, store

CONTRACT = "sending/1"
SOURCE = "sending"
ADAPTER_PATH = Path("connectors") / "sending.json"
# A file in connectors/ that looks meant as an adapter. Only sending.json and `sending-<channel>.json` are read.
ADAPTER_LIKE_RE = re.compile(r"(sending|email|linked|phone).*\.json\Z", re.IGNORECASE)
PULL_REF_RE = re.compile(r"^[0-9a-f]{12,64}\Z")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
STOP_ON = ("reply", "bounce", "unsubscribe", "meeting", "positive_reply")
VARIANT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}\Z")
TIME_RE = re.compile(r"^\d{2}:\d{2}\Z")
TRACKING = ("opens", "links")
CONTRACT_COUNTERS = (
    "contacted",
    "delivered",
    "positive_replies",
    "replies",
    "meetings",
    "bounces",
    "spam_complaints",
    "unsubscribes",
)

IDENTITY_ADAPTER: dict[str, Any] = {
    "schema_version": 1,
    "contract": CONTRACT,
    "version": "1.0.0",
    "metrics": {
        "counts": "cumulative",
        "campaign_ref": "campaign_ref",
        "arms": "arms",
        "arm_ref": "arm_ref",
        "counters": {name: name for name in CONTRACT_COUNTERS},
    },
}


class ConnectorError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Adapter
# --------------------------------------------------------------------------- #


def _kind(spec: Any) -> str:
    if isinstance(spec, str):
        return "path"
    return next(k for k in ("sum", "labels", "difference") if k in spec)


def check_adapter(adapter: Mapping[str, Any], file: str = "connectors/sending.json") -> dict[str, Any]:
    errors = schema_validate("sending-adapter", adapter)
    if errors:
        raise ConnectorError(f"{file}: " + "; ".join(errors))
    counters = adapter["metrics"]["counters"]
    unknown = sorted(set(counters) - set(NUMERIC_FIELDS))
    if unknown:
        raise ConnectorError(f"{file}: unknown counters {', '.join(unknown)}")
    for name, spec in counters.items():
        kind = _kind(spec)
        if kind == "labels":
            counted = {str(x).lower() for x in spec["count"]}
            ignored = {str(x).lower() for x in spec["ignore"]}
            if counted & ignored:
                raise ConnectorError(f"counter '{name}': labels both counted and ignored: {sorted(counted & ignored)}")
        if kind == "difference":
            missing = [c for c in spec["difference"] if c not in counters or c == name]
            if missing:
                raise ConnectorError(f"counter '{name}': difference refers to unmapped counters {missing}")
            if any(_kind(counters[c]) == "difference" for c in spec["difference"]):
                raise ConnectorError(f"counter '{name}': a difference can only use directly mapped counters")
    return dict(adapter)


def adapter_path(root: Path, channel: str = "email") -> Path:
    """Where a channel's adapter is, relative to the workspace: `connectors/sending-<channel>.json` when that file
    exists, else `connectors/sending.json`, which email always uses."""
    if channel == "email" or channel not in CHANNEL_GUARDRAILS:
        return ADAPTER_PATH
    own = ADAPTER_PATH.with_name(f"sending-{channel}.json")
    return own if os.path.lexists(root / own) else ADAPTER_PATH  # a broken link is an error, not "no file"


def channel_adapters(root: Path) -> tuple[dict[str, Path], list[Path]]:
    """(adapter files by channel, files that look like adapters but no channel reads), relative to the workspace."""
    folder = root / ADAPTER_PATH.parent
    names = {f"sending-{c}.json": c for c in CHANNEL_GUARDRAILS if c != "email"} | {ADAPTER_PATH.name: "email"}
    files = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
    found = {names[f]: ADAPTER_PATH.with_name(f) for f in files if f in names}
    return found, [ADAPTER_PATH.with_name(f) for f in files if f not in names and ADAPTER_LIKE_RE.search(f)]


def load_adapter(root: Path, channel: str = "email") -> dict[str, Any]:
    """The workspace's adapter for a channel (`adapter_path`), or the identity adapter when it has none."""
    rel = adapter_path(root, channel)
    path, file = root / rel, rel.as_posix()
    if not os.path.lexists(path):
        return check_adapter(IDENTITY_ADAPTER)
    if not path.is_file():
        raise ConnectorError(f"{file} is a folder or a broken link, not a file; put the real file back, or remove it")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConnectorError(f"{file} is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ConnectorError(f"{file} must be a JSON object")
    return check_adapter(data, file)


def adapter_sha256(adapter: Mapping[str, Any]) -> str:
    return sha256_obj(dict(adapter))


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
        elif isinstance(cur, list) and part.isascii() and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def _need(row: Any, path: str, where: str, file: str) -> Any:
    value = _get(row, path)
    if value is _MISSING:
        raise ConnectorError(f"{where}: the tool's output has no '{path}' (check {file})")
    return value


def _num(value: Any, where: str) -> int:
    if isinstance(value, bool):
        raise ConnectorError(f"{where} must be a count, got {value!r}")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or value < 0:
        raise ConnectorError(f"{where} must be a non-negative count, got {value!r}")
    return value


def _labels(table: Any, spec: Mapping[str, Any], label: str, file: str = "connectors/sending.json") -> int:
    if not isinstance(table, Mapping):
        raise ConnectorError(f"{label}: '{spec['labels']}' must map labels to counts")
    counted = {str(x).lower() for x in spec["count"]}
    known = counted | {str(x).lower() for x in spec["ignore"]}
    seen: set[str] = set()
    total = 0
    for key, value in table.items():
        name = str(key).lower()
        if name in seen:
            raise ConnectorError(f"{label}: the tool returned label '{key}' twice (labels ignore case)")
        seen.add(name)
        if name not in known:
            raise ConnectorError(
                f"{label}: the tool returned label '{key}', which {file} neither counts nor "
                "ignores; add it to one list and bump the version"
            )
        count = _num(value, f"{label} ({key})")
        total += count if name in counted else 0
    return total


def _counter(row: Any, name: str, spec: Any, done: Mapping[str, int], where: str, file: str) -> int:
    label = f"{where} {name}"
    kind = _kind(spec)
    if kind == "path":
        return _num(_need(row, spec, label, file), label)
    if kind == "sum":
        return sum(_num(_need(row, p, label, file), f"{label} ({p})") for p in spec["sum"])
    if kind == "labels":
        return _labels(_need(row, spec["labels"], label, file), spec, label, file)
    first, second = spec["difference"]
    value = done[first] - done[second]
    if value < 0:
        raise ConnectorError(f"{label}: {first} minus {second} is negative")
    return value


def map_metrics(
    adapter: Mapping[str, Any], raw: Any, campaign_ref: str | None = None, file: str = "connectors/sending.json"
) -> dict[str, Any]:
    """The tool's output -> `{campaign_ref, arms}` holding only contract counters."""
    m = adapter["metrics"]
    arms_path = m.get("arms", "arms")
    if (
        isinstance(raw, Mapping)
        and _get(raw, arms_path) is _MISSING
        and (
            raw.get("error")
            or raw.get("errors")
            or raw.get("message")
            or raw.get("ok") is False
            or raw.get("success") is False
        )
    ):
        raise ConnectorError("the tool returned an error instead of a campaign report; report no numbers from it")
    rows = _need(raw, arms_path, "arms", file)
    if not isinstance(rows, list) or not rows:
        raise ConnectorError(f"'{arms_path}' must be a non-empty list of arms")
    found = _get(raw, m["campaign_ref"]) if m.get("campaign_ref") else _MISSING
    mapped = None if found is _MISSING or found in (None, "") else str(found)
    if campaign_ref is not None and mapped is not None and campaign_ref != mapped:
        raise ConnectorError(f"--campaign-ref {campaign_ref} doesn't match the campaign the tool returned ({mapped})")
    cref = mapped or campaign_ref
    if not cref:
        raise ConnectorError("no campaign ref: pass --campaign-ref or map metrics.campaign_ref")
    counters: Mapping[str, Any] = m["counters"]
    order = sorted(counters, key=lambda n: _kind(counters[n]) == "difference")
    arms = []
    for i, row in enumerate(rows):
        where = f"arm {i + 1}"
        arm: dict[str, Any] = {"arm_ref": str(_need(row, m["arm_ref"], f"{where} arm_ref", file))}
        values: dict[str, int] = {}
        for name in order:
            values[name] = _counter(row, name, counters[name], values, where, file)
        arm.update(values)
        arms.append(arm)
    return {"campaign_ref": cref, "arms": arms}


# --------------------------------------------------------------------------- #
# Captures
# --------------------------------------------------------------------------- #


def capture_root(client_id: str) -> Path:
    """Same folder as hooks/common.capture_root: outside every workspace, under the real home folder."""
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".config" / "gtm" / "pulls" / client_id


def _client(root: Path) -> dict[str, Any]:
    try:
        client = read_json(root / "client.json")
    except (OSError, ValueError) as exc:
        raise ConnectorError("this isn't a company workspace (no readable client.json)") from exc
    if not isinstance(client, dict) or not isinstance(client.get("id"), str):
        raise ConnectorError("client.json has no company id")
    return client


# Verbs that mark a sending-tool call as one that changes something. Such a tool is never a read, whatever
# client.json declares: relabeling "start_campaign" as a read would have let it run without a prompt (audit H3).
# Kept equal to hooks/common.py (tests check).
# shortcut: matched on the name's words only; a write tool with a neutral name ("campaign_state") still needs
# the operator to leave it off the read list; extend the verbs when a real tool shows up with a new one.
_WRITE_VERB_WORDS = (
    "activate add approve archive assign attach block cancel change clone connect copy create deactivate delete "
    "detach disable disconnect duplicate edit enable enroll execute forward import insert launch mark merge modify "
    "move patch pause post push put reject remove rename reply resume run save schedule send set start stop "
    "subscribe trigger unarchive unblock unenroll unsubscribe update upload upsert write"
)
WRITE_VERBS = frozenset(_WRITE_VERB_WORDS.split())
# A name that opens with one of these only reads, whatever follows ("get_send_metrics").
_READ_VERB_WORDS = "count describe download export fetch find get list lookup query read search show stat view"
READ_VERBS = frozenset(_READ_VERB_WORDS.split())


def named_like_write(tool: str) -> bool:
    """True if a tool's name has a write verb as one of its words ("start_campaign", "sendEmail", "leads.add"),
    unless it opens with a read verb and joins no second action ("get_reply_stats" reads; "get_or_create_lead"
    and "fetch_and_send" don't)."""
    words = [w for w in re.split(r"[^a-z]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", tool).lower()) if w]
    if words and words[0] in READ_VERBS and not {"and", "or", "then"} & set(words):
        return False
    return any(word in WRITE_VERBS for word in words)


def metrics_tools(client: Mapping[str, Any]) -> frozenset[str]:
    """Declared reads that return campaign reports (`metrics_tools`, each also in `read_tools`), never one named
    like a write."""
    sending = (client.get("connectors") or {}).get("sending") or {}

    def names(key: str) -> set[str]:
        return {t.removeprefix("mcp__sending__") for t in sending.get(key) or [] if isinstance(t, str)}

    return frozenset(t for t in names("metrics_tools") & names("read_tools") if not named_like_write(t))


def find_capture(root: Path, ref: str) -> Path:
    if not PULL_REF_RE.match(ref):
        raise ConnectorError(f"'{ref}' is not a pull id (12 to 64 lowercase hex characters)")
    folder = capture_root(_client(root)["id"])
    matches = sorted(folder.glob(f"{ref}*.json")) if folder.is_dir() else []
    if not matches:
        raise ConnectorError(f"no captured pull {ref}: read the campaign again with a metrics tool")
    if len(matches) > 1:
        raise ConnectorError(f"pull id {ref} is ambiguous; give more characters")
    return matches[0]


def read_capture(root: Path, path: Path) -> tuple[str, Any]:
    """(sha256, response) of one capture, after checking it is intact and came from a metrics tool."""
    blob = path.read_bytes()
    digest = hashlib.sha256(blob).hexdigest()
    if path.name != f"{digest}.json":
        raise ConnectorError(f"pull {path.name[:12]} was changed after it was captured")
    try:
        doc = json.loads(blob)
    except json.JSONDecodeError as exc:
        raise ConnectorError(f"pull {digest[:12]} is not valid JSON") from exc
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or "response" not in doc:
        raise ConnectorError(f"pull {digest[:12]} is not a capture")
    if doc.get("tool") not in metrics_tools(_client(root)):
        raise ConnectorError(f"pull {digest[:12]} came from '{doc.get('tool')}', which is not a declared metrics tool")
    return digest, doc["response"]


# Counters that only grow: people contacted, requests sent and calls made can't shrink, so a lower value means the
# pull missed rows.
# Others can legitimately fall (late bounces lower delivered, replies get relabelled), so a drop
# there is reported, not refused.
GROWING = ("contacted", "connection_requests_sent", "calls")
# shortcut: a capture doesn't keep the request's date window, so a first pull that starts after launch (or a window
# that still grew) passes as campaign-to-date; upgrade by recording the window and checking it against the launch.


def _check_version(root: Path, snap: Mapping[str, Any], file: str) -> None:
    """Refuse a changed mapping under a version this channel already used, before it is stored: validation would flag
    it for good, since a snapshot a concluded test used can't be retired."""
    for path, prior in provenance.load_snapshots(root).values():
        same = all(prior.get(k) == snap[k] for k in ("source", "channel", "connector_version"))
        if same and prior.get("adapter_sha256") != snap["adapter_sha256"]:
            raise ConnectorError(
                f"{file} is version {snap['connector_version']}, which {path.name} was read with, but the mapping is"
                " different now. Give the file a new version, then pull again"
            )


def _check_cumulative(root: Path, snap: Mapping[str, Any]) -> list[str]:
    """Refuse a pull with a `GROWING` count lower than in an earlier pull with the same adapter. Warn on any other
    drop, and on every drop from a pull read with another mapping, which may be the new mapping or a partial pull."""
    warnings: list[str] = []
    for path, prior in sorted(provenance.load_snapshots(root).values(), key=lambda v: str(v[1].get("pulled_at"))):
        if (
            prior.get("source") != SOURCE
            or prior.get("channel") != snap["channel"]
            or prior.get("campaign_ref") != snap["campaign_ref"]
        ):
            continue
        same = prior.get("adapter_sha256") == snap.get("adapter_sha256")
        note = "" if same else ", which was read with another mapping: check that this pull has every page"
        before = {a["arm_ref"]: a for a in prior.get("arms", [])}
        missing = sorted(set(before) - {a["arm_ref"] for a in snap["arms"]})
        if missing and not same:
            warnings.append(f"arms {', '.join(missing)} are not in this pull but were in {path.name}{note}")
        elif missing:
            raise ConnectorError(
                f"arms {', '.join(missing)} were in {path.name} but not in this pull; capture every page and import "
                "them together"
            )
        for arm in snap["arms"]:
            old = before.get(arm["arm_ref"], {})
            lower = [f for f in NUMERIC_FIELDS if f in arm and f in old and arm[f] < old[f]]
            if same and (shrunk := [f for f in lower if f in GROWING]):
                raise ConnectorError(
                    f"arm {arm['arm_ref']}: {shrunk[0]} is lower than in {path.name}. Counts are campaign-to-date, so "
                    "this pull is partial (one page or a date window); capture every page and import them together. "
                    f"That is the usual cause. Only if {path.name} itself is wrong (a glitch in the tool's report), ask"
                    f" the operator to retire it: scripts/snapshot.py retire {path.name} --reason \"...\""
                )
            if lower:
                warnings.append(f"arm {arm['arm_ref']}: {', '.join(lower)} lower than in {path.name}{note}")
    return warnings


def unguarded(adapter: Mapping[str, Any], channel: str = "email", file: str = "connectors/sending.json") -> list[str]:
    """A warning for each guardrail the adapter can't read: an unmapped counter reads as zero, so that guardrail
    would never fire (the pilot's report has no complaint count)."""
    counters = adapter["metrics"]["counters"]
    # Said on every import on purpose; the snapshot also lists it under `not_measured`, and so does the result.
    return [
        f"{file} maps no {num} count, so the {name.replace('_', ' ')} guardrail can't fire; map it"
        " if the tool reports it, or watch that rate in the sending tool"
        for name, num, _, _ in channel_guardrails(channel)
        if num not in counters
    ]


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
    """Remove an imported input file, but only from the git-ignored scratch folder."""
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
    pulls: Sequence[str],
    *,
    pulled_by: str,
    campaign_ref: str | None = None,
    channel: str = "email",
    now: str | None = None,
    reindex: bool = True,
) -> tuple[dict[str, Any], Path, list[str]]:
    """Captured pulls (one per page) -> (sealed snapshot, path, warnings). The captures are deleted either way."""
    paths = [find_capture(root, ref) for ref in dict.fromkeys(pulls)]
    if not paths:
        raise ConnectorError("give at least one --pull")
    limits = stop_limits(root)  # before the captures are read: a broken config must not cost them
    try:
        file = adapter_path(root, channel).as_posix()
        adapter = load_adapter(root, channel)
        digests: list[str] = []
        arms: list[dict[str, Any]] = []
        refs: set[str] = set()
        for path in paths:
            digest, response = read_capture(root, path)
            mapped = map_metrics(adapter, response, campaign_ref, file)
            digests.append(digest)
            refs.add(mapped["campaign_ref"])
            arms.extend(mapped["arms"])
        if len(refs) > 1:
            raise ConnectorError(f"the pulls are from different campaigns: {', '.join(sorted(refs))}")
        snap = normalize(
            {"campaign_ref": refs.pop(), "arms": arms},
            source=SOURCE,
            pulled_by=pulled_by,
            connector_version=str(adapter["version"]),
            channel=channel,
            pulled_at=parse_ts(now) if now else utcnow(),
            captures=digests,
            adapter_sha256=adapter_sha256(adapter),
        )
        _check_version(root, snap, file)
        warnings = _check_cumulative(root, snap) + over_limit(snap, limits) + unguarded(adapter, channel, file)
        try:
            path = store(root, snap)
        except SnapshotError as exc:
            if "already exists" not in str(exc):
                raise
            raise ConnectorError(
                "this campaign was already stored this minute; read it again after the minute turns"
            ) from exc
    finally:
        for capture in paths:
            capture.unlink(missing_ok=True)
    if reindex and gindex.repo_kind(root) == "client":
        gindex.write_index(root)
    return snap, path, warnings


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
    from gtm.safety.validation import validate_repo  # local import: validation imports this module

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
    new_dirs = {d for p in written for d in p.relative_to(root).parents if d.parts and not (root / d).exists()}
    new_dirs = {root / d for d in new_dirs}
    added: list[str] = ["interrupted"]
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text(target, dump_yaml(playbook))
        for ref, text in bodies.items():
            body = root / ref
            body.parent.mkdir(parents=True, exist_ok=True)
            write_text(body, text if text.endswith("\n") or not text else text + "\n")
        gindex.write_index(root)
        added = [str(i) for i in validate_repo(root) if str(i) not in before]
    finally:
        if added:
            for p in written:
                p.unlink(missing_ok=True)
            for folder in sorted(new_dirs, key=lambda d: len(d.parts), reverse=True):
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()
            if index_before is None:
                index_path.unlink(missing_ok=True)
            else:
                write_text(index_path, index_before)
    if added:
        raise ConnectorError("the playbook was not saved: " + "; ".join(added))
    return playbook, target


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="sending_import.py",
        description="Import sending-tool output through the workspace adapter (contract sending/1).",
        allow_abbrev=False,
    )
    ap.add_argument("--root", type=Path, default=Path.cwd(), help="company workspace root")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("metrics", help="captured per-arm counts -> a sealed snapshot", allow_abbrev=False)
    m.add_argument("--pull", action="append", required=True, help="capture id the hook reported (repeat for each page)")
    m.add_argument("--campaign-ref")
    m.add_argument("--channel", default="email", choices=sorted(CHANNEL_GUARDRAILS))
    m.add_argument("--pulled-by", help="GitHub handle (default: $GTM_OPERATOR)")
    m.add_argument("--now", help=NOW_HELP)
    m.add_argument("--no-index", action="store_true")
    s = sub.add_parser(
        "sequence", help="a neutral sequence description -> a draft playbook plus bodies", allow_abbrev=False
    )
    s.add_argument("--file", type=Path, required=True, help="sequence JSON in the contract shape")
    s.add_argument("--slug", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--opt-out", action="store_true", help="operator attests every email has an opt-out")
    s.add_argument("--physical-address", action="store_true", help="operator attests the footer has an address")
    s.add_argument("--suppression", action="store_true", help="operator attests the suppression list is honored")
    s.add_argument("--pattern-key", action="append", default=[], help="taxonomy key, repeatable")
    s.add_argument("--today", help="YYYY-MM-DD (testing)")
    s.add_argument("--keep-raw", action="store_true", help="keep the sequence file after import")
    args = ap.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.cmd == "metrics":
            snap, path, warnings = import_metrics(
                root,
                args.pull,
                pulled_by=_operator(args.pulled_by),
                campaign_ref=args.campaign_ref,
                channel=args.channel,
                now=args.now if override_clock(args.now) else None,
                reindex=not args.no_index,
            )
            out: dict[str, Any] = {
                "id": snap["id"],
                "path": path.relative_to(root).as_posix(),
                "sha256": snap["sha256"],
                "adapter_version": snap["connector_version"],
                "warnings": warnings,
            }
        else:
            playbook, path = import_sequence(
                root,
                _read_object(args.file),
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
            out["file_removed"] = _discard_raw(root, args.file, args.keep_raw)
    except (ConnectorError, SnapshotError, OSError) as exc:
        print(f"sending_import: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
