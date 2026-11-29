#!/usr/bin/env python3
"""SessionStart brain loader (spec §6.1).

Reads ``index.json`` files (plus ``client.json``, ``VERSION`` and the shared-brain copy's
git tags) and returns ``hookSpecificOutput.additionalContext`` under 2,500 characters. It never
walks directories for content: the stale-index check compares the indexed paths with a
one-level listing of each indexed directory. ``scripts/build_index.py --check`` is the exact
freshness check and runs in pre-commit and CI.

Also used by ``gtm status``: ``session_start.py --status [--project-dir DIR]`` prints the same
summary as plain text. Fails open: any error prints ``{}``.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import os
import re
import sys
import time
from collections.abc import Mapping
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common
import pull_capture

MAX_CHARS = 2500
CONF_RANK = {"high": 3, "medium": 2, "low": 1, "insufficient": 0}
EFFICACY_RANK = {"helping": 3, "unmeasured": 2, "neutral": 1, "hurting": 0}
LEVEL_RANK = {"revenue": 3, "pipeline": 2, "meetings": 1, "leading": 0}
SEGMENT_KEYS = (
    ("verticals", "verticals"),
    ("personas", "personas"),
    ("company_sizes", "company_sizes"),
    ("geos", "geos"),
)
INDEXED_DIRS = {
    "client": ("decisions", "snapshots", "winners", "anti-patterns", "playbooks", "context"),
    "shared": ("lessons", "patterns", "anti-patterns", "frameworks", "playbooks", "review-log"),
}

SKILLS = (
    ("shared-brain", "search shared lessons, patterns and frameworks by pattern key and segment"),
    ("client-brain", "read this client's context before copy or strategy"),
    ("experiment", "plan, lock, attach snapshots, conclude, promote winners, log anti-patterns"),
    ("sending-tool", "read campaigns and pull metric snapshots; writes need operator approval"),
    ("crystallize", "turn a repeated workflow into a draft skill, with operator consent"),
    ("friday-review", "weekly cross-client review (review mode only, user-invoked)"),
    ("new-client", "admin onboarding interview (user-invoked)"),
    ("offboard-client", "admin offboarding procedure (user-invoked)"),
)
CLIENT_SKILLS = ("shared-brain", "client-brain", "experiment", "sending-tool", "crystallize")
REVIEW_SKILLS = ("friday-review", "shared-brain", "offboard-client")


def today() -> _dt.date:
    return common.utcnow().date()


def parse_date(value: Any) -> _dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return _dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Shared-brain version and release tags of the shared/ copy (no network)
# ---------------------------------------------------------------------------
def submodule_git_dir(shared: str) -> str | None:
    dotgit = os.path.join(shared, ".git")
    if os.path.isdir(dotgit):
        return dotgit
    try:
        with open(dotgit, encoding="utf-8") as fh:
            line = fh.read().strip()
    except OSError:
        return None
    if line.startswith("gitdir:"):
        return common.canon(line[len("gitdir:") :].strip(), shared)
    return None


def latest_tag(shared: str) -> tuple[int, int, int] | None:
    gitdir = submodule_git_dir(shared)
    if not gitdir:
        return None
    versions: list[tuple[int, int, int]] = []
    try:
        names = os.listdir(os.path.join(gitdir, "refs", "tags"))
    except OSError:
        names = []
    for name in names:
        v = common.parse_semver(name)
        if v:
            versions.append(v)
    try:
        with open(os.path.join(gitdir, "packed-refs"), encoding="utf-8") as fh:
            for line in fh:
                m = re.search(r"refs/tags/(\S+)$", line.strip())
                v = common.parse_semver(m.group(1)) if m else None
                if v:
                    versions.append(v)
    except OSError:
        pass
    return max(versions) if versions else None


def pinned_version(shared: str, shared_index: Mapping[str, Any] | None) -> str | None:
    try:
        with open(os.path.join(shared, "VERSION"), encoding="utf-8") as fh:
            text = fh.read().strip()
            if text:
                return text
    except OSError:
        pass
    if shared_index and isinstance(shared_index.get("version"), str):
        return str(shared_index["version"])
    return None


def version_line(shared: str, shared_index: Mapping[str, Any] | None, warnings: list[str]) -> str:
    pinned = pinned_version(shared, shared_index)
    if not pinned:
        warnings.append("shared/ is not initialized; run `gtm sync` in a terminal.")
        return "Shared brain: not initialized."
    current = common.parse_semver(pinned)
    newest = latest_tag(shared)
    line = f"Shared brain: v{pinned.lstrip('v')} pinned"
    if current and newest and newest > current:
        line += f"; v{'.'.join(map(str, newest))} is available"
        minor_gap = newest[1] - current[1] if newest[0] == current[0] else 99
        if minor_gap > 1:
            warnings.append(
                f"shared/ is more than one MINOR release behind (v{pinned} vs v{'.'.join(map(str, newest))}); "
                "run `gtm sync` to update it."
            )
    return line + "."


# ---------------------------------------------------------------------------
# Index helpers
# ---------------------------------------------------------------------------
def load_index(path: str) -> dict[str, Any] | None:
    data = common.load_json_or(path, None)
    return data if isinstance(data, dict) else None


def entries(index: Mapping[str, Any] | None, key: str) -> list[dict[str, Any]]:
    if not index:
        return []
    container = index.get("entries", index)
    values = container.get(key, []) if isinstance(container, Mapping) else []
    return [v for v in values if isinstance(v, dict)]


def indexed_paths(index: Mapping[str, Any]) -> set[str]:
    paths: set[str] = set()
    container = index.get("entries", {})
    if not isinstance(container, Mapping):
        return paths
    for values in container.values():
        for value in common.as_list(values):
            if isinstance(value, str):
                paths.add(value)
            elif isinstance(value, Mapping) and isinstance(value.get("path"), str):
                paths.add(value["path"])
    return paths


def listed_paths(root: str, dirs: tuple[str, ...]) -> set[str]:
    """One-level listings of the indexed directories (plus playbooks/<channel>/)."""
    found: set[str] = set()
    for d in dirs:
        base = os.path.join(root, d)
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if name.startswith(".") or name == "README.md":
                continue
            full = os.path.join(base, name)
            if d == "playbooks" and os.path.isdir(full):
                with contextlib.suppress(OSError):
                    found.update(f"{d}/{name}/{sub}" for sub in os.listdir(full) if sub.endswith((".yaml", ".yml")))
            elif os.path.isfile(full) and name.endswith((".md", ".json", ".yaml", ".yml")):
                found.add(f"{d}/{name}")
    return found


def stale_note(root: str, index: Mapping[str, Any] | None, kind: str) -> str | None:
    label = "index.json" if kind == "client" else "shared/index.json"
    if index is None:
        return f"{label} is missing or unreadable; run build_index.py."
    have = indexed_paths(index)
    on_disk = listed_paths(root, INDEXED_DIRS[kind])
    missing = on_disk - have
    gone = have - on_disk
    if missing or gone:
        parts = []
        if missing:
            parts.append(f"{len(missing)} file(s) not indexed")
        if gone:
            parts.append(f"{len(gone)} indexed file(s) missing")
        return f"{label} looks stale ({', '.join(parts)}); run build_index.py."
    return None


# ---------------------------------------------------------------------------
# Lessons and experiments
# ---------------------------------------------------------------------------
def overlaps(applies_to: Mapping[str, Any] | None, segment: Mapping[str, Any]) -> bool:
    """True if the lesson's applies_to overlaps the client segment (empty lists mean any)."""
    if not isinstance(applies_to, Mapping):
        return True
    for lesson_key, seg_key in SEGMENT_KEYS:
        want = {str(v).lower() for v in common.as_list(applies_to.get(lesson_key))}
        have = {str(v).lower() for v in common.as_list(segment.get(seg_key))}
        if want and have and not (want & have):
            return False
    return True


