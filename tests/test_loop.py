"""The automated jobs (learning loop, Friday digest, undo) and the weekly review session."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_bootstrap import COMPANIES, SALT, doc
from test_friday_prep import ARMS_AB, HIGH_LOSS, MEDIUM_WIN, experiment, finish

from gtm.brain import loop, release
from gtm.core.util import parse_ts, read_frontmatter, render_frontmatter
from gtm.digest import friday_prep, review
from gtm.experiments import entries
from gtm.setup import bootstrap, registry

NOW = parse_ts("2026-12-04T21:00:00Z")


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for var, value in (
        ("GIT_AUTHOR_NAME", "Test"),
        ("GIT_COMMITTER_NAME", "Test"),
        ("GIT_AUTHOR_EMAIL", "test@noreply.test"),
        ("GIT_COMMITTER_EMAIL", "test@noreply.test"),
    ):
        monkeypatch.setenv(var, value)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    review_dir = bootstrap.create_review(tmp_path / "gtm-review", use_git=True)
    bootstrap.create_shared(review_dir / "shared", use_git=True)
    for cid in COMPANIES:
        bootstrap.create_client(
            review_dir / "clients" / f"gtm-client-{cid}", doc(cid), shared_src=review_dir / "shared", use_git=True
        )
        bootstrap.register(
            review_dir,
            doc(cid),
            repo=f"example-org/gtm-client-{cid}",
            salt=SALT,
            share_lessons=cid != "carewell-clinics",
        )
    return review_dir


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout.strip()


def commit(path: Path, message: str = "work") -> None:
    git(path, "add", "-A")
    if git(path, "status", "--porcelain"):
        git(path, "commit", "-q", "--no-verify", "-m", message)


def seed_active_lesson(home: Path) -> str:
    """Two fintech wins promoted (and written) through a review, then committed and released."""
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    for cid in ("northwind-pay", "ledgerly"):
        commit(home / "clients" / f"gtm-client-{cid}")
    rep = friday_prep.build_report(home, NOW.date())
    friday_prep.apply(home, rep, NOW.date())
    path = home / rep["groups"][0]["entry_path"]
    finish(path)
    commit(home / "shared", "weekly review")
    release.release(home / "shared", "minor", ["weekly review"], NOW.date())  # the operator's gtm release
    return path.stem


# --------------------------------------------------------------------------- #
# Learning loop and undo
# --------------------------------------------------------------------------- #


def test_loop_deprecates_a_contradicted_lesson_releases_and_undo_reverts(home: Path) -> None:
    shared = home / "shared"
    lesson_id = seed_active_lesson(home)
    experiment(home, "ledgerly", HIGH_LOSS, slug="question-again", start=parse_ts("2026-11-20T17:00:00Z"))
    commit(home / "clients" / "gtm-client-ledgerly")
    before = git(shared, "rev-parse", "HEAD")

    result = loop.run(home, NOW, digest=False)
    assert result.skipped == [] and result.shared["deprecated"] == [lesson_id]
    assert result.shared["version"] == "1.1.1" and "v1.1.1" in git(shared, "tag").splitlines()
    assert git(shared, "rev-list", "--count", f"{before}..HEAD") == "1"  # one commit
    assert f"{loop.RUN_TRAILER}: {result.run_id}" in git(shared, "log", "-1", "--format=%B")
    lesson = read_frontmatter(next(shared.glob(f"*/{lesson_id}.md")))[0]
    assert lesson["status"] == "deprecated" and lesson["contradicted_by"]
    logs = list((shared / "review-log").glob("loop-2026-12-04-*.md"))
    assert len(logs) == 1 and lesson_id in logs[0].read_text()
    assert "Northwind" not in logs[0].read_text() and git(shared, "status", "--porcelain") == ""
    assert "1 deprecated" in loop.summary(result) and "released v1.1.1" in loop.summary(result)
    assert f"gtm undo {result.run_id}" in loop.summary(result)

    # Running it again changes nothing.
    again = loop.run(home, parse_ts("2026-12-04T22:00:00Z"), digest=False)
    assert again.shared["version"] is None and git(shared, "describe", "--tags") == "v1.1.1"

    # Undo refuses while the operator has an untracked file there, instead of committing it.
    (shared / "lessons" / "draft.md").write_text("my draft\n")
    with pytest.raises(loop.LoopError, match="uncommitted changes"):
        loop.undo(home, NOW.date())
    (shared / "lessons" / "draft.md").unlink()

    # A later release (VERSION, CHANGELOG and the index change again) doesn't stop the undo.
    release.release(shared, "patch", ["by hand"], NOW.date())
    undone = loop.undo(home, NOW.date())
    assert undone["run_id"] == result.run_id and undone["reverted"][0]["version"] == "1.1.3"
    assert git(shared, "status", "--porcelain") == "" and (shared / "VERSION").read_text().strip() == "1.1.3"
    assert read_frontmatter(next(shared.glob(f"*/{lesson_id}.md")))[0]["status"] == "active"
    assert f"{loop.UNDO_TRAILER}: {result.run_id}" in git(shared, "log", "-1", "--format=%B")
    with pytest.raises(loop.LoopError, match="no automated run"):
        loop.undo(home, NOW.date())


def test_loop_leaves_a_dirty_or_branched_shared_brain_alone(home: Path) -> None:
    shared = home / "shared"
    (shared / "notes.md").write_text("draft\n")
    result = loop.run(home, NOW, digest=False)
    assert result.shared == {} and "uncommitted changes" in result.skipped[0]
    (shared / "notes.md").unlink()
    git(shared, "checkout", "-q", "-b", "friday-review/2026-12-04")
    assert "switch back" in loop.run(home, NOW, digest=False).skipped[0]


def test_loop_never_adds_lessons(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    result = loop.run(home, NOW, digest=False)
    assert result.shared["pending_review"] == 1 and result.shared["version"] is None
    assert list((home / "shared" / "lessons").glob("les-*.md")) == []
    assert "waiting for gtm review" in loop.summary(result)


# --------------------------------------------------------------------------- #
# Friday digest
# --------------------------------------------------------------------------- #


def test_digest_reports_progress_without_results_and_commits_only_itself(home: Path) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    experiment(home, "northwind-pay", MEDIUM_WIN, slug="done-test")
    running = experiment(home, "northwind-pay", MEDIUM_WIN, slug="live-test", conclude=False)
    commit(ws)
    (ws / "context" / "draft.md").write_text("uncommitted work\n")
    result = loop.run(home, NOW, loop=False)
    northwind = next(d for d in result.digests if d["client_id"] == "northwind-pay")
    assert northwind["committed"] and northwind["actions"] >= 1
    text = (ws / "digests" / "2026-12-04.md").read_text()
    assert "# Friday digest: Northwind Pay (2026-12-04)" in text
    assert f"`{running}`: day 24 of at least 7; smallest arm 1150 of 500 delivered" in text
    assert "**Ready**" in text and "**win**, lift +67%" in text
    # The running experiment's result is never shown.
    live_line = next(line for line in text.splitlines() if running in line and "day" in line)
    assert "lift" not in live_line and "win" not in live_line
    assert git(ws, "show", "--name-only", "--format=", "HEAD") == "digests/2026-12-04.md"
    assert git(ws, "status", "--porcelain") == "?? context/draft.md"
    # Every active company gets one, sharing or not.
    assert sorted(d["client_id"] for d in result.digests) == sorted(COMPANIES)
    # Next week: only experiments concluded since this digest are listed.
    later = loop.digest_text(ws, home, parse_ts("2026-12-11T21:00:00Z"))[0]
    assert "## Concluded since 2026-12-04 (0)" in later


def test_digest_flags_retired_lessons_and_a_stale_brain(home: Path) -> None:
    lesson_id = seed_active_lesson(home)
    ws = home / "clients" / "gtm-client-ledgerly"
    experiment(home, "ledgerly", MEDIUM_WIN, slug="uses-lesson", lessons=(lesson_id,), conclude=False)
    data, body = read_frontmatter(next((home / "shared").glob(f"*/{lesson_id}.md")))
    data["status"] = "deprecated"
    data["deprecation_reason"] = "test"
    next((home / "shared").glob(f"*/{lesson_id}.md")).write_text(render_frontmatter(data, body))
    from gtm.brain import release

    release.release(home / "shared", "minor", ["test"], NOW.date())
    text, actions = loop.digest_text(ws, home, NOW)
    assert f"`{lesson_id}`: deprecated **(retired" in text
    assert any("gtm sync ledgerly" in a for a in actions)
    # Needs you names the live test that relies on it (stress trial 2, problem 11); the old bare line is gone.
    assert any(a.startswith("Live test `") and f"relies on lesson `{lesson_id}`, which is deprecated" in a
               for a in actions)  # fmt: skip
    assert not any("is deprecated; plan new experiments" in a for a in actions)


@pytest.mark.parametrize("change", ["candidate", "superseded", "withdrawn", "active"])
def test_digest_warns_when_a_lesson_a_live_test_relies_on_is_demoted_or_withdrawn(home: Path, change: str) -> None:
    lesson_id = seed_active_lesson(home)
    ws = home / "clients" / "gtm-client-ledgerly"
    used = experiment(home, "ledgerly", MEDIUM_WIN, slug="uses-lesson", lessons=(lesson_id,), conclude=False)
    entries.plan(  # a planned test that doesn't use it
        entries.ClientRepo(ws),
        daily_sends=10, planned_per_arm=1000,
        slug="no-lesson",
        hypothesis="Short subjects lift positive replies for busy buyers.",
        arms=ARMS_AB,
        pattern_keys=["subject_line.question"],
        now=NOW,
    )
    path = next((home / "shared").glob(f"*/{lesson_id}.md"))
    if change == "withdrawn":
        path.unlink()  # its companies offboarded
    elif change != "active":
        data, body = read_frontmatter(path)
        data["status"] = change
        path.write_text(render_frontmatter(data, body))
    actions = loop.digest_text(ws, home, NOW)[1]
    flagged = [a for a in actions if "relies on lesson" in a]
    if change == "active":
        assert flagged == []  # a sound lesson raises nothing
        return
    concern = {"candidate": "is only a candidate now", "superseded": "is superseded", "withdrawn": "is not in the shared brain (withdrawn"}[change]
    assert len(flagged) == 1 and flagged[0].startswith(f"Live test `{used}` relies on lesson `{lesson_id}`")
    assert concern in flagged[0] and "Its numbers still count" in flagged[0]


def test_digest_stays_quiet_about_lessons_when_the_latest_brain_cant_be_read(home: Path) -> None:
    lesson_id = seed_active_lesson(home)
    ws = home / "clients" / "gtm-client-ledgerly"
    experiment(home, "ledgerly", MEDIUM_WIN, slug="uses-lesson", lessons=(lesson_id,), conclude=False)
    import shutil

    for top in ("lessons", "patterns", "anti-patterns"):
        shutil.rmtree(home / "shared" / top)
    assert not [a for a in loop.digest_text(ws, home, NOW)[1] if "relies on lesson" in a]


def test_problem_11_replay_digest_warns_as_the_lessons_companies_leave(home: Path) -> None:
    """Stress trial 2, S6: a third company's live test applies a lesson two companies built; they leave one by one."""
    from gtm.offboarding import offboard

    lesson_id = seed_active_lesson(home)
    ws = home / "clients" / "gtm-client-carewell-clinics"
    live = experiment(home, "carewell-clinics", MEDIUM_WIN, slug="uses-lesson", lessons=(lesson_id,), conclude=False)

    def flagged() -> list[str]:
        return [a for a in loop.digest_text(ws, home, NOW)[1] if f"relies on lesson `{lesson_id}`" in a]

    assert flagged() == []  # active: nothing
    offboard.offboard_company(home, "northwind-pay", workspace=home / "clients" / "gtm-client-northwind-pay")
    assert len(flagged()) == 1 and flagged()[0].startswith(f"Live test `{live}`") and "only a candidate" in flagged()[0]
    offboard.offboard_company(home, "ledgerly", workspace=home / "clients" / "gtm-client-ledgerly")
    assert len(flagged()) == 1 and "not in the shared brain (withdrawn" in flagged()[0]


