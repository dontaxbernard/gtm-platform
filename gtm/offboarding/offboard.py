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

from gtm.brain import release
from gtm.brain.index import write_index
from gtm.core.config import load_config
from gtm.core.util import read_frontmatter, render_frontmatter, utcnow, write_text
from gtm.experiments import promotion
from gtm.offboarding import breakdown, claude_history, handover
from gtm.safety import anonymize, leaks
from gtm.sending import connector as sending
from gtm.setup import registry
from gtm.setup.bootstrap import BootstrapError, commit_all, commit_audit, git, is_repo

ENTRY_DIRS = ("lessons", "patterns", "anti-patterns")


class OffboardError(ValueError):
    pass


# What a damaged file can raise while its withdrawal is worked out in memory.
_PLAN_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError)


def _reason(exc: BaseException) -> str:
    """A one-line reason a person can act on, not a parser's multi-line dump."""
    text = str(exc).strip()
    if "missing YAML frontmatter" in text:
        return "it has no complete frontmatter block (a line of --- at the start and another after the fields)"
    mark = getattr(exc, "problem_mark", None) or getattr(exc.__cause__, "problem_mark", None)
    first = text.splitlines()[0] if text else type(exc).__name__
    return f"it can't be read ({first}" + (f", near line {mark.line + 1})" if mark else ")")


def _entry_shape(data: dict[str, Any]) -> str | None:
    """Fields withdrawal would silently get wrong rather than crash on."""
    # shortcut: any damaged file stops offboarding, even one with nothing of the leaving company in it, and a
    # `hold` or playbook that isn't a mapping now refuses where it used to be skipped; the message names the fix.
    evidence = data.get("evidence")
    if evidence is not None and not (isinstance(evidence, list) and all(isinstance(e, dict) for e in evidence)):
        return "its evidence field isn't a list of results"
    if data.get("contradicted_by") is not None and not isinstance(data["contradicted_by"], list):
        return "its contradicted_by field isn't a list of tests"
    hold = data.get("hold")
    if hold is not None and not (isinstance(hold, dict) and isinstance(hold.get("by"), list)):
        return "its hold field has no list of tests under by"
    return None


def _withdraw_entry(
    data: dict[str, Any], body: str, ref: str, promo: dict[str, Any], today: date
) -> dict[str, Any] | None:
    """The company's evidence taken out of one entry, in memory (``data`` and ``body`` are updated in place)."""
    evidence = list(data.get("evidence") or [])
    kept = [ev for ev in evidence if ev.get("client_ref") != ref]
    if len(kept) == len(evidence):
        return None
    change: dict[str, Any] = {
        "id": data.get("id"),
        "removed": len(evidence) - len(kept),
        "removed_ids": sorted(str(ev.get("decision_id")) for ev in evidence if ev.get("client_ref") == ref),
        "status_before": data.get("status"),
        "scope_before": data.get("scope"),
    }
    if not kept:
        # Everything in it came from this company: delete it, don't leave its text behind.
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
        change["body"] = body.rstrip() + f"\n\n> Demoted to candidate on {today.isoformat()}: {reason}.\n"
    data["last_validated"] = today.isoformat()
    change.update(status_after=data.get("status"), scope_after=data.get("scope"), remaining=len(kept))
    return change


def _withdraw_playbook(data: Any, ref: str) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        raise ValueError("it isn't a YAML mapping")
    source = data.get("source") or {}
    refs = list(source.get("client_refs") or [])
    if ref not in refs:
        return None
    source["client_refs"] = [r for r in refs if r != ref]
    data["source"] = source
    # Built only from this company's campaigns: delete it, copy and all.
    after = "deleted" if not source["client_refs"] else data.get("status")
    return {"id": data.get("id"), "status_before": data.get("status"), "status_after": after}


