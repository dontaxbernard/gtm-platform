"""Templates, bootstrap, registry, releases and whole-company offboarding (spec §1-2, §9.4; D16)."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from test_offboard import ev, lesson

from gtm.brain import index as gindex
from gtm.brain import release
from gtm.core.util import read_frontmatter, render_frontmatter
from gtm.offboarding import claude_history, offboard
from gtm.safety import anonymize
from gtm.safety.validation import validate_repo
from gtm.setup import bootstrap, registry

SALT = "test-salt-not-secret"
TODAY = date(2026, 12, 4)
NOW_TS = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)
COMPANIES = {
    "northwind-pay": ("Northwind Pay", ["northwind-pay.test"], ["fintech"]),
    "ledgerly": ("Ledgerly", ["ledgerly.test"], ["fintech"]),
    "carewell-clinics": ("Carewell Clinics", ["carewell.test"], ["healthtech"]),
}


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


def doc(cid: str) -> dict[str, Any]:
    name, domains, verticals = COMPANIES[cid]
    return bootstrap.client_document(
        cid,
        name,
        secret_ref=f"keychain:gtm-sending-{cid}",
        owners=["@alex-operator"],
        domains=domains,
        verticals=verticals,
        personas=["VP Engineering"],
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A personal home with a git shared brain and three registered company workspaces."""
    review = bootstrap.create_review(tmp_path / "gtm-review", use_git=True)
    bootstrap.create_shared(review / "shared", use_git=True)
    for cid in COMPANIES:
        bootstrap.create_client(
            review / "clients" / f"gtm-client-{cid}", doc(cid), shared_src=review / "shared", use_git=True
        )
        bootstrap.register(
            review, doc(cid), repo=f"example-org/gtm-client-{cid}", salt=SALT, share_lessons=cid == "ledgerly"
        )
    return review


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout.strip()


def ref(cid: str) -> str:
    return anonymize.client_ref(cid, SALT)


# --------------------------------------------------------------------------- #
# Templates and bootstrap
# --------------------------------------------------------------------------- #


def test_templates_validate_and_review_workspace_is_clean(home: Path) -> None:
    assert validate_repo(home) == []
    shared = home / "shared"
    assert (shared / "VERSION").read_text().strip() == "1.0.0" and git(shared, "tag") == "v1.0.0"
    frameworks = {p.stem for p in (shared / "frameworks").glob("*.md")}
    assert frameworks == {"icp-rubric", "offer-messaging-matrix", "measurement-standard", "outbound-compliance"}
    families = json.loads((shared / "taxonomy" / "patterns.json").read_text())["families"]
    assert len(families) == 10 and all(3 <= len(f["keys"]) <= 8 for f in families.values())
    assert "not legal advice" in (shared / "frameworks" / "outbound-compliance.md").read_text()
    # Nothing of a company or of the brain is ever committed to the personal home.
    assert git(home, "ls-files").splitlines() == [
        ".githooks/pre-commit",
        ".gitignore",
        "README.md",
        "offboarding/.gitkeep",
        "registry/clients.json",
    ]
    assert git(home, "config", "core.hooksPath") == ".githooks"


def test_failed_create_leaves_no_half_made_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_identity(path: Path, message: str, *, hooks: bool = True) -> None:
        raise bootstrap.BootstrapError("git commit failed: Author identity unknown")

    monkeypatch.setattr(bootstrap, "init_repo", no_identity)
    for create in (bootstrap.create_review, bootstrap.create_shared):
        dest = tmp_path / create.__name__
        with pytest.raises(bootstrap.BootstrapError, match="identity unknown"):
            create(dest, use_git=True)
        assert not dest.exists()  # nothing left behind, so running setup again starts clean
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(bootstrap.BootstrapError):
        bootstrap.create_review(empty, use_git=True)
    assert not empty.exists()
    # A folder that already held something is never removed, even when the create fails.
    full = tmp_path / "full"
    full.mkdir()
    (full / "mine.txt").write_text("keep")
    with pytest.raises(bootstrap.BootstrapError, match="not empty"):
        bootstrap.create_review(full, use_git=True)
    assert (full / "mine.txt").read_text() == "keep" and sorted(p.name for p in full.iterdir()) == ["mine.txt"]


def test_client_workspace(home: Path) -> None:
    ws = home / "clients" / "gtm-client-northwind-pay"
    tracked = git(ws, "ls-files").splitlines()
    assert (
        "client.json" in tracked and "SHARED_VERSION" in tracked and not any(t.startswith("shared/") for t in tracked)
    )
    assert (ws / "SHARED_VERSION").read_text().strip() == "1.0.0"
    assert git(ws / "shared", "describe", "--tags") == "v1.0.0"
    assert "Northwind Pay" in (ws / "CLAUDE.md").read_text() and "{{" not in (ws / "CLAUDE.md").read_text()
    assert json.loads((ws / ".claude" / "settings.json").read_text())["enabledPlugins"] == {"gtm@gtm-platform": True}
    assert gindex.is_fresh(ws) and validate_repo(ws) == []


