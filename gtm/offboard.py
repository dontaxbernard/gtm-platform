"""Remove an offboarded client's evidence from the shared brain (spec §9.4 step 3).

Runs against the operator's personal gtm-review workspace. Each company's `client_ref` is recorded in
the registry at onboarding, so no salt is needed (`gtm offboard <id>` runs `offboard_company`). For every shared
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
import contextlib
import json
import secrets
import shutil
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from gtm import anonymize, claude_history, leaks, promotion, registry, release
from gtm.bootstrap import BootstrapError, commit_all, git, is_repo
from gtm.config import load_config
from gtm.connectors import sending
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
        "removed_ids": sorted(str(ev.get("decision_id")) for ev in evidence if ev.get("client_ref") == ref),
        "status_before": data.get("status"),
        "scope_before": data.get("scope"),
    }
    if not kept:
        # Everything in it came from this company: delete it, don't leave its text behind.
        path.unlink()
        change.update(status_after="deleted", scope_after=None, remaining=0)
        return change
    data["evidence"] = kept
    rng = promotion.effect_range(kept)
    if rng is None:
        data.pop("effect_range_relative", None)
    else:
        data["effect_range_relative"] = rng
    data["confidence"] = promotion.weakest_confidence(kept)
    status = data.get("status")
    reason = None
    if status == "active":
        scope = str(data.get("scope", "segment"))
        if promotion.scope_problems(kept, scope, promo, data.get("polarity")):
            if scope == "universal" and not promotion.scope_problems(kept, "segment", promo, data.get("polarity")):
                data["scope"] = "segment"
            else:
                data["status"] = "candidate"
                reason = "remaining evidence no longer meets the promotion bar after a client offboarded"
    if reason:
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
        path.unlink()  # built only from this company's campaigns: delete it, copy and all
        return {"id": data.get("id"), "path": path.as_posix(), "status_before": before, "status_after": "deleted"}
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
    # Other entries may name this company's tests in contradicted_by or a hold: take those out too.
    gone = {i for change in entries for i in change.pop("removed_ids")}
    for d in ENTRY_DIRS:
        for path in sorted((shared / d).glob("*.md")) if gone else []:
            data, body = read_frontmatter(path)
            before = (list(data.get("contradicted_by") or []), dict(data.get("hold") or {}))
            if data.get("contradicted_by"):
                data["contradicted_by"] = [x for x in data["contradicted_by"] if x not in gone]
            if isinstance(data.get("hold"), dict):
                data["hold"]["by"] = [x for x in data["hold"]["by"] if x not in gone]
            if (list(data.get("contradicted_by") or []), dict(data.get("hold") or {})) != before:
                write_frontmatter(path, data, body)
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


# --------------------------------------------------------------------------- #
# Whole-company offboarding (`gtm offboard <id>`, personal topology D16)
# --------------------------------------------------------------------------- #


def _company_ref(entry: dict[str, Any]) -> str:
    ref = entry.get("client_ref")
    if isinstance(ref, str) and ref:
        return ref
    try:
        return anonymize.client_ref(str(entry["id"]))
    except anonymize.AnonymizeError as exc:
        raise OffboardError(
            f"the registry entry for '{entry['id']}' has no client_ref and GTM_REF_SALT is not set"
        ) from exc


def workspace_warnings(workspace: Path) -> list[str]:
    """Reasons deleting the local workspace could lose work the company should keep."""
    if not workspace.exists():
        return []
    if not is_repo(workspace):
        return ["the workspace is not a git repository, so nothing in it has been pushed to the company"]
    warnings = []
    if git(workspace, "status", "--porcelain"):
        warnings.append("the workspace has uncommitted changes")
    try:
        ahead = git(workspace, "rev-list", "--count", "@{upstream}..HEAD")
    except BootstrapError:
        warnings.append("the workspace has no upstream on the company's GitHub, so its history exists only here")
    else:
        if ahead != "0":
            warnings.append(f"the workspace has {ahead} commit(s) not pushed to the company's repo")
    return warnings


SHARED_EVIDENCE_DIRS = ("lessons", "patterns", "anti-patterns", "playbooks")
KEYCHAIN_PREFIX = "gtm-sending-"  # same as cli/gtm and gtm.bootstrap


def plan_company(
    review: Path, client_id: str, workspace: Path | None = None, review_session: Path | None = None
) -> dict[str, Any]:
    entry = registry.get(review, client_id)
    if entry is None:
        raise OffboardError(f"'{client_id}' is not in {registry.path_for(review)}")
    secret_ref = None
    if workspace is not None and (workspace / "client.json").is_file():
        doc = json.loads((workspace / "client.json").read_text(encoding="utf-8"))
        secret_ref = ((doc.get("connectors") or {}).get("sending") or {}).get("secret_ref")
    if not secret_ref:
        # The workspace may already be gone: fall back to the registry, then to where onboarding stores keys.
        secret_ref = entry.get("secret_ref") or f"keychain:{KEYCHAIN_PREFIX}{client_id}"
    return {
        "client_id": client_id,
        "display_name": entry.get("display_name"),
        "client_ref": _company_ref(entry),
        "status": entry.get("status"),
        "share_lessons": bool(entry.get("share_lessons")),
        "secret_ref": secret_ref,
        "workspace": workspace.as_posix() if workspace else None,
        "workspace_exists": bool(workspace and workspace.exists()),
        "warnings": workspace_warnings(workspace) if workspace else [],
        # Claude Code sessions running inside the workspace would write their transcript back.
        "live_sessions": sorted(
            set(claude_history.sessions_in(workspace) if workspace else [])
            | set(claude_history.sessions_in(review_session) if review_session else [])
        ),
    }


def _local_refs(plugin_data: Path, client_id: str) -> set[str]:
    refs = set()
    salt_file = plugin_data / "ref-salt"
    if salt_file.is_file():
        refs.add(anonymize.client_ref(client_id, salt_file.read_text(encoding="utf-8").strip()))
    with contextlib.suppress(anonymize.AnonymizeError):
        refs.add(anonymize.client_ref(client_id))
    return refs


def _plugin_state_files(plugin_data: Path, client_id: str) -> list[Path]:
    refs = _local_refs(plugin_data, client_id)
    return [plugin_data / d / f"{r}.json" for d in ("workflow", "nudge") for r in sorted(refs)]


def _scrub_audit(plugin_data: Path, client_id: str) -> int:
    """Drop the company's lines from the local audit log; returns how many were removed."""
    refs = _local_refs(plugin_data, client_id)
    removed = 0
    for path in sorted((plugin_data / "audit").glob("*.jsonl")):
        kept: list[str] = []
        lines = path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            try:
                ref = json.loads(line).get("client_ref")
            except (ValueError, AttributeError):
                ref = None
            if ref in refs:
                removed += 1
            else:
                kept.append(line)
        if len(kept) != len(lines):
            path.write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
    return removed