def lesson_sort_key(lesson: Mapping[str, Any]) -> tuple[int, int, int, str]:
    efficacy = lesson.get("efficacy_status")
    if efficacy is None and isinstance(lesson.get("efficacy"), Mapping):
        efficacy = lesson["efficacy"].get("status")
    return (
        -CONF_RANK.get(str(lesson.get("confidence")), -1),
        -EFFICACY_RANK.get(str(efficacy or "unmeasured"), 2),
        -LEVEL_RANK.get(str(lesson.get("validation_level")), -1),
        str(lesson.get("id")),
    )


def efficacy_of(lesson: Mapping[str, Any]) -> str:
    value = lesson.get("efficacy_status")
    if value is None and isinstance(lesson.get("efficacy"), Mapping):
        value = lesson["efficacy"].get("status")
    return str(value or "unmeasured")


def matching_lessons(
    shared_index: Mapping[str, Any] | None, client: Mapping[str, Any], limit: int
) -> list[dict[str, Any]]:
    segment = client.get("segment") if isinstance(client.get("segment"), Mapping) else {}
    channels = {str(c) for c in common.as_list(client.get("channels"))}
    picked = []
    for lesson in entries(shared_index, "lessons"):
        if lesson.get("status") != "active" or efficacy_of(lesson) == "hurting":
            continue
        if channels and lesson.get("channel") and lesson.get("channel") not in channels:
            continue
        applies = dict(lesson.get("applies_to") or {})
        if lesson.get("scope") != "universal" and not overlaps(applies, segment or {}):
            continue
        offer_types = {str(v) for v in common.as_list(applies.get("offer_types"))}
        if offer_types and client.get("offer_type") and client["offer_type"] not in offer_types:
            continue
        picked.append(lesson)
    picked.sort(key=lesson_sort_key)
    return picked[: max(0, limit)]