def test_registry_entries(home: Path) -> None:
    entry = registry.get(home, "ledgerly")
    assert entry is not None and entry["client_ref"] == ref("ledgerly") and entry["share_lessons"] is True
    assert registry.get(home, "northwind-pay")["share_lessons"] is False  # type: ignore[index]
    assert registry.ids(home) == list(COMPANIES)
    with pytest.raises(registry.RegistryError, match="already registered"):
        bootstrap.register(home, doc("ledgerly"), repo="example-org/gtm-client-ledgerly", salt=SALT)
    with pytest.raises(registry.RegistryError, match="not in"):
        registry.update(home, "nobody", status="inactive")
    with pytest.raises(registry.RegistryError, match="would be invalid"):
        registry.update(home, "ledgerly", status="gone")
    # Onboarding an offboarded company again keeps its old names on the denylist and nothing else.
    registry.update(home, "ledgerly", status="inactive", sending_key_removed_on="2026-12-01")
    again = bootstrap.register(
        home, {**doc("ledgerly"), "domains": ["ledgerly-new.test"]}, repo="example-org/gtm-client-ledgerly", salt=SALT
    )
    assert again["status"] == "active" and again["domains"] == ["ledgerly-new.test", "ledgerly.test"]
    # A clean start: a new code, the old one listed as departed, and no old key record.
    assert again["client_ref"] != ref("ledgerly") and again["former_refs"] == [ref("ledgerly")]
    assert "sending_key_removed_on" not in again and again["onboarded_at"]
    registry.update(home, "ledgerly", status="inactive")
    third = registry.add(home, {**again, "status": "active"}, now=NOW_TS)
    assert third["client_ref"] not in {ref("ledgerly"), again["client_ref"]}
    assert third["former_refs"] == sorted([ref("ledgerly"), again["client_ref"]]) and third["onboarded_at"] == "2026-12-04T15:30:00Z"
    # A code the entry brings that no company has had is kept as it is.
    registry.update(home, "ledgerly", status="inactive")
    fourth = registry.add(home, {**third, "status": "active", "client_ref": "c-0123abcd"}, now=NOW_TS)
    assert fourth["client_ref"] == "c-0123abcd" and len(fourth["former_refs"]) == 3
    # An entry that brings no code (and an old one that had none) gets a fresh one.
    registry.update(home, "carewell-clinics", status="inactive")
    data = registry.load(home)
    old_carewell = next(e for e in data["clients"] if e["id"] == "carewell-clinics")
    old_carewell.pop("client_ref")
    registry.save(home, data)
    fresh = {k: v for k, v in old_carewell.items() if k != "client_ref"}
    fifth = registry.add(home, {**fresh, "status": "active"}, now=NOW_TS)
    assert fifth["client_ref"].startswith("c-") and fifth["former_refs"] == []


def test_bootstrap_errors(tmp_path: Path) -> None:
    with pytest.raises(bootstrap.BootstrapError, match="invalid company id"):
        bootstrap.client_document("Bad_Id", "X", secret_ref="env:X", owners=["@a"])
    with pytest.raises(bootstrap.BootstrapError, match="secret_ref"):
        bootstrap.client_document("acme", "Acme", secret_ref="sk_live_abcdef", owners=["@a"])
    with pytest.raises(bootstrap.BootstrapError, match=r"client\.json would be invalid"):
        bootstrap.client_document("acme", "Acme", secret_ref="env:X", owners=["not-a-handle"])
    with pytest.raises(bootstrap.BootstrapError, match="not a semantic version"):
        bootstrap.create_shared(tmp_path / "s", version="one")
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_text("x")
    with pytest.raises(bootstrap.BootstrapError, match="not empty"):
        bootstrap.create_review(tmp_path / "full")
    plain = bootstrap.create_shared(tmp_path / "plain")  # no git: copied, not cloned
    with pytest.raises(bootstrap.BootstrapError, match="no release tags"):
        bootstrap.install_shared_copy(tmp_path, bootstrap.create_review(tmp_path / "r", use_git=True))
    ws = bootstrap.create_client(tmp_path / "ws", doc("ledgerly"), shared_src=plain)
    assert (ws / "SHARED_VERSION").read_text().strip() == "1.0.0" and not (ws / "shared" / ".git").exists()
    # A denylisted term in the new workspace fails validation at creation time.
    with pytest.raises(bootstrap.BootstrapError, match="validation failed"):
        bootstrap.create_client(tmp_path / "ws2", doc("carewell-clinics"), denylist=["Competitors"])


def test_sync_and_release(home: Path) -> None:
    shared = home / "shared"
    ws = home / "clients" / "gtm-client-ledgerly"
    assert release.next_version("1.2.3", "major") == "2.0.0" and release.next_version("1.2.3", "minor") == "1.3.0"
    with pytest.raises(release.ReleaseError):
        release.next_version("1.2", "patch")
    new = release.release(shared, "minor", ["Seeded a lesson."], TODAY)
    assert new == "1.1.0" and "v1.1.0" in git(shared, "tag").splitlines()
    assert (shared / "CHANGELOG.md").read_text().index("## 1.1.0 (2026-12-04)") < (
        shared / "CHANGELOG.md"
    ).read_text().index("## 1.0.0")
    assert bootstrap.install_shared_copy(ws, shared) == "1.1.0"
    assert (ws / "SHARED_VERSION").read_text().strip() == "1.1.0" and (
        ws / "shared" / "VERSION"
    ).read_text().strip() == "1.1.0"
    assert bootstrap.install_shared_copy(ws, shared, "1.0.0") == "1.0.0"
    (shared / "VERSION").write_text("banana\n")
    with pytest.raises(release.ReleaseError):
        release.current_version(shared)


def test_bootstrap_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    assert bootstrap.main(["review", str(tmp_path / "r"), "--git"]) == 0
    assert bootstrap.main(["shared", str(tmp_path / "r" / "shared"), "--git"]) == 0
    reg = tmp_path / "r" / "registry" / "clients.json"
    args = [
        "client",
        str(tmp_path / "ws"),
        "--id",
        "acme-health",
        "--name",
        "Acme Health",
        "--owner",
        "@alex",
        "--secret-ref",
        "keychain:gtm-sending-acme-health",
        "--domain",
        "acmehealth.test,acme.test",
        "--vertical",
        "healthtech",
        "--shared",
        str(tmp_path / "r" / "shared"),
        "--registry",
        str(reg),
        "--git",
    ]
    assert bootstrap.main(args) == 0
    data = json.loads((tmp_path / "ws" / "client.json").read_text())
    assert data["domains"] == ["acme.test", "acmehealth.test"] and data["segment"]["verticals"] == ["healthtech"]
    monkeypatch.setenv("GTM_REF_SALT", SALT)
    capsys.readouterr()
    assert (
        bootstrap.main(
            [
                "register",
                str(tmp_path / "r"),
                "--workspace",
                str(tmp_path / "ws"),
                "--repo",
                "acme/gtm-client-acme-health",
            ]
        )
        == 0
    )
    assert capsys.readouterr().out.strip() == ref("acme-health")
    assert bootstrap.main(["sync", str(tmp_path / "ws"), "--shared", str(tmp_path / "r" / "shared")]) == 0
    monkeypatch.delenv("GTM_REF_SALT")
    assert (
        bootstrap.main(
            [
                "register",
                str(tmp_path / "r"),
                "--workspace",
                str(tmp_path / "ws"),
                "--repo",
                "acme/gtm-client-acme-health",
            ]
        )
        == 2
    )  # no salt


