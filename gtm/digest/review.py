"""`gtm review`: the weekly review session on the operator's computer (D16).

`prepare()` builds a fresh review workspace that holds only what the review may read:
- `registry/clients.json` (the identity blocklist for the shared brain),
- `shared/`: a clone of the operator's shared brain on the branch `friday-review/<date>`,
- `clients/gtm-client-<id>/`: read-only copies of the committed files of each company that is
  `active` and opted in to sharing. Opted-out companies are not copied at all.
- `report.json` from `friday_prep.py`.

Claude Code then runs there in review mode. `collect()` commits the session's work on the branch,
validates it and fetches the branch into the operator's shared brain; nothing reaches the shared
brain's main line until `accept()`, and nothing is released until `gtm release`.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from gtm.core.util import NOW_HELP, TEMP_GLOB, override_clock, read_json, utcnow, write_json, write_text
from gtm.digest import friday_prep
from gtm.safety import anonymize
from gtm.safety.validation import validate_repo
from gtm.setup.bootstrap import NO_TEMP, BootstrapError, git, is_repo

BRANCH_PREFIX = "friday-review/"


class ReviewError(ValueError):
    pass


def branch_for(today: date) -> str:
    return f"{BRANCH_PREFIX}{today.isoformat()}"


def _writable(path: Path) -> None:
    for p in [path, *path.rglob("*")]:
        if not p.is_symlink():
            p.chmod(p.stat().st_mode | stat.S_IWUSR)


def _read_only(path: Path) -> None:
    for p in [*path.rglob("*"), path]:
        if not p.is_symlink():
            p.chmod(p.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def remove_session(dest: Path) -> None:
    if dest.exists():
        _writable(dest)
        shutil.rmtree(dest)


def _copy_company(src: Path, dest: Path) -> None:
    """The company's committed files (a clone without history), or the folder minus its brain copy."""
    if is_repo(src):
        git(dest.parent, "clone", "-q", "--no-hardlinks", "--depth", "1", src.resolve().as_uri(), dest.name)
        shutil.rmtree(dest / ".git")
    else:
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".git", "shared", ".gtm", TEMP_GLOB))
    _read_only(dest)


def prepare(
    review: Path, dest: Path, today: date, *, clients: Path | None = None, fresh: bool = False
) -> dict[str, Any]:
    shared = review / "shared"
    if not is_repo(shared):
        raise ReviewError(f"{shared} is not a git repository; run gtm setup")
    if git(shared, "status", "--porcelain"):
        raise ReviewError(f"{shared} has uncommitted changes; commit or discard them first")
    if not fresh:
        if (dest / "shared").exists():
            raise ReviewError(
                f"an unfinished review is in {dest}; continue it with gtm review --resume "
                "(or start over with gtm review --fresh, which throws it away)"
            )
        waiting = [b.strip().lstrip("* ") for b in git(shared, "branch", "--list", f"{BRANCH_PREFIX}*").splitlines()]
        if waiting:
            raise ReviewError(
                f"the review on {waiting[-1]} hasn't been accepted yet; accept it with gtm review --accept "
                "(or start over with gtm review --fresh)"
            )
    registry_path = review / "registry" / "clients.json"
    if not registry_path.is_file():
        raise ReviewError(f"no registry at {registry_path}")
    registry = read_json(registry_path)
    remove_session(dest)
    (dest / "registry").mkdir(parents=True)
    (dest / "clients").mkdir()
    write_json(dest / "registry" / "clients.json", registry)
    git(dest, "clone", "-q", shared.resolve().as_uri(), "shared")
    git(dest / "shared", "checkout", "-q", "-b", branch_for(today))
    copied = []
    for entry in registry.get("clients", []):
        if entry.get("status") != "active" or not entry.get("share_lessons"):
            continue
        src = friday_prep.workspace_dir(review, str(entry["id"]), clients)
        if src is None:
            raise ReviewError(f"'{entry['id']}' shares lessons but has no workspace on this computer")
        _copy_company(src, dest / "clients" / f"gtm-client-{entry['id']}")
        copied.append(str(entry["id"]))
    report = friday_prep.build_report(dest, today)
    write_text(dest / "report.json", friday_prep.render_report(report))
    if report["noop"]:
        friday_prep.apply(dest, report, today)
    return {
        "dest": dest.as_posix(),
        "branch": branch_for(today),
        "companies": len(copied),
        "skipped": report["skipped_clients"],
        "noop": report["noop"],
    }


