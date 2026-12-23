"""The full copy of its workspace a company gets at offboarding, so a company with no GitHub keeps its records."""

from __future__ import annotations

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from test_bootstrap import TODAY
from test_bootstrap import _git_identity as _git_identity
from test_bootstrap import home as home
from test_friday_prep import MEDIUM_WIN, experiment

from gtm.offboarding import handover, offboard
from gtm.setup.bootstrap import TEMPLATES

CID = "ledgerly"


@pytest.fixture
def ws(home: Path) -> Path:
    return home / "clients" / f"gtm-client-{CID}"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _names(copy: Path) -> set[str]:
    with zipfile.ZipFile(copy) as archive:
        return {n.split("/", 1)[1] for n in archive.namelist()}


def test_a_company_with_no_github_gets_everything_before_it_is_deleted(home: Path, ws: Path, tmp_path: Path) -> None:
    experiment(home, CID, MEDIUM_WIN)
    decision = next((ws / "decisions").glob("*.md"))
    words = decision.read_bytes()
    (ws / "notes from the last day.md").write_text("never committed\n")
    for private in ("leads.csv", "Leads 2.CSV", "Contacts.XLSX", "old.xls", "server.pem", "api.key"):
        (ws / private).write_text("email\n")
    (ws / ".DS_Store").write_text("x")
    (ws / ".env").write_text("X=1\n")
    out = tmp_path / "list.md"
    receipt = offboard.offboard_company(home, CID, workspace=ws, breakdown_path=out, today=TODAY)
    copy = tmp_path / "list-workspace.zip"
    assert not ws.exists() and receipt["workspace_copy"] == copy.as_posix()
    assert copy.stat().st_mode & 0o777 == 0o600
    names = _names(copy)
    assert {"README-FIRST.txt", "client.json", "history.bundle", f"decisions/{decision.name}",
            "notes from the last day.md"} <= names
    # Negative: not the operator's shared brain, not lead lists or settings, no git folder.
    assert not [n for n in names if n.startswith(("shared/", ".git/")) or n.lower().endswith((".csv", ".xlsx", ".xls", ".pem", ".key", ".env", ".ds_store"))]
    with zipfile.ZipFile(copy) as archive:
        archive.extractall(tmp_path / "opened")
    opened = tmp_path / "opened" / ws.name
    assert (opened / "decisions" / decision.name).read_bytes() == words
    _git(tmp_path, "clone", "-q", str(opened / "history.bundle"), "again")
    assert (tmp_path / "again" / "client.json").is_file()
    text = out.read_text()
    assert "`list-workspace.zip`, which goes with this list" in text and "may be your only copy" in text
    assert ("`.env`, `Contacts.XLSX`, `Leads 2.CSV`, `api.key`, `leads.csv`, `old.xls`, `server.pem`. "
            "They were deleted with the workspace.") in text and "Your own repository" not in text
    # A business that ran the engine itself must never be told to delete its only record.
    receipt_text = offboard.render_receipt(receipt)
    assert "If this is your own business, keep these files" in receipt_text
    assert receipt_text.count("then delete") == 1  # only for someone who ran it for another company
    assert f"Copy of the workspace for the company: {copy}" in offboard.render_receipt(receipt)
    # A rerun has no workspace left to copy: it says so and leaves the first copy alone.
    before = copy.read_bytes()
    again = offboard.offboard_company(home, CID, workspace=ws, breakdown_path=out, today=TODAY)
    assert again["workspace_copy"] is None and copy.read_bytes() == before
    assert "the copy came with that one" in out.read_text()


def test_the_breakdown_says_what_the_companys_repository_holds(home: Path, ws: Path, tmp_path: Path) -> None:
    assert offboard.in_company_repo(ws) == "none" and offboard.in_company_repo(tmp_path) == "none"
    _git(tmp_path, "init", "-q", "--bare", "theirs.git")
    _git(ws, "remote", "add", "origin", str(tmp_path / "theirs.git"))
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "--no-verify", "--allow-empty", "-m", "x")
    _git(ws, "push", "-q", "-u", "origin", "HEAD")
    assert offboard.in_company_repo(ws) == "all"
    out = tmp_path / "a.md"
    offboard.first_breakdown(home, CID, offboard.plan_company(home, CID, ws), out, workspace=ws, plugin_data=None,
                             review_session=None, gtm_home=None, today=TODAY)
    assert "has the same files" in out.read_text() and "NOT in it" not in out.read_text()
    (ws / "new.md").write_text("x\n")
    assert offboard.in_company_repo(ws) == "part"  # not committed
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "--no-verify", "-m", "y")
    assert offboard.in_company_repo(ws) == "part"  # not pushed
    offboard.offboard_company(home, CID, workspace=ws, breakdown_path=out, today=TODAY)
    assert "does not have the latest changes: this file does" in out.read_text()


def test_a_link_stops_offboarding_before_anything_is_deleted(home: Path, ws: Path, tmp_path: Path) -> None:
    (tmp_path / "private").mkdir()
    (ws / "context" / "elsewhere").symlink_to(tmp_path / "private")
    with pytest.raises(
        offboard.OffboardError, match=r"context/elsewhere in the workspace is a link .* Nothing was deleted"
    ):
        offboard.offboard_company(home, CID, workspace=ws, breakdown_path=tmp_path / "a.md", today=TODAY)
    assert ws.exists() and not list(tmp_path.glob("*.zip"))
    (ws / "context" / "elsewhere").unlink()
    os.mkfifo(ws / "pipe")
    with pytest.raises(handover.HandoverError, match=r"pipe in the workspace is a link or a special file"):
        handover.contents(ws)