def test_undo_reverts_digests_too(home: Path) -> None:
    result = loop.run(home, NOW, loop=False)
    ws = home / "clients" / "gtm-client-northwind-pay"
    assert (ws / "digests" / "2026-12-04.md").exists()
    out = loop.undo(home, NOW.date(), run_id=result.run_id)
    assert len(out["reverted"]) == len(COMPANIES) and not (ws / "digests" / "2026-12-04.md").exists()
    loop.run(home, parse_ts("2026-12-11T21:00:00Z"), loop=False)
    with pytest.raises(loop.LoopError, match="not found"):
        loop.undo(home, NOW.date(), run_id=result.run_id)


def test_missing_workspace_is_skipped(home: Path) -> None:
    import shutil

    shutil.rmtree(home / "clients" / "gtm-client-carewell-clinics")
    result = loop.run(home, NOW)
    assert any("carewell-clinics: no workspace" in s for s in result.skipped)


def test_loop_cli(home: Path, capsys: Any) -> None:
    assert loop.main(["digest", "--review", str(home), "--now", "2026-12-04T21:00:00Z"]) == 0
    assert "digests: 3 written" in capsys.readouterr().out
    assert loop.main(["undo", "--review", str(home), "--now", "2026-12-04T21:00:00Z"]) == 0
    assert '"run_id": "20261204T210000Z"' in capsys.readouterr().out
    assert loop.main(["undo", "--review", str(home)]) == 1
    assert loop.main(["run", "--review", str(home), "--json", "--now", "2026-12-05T21:00:00Z"]) == 0
    assert json.loads(capsys.readouterr().out)["run_id"] == "20261205T210000Z"


