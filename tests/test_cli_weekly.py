"""CLI for the weekly jobs: gtm review, release, loop, undo and schedule."""

from __future__ import annotations

import json
from pathlib import Path

from test_cli import INST_KEY, _exe, env, git_out, gtm, recorded, review_dir  # noqa: F401  (env is a fixture)
from test_friday_prep import MEDIUM_WIN, experiment, finish

from gtm.core.util import read_frontmatter


def onboard_two(env: dict[str, str], tmp_path: Path) -> list[Path]:  # noqa: F811
    roots = []
    for cid in ("acme", "globex"):
        proc = gtm(env, "onboard", cid, "--yes", "--domain", f"{cid}.test", "--share-lessons", stdin=f"{INST_KEY}\n")
        assert proc.returncode == 0, proc.stderr
        roots.append(tmp_path / "clients" / f"gtm-client-{cid}")
    return roots


def commit(root: Path) -> None:
    git_out(root, "add", "-A")
    git_out(root, "commit", "-q", "--no-verify", "-m", "experiment")


def test_review_release_loop_and_undo(env: dict[str, str], tmp_path: Path) -> None:  # noqa: F811
    roots = onboard_two(env, tmp_path)
    shared = review_dir(env) / "shared"
    session = Path(env["HOME"]) / "gtm" / "review-session"

    # Nothing to review yet: no Claude session, a no-op log on a branch, then accept and release.
    proc = gtm(env, "review")
    assert proc.returncode == 0, proc.stderr
    assert "nothing new to review" in proc.stderr and not session.exists()
    assert not (Path(env["HOME"]).parent / "claude-env.json").exists()
    assert gtm(env, "review", "--accept").returncode == 0
    rel = gtm(env, "release", "patch", "--note", "Weekly review: nothing new.")
    assert rel.returncode == 0 and "released shared brain v1.0.1" in rel.stderr

    # Two companies win with the same pattern: the session opens in review mode with no key.
    for cid, root in zip(("acme", "globex"), roots, strict=True):
        experiment(tmp_path, cid, MEDIUM_WIN, root=root)
        commit(root)
    unfinished = gtm(env, "review", "--keep")
    rec = recorded(env)
    assert rec["mode"] == "review" and rec["key_fp"] is None and rec["key_in_env"] is False and rec["args"] == ["/gtm:friday-review"]
    assert rec["cwd"] == str(session) and sorted(p.name for p in (session / "clients").iterdir()) == [
        "gtm-client-acme",
        "gtm-client-globex",
    ]
    # The fake session wrote nothing, so the apply step's TODO text is missing too: nothing to collect yet.
    assert unfinished.returncode == 0, unfinished.stderr
    assert "(no changes)" in unfinished.stderr
    branch = git_out(shared, "branch", "--list", "friday-review/*").strip()
    assert branch
    git_out(shared, "branch", "-D", branch)
    assert gtm(env, "review", "--resume").returncode == 0  # --keep left the workspace for another pass
    git_out(shared, "branch", "-D", branch)

    # This time the "session" applies the report but leaves the TODO text: the review isn't finished.
    _exe(
        Path(env["PATH"].split(":")[0]) / "claude",
        f"python3 {Path(__file__).resolve().parent.parent / 'scripts' / 'friday_prep.py'} "
        "--workspace . --apply report.json >/dev/null\n",
    )
    proc = gtm(env, "review")
    assert proc.returncode == 1 and "isn't finished" in proc.stderr and "TODO(review)" in proc.stderr
    # Typing plain gtm review again keeps the unfinished work; --fresh asks first.
    again = gtm(env, "review")
    assert again.returncode == 1 and "gtm review --resume" in again.stderr
    assert "nothing was changed" in gtm(env, "review", "--fresh", stdin="n\n").stderr
    entry = next((session / "shared" / "lessons").glob("les-*.md"))
    finish(entry)
    _exe(Path(env["PATH"].split(":")[0]) / "claude", "exit 0\n")
    proc = gtm(env, "review", "--resume")
    assert proc.returncode == 0, proc.stderr
    assert "lessons/" in proc.stderr and "gtm review --accept" in proc.stderr and not session.exists()
    assert gtm(env, "review", "--accept").returncode == 0
    assert gtm(env, "release", "minor").returncode == 0
    lesson = read_frontmatter(next((shared / "lessons").glob("les-*.md")))[0]
    assert lesson["status"] == "active" and lesson["released_in"] == "v1.1.0"

    # The automated jobs: digests for both companies, and undo.
    loop = gtm(env, "loop")
    assert loop.returncode == 0 and "digests: 2 written" in loop.stdout
    assert "acme" not in loop.stdout and "globex" not in loop.stdout
    assert (roots[0] / "digests").is_dir()
    assert gtm(env, "undo", stdin="n\n").returncode != 0
    undo = gtm(env, "undo", "--yes")
    assert undo.returncode == 0 and len(json.loads(undo.stdout)["reverted"]) == 3  # shared brain + 2 digests
    assert gtm(env, "loop", "--digest-only").returncode == 0
    assert "usage" in gtm(env, "loop", "--x").stderr and "usage" in gtm(env, "review", "--x").stderr
    assert "usage" in gtm(env, "release", "huge").stderr