def test_rehired_company_is_not_blocked_by_its_old_names(tmp_path: Path, capsys: Any) -> None:
    assert bootstrap.main(["shared", str(tmp_path / "shared"), "--git"]) == 0
    old = {"id": "quarry-bay", "display_name": "Quarry Bay", "aliases": ["Quarry Bay Data"], "domains": ["qb.test"],
           "status": "active"}  # fmt: skip
    reg = tmp_path / "clients.json"
    reg.write_text(json.dumps({"clients": [old]}))
    base = ["client", "--id", "quarry-bay", "--name", "Quarry Bay", "--owner", "@alex", "--secret-ref", "env:QB_KEY",
            "--domain", "qb.test", "--shared", str(tmp_path / "shared"), "--registry", str(reg)]  # fmt: skip
    # Still active: nothing is merged, so its live names stay blocked (and register would refuse it anyway).
    assert bootstrap.main([base[0], str(tmp_path / "live"), *base[1:], "--alias", "Quarry Bay Data Co"]) == 2
    # Offboarded, then onboarded again without the old alias: its own old entry is not another company.
    reg.write_text(json.dumps({"clients": [{**old, "status": "inactive"}]}))
    capsys.readouterr()
    assert bootstrap.main([base[0], str(tmp_path / "ws"), *base[1:], "--alias", "Quarry Bay Data Co"]) == 0
    assert "kept names from the earlier onboarding: Quarry Bay Data" in capsys.readouterr().err
    assert bootstrap.main([base[0], str(tmp_path / "ws2"), *base[1:], "--alias", "Quarry Bay Data"]) == 0
    assert "kept names" not in capsys.readouterr().err  # nothing new to keep
    assert json.loads((tmp_path / "ws" / "client.json").read_text())["aliases"] == [
        "Quarry Bay Data",
        "Quarry Bay Data Co",
    ]


# --------------------------------------------------------------------------- #
# Whole-company offboarding
# --------------------------------------------------------------------------- #


def _seed_lessons(home: Path) -> None:
    shared = home / "shared"

    def evd(cid: str, lift: float, n: int) -> dict[str, Any]:
        return {**ev(cid, lift, n=n, vertical=COMPANIES[cid][2][0]), "client_ref": ref(cid)}

    (shared / "lessons" / "q.md").write_text(
        render_frontmatter(
            lesson("les-20261128-question-q1q1", "segment", [evd("northwind-pay", 0.5, 1), evd("ledgerly", 0.6, 2)]),
            "\nNotes.\n",
        )
    )
    release.release(shared, "minor", ["Seed lesson."], TODAY)