def test_a_copy_that_cannot_be_written_deletes_nothing(home: Path, ws: Path, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "a.md"

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(zipfile.ZipFile, "write", full)
        with pytest.raises(offboard.OffboardError, match=r"could not write the company's copy.*No space left"):
            offboard.offboard_company(home, CID, workspace=ws, breakdown_path=out, today=TODAY)
    with monkeypatch.context() as m:
        m.setattr(zipfile.ZipFile, "testzip", lambda _self: "x/client.json")
        with pytest.raises(offboard.OffboardError, match=r"client.json did not read back as written"):
            offboard.offboard_company(home, CID, workspace=ws, breakdown_path=out, today=TODAY)
    assert ws.exists() and not list(tmp_path.glob("*.zip")) and not list(tmp_path.glob(".*.tmp"))
    # A retry once the cause is gone finishes the job.
    offboard.offboard_company(home, CID, workspace=ws, breakdown_path=out, today=TODAY)
    assert not ws.exists() and (tmp_path / "a-workspace.zip").is_file()


def test_broken_history_stops_with_what_to_do_and_files_alone_still_work(ws: Path, tmp_path: Path) -> None:
    shutil.rmtree(ws / ".git" / "objects")
    (ws / ".git" / "objects").mkdir()
    target = tmp_path / "copy.zip"
    with pytest.raises(handover.HandoverError, match=r"move .*\.git somewhere safe to hand over the files without it"):
        handover.write(ws, target)
    assert not target.exists()
    (ws / ".git").rename(tmp_path / "old-git")
    assert handover.write(ws, target) == []
    assert "client.json" in _names(target) and "history.bundle" not in _names(target)


def test_a_folder_that_cannot_be_read_is_an_error_not_a_gap(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.scandir

    def scandir(path: object = ".") -> object:
        if str(path).endswith("decisions"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)  # type: ignore[call-overload]

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(PermissionError):
        handover.contents(ws)
    with pytest.raises(offboard.OffboardError, match=r"cannot copy the workspace"):
        offboard.workspace_warnings(ws)


def test_what_is_left_out_matches_the_workspaces_gitignore() -> None:
    """Every rule in the template's .gitignore is one the copy knows, so nothing is dropped without being named."""
    lines = (TEMPLATES / "client-repo" / ".gitignore").read_text().splitlines()
    ignored = {line.strip().rstrip("/") for line in lines if line.strip() and not line.startswith("#")}
    assert ignored == set(handover.LOCAL_ONLY) | set(handover.JUNK) | (handover.NOT_THE_COMPANYS - {".git"})


def test_the_first_step_never_overwrites_an_earlier_copy(home: Path, ws: Path, tmp_path: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    args = ["breakdown", "--review", str(home), "--client-id", CID, "--workspace", str(ws),
            "--breakdown", str(tmp_path / "a.md")]
    assert offboard.company_main(args) == 0
    (tmp_path / "a-workspace.zip").write_bytes(b"an earlier company's only copy")
    assert offboard.company_main(args) == 2
    assert "may be a company's only copy" in capsys.readouterr().err
    assert (tmp_path / "a-workspace.zip").read_bytes() == b"an earlier company's only copy"


def test_offboarding_stopped_part_way_can_always_be_finished(home: Path, ws: Path, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop at the release, then half-way through deleting the workspace: each retry works and tells the truth."""
    from test_bootstrap import _seed_lessons

    _seed_lessons(home)
    experiment(home, CID, MEDIUM_WIN)
    (ws / "leads.csv").write_text("email\n")
    test_id = next((ws / "decisions").glob("*.md")).stem.split("-", 3)[-1]
    real_release, real_rmtree = offboard.release.release, shutil.rmtree

    def disk_full(*_: object, **__: object) -> None:
        raise OSError("disk full")

    def half_deleted(path: Path, *_: object, **__: object) -> None:
        if not Path(path).name.startswith(".offboarding-"):
            return real_rmtree(path)  # the copy's own scratch folder
        (Path(path) / "client.json").unlink()
        raise PermissionError("locked file")

    monkeypatch.setattr(offboard.release, "release", disk_full)
    first = tmp_path / "1.md"
    with pytest.raises(OSError, match="disk full"):
        offboard.offboard_company(home, CID, workspace=ws, breakdown_path=first, today=TODAY)
    text = first.read_text()
    assert "of your results" in text and "move out any you want before it finishes" in text and ws.exists()

    monkeypatch.setattr(offboard.release, "release", real_release)
    monkeypatch.setattr(offboard.shutil, "rmtree", half_deleted)
    second = tmp_path / "2.md"
    with pytest.raises(OSError, match="locked file"):
        offboard.offboard_company(home, CID, workspace=ws, breakdown_path=second, today=TODAY)
    text = second.read_text()
    assert "An earlier offboarding run already removed" in text and "nothing from your company" not in text
    assert "## Tests run for you" in text and test_id in text  # still there, so still listed and copied
    assert "client.json" in _names(tmp_path / "2-workspace.zip") and not ws.exists()
    assert not _git(home, "status", "--porcelain", "clients")  # what is left is never committed

    monkeypatch.setattr(offboard.shutil, "rmtree", real_rmtree)
    third = tmp_path / "3.md"
    receipt = offboard.offboard_company(home, CID, workspace=ws, breakdown_path=third, today=TODAY)
    text = third.read_text()
    assert receipt["workspace_deleted"] and not [p for p in ws.parent.iterdir() if CID in p.name]
    assert "An earlier offboarding run already removed" in text and "Offboarding is complete." in text
    assert "nothing from your company" not in text and not (tmp_path / "3-workspace.zip").exists()