def _left_since(then: Mapping[str, Any], now: Mapping[str, Any]) -> list[str]:
    """Companies the review copied (active and sharing when it was prepared) that are not both now, or that
    were offboarded and onboarded again since (their code changed)."""
    current = {str(e.get("id")): e for e in now.get("clients", [])}
    out = []
    for e in then.get("clients", []):
        if e.get("status") != "active" or not e.get("share_lessons"):
            continue
        cur = current.get(str(e.get("id"))) or {}
        same_code = cur.get("client_ref") == e.get("client_ref")
        if cur.get("status") != "active" or not cur.get("share_lessons") or not same_code:
            out.append(str(e.get("id")))
    return sorted(out)


def collect(review: Path, dest: Path, today: date) -> dict[str, Any]:
    """Commit the session's work, validate it, and bring the branch into the operator's shared brain."""
    work = dest / "shared"
    branch = branch_for(today)
    if not is_repo(work) or git(work, "rev-parse", "--abbrev-ref", "HEAD") != branch:
        raise ReviewError(f"{work} is not on {branch}; run gtm review again")
    from gtm.brain import index as gindex

    gindex.write_index(work)
    if git(work, "status", "--porcelain"):
        git(work, "add", "-A", *NO_TEMP)
        git(work, "commit", "-q", "--no-verify", "-m", f"weekly review {today.isoformat()}")
    registry = read_json(dest / "registry" / "clients.json")
    left = _left_since(registry, read_json(review / "registry" / "clients.json"))
    if left:
        # The review was written while these companies were in: it ends with them. Nothing reaches the brain.
        remove_session(dest)
        raise ReviewError(
            f"{', '.join(left)} left after this review was prepared, so it can't be used; it was deleted and "
            "nothing was brought into your shared brain. Run gtm review --fresh to redo it."
        )
    issues = validate_repo(work, anonymize.denylist_from_registry(registry))
    changes = git(work, "diff", "--stat", "origin/HEAD...HEAD")
    shared = review / "shared"
    git(shared, "fetch", "-q", work.resolve().as_uri(), f"+{branch}:{branch}")
    return {
        "branch": branch,
        "problems": [f"{i.path}: {i.message}" for i in issues],
        "changes": changes,
    }


GENERATED = ("VERSION", "CHANGELOG.md", "index.json")


def _merge(shared: Path, branch: str) -> None:
    """Merge a review branch. Conflicts in generated files (an automated loop release landed meanwhile)
    are settled by keeping the main line's VERSION and CHANGELOG and rebuilding the index; any other
    conflict aborts the merge and leaves the shared brain as it was."""
    try:
        git(shared, "merge", "-q", "--no-commit", "--no-ff", branch)
    except BootstrapError:
        unmerged = set(git(shared, "diff", "--name-only", "--diff-filter=U").splitlines())
        if not unmerged or not unmerged <= set(GENERATED):
            git(shared, "merge", "--abort")
            raise ReviewError(
                f"{branch} conflicts with your shared brain in {', '.join(sorted(unmerged - set(GENERATED)))}; "
                "nothing was merged. Run gtm review --fresh to redo the review on the current brain."
            ) from None
        if keep := sorted(unmerged & {"VERSION", "CHANGELOG.md"}):
            git(shared, "checkout", "-q", "--ours", "--", *keep)
    from gtm.brain import index as gindex

    gindex.write_index(shared)
    git(shared, "add", "-A", *NO_TEMP)
    if git(shared, "diff", "--cached", "--name-only") or (shared / ".git" / "MERGE_HEAD").exists():
        git(shared, "commit", "-q", "--no-verify", "-m", f"accept weekly review {branch.removeprefix(BRANCH_PREFIX)}")


# Files that record an offboarding by the company's anonymous ref, by design; everything else must not hold it.
RECORDS = (":(exclude)CHANGELOG.md", ":(exclude)review-log")


def holds(shared: Path, rev: str | None, ref: str) -> bool:
    """True if ``rev`` (None: the files as they are now) holds ``ref`` anywhere but the offboarding records.
    A privacy check, so any git error other than "no match" stops instead of reading as clean."""
    where = [rev] if rev else []
    proc = subprocess.run(
        ["git", "grep", "-q", "-F", ref, *where, "--", ".", *RECORDS], cwd=shared, capture_output=True, text=True
    )
    if proc.returncode > 1:
        raise ReviewError(f"could not search {rev or 'the files'} for {ref} in {shared}: {proc.stderr.strip()}")
    return proc.returncode == 0


def pending_branches(shared: Path) -> list[str]:
    """Every unaccepted weekly-review branch in the shared brain."""
    if not is_repo(shared):
        return []
    out = git(shared, "for-each-ref", "--format=%(refname:short)", f"refs/heads/{BRANCH_PREFIX}")
    return sorted(out.splitlines())