def test_offboard_company_withdraws_by_default(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_lessons(home)
    ws = home / "clients" / "gtm-client-northwind-pay"
    data = tmp_path / "plugin-data"
    salt_file = data / "ref-salt"
    (data / "workflow").mkdir(parents=True)
    (data / "nudge").mkdir()
    salt_file.write_text("local-install-salt\n")
    local = anonymize.client_ref("northwind-pay", "local-install-salt")
    (data / "workflow" / f"{local}.json").write_text("{}")
    (data / "nudge" / f"{local}.json").write_text("{}")
    (data / "audit").mkdir()
    other_line = json.dumps({"client_ref": "c-99999999", "tool": "Read"})
    (data / "audit" / "2026-12.jsonl").write_text(
        json.dumps({"client_ref": local, "tool": "Bash"}) + "\n" + other_line + "\n"
    )
    leftover = offboard.sending.capture_root("northwind-pay")
    leftover.mkdir(parents=True)
    (leftover / f"{'0' * 64}.json").write_text("{}")
    plan = offboard.plan_company(home, "northwind-pay", ws)
    assert plan["secret_ref"] == "keychain:gtm-sending-northwind-pay" and plan["client_ref"] == ref("northwind-pay")
    assert plan["warnings"] == [
        "the workspace has no upstream on the company's GitHub, so its history exists only here and in the copy this "
        "writes for them"
    ]

    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    transcripts = config / "projects" / claude_history.encode(os.path.realpath(ws))
    transcripts.mkdir(parents=True)
    (transcripts / "abc.jsonl").write_text(json.dumps({"cwd": os.path.realpath(ws)}) + "\n")
    (transcripts.parent / (transcripts.name + "-old")).mkdir()
    (transcripts.parent / (transcripts.name + "-old") / "def.jsonl").write_text('{"message": "no cwd"}\n')
    monkeypatch.setenv("GTM_TEST_PROCESSES", json.dumps([[9, os.path.realpath(ws)]]))
    with pytest.raises(offboard.OffboardError, match="still running inside"):
        offboard.offboard_company(home, "northwind-pay", workspace=ws, plugin_data=data, today=TODAY)
    assert ws.exists() and registry.get(home, "northwind-pay")["status"] != "inactive"  # type: ignore[index]
    monkeypatch.setenv("GTM_TEST_PROCESSES", json.dumps([[9, "/elsewhere"]]))  # running, not in the workspace
    (config / ".claude.json").write_text(json.dumps({"projects": {os.path.realpath(ws): {}}}))
    receipt = offboard.offboard_company(
        home, "northwind-pay", workspace=ws, key_status="removed", plugin_data=data, today=TODAY
    )
    assert receipt["claude_sessions_removed"] == 1 and not transcripts.exists()
    assert receipt["audit_lines_removed"] == 1
    assert (data / "audit" / "2026-12.jsonl").read_text() == other_line + "\n"
    assert receipt["lessons"] == "withdrawn" and receipt["entries_changed"] == 1 and receipt["entries_demoted"] == 1
    assert receipt["shared_brain_version"] == "1.1.1" and receipt["identity_findings_in_shared_brain"] == 0
    assert receipt["workspace_deleted"] and not ws.exists() and receipt["plugin_state_files_removed"] == 3
    assert not leftover.exists()
    lesson_fm = read_frontmatter(home / "shared" / "lessons" / "q.md")[0]
    assert [e["client_ref"] for e in lesson_fm["evidence"]] == [ref("ledgerly")] and lesson_fm["status"] == "candidate"
    assert "v1.1.1" in git(home / "shared", "tag").splitlines() and git(home / "shared", "status", "--porcelain") == ""
    entry = registry.get(home, "northwind-pay")
    assert entry is not None and entry["status"] == "inactive" and entry["share_lessons"] is False
    text = Path(receipt["receipt_path"]).read_text()
    assert "Northwind Pay" in text and "deleted from your keychain" in text and "1 entry changed" in text
    assert "1 session transcript deleted" in text
    assert receipt["claude_sessions_left"] == 1 and receipt["claude_settings_skipped"]
    assert "## Still on this computer" in text and "could not be told apart" in text and "quit every Claude" in text
    assert "## Not touched by this command" in text and "revoke the sending-tool key" in text
    logs = list((home / "shared" / "review-log").glob("offboarding-2026-12-04-*.md"))
    assert len(logs) == 1 and "Northwind" not in logs[0].read_text() and ref("northwind-pay") in logs[0].read_text()
    assert (
        git(home, "status", "--porcelain") == "" and git(home, "log", "-1", "--format=%s") == "offboard: northwind-pay"
    )
    assert validate_repo(home) == []

    # Running it again is safe: nothing left to withdraw or delete.
    again = offboard.offboard_company(home, "northwind-pay", workspace=ws, today=TODAY)
    assert again["entries_changed"] == 0 and not again["workspace_deleted"] and again["shared_brain_version"] == "1.1.1"
    assert "no key on record" in offboard.render_receipt(again)


def test_offboard_rerun_after_a_partial_run_still_releases(home: Path) -> None:
    _seed_lessons(home)
    shared = home / "shared"
    # A previous run withdrew and committed, but stopped before tagging: v1.1.0 still holds the evidence.
    offboard.remove_client(shared, ref("northwind-pay"), TODAY)
    bootstrap.commit_all(shared, "offboard: partial")
    git(shared, "tag", "-a", "v1.1.1", "-m", "made by hand")  # and a hand-made tag is in the way
    registry.update(home, "northwind-pay", sending_key_removed_on="2026-12-03")
    receipt = offboard.offboard_company(home, "northwind-pay", key_status="missing", today=TODAY)
    assert receipt["entries_changed"] == 0
    assert receipt["shared_brain_version"] == "1.1.2" and "v1.1.2" in git(shared, "tag").splitlines()
    assert receipt["sending_key"] == "removed-earlier"
    assert "by an earlier offboarding run" in offboard.render_receipt(receipt)


def test_offboard_rerun_with_uncommitted_changes_releases(home: Path) -> None:
    _seed_lessons(home)
    offboard.remove_client(home / "shared", ref("northwind-pay"), TODAY)  # changed, never committed
    receipt = offboard.offboard_company(home, "northwind-pay", today=TODAY)
    assert receipt["shared_brain_version"] == "1.1.1"
    assert git(home / "shared", "status", "--porcelain") == ""


def test_offboard_finds_the_key_without_the_workspace(home: Path) -> None:
    plan = offboard.plan_company(home, "ledgerly", home / "gone")
    assert plan["secret_ref"] == "keychain:gtm-sending-ledgerly"
    registry.update(home, "ledgerly", secret_ref="op://vault/ledgerly/key")
    assert offboard.plan_company(home, "ledgerly", home / "gone")["secret_ref"] == "op://vault/ledgerly/key"
    assert offboard.company_main(["record-key", "--review", str(home), "--client-id", "ledgerly"]) == 0
    assert (registry.get(home, "ledgerly") or {}).get("sending_key_removed_on")


def test_offboarding_always_withdraws_even_for_a_company_that_shared(home: Path) -> None:
    _seed_lessons(home)
    assert (registry.get(home, "ledgerly") or {})["share_lessons"] is True
    receipt = offboard.offboard_company(home, "ledgerly", key_status="confirmed", today=TODAY)
    assert receipt["lessons"] == "withdrawn" and receipt["entries_changed"] == 1
    evidence = read_frontmatter(home / "shared" / "lessons" / "q.md")[0]["evidence"]
    assert [e["client_ref"] for e in evidence] == [ref("northwind-pay")]  # ledgerly's piece is gone
    text = offboard.render_receipt(receipt)
    assert "withdrawn from the shared brain" in text and "kept in anonymized form" not in text
    assert "you confirmed it with --key-deleted" in text and "not on this computer" in text
    assert "it is the one place that links a code to the company" in text
    assert "NOT COMPLETE" not in text and offboard.complete(receipt)
    with pytest.raises(SystemExit):
        offboard.company_main(["run", "--review", str(home), "--client-id", "ledgerly", "--keep-lessons"])


def test_a_key_copy_left_in_the_keychain_keeps_offboarding_open(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    registry.update(home, "ledgerly", secret_ref="keychain:gtm-sending-key")
    code = offboard.company_main(["run", "--review", str(home), "--client-id", "ledgerly", "--key-status", "left"])
    out = capsys.readouterr().out
    assert code == 3 and out.index("NOT COMPLETE") < out.index("- Company id")
    assert "Action needed" in out and "`gtm-sending-key`" in out and "gtm offboard ledgerly" in out
    assert "a copy you saved by hand is still in your keychain" in out
    # Everything else is done: the company is inactive, and a rerun after deleting the copy is complete.
    assert (registry.get(home, "ledgerly") or {})["status"] == "inactive"
    assert offboard.company_main(["run", "--review", str(home), "--client-id", "ledgerly", "--key-status",
                                  "missing"]) == 0
    assert "NOT COMPLETE" not in capsys.readouterr().out


def test_offboard_company_errors(home: Path, tmp_path: Path) -> None:
    with pytest.raises(offboard.OffboardError, match="not in"):
        offboard.plan_company(home, "nobody")
    with pytest.raises(offboard.OffboardError, match="belongs to 'ledgerly'"):
        offboard.offboard_company(home, "northwind-pay", workspace=home / "clients" / "gtm-client-ledgerly")
    entry = registry.load(home)
    entry["clients"][0].pop("client_ref")
    registry.save(home, entry)
    with pytest.raises(offboard.OffboardError, match="no client_ref"):
        offboard.plan_company(home, "northwind-pay")
    bare = bootstrap.create_review(tmp_path / "bare")
    bootstrap.register(bare, doc("ledgerly"), repo="example-org/gtm-client-ledgerly", salt=SALT)
    with pytest.raises(offboard.OffboardError, match="no shared brain"):
        offboard.offboard_company(bare, "ledgerly")
    ws = home / "clients" / "gtm-client-ledgerly"
    (ws / "context" / "voice.md").write_text("# Voice\n\nPlain.\n")
    warnings = offboard.workspace_warnings(ws)
    assert "uncommitted changes" in warnings[0]
    git(ws, "remote", "add", "origin", str(tmp_path / "remote.git"))
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "remote.git")], check=True)
    git(ws, "push", "-q", "-u", "origin", "main")
    git(ws, "commit", "-q", "--no-verify", "-am", "voice")
    assert offboard.workspace_warnings(ws) == ["the workspace has 1 commit(s) not pushed to the company's repo"]
    # The last session's audit lines are committed first, so the push takes them to the company.
    (ws / "audit" / "2026-12.jsonl").write_text('{"seq":1}\n')  # audit/ comes with the workspace template
    planned = offboard.plan_company(home, "ledgerly", workspace=ws)["warnings"]
    assert planned == ["the workspace has 2 commit(s) not pushed to the company's repo"]
    assert git(ws, "log", "-1", "--format=%s") == "chore: company audit log"
    (ws / "audit" / "2026-12.jsonl").write_text('{"seq":1}\n{"seq":2}\n')
    (ws / ".git" / "index.lock").write_text("")
    stuck = offboard.plan_company(home, "ledgerly", workspace=ws)["warnings"]
    assert "audit log" in stuck[0] and "commit it yourself" in stuck[0]
    (ws / ".git" / "index.lock").unlink()
    assert offboard.workspace_warnings(tmp_path / "missing") == []
    (tmp_path / "loose").mkdir()
    assert "not a git repository" in offboard.workspace_warnings(tmp_path / "loose")[0]