def experiment_lines(decisions: list[dict[str, Any]], config: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    lines: list[str] = []
    overdue: list[str] = []
    thresholds = config.get("thresholds", {}) if isinstance(config.get("thresholds"), Mapping) else {}
    for d in decisions:
        status = d.get("status")
        if status not in {"running", "planned"}:
            continue
        if status == "planned":
            lines.append(f"- {d.get('id')}: planned (not locked)")
            continue
        started = parse_date(d.get("started"))
        days = (today() - started).days if started else None
        min_days = int(d.get("min_days") or thresholds.get("min_days") or 7)
        need = int(d.get("min_delivered_per_arm") or thresholds.get("min_delivered_per_arm") or 0)
        progress = d.get("arm_progress")
        if isinstance(progress, Mapping) and progress and need:
            low = min(int(v or 0) for v in progress.values())
            sample = f"{min(100, round(100 * low / need))}% of min sample ({low}/{need} per arm)"
        else:
            sample = "no snapshot attached"
        day_text = f"day {days} of {min_days}" if days is not None else "start date unknown"
        lines.append(f"- {d.get('id')}: {day_text}, {sample}")
        if days is not None and days > 3 * min_days:
            overdue.append(str(d.get("id")))
    return lines, overdue


def applied_lesson_warnings(decisions: list[dict[str, Any]], shared_index: Mapping[str, Any] | None) -> list[str]:
    by_id = {
        str(lesson.get("id")): lesson
        for key in ("lessons", "patterns", "anti_patterns")
        for lesson in entries(shared_index, key)
    }
    flagged: dict[str, str] = {}
    for d in decisions:
        if d.get("status") not in {"planned", "running"}:
            continue
        for lesson_id in common.as_list(d.get("lessons_applied")):
            lesson = by_id.get(str(lesson_id))
            if not lesson:
                # Withdrawn (its companies left) or never there; only said when the brain's index was read.
                # shortcut: this is the workspace's pinned copy, so it knows only what the last `gtm sync` brought.
                if shared_index is not None:
                    flagged[str(lesson_id)] = "not in the shared brain (withdrawn, or never there)"
                continue
            if lesson.get("status") in {"deprecated", "superseded"}:
                flagged[str(lesson_id)] = str(lesson.get("status"))
            elif lesson.get("status") == "candidate":
                flagged[str(lesson_id)] = "only a candidate (too few companies' results back it to rely on)"
            elif efficacy_of(lesson) == "hurting":
                flagged[str(lesson_id)] = "hurting"
    return [f"Open experiments apply {lid}, which is now {why}." for lid, why in sorted(flagged.items())]


# ---------------------------------------------------------------------------
# Context builders
# ---------------------------------------------------------------------------
def skills_block(names: tuple[str, ...]) -> list[str]:
    table = dict(SKILLS)
    return [f"- /gtm:{n}: {table[n]}" for n in names]


def fit(sections: list[list[str]], lesson_section: int | None) -> str:
    """Join sections; drop lessons from the end, then truncate, to stay under MAX_CHARS."""

    def render() -> str:
        return "\n".join(line for section in sections for line in section if line is not None).strip()

    text = render()
    while len(text) > MAX_CHARS and lesson_section is not None and len(sections[lesson_section]) > 1:
        sections[lesson_section].pop()
        text = render()
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 20].rstrip() + "\n[truncated]"
    return text


