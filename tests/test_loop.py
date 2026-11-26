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
from test_friday_prep import HIGH_LOSS, MEDIUM_WIN, experiment, finish

from gtm import bootstrap, friday_prep, loop, registry, review
from gtm.util import parse_ts, read_frontmatter, render_frontmatter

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
    assert result.shared["version"] == "1.0.1" and "v1.0.1" in git(shared, "tag").splitlines()
    assert git(shared, "rev-list", "--count", f"{before}..HEAD") == "1"  # one commit
    assert f"{loop.RUN_TRAILER}: {result.run_id}" in git(shared, "log", "-1", "--format=%B")
    lesson = read_frontmatter(next(shared.glob(f"*/{lesson_id}.md")))[0]
    assert lesson["status"] == "deprecated" and lesson["contradicted_by"]
    logs = list((shared / "review-log").glob("loop-2026-12-04-*.md"))
    assert len(logs) == 1 and lesson_id in logs[0].read_text()
    assert "Northwind" not in logs[0].read_text() and git(shared, "status", "--porcelain") == ""
    assert "1 deprecated" in loop.summary(result) and "released v1.0.1" in loop.summary(result)

    # Running it again changes nothing.
    again = loop.run(home, parse_ts("2026-12-04T22:00:00Z"), digest=False)
    assert again.shared["version"] is None and git(shared, "describe", "--tags") == "v1.0.1"

    undone = loop.undo(home, NOW.date())
    assert undone["run_id"] == result.run_id and undone["reverted"][0]["version"] == "1.0.2"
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
    from gtm import release

    release.release(home / "shared", "minor", ["test"], NOW.date())
    text, actions = loop.digest_text(ws, home, NOW)
    assert f"`{lesson_id}`: deprecated **(retired" in text
    assert any("gtm sync ledgerly" in a for a in actions)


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
    review.prepare(home, dest, date(2026, 12, 5))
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
    from gtm import claude_history, offboard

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
    assert receipt["review_copy_removed"] and receipt["review_sessions_removed"] == 1
    assert not (dest / "clients" / "gtm-client-northwind-pay").exists() and not (dest / "report.json").exists()
    assert (dest / "clients" / "gtm-client-ledgerly").exists() and not folder.exists()
    text = offboard.render_receipt(receipt)
    assert "Weekly review workspace: the company's copy deleted; 1 review session transcript deleted" in text
    # A company that never shared and had no copy leaves the review history alone.
    folder.mkdir(parents=True)
    (folder / "r2.jsonl").write_text(json.dumps({"cwd": os.path.realpath(dest)}) + "\n")
    other = offboard.offboard_company(
        home, "carewell-clinics", workspace=home / "clients" / "gtm-client-carewell-clinics", review_session=dest
    )
    assert not other["review_copy_removed"] and other["review_sessions_removed"] == 0 and folder.exists()
    assert "held no copy of the company" in offboard.render_receipt(other)
