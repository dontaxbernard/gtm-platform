"""The data breakdown a company gets when it is offboarded."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from test_bootstrap import TODAY, _seed_lessons, ref
from test_bootstrap import _git_identity as _git_identity
from test_bootstrap import home as home
from test_friday_prep import MEDIUM_WIN, experiment

from gtm.offboarding import breakdown, claude_history, offboard


def _ws(home: Path, cid: str) -> Path:
    return home / "clients" / f"gtm-client-{cid}"


def test_the_breakdown_lists_only_the_companys_own_data(home: Path, tmp_path: Path) -> None:
    _seed_lessons(home)  # one lesson backed by northwind-pay and ledgerly
    shared = home / "shared"
    only = shared / "lessons" / "only-ledgerly.md"
    only.write_text((shared / "lessons" / "q.md").read_text().replace(ref("northwind-pay"), ref("ledgerly")))
    (shared / "playbooks" / "email").mkdir(parents=True, exist_ok=True)
    for name, refs in (("mine", [ref("ledgerly")]), ("both", [ref("ledgerly"), ref("northwind-pay")]),
                       ("theirs", [ref("northwind-pay")])):
        (shared / "playbooks" / "email" / f"{name}.yaml").write_text(
            yaml.safe_dump({"id": name, "title": f"Playbook {name}", "source": {"client_refs": refs}})
        )
    experiment(home, "ledgerly", MEDIUM_WIN)
    ws = _ws(home, "ledgerly")
    (ws / "decisions" / "garbled.md").write_text("no frontmatter\n")
    out = tmp_path / "out" / "ledgerly.md"
    out.parent.mkdir()
    receipt = offboard.offboard_company(
        home, "ledgerly", workspace=ws, key_status="removed", breakdown_path=out, today=TODAY
    )
    text = out.read_text()
    assert out.stat().st_mode & 0o777 == 0o600  # the company's data: readable by the operator only
    assert text.startswith("# Your data: what was held for Ledgerly") and "Offboarding is complete." in text
    assert "Question subjects lift positive replies for technical buyers. Result" in text and "Result: win (medium confidence)" in text
    assert "`garbled`: the file could not be read" in text
    assert "1 of your results; your results removed; the general lesson stays, backed only by other companies' results" in text
    assert "2 of your results; deleted, since only your results backed it" in text
    assert '"Playbook mine": deleted' in text and '"Playbook both": your campaigns removed' in text
    assert "Playbook theirs" not in text and "in this computer's keychain" in text and "keychain:" not in text
    assert "Your sending-tool key: deleted from this computer's keychain." in text
    # It may name a lead list left out of the copy, so it must not promise that nobody's details are there.
    assert "can't recognize names" in text and "no contact-level data" not in text
    assert not re.search(r"\b(I|my|My|me)\b", text)  # the company may have run the engine itself
    # Only what the receipt recorded: no review session existed, no history was found, nothing is left.
    assert "found your company's name and domains nowhere" in text and "none was found." in text
    assert "weekly review" not in text and "may still be on this computer" not in text
    assert "List made on 2026-" in text and "None" not in text.replace("None.", "").replace("None:", "")
    # Negative: no other company's code, name or numbers, and not this company's own code either.
    for other in ("northwind-pay", "carewell-clinics"):
        assert ref(other) not in text and other not in text
    assert ref("ledgerly") not in text and not re.search(r"\bc-[0-9a-f]{8}\b", text)
    # gtm keeps no copy: the file is only where the operator asked, and the receipt says so.
    assert receipt["breakdown_path"] == out.as_posix()
    assert f"Data breakdown for the company: {out} (gtm keeps no other copy)" in offboard.render_receipt(receipt)
    # A damaged brain file is skipped here (offboarding itself refuses to start on one), and an entry
    # without the company's results isn't listed.
    (shared / "lessons" / "broken.md").write_text("not frontmatter\n")
    (shared / "playbooks" / "email" / "odd.yaml").write_text("- not a mapping\n")
    (shared / "playbooks" / "email" / "broken.yaml").write_text("a: [\n")
    entries, playbooks = breakdown._shared(shared, ref("northwind-pay"))
    assert [e["title"] for e in entries] == ["Question subjects for technical buyers"]
    assert [p["title"] for p in playbooks] == ["Playbook both", "Playbook theirs"]
    (shared / "playbooks" / "email" / "twice.yaml").write_text(
        yaml.safe_dump({"id": "twice", "source": {"client_refs": [ref("northwind-pay")] * 2}})
    )
    assert [p["only_yours"] for p in breakdown._shared(shared, ref("northwind-pay"))[1]] == [True, True, True]
    assert breakdown._shared(shared, "c-00000000") == ([], [])
    assert not [p for p in home.rglob("*") if p.is_file() and "Your data: what was held" in p.read_text(errors="ignore")]


def test_the_breakdown_is_written_before_anything_is_deleted(home: Path, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "ledgerly.md"
    ws = _ws(home, "ledgerly")

    real = offboard.remove_client

    def boom(*args: object, dry_run: bool = False, **kw: object) -> object:
        if dry_run:  # the check before anything is deleted still runs
            return real(*args, dry_run=True, **kw)  # type: ignore[arg-type]
        raise OSError("disk full")

    monkeypatch.setattr(offboard, "remove_client", boom)
    with pytest.raises(OSError):
        offboard.offboard_company(home, "ledgerly", workspace=ws, breakdown_path=out, today=TODAY)
    assert "has started but not finished" in out.read_text() and ws.exists()
    assert "What offboarding did" not in out.read_text()


def test_a_rerun_with_nothing_left_and_an_incomplete_offboarding(home: Path, tmp_path: Path) -> None:
    out = tmp_path / "ledgerly.md"
    offboard.offboard_company(home, "ledgerly", key_status="left", breakdown_path=out, today=TODAY)
    text = out.read_text()
    assert "The copy of your workspace on this computer was already gone" in text
    assert "Offboarding is not complete yet" in text and "already gone." in text
    assert "a copy saved by hand is still in the keychain" in text
    # The rerun after NOT COMPLETE says it is an updated copy, never a fresh "nothing from your company" list.
    again = tmp_path / "ledgerly-2.md"
    offboard.offboard_company(home, "ledgerly", key_status="removed", breakdown_path=again, today=TODAY)
    text = again.read_text()
    assert "This is an updated copy" in text and "Offboarding is complete." in text
    assert "nothing from your company" not in text and "## Tests run for you" not in text
    assert "## Your part of the shared brain" not in text
    inv = breakdown.inventory(review=home, client_id="x", display_name="X", ref="c-00000000", workspace=_ws(home, "acme"),
                              secret_ref=None)
    assert "No sending-tool key was held for you" in breakdown.render(inv, "2026-12-04")
    inv["secret_ref"] = "op://Private/key"
    assert "outside gtm" in breakdown.render(inv, "2026-12-04") and "op://" not in breakdown.render(inv, "2026-12-04")
    ws = _ws(home, "northwind-pay")
    inv = breakdown.inventory(review=home, client_id="northwind-pay", display_name="N", ref=ref("northwind-pay"),
                              workspace=ws, secret_ref=None)
    assert "- None." in breakdown.render(inv, "2026-12-04")  # no tests yet
    assert breakdown._test_line({"id": "t", "status": None}) == "- `t` (not started): no hypothesis written. Result: not finished"
    assert breakdown._test_line({"id": "t", "outcome": "win"}).endswith("Result: win (unknown confidence)")


def test_the_breakdown_never_claims_what_offboarding_did_not_do(home: Path, tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """History left behind, a review that was deleted, or the company's name still in the brain: said plainly."""
    out = tmp_path / "ledgerly.md"
    ws = _ws(home, "ledgerly")
    session = tmp_path / "review-session"
    (session / "clients" / "gtm-client-ledgerly").mkdir(parents=True)
    monkeypatch.setattr(claude_history, "remove", lambda _ws: claude_history.HistoryRemoval(sessions=2, sessions_left=1))
    monkeypatch.setattr(offboard.leaks, "scan", lambda *_: [type("F", (), {"rule": "identity"})()])
    receipt = offboard.offboard_company(home, "ledgerly", workspace=ws, breakdown_path=out, review_session=session,
                                        today=TODAY)
    text = out.read_text()
    assert "2 session(s) deleted." in text and "may still be on this computer" in text
    assert "A weekly review prepared while you were in: deleted." in text
    assert "your company's name or a domain still appears" in text and "nowhere in it" not in text
    assert "Offboarding is not complete yet" in text and "Offboarding is complete." not in text
    assert not offboard.complete(receipt)


