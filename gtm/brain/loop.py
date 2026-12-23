"""The two automated jobs (owner decision, 2026-11-25): the learning loop and the Friday digest.

Both are deterministic (no model, no network, no sending tool) and run on the operator's computer,
by hand (`gtm loop`) or every Friday (`gtm schedule`). Every run is one git commit per repository it
changes, tagged with a `Gtm-Run: <run id>` trailer, so `gtm undo` can revert exactly that run.

- **Learning loop** (shared brain): recompute efficacy, deprecate lessons that hurt or that
  high-confidence evidence contradicts, refresh the review date of lessons that are still supported,
  and release a patch so company workspaces get it with `gtm sync`. It reads only companies that opted
  in to sharing, and it never adds a lesson or evidence: that waits for the operator's `gtm review`.
- **Friday digest** (each active company's own workspace): where the company's experiments stand,
  written to `digests/<date>.md` in that company's repository. It never shows results of running
  experiments (that would invite peeking) and nothing of it is written to the operator's personal
  files, so offboarding leaves nothing behind.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from gtm.brain import release
from gtm.core.config import load_config
from gtm.core.util import NOW_HELP, fmt_ts, override_clock, read_frontmatter, read_json, utcnow, write_text
from gtm.digest import friday_prep
from gtm.experiments import prereg, promotion, provenance
from gtm.setup.bootstrap import BootstrapError, git, is_repo

RUN_TRAILER = "Gtm-Run"
UNDO_TRAILER = "Gtm-Undo"
DIGEST_DIR = "digests"


class LoopError(ValueError):
    pass


def run_id_for(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%SZ")


def _trailers(run_id: str) -> str:
    return f"\n\n{RUN_TRAILER}: {run_id}\n"


@dataclass
class RunResult:
    run_id: str
    shared: dict[str, Any] = field(default_factory=dict)
    digests: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Learning loop
# --------------------------------------------------------------------------- #


def _review_open(review: Path, session: Path | None) -> str | None:
    """Why the loop must leave the shared brain alone while a weekly review is under way, if it must."""
    shared = review / "shared"
    if session is not None and (session / "shared").exists():
        return "a weekly review is open (gtm review); finish or clean it first"
    if git(shared, "branch", "--list", "friday-review/*"):
        return "a weekly review branch is waiting for gtm review --accept"
    return None


def _validate(shared: Path, review: Path) -> list[str]:
    from gtm.safety import anonymize
    from gtm.safety.validation import validate_repo

    registry = review / "registry" / "clients.json"
    denylist = anonymize.denylist_from_registry(read_json(registry)) if registry.is_file() else []
    return [f"{i.path}: {i.message}" for i in validate_repo(shared, denylist)]


def _discard(repo: Path) -> None:
    """Throw away this run's uncommitted edits (the tree was clean when the run started)."""
    git(repo, "checkout", "-q", "--", ".")
    git(repo, "clean", "-q", "-fd")