# --------------------------------------------------------------------------- #
# Weekly review session
# --------------------------------------------------------------------------- #


def test_review_session_holds_only_opted_in_companies_read_only(home: Path, tmp_path: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    for cid in COMPANIES:
        commit(home / "clients" / f"gtm-client-{cid}")
    (home / "clients" / "gtm-client-ledgerly" / "context" / "uncommitted.md").write_text("not committed\n")
    dest = tmp_path / "review-session"
    out = review.prepare(home, dest, NOW.date())
    assert out["companies"] == 2 and out["skipped"] == 1 and not out["noop"]
    assert sorted(p.name for p in (dest / "clients").iterdir()) == ["gtm-client-ledgerly", "gtm-client-northwind-pay"]
    ledgerly = dest / "clients" / "gtm-client-ledgerly"
    assert not (ledgerly / "context" / "uncommitted.md").exists() and not (ledgerly / ".git").exists()
    assert not os.stat(ledgerly / "client.json").st_mode & stat.S_IWUSR
    assert git(dest / "shared", "rev-parse", "--abbrev-ref", "HEAD") == "friday-review/2026-12-04"
    report = json.loads((dest / "report.json").read_text())
    assert report["groups"][0]["verdict"] == "promote_segment"

    # The session applies the report and writes the text; collect brings the branch home.
    friday_prep.apply(dest, report, NOW.date())
    unfinished = review.collect(home, dest, NOW.date())
    assert any("TODO(review)" in p for p in unfinished["problems"])
    finish(dest / report["groups"][0]["entry_path"])
    (dest / "shared" / "review-log" / "2026-12-04.md").write_text("# Weekly review\n\nPromoted one lesson.\n")
    done = review.collect(home, dest, NOW.date())
    assert done["problems"] == [] and "lessons/" in done["changes"]
    assert "friday-review/2026-12-04" in git(home / "shared", "branch", "--list")
    with pytest.raises(review.ReviewError, match="does not validate"):
        _accept_unfinished(home, tmp_path)
    assert git(home / "shared", "status", "--porcelain") == ""  # the failed merge was rolled back
    merged = review.accept(home, date(2026, 12, 4))
    assert merged["merged"] == "friday-review/2026-12-04"
    assert list((home / "shared" / "lessons").glob("les-*.md"))
    with pytest.raises(review.ReviewError, match="no weekly-review branch"):
        review.accept(home, date(2026, 12, 4))
    review.remove_session(dest)
    assert not dest.exists()


def _accept_unfinished(home: Path, tmp_path: Path) -> None:
    """A second session whose text was never written can't be accepted."""
    dest = tmp_path / "second"
    review.prepare(home, dest, date(2026, 12, 5), fresh=True)
    friday_prep.apply(dest, json.loads((dest / "report.json").read_text()), date(2026, 12, 5))
    review.collect(home, dest, date(2026, 12, 5))
    review.accept(home, date(2026, 12, 5))


def test_review_noop_session_and_errors(home: Path, tmp_path: Path, capsys: Any) -> None:
    dest = tmp_path / "s"
    out = review.prepare(home, dest, NOW.date())
    assert out["noop"] and (dest / "shared" / "review-log" / "2026-12-04.md").exists()
    assert review.main(["collect", "--review", str(home), "--dest", str(dest), "--now", "2026-12-04T21:00:00Z"]) == 0
    assert review.main(["accept", "--review", str(home), "--date", "2026-12-04"]) == 0
    assert (home / "shared" / "review-log" / "2026-12-04.md").exists()
    assert review.main(["clean", "--review", str(home), "--dest", str(dest)]) == 0 and not dest.exists()
    assert review.main(["prepare", "--review", str(home)]) == 1
    capsys.readouterr()
    (home / "shared" / "notes.md").write_text("x\n")
    assert review.main(["prepare", "--review", str(home), "--dest", str(dest)]) == 1
    assert "uncommitted changes" in capsys.readouterr().err
    (home / "shared" / "notes.md").unlink()
    registry.update(home, "carewell-clinics", share_lessons=True)
    import shutil

    shutil.rmtree(home / "clients" / "gtm-client-carewell-clinics")
    with pytest.raises(review.ReviewError, match="no workspace on this computer"):
        review.prepare(home, dest, NOW.date())


def test_offboarding_clears_the_review_workspace(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gtm.offboarding import claude_history, offboard

    experiment(home, "northwind-pay", MEDIUM_WIN)
    commit(home / "clients" / "gtm-client-northwind-pay")
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    folder = config / "projects" / claude_history.encode(os.path.realpath(dest))
    folder.mkdir(parents=True)
    (folder / "r1.jsonl").write_text(json.dumps({"cwd": os.path.realpath(dest)}) + "\n")
    ws = home / "clients" / "gtm-client-northwind-pay"

    monkeypatch.setenv("GTM_TEST_PROCESSES", json.dumps([[5, os.path.realpath(dest)]]))
    with pytest.raises(offboard.OffboardError, match="still running"):
        offboard.offboard_company(home, "northwind-pay", workspace=ws, review_session=dest, today=NOW.date())
    monkeypatch.setenv("GTM_TEST_PROCESSES", "[]")
    receipt = offboard.offboard_company(home, "northwind-pay", workspace=ws, review_session=dest, today=NOW.date())
    assert receipt["review_copy_removed"] and receipt["review_session_removed"]
    assert receipt["review_sessions_removed"] == 1
    # The whole unfinished review goes, other companies' copies and its report included.
    assert not dest.exists() and not folder.exists()
    text = offboard.render_receipt(receipt)
    assert (
        "Weekly review workspace: the unfinished review was deleted (it held the company's copy); run gtm review "
        "--fresh; 1 review session transcript deleted" in text
    )
    # A company that never shared still ends a review that was open while it was in.
    review.prepare(home, dest, NOW.date())
    other = offboard.offboard_company(
        home, "carewell-clinics", workspace=home / "clients" / "gtm-client-carewell-clinics", review_session=dest
    )
    assert not other["review_copy_removed"] and other["review_session_removed"] and not dest.exists()
    assert "it held no copy of the company" in offboard.render_receipt(other)
    # With no review open, the receipt says so and nothing is touched.
    last = offboard.offboard_company(
        home, "ledgerly", workspace=home / "clients" / "gtm-client-ledgerly", review_session=dest
    )
    assert not last["review_session_removed"] and last["review_sessions_removed"] == 0
    assert "Weekly review workspace: no unfinished review on this computer" in offboard.render_receipt(last)


# --------------------------------------------------------------------------- #
# Council fixes: sign-off, undo safety, review reruns, cross-flow
# --------------------------------------------------------------------------- #


def test_loop_never_publishes_entries_waiting_for_a_signed_off_release(home: Path) -> None:
    experiment(home, "northwind-pay", MEDIUM_WIN)
    experiment(home, "ledgerly", MEDIUM_WIN)
    rep = friday_prep.build_report(home, NOW.date())
    friday_prep.apply(home, rep, NOW.date())
    finish(home / rep["groups"][0]["entry_path"])
    commit(home / "shared", "accepted review, not released yet")
    head = git(home / "shared", "rev-parse", "HEAD")
    result = loop.run(home, NOW, digest=False)
    assert result.shared == {} and "waiting for gtm release" in result.skipped[0]
    assert git(home / "shared", "rev-parse", "HEAD") == head
    # gtm release picks minor by itself and refuses a patch that would publish new entries.
    shared = str(home / "shared")
    assert release.main(["patch", "--shared", shared, "--now", "2026-12-04T21:00:00Z"]) == 1
    assert release.main(["--shared", shared, "--now", "2026-12-04T21:00:00Z"]) == 0
    assert (home / "shared" / "VERSION").read_text().strip() == "1.1.0"


def test_loop_releases_nothing_that_does_not_validate(home: Path, monkeypatch: Any) -> None:
    shared = home / "shared"
    seed_active_lesson(home)
    experiment(home, "ledgerly", HIGH_LOSS, slug="question-again", start=parse_ts("2026-11-20T17:00:00Z"))
    head = git(shared, "rev-parse", "HEAD")
    monkeypatch.setattr(loop, "_validate", lambda *_: ["lessons/x.md: names a registered company"])
    result = loop.run(home, NOW, digest=False)
    assert "do not validate" in result.skipped[0] and result.shared == {}
    assert git(shared, "rev-parse", "HEAD") == head and git(shared, "status", "--porcelain") == ""


def test_loop_waits_for_an_open_review_and_one_run_at_a_time(home: Path, tmp_path: Path) -> None:
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    result = loop.run(home, NOW, digest=False, session=dest)
    assert "weekly review is open" in result.skipped[0]
    review.collect(home, dest, NOW.date())
    review.remove_session(dest)
    assert "waiting for gtm review --accept" in loop.run(home, NOW, digest=False, session=dest).skipped[0]
    with loop.locked(home), pytest.raises(loop.LoopError, match="another gtm loop"):
        loop.run(home, NOW, digest=False)


def test_rerunning_review_keeps_unfinished_work_and_accept_survives_a_release(home: Path, tmp_path: Path) -> None:
    shared = home / "shared"
    seed_active_lesson(home)
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "review-log" / "2026-12-04.md").write_text("# Weekly review\n\nHalf done.\n")
    with pytest.raises(review.ReviewError, match="--resume"):
        review.prepare(home, dest, NOW.date())
    assert (dest / "shared" / "review-log" / "2026-12-04.md").exists()  # nothing was thrown away
    review.collect(home, dest, NOW.date())
    review.remove_session(dest)
    with pytest.raises(review.ReviewError, match="hasn't been accepted"):
        review.prepare(home, dest, NOW.date())
    # A release lands on the main line meanwhile: VERSION, CHANGELOG and the index conflict, and are settled.
    release.release(shared, "patch", ["by hand"], NOW.date())
    merged = review.accept(home, NOW.date())
    assert merged["merged"] == "friday-review/2026-12-04" and git(shared, "status", "--porcelain") == ""
    assert (shared / "VERSION").read_text().strip() == "1.1.1" and (shared / "review-log" / "2026-12-04.md").exists()


def test_accept_aborts_on_a_real_conflict(home: Path, tmp_path: Path) -> None:
    shared = home / "shared"
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "README.md").write_text("review edit\n")
    review.collect(home, dest, NOW.date())
    (shared / "README.md").write_text("main-line edit\n")
    commit(shared, "edit readme")
    head = git(shared, "rev-parse", "HEAD")
    with pytest.raises(review.ReviewError, match=r"conflicts with your shared brain in README\.md"):
        review.accept(home, NOW.date())
    assert git(shared, "rev-parse", "HEAD") == head and git(shared, "status", "--porcelain") == ""