def _refuse(shared: Path, problems: list[str]) -> OffboardError:
    return OffboardError(
        "\n".join(
            [
                f"stopped before changing anything: {_count(len(problems), 'file')} in the shared brain ({shared}) "
                "can't be used.",
                *(f"  - {p}" for p in problems),
                f"To fix each one: if you saved it before, `git -C {shared} diff -- <file>` shows what changed and "
                f"`git -C {shared} checkout -- <file>` puts back the saved version (this throws away edits to that "
                "file). If it is new and half-written, finish it or delete it. `gtm validate shared` checks every file "
                "in full. Commit the fix in the shared brain before you run the offboarding again: anything left "
                "uncommitted there goes out with the offboarding release.",
            ]
        )
    )


def remove_client(shared: Path, ref: str, today: date | None = None, *, dry_run: bool = False) -> dict[str, Any]:
    """Take one company's evidence out of every shared entry and playbook. Every file is read and every change
    worked out in memory first; one damaged file stops it with nothing written (stress trial S5: it used to stop
    after rewriting others). ``dry_run`` only checks."""
    if not ref.startswith("c-") or len(ref) != 10:
        raise OffboardError(f"'{ref}' is not a client_ref")
    today = today or utcnow().date()
    promo = load_config(shared)["promotion"]
    problems: list[str] = []
    loaded: dict[Path, tuple[dict[str, Any], str]] = {}
    entries = []
    writes: dict[Path, str | None] = {}  # None deletes the file
    for d in ENTRY_DIRS:
        for path in sorted((shared / d).glob("*.md")):
            rel = path.relative_to(shared).as_posix()
            try:
                data, body = read_frontmatter(path)
            except (OSError, ValueError) as exc:
                problems.append(f"{rel}: {_reason(exc)}")
                continue
            shape = _entry_shape(data)
            try:
                change = None if shape else _withdraw_entry(data, body, ref, promo, today)
            except _PLAN_ERRORS as exc:
                shape = f"one of its results can't be used ({type(exc).__name__}: {str(exc).splitlines()[0]})"
            if shape:
                problems.append(f"{rel}: {shape}")
                continue
            if change:
                change["path"] = rel
                entries.append(change)
                body = change.pop("body", body)
                writes[path] = None if change["status_after"] == "deleted" else render_frontmatter(data, body)
            if writes.get(path, "") is not None:
                loaded[path] = (data, body)
    # Other entries may name this company's tests in contradicted_by or a hold: take those out too.
    gone = {i for change in entries for i in change.pop("removed_ids")}
    for path, (data, body) in loaded.items() if gone else []:
        try:
            before = (list(data.get("contradicted_by") or []), dict(data.get("hold") or {}))
            if data.get("contradicted_by"):
                data["contradicted_by"] = [x for x in data["contradicted_by"] if x not in gone]
            if data.get("hold"):
                data["hold"]["by"] = [x for x in data["hold"]["by"] if x not in gone]
        except _PLAN_ERRORS as exc:
            problems.append(f"{path.relative_to(shared).as_posix()}: a test it lists can't be used ({exc})")
            continue
        if (list(data.get("contradicted_by") or []), dict(data.get("hold") or {})) != before:
            writes[path] = render_frontmatter(data, body)
    playbooks = []
    for path in sorted((shared / "playbooks").rglob("*.y*ml")):
        rel = path.relative_to(shared).as_posix()
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            change = _withdraw_playbook(data, ref)
        except _PLAN_ERRORS as exc:
            problems.append(f"{rel}: {_reason(exc)}")
            continue
        if change:
            change["path"] = rel
            playbooks.append(change)
            deleted = change["status_after"] == "deleted"
            writes[path] = None if deleted else yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    if problems:
        raise _refuse(shared, problems)
    if not dry_run:
        # shortcut: a disk error part way through this loop can still leave it half-done (#8 makes each write
        # atomic; a rerun finishes the job), and a file damaged between `plan` and `run` is caught only at `run`.
        for path, text in writes.items():
            if text is None:
                path.unlink()
            else:
                write_text(path, text)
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
        write_text(args.summary_json, json.dumps(summary, indent=2) + "\n")
    md = render_markdown(summary)
    if args.summary_md:
        write_text(args.summary_md, md)
    print(md, end="")
    return 0


# --------------------------------------------------------------------------- #
# Whole-company offboarding (`gtm offboard <id>`, personal topology D16)
# --------------------------------------------------------------------------- #