def test_company_main(home: Path, capsys: Any) -> None:
    _seed_lessons(home)
    ws = home / "clients" / "gtm-client-carewell-clinics"
    assert (
        offboard.company_main(
            ["plan", "--review", str(home), "--client-id", "carewell-clinics", "--workspace", str(ws)]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["display_name"] == "Carewell Clinics"
    assert (
        offboard.company_main(
            [
                "run",
                "--review",
                str(home),
                "--client-id",
                "carewell-clinics",
                "--workspace",
                str(ws),
                "--key-status",
                "missing",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "not found in your keychain" in out and "Receipt saved to" in out and not ws.exists()
    assert offboard.company_main(["run", "--review", str(home), "--client-id", "nobody"]) == 2


def test_mcp_config_and_connect(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    cfg = bootstrap.mcp_config("https://mcp.sender.example:8443/v2/mcp", header="X-Token", scheme="Token")
    cli = str(bootstrap.GTM_CLI)
    assert cfg["mcpServers"]["sending"] == {
        "type": "http",
        "url": "https://mcp.sender.example:8443/v2/mcp",
        "headersHelper": f"{cli} mcp-headers X-Token Token",
    }
    assert "GTM_SENDING_KEY" not in json.dumps(cfg)
    for url in ("https://mcp.sender.example/mcp#frag", "https://mcp.sender.example/${GTM_SENDING_KEY}", "ftp://x"):
        with pytest.raises(bootstrap.BootstrapError):
            bootstrap.mcp_config(url)
    with pytest.raises(bootstrap.BootstrapError, match="not a company workspace"):
        bootstrap.connect_sending(tmp_path, "https://mcp.sender.example/mcp")
    (tmp_path / "client.json").write_text("{}")
    path = bootstrap.connect_sending(tmp_path, "https://mcp.sender.example/mcp", scheme="none")
    sending = json.loads(path.read_text())["mcpServers"]["sending"]
    assert sending["headersHelper"] == f"{cli} mcp-headers Authorization none"
    assert bootstrap.main(["connect", str(tmp_path), "--url", "http://insecure.example"]) == 2
    other = {"type": "http", "url": "https://other.example/mcp"}
    path.write_text(json.dumps({"mcpServers": {"other": other, "sending": {}}}))
    bootstrap.connect_sending(tmp_path, "https://mcp.sender.example/v2")
    servers = json.loads(path.read_text())["mcpServers"]
    assert servers["other"] == other and servers["sending"]["url"] == "https://mcp.sender.example/v2"
    for broken in ("{not json", "[]", '{"mcpServers": []}'):
        path.write_text(broken)
        with pytest.raises(bootstrap.BootstrapError):
            bootstrap.connect_sending(tmp_path, "https://mcp.sender.example/v2")


def test_declare_tools(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    doc = bootstrap.client_document(
        "acme", "Acme", secret_ref="keychain:gtm-sending-acme", owners=["@alex-operator"], domains=["acme.test"]
    )
    (ws / "client.json").write_text(json.dumps(doc))
    out = bootstrap.declare_tools(ws, ["list_campaigns"], ["campaign_metrics"])
    assert out == {"read_tools": ["list_campaigns", "campaign_metrics"], "metrics_tools": ["campaign_metrics"]}
    again = bootstrap.declare_tools(ws, ["list_campaigns"], [])
    assert again["read_tools"] == ["list_campaigns", "campaign_metrics"]  # added, never duplicated or removed
    with pytest.raises(bootstrap.BootstrapError, match="credential"):
        bootstrap.declare_tools(ws, ["rotate_api_key"], [])
    with pytest.raises(bootstrap.BootstrapError, match="not a tool name"):
        bootstrap.declare_tools(ws, ["mcp__sending__x y"], [])
    with pytest.raises(bootstrap.BootstrapError, match="not a company workspace"):
        bootstrap.declare_tools(tmp_path, ["a"], [])
    assert bootstrap.main(["tools", str(ws), "--metrics-tool", "report_v2"]) == 0
    assert "report_v2" in json.loads((ws / "client.json").read_text())["connectors"]["sending"]["metrics_tools"]


def test_offboard_without_git_or_local_state(tmp_path: Path) -> None:
    review = bootstrap.create_review(tmp_path / "plain")
    bootstrap.create_shared(review / "shared")
    bootstrap.register(review, doc("ledgerly"), repo="example-org/gtm-client-ledgerly", salt=SALT)
    data = tmp_path / "plugin-data"
    (data / "audit").mkdir(parents=True)
    (data / "ref-salt").write_text("local-install-salt\n")  # refs known, but no state files to delete
    (data / "audit" / "2026-12.jsonl").write_text('not json\n{"client_ref": "c-99999999"}\n')
    receipt = offboard.offboard_company(review, "ledgerly", plugin_data=data, today=TODAY)
    assert receipt["audit_lines_removed"] == 0 and receipt["plugin_state_files_removed"] == 0
    assert (data / "audit" / "2026-12.jsonl").read_text().startswith("not json")
    assert offboard._local_refs(tmp_path / "no-salt-here", "ledgerly") == set()


def test_released_with_a_missing_tag_and_a_pushed_workspace(home: Path, tmp_path: Path) -> None:
    shared = home / "shared"
    _seed_lessons(home)
    git(shared, "tag", "-d", "v1.1.0")
    assert offboard._released_with(shared, ref("ledgerly")) is True
    ws = home / "clients" / "gtm-client-ledgerly"
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "remote.git")], check=True)
    git(ws, "remote", "add", "origin", str(tmp_path / "remote.git"))
    git(ws, "push", "-q", "-u", "origin", "main")
    assert offboard.workspace_warnings(ws) == []


def test_bootstrap_edge_cases(tmp_path: Path) -> None:
    loose = tmp_path / "loose"
    loose.mkdir()
    assert bootstrap.latest_tag(loose) is None
    (loose / "a.txt").write_text("a")
    bootstrap.init_repo(loose, "first", hooks=False)
    assert bootstrap.commit_all(loose, "nothing new") is False
    d = bootstrap.client_document(
        "acme-co", "Acme Co", secret_ref="keychain:gtm-sending-acme-co", owners=["@alex"], offer_type="audit",
        domains=["acme.test"], verticals=["fintech"],
    )  # fmt: skip
    assert d["offer_type"] == "audit"
    del d["connectors"]["sending"]["secret_ref"]
    review = bootstrap.create_review(tmp_path / "r")
    assert "secret_ref" not in bootstrap.register(review, d, repo="example-org/gtm-client-acme-co", salt=SALT)
    with pytest.raises(bootstrap.BootstrapError, match="invalid header"):
        bootstrap.mcp_config("https://mcp.example.test/x", header="bad header")
    with pytest.raises(bootstrap.BootstrapError, match="invalid auth scheme"):
        bootstrap.mcp_config("https://mcp.example.test/x", scheme="two words")


def test_shared_copy_refreshes_and_refuses(tmp_path: Path) -> None:
    plain = bootstrap.create_shared(tmp_path / "plain-shared")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "shared").mkdir()
    (ws / "shared" / "stale.md").write_text("old")
    bootstrap.install_shared_copy(ws, plain)
    assert not (ws / "shared" / "stale.md").exists()
    tagged = bootstrap.create_shared(tmp_path / "git-shared", use_git=True)
    with pytest.raises(bootstrap.BootstrapError, match="not a git clone"):
        bootstrap.install_shared_copy(ws, tagged)


def test_declare_tools_without_metrics_and_on_a_bad_client_json(home: Path) -> None:
    ws = home / "clients" / "gtm-client-ledgerly"
    assert bootstrap.declare_tools(ws, ["list_campaigns"], [])["metrics_tools"] == []
    doc = json.loads((ws / "client.json").read_text())
    doc["status"] = "not-a-status"
    (ws / "client.json").write_text(json.dumps(doc))
    with pytest.raises(bootstrap.BootstrapError):
        bootstrap.declare_tools(ws, ["list_campaigns"], [])


def test_cli_client_without_a_registry(tmp_path: Path) -> None:
    shared = bootstrap.create_shared(tmp_path / "s")
    args = ["client", str(tmp_path / "ws"), "--id", "acme-co", "--name", "Acme Co", "--owner", "@alex",
            "--secret-ref", "keychain:gtm-sending-acme-co", "--domain", "acme.test", "--vertical", "fintech",
            "--shared", str(shared),
            "--registry", str(tmp_path / "missing.json")]  # fmt: skip
    assert bootstrap.main(args) == 0


def test_connect_local_command_keeps_the_key_out_of_config_and_args(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "client.json").write_text("{}")
    bridge = tmp_path / "My Tools" / "sending-bridge"
    bridge.parent.mkdir()
    bridge.write_text("#!/bin/sh\n")
    bridge.chmod(0o755)
    path = bootstrap.connect_sending(ws, str(bridge))
    server = json.loads(path.read_text())["mcpServers"]["sending"]
    # Audit H4: the program is started by `gtm sending-server`, which gives it the key; the session never has it.
    assert server == {"type": "stdio", "command": str(bootstrap.GTM_CLI), "args": ["sending-server", str(bridge)]}
    assert "url" not in server and "headers" not in server and "env" not in server
    assert bootstrap.main(["connect", str(ws), "--url", str(bridge)]) == 0


@pytest.mark.parametrize(
    "name",
    ["bridge --api-key=abc", "bridge?api_key=abc", "${GTM_SENDING_KEY}", "bridge\nX: 1", "'quoted'", "a\\b"],
)
def test_connect_refuses_bad_local_paths_and_writes_nothing(tmp_path: Path, name: str) -> None:
    from gtm.setup import bootstrap

    (tmp_path / "client.json").write_text("{}")
    bridge = tmp_path / name  # a real executable, so only the path rule can refuse it
    bridge.write_text("#!/bin/sh\n")
    bridge.chmod(0o755)
    (tmp_path / "sub").mkdir()
    good = tmp_path / "bridge"
    good.write_text("#!/bin/sh\n")
    good.chmod(0o755)
    before = sorted(p.name for p in tmp_path.iterdir())
    for target in (str(bridge), f"{tmp_path}/sub/../bridge", "relative/bridge"):
        with pytest.raises(bootstrap.BootstrapError):
            bootstrap.connect_sending(tmp_path, target)
    assert sorted(p.name for p in tmp_path.iterdir()) == before and not (tmp_path / ".mcp.json").exists()


def test_connect_local_refuses_missing_or_non_executable_and_header_flags(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    (tmp_path / "client.json").write_text("{}")
    existing = {"mcpServers": {"sending": {"type": "http", "url": "https://mcp.sender.example/mcp"}}}
    (tmp_path / ".mcp.json").write_text(json.dumps(existing))
    plain = tmp_path / "bridge"
    plain.write_text("#!/bin/sh\n")
    plain.chmod(0o644)
    runnable = tmp_path / "runnable"
    runnable.write_text("#!/bin/sh\n")
    runnable.chmod(0o755)
    for target, kwargs in (
        (str(tmp_path / "missing"), {}),
        (str(plain), {}),
        (str(tmp_path), {}),
        (str(runnable), {"header": "X-Api-Key"}),
        (str(runnable), {"scheme": "none"}),
    ):
        with pytest.raises(bootstrap.BootstrapError):
            bootstrap.connect_sending(tmp_path, target, **kwargs)
    assert json.loads((tmp_path / ".mcp.json").read_text()) == existing  # the old connection is untouched


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_connect_refuses_a_local_tool_the_assistant_could_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "client.json").write_text("{}")
    inside = _executable(ws / "tools" / "bridge")
    link = tmp_path / "outside-link"
    link.symlink_to(inside)  # looks outside, runs a file inside
    engine = tmp_path / "engine"
    monkeypatch.setattr(bootstrap, "ENGINE_ROOT", engine)
    in_engine = _executable(engine / "bridge")
    before = {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()}
    for target in (inside, link, in_engine):
        with pytest.raises(bootstrap.BootstrapError, match="where the assistant can edit it"):
            bootstrap.connect_sending(ws, str(target))
    assert {p: p.read_bytes() for p in ws.rglob("*") if p.is_file()} == before and not (ws / ".mcp.json").exists()


def test_connect_stores_the_resolved_path(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "client.json").write_text("{}")
    real = _executable(tmp_path / "tools" / "bridge-1.0")
    link = tmp_path / "bridge"
    link.symlink_to(real)
    path = bootstrap.connect_sending(ws, str(link))
    assert json.loads(path.read_text())["mcpServers"]["sending"]["args"] == ["sending-server", str(real.resolve())]
    bad = tmp_path / "bad"
    bad.symlink_to(_executable(tmp_path / "t$x" / "bridge"))  # a safe-looking link to an unsafe path
    with pytest.raises(bootstrap.BootstrapError, match="may hold only"):
        bootstrap.connect_sending(ws, str(bad))


def test_changing_the_sending_tool_clears_its_declared_reads(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    doc = {"connectors": {"sending": {"secret_ref": "env:KEY", "read_tools": ["a"], "metrics_tools": ["a"]}}}
    (ws / "client.json").write_text(json.dumps(doc))
    bootstrap.connect_sending(ws, "https://mcp.sender.example/mcp")  # first connect: no earlier server
    assert "read_tools" not in json.loads((ws / "client.json").read_text())["connectors"]["sending"]
    doc["connectors"]["sending"] = {"secret_ref": "env:KEY", "read_tools": ["list_campaigns"]}
    (ws / "client.json").write_text(json.dumps(doc))
    bootstrap.connect_sending(ws, "https://mcp.sender.example/mcp", header="X-Api-Key", scheme="none")  # same tool
    assert json.loads((ws / "client.json").read_text())["connectors"]["sending"]["read_tools"] == ["list_campaigns"]
    capsys.readouterr()
    bootstrap.connect_sending(ws, str(_executable(tmp_path / "bridge")))  # another tool
    sending = json.loads((ws / "client.json").read_text())["connectors"]["sending"]
    assert sending == {"secret_ref": "env:KEY"} and "were cleared" in capsys.readouterr().err
    (ws / "client.json").write_text("[]")  # not an object: nothing to clear, connect still works
    bootstrap.connect_sending(ws, "https://mcp.sender.example/v2")
    assert json.loads((ws / "client.json").read_text()) == []


def test_a_mention_left_in_the_brain_or_a_linux_key_is_called_out(home: Path) -> None:
    from gtm.safety import leaks

    receipt = offboard.render_receipt(
        {
            **offboard.offboard_company(home, "ledgerly", key_status="removed", key_backend="secret-service",
                                        today=TODAY),
            "identity_findings_in_shared_brain": 2,
        }
    )
    assert receipt.index("NOT COMPLETE: 1 step is left") < receipt.index("## Action needed")
    assert "gtm validate shared" in receipt and "gtm offboard ledgerly" in receipt
    assert "check your keyring app" in receipt  # gtm can't find a copy saved by hand on Linux
    two = offboard.render_receipt(
        {**offboard.offboard_company(home, "ledgerly", key_status="left", today=TODAY),
         "identity_findings_in_shared_brain": 1}
    )
    assert "NOT COMPLETE: 2 steps are left" in two and "check your keyring app" not in two
    assert leaks is not None


def test_a_key_kept_outside_gtm_keeps_offboarding_open_until_confirmed(home: Path) -> None:
    registry.update(home, "ledgerly", secret_ref="op://vault/ledgerly/key")
    first = offboard.offboard_company(home, "ledgerly", key_status="manual", today=TODAY)
    text = offboard.render_receipt(first)
    assert not offboard.complete(first) and "NOT COMPLETE" in text and "`op://vault/ledgerly/key`" in text
    assert "gtm offboard ledgerly --key-deleted" in text and "NOT confirmed deleted" in text
    assert not (registry.get(home, "ledgerly") or {}).get("sending_key_removed_on")
    confirmed = offboard.offboard_company(home, "ledgerly", key_status="confirmed", today=TODAY)
    assert offboard.complete(confirmed) and (registry.get(home, "ledgerly") or {})["sending_key_removed_on"]
    later = offboard.offboard_company(home, "ledgerly", key_status="manual", today=TODAY)
    assert later["sending_key"] == "confirmed" and offboard.complete(later)


# --------------------------------------------------------------------------- audit H4: upgrading old workspaces
def _mcp(ws: Path, server: object) -> Path:
    path = ws / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"other": {"type": "http", "url": "https://o.example"}, "sending": server}}))
    return path