def sending_read_tools(client: Mapping[str, Any]) -> list[str]:
    return sorted(common.sending_read_tools(client))


def client_context(root: str, config: Mapping[str, Any]) -> str:
    warnings: list[str] = []
    client = common.load_client(root)
    if client is None:
        return fit(
            [
                ["GTM Brain: client mode, but client.json is invalid or has no id."],
                ["The sending tool is blocked by the guard until client.json is fixed and the session is restarted."],
                ["Paths: client.json, context/, decisions/"],
            ],
            None,
        )
    client_index = load_index(os.path.join(root, "index.json"))
    shared = os.path.join(root, "shared")
    shared_index = load_index(os.path.join(shared, "index.json"))

    env_client = os.environ.get("GTM_CLIENT")
    if env_client != client["id"]:
        warnings.append(
            f"GTM_CLIENT is '{env_client or 'unset'}' but this workspace is '{client['id']}' (key mismatch): "
            f"the guard blocks the sending tool. Restart with `gtm start {client['id']}`."
        )
    if client.get("status", "active") != "active":
        warnings.append(f"Client status is '{client.get('status')}'; the sending tool is blocked.")
    if not os.path.isfile(os.path.join(root, ".mcp.json")):
        warnings.append(
            f"The sending tool isn't connected. The operator runs `gtm connect {client['id']} <mcp-url or local path>`."
        )
    elif not sending_read_tools(client):
        warnings.append(
            "No sending-tool reads are declared (connectors.sending.read_tools), so every sending-tool call asks the "
            "operator."
        )
    elif not common.sending_metrics_tools(client):
        warnings.append(
            "No metrics tools are declared (connectors.sending.metrics_tools), so campaign numbers can't be imported "
            "from the sending tool."
        )
    note = stale_note(root, client_index, "client")
    if note:
        warnings.append(note)
    version = version_line(shared, shared_index, warnings)

    segment = client.get("segment") or {}
    seg_text = "; ".join(
        f"{k}: {', '.join(map(str, common.as_list(segment.get(k))))}"
        for k in ("verticals", "personas", "company_sizes", "geos")
        if common.as_list(segment.get(k))
    )
    decisions = entries(client_index, "decisions")
    exp_lines, overdue = experiment_lines(decisions, config)
    for dec_id in overdue:
        warnings.append(f"{dec_id} has run more than 3x min_days; conclude or abandon it.")
    warnings.extend(applied_lesson_warnings(decisions, shared_index))

    limit = int(config.get("session_context_max_lessons") or 8)
    lessons = matching_lessons(shared_index, client, limit)
    lesson_lines = ["Shared lessons for this segment (read the file before applying; cite the id):"]
    lesson_lines += [
        f"- {lesson.get('id')}: {lesson.get('title')} [{lesson.get('confidence')}, efficacy {efficacy_of(lesson)}]"
        for lesson in lessons
    ] or ["- none match yet"]

    channels = ", ".join(map(str, common.as_list(client.get("channels"))))
    sections = [
        [
            f"GTM Brain: client mode. Client {client['id']} ({client.get('display_name', client['id'])}); "
            f"offer {client.get('offer_type', 'n/a')}; channels {channels or 'n/a'}.",
            f"Segment: {seg_text or 'not set'}.",
            version,
        ],
        [
            "Paths (read on demand): context/*.md, decisions/, winners/, anti-patterns/, playbooks/, snapshots/, "
            "index.json; shared/ (read-only): lessons/, patterns/, anti-patterns/, frameworks/, playbooks/, "
            "taxonomy/, config/gtm.json.",
            "Computed fields (results, prereg_hash, snapshots, index.json) are written only by "
            f"{common.plugin_root()}/scripts/*.py.",
        ],
        ["Skills:", *skills_block(CLIENT_SKILLS)],
        ["Open experiments:", *(exp_lines or ["- none"])],
        lesson_lines,
    ]
    if warnings:
        sections.insert(1, ["Warnings:", *[f"- {w}" for w in warnings]])
    return fit(sections, len(sections) - 1)