def _company_ref(entry: dict[str, Any]) -> str:
    ref = entry.get("client_ref")
    if isinstance(ref, str) and ref:
        return ref
    if entry.get("former_refs"):
        # Onboarded again: its code is random and recorded. Deriving one would give back the departed code.
        raise OffboardError(f"the registry entry for '{entry['id']}' lost its client_ref; restore it from git history")
    try:
        return anonymize.client_ref(str(entry["id"]))
    except anonymize.AnonymizeError as exc:
        raise OffboardError(
            f"the registry entry for '{entry['id']}' has no client_ref and GTM_REF_SALT is not set"
        ) from exc


def in_company_repo(workspace: Path) -> str:
    """Whether the company's own repository has the workspace: "all", "part" (something isn't pushed) or "none".
    shortcut: judged from this computer's last contact with the repository, not by asking GitHub, revisit if a
    company's repository is ever deleted before offboarding."""
    if not is_repo(workspace):
        return "none"
    try:
        ahead = git(workspace, "rev-list", "--count", "@{upstream}..HEAD")
    except BootstrapError:
        return "none"
    return "all" if ahead == "0" and not git(workspace, "status", "--porcelain") else "part"


def workspace_warnings(workspace: Path) -> list[str]:
    """What the operator should know before the local workspace is deleted."""
    if not workspace.exists():
        return []
    left_out = _left_out(workspace)
    return _push_warnings(workspace) + (
        [f"not in the company's copy of the workspace (lead lists, exports and local settings): {', '.join(left_out)}; "
         "move out anything the company should keep"]
        if left_out
        else []
    )


def _left_out(workspace: Path) -> list[str]:
    try:
        return handover.contents(workspace)[1]
    except (OSError, handover.HandoverError) as exc:
        raise OffboardError(f"cannot copy the workspace for the company: {exc}. Nothing was deleted") from exc


def _push_warnings(workspace: Path) -> list[str]:
    if not is_repo(workspace):
        return ["the workspace is not a git repository, so nothing in it has been pushed to the company"]
    warnings = []
    if git(workspace, "status", "--porcelain"):
        warnings.append("the workspace has uncommitted changes")
    try:
        ahead = git(workspace, "rev-list", "--count", "@{upstream}..HEAD")
    except BootstrapError:
        warnings.append(
            "the workspace has no upstream on the company's GitHub, so its history exists only here and in the copy "
            "this writes for them"
        )
    else:
        if ahead != "0":
            warnings.append(f"the workspace has {ahead} commit(s) not pushed to the company's repo")
    return warnings


