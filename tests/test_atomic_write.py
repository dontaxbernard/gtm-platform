"""Stress trial S4: a full disk or a kill mid-save must never leave half a file."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

import pytest
from test_bootstrap import _git_identity as _git_identity

from gtm.core import util
from gtm.digest import review
from gtm.offboarding import breakdown
from gtm.setup import bootstrap

ORPHAN = ".lesson.md.abcd1234.tmp"  # what a hard kill mid-save leaves behind


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_failed_save_leaves_the_old_file_whole_and_no_temp_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "decision.md"
    util.write_frontmatter(target, {"id": "dec-1", "status": "locked"}, "\nBody.\n")
    before = target.read_bytes()

    def disk_full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(util.os, "fsync", disk_full)
    with pytest.raises(OSError, match="No space"):
        util.write_frontmatter(target, {"id": "dec-1", "status": "concluded", "results": {"n": 1}}, "\nLonger.\n")
    with pytest.raises(OSError):
        util.write_json(tmp_path / "new.json", {"a": 1})
    # Negative: the old file is byte for byte unchanged, the new one never appeared, and no temp file is left.
    assert target.read_bytes() == before and not (tmp_path / "new.json").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["decision.md"]


def test_a_kill_between_write_and_swap_never_touches_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "state.json"
    util.write_json(target, {"v": 1})

    def killed(*_: object) -> None:
        raise KeyboardInterrupt  # stands in for the process being stopped

    monkeypatch.setattr(util.os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        util.write_json(target, {"v": 2})
    assert util.read_json(target) == {"v": 1} and [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_permissions_are_kept_or_set(tmp_path: Path) -> None:
    kept = tmp_path / "kept.txt"
    kept.write_text("x")
    os.chmod(kept, 0o640)
    util.write_text(kept, "y")
    assert kept.read_text() == "y" and _mode(kept) == 0o640
    private = tmp_path / "private.md"
    util.write_text(private, b"bytes too", mode=0o600)
    assert private.read_bytes() == b"bytes too" and _mode(private) == 0o600
    umask = os.umask(0o022)
    try:
        util.write_text(tmp_path / "new.txt", "z")
    finally:
        os.umask(umask)
    assert _mode(tmp_path / "new.txt") == 0o644


def test_a_symlink_is_written_through_not_replaced(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text("{}")
    link = tmp_path / "link.json"
    link.symlink_to(real)
    util.write_json(link, {"v": 2})
    assert link.is_symlink() and os.readlink(link) == str(real) and util.read_json(real) == {"v": 2}


def test_a_read_only_file_is_refused_and_left_alone(tmp_path: Path) -> None:
    locked = tmp_path / "locked.md"
    locked.write_text("keep")
    os.chmod(locked, 0o444)
    with pytest.raises(PermissionError, match="read-only"):
        util.write_text(locked, "overwrite")
    # Negative: content, mode and folder are as they were.
    assert locked.read_text() == "keep" and _mode(locked) == 0o444
    assert [p.name for p in tmp_path.iterdir()] == ["locked.md"]


def test_a_left_behind_temp_file_is_not_counted_copied_or_committed(tmp_path: Path) -> None:
    shared = bootstrap.create_shared(tmp_path / "shared-src")
    (shared / "lessons" / ORPHAN).write_text("half a lesson")
    assert util.is_temp(shared / "lessons" / ORPHAN) and not util.is_temp(shared / "lessons" / "a.tmp")
    before = breakdown._files(shared / "lessons")
    (shared / "lessons" / ORPHAN).unlink()
    assert breakdown._files(shared / "lessons") == before
    (shared / "lessons" / ORPHAN).write_text("half a lesson")

    ws = tmp_path / "ws"
    ws.mkdir()
    bootstrap.install_shared_copy(ws, shared)
    assert not (ws / "shared" / "lessons" / ORPHAN).exists()

    company = tmp_path / "company"
    (company / "decisions").mkdir(parents=True)
    (company / "decisions" / "d.md").write_text("ok")
    (company / "decisions" / ORPHAN).write_text("half")
    dest = tmp_path / "copy"
    review._copy_company(company, dest)
    assert sorted(p.name for p in (dest / "decisions").iterdir()) == ["d.md"]

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.md").write_text("a")
    (repo / ORPHAN).write_text("half")  # no .gitignore rule: an older repo
    bootstrap.init_repo(repo, "first", hooks=False)
    (repo / "b").mkdir()
    (repo / "b" / ORPHAN).write_text("half")
    assert bootstrap.commit_all(repo, "nothing real changed") is False
    (repo / "b" / "c.md").write_text("c")
    assert bootstrap.commit_all(repo, "second") is True
    tracked = bootstrap.git(repo, "ls-files").split()
    assert tracked == ["a.md", "b/c.md"]


def test_every_save_in_the_engine_goes_through_write_text() -> None:
    """A guard: a plain write_text/write_bytes/open-for-write in gtm/ would bring half files back. Appends (the
    loop lock) are left out on purpose."""
    pattern = re.compile(r"\.write_text\(|\.write_bytes\(|\bopen\([^)]*[\"'][wx]b?\+?[\"']")
    root = Path(util.__file__).parents[1]  # all of gtm/, not just gtm/core/
    offenders = [
        f"{path.relative_to(root)}:{n}"
        for path in sorted(root.rglob("*.py"))
        if path.name != "util.py"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert offenders == []