def _released_with(shared: Path, ref: str) -> bool:
    """True if the tag for the current VERSION is missing or still holds ``ref`` in an entry or playbook."""
    if not is_repo(shared) or keep_folders_missing(shared):
        return False
    tag = f"v{release.current_version(shared)}"
    if not release.tag_exists(shared, tag):
        return True
    try:
        git(shared, "grep", "-q", "-F", ref, tag, "--", *SHARED_EVIDENCE_DIRS)
    except BootstrapError:
        return False  # git grep exits 1 when nothing matches
    return True


def keep_folders_missing(shared: Path) -> bool:
    return not any((shared / d).is_dir() for d in SHARED_EVIDENCE_DIRS)


def _write_review_log(shared: Path, summary: dict[str, Any], mode: str, today: date) -> Path:
    path = shared / "review-log" / f"offboarding-{today.isoformat()}-{secrets.token_hex(2)}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Offboarding ({today.isoformat()})",
        "",
        f"- client_ref: `{summary['client_ref']}`",
        f"- Evidence: {mode}",
        f"- Entries changed: {summary['entries_changed']}; demoted: {summary['entries_demoted']}; "
        f"playbooks changed: {summary['playbooks_changed']}",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


LIVE_SESSIONS_TEXT = (
    "Claude Code is still running inside the company's workspace (process {pids}); it would keep writing "
    "the session's history. Quit every Claude Code session in that folder, then run this again."
)


