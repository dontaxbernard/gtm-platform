"""Snapshot normalization and storage (spec §3.2)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from conftest import FIXTURES, T0

from gtm import provenance, snapshots
from gtm.util import read_json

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