def test_the_breakdown_never_goes_inside_gtms_folders(home: Path, tmp_path: Path) -> None:
    ws = _ws(home, "ledgerly")
    plugin, session, gtm_home = tmp_path / "plugin", tmp_path / "gtm" / "review-session", tmp_path / "gtm"
    for folder in (plugin, session):
        folder.mkdir(parents=True)
    captures = offboard.sending.capture_root("ledgerly").parents[1]
    captures.mkdir(parents=True, exist_ok=True)
    for bad, why in (
        (home / "offboarding" / "x.md", "inside"),
        (ws / "x.md", "inside"),
        (plugin / "x.md", "inside"),
        (session / "x.md", "inside"),
        (gtm_home / "x.md", "inside"),
        (captures / "x.md", "inside"),
        (tmp_path, "is a folder"),
        (tmp_path / "missing" / "x.md", "does not exist"),
    ):
        with pytest.raises(offboard.OffboardError, match=why):
            offboard.offboard_company(home, "ledgerly", workspace=ws, breakdown_path=bad, plugin_data=plugin,
                                      review_session=session, gtm_home=gtm_home, today=TODAY)
        assert ws.exists() and not bad.is_file()  # refused before anything changed or was written
    assert breakdown.check_path(tmp_path / "ok.md", roots=[home, None]) == (tmp_path / "ok.md").resolve()


def test_the_command_line_writes_it_and_names_it(home: Path, tmp_path: Path,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "b.md"
    base = ["--review", str(home), "--client-id", "ledgerly"]
    # The breakdown step runs on its own first, before the key is deleted, and changes nothing else.
    assert offboard.company_main(["breakdown", *base]) == 2 and "needs --breakdown" in capsys.readouterr().err
    assert offboard.company_main(["breakdown", *base, "--breakdown", str(home / "x.md")]) == 2
    assert not (home / "x.md").exists()
    assert offboard.company_main(["breakdown", *base, "--workspace", str(_ws(home, "ledgerly")),
                                  "--breakdown", str(out)]) == 0
    assert f"breakdown is at {out}" in capsys.readouterr().out and "has started but not finished" in out.read_text()
    assert _ws(home, "ledgerly").exists()
    assert offboard.company_main(["run", *base, "--breakdown", str(out), "--gtm-home", str(tmp_path / "g")]) == 0
    printed = capsys.readouterr().out
    assert f"breakdown is at {out}" in printed and "If this is your own business, keep these files" in printed and out.is_file()