def test_undo_stops_cleanly_when_later_work_touches_the_same_file(home: Path) -> None:
    result = loop.run(home, NOW, loop=False)
    ws = home / "clients" / "gtm-client-northwind-pay"
    (ws / "digests" / "2026-12-04.md").write_text("edited by hand\n")
    commit(ws, "edit digest")
    head = git(ws, "rev-parse", "HEAD")
    with pytest.raises(loop.LoopError, match="can't be undone automatically"):
        loop.undo(home, NOW.date(), run_id=result.run_id)
    assert git(ws, "rev-parse", "HEAD") == head and git(ws, "status", "--porcelain") == ""


def test_digest_window_and_same_day_rerun(home: Path) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    loop.run(home, NOW, loop=False)
    # Concluded later on digest day: next week's digest lists it.
    late = experiment(home, "northwind-pay", MEDIUM_WIN, slug="late-test", start=parse_ts("2026-11-26T21:00:00Z"))
    commit(ws)
    rerun = loop.digest_text(ws, home, NOW)[0]  # rewriting today's digest doesn't count itself as "last"
    assert late in rerun and "Concluded so far" in rerun
    later = loop.digest_text(ws, home, parse_ts("2026-12-11T21:00:00Z"))[0]
    assert "## Concluded since 2026-12-04 (1)" in later and late in later