def offboard_company(
    review: Path,
    client_id: str,
    *,
    workspace: Path | None = None,
    keep_lessons: bool = False,
    key_status: str = "not-applicable",
    plugin_data: Path | None = None,
    review_session: Path | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Withdraw the company's evidence (default), delete local copies, deactivate it, and return a receipt."""
    today = today or utcnow().date()
    plan = plan_company(review, client_id, workspace, review_session)
    entry = registry.get(review, client_id) or {}
    ref = plan["client_ref"]
    if keep_lessons and not plan["share_lessons"]:
        raise OffboardError(
            f"'{client_id}' never opted in to sharing lessons, so its lessons can't be kept; run without --keep-lessons"
        )
    if plan["live_sessions"]:
        raise OffboardError(LIVE_SESSIONS_TEXT.format(pids=", ".join(str(p) for p in plan["live_sessions"])))
    if workspace is not None and workspace.exists():
        found = json.loads((workspace / "client.json").read_text(encoding="utf-8")).get("id")
        if found != client_id:
            raise OffboardError(f"{workspace} belongs to '{found}', not '{client_id}'")

    shared = review / "shared"
    if not (shared / "config" / "gtm.json").is_file():
        raise OffboardError(f"no shared brain at {shared}")
    # Changes a previous run made but didn't release (it stopped at the commit or tag step).
    left_over = is_repo(shared) and bool(git(shared, "status", "--porcelain"))
    mode = "kept (company opted in to sharing)" if keep_lessons else "withdrawn"
    if keep_lessons:
        summary = {
            "client_ref": ref,
            "entries_changed": 0,
            "entries_demoted": 0,
            "playbooks_changed": 0,
            "entries": [],
            "playbooks": [],
        }
    else:
        summary = remove_client(shared, ref, today)
    _write_review_log(shared, summary, mode, today)
    version = None
    # Release when this run changed something, a previous run left changes behind, or the released
    # version still carries the company's evidence; otherwise `gtm sync` would never deliver the withdrawal.
    if summary["entries_changed"] or summary["playbooks_changed"] or left_over or _released_with(shared, ref):
        version = release.release(
            shared,
            "patch",
            [f"Withdrew evidence for offboarded company `{ref}`."],
            today,
            commit_message=f"offboard: withdraw evidence for {ref}",
        )
    else:
        write_index(shared)
        if is_repo(shared):
            commit_all(shared, f"offboard: record offboarding of {ref}")

    company_terms = anonymize.denylist_from_clients([entry])
    findings = [i for i in leaks.scan(shared, company_terms) if i.rule == "identity"]

    from gtm.review import branches_bringing_back

    # A review prepared before this still holds the company's evidence: it can't be accepted, so delete it.
    pending = branches_bringing_back(shared, ref)
    for branch in pending:
        git(shared, "branch", "-q", "-D", branch)
    history = claude_history.remove(workspace) if workspace is not None else claude_history.HistoryRemoval()
    workspace_deleted = False
    if workspace is not None and workspace.exists():
        shutil.rmtree(workspace)
        workspace_deleted = True
    # The weekly review's workspace holds copies of the companies that share lessons, and its Claude Code
    # history holds what those sessions read.
    review_copy = False
    review_history = claude_history.HistoryRemoval()
    if review_session is not None:
        copy = review_session / "clients" / f"gtm-client-{client_id}"
        if copy.exists():
            from gtm.review import remove_session

            remove_session(copy)
            (review_session / "report.json").unlink(missing_ok=True)
            review_copy = True
        if review_copy or plan["share_lessons"]:
            review_history = claude_history.remove(review_session)
    state_removed = 0
    audit_removed = 0
    if plugin_data is not None:
        for path in _plugin_state_files(plugin_data, client_id):
            if path.is_file():
                path.unlink()
                state_removed += 1
        audit_removed = _scrub_audit(plugin_data, client_id)

    captures = sending.capture_root(client_id)
    if captures.is_dir():
        state_removed += sum(1 for p in captures.iterdir() if p.is_file())
        shutil.rmtree(captures)

    if key_status == "removed":
        registry.update(review, client_id, sending_key_removed_on=today.isoformat())
    elif key_status == "missing" and entry.get("sending_key_removed_on"):
        key_status = "removed-earlier"  # a previous run deleted it, then stopped before finishing
    registry.update(review, client_id, status="inactive", share_lessons=False)
    receipt: dict[str, Any] = {
        "date": today.isoformat(),
        "client_id": client_id,
        "display_name": plan["display_name"],
        "client_ref": ref,
        "lessons": mode,
        "entries_changed": summary["entries_changed"],
        "entries_demoted": summary["entries_demoted"],
        "playbooks_changed": summary["playbooks_changed"],
        "shared_brain_version": version or release.current_version(shared),
        "identity_findings_in_shared_brain": len(findings),
        "workspace_deleted": workspace_deleted,
        "workspace": plan["workspace"],
        "plugin_state_files_removed": state_removed,
        "audit_lines_removed": audit_removed,
        "claude_sessions_removed": history.sessions,
        "claude_prompts_removed": history.prompts,
        "claude_sessions_left": history.sessions_left,
        "claude_settings_entries_removed": history.config_entries,
        "claude_settings_entries_left": history.config_entries_left,
        "claude_settings_skipped": history.config_skipped,
        "claude_settings_error": history.config_error,
        "claude_config_dir": claude_history.config_dir().as_posix(),
        "review_copy_removed": review_copy,
        "review_branches_deleted": pending,
        "review_sessions_removed": review_history.sessions,
        "claude_config_file": claude_history.config_file().as_posix(),
        "sending_key": key_status,
        "registry_status": "inactive",
    }
    receipt_path = review / "offboarding" / f"{today.isoformat()}-{client_id}.md"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text(render_receipt(receipt), encoding="utf-8")
    receipt["receipt_path"] = receipt_path.as_posix()
    if is_repo(review):
        commit_all(review, f"offboard: {client_id}")
    return receipt


KEY_STATUS_TEXT = {
    "removed": "deleted from your keychain",
    "manual": "stored in your password manager: delete that item, and ask the company to revoke the key",
    "missing": "not found in your keychain (nothing to delete)",
    "removed-earlier": "deleted from your keychain by an earlier offboarding run",
    "not-applicable": "no key on record",
}


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else plural or singular + 's'}"