def learning_loop(
    review: Path, today: date, run_id: str, *, clients: Path | None = None, session: Path | None = None
) -> dict[str, Any]:
    shared = review / "shared"
    if not is_repo(shared):
        raise LoopError(f"{shared} is not a git repository")
    if git(shared, "status", "--porcelain"):
        raise LoopError("the shared brain has uncommitted changes; the loop leaves it alone until they are committed")
    branch = git(shared, "rev-parse", "--abbrev-ref", "HEAD")
    if branch.startswith("friday-review/"):
        raise LoopError(f"the shared brain is on {branch}; switch back to your main branch")
    if why := _review_open(review, session):
        raise LoopError(why)
    if waiting := release.unreleased(shared):
        # The loop's patch release must never be the first to publish an entry: that needs gtm release.
        raise LoopError(f"{len(waiting)} accepted entries are waiting for gtm release; release them first")
    report = friday_prep.build_report(review, today, clients=clients)
    done = friday_prep.apply(review, report, today, mode="loop")
    out: dict[str, Any] = {
        "deprecated": done.deprecated,
        "held": done.held,
        "released": done.released,
        "efficacy_updated": done.efficacy_updated,
        "refreshed": done.refreshed,
        "contributing": len(report["contributing_clients"]),
        "pending_review": sum(1 for g in report["groups"] if g["new_evidence"] and g["verdict"] != "reject"),
        "version": None,
    }
    if not done.changed:
        return out
    log = shared / "review-log" / f"loop-{today.isoformat()}-{run_id[-7:-1].lower()}.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"# Learning loop ({today.isoformat()}, run {run_id})", ""]
    lines += [f"- Deprecated `{lid}`: {_reason(report, lid)}" for lid in done.deprecated]
    lines += [f"- Held as candidate, results point both ways: `{lid}`" for lid in done.held]
    lines += [f"- Hold ran out with one company against, back to its old status: `{lid}`" for lid in done.released]
    lines += [f"- Hold kept (two companies against) or back on its clock: `{lid}`" for lid in done.hold_updated]
    lines += [f"- Efficacy updated: `{lid}`" for lid in done.efficacy_updated]
    lines += [f"- Still supported, review date moved: `{lid}`" for lid in done.refreshed]
    lines += ["", f"Companies read: {out['contributing']} (as client_ref only). New evidence waiting for "
              f"`gtm review`: {out['pending_review']} group(s)."]  # fmt: skip
    write_text(log, "\n".join(lines) + "\n")
    from gtm.brain import index as gindex

    gindex.write_index(shared)
    if problems := _validate(shared, review):
        _discard(shared)
        raise LoopError("the loop's changes do not validate, so nothing was released:\n  " + "\n  ".join(problems))
    notes = [f"Learning loop {today.isoformat()}: {len(done.deprecated)} deprecated, "
             f"{len(done.held)} held as contested, {len(done.efficacy_updated)} efficacy updates, "
             f"{len(done.refreshed)} review dates moved."]  # fmt: skip
    out["version"] = release.release(
        shared,
        "patch",
        notes,
        today,
        commit_message=f"learning loop {today.isoformat()}" + _trailers(run_id),
        mark=False,
    )
    return out


def _reason(report: Mapping[str, Any], lesson_id: str) -> str:
    return next((d["reason"] for d in report.get("deprecations", []) if d["lesson_id"] == lesson_id), "")


# --------------------------------------------------------------------------- #
# Friday digest
# --------------------------------------------------------------------------- #


def _decisions(root: Path) -> list[dict[str, Any]]:
    out = []
    for path in sorted((root / "decisions").glob("*.md")) if (root / "decisions").is_dir() else []:
        try:
            out.append(read_frontmatter(path)[0])
        except (OSError, ValueError):
            continue
    return out


def _last_digest(root: Path, before: date | None = None) -> str | None:
    """The date of the latest earlier digest (today's own, when rewritten, doesn't count)."""
    folder = root / DIGEST_DIR
    names = (
        sorted(
            p.stem
            for p in folder.glob("*.md")
            if re.match(r"^\d{4}-\d{2}-\d{2}\Z", p.stem) and (before is None or p.stem < before.isoformat())
        )
        if folder.is_dir()
        else []
    )
    return names[-1] if names else None


def _shared_status(review: Path) -> dict[str, str]:
    """Lesson id -> status in the operator's latest shared brain."""
    out = {}
    for e in friday_prep.load_shared_entries(review / "shared"):
        out[str(e.data.get("id"))] = str(e.data.get("status"))
    return out


def _pct(x: Any) -> str:
    return f"{float(x) * 100:+.0f}%" if isinstance(x, (int, float)) else "n/a"