def test_local_today_uses_the_brain_time_zone(home: Path) -> None:
    # 03:00 UTC on Saturday is still Friday evening in Los Angeles.
    assert loop.local_today(home, parse_ts("2026-12-05T03:00:00Z")) == date(2026, 12, 4)


def test_digest_edge_cases(home: Path) -> None:
    from gtm.experiments import entries

    nw = home / "clients" / "gtm-client-northwind-pay"
    repo = entries.ClientRepo(nw)
    for slug, conclude in (("live-strategy", False), ("done-strategy", True)):
        path = entries.plan(repo, daily_sends=10, slug=slug, hypothesis="Move to mid-market.", arms=[], type_="strategy",
                            lessons_applied=["les-20261101-unknown-u0u0"], now=NOW)  # fmt: skip
        dec = read_frontmatter(path)[0]["id"]
        entries.lock(repo, dec, NOW)
        if conclude:
            entries.conclude(repo, dec, NOW)
    (nw / "decisions" / "broken.md").write_text("---\n: [\n---\n")
    text = loop.digest_text(nw, home, NOW)[0]
    assert "concluded (strategy)" in text and "les-20261101-unknown-u0u0`: not in your shared brain" in text
    # A running test whose snapshot is gone, and one past its planned days but short of the sample.
    ledgerly = home / "clients" / "gtm-client-ledgerly"
    gone = experiment(home, "ledgerly", MEDIUM_WIN, slug="lost-snapshot", conclude=False)
    for snap in (ledgerly / "snapshots").glob("*.json"):
        snap.unlink()
    assert f"`{gone}`: day 24 of at least 7; smallest arm 0 of" in loop.digest_text(ledgerly, home, NOW)[0]
    carewell = home / "clients" / "gtm-client-carewell-clinics"
    small = experiment(home, "carewell-clinics", ((100, 1), (100, 2)), slug="small", conclude=False)
    text, actions = loop.digest_text(carewell, home, NOW)
    assert "Planned days are done" in text and f"Pull numbers for `{small}`." in actions
    early = loop.digest_text(carewell, home, parse_ts("2026-11-12T17:00:00Z"))[0]
    assert f"`{small}`: day 2 of at least 7; smallest arm 100 of 500 delivered (as of the last pull)\n" in early


def test_digest_outside_git_and_unchanged(home: Path, tmp_path: Path) -> None:
    import shutil

    ws = home / "clients" / "gtm-client-northwind-pay"
    plain = tmp_path / "plain"
    shutil.copytree(ws, plain, ignore=shutil.ignore_patterns(".git"))
    assert loop.write_digest(plain, home, NOW, "r1")["committed"] is False
    assert loop.write_digest(ws, home, NOW, "r1")["committed"] is True
    assert loop.write_digest(ws, home, NOW, "r1")["committed"] is False  # same text: nothing to commit


