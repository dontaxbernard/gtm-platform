"""scan_leaks.py: identifiers, PII and secrets across a tree (acceptance #7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import client_fixture

from gtm.core.util import write_frontmatter, write_json
from gtm.safety import leaks


def test_shared_brain_alias_is_a_leak(shared_brain: Path) -> None:
    write_frontmatter(shared_brain / "lessons" / "x.md", {"title": "What worked at Carewell"}, "Mechanism...\n")
    assert leaks.scan(shared_brain) == []
    issues = leaks.scan(shared_brain, [*leaks.load_denylist(use_env=False), "Carewell"])
    assert [(i.path, i.rule) for i in issues] == [("lessons/x.md", "identity")]


def test_client_repo_allows_own_identifiers_and_skips_submodule(client_repo: Path) -> None:
    (client_repo / "context" / "voice.md").write_text("Northwind Pay voice. Unlike Ledgerly.\n")
    (client_repo / "shared" / "frameworks" / "note.md").write_text("Ledgerly mention inside the submodule\n")
    issues = leaks.scan(client_repo, ["Northwind Pay", "Ledgerly"])
    assert [(i.path, i.rule) for i in issues] == [("context/voice.md", "identity")]


def test_pii_secret_and_exclude(client_repo: Path) -> None:
    (client_repo / "exports").mkdir()
    (client_repo / "exports" / "dump.csv").write_text("name,email\nDana,dana@bigbank.com\n")
    (client_repo / "context" / "notes.md").write_text("token Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5\n")
    (client_repo / "context" / "img.md").write_bytes(b"\xff\xfe\x00bad")
    rules = sorted(i.rule for i in leaks.scan(client_repo))
    assert rules == ["pii", "secret"]
    assert [i.rule for i in leaks.scan(client_repo, exclude=["exports"])] == ["secret"]


def test_load_denylist_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reg = tmp_path / "clients.json"
    write_json(reg, {"schema_version": 1, "clients": [client_fixture("ledgerly")]})
    f = tmp_path / "deny.txt"
    f.write_text("Carewell\n")
    monkeypatch.setenv("CLIENT_DENYLIST", "Northwind")
    terms = leaks.load_denylist(registry=reg, denylist_file=f)
    assert {"Ledgerly", "Ledgerly Labs", "Carewell", "Northwind"} <= set(terms)
    assert "Northwind" not in leaks.load_denylist(use_env=False)


def test_cli(shared_brain: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert leaks.main(["--root", str(shared_brain), "--no-env"]) == 0
    write_frontmatter(shared_brain / "lessons" / "x.md", {"title": "Carewell"}, "\n")
    deny = tmp_path / "d.txt"
    deny.write_text("Carewell")
    assert leaks.main(["--root", str(shared_brain), "--denylist-file", str(deny)]) == 1
    assert "client identifier 'Carewell'" in capsys.readouterr().out
    assert leaks.main(["--root", str(shared_brain), "--denylist-file", str(deny), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["path"] == "lessons/x.md"
    assert leaks.main(["--root", str(shared_brain), "--registry", str(tmp_path / "missing.json")]) == 2