def digest_text(root: Path, review: Path, now: datetime, today: date | None = None) -> tuple[str, list[str]]:
    """(digest markdown, actions for the operator)."""
    client = read_json(root / "client.json")
    config = load_config(root)
    decisions = _decisions(root)
    snaps = provenance.load_snapshots(root)
    today = today or now.date()
    since = _last_digest(root, before=today)
    latest = _shared_status(review)
    actions: list[str] = []
    lines = [f"# Friday digest: {client.get('display_name', client.get('id'))} ({today.isoformat()})", ""]
    lines.append("Where this company's experiments stand. Results of running experiments are never shown here.")
    lines.append("")

    running = [d for d in decisions if d.get("status") == "running"]
    lines.append(f"## Running ({len(running)})")
    lines.append("")
    for d in running:
        pre = d.get("prereg") or {}
        ran = prereg.days_running(d, now)
        min_days = float(pre.get("min_days", config["thresholds"]["min_days"]))
        line = f"- `{d.get('id')}`: day {int(ran)} of at least {min_days:g}"
        if d.get("type") in friday_prep.EXPERIMENTS:
            need = int(pre.get("min_delivered_per_arm", config["thresholds"]["min_delivered_per_arm"]))
            unit = friday_prep.sample_unit(d)
            try:
                counts, _ = provenance.resolve_arm_map(d, snaps)
                low = min(int(c.get(unit, 0)) for c in counts.values()) if counts else 0
            except provenance.ProvenanceError:
                low = 0
            line += f"; smallest arm {low} of {need} {unit} (as of the last pull)"
            if ran >= min_days and low >= need:
                line += ". **Ready**: pull final numbers and conclude it"
                actions.append(f"Conclude `{d.get('id')}`: its planned run and sample size are reached.")
            elif ran >= min_days:
                line += ". Planned days are done; pull fresh numbers to see if the sample size is reached"
                actions.append(f"Pull numbers for `{d.get('id')}`.")
        lines.append(line)
    if not running:
        lines.append("- none")
    lines.append("")

    planned = [d for d in decisions if d.get("status") == "planned"]
    lines.append(f"## Planned, not launched ({len(planned)})")
    lines.append("")
    lines += [f"- `{d.get('id')}`: {(d.get('prereg') or {}).get('hypothesis', '')}" for d in planned] or ["- none"]
    lines.append("")

    concluded = [
        d
        for d in decisions
        if d.get("status") == "concluded" and (since is None or str(d.get("ended") or "")[:10] >= since)
    ]
    lines.append(f"## Concluded {'since ' + since if since else 'so far'} ({len(concluded)})")
    lines.append("")
    for d in concluded:
        r = d.get("results") or {}
        lift = r.get("lift") or {}
        if d.get("type") in friday_prep.EXPERIMENTS:
            ci = lift.get("ci95_relative") or [None, None]
            lines.append(
                f"- `{d.get('id')}`: **{r.get('outcome', 'n/a')}**, lift {_pct(lift.get('relative'))} "
                f"(95% interval {_pct(ci[0])} to {_pct(ci[1])}), confidence {r.get('confidence', 'n/a')}"
            )
        else:
            lines.append(f"- `{d.get('id')}`: concluded ({d.get('type')})")
    if not concluded:
        lines.append("- none")
    lines.append("")

    open_tests = [d for d in decisions if d.get("status") in {"planned", "running"}]
    brain_found = (review / "shared" / "lessons").is_dir()
    applied = sorted({str(x) for d in open_tests for x in (d.get("prereg") or {}).get("lessons_applied") or []})
    lines.append("## Lessons in use")
    lines.append("")
    for lid in applied:
        status = latest.get(lid, "not in your shared brain")
        mark = ""
        if status in {"deprecated", "superseded"}:
            mark = " **(retired: don't apply it to new experiments)**"
        # A missing brain says nothing about any lesson, so it raises no warnings. (Not "no entries": a brain whose
        # last lesson was withdrawn is empty, and that is exactly when to warn.)
        concern = promotion.lesson_concern(latest.get(lid)) if brain_found else None
        for d in open_tests if concern else []:
            if lid in [str(x) for x in (d.get("prereg") or {}).get("lessons_applied") or []]:
                kind = "Live" if d.get("status") == "running" else "Planned"
                actions.append(
                    f"{kind} test `{d.get('id')}` relies on lesson `{lid}`, which {concern}. Its numbers still count,"
                    " but the reason it was planned is weaker: decide whether it should keep going, and plan new"
                    " experiments without the lesson."
                )
        lines.append(f"- `{lid}`: {status}{mark}")
    if not applied:
        lines.append("- none")
    lines.append("")

    used = (
        (root / "SHARED_VERSION").read_text(encoding="utf-8").strip() if (root / "SHARED_VERSION").is_file() else None
    )
    latest_version = release.current_version(review / "shared")
    lines.append("## Shared brain")
    lines.append("")
    if used and used.lstrip("v") != latest_version:
        lines.append(f"- This workspace uses v{used.lstrip('v')}; the latest release is v{latest_version}.")
        actions.append(f"Run `gtm sync {client.get('id')}` to get shared brain v{latest_version}.")
    else:
        lines.append(f"- Up to date (v{latest_version}).")
    lines.append("")
    lines.append("## Needs you")
    lines.append("")
    lines += [f"- {a}" for a in actions] or ["- nothing this week"]
    return "\n".join(lines) + "\n", actions


