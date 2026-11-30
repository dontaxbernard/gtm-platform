"""Stress trial S5: one damaged shared-brain file stops offboarding before anything is changed."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from test_bootstrap import TODAY, _seed_lessons, ref
from test_bootstrap import _git_identity as _git_identity
from test_bootstrap import home as home
from test_friday_prep import MEDIUM_WIN, experiment

from gtm.offboarding import offboard
from gtm.setup import registry


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git" not in p.parts
    }


def _bad_result(home: Path) -> str:
    """A lesson that parses, but one of the results kept after withdrawal has an unknown confidence: it only fails
    while the withdrawal is worked out, and it sorts after lessons that would already have been rewritten."""
    q = (home / "shared" / "lessons" / "q.md").read_text()
    return q.replace("les-20261128-question-q1q1", "les-20261128-zzz-z1z1").replace("confidence: medium", "confidence: med")


DAMAGED = {
    "lessons/half.md": "---\nid: les-half\nevidence:\n  - client_ref: c-1",  # cut off mid-save
    "lessons/plain.md": "no frontmatter at all\n",
    "lessons/zzz.md": _bad_result,
    "patterns/ev.md": "---\nid: x\nevidence: just text\n---\n",
    "patterns/evitems.md": "---\nid: x\nevidence:\n  - one\n---\n",
    "anti-patterns/contra.md": "---\nid: x\ncontradicted_by: dec-1\n---\n",
    "anti-patterns/contra-item.md": "---\nid: x\ncontradicted_by:\n  - {a: 1}\n---\n",
    "anti-patterns/hold.md": "---\nid: x\nhold:\n  until: 2026-12-01\n---\n",
    "playbooks/email/cut.yaml": "id: cut\nsource: [\n",
    "playbooks/email/list.yaml": "- not a mapping\n",
    "playbooks/email/src.yaml": "id: src\nsource:\n  client_refs: 7\n",
}


@pytest.mark.parametrize("rel", sorted(DAMAGED))
def test_one_damaged_file_stops_offboarding_before_anything_changes(home: Path, rel: str, tmp_path: Path) -> None:
    _seed_lessons(home)  # lessons backed by the company that is leaving
    experiment(home, "ledgerly", MEDIUM_WIN)  # and a workspace with a test in it
    bad = home / "shared" / rel
    bad.parent.mkdir(parents=True, exist_ok=True)
    text = DAMAGED[rel]
    bad.write_text(text if isinstance(text, str) else text(home))
    ws = home / "clients" / "gtm-client-ledgerly"
    before, entry = _snapshot(home), registry.get(home, "ledgerly")
    out = tmp_path / "breakdown.md"
    with pytest.raises(offboard.OffboardError, match="stopped before changing anything") as err:
        offboard.offboard_company(home, "ledgerly", workspace=ws, breakdown_path=out, today=TODAY)
    message = str(err.value)
    assert f"  - {rel}: " in message and "git -C" in message and "Commit the fix" in message
    assert "\n    ^" not in message and "Traceback" not in message  # one line per file, no parser dump
    # Negative: not one file rewritten, no receipt, no breakdown, workspace (under home) and registry entry untouched.
    assert _snapshot(home) == before and registry.get(home, "ledgerly") == entry
    assert ws.is_dir() and not out.exists() and not list((home / "offboarding").glob("*ledgerly*"))
    # The plan (shown before the key is deleted) refuses too, and so does withdrawing evidence on its own.
    with pytest.raises(offboard.OffboardError, match=rel.replace(".", r"\.")):
        offboard.plan_company(home, "ledgerly", ws)
    with pytest.raises(offboard.OffboardError):
        offboard.remove_client(home / "shared", ref("ledgerly"), TODAY)
    assert _snapshot(home) == before


def test_every_bad_file_is_named_on_its_own_line(home: Path) -> None:
    _seed_lessons(home)
    shared = home / "shared"
    assert offboard.remove_client(shared, "c-00000000", TODAY, dry_run=True)["entries_changed"] == 0
    (shared / "lessons" / "a.md").write_text("---\nid: a\n")
    (shared / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    (shared / "playbooks" / "email" / "b.yaml").write_text("a: [\n")
    (shared / "playbooks" / "email" / "ok.yaml").write_text("id: ok\nsource:\n  client_refs: [c-12345678]\n")
    (shared / "playbooks" / "email" / "none.yaml").write_text("id: none\n")
    with pytest.raises(offboard.OffboardError) as err:
        offboard.remove_client(shared, "c-00000000", TODAY)
    lines = str(err.value).splitlines()
    assert lines[0].startswith("stopped before changing anything: 2 files in the shared brain")
    assert lines[1].startswith("  - lessons/a.md: it has no complete frontmatter block")
    assert lines[2].startswith("  - playbooks/email/b.yaml: it can't be read (") and "near line 2)" in lines[2]
    assert len(lines) == 4
    assert offboard.company_main(["plan", "--review", str(home), "--client-id", "ledgerly"]) == 2
    assert offboard._reason(ValueError("")) == "it can't be read (ValueError)"


def test_a_dry_run_changes_nothing_and_a_real_run_matches_it(home: Path) -> None:
    _seed_lessons(home)
    shared = home / "shared"
    before = _snapshot(home)
    planned = offboard.remove_client(shared, ref("ledgerly"), TODAY, dry_run=True)
    assert _snapshot(home) == before and planned["entries_changed"] == 1
    assert offboard.remove_client(shared, ref("ledgerly"), TODAY) == planned and _snapshot(home) != before