def test_loop_edge_cases(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry.update(home, "carewell-clinics", status="inactive")
    assert "carewell-clinics" not in [cid for cid, _ in loop.active_workspaces(home)]
    config_path = home / "shared" / "config" / "gtm.json"
    config = json.loads(config_path.read_text())
    config["timezone"] = "Not/AZone"
    config_path.write_text(json.dumps(config))
    assert loop.local_today(home, NOW) == NOW.date()
    plain = tmp_path / "plain"
    plain.mkdir()
    assert loop._run_commits(plain) == []
    git(plain, "init", "-q")
    assert loop._run_commits(plain) == []  # no commits yet
    bare = bootstrap.create_review(tmp_path / "bare")
    bootstrap.create_shared(bare / "shared")
    with pytest.raises(loop.LoopError, match="not a git repository"):
        loop.learning_loop(bare, NOW.date(), "r1")
    reg = tmp_path / "names" / "registry"
    reg.mkdir(parents=True)
    (reg / "clients.json").write_text(json.dumps({"clients": [{"id": "acme-co", "client_ref": "c-12345678"}]}))
    assert loop._without_names("acme-co did it", tmp_path / "names").startswith("c-")

    def broken(*a: Any, **kw: Any) -> dict[str, Any]:
        raise OSError("disk full")

    monkeypatch.setattr(loop, "write_digest", broken)
    result = loop.run(home, NOW, loop=False)
    assert any("disk full" in s for s in result.skipped)


def test_undo_one_run_keeps_a_later_run(home: Path) -> None:
    first = loop.run(home, NOW, loop=False)
    loop.run(home, parse_ts("2026-12-11T21:00:00Z"), loop=False)
    loop.undo(home, NOW.date(), run_id=first.run_id)
    ws = home / "clients" / "gtm-client-northwind-pay"
    assert not (ws / "digests" / "2026-12-04.md").exists() and (ws / "digests" / "2026-12-11.md").exists()


def test_review_edge_cases(home: Path, tmp_path: Path) -> None:
    import os

    shared = home / "shared"
    # Read-only and writable passes leave symlinks alone.
    box = tmp_path / "box"
    box.mkdir()
    (box / "f.md").write_text("x")
    os.symlink(box / "f.md", box / "link.md")
    review._read_only(box)
    review._writable(box)
    # A company folder that isn't a git repository is copied without its brain copy.
    plain = tmp_path / "plain-company"
    (plain / "shared").mkdir(parents=True)
    (plain / "client.json").write_text("{}")
    review._copy_company(plain, tmp_path / "copy")
    assert (tmp_path / "copy" / "client.json").exists() and not (tmp_path / "copy" / "shared").exists()
    review._writable(tmp_path / "copy")
    # Prepare refuses a loose shared brain and a missing registry.
    bare = bootstrap.create_review(tmp_path / "bare")
    bootstrap.create_shared(bare / "shared")
    with pytest.raises(review.ReviewError, match="not a git repository"):
        review.prepare(bare, tmp_path / "s0", NOW.date())
    reg = home / "registry" / "clients.json"
    saved = reg.read_text()
    reg.unlink()
    with pytest.raises(review.ReviewError, match="no registry"):
        review.prepare(home, tmp_path / "s1", NOW.date())
    reg.write_text(saved)
    # Collect needs the review branch; a second collect has nothing new to commit.
    dest = tmp_path / "s2"
    review.prepare(home, dest, NOW.date())
    review.collect(home, dest, NOW.date())
    review.collect(home, dest, NOW.date())
    git(dest / "shared", "checkout", "-q", "-b", "elsewhere")
    with pytest.raises(review.ReviewError, match="is not on"):
        review.collect(home, dest, NOW.date())
    # Accept refuses a dirty brain and a brain left on a review branch.
    (shared / "notes.md").write_text("x\n")
    with pytest.raises(review.ReviewError, match="uncommitted changes"):
        review.accept(home, NOW.date())
    (shared / "notes.md").unlink()
    git(shared, "checkout", "-q", "friday-review/2026-12-04")
    with pytest.raises(review.ReviewError, match="switch back"):
        review.accept(home, NOW.date())
    git(shared, "checkout", "-q", "main")
    # Merging a branch that is already in the brain commits nothing.
    head = git(shared, "rev-parse", "HEAD")
    git(shared, "branch", "already-in", head)
    review._merge(shared, "already-in")
    assert git(shared, "rev-parse", "HEAD") == head


def test_accept_keeps_the_main_lines_version_on_a_conflict(home: Path, tmp_path: Path) -> None:
    shared = home / "shared"
    dest = tmp_path / "session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "VERSION").write_text("9.9.9\n")
    (dest / "shared" / "CHANGELOG.md").write_text("# Changelog\n\nreview edit\n")
    review.collect(home, dest, NOW.date())
    release.release(shared, "patch", ["by hand"], NOW.date())
    review.accept(home, NOW.date())
    assert (shared / "VERSION").read_text().strip() != "9.9.9" and git(shared, "status", "--porcelain") == ""


# --------------------------------------------------------------------------- #
# Stress trial 2: a review prepared before a company left must not bring its evidence back
# --------------------------------------------------------------------------- #


def _review_with_new_evidence(home: Path, dest: Path) -> str:
    """A weekly review that writes a lesson from northwind-pay and ledgerly; returns its branch."""
    for cid in ("northwind-pay", "ledgerly"):
        experiment(home, cid, MEDIUM_WIN)
        commit(home / "clients" / f"gtm-client-{cid}")
    review.prepare(home, dest, NOW.date())
    rep = friday_prep.build_report(dest, NOW.date())
    friday_prep.apply(dest, rep, NOW.date())
    finish(dest / rep["groups"][0]["entry_path"])
    return review.branch_for(NOW.date())


def _ref(home: Path, cid: str) -> str:
    return str((registry.get(home, cid) or {})["client_ref"])


def test_offboarding_deletes_a_collected_review_that_holds_the_companys_evidence(home: Path, tmp_path: Path) -> None:
    from gtm.offboarding import offboard

    shared = home / "shared"
    dest = tmp_path / "review-session"
    branch = _review_with_new_evidence(home, dest)
    review.collect(home, dest, NOW.date())
    review.remove_session(dest)
    ref = _ref(home, "northwind-pay")
    assert review.pending_branches(shared) == [branch]
    receipt = offboard.offboard_company(
        home, "northwind-pay", workspace=home / "clients" / "gtm-client-northwind-pay", today=NOW.date()
    )
    assert receipt["review_branches_deleted"] == [branch] and not git(shared, "branch", "--list", branch)
    text = offboard.render_receipt(receipt)
    assert f"Unaccepted weekly review: {branch} deleted" in text and "while the company was still in" in text
    assert "gtm review --fresh" in text
    with pytest.raises(review.ReviewError, match="no weekly-review branch"):
        review.accept(home, NOW.date())
    assert ref not in "".join(p.read_text() for p in shared.rglob("*.md") if "review-log" not in p.parts)
    # Another company's offboarding with no such branch says nothing about it.
    other = offboard.offboard_company(home, "ledgerly", workspace=home / "clients" / "gtm-client-ledgerly")
    assert other["review_branches_deleted"] == [] and "Unaccepted weekly review" not in offboard.render_receipt(other)


def test_accept_refuses_and_deletes_a_review_collected_after_the_company_left(home: Path, tmp_path: Path) -> None:
    from gtm.offboarding import offboard

    shared = home / "shared"
    dest = tmp_path / "review-session"
    branch = _review_with_new_evidence(home, dest)
    ws = home / "clients" / "gtm-client-northwind-pay"
    offboard.offboard_company(home, "northwind-pay", workspace=ws, today=NOW.date())
    # Brought in by hand, past collect (which would refuse it): accept still checks the result.
    work = dest / "shared"
    git(work, "add", "-A")
    git(work, "commit", "-q", "--no-verify", "-m", "review")
    git(shared, "fetch", "-q", work.resolve().as_uri(), f"+{branch}:{branch}")
    head = git(shared, "rev-parse", "HEAD")
    with pytest.raises(
        review.ReviewError, match=r"would put back evidence from a company that has left.*branch was deleted"
    ):
        review.accept(home, NOW.date())
    assert git(shared, "rev-parse", "HEAD") == head and not git(shared, "branch", "--list", branch)


def test_offboarding_ends_every_unaccepted_review_even_one_without_the_company(home: Path, tmp_path: Path) -> None:
    from gtm.offboarding import offboard

    shared = home / "shared"
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "review-log" / "2026-12-04.md").write_text("# Weekly review\n\nNothing new.\n")
    review.collect(home, dest, NOW.date())
    branch = review.branch_for(NOW.date())
    ref = _ref(home, "carewell-clinics")
    assert not review.holds(shared, branch, ref)  # carewell never shared: the branch holds nothing of it
    receipt = offboard.offboard_company(home, "carewell-clinics")
    assert receipt["review_branches_deleted"] == [branch] and review.pending_branches(shared) == []