@pytest.mark.parametrize(
    ("old", "expect"),
    [
        (
            {"type": "http", "url": "https://mcp.sender.example/mcp",
             "headers": {"Authorization": "Bearer ${GTM_SENDING_KEY}"}},
            {"type": "http", "url": "https://mcp.sender.example/mcp", "headersHelper": "{cli} mcp-headers Authorization Bearer"},
        ),
        (
            {"type": "http", "url": "https://mcp.sender.example/mcp", "headers": {"X-Api-Key": "${GTM_SENDING_KEY}"}},
            {"type": "http", "url": "https://mcp.sender.example/mcp", "headersHelper": "{cli} mcp-headers X-Api-Key none"},
        ),
        (
            {"type": "http", "url": "https://mcp.sender.example/mcp", "headersHelper": "/old/engine/cli/gtm mcp-headers X-T Token"},
            {"type": "http", "url": "https://mcp.sender.example/mcp", "headersHelper": "{cli} mcp-headers X-T Token"},
        ),
        (
            {"type": "stdio", "command": "{bridge}", "args": [], "env": {"GTM_SENDING_KEY": "${GTM_SENDING_KEY}"}},
            {"type": "stdio", "command": "{cli}", "args": ["sending-server", "{bridge}"]},
        ),
        (
            {"type": "stdio", "command": "/old/engine/cli/gtm", "args": ["sending-server", "{bridge}"]},
            {"type": "stdio", "command": "{cli}", "args": ["sending-server", "{bridge}"]},
        ),
    ],
)  # fmt: skip
def test_upgrade_moves_the_key_out_of_the_session(tmp_path: Path, old: dict[str, Any], expect: dict[str, Any]) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "client.json").write_text("{}")
    bridge = _executable(tmp_path / "tools" / "bridge")

    def fill(value: dict[str, Any]) -> dict[str, Any]:
        text = json.dumps(value).replace("{cli}", str(bootstrap.GTM_CLI)).replace("{bridge}", str(bridge))
        return dict(json.loads(text))

    old, expect = fill(old), fill(expect)
    path = _mcp(ws, old)
    assert bootstrap.upgrade_sending(ws) is True
    servers = json.loads(path.read_text())["mcpServers"]
    assert servers["sending"] == expect and servers["other"] == {"type": "http", "url": "https://o.example"}
    assert bootstrap.upgrade_sending(ws) is False  # a second run changes nothing
    assert bootstrap.main(["upgrade-mcp", str(ws)]) == 0


