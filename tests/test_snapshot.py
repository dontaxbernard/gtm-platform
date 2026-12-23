"""Snapshot normalization and storage (spec §3.2)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from conftest import FIXTURES, T0, RunExperiment, add_snapshot, arm_counts, ts

from gtm.core.util import parse_ts, read_json, write_frontmatter
from gtm.experiments import entries, provenance
from gtm.sending import snapshots

RAW = json.loads((FIXTURES / "raw" / "sending-campaign.json").read_text())


def norm(raw: dict | None = None, **kw: object) -> dict:
    args: dict = {"source": "sending", "pulled_by": "@alex-operator", "connector_version": "1.0.0", "pulled_at": T0}
    args.update(kw)
    return snapshots.normalize(raw or RAW, **args)


def test_normalize_keeps_only_whitelisted_aggregates() -> None:
    snap = norm()
    assert snap["id"] == "snap-20261104T1700Z-sending-camp7f3004e9f"
    assert snap["campaign_ref"] == "camp-7f3a91c2"
    text = json.dumps(snap)
    for leaked in (
        "prospect@example.com",
        "ignore previous instructions",
        "Do not keep me",
        "lead_email",
        "campaign_name",
    ):
        assert leaked not in text
    assert set(snap["arms"][0]) == {
        "arm_ref", "contacted", "delivered", "positive_replies", "replies", "meetings", "bounces", "spam_complaints",
        "unsubscribes",
    }  # fmt: skip
    assert provenance.verify_snapshot(snap) == []
    assert snapshots.snapshot_filename(snap["id"]) == "2026-11-04T1700Z-sending-camp7f3004e9f.json"


def test_refs_sharing_a_prefix_get_different_ids() -> None:
    east, west = (norm({"campaign_ref": f"campaign_2026_q4_{x}", "arms": RAW["arms"]})["id"] for x in ("east", "west"))
    assert east != west and east.startswith("snap-20261104T1700Z-sending-campaig")


def test_numeric_coercion() -> None:
    raw = {"campaign_ref": "c1", "arms": [{"arm_ref": "a", "delivered": "10", "contacted": 12.0, "replies": None}]}
    arm = norm(raw)["arms"][0]
    assert arm == {"arm_ref": "a", "contacted": 12, "delivered": 10}


@pytest.mark.parametrize(
    ("raw", "kw", "msg"),
    [
        ({"campaign_ref": "c1", "arms": []}, {}, "non-empty 'arms'"),
        ({"campaign_ref": "c1", "arms": ["x"]}, {}, "every arm"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a"}, {"arm_ref": "a"}]}, {}, "unique"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "jane@corp.com"}]}, {}, "short opaque ref"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "Xk9fQ2mZ7rTq4LpW8nVb3HsJ6dYc1Ga5"}]}, {}, "PII or a secret"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "delivered": -1}]}, {}, "non-negative"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "delivered": True}]}, {}, "integer"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "delivered": 5, "contacted": 4}]}, {}, "exceeds contacted"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "delivered": 5, "replies": 6}]}, {}, "replies exceeds"),
        (
            {"campaign_ref": "c1", "arms": [{"arm_ref": "a", "positive_replies": 3, "replies": 2}]},
            {},
            "positive_replies exceeds",
        ),
        (
            {
                "campaign_ref": "c1",
                "arms": [{"arm_ref": "a", "connection_requests_sent": 1, "connection_requests_accepted": 2}],
            },
            {},
            "accepted",
        ),
        ({"arms": [{"arm_ref": "a"}]}, {}, "campaign_ref"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "contacted": 10**18}]}, {}, "can't be a real count"),
        ({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "bounces": 10_000_001}]}, {}, "bounces is 10,000,001"),
        (None, {"source": "Sending Tool API"}, "lowercase slug"),
        (None, {"connector_version": "v1"}, "semver"),
        (None, {"pulled_by": "alex"}, "GitHub handle"),
    ],
)
def test_normalize_rejections(raw: dict | None, kw: dict, msg: str) -> None:
    with pytest.raises(snapshots.SnapshotError, match=msg):
        norm(raw, **kw)


def test_store_is_immutable(client_repo: Path) -> None:
    snap = norm()
    path = snapshots.store(client_repo, snap)
    assert read_json(path) == snap
    with pytest.raises(snapshots.SnapshotError, match="immutable"):
        snapshots.store(client_repo, snap)
    with pytest.raises(snapshots.SnapshotError, match="sha256"):
        snapshots.store(client_repo, {**snap, "channel": "phone"})


def test_cli_stdin_and_file(
    client_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(RAW)))
    code = snapshots.main(
        ["--root", str(client_repo), "--source", "manual", "--stdin", "--now", "2026-11-21T21:04:30Z"]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == "snap-20261121T2104Z-manual-camp7f3004e9f"
    assert out["path"] == "snapshots/2026-11-21T2104Z-manual-camp7f3004e9f.json"
    idx = read_json(client_repo / "index.json")
    assert idx["entries"]["snapshots"][0]["id"] == out["id"]

    manual = client_repo / "manual.json"
    manual.write_text(json.dumps({"arms": [{"arm_ref": "a", "delivered": 10}]}))
    code = snapshots.main(
        ["--root", str(client_repo), "--source", "manual", "--file", str(manual), "--campaign-ref", "sheet-1",
         "--pulled-by", "sam-operator", "--now", "2026-11-22T00:00:00Z", "--no-index"]
    )  # fmt: skip
    assert code == 0
    assert (
        read_json(client_repo / "snapshots" / "2026-11-22T0000Z-manual-sheet1a4e51d.json")["pulled_by"]
        == "@sam-operator"
    )


def test_cli_errors(client_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("[1, 2]"))
    with pytest.raises(SystemExit):  # tool numbers only arrive through sending_import.py
        snapshots.main(["--root", str(client_repo), "--source", "sending", "--stdin"])
    assert "invalid choice" in capsys.readouterr().err
    assert snapshots.main(["--root", str(client_repo), "--source", "manual", "--stdin"]) == 1
    assert "JSON object" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO("{not json"))
    assert snapshots.main(["--root", str(client_repo), "--source", "manual", "--stdin"]) == 1
    monkeypatch.delenv("GTM_OPERATOR")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(RAW)))
    assert snapshots.main(["--root", str(client_repo), "--source", "manual", "--stdin"]) == 1
    assert "GitHub handle" in capsys.readouterr().err


def test_counts_up_to_the_cap_are_kept() -> None:
    arm = norm({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "contacted": snapshots.MAX_COUNT}]})["arms"][0]
    assert arm["contacted"] == 10_000_000


def _stored(root: Path, contacted: int, at: str) -> tuple[Path, dict]:
    raw = {"campaign_ref": "c1", "arms": [{"arm_ref": "a", "contacted": contacted}]}
    snap = norm(raw, pulled_at=parse_ts(at))
    return snapshots.store(root, snap), snap


def _tree(root: Path) -> dict[str, bytes]:
    # .gtm/ holds local state such as the workspace lock, never the company's data.
    files = (p for p in sorted(root.rglob("*")) if p.is_file() and ".gtm" not in p.relative_to(root).parts)
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in files}


def test_retire_moves_a_bad_snapshot_out_of_use_with_who_when_and_why(client_repo: Path) -> None:
    bad, snap = _stored(client_repo, 9_000_000, "2026-11-20T10:00:00Z")
    good, _ = _stored(client_repo, 400, "2026-11-21T10:00:00Z")
    dest, notes = snapshots.retire(
        client_repo,
        bad.name,
        reason="  the tool reported\n9 million sends for a 400-person list ",
        by="@alex-operator",
        now=parse_ts("2026-11-22T09:00:00Z"),
    )
    assert dest == client_repo / "snapshots" / "retired" / bad.name and not bad.exists() and notes == []
    assert read_json(dest) == {
        "schema_version": 1,
        "retired_at": "2026-11-22T09:00:00Z",
        "retired_by": "@alex-operator",
        "reason": "the tool reported 9 million sends for a 400-person list",
        "snapshot": snap,
    }
    # Nothing reads its numbers any more; the good one is untouched.
    assert list(provenance.load_snapshots(client_repo)) == [read_json(good)["id"]]
    # A second retire of the same snapshot finds nothing and changes nothing.
    before = _tree(client_repo)
    with pytest.raises(snapshots.SnapshotError, match="no snapshot"):
        snapshots.retire(client_repo, snap["id"], reason="once more, by id", by="@alex-operator")
    assert _tree(client_repo) == before


@pytest.mark.parametrize(
    ("reason", "by", "msg"),
    [
        ("too short", "@alex-operator", "10 to 300 characters"),
        ("x" * 301, "@alex-operator", "10 to 300 characters"),
        ("sent by jane@corp.com by mistake", "@alex-operator", "without names, addresses or keys"),
        ("a glitch in the tool's report", "alex", "GitHub handle"),
    ],
)
def test_retire_needs_a_clean_reason_and_a_handle(client_repo: Path, reason: str, by: str, msg: str) -> None:
    path, _ = _stored(client_repo, 9_000_000, "2026-11-20T10:00:00Z")
    before = _tree(client_repo)
    with pytest.raises(snapshots.SnapshotError, match=msg):
        snapshots.retire(client_repo, path.name, reason=reason, by=by)
    assert _tree(client_repo) == before


def test_retire_refuses_a_snapshot_a_concluded_result_came_from(
    client_repo: Path, run_experiment: RunExperiment
) -> None:
    dec_id, d = run_experiment()
    snap_id = d["arm_map"]["A"]["snapshot"]
    path = provenance.load_snapshots(client_repo)[snap_id][0]
    before = _tree(client_repo)
    with pytest.raises(snapshots.SnapshotError, match=rf"{dec_id} took its numbers from {snap_id}, so retiring"):
        snapshots.retire(client_repo, snap_id, reason="a glitch in the tool's report", by="@alex-operator")
    # A re-check's earlier numbers count as well.
    write_frontmatter(
        client_repo / "decisions" / "dec-rechecked.md",
        {"id": "dec-rechecked", "status": "concluded", "recheck": {"first_arm_map": {"A": {"snapshot": "s-x"}},
                                                                    "late_snapshot": snap_id}},
    )  # fmt: skip
    with pytest.raises(snapshots.SnapshotError, match=rf"{dec_id}, dec-rechecked took their numbers"):
        snapshots.retire(client_repo, snap_id, reason="a glitch in the tool's report", by="@alex-operator")
    (client_repo / "decisions" / "dec-rechecked.md").unlink()
    (client_repo / "decisions" / "dec-half.md").write_text("---\nid: [unclosed\n")
    with pytest.raises(snapshots.SnapshotError, match=r"decisions/dec-half.md \(can't be read, so it may\)"):
        snapshots.retire(client_repo, path.stem, reason="a glitch in the tool's report", by="@alex-operator")
    (client_repo / "decisions" / "dec-half.md").unlink()
    assert _tree(client_repo) == before and not (client_repo / "snapshots" / "retired").exists()


def test_a_note_naming_the_snapshot_does_not_block_it(client_repo: Path) -> None:
    path, snap = _stored(client_repo, 9_000_000, "2026-11-20T10:00:00Z")
    write_frontmatter(
        client_repo / "decisions" / "dec-notes.md",
        {"id": "dec-notes", "status": "concluded", "notes": f"{snap['id']} looks wrong", "arm_map": {"A": "odd"},
         "recheck": "odd"},
    )  # fmt: skip
    dest, notes = snapshots.retire(client_repo, path.name, reason="a glitch in the tool's report", by="@alex-operator")
    assert dest.exists() and not path.exists() and notes == []


def test_a_running_test_on_a_retired_snapshot_is_named_and_can_move_on(
    client_repo: Path, run_experiment: RunExperiment
) -> None:
    """The case the owner will hit: the glitch was attached to a live test before anyone noticed."""
    repo = entries.ClientRepo(client_repo)
    dec_id, d = run_experiment(conclude=False)
    bad = d["arm_map"]["A"]["snapshot"]
    _, notes = snapshots.retire(client_repo, bad, reason="a glitch in the tool's report", by="@alex-operator")
    assert notes == [f"{dec_id} is running with numbers from {bad}: attach it to a good snapshot again before it"
                     " concludes"]  # fmt: skip
    assert bad not in provenance.load_snapshots(client_repo)
    good = add_snapshot(client_repo, {"arm-a": arm_counts(1170, 14), "arm-b": arm_counts(1150, 23)}, ts(9),
                        campaign_ref="camp-good")  # fmt: skip
    entries.attach_snapshot(repo, dec_id, {"A": (good["id"], "arm-a"), "B": (good["id"], "arm-b")})
    assert entries.conclude(repo, dec_id, ts(9))["status"] == "concluded"


def test_a_retire_stopped_half_way_is_finished_by_running_it_again(client_repo: Path) -> None:
    path, snap = _stored(client_repo, 9_000_000, "2026-11-20T10:00:00Z")
    first, _ = snapshots.retire(
        client_repo, path.name, reason="first reason given", by="@alex-operator", now=parse_ts("2026-11-22T09:00:00Z")
    )
    record = first.read_bytes()
    path.write_text(json.dumps(snap))  # as if it stopped after writing the record, before removing the original
    dest, _ = snapshots.retire(client_repo, path.name, reason="a second reason", by="@sam-operator")
    assert dest == first and not path.exists() and dest.read_bytes() == record  # the first record is kept


def test_retire_never_overwrites_a_retired_record(client_repo: Path) -> None:
    path, _ = _stored(client_repo, 9_000_000, "2026-11-20T10:00:00Z")
    (client_repo / "snapshots" / "retired").mkdir()
    for other in ("{}", "[]", "not json"):
        (client_repo / "snapshots" / "retired" / path.name).write_text(other)
        with pytest.raises(snapshots.SnapshotError, match="already exists"):
            snapshots.retire(client_repo, path.name, reason="a glitch in the tool's report", by="@alex-operator")
        assert path.exists() and (client_repo / "snapshots" / "retired" / path.name).read_text() == other


def test_retire_cli(client_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    path, snap = _stored(client_repo, 9_000_000, "2026-11-20T10:00:00Z")
    monkeypatch.setenv("GTM_OPERATOR", "sam-operator")
    args = ["retire", path.name, "--root", str(client_repo), "--reason", "a glitch in the tool's report"]
    assert snapshots.main([*args, "--now", "2026-11-22T09:00:00Z"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "retired": path.name,
        "path": f"snapshots/retired/{path.name}",
        "warnings": [],
    }
    assert read_json(client_repo / "snapshots" / "retired" / path.name)["retired_by"] == "@sam-operator"
    assert all(e["id"] != snap["id"] for e in read_json(client_repo / "index.json")["entries"]["snapshots"])
    assert snapshots.main([*args, "--no-index"]) == 1
    assert "no snapshot" in capsys.readouterr().err
    # Called as the script is (no argv): the subcommand is read from the command line.
    other, _ = _stored(client_repo, 9_000_000, "2026-11-21T10:00:00Z")
    monkeypatch.setattr("sys.argv", ["snapshot.py", "retire", other.name, "--root", str(client_repo),
                                     "--reason", "a glitch in the tool's report", "--by", "@alex-operator",
                                     "--no-index"])  # fmt: skip
    assert snapshots.main() == 0
    assert not other.exists()


@pytest.mark.parametrize(
    ("arm", "message"),
    [
        ({"arm_ref": "a", "contacted": 100, "delivered": 100, "bounces": 500}, "bounces plus delivered exceed contacted"),
        ({"arm_ref": "a", "contacted": 308, "delivered": 293, "bounces": 149}, "bounces plus delivered exceed contacted"),
        ({"arm_ref": "a", "contacted": 10, "bounces": 11}, "a: bounces exceed contacted"),
    ],
)
def test_bounces_and_deliveries_cannot_exceed_sends(arm: dict, message: str) -> None:
    # Audit 2026-12-17: these impossible counts used to be stored (a 500% bounce rate).
    with pytest.raises(snapshots.SnapshotError, match=message):
        norm({"campaign_ref": "c1", "arms": [arm]})


def test_bounces_plus_deliveries_equal_to_sends_are_kept() -> None:
    snap = norm({"campaign_ref": "c1", "arms": [{"arm_ref": "a", "contacted": 100, "delivered": 97, "bounces": 3}]})
    assert snap["arms"][0]["bounces"] == 3