SHARED_EVIDENCE_DIRS = ("lessons", "patterns", "anti-patterns", "playbooks")
KEYCHAIN_PREFIX = "gtm-sending-"  # same as cli/gtm and gtm.setup.bootstrap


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
    ref = _company_ref(entry)
    audit_warning = []
    if workspace is not None and workspace.exists():
        # The last session's audit lines are committed first, so they go out with the operator's push.
        try:
            commit_audit(workspace)
        except BootstrapError as exc:
            audit_warning.append(str(exc))
    shared = review / "shared"
    if (shared / "config" / "gtm.json").is_file():
        # Before the plan is shown, so a damaged file stops offboarding before the key or anything else goes.
        remove_client(shared, ref, dry_run=True)
    return {
        "client_id": client_id,
        "display_name": entry.get("display_name"),
        "client_ref": ref,
        "status": entry.get("status"),
        "share_lessons": bool(entry.get("share_lessons")),
        "secret_ref": secret_ref,
        "workspace": workspace.as_posix() if workspace else None,
        "workspace_exists": bool(workspace and workspace.exists()),
        "warnings": audit_warning + (workspace_warnings(workspace) if workspace else []),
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
            write_text(path, "".join(f"{line}\n" for line in kept))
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
    write_text(path, "\n".join(lines) + "\n")
    return path


LIVE_SESSIONS_TEXT = (
    "Claude Code is still running inside the company's workspace (process {pids}); it would keep writing "
    "the session's history. Quit every Claude Code session in that folder, then run this again."
)


def gtm_roots(
    review: Path, client_id: str, *, workspace: Path | None, plugin_data: Path | None,
    review_session: Path | None, gtm_home: Path | None,
) -> list[Path | None]:
    """Every folder of gtm's that offboarding empties or keeps: the breakdown must go in none of them."""
    return [review, workspace, plugin_data, review_session, gtm_home, sending.capture_root(client_id).parents[1]]


def first_breakdown(
    review: Path,
    client_id: str,
    plan: dict[str, Any],
    path: Path,
    *,
    workspace: Path | None,
    plugin_data: Path | None,
    review_session: Path | None,
    gtm_home: Path | None,
    today: date,
) -> tuple[Path, dict[str, Any]]:
    """The company's breakdown, made before anything is deleted (the key included), outside gtm's folders."""
    ws = workspace if workspace is not None and workspace.is_dir() else None
    roots = gtm_roots(review, client_id, workspace=workspace, plugin_data=plugin_data,
                      review_session=review_session, gtm_home=gtm_home)
    try:
        path = breakdown.check_path(path, roots=roots)
    except breakdown.BreakdownError as exc:
        raise OffboardError(str(exc)) from None
    entry = registry.get(review, client_id) or {}
    held = breakdown.inventory(
        review=review,
        client_id=client_id,
        display_name=str(plan["display_name"]),
        ref=plan["client_ref"],
        workspace=workspace,
        secret_ref=plan["secret_ref"],
        rerun=plan["status"] == "inactive" or bool(entry.get("offboarding_started_on")),
    )
    if ws is not None:
        copy = handover.path_for(path)
        try:
            left_out = handover.write(ws, copy)
        except handover.HandoverError as exc:
            raise OffboardError(str(exc)) from exc
        held.update(copy=copy.as_posix(), left_out=left_out, company_repo=in_company_repo(ws))
    breakdown.write(path, held, today.isoformat())
    return path, held


def _delete_workspace(workspace: Path) -> bool:
    """Rename the workspace out of the way, then delete it. A delete that stops part way (a locked file, a crash)
    then never leaves half a workspace that later runs can't read or would hand over as whole: a rerun finishes it."""
    aside = workspace.with_name(f".offboarding-{workspace.name}")
    found = aside.exists()
    if found:
        shutil.rmtree(aside)
    if workspace.exists():
        workspace.rename(aside)
        shutil.rmtree(aside)
        found = True
    return found


def offboard_company(
    review: Path,
    client_id: str,
    *,
    workspace: Path | None = None,
    key_status: str = "not-applicable",
    key_backend: str = "",
    breakdown_path: Path | None = None,
    plugin_data: Path | None = None,
    review_session: Path | None = None,
    gtm_home: Path | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Withdraw every piece of the company's evidence, delete local copies, deactivate it, and return a receipt.
    Offboarding is final: nothing of the company stays in the shared brain, and no review prepared before it
    can be accepted afterwards. Onboarding the same company again starts clean (see ``registry.add``)."""
    today = today or utcnow().date()
    plan = plan_company(review, client_id, workspace, review_session)
    entry = registry.get(review, client_id) or {}
    ref = plan["client_ref"]
    if plan["live_sessions"]:
        raise OffboardError(LIVE_SESSIONS_TEXT.format(pids=", ".join(str(p) for p in plan["live_sessions"])))
    if workspace is not None and workspace.exists():
        found = json.loads((workspace / "client.json").read_text(encoding="utf-8")).get("id")
        if found != client_id:
            raise OffboardError(f"{workspace} belongs to '{found}', not '{client_id}'")

    shared = review / "shared"
    if not (shared / "config" / "gtm.json").is_file():
        raise OffboardError(f"no shared brain at {shared}")
    held = None
    if breakdown_path is not None:
        breakdown_path, held = first_breakdown(
            review, client_id, plan, breakdown_path, workspace=workspace, plugin_data=plugin_data,
            review_session=review_session, gtm_home=gtm_home, today=today,
        )
    # Changes a previous run made but didn't release (it stopped at the commit or tag step).
    left_over = is_repo(shared) and bool(git(shared, "status", "--porcelain"))
    mode = "withdrawn"
    # From here on a run that stops has removed something: the next one's breakdown must say so.
    registry.update(review, client_id, offboarding_started_on=today.isoformat())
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

    from gtm.digest.review import holds, pending_branches, remove_session

    # Any review prepared before this was built while the company was still in: none can be accepted now.
    # A rerun for a company that had already left ends only reviews that carry its code, not newer ones.
    rerun = entry.get("status") == "inactive"
    pending = [b for b in pending_branches(shared) if not rerun or holds(shared, b, ref)]
    for branch in pending:
        git(shared, "branch", "-q", "-D", branch)
    history = claude_history.remove(workspace) if workspace is not None else claude_history.HistoryRemoval()
    workspace_deleted = workspace is not None and _delete_workspace(workspace)
    # The weekly review's workspace holds copies of the companies that share lessons, and its Claude Code
    # history holds what those sessions read.
    review_copy = review_removed = False
    review_history = claude_history.HistoryRemoval()
    if review_session is not None:
        # The whole unfinished review goes, not just the company's copy: its report, brain and notes were
        # written while the company was in.
        review_copy = (review_session / "clients" / f"gtm-client-{client_id}").exists()
        if review_session.exists() and (review_copy or not rerun):
            review_history = claude_history.remove(review_session)
            remove_session(review_session)
            review_removed = True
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

    if key_status in {"removed", "confirmed"}:
        registry.update(review, client_id, sending_key_removed_on=today.isoformat())
    elif key_status == "missing" and entry.get("sending_key_removed_on"):
        key_status = "removed-earlier"  # a previous run deleted it, then stopped before finishing
    elif key_status == "manual" and entry.get("sending_key_removed_on"):
        key_status = "confirmed"  # an earlier run recorded that the operator deleted it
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
        "review_session_removed": review_removed,
        "review_branches_deleted": pending,
        "review_sessions_removed": review_history.sessions,
        "claude_config_file": claude_history.config_file().as_posix(),
        "sending_key": key_status,
        "key_item": str(plan["secret_ref"]).removeprefix("keychain:"),
        "secret_ref": plan["secret_ref"],
        "key_backend": key_backend,
        "registry_status": "inactive",
    }
    if breakdown_path is not None:
        receipt["breakdown_path"] = breakdown_path.as_posix()
        receipt["workspace_copy"] = (held or {}).get("copy")
    receipt_path = review / "offboarding" / f"{today.isoformat()}-{client_id}.md"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    write_text(receipt_path, render_receipt(receipt))
    receipt["receipt_path"] = receipt_path.as_posix()
    if held is not None and breakdown_path is not None:
        left = _history_left(receipt)
        breakdown.write(breakdown_path, held, today.isoformat(), receipt, left, complete(receipt) and not left)
    if is_repo(review):
        commit_all(review, f"offboard: {client_id}")
    return receipt


# The operator may be the company itself, whose only record this then is.
BREAKDOWN_NOTE = "gtm keeps no other copy"
KEEP_OR_SEND = (
    "If this is your own business, keep these files somewhere safe: they may be your only record. If you ran the "
    "engine for another company, send them, check the company can open them, then delete yours."
)

KEY_STATUS_TEXT = {
    "removed": "deleted from your keychain",
    "manual": "NOT confirmed deleted: it is kept outside gtm (see Action needed)",
    "missing": "not found in your keychain (nothing to delete)",
    "removed-earlier": "deleted from your keychain by an earlier offboarding run",
    "left": "NOT deleted: a copy you saved by hand is still in your keychain (see Action needed)",
    "confirmed": "deleted by you from where you kept it (you confirmed it with --key-deleted)",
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
    if not r.get("review_session_removed"):
        return "no unfinished review on this computer"
    copy = "it held the company's copy" if r.get("review_copy_removed") else "it held no copy of the company"
    parts = [f"the unfinished review was deleted ({copy}); run gtm review --fresh"]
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
    "the company's own repository on its GitHub, if it has one, which stays with the company",
    "past versions in the shared brain's git history (a random code and aggregate numbers, never the "
    "company's name), and any copy of the shared brain you pushed elsewhere before this release, including "
    "weekly-review branches you pushed (delete those on GitHub too)",
    "your registry, which keeps the company's id, names, domains and anonymous codes so they stay blocked from "
    "the shared brain (it is the one place that links a code to the company)",
    "other companies' workspaces keep their copy of the previous shared-brain version until their next `gtm sync`",
    "transcripts of Claude Code sessions run from your personal home (gtm-review) itself, Claude Code's shell "
    "snapshots, and backups of its settings file",
)


def _steps_left(r: dict[str, Any]) -> list[list[str]]:
    """What still stands between this offboarding and "nothing of the company is left", as numbered steps."""
    cid = r["client_id"]
    out = []
    if r["sending_key"] == "left":
        item = r.get("key_item") or f"{KEYCHAIN_PREFIX}{cid}"
        out.append(
            [
                f"A copy of the company's sending-tool key that you saved by hand (named `{item}`) is still in your "
                "keychain, and gtm could not delete it. To delete it:",
                "1. Open Keychain Access (press Command+Space, type Keychain Access, press Return).",
                f"2. Type `{item}` in the search box at the top right.",
                "3. Right-click each item it finds, choose Delete, and confirm.",
                f"4. Run `gtm offboard {cid}` again. It re-checks, and writes a complete receipt once no copy is left.",
            ]
        )
    if r["sending_key"] == "manual":
        out.append(
            [
                f"The company's sending-tool key is kept outside gtm (`{r.get('secret_ref')}`), so gtm can't delete "
                "it or check that it's gone. To delete it:",
                "1. In 1Password or Vault, delete that item. If it starts with `env:`, remove the line that sets it "
                "from your shell profile (such as ~/.zshrc) and open a new terminal.",
                f"2. Run `gtm offboard {cid} --key-deleted` to record that you did.",
            ]
        )
    if r["identity_findings_in_shared_brain"]:
        out.append(
            [
                "The company's name or a domain still appears in your shared brain. To remove it:",
                "1. From gtm-review, run `gtm validate shared` to see where.",
                "2. Remove each mention and commit the change in the shared brain.",
                f"3. Run `gtm offboard {cid}` again.",
            ]
        )
    return out


# shortcut: on Linux a copy saved by hand has no fixed attributes to search by, so gtm only says to check.
LINUX_KEY_NOTE = (
    "; on Linux gtm deletes only the copy it saved, so check your keyring app (such as Seahorse) for any copy "
    "you saved by hand under another name"
)


def _linux_keychain(r: dict[str, Any]) -> bool:
    return r.get("key_backend") == "secret-service" and str(r.get("secret_ref") or "").startswith("keychain:")


def complete(r: dict[str, Any]) -> bool:
    """Complete only when nothing of the company is known or suspected to be left: no key copy gtm couldn't
    delete, no key it couldn't check, and no mention of the company in the shared brain."""
    return not _steps_left(r)


def _action_needed(r: dict[str, Any]) -> list[str]:
    steps = _steps_left(r)
    lines = [
        f"**NOT COMPLETE: {_count(len(steps), 'step is', 'steps are')} left.** Everything else below is done.",
        "",
        "## Action needed",
        "",
    ]
    for block in steps:
        lines += [block[0], "", *block[1:], ""]
    return lines


def render_receipt(r: dict[str, Any]) -> str:
    lessons = (
        f"withdrawn from the shared brain ({_count(r['entries_changed'], 'entry', 'entries')} changed, "
        f"{r['entries_demoted']} demoted, {_count(r['playbooks_changed'], 'playbook')} updated; "
        f"shared brain now at {r['shared_brain_version']})"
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
        *(_action_needed(r) if not complete(r) else []),
        f"- Company id: `{r['client_id']}` (anonymous reference `{r['client_ref']}`)",
        f"- Lessons and evidence: {lessons}",
        f"- Leak check: {scan}",
        f"- Local workspace: {workspace}",
        f"- Sending-tool API key: {KEY_STATUS_TEXT.get(r['sending_key'], r['sending_key'])}"
        + (LINUX_KEY_NOTE if _linux_keychain(r) else ""),
        f"- Local session state: {_count(r['plugin_state_files_removed'], 'file')} removed; "
        f"{_count(int(r.get('audit_lines_removed') or 0), 'audit log line')} removed",
        f"- Claude Code history: {_history_text(r)}",
        f"- Weekly review workspace: {_review_text(r)}",
        *(
            [f"- Data breakdown for the company: {r['breakdown_path']} ({BREAKDOWN_NOTE})"]
            if r.get("breakdown_path")
            else []
        ),
        *(
            [f"- Copy of the workspace for the company: {r['workspace_copy']}"]
            if r.get("workspace_copy")
            else []
        ),
        *([f"- {KEEP_OR_SEND}"] if r.get("breakdown_path") else []),
        *(
            [
                f"- Unaccepted weekly review: {', '.join(r['review_branches_deleted'])} deleted, because it was "
                "prepared while the company was still in; run gtm review --fresh"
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
    ap.add_argument("action", choices=("plan", "breakdown", "run", "record-key"))
    ap.add_argument("--review", type=Path, required=True, help="your gtm-review workspace")
    ap.add_argument("--client-id", required=True)
    ap.add_argument("--workspace", type=Path, help="the company's local workspace, deleted on run")
    ap.add_argument("--key-status", choices=sorted(KEY_STATUS_TEXT), default="not-applicable")
    ap.add_argument("--key-backend", default="", help="where the keychain key lived (macos or secret-service)")
    ap.add_argument("--breakdown", type=Path, help="write the company's data breakdown here (outside gtm's folders)")
    ap.add_argument("--plugin-data", type=Path)
    ap.add_argument("--review-session", type=Path, help="the weekly review's workspace (gtm review)")
    ap.add_argument("--gtm-home", type=Path, help="gtm's home folder (the breakdown may not go inside it)")
    args = ap.parse_args(argv)
    try:
        if args.action == "plan":
            print(json.dumps(plan_company(args.review, args.client_id, args.workspace, args.review_session), indent=2))
            return 0
        if args.action == "breakdown":
            # Before the key or anything else is deleted; `run` then completes it.
            if args.breakdown is None:
                raise OffboardError("breakdown needs --breakdown FILE")
            copy = handover.path_for(args.breakdown.expanduser())
            if copy.exists() and args.workspace is not None and args.workspace.is_dir():
                raise OffboardError(
                    f"{copy} already exists and may be a company's only copy; move it or pick another name"
                )
            plan = plan_company(args.review, args.client_id, args.workspace, args.review_session)
            path, _ = first_breakdown(
                args.review, args.client_id, plan, args.breakdown, workspace=args.workspace,
                plugin_data=args.plugin_data, review_session=args.review_session, gtm_home=args.gtm_home,
                today=utcnow().date(),
            )
            print(f"The company's data breakdown is at {path}")
            return 0
        if args.action == "record-key":
            # Called right after the keychain item is deleted, so a run that fails later still knows.
            registry.update(args.review, args.client_id, sending_key_removed_on=utcnow().date().isoformat())
            return 0
        receipt = offboard_company(
            args.review,
            args.client_id,
            workspace=args.workspace,
            key_status=args.key_status,
            key_backend=args.key_backend,
            breakdown_path=args.breakdown,
            plugin_data=args.plugin_data,
            review_session=args.review_session,
            gtm_home=args.gtm_home,
        )
    except (OffboardError, registry.RegistryError, BootstrapError, release.ReleaseError, OSError) as exc:
        print(f"offboard: {exc}", file=sys.stderr)
        return 2
    print(render_receipt(receipt), end="")
    print(f"\nReceipt saved to {receipt['receipt_path']}")
    if receipt.get("breakdown_path"):
        print(f"The company's data breakdown is at {receipt['breakdown_path']} ({BREAKDOWN_NOTE})")
        if receipt.get("workspace_copy"):
            print(f"The company's copy of its workspace is at {receipt['workspace_copy']}")
        print(KEEP_OR_SEND)
    return 0 if complete(receipt) else 3