def test_collect_refuses_a_review_prepared_before_a_company_left(home: Path, tmp_path: Path) -> None:
    from gtm.offboarding import offboard

    shared = home / "shared"
    dest = tmp_path / "review-session"
    _review_with_new_evidence(home, dest)
    head = git(shared, "rev-parse", "HEAD")
    # Offboarded without naming the open review (run by hand): collect itself ends it.
    offboard.offboard_company(home, "northwind-pay", workspace=home / "clients" / "gtm-client-northwind-pay")
    with pytest.raises(review.ReviewError, match=r"northwind-pay left after this review was prepared.*deleted"):
        review.collect(home, dest, NOW.date())
    assert not dest.exists() and review.pending_branches(shared) == []
    assert git(shared, "rev-parse", "HEAD") != head  # only the offboarding's own release moved it
    assert "accept weekly review" not in git(shared, "log", "--format=%s")


def test_collect_refuses_when_a_company_is_onboarded_again_meanwhile(home: Path, tmp_path: Path) -> None:
    from gtm.offboarding import offboard

    dest = tmp_path / "review-session"
    _review_with_new_evidence(home, dest)
    old = registry.get(home, "ledgerly") or {}
    offboard.offboard_company(home, "ledgerly", workspace=home / "clients" / "gtm-client-ledgerly")
    registry.add(home, {**old, "status": "active", "share_lessons": True}, now=NOW)
    with pytest.raises(review.ReviewError, match="ledgerly left after this review was prepared"):
        review.collect(home, dest, NOW.date())
    # A company that stopped sharing (still active) ends the review the same way.
    registry.update(home, "ledgerly", share_lessons=False)  # onboarded again, but no workspace here yet
    review.prepare(home, dest, NOW.date())
    registry.update(home, "northwind-pay", share_lessons=False)
    with pytest.raises(review.ReviewError, match="northwind-pay left"):
        review.collect(home, dest, NOW.date())


def test_accept_refuses_while_the_brain_still_holds_a_departed_company(home: Path, tmp_path: Path) -> None:
    """Left by an offboarding from before it became final (or one that stopped part way)."""
    shared = home / "shared"
    seed_active_lesson(home)
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "review-log" / "2026-12-04.md").write_text("# Weekly review\n\nNothing new.\n")
    review.collect(home, dest, NOW.date())
    registry.update(home, "northwind-pay", status="inactive", share_lessons=False)  # as --keep-lessons left it
    ref = _ref(home, "northwind-pay")
    head = git(shared, "rev-parse", "HEAD")
    with pytest.raises(review.ReviewError, match=rf"still holds evidence from a company that has left \({ref}\).*"
                       "gtm offboard <company-id> again"):
        review.accept(home, NOW.date())
    assert git(shared, "rev-parse", "HEAD") == head and review.pending_branches(shared) != []


def test_accept_checks_the_merged_result_whatever_the_route(home: Path, tmp_path: Path) -> None:
    """A review written after the company left, with its evidence pasted back in by hand, is refused too."""
    from gtm.offboarding import offboard

    shared = home / "shared"
    seed_active_lesson(home)
    ref = _ref(home, "northwind-pay")
    lesson = next(p for p in shared.glob("lessons/*.md") if ref in p.read_text())
    stolen = lesson.read_text()
    offboard.offboard_company(home, "northwind-pay", workspace=home / "clients" / "gtm-client-northwind-pay")
    assert ref not in "".join(p.read_text() for p in shared.glob("lessons/*.md"))
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "lessons" / "pasted.md").write_text(stolen.replace("Question subjects", "Pasted"))
    review.collect(home, dest, NOW.date())
    head = git(shared, "rev-parse", "HEAD")
    with pytest.raises(review.ReviewError, match=ref):
        review.accept(home, NOW.date())
    assert git(shared, "rev-parse", "HEAD") == head and git(shared, "status", "--porcelain") == ""
    assert review.pending_branches(shared) == []


