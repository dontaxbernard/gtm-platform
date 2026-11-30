"""The data breakdown a company gets when the operator offboards it (`gtm offboard --breakdown`).

Written before anything is deleted, to a file the operator chooses outside gtm's folders, then completed
with what offboarding did. gtm keeps no copy: offboarding leaves nothing of the company behind, and the
breakdown names the company's tests. It lists only the company's own contribution, never another
company's code or numbers. The workspace holds no contact-level data (no names, emails or reply text),
so none can appear here.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from gtm.core.util import is_temp, read_frontmatter, write_text

ENTRY_DIRS = {"lessons": "lesson", "patterns": "pattern", "anti-patterns": "anti-pattern"}
WORKSPACE_PARTS = (
    ("winners", "winning variants written up"),
    ("anti-patterns", "losing patterns written up"),
    ("playbooks", "playbooks"),
    ("snapshots", "campaign result snapshots (aggregate counts only)"),
    ("digests", "weekly digests"),
    ("context", "context notes (offer, ideal customer, voice, competitors)"),
)


class BreakdownError(ValueError):
    pass


def check_path(path: Path, *, roots: Iterable[Path | None]) -> Path:
    """Where the breakdown may go: not inside any of gtm's own folders, which must keep nothing of the company."""
    target = path.expanduser().resolve()
    for inside in roots:
        if inside is not None and target.is_relative_to(inside.expanduser().resolve()):
            raise BreakdownError(
                f"{path} is inside {inside}, one of gtm's own folders, which must keep nothing of the company; "
                "choose a path outside it (the default is your Downloads folder)"
            )
    if target.is_dir():
        raise BreakdownError(f"{path} is a folder; give a file name such as {path}/breakdown.md")
    if not target.parent.is_dir():
        raise BreakdownError(f"the folder {target.parent} does not exist")
    return target


def _files(folder: Path) -> int:
    files = (p for p in folder.rglob("*") if p.is_file() and p.name != ".gitkeep" and not is_temp(p))
    return sum(1 for _ in files) if folder.is_dir() else 0