def review_context(root: str, config: Mapping[str, Any]) -> str:
    warnings: list[str] = []
    shared = os.path.join(root, "shared")
    shared_index = load_index(os.path.join(shared, "index.json"))
    note = stale_note(shared, shared_index, "shared")
    if note:
        warnings.append(note)
    version = version_line(shared, shared_index, warnings)
    try:
        clients = sorted(n for n in os.listdir(os.path.join(root, "clients")) if not n.startswith("."))
    except OSError:
        clients = []
    report = os.path.join(root, "report.json")
    sections = [
        [
            f"GTM Brain: review mode. {len(clients)} client workspace(s) under clients/ (read-only). {version}",
            "report.json is present."
            if os.path.isfile(report)
            else "report.json is missing; run friday_prep.py first.",
        ],
        [
            "Paths: report.json, registry/clients.json, clients/<id>/ (read-only), shared/ (writable through "
            "Write/Edit only; identity checks apply).",
            "Copy verdicts and numbers from report.json exactly; never recompute them. The sending tool and web access "
            "are off in review mode.",
        ],
        ["Skills:", *skills_block(REVIEW_SKILLS)],
    ]
    if warnings:
        sections.insert(1, ["Warnings:", *[f"- {w}" for w in warnings]])
    return fit(sections, None)


def platform_context(root: str) -> str:
    lines = ["GTM Brain: platform development mode (no client.json here). Guard rules for client data are inactive."]
    env_client = os.environ.get("GTM_CLIENT")
    if env_client:
        lines.append(
            f"GTM_CLIENT is '{env_client}' but this directory has no client.json, so the sending tool stays blocked. "
            f"Use `gtm start {env_client}` to open the client workspace."
        )
    return "\n".join(lines)


def build_context(root: str) -> tuple[str, str]:
    mode = common.detect_mode(root)
    config = common.load_config(root)
    if mode == common.MODE_CLIENT:
        return mode, client_context(root, config)
    if mode == common.MODE_REVIEW:
        return mode, review_context(root, config)
    return mode, platform_context(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--status", action="store_true", help="print the summary as text (gtm status)")
    parser.add_argument("--project-dir", default=None)
    args = parser.parse_args(argv)
    if args.status:
        root = common.canon(args.project_dir or os.getcwd())
        print(build_context(root)[1])
        return 0
    try:
        payload = common.read_payload()
        root = common.project_dir(payload)
        client = common.load_client(root) if common.detect_mode(root) == common.MODE_CLIENT else None
        if client is not None:
            pull_capture.prune(common.capture_root(str(client["id"])), time.time())
        _, text = build_context(root)
        common.emit(common.additional_context("SessionStart", text))
    except Exception:
        common.emit({})
    return 0


if __name__ == "__main__":
    sys.exit(main())