def _history_text(r: dict[str, Any]) -> str:
    sessions = int(r.get("claude_sessions_removed") or 0)
    prompts = int(r.get("claude_prompts_removed") or 0)
    entries = int(r.get("claude_settings_entries_removed") or 0)
    text = (
        f"{_count(sessions, 'session transcript')} deleted, with their file backups and to-do lists"
        if sessions
        else "no session transcripts found"
    )
    text += f"; {_count(prompts, 'typed prompt')} removed from the prompt history"
    text += f"; {_count(entries, 'settings entry', 'settings entries')} removed from Claude Code's settings file"
    return text


def _review_text(r: dict[str, Any]) -> str:
    parts = ["the company's copy deleted" if r.get("review_copy_removed") else "held no copy of the company"]
    n = int(r.get("review_sessions_removed") or 0)
    if n:
        parts.append(f"{_count(n, 'review session transcript')} deleted")
    return "; ".join(parts)


def _history_left(r: dict[str, Any]) -> list[str]:
    """What is still on this computer after the rescan, each with what to do about it."""
    out = []
    left = int(r.get("claude_sessions_left") or 0)
    if left:
        out.append(
            f"{_count(left, 'session transcript')} under {r.get('claude_config_dir')}/projects may belong to the "
            "workspace but could not be told apart from other folders' transcripts: open each and delete it "
            "if it is the company's"
        )
    entries = int(r.get("claude_settings_entries_left") or 0)
    if r.get("claude_settings_skipped"):
        out.append(
            f"Claude Code was running, so its settings file ({r.get('claude_config_file')}) was left alone "
            f"({_count(entries, 'entry', 'entries')} for the workspace): quit every Claude Code session and run "
            "`gtm offboard` again"
        )
    elif entries:
        out.append(
            f"{_count(entries, 'settings entry', 'settings entries')} for the workspace still in "
            f"{r.get('claude_config_file')}: remove them by hand"
        )
    if r.get("claude_settings_error"):
        out.append(f"could not update {r['claude_settings_error']}: remove the workspace's entry by hand")
    return out


UNTOUCHED = (
    "the company's own repository on its GitHub, which stays with the company",
    "past versions in the shared brain's git history (a random code and aggregate numbers, never the "
    "company's name), and any copy of the shared brain you pushed elsewhere before this release",
    "other companies' workspaces keep their copy of the previous shared-brain version until their next `gtm sync`",
    "transcripts of Claude Code sessions run from your personal home (gtm-review) itself, Claude Code's shell "
    "snapshots, and backups of its settings file",
)