def test_release_refuses_unvalidated_or_dirty(env: dict[str, str], tmp_path: Path) -> None:  # noqa: F811
    onboard_two(env, tmp_path)
    shared = review_dir(env) / "shared"
    (shared / "notes.md").write_text("draft\n")
    proc = gtm(env, "release")
    assert proc.returncode != 0 and "uncommitted changes" in proc.stderr
    (shared / "lessons" / "les-20261204-bad-abcd.md").write_text("---\nid: les-20261204-bad-abcd\n---\nAcme\n")
    (shared / "notes.md").unlink()
    git_out(shared, "add", "-A")
    git_out(shared, "commit", "-q", "--no-verify", "-m", "bad")
    proc = gtm(env, "release")
    assert proc.returncode != 0 and "does not validate" in proc.stderr
    assert "no unfinished review" in gtm(env, "review", "--resume").stderr


def test_schedule_with_cron(env: dict[str, str], tmp_path: Path) -> None:  # noqa: F811
    onboard_two(env, tmp_path)
    bindir = Path(env["PATH"].split(":")[0])
    tab = tmp_path / "crontab.txt"
    tab.write_text("15 3 * * * /usr/bin/backup  # keep me\n")
    _exe(
        bindir / "crontab",
        f'if [[ "$1" == "-l" ]]; then [[ -f {tab} ]] && cat {tab} || exit 1; else cat > {tab}; fi\n',
    )
    e = {**env, "GTM_SCHEDULE_BACKEND": "cron"}
    assert gtm(e, "schedule", stdin="n\n").returncode != 0 and "gtm schedule" not in tab.read_text()
    proc = gtm(e, "schedule", "--yes")
    assert proc.returncode == 0, proc.stderr
    text = tab.read_text()
    assert "15 3 * * * /usr/bin/backup" in text and "0 12 * * 5 " in text and " loop >> " in text
    assert json.loads(gtm(e, "schedule", "--show").stdout)["when"] == "Fridays at 12:00"
    assert gtm(e, "schedule", "--yes").returncode == 0 and tab.read_text().count("gtm weekly jobs (managed") == 1
    assert json.loads(gtm(e, "schedule", "--remove").stdout)["removed"] is True
    assert tab.read_text() == "15 3 * * * /usr/bin/backup  # keep me\n"
    assert json.loads(gtm(e, "schedule", "--show").stdout)["scheduled"] is False


def test_schedule_with_launchd(env: dict[str, str], tmp_path: Path) -> None:  # noqa: F811
    onboard_two(env, tmp_path)
    bindir = Path(env["PATH"].split(":")[0])
    calls = tmp_path / "launchctl.log"
    _exe(bindir / "launchctl", f'echo "$@" >> {calls}\n')
    e = {**env, "GTM_SCHEDULE_BACKEND": "launchd"}
    assert gtm(e, "schedule", "--yes").returncode == 0
    plist = Path(env["HOME"]) / "Library" / "LaunchAgents" / "com.gtm.weekly.plist"
    import plistlib

    data = plistlib.loads(plist.read_bytes())
    assert data["StartCalendarInterval"] == {"Weekday": 5, "Hour": 12, "Minute": 0}
    assert data["ProgramArguments"][-1] == "loop" and "bootstrap" in calls.read_text()
    assert json.loads(gtm(e, "schedule", "--show").stdout)["when"] == "Fridays at 12:00"
    assert json.loads(gtm(e, "schedule", "--remove").stdout)["removed"] is True and not plist.exists()
    assert json.loads(gtm(e, "schedule", "--show").stdout)["scheduled"] is False
    _exe(bindir / "launchctl", 'echo "no" >&2; exit 5\n')
    assert "could not load" in gtm(e, "schedule", "--yes").stderr