def write_digest(root: Path, review: Path, now: datetime, run_id: str, today: date | None = None) -> dict[str, Any]:
    today = today or now.date()
    text, actions = digest_text(root, review, now, today)
    path = root / DIGEST_DIR / f"{today.isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, text)
    committed = False
    if is_repo(root):
        rel = path.relative_to(root).as_posix()
        git(root, "add", "--", rel)
        if git(root, "diff", "--cached", "--name-only", "--", rel):
            # Only the digest goes in this commit, whatever else is uncommitted in the workspace.
            git(
                root,
                "commit",
                "-q",
                "--no-verify",
                "-m",
                f"digest {today.isoformat()}" + _trailers(run_id),
                "--",
                rel,
            )
            committed = True
    return {"path": path.as_posix(), "actions": len(actions), "committed": committed}


# --------------------------------------------------------------------------- #
# Run and undo
# --------------------------------------------------------------------------- #


def active_workspaces(review: Path, clients: Path | None = None) -> list[tuple[str, Path | None]]:
    registry = read_json(review / "registry" / "clients.json")
    out = []
    for entry in sorted(registry.get("clients", []), key=lambda e: str(e.get("id"))):
        if entry.get("status") == "active":
            out.append((str(entry["id"]), friday_prep.workspace_dir(review, str(entry["id"]), clients)))
    return out


@contextmanager
def locked(review: Path) -> Iterator[None]:
    """One automated run (or undo) at a time: a scheduled run and a hand-started one never overlap."""
    path = review / ".gtm" / "loop.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LoopError("another gtm loop or gtm undo is running; try again when it finishes") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def local_today(review: Path, now: datetime) -> date:
    """Today in the shared brain's time zone, so file and branch names match the operator's calendar."""
    try:
        zone = ZoneInfo(str(load_config(review / "shared").get("timezone") or "UTC"))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return now.date()
    return now.astimezone(zone).date() if now.tzinfo else now.date()


def run(
    review: Path,
    now: datetime,
    *,
    clients: Path | None = None,
    loop: bool = True,
    digest: bool = True,
    session: Path | None = None,
) -> RunResult:
    with locked(review):
        return _run(review, now, clients=clients, loop=loop, digest=digest, session=session)


def _run(
    review: Path, now: datetime, *, clients: Path | None, loop: bool, digest: bool, session: Path | None
) -> RunResult:
    result = RunResult(run_id_for(now))
    today = local_today(review, now)
    if loop:
        try:
            result.shared = learning_loop(review, today, result.run_id, clients=clients, session=session)
        except (LoopError, friday_prep.PrepError, BootstrapError) as exc:
            result.skipped.append(f"learning loop: {exc}")
    if digest:
        for cid, root in active_workspaces(review, clients):
            if root is None:
                result.skipped.append(f"digest for {cid}: no workspace on this computer")
                continue
            try:
                result.digests.append({"client_id": cid, **write_digest(root, review, now, result.run_id, today)})
            except (OSError, ValueError, BootstrapError, release.ReleaseError) as exc:
                result.skipped.append(f"digest for {cid}: {exc}")
    return result