def render_receipt(r: dict[str, Any]) -> str:
    lessons = (
        f"withdrawn from the shared brain ({_count(r['entries_changed'], 'entry', 'entries')} changed, "
        f"{r['entries_demoted']} demoted, {_count(r['playbooks_changed'], 'playbook')} updated; "
        f"shared brain now at {r['shared_brain_version']})"
        if r["lessons"] == "withdrawn"
        else "kept in anonymized form, as the company agreed (lesson sharing was opted in)"
    )
    scan = (
        "none of the company's names or domains appear in the shared brain"
        if r["identity_findings_in_shared_brain"] == 0
        else f"{r['identity_findings_in_shared_brain']} mention(s) of the company found in the shared brain: "
        "run `gtm validate` on it and remove them"
    )
    workspace = (
        f"deleted from this computer ({r['workspace']})"
        if r["workspace_deleted"]
        else "not on this computer (nothing to delete)"
    )
    lines = [
        f"# Offboarding receipt: {r['display_name']} ({r['date']})",
        "",
        f"- Company id: `{r['client_id']}` (anonymous reference `{r['client_ref']}`)",
        f"- Lessons and evidence: {lessons}",
        f"- Leak check: {scan}",
        f"- Local workspace: {workspace}",
        f"- Sending-tool API key: {KEY_STATUS_TEXT.get(r['sending_key'], r['sending_key'])}",
        f"- Local session state: {_count(r['plugin_state_files_removed'], 'file')} removed; "
        f"{_count(int(r.get('audit_lines_removed') or 0), 'audit log line')} removed",
        f"- Claude Code history: {_history_text(r)}",
        f"- Weekly review workspace: {_review_text(r)}",
        *(
            [
                f"- Unaccepted weekly review: {', '.join(r['review_branches_deleted'])} deleted, because it was "
                "prepared before this and still held the company's evidence; run gtm review --fresh"
            ]
            if r.get("review_branches_deleted")
            else []
        ),
        "- Registry: marked inactive; the company's names stay on the blocklist so they can never be written "
        "into the shared brain",
    ]
    left = _history_left(r)
    if left:
        lines += ["", "## Still on this computer", ""] + [f"- {item}" for item in left]
    lines += ["", "## Not touched by this command", ""] + [f"- {item}" for item in UNTOUCHED]
    if r["sending_key"] != "not-applicable":
        lines += [
            "",
            "Ask the company to revoke the sending-tool key in its sending tool, even though your copy is gone.",
        ]
    return "\n".join(lines) + "\n"


def company_main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="offboard_company.py", description="Offboard a company you are leaving.")
    ap.add_argument("action", choices=("plan", "run", "record-key"))
    ap.add_argument("--review", type=Path, required=True, help="your gtm-review workspace")
    ap.add_argument("--client-id", required=True)
    ap.add_argument("--workspace", type=Path, help="the company's local workspace, deleted on run")
    ap.add_argument("--keep-lessons", action="store_true")
    ap.add_argument("--key-status", choices=sorted(KEY_STATUS_TEXT), default="not-applicable")
    ap.add_argument("--plugin-data", type=Path)
    ap.add_argument("--review-session", type=Path, help="the weekly review's workspace (gtm review)")
    args = ap.parse_args(argv)
    try:
        if args.action == "plan":
            print(json.dumps(plan_company(args.review, args.client_id, args.workspace, args.review_session), indent=2))
            return 0
        if args.action == "record-key":
            # Called right after the keychain item is deleted, so a run that fails later still knows.
            registry.update(args.review, args.client_id, sending_key_removed_on=utcnow().date().isoformat())
            return 0
        receipt = offboard_company(
            args.review,
            args.client_id,
            workspace=args.workspace,
            keep_lessons=args.keep_lessons,
            key_status=args.key_status,
            plugin_data=args.plugin_data,
            review_session=args.review_session,
        )
    except (OffboardError, registry.RegistryError, BootstrapError, release.ReleaseError, OSError) as exc:
        print(f"offboard: {exc}", file=sys.stderr)
        return 2
    print(render_receipt(receipt), end="")
    print(f"\nReceipt saved to {receipt['receipt_path']}")
    return 0