def _tests(workspace: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted((workspace / "decisions").glob("*.md")):
        try:
            data = read_frontmatter(path)[0]
        except (OSError, ValueError):
            out.append({"id": path.stem, "unreadable": True})
            continue
        pre = data.get("prereg") or {}
        res = data.get("results") or {}
        out.append(
            {
                "id": str(data.get("id") or path.stem),
                "type": data.get("type"),
                "status": data.get("status"),
                "hypothesis": pre.get("hypothesis"),
                "locked_at": pre.get("locked_at"),
                "outcome": res.get("outcome"),
                "confidence": res.get("confidence"),
            }
        )
    return out


def _shared(shared: Path, ref: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The company's own part of each shared entry and playbook: how much was its, and what happens to it."""
    entries = []
    for d, kind in ENTRY_DIRS.items():
        for path in sorted((shared / d).glob("*.md")) if (shared / d).is_dir() else []:
            try:
                data = read_frontmatter(path)[0]
            except (OSError, ValueError):
                continue  # offboarding stops on an unreadable file before anything is changed
            evidence = [ev for ev in data.get("evidence") or [] if isinstance(ev, dict)]
            mine = sum(1 for ev in evidence if ev.get("client_ref") == ref)
            if mine:
                entries.append(
                    {
                        "title": data.get("title") or data.get("id"),
                        "kind": kind,
                        "pieces": mine,
                        "only_yours": mine == len(evidence),
                    }
                )
    playbooks = []
    for path in sorted((shared / "playbooks").rglob("*.y*ml")) if (shared / "playbooks").is_dir() else []:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        refs = (data.get("source") or {}).get("client_refs") or []
        if ref in refs:
            # Removal drops every copy of the code, so [ref, ref] is the company's alone too.
            playbooks.append({"title": data.get("title") or data.get("id"), "only_yours": set(refs) == {ref}})
    return entries, playbooks


def inventory(
    *,
    review: Path,
    client_id: str,
    display_name: str,
    ref: str,
    workspace: Path | None,
    secret_ref: str | None,
    rerun: bool = False,
) -> dict[str, Any]:
    """What the operator holds about the company, read before anything is deleted. On a rerun (the company
    was already offboarded) nothing is listed: the first run removed it, so a fresh list would say "none"."""
    ws = workspace if workspace is not None and workspace.is_dir() and not rerun else None
    entries, playbooks = ([], []) if rerun else _shared(review / "shared", ref)
    return {
        "client_id": client_id,
        "display_name": display_name,
        "rerun": rerun,
        "workspace_on_computer": ws is not None,
        "tests": _tests(ws) if ws else [],
        "workspace_parts": {label: _files(ws / d) for d, label in WORKSPACE_PARTS} if ws else {},
        "shared_entries": entries,
        "shared_playbooks": playbooks,
        "secret_ref": secret_ref,
    }


def _test_line(t: dict[str, Any]) -> str:
    if t.get("unreadable"):
        return f"- `{t['id']}`: the file could not be read, so what it held can't be listed; it goes with the workspace"
    result = (
        f"{t['outcome']} ({t.get('confidence') or 'unknown'} confidence)"
        if t.get("outcome")
        else str(t.get("status") or "not finished")
    )
    kind = f"{t['type']}, " if t.get("type") else ""
    when = f"started {str(t['locked_at'])[:10]}" if t.get("locked_at") else "not started"
    idea = str(t.get("hypothesis") or "no hypothesis written").rstrip(".")
    return f"- `{t['id']}` ({kind}{when}): {idea}. Result: {result}"


def _key_held(secret_ref: str | None) -> str:
    if not secret_ref:
        return "- I held no sending-tool key for you."
    if secret_ref.startswith("keychain:"):
        return "- I kept the sending-tool key you gave me in my computer's keychain."
    return "- I kept the sending-tool key you gave me outside gtm (in a password manager or my shell settings)."


# What happened to the key, in the company's words ("my", not the operator's "your").
KEY_DONE = {
    "removed": "deleted from my keychain",
    "removed-earlier": "deleted from my keychain when offboarding first ran",
    "missing": "it was no longer in my keychain, so there was nothing to delete",
    "left": "not deleted yet: a copy I saved by hand is still there, and I am deleting it",
    "manual": "not confirmed deleted yet: I kept it outside gtm and am deleting it there",
    "confirmed": "deleted from where I kept it",
    "not-applicable": "I held none",
}


def _done(r: dict[str, Any], left: list[str]) -> list[str]:
    """What offboarding did, built only from what the receipt recorded, so nothing is claimed that didn't happen."""
    lines = []
    if r["identity_findings_in_shared_brain"]:
        lines.append(
            "- My shared brain: your results were withdrawn, but your company's name or a domain still appears "
            "in it. I am removing it."
        )
    else:
        lines.append(
            "- My shared brain: your results were withdrawn from every lesson and playbook, and a check found your "
            "company's name and domains nowhere in it."
        )
    lines.append(
        "- My local copy of your workspace: " + ("deleted." if r.get("workspace_deleted") else "already gone.")
    )
    lines.append(f"- Your sending-tool key: {KEY_DONE.get(r['sending_key'], r['sending_key'])}.")
    sessions = int(r.get("claude_sessions_removed") or 0)
    lines.append(
        "- The history of my AI assistant's sessions in your workspace: "
        + (f"{sessions} session(s) deleted." if sessions else "none was found.")
    )
    if left:
        lines.append("- Some of that history may still be on my computer. I am checking it and deleting it by hand.")
    if r.get("review_session_removed") or r.get("review_branches_deleted"):
        lines.append("- A weekly review I had prepared while you were in: deleted.")
    return lines


def render(inv: dict[str, Any], date: str, receipt: dict[str, Any] | None = None, left: list[str] | None = None,
           complete: bool = False) -> str:
    """The breakdown, written to the company. Without a receipt it says offboarding hasn't finished."""
    name = inv["display_name"]
    lines = [f"# Your data: what I held for {name}, and what happened to it", ""]
    if inv.get("rerun"):
        lines += [
            f"Date: {date}. This is an updated copy. Offboarding first ran earlier and already removed what I "
            "held, so it is listed in the first copy I sent you; this one records the re-check.",
            "",
        ]
    else:
        lines += [f"List made on {date}, before anything was deleted.", ""]
    if receipt is None:
        lines += [
            "**Offboarding has started but not finished.** If you are reading this copy, it stopped part way; "
            "I will send you a finished one.",
            "",
        ]
    if not inv.get("rerun"):
        lines += ["## Tests run for you", ""]
        if not inv["workspace_on_computer"]:
            lines.append("- My local copy of your workspace was already gone, so there is nothing to list here.")
        else:
            lines += [_test_line(t) for t in inv["tests"]] or ["- None."]
            lines += ["", "## Other files in my copy of your workspace (they go with it)", ""]
            lines += [f"- {label}: {n}" for label, n in inv["workspace_parts"].items() if n] or ["- None."]
        lines += [
            "",
            "## Your part of my shared brain",
            "",
            "My shared brain holds general lessons I learn across the companies I work with. Your results were "
            "filed there under a random code, never your name.",
            "",
        ]
        for e in inv["shared_entries"]:
            fate = "deleted, since only your results backed it" if e["only_yours"] else (
                "your results removed; the general lesson stays, backed only by other companies' results"
            )
            lines.append(f"- {e['kind'].capitalize()} \"{e['title']}\": {e['pieces']} of your results; {fate}")
        for p in inv["shared_playbooks"]:
            fate = "deleted" if p["only_yours"] else "your campaigns removed from its sources"
            lines.append(f"- Playbook \"{p['title']}\": {fate}")
        if not inv["shared_entries"] and not inv["shared_playbooks"]:
            lines.append("- None: nothing from your company was in it.")
        lines += ["", "## Your sending-tool key", "", _key_held(inv.get("secret_ref"))]
        lines += [
            "",
            "There is no contact-level data in any of this: no names, email addresses, phone numbers or reply text.",
        ]
    if receipt is not None:
        lines += ["", "## What offboarding did", "", *_done(receipt, left or [])]
        lines += [
            "",
            "What I keep: your company's name and domains on my private blocklist, so they can never be written "
            "into my shared brain, and a record that you were offboarded. My shared brain is kept in git, so its "
            "past versions still hold your results as they were, under the random code, never your name.",
            "",
            "**Offboarding is complete.**"
            if complete
            else "**Offboarding is not complete yet**: I still have a step to do, and will send an updated copy.",
        ]
    lines += ["", "Your own repository on your GitHub is yours and was not touched.", ""]
    return "\n".join(lines)


def write(path: Path, inv: dict[str, Any], date: str, receipt: dict[str, Any] | None = None,
          left: list[str] | None = None, complete: bool = False) -> None:
    write_text(path, render(inv, date, receipt, left, complete), mode=0o600)  # the company's data: owner only