def departed_refs(registry: Mapping[str, Any]) -> list[str]:
    """Every anonymous code a company that left ever had: the current one of each inactive company, and the
    earlier ones of a company onboarded again (it starts clean under a new code). None may be in the brain."""
    refs = set()
    for e in registry.get("clients", []):
        if e.get("status") == "inactive" and e.get("client_ref"):
            refs.add(str(e["client_ref"]))
        refs.update(str(r) for r in e.get("former_refs") or [])
    return sorted(refs)


def departed_in(shared: Path, rev: str | None, registry: Mapping[str, Any]) -> list[str]:
    """The departed companies' codes found in ``rev`` (None: the files now), anywhere but the offboarding records."""
    return [ref for ref in departed_refs(registry) if holds(shared, rev, ref)]


def accept(review: Path, today: date | None = None) -> dict[str, Any]:
    """Merge a reviewed branch into the shared brain's current branch (fast-forward when possible)."""
    shared = review / "shared"
    branches = sorted(
        b.strip().lstrip("* ") for b in git(shared, "branch", "--list", f"{BRANCH_PREFIX}*").splitlines() if b.strip()
    )
    branch = branch_for(today) if today else (branches[-1] if branches else "")
    if branch not in branches:
        raise ReviewError("no weekly-review branch to accept; run gtm review first")
    if git(shared, "status", "--porcelain"):
        raise ReviewError(f"{shared} has uncommitted changes; commit or discard them first")
    current = git(shared, "rev-parse", "--abbrev-ref", "HEAD")
    if current.startswith(BRANCH_PREFIX):
        raise ReviewError(f"{shared} is on {current}; switch back to your main branch first")
    registry = read_json(review / "registry" / "clients.json")
    if stale := departed_in(shared, "HEAD", registry):
        # Only an offboarding that stopped part way (or one from before offboarding became final) leaves this.
        raise ReviewError(
            f"your shared brain still holds evidence from a company that has left ({', '.join(stale)}); run "
            "gtm offboard <company-id> again for that company to withdraw it, then accept. Nothing was merged."
        )
    _merge(shared, branch)
    # Checked on the merged result, so no route (a stale branch, a late collect, a hand edit) can bring it back.
    back = departed_in(shared, "HEAD", registry)
    if back:
        git(shared, "reset", "-q", "--hard", "ORIG_HEAD")
        git(shared, "branch", "-q", "-D", branch)  # it can never be accepted, and it holds a departed company's data
        raise ReviewError(
            f"{branch} would put back evidence from a company that has left ({', '.join(back)}); nothing was "
            "merged and the branch was deleted. Run gtm review --fresh to redo the review."
        )
    issues = validate_repo(shared, anonymize.denylist_from_registry(registry))
    if issues:
        git(shared, "reset", "-q", "--hard", "ORIG_HEAD")
        raise ReviewError(
            "the review does not validate; fix it on the branch first:\n"
            + "\n".join(f"  {i.path}: {i.message}" for i in issues)
        )
    git(shared, "branch", "-q", "-D", branch)
    return {"merged": branch, "into": current}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="review_session.py", description="Prepare, collect or accept a weekly review.")
    ap.add_argument("action", choices=("prepare", "collect", "accept", "clean"))
    ap.add_argument("--review", type=Path, required=True, help="your gtm-review home")
    ap.add_argument("--dest", type=Path, help="the review workspace to build or collect")
    ap.add_argument("--clients", type=Path, help="where company workspaces live, if not under the home")
    ap.add_argument("--fresh", action="store_true", help="prepare: throw away an unfinished review and start over")
    ap.add_argument("--date", help="the review's date (prepare prints it; accept defaults to the latest branch)")
    ap.add_argument("--now", help=NOW_HELP)
    args = ap.parse_args(argv)
    from gtm.brain.loop import local_today

    today = local_today(args.review, override_clock(args.now) or utcnow())
    try:
        if args.action in {"prepare", "collect", "clean"} and args.dest is None:
            raise ReviewError("--dest is required")
        if args.action == "prepare":
            out = prepare(args.review, args.dest, today, clients=args.clients, fresh=args.fresh)
        elif args.action == "collect":
            out = collect(args.review, args.dest, date.fromisoformat(args.date) if args.date else today)
        elif args.action == "clean":
            remove_session(args.dest)
            out = {"removed": args.dest.as_posix()}
        else:
            out = accept(args.review, date.fromisoformat(args.date) if args.date else None)
    except (ReviewError, friday_prep.PrepError, BootstrapError, OSError, ValueError) as exc:
        print(f"review: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0 if not out.get("problems") else 3


if __name__ == "__main__":  # pragma: no cover
    os.umask(0o077)
    sys.exit(main())
