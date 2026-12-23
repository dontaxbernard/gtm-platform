"""Diff isolation, JSONL export and the migrations scaffold."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_bootstrap import COMPANIES, SALT, doc
from test_friday_prep import MEDIUM_WIN, experiment

from gtm.brain import maintenance
from gtm.core.util import read_frontmatter, read_json, render_frontmatter
from gtm.setup import bootstrap, registry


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
    review = bootstrap.create_review(tmp_path / "gtm-review", use_git=True)
    bootstrap.create_shared(review / "shared", use_git=True)
    for cid in COMPANIES:
        bootstrap.create_client(
            review / "clients" / f"gtm-client-{cid}", doc(cid), shared_src=review / "shared", use_git=True
        )
        bootstrap.register(review, doc(cid), repo=f"example-org/gtm-client-{cid}", salt=SALT, share_lessons=True)
    return review


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout.strip()


def commit(path: Path, message: str) -> None:
    git(path, "add", "-A")
    git(path, "commit", "-q", "--no-verify", "-m", message)


def test_shared_brain_changes_stay_in_their_lane(home: Path) -> None:
    shared = home / "shared"
    reg = registry.load(home)
    base = git(shared, "rev-parse", "HEAD")
    (shared / "review-log" / "2026-12-04.md").write_text("# Weekly review\n\nNothing named.\n")
    commit(shared, "review log")
    assert maintenance.check_diff_isolation(shared, base, reg) == []
    (shared / "review-log" / "2026-12-05.md").write_text("# Weekly review\n\nLedgerly did well.\n")
    (shared / "decisions").mkdir()
    (shared / "decisions" / "x.md").write_text("x\n")
    commit(shared, "leak")
    patterns = read_json(shared / "taxonomy" / "patterns.json")
    patterns["families"]["angle"]["keys"]["new_key"] = "A new angle"
    (shared / "taxonomy" / "patterns.json").write_text(json.dumps(patterns))
    (shared / "README.md").write_text("changed with the taxonomy\n")
    commit(shared, "taxonomy and more")
    problems = maintenance.check_diff_isolation(shared, base, reg)
    assert any("decisions/x.md: not shared-brain content" in p for p in problems)
    assert any("review-log/2026-12-05.md:3: names a registered company ('Ledgerly')" in p for p in problems)
    assert any("changes the taxonomy together with other files" in p for p in problems)


def test_company_workspace_may_not_name_another_company(home: Path) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    reg = registry.load(home)
    base = git(ws, "rev-parse", "HEAD")
    (ws / "context" / "notes.md").write_text("# Notes\n\nNorthwind Pay is us. We beat Carewell Clinics last year.\n")
    commit(ws, "notes")
    problems = maintenance.check_diff_isolation(ws, base, reg)
    assert problems == ["context/notes.md:3: names a registered company ('Carewell Clinics')"]


def test_isolation_cli(home: Path, capsys: Any) -> None:
    shared = home / "shared"
    reg = home / "registry" / "clients.json"
    assert maintenance.isolation_main(["--root", str(shared), "--base", "HEAD", "--registry", str(reg)]) == 0
    assert maintenance.isolation_main(["--root", str(shared), "--base", "no-such-ref"]) == 2
    assert maintenance.isolation_main(["--root", str(home), "--base", "HEAD"]) == 2
    assert "neither" in capsys.readouterr().err


def test_export_jsonl(home: Path, tmp_path: Path, capsys: Any) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    dec = experiment(home, "northwind-pay", MEDIUM_WIN)
    rows = [json.loads(line) for line in maintenance.export_jsonl(ws).splitlines()]
    assert [r["kind"] for r in rows] == ["decision", "snapshot"] and rows[0]["id"] == dec
    assert rows[0]["results"]["outcome"] == "win"
    out = tmp_path / "out.jsonl"
    assert maintenance.export_main(["--root", str(ws), "--out", str(out)]) == 0
    assert out.read_text() == maintenance.export_jsonl(ws)
    assert maintenance.export_main(["--root", str(home / "shared")]) == 0
    assert capsys.readouterr().out == ""  # an empty brain exports nothing
    assert maintenance.export_main(["--root", str(home)]) == 1


def test_migrations_scaffold(home: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    dec = experiment(home, "northwind-pay", MEDIUM_WIN)
    assert (
        maintenance.migrate(ws) == [] and maintenance.migrate(home / "shared") == [] and maintenance.migrate(home) == []
    )
    assert maintenance.migrate_main(["--root", str(ws)]) == 0
    assert json.loads(capsys.readouterr().out)["up_to_date"] is True

    # Pretend decisions moved to schema 2, which renames `rationale` to `why`... and then back, so it validates.
    path = next((ws / "decisions").glob("*.md"))
    monkeypatch.setitem(maintenance.CURRENT, "decision", 2)
    with pytest.raises(maintenance.MaintenanceError, match="no migration for decision from schema_version 1"):
        maintenance.migrate(ws)

    def to_v2(d: dict[str, Any]) -> dict[str, Any]:
        return {**d, "rationale": d.get("rationale") or "migrated"}

    monkeypatch.setitem(maintenance.MIGRATIONS, ("decision", 1), to_v2)
    monkeypatch.setattr(maintenance, "schema_validate", lambda kind, data: [])
    planned = maintenance.migrate(ws)
    assert planned == [{"path": f"decisions/{path.name}", "steps": ["decision v1 -> v2"]}]
    assert read_frontmatter(path)[0]["schema_version"] == 1  # only reported
    assert maintenance.migrate_main(["--root", str(ws)]) == 3
    assert maintenance.migrate_main(["--root", str(ws), "--apply"]) == 0
    data = read_frontmatter(path)[0]
    assert data["schema_version"] == 2 and data["rationale"] == "migrated" and data["id"] == dec
    # A file from a newer platform stops the run.
    monkeypatch.setitem(maintenance.CURRENT, "decision", 1)
    with pytest.raises(maintenance.MaintenanceError, match="newer than this platform"):
        maintenance.migrate(ws)
    assert maintenance.migrate_main(["--root", str(ws)]) == 1


def test_invalid_after_migration_is_refused(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shared = home / "shared"
    lesson_path = shared / "lessons" / "les-20261204-x-abcd.md"
    lesson_path.write_text(render_frontmatter({"schema_version": 1, "id": "les-20261204-x-abcd"}, "\n"))
    monkeypatch.setitem(maintenance.CURRENT, "lesson", 2)
    monkeypatch.setitem(maintenance.MIGRATIONS, ("lesson", 1), lambda d: d)
    with pytest.raises(maintenance.MaintenanceError, match="invalid after migrating"):
        maintenance.migrate(shared)


def test_schedule_module(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    from gtm.digest import schedule

    calls: list[list[str]] = []
    tab = {"text": ""}

    class Done:
        def __init__(self, rc: int = 0, out: str = "") -> None:
            self.returncode, self.stdout, self.stderr = rc, out, "boom"

    def fake_run(cmd: list[str], stdin: str | None = None) -> Done:
        calls.append(cmd)
        if cmd[:2] == ["crontab", "-l"]:
            return Done(0 if tab["text"] else 1, tab["text"])
        if cmd[:2] == ["crontab", "-"]:
            tab["text"] = stdin or ""
        return Done()

    monkeypatch.setattr(schedule, "_run", fake_run)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GTM_SCHEDULE_BACKEND", "cron")
    shared = home / "shared"
    out = schedule.install(Path("/opt/gtm/cli/gtm"), tmp_path / "gtm", shared)
    assert out["when"] == "Fridays at 12:00" and "/opt/gtm/cli/gtm loop" in tab["text"]
    assert schedule.show()["scheduled"] and schedule.remove()["removed"] and tab["text"] == ""
    assert schedule.remove()["removed"] is False
    monkeypatch.setenv("GTM_SCHEDULE_BACKEND", "launchd")
    assert schedule.install(Path("/opt/gtm/cli/gtm"), tmp_path / "gtm", shared)["backend"] == "launchd"
    assert schedule.show()["when"] == "Fridays at 12:00" and schedule.remove()["removed"]
    assert schedule.main(["show"]) == 0 and json.loads(capsys.readouterr().out)["scheduled"] is False
    assert schedule.main(["install"]) == 1
    config = read_json(shared / "config" / "gtm.json")
    config["review_local_time"] = "1pm"
    (shared / "config" / "gtm.json").write_text(json.dumps(config))
    with pytest.raises(schedule.ScheduleError, match="HH:MM"):
        schedule.when(shared)
    config["review_local_time"] = "25:00"
    (shared / "config" / "gtm.json").write_text(json.dumps(config))
    with pytest.raises(schedule.ScheduleError, match="not valid"):
        schedule.when(shared)
    monkeypatch.delenv("GTM_SCHEDULE_BACKEND")
    assert schedule.backend() in {"launchd", "cron"}


def test_release_main(home: Path, capsys: Any) -> None:
    from gtm.brain import release

    shared = home / "shared"
    reg = str(home / "registry" / "clients.json")
    assert release.main(["minor", "--shared", str(shared), "--registry", reg, "--note", "Test."]) == 0
    assert json.loads(capsys.readouterr().out)["tag"] == "v1.1.0"
    git(shared, "checkout", "-q", "-b", "friday-review/2026-12-04")
    assert release.main(["--shared", str(shared)]) == 1 and "accept it" in capsys.readouterr().err
    assert release.main(["--shared", str(home)]) == 1


def test_digest_workflow_template_is_pinned_and_read_only() -> None:
    import re

    import yaml

    path = Path(__file__).resolve().parent.parent / "templates" / "github" / "shared-brain-digest.yml"
    text = path.read_text()
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    uses = re.findall(r"uses: (\S+)", text)
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)
    step = workflow["jobs"]["digest"]["steps"][1]["with"]
    assert step["anthropic_api_key"] == "${{ secrets.ANTHROPIC_API_KEY }}"
    assert "Write" not in step["claude_args"] and "Edit" not in step["claude_args"]


def test_isolation_edge_cases(home: Path, capsys: Any) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    reg = home / "registry" / "clients.json"
    base = git(ws, "rev-parse", "HEAD")
    (ws / "context" / "icp.md").unlink()  # a deleted file has nothing to scan
    (ws / "context" / "notes.md").write_text("# Notes\n\nWe beat Carewell Clinics last year.\n")
    commit(ws, "notes")
    assert maintenance.isolation_main(["--root", str(ws), "--base", base, "--registry", str(reg)]) == 1
    assert "names a registered company" in capsys.readouterr().out


def test_export_a_shared_brain_with_entries(home: Path) -> None:
    shared = home / "shared"
    (shared / "lessons" / "les-x.md").write_text(render_frontmatter({"schema_version": 1, "id": "les-x"}, "\n"))
    (shared / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    (shared / "playbooks" / "email" / "pb.yaml").write_text("id: pb-x\n")
    kinds = [json.loads(line)["kind"] for line in maintenance.export_jsonl(shared).splitlines()]
    assert kinds == ["lesson", "playbook"]


def test_migrate_yaml_json_and_missing_files(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    experiment(home, "northwind-pay", MEDIUM_WIN)
    (ws / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    (ws / "playbooks" / "email" / "pb.yaml").write_text("schema_version: 1\nid: pb-x\n")
    for kind in ("playbook", "snapshot"):
        monkeypatch.setitem(maintenance.CURRENT, kind, 2)
        monkeypatch.setitem(maintenance.MIGRATIONS, (kind, 1), lambda d: d)
    monkeypatch.setattr(maintenance, "schema_validate", lambda kind, data: [])
    done = maintenance.migrate(ws, apply=True)
    assert {d["steps"][0].split()[0] for d in done} == {"playbook", "snapshot"}
    assert "schema_version: 2" in (ws / "playbooks" / "email" / "pb.yaml").read_text()
    assert maintenance.migrate(tmp_path) == []  # not a gtm repository: nothing to migrate
    review = tmp_path / "review"
    (review / "clients").mkdir(parents=True)
    (review / "shared").mkdir()
    assert maintenance.migrate(review) == []  # no registry file yet


def test_schedule_edge_cases(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gtm.digest import schedule

    assert schedule._run(["true"]).returncode == 0
    state = {"tab": "MAILTO=me\n", "fail": ""}

    class Done:
        def __init__(self, rc: int = 0, out: str = "") -> None:
            self.returncode, self.stdout, self.stderr = rc, out, "boom"

    def fake_run(cmd: list[str], stdin: str | None = None) -> Done:
        if cmd[0] == state["fail"] and cmd[1] in ("-", "bootstrap"):
            return Done(1)
        if cmd[:2] == ["crontab", "-l"]:
            return Done(0, state["tab"])
        if cmd[:2] == ["crontab", "-"]:
            state["tab"] = stdin or ""
        return Done()

    monkeypatch.setattr(schedule, "_run", fake_run)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GTM_REVIEW_DIR", str(home))
    monkeypatch.setenv("GTM_SCHEDULE_BACKEND", "cron")
    shared = home / "shared"
    config = read_json(shared / "config" / "gtm.json")
    config["review_local_time"] = "00:30"
    (shared / "config" / "gtm.json").write_text(json.dumps(config))
    assert schedule.job_time(shared) == (4, 23, 30)  # a Friday 00:30 review runs the loop Thursday 23:30
    assert schedule.show()["scheduled"] is False
    args = ["install", "--gtm", "/opt/gtm/cli/gtm", "--gtm-home", str(tmp_path / "gtm"), "--shared", str(shared)]
    assert schedule.main(args) == 0
    assert state["tab"].startswith("MAILTO=me\n") and "GTM_REVIEW_DIR=" in state["tab"]
    assert schedule.main(["remove"]) == 0 and state["tab"] == "MAILTO=me\n"
    state["fail"] = "crontab"
    with pytest.raises(schedule.ScheduleError, match="crontab could not be updated"):
        schedule.install(Path("/opt/gtm/cli/gtm"), tmp_path / "gtm", shared)
    monkeypatch.setenv("GTM_SCHEDULE_BACKEND", "launchd")
    assert schedule.remove() == {"backend": "launchd", "removed": False}
    state["fail"] = "launchctl"
    with pytest.raises(schedule.ScheduleError, match="launchctl could not load"):
        schedule.install(Path("/opt/gtm/cli/gtm"), tmp_path / "gtm", shared)


def test_release_refuses_a_loose_folder_and_an_invalid_brain(home: Path, tmp_path: Path, capsys: Any) -> None:
    from gtm.brain import release

    loose = tmp_path / "loose"
    loose.mkdir()
    assert release.main(["--shared", str(loose)]) == 1 and "not a git repository" in capsys.readouterr().err
    shared = home / "shared"
    (shared / "lessons" / "les-bad.md").write_text(render_frontmatter({"schema_version": 1, "id": "les-bad"}, "\n"))
    commit(shared, "bad lesson")
    assert release.main(["--shared", str(shared)]) == 1 and "does not validate" in capsys.readouterr().err


def test_a_linux_computer_without_cron_is_told_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gtm.digest import schedule

    monkeypatch.setattr(schedule, "backend", lambda: "cron")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert schedule.remove() == {"backend": "cron", "removed": False}
    assert schedule.show()["scheduled"] is False
    assert schedule._run(["crontab", "-"], "x").stderr == "crontab is not installed (on Linux, install cron)"