def test_upgrade_commits_in_a_repo(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "client.json").write_text("{}")
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    _mcp(ws, {"type": "http", "url": "https://s.example/mcp", "headers": {"Authorization": "Bearer ${GTM_SENDING_KEY}"}})
    (ws / "notes.md").write_text("the operator's unfinished work\n")
    assert bootstrap.upgrade_sending(ws) is True
    log = subprocess.run(["git", "-C", str(ws), "log", "--format=%s", "--name-only"], capture_output=True, text=True,
                         check=True)  # fmt: skip
    assert log.stdout.split() == ["chore:", "the", "sending", "tool", "reads", "its", "key", "outside", "the", "session",
                                  ".mcp.json"]  # fmt: skip
    status = subprocess.run(["git", "-C", str(ws), "status", "--porcelain"], capture_output=True, text=True, check=True)
    assert "?? client.json" in status.stdout and "?? notes.md" in status.stdout  # left for the operator


def test_commit_file_commits_nothing_when_the_file_is_unchanged(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a.txt").write_text("x")
    assert bootstrap.commit_file(tmp_path, "a.txt", "add a") is True
    assert bootstrap.commit_file(tmp_path, "a.txt", "again") is False


@pytest.mark.parametrize(
    "content",
    [None, '{"mcpServers": {}}', '{"mcpServers": {"sending": "x"}}', '[]', '{"mcpServers": []}'],
)
def test_upgrade_leaves_workspaces_without_a_sending_server(tmp_path: Path, content: str | None) -> None:
    from gtm.setup import bootstrap

    if content is not None:
        (tmp_path / ".mcp.json").write_text(content)
    assert bootstrap.upgrade_sending(tmp_path) is False


@pytest.mark.parametrize(
    "server",
    [
        {"type": "http", "url": "https://s.example/mcp", "headers": {"X": "k=${GTM_SENDING_KEY}&v=1"}},
        {"type": "stdio", "command": "/x", "env": {"TOKEN": "${GTM_SENDING_KEY}"}},
        {"type": "stdio", "command": "/x", "args": ["--port", "1"], "env": {"GTM_SENDING_KEY": "${GTM_SENDING_KEY}"}},
        {"type": "stdio", "command": "/x", "env": {"GTM_SENDING_KEY": "${GTM_SENDING_KEY}", "LOG": "1"}},
        {"type": "http", "url": "https://s.example/${GTM_SENDING_KEY}"},
    ],
)
def test_upgrade_refuses_a_key_reference_it_cant_rewrite(tmp_path: Path, server: dict[str, Any]) -> None:
    from gtm.setup import bootstrap

    path = _mcp(tmp_path, server)
    before = path.read_text()
    with pytest.raises(bootstrap.BootstrapError, match="reads GTM_SENDING_KEY from the session in a form"):
        bootstrap.upgrade_sending(tmp_path)
    assert path.read_text() == before
    assert bootstrap.main(["upgrade-mcp", str(tmp_path)]) == 2


def test_upgrade_refuses_broken_json(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    (tmp_path / ".mcp.json").write_text("{not json")
    with pytest.raises(bootstrap.BootstrapError, match="not valid JSON"):
        bootstrap.upgrade_sending(tmp_path)


def test_a_custom_sending_server_is_left_alone(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    _mcp(tmp_path, {"type": "http", "url": "https://s.example/mcp", "headers": {"X": "static"}})
    assert bootstrap.upgrade_sending(tmp_path) is False


def test_upgrade_refuses_a_local_tool_inside_the_workspace(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    inside = _executable(tmp_path / "tools" / "bridge")
    path = _mcp(tmp_path, {"type": "stdio", "command": str(inside), "env": {"GTM_SENDING_KEY": "${GTM_SENDING_KEY}"}})
    before = path.read_text()
    with pytest.raises(bootstrap.BootstrapError, match="where the assistant can edit it"):
        bootstrap.upgrade_sending(tmp_path)
    assert path.read_text() == before


def test_upgrade_that_cant_commit_says_how_to_finish(tmp_path: Path) -> None:
    from gtm.setup import bootstrap

    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    _mcp(ws, {"type": "http", "url": "https://s.example/mcp", "headers": {"Authorization": "Bearer ${GTM_SENDING_KEY}"}})
    (ws / ".git" / "index.lock").write_text("")  # another git command holds the index
    with pytest.raises(bootstrap.BootstrapError, match=r"(?s)was updated but not committed.*commit it yourself"):
        bootstrap.upgrade_sending(ws)
    assert "headersHelper" in (ws / ".mcp.json").read_text()  # written whole; a rerun is a no-op
    assert bootstrap.upgrade_sending(ws) is False