def _repos(review: Path, clients: Path | None) -> list[Path]:
    out = [review / "shared"]
    out += [root for _, root in active_workspaces(review, clients) if root is not None and is_repo(root)]
    return out


def _run_commits(repo: Path) -> list[tuple[str, str]]:
    """(run id, commit) for each run commit in the repo's history, newest first, minus undone runs."""
    if not is_repo(repo):
        return []
    try:
        log = git(repo, "log", "--format=%H%x00%B%x01")
    except BootstrapError:
        return []  # no commits yet
    runs: list[tuple[str, str]] = []
    undone: set[str] = set()
    for chunk in log.split("\x01"):
        if "\x00" not in chunk:
            continue
        sha, body = chunk.strip().split("\x00", 1)
        if m := re.search(rf"^{UNDO_TRAILER}: (\S+)$", body, re.M):
            undone.add(m.group(1))
        elif m := re.search(rf"^{RUN_TRAILER}: (\S+)$", body, re.M):
            runs.append((m.group(1), sha))
    return [(rid, sha) for rid, sha in runs if rid not in undone]


GENERATED = ("VERSION", "CHANGELOG.md", "index.json")


def _refuse_departed(shared: Path, review: Path, target: str) -> None:
    """An undo must not put back anything filed under a company that has left (a hold naming its tests, say)."""
    from gtm.digest.review import departed_in

    back = departed_in(shared, None, read_json(review / "registry" / "clients.json"))
    if back:
        git(shared, "reset", "-q", "--hard", "HEAD")
        raise LoopError(
            f"run {target} can't be undone: it would put back evidence from a company that has left "
            f"({', '.join(back)}). Nothing was changed."
        )


def _revert(repo: Path, sha: str, target: str) -> None:
    """`git revert --no-commit`, settling conflicts in generated files; anything else is undone and raised."""
    try:
        git(repo, "revert", "--no-commit", sha)
    except BootstrapError:
        unmerged = set(git(repo, "diff", "--name-only", "--diff-filter=U").splitlines())
        if not unmerged or not unmerged <= set(GENERATED):
            git(repo, "revert", "--abort")
            raise LoopError(
                f"run {target} can't be undone automatically in {repo.name}: later changes touch the same "
                f"files ({', '.join(sorted(unmerged - set(GENERATED))) or 'unknown'}). Nothing was changed there."
            ) from None
        # VERSION, CHANGELOG and the index are rewritten by the undo's own release; keep the current ones.
        git(repo, "checkout", "-q", "HEAD", "--", *sorted(unmerged))


def undo(review: Path, today: date, *, run_id: str | None = None, clients: Path | None = None) -> dict[str, Any]:
    """Revert every commit of one run (default: the latest not yet undone) with a new commit per repo."""
    repos = _repos(review, clients)
    found = {repo: _run_commits(repo) for repo in repos}
    ids = sorted({rid for commits in found.values() for rid, _ in commits})
    if not ids:
        raise LoopError("no automated run to undo")
    target = run_id or ids[-1]
    if target not in ids:
        raise LoopError(f"run {target} not found (or already undone)")
    touched = [repo for repo, commits in found.items() if any(rid == target for rid, _ in commits)]
    # Check every repository first, untracked files included, so the undo never stops half way on a
    # dirty one and never sweeps the operator's own files into its commit.
    dirty = [repo.name for repo in touched if git(repo, "status", "--porcelain")]
    if dirty:
        raise LoopError(f"uncommitted changes in {', '.join(dirty)}; commit or discard them first (nothing was undone)")
    reverted = []
    for repo in touched:
        for rid, sha in found[repo]:
            if rid == target:
                _revert(repo, sha, target)
        if repo == review / "shared":
            _refuse_departed(repo, review, target)
        message = f"undo automated run {target}\n\n{UNDO_TRAILER}: {target}\n"
        if repo == review / "shared":
            from gtm.brain import index as gindex

            gindex.write_index(repo)
            version = release.release(
                repo, "patch", [f"Undid learning-loop run {target}."], today, commit_message=message, mark=False
            )
            reverted.append({"repo": repo.as_posix(), "version": version})
        else:
            git(repo, "commit", "-q", "--no-verify", "-m", message)
            reverted.append({"repo": repo.as_posix()})
    return {"run_id": target, "reverted": reverted}