def test_the_privacy_search_fails_closed(home: Path, tmp_path: Path) -> None:
    with pytest.raises(review.ReviewError, match="could not search"):
        review.holds(home / "shared", "no-such-revision", "c-00000000")
    assert review.pending_branches(tmp_path) == []
    with pytest.raises(review.ReviewError, match="could not search the files"):
        review.holds(tmp_path, None, "c-00000000")


def test_undo_never_puts_back_a_departed_companys_evidence(home: Path) -> None:
    """A run that took something of a company out, undone after the company left, would put it back."""
    shared = home / "shared"
    ref = _ref(home, "carewell-clinics")
    note = shared / "notes.md"
    note.write_text(f"held by {ref}\n")
    commit(shared, "a note naming the company")
    note.unlink()
    commit(shared, f"automated run\n\n{loop.RUN_TRAILER}: run-1\n")
    registry.update(home, "carewell-clinics", status="inactive", share_lessons=False)
    head = git(shared, "rev-parse", "HEAD")
    with pytest.raises(loop.LoopError, match=rf"would put back evidence from a company that has left \({ref}\)"):
        loop.undo(home, NOW.date(), run_id="run-1")
    assert git(shared, "rev-parse", "HEAD") == head and git(shared, "status", "--porcelain") == ""
    assert not note.exists()
    # While the company is in, the same undo goes through.
    registry.update(home, "carewell-clinics", status="active")
    assert loop.undo(home, NOW.date(), run_id="run-1")["reverted"] and note.exists()


def test_a_company_onboarded_again_brings_back_no_old_test(home: Path, tmp_path: Path) -> None:
    """Onboarding again is a clean start: tests from before it are never read, and its old code stays departed."""
    from gtm.offboarding import offboard

    shared = home / "shared"
    seed_active_lesson(home)
    old = registry.get(home, "ledgerly") or {}
    ws = home / "clients" / "gtm-client-ledgerly"
    keep = tmp_path / "old-ledgerly"
    subprocess.run(["cp", "-a", str(ws), str(keep)], check=True)  # the company's own repo, restored later
    offboard.offboard_company(home, "ledgerly", workspace=ws, today=NOW.date())
    again = registry.add(home, {**old, "status": "active", "share_lessons": True}, now=NOW)
    assert again["former_refs"] == [old["client_ref"]] and review.departed_refs(registry.load(home)) == [
        old["client_ref"]
    ]
    subprocess.run(["cp", "-a", str(keep), str(ws)], check=True)
    companies, _ = friday_prep.load_companies(home)
    assert next(c for c in companies if c.client_id == "ledgerly").decisions == []
    # A weekly review neither reads the old tests nor can carry the old code back.
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    report = json.loads((dest / "report.json").read_text())
    assert old["client_ref"] not in json.dumps(report) and again["client_ref"] not in json.dumps(report["groups"])
    review.collect(home, dest, NOW.date())
    assert review.accept(home, NOW.date())["merged"]
    assert not review.holds(shared, "HEAD", old["client_ref"])


def test_rerunning_offboarding_leaves_reviews_written_after_the_company_left(home: Path, tmp_path: Path) -> None:
    from gtm.offboarding import offboard

    shared = home / "shared"
    offboard.offboard_company(home, "carewell-clinics")
    dest = tmp_path / "review-session"
    review.prepare(home, dest, NOW.date())
    (dest / "shared" / "review-log" / "2026-12-04.md").write_text("# Weekly review\n\nNothing new.\n")
    review.collect(home, dest, NOW.date())
    branch = review.branch_for(NOW.date())
    again = offboard.offboard_company(home, "carewell-clinics", review_session=dest)
    assert again["review_branches_deleted"] == [] and review.pending_branches(shared) == [branch]
    assert not again["review_session_removed"] and dest.exists()
    # One that does carry the departed company's code still goes on a rerun.
    work = dest / "shared"
    (work / "notes.md").write_text(f"{_ref(home, 'carewell-clinics')}\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "--no-verify", "-m", "pasted")
    git(shared, "fetch", "-q", work.resolve().as_uri(), f"+{branch}:{branch}")
    assert offboard.offboard_company(home, "carewell-clinics")["review_branches_deleted"] == [branch]


def test_no_release_goes_out_while_the_brain_holds_a_departed_company(home: Path) -> None:
    """Stress trial 2, problem 10, end to end: whatever left the code behind, nothing publishes it."""
    shared = home / "shared"
    seed_active_lesson(home)
    ref = _ref(home, "northwind-pay")
    registry.update(home, "northwind-pay", status="inactive", share_lessons=False)  # as a half-done offboarding left it
    tags = git(shared, "tag", "--list")
    head = git(shared, "rev-parse", "HEAD")
    reg = str(home / "registry" / "clients.json")
    assert release.main(["patch", "--shared", str(shared), "--registry", reg, "--now", "2026-12-04T21:00:00Z"]) == 1
    with pytest.raises(release.ReleaseError, match=rf"company that has left \({ref}\).*gtm offboard"):
        release.release(shared, "patch", ["x"], NOW.date())
    assert git(shared, "tag", "--list") == tags and git(shared, "rev-parse", "HEAD") == head
    assert (shared / "VERSION").read_text().strip() == release.current_version(shared)
    # The offboarding records may name the code; they alone don't block a release.
    from gtm.offboarding import offboard

    offboard.offboard_company(home, "northwind-pay", workspace=home / "clients" / "gtm-client-northwind-pay")
    assert ref in (shared / "CHANGELOG.md").read_text()
    assert release.main(["patch", "--shared", str(shared), "--registry", reg, "--now", "2026-12-04T21:00:00Z"]) == 0
    # Without a registry next to the brain (a bare checkout) there is nothing to check against.
    assert release.refuse_departed(home / "nowhere") is None