def _without_names(text: str, review: Path | None) -> str:
    """Replace each registered company's id, workspace name and display name with its client_ref."""
    if review is None or not (review / "registry" / "clients.json").is_file():
        return text
    entries = read_json(review / "registry" / "clients.json").get("clients", [])
    pairs = []
    for e in entries:
        ref = friday_prep._ref(e)
        pairs += [(f"gtm-client-{e['id']}", ref), (str(e["id"]), ref), (str(e.get("display_name") or ""), ref)]
    for term, ref in sorted(pairs, key=lambda p: -len(p[0])):
        if term:
            text = text.replace(term, ref)
    return text


def summary(result: RunResult, review: Path | None = None) -> str:
    """One line per repository. Companies appear as client_ref, so the log keeps no company names."""
    lines = [f"gtm loop run {result.run_id} at {fmt_ts(utcnow())}"]
    if result.shared:
        s = result.shared
        lines.append(
            f"  shared brain: {len(s['deprecated'])} deprecated, {len(s.get('held', []))} held as contested, "
            f"{len(s['efficacy_updated'])} efficacy updates, "
            f"{len(s['refreshed'])} review dates moved"
            + (f", released v{s['version']}" if s.get("version") else ", no change")
            + (f"; {s['pending_review']} group(s) waiting for gtm review" if s.get("pending_review") else "")
        )
    lines.append(f"  digests: {sum(1 for d in result.digests if d['committed'])} written")
    for d in result.digests:
        need = f"{d['actions']} thing(s) need you" if d["actions"] else "nothing needs you"
        lines.append(f"    {d['client_id']}: {need} ({DIGEST_DIR}/{Path(d['path']).name})")
    lines += [f"  skipped: {why}" for why in result.skipped]
    if any(d["committed"] for d in result.digests) or result.shared.get("version"):
        lines.append(f"  to take this run back: gtm undo {result.run_id}")
    return _without_names("\n".join(lines), review)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="learning_loop.py", description="Run or undo the automated weekly jobs.")
    ap.add_argument("action", choices=("run", "undo", "digest"))
    ap.add_argument("--review", type=Path, required=True, help="your gtm-review home")
    ap.add_argument("--clients", type=Path, help="where company workspaces live, if not under the home")
    ap.add_argument("--run-id", help="undo this run instead of the latest")
    ap.add_argument("--review-session", type=Path, help="the weekly review workspace (the loop waits while it exists)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the summary")
    ap.add_argument("--now", help=NOW_HELP)
    args = ap.parse_args(argv)
    now = override_clock(args.now) or utcnow()
    try:
        if args.action == "undo":
            with locked(args.review):
                out = undo(args.review, local_today(args.review, now), run_id=args.run_id, clients=args.clients)
            print(json.dumps(out, indent=2))
            return 0
        result = run(args.review, now, clients=args.clients, loop=args.action == "run", session=args.review_session)
    except (LoopError, BootstrapError, release.ReleaseError, OSError, ValueError) as exc:
        print(f"learning_loop: {_without_names(str(exc), args.review)}", file=sys.stderr)
        return 1
    print(json.dumps(result.__dict__, indent=2) if args.json else summary(result, args.review))
    return 0
