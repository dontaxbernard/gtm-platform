"""The vendor-neutral sending connector (D24): adapter, metric mapping, sequence import and the CLI."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from conftest import FIXTURES

from gtm import provenance
from gtm.connectors import sending
from gtm.util import load_yaml, read_json
from gtm.validation import validate_repo

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "client-repo" / "connectors" / "sending.json"
RAW_IDENTITY = json.loads((FIXTURES / "raw" / "sending-campaign.json").read_text())

# A tool whose output differs from the contract: nested rows, split bounces, labelled replies.
ADAPTER: dict[str, Any] = {
    "schema_version": 1,
    "contract": "sending/1",
    "version": "2.1.0",
    "metrics": {
        "campaign_ref": "campaign.id",
        "arms": "report.variants",
        "arm_ref": "key",
        "optional": ["meetings"],
        "counters": {
            "contacted": "sent",
            "bounces": {"sum": ["bounce.hard", "bounce.soft"]},
            "delivered": {"difference": ["contacted", "bounces"]},
            "replies": "replied",
            "positive_replies": {"labels": "reply_labels", "count": ["Interested", "referral"]},
            "meetings": "booked",
            "unsubscribes": "opt_outs",
        },
    },
}
RAW_OTHER: dict[str, Any] = {
    "campaign": {"id": "camp-91", "name": "Do not keep me"},
    "report": {
        "variants": [
            {
                "key": "arm-a",
                "sent": 500,
                "bounce": {"hard": 6, "soft": "4"},
                "replied": 20,
                "reply_labels": {"interested": 7, "Referral": 2, "not_interested": 9},
                "booked": 3,
                "opt_outs": 2,
                "lead_email": "prospect@example.com",
            },
            {
                "key": "arm-b",
                "sent": 480.0,
                "bounce": {"hard": 5, "soft": 5},
                "replied": 25,
                "reply_labels": {"INTERESTED": 11},
                "opt_outs": 1,
            },
        ]
    },
}

SEQUENCE: dict[str, Any] = {
    "campaign_ref": "camp-91",
    "steps": [
        {
            "delay_days": 0,
            "send_window": {"days": ["tue", "wed"], "local_start": "08:00", "local_end": "11:00"},
            "stop_on": ["reply", "reply", "unsubscribe"],
            "variants": [
                {"id": "a", "subject": "{{first_name}}, quick question", "body": "Hi {{first_name}},\n\nOne line."},
                {"id": "b", "subject": "", "body": "Hi {{first_name}}, short version."},
            ],
        },
        {"delay_days": 3, "variants": [{"id": "a", "body": "Following up.\n"}]},
    ],
    "tracking": {"opens": False, "links": False},
    "daily_cap_per_inbox": 30,
    "warmup_required": True,
}
ATTESTED = {"opt_out_mechanism": True, "physical_address": True, "suppression_honored": True}


def write_adapter(root: Path, adapter: dict[str, Any]) -> None:
    (root / "connectors").mkdir(exist_ok=True)
    (root / "connectors" / "sending.json").write_text(json.dumps(adapter))


# --------------------------------------------------------------------------- #
# Adapter
# --------------------------------------------------------------------------- #


def test_template_is_the_identity_adapter() -> None:
    template = read_json(TEMPLATE)
    template.pop("notes")
    assert template == sending.IDENTITY_ADAPTER
    assert sending.check_adapter(template)["contract"] == "sending/1"


def test_missing_adapter_means_identity(client_repo: Path) -> None:
    assert sending.load_adapter(client_repo) == sending.IDENTITY_ADAPTER
    write_adapter(client_repo, ADAPTER)
    assert sending.load_adapter(client_repo)["version"] == "2.1.0"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda a: a.update(contract="other/1"), "schema"),
        (lambda a: a.update(version="2"), "schema"),
        (lambda a: a["metrics"]["counters"].update(opens="opened"), "unknown counters opens"),
        (lambda a: a["metrics"]["counters"].update(replies={"sum": []}), "schema"),
        (lambda a: a["metrics"]["counters"].update(replies="a..b"), "schema"),
        (lambda a: a["metrics"].update(optional=["closed_won"]), "optional lists unmapped counters closed_won"),
        (lambda a: a["metrics"]["counters"].update(delivered={"difference": ["contacted", "calls"]}), "unmapped"),
        (lambda a: a["metrics"]["counters"].update(delivered={"difference": ["delivered", "bounces"]}), "unmapped"),
        (
            lambda a: a["metrics"]["counters"].update(replies={"difference": ["delivered", "bounces"]}),
            "directly mapped",
        ),
    ],
)
def test_bad_adapters_are_rejected(change: Any, message: str) -> None:
    adapter = json.loads(json.dumps(ADAPTER))
    change(adapter)
    with pytest.raises(sending.ConnectorError, match=message):
        sending.check_adapter(adapter)


def test_unreadable_adapter_files(client_repo: Path) -> None:
    (client_repo / "connectors").mkdir()
    path = client_repo / "connectors" / "sending.json"
    path.write_text("{nope")
    with pytest.raises(sending.ConnectorError, match="not valid JSON"):
        sending.load_adapter(client_repo)
    path.write_text("[]")
    with pytest.raises(sending.ConnectorError, match="JSON object"):
        sending.load_adapter(client_repo)
    issues = [str(i) for i in validate_repo(client_repo)]
    assert any("connectors/sending.json" in i and "JSON object" in i for i in issues)


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #


def test_identity_mapping_keeps_only_contract_counters() -> None:
    mapped = sending.map_metrics(sending.IDENTITY_ADAPTER, RAW_IDENTITY)
    assert mapped["campaign_ref"] == "camp-7f3a91c2"
    assert mapped["arms"][0] == {
        "arm_ref": "arm-a", "contacted": 1200, "delivered": 1170, "positive_replies": 14, "replies": 31,
        "meetings": 4, "bounces": 30, "spam_complaints": 0, "unsubscribes": 6,
    }  # fmt: skip
    assert "prospect@example.com" not in json.dumps(mapped)


def test_identity_mapping_tolerates_optional_counters() -> None:
    raw = {"campaign_ref": "c1", "arms": [{"arm_ref": "A", "contacted": 10, "delivered": 9, "positive_replies": 1}]}
    assert sending.map_metrics(sending.IDENTITY_ADAPTER, raw)["arms"][0] == {
        "arm_ref": "A", "contacted": 10, "delivered": 9, "positive_replies": 1,
    }  # fmt: skip
    del raw["arms"][0]["delivered"]
    with pytest.raises(sending.ConnectorError, match="arm 1 delivered: the tool's output has no 'delivered'"):
        sending.map_metrics(sending.IDENTITY_ADAPTER, raw)


def test_declared_mapping_sums_labels_and_differences() -> None:
    mapped = sending.map_metrics(ADAPTER, RAW_OTHER)
    assert mapped["campaign_ref"] == "camp-91"
    a, b = mapped["arms"]
    assert a == {
        "arm_ref": "arm-a", "contacted": 500, "bounces": 10, "replies": 20, "positive_replies": 9, "meetings": 3,
        "unsubscribes": 2, "delivered": 490,
    }  # fmt: skip
    assert "meetings" not in b  # optional and absent
    assert (b["contacted"], b["delivered"], b["positive_replies"]) == (480, 470, 11)
    assert sending.map_metrics(ADAPTER, RAW_OTHER, campaign_ref="camp-override")["campaign_ref"] == "camp-override"


def test_optional_counters_skip_differences_that_need_them() -> None:
    adapter = json.loads(json.dumps(ADAPTER))
    adapter["metrics"]["optional"] = ["meetings", "bounces", "delivered"]
    raw = json.loads(json.dumps(RAW_OTHER))
    del raw["report"]["variants"][0]["bounce"]
    arm = sending.map_metrics(adapter, raw)["arms"][0]
    assert "bounces" not in arm and "delivered" not in arm
    adapter["metrics"]["optional"] = ["meetings", "bounces"]
    with pytest.raises(sending.ConnectorError, match="arm 1 delivered: the tool returned no contacted or bounces"):
        sending.map_metrics(adapter, raw)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda r: r["report"].update(variants=[]), "non-empty list"),
        (lambda r: r.pop("campaign"), "no campaign ref"),
        (lambda r: r["report"]["variants"][0].update(sent=-1), "non-negative count"),
        (lambda r: r["report"]["variants"][0].update(sent=True), "must be a count"),
        (lambda r: r["report"]["variants"][0].update(sent="lots"), "non-negative count"),
        (lambda r: r["report"]["variants"][0].update(reply_labels=[1]), "must map labels to counts"),
        (lambda r: r["report"]["variants"][0]["bounce"].update(hard=600), "contacted minus bounces is negative"),
        (lambda r: r["report"]["variants"][0].pop("key"), "arm 1 arm_ref: the tool's output has no 'key'"),
    ],
)
def test_mapping_errors_name_the_problem(mutate: Any, message: str) -> None:
    raw = json.loads(json.dumps(RAW_OTHER))
    mutate(raw)
    with pytest.raises(sending.ConnectorError, match=message):
        sending.map_metrics(ADAPTER, raw)


def test_paths_reach_into_lists() -> None:
    adapter = json.loads(json.dumps(ADAPTER))
    adapter["metrics"].update(arms="", campaign_ref="")
    rows = RAW_OTHER["report"]["variants"]
    assert len(sending.map_metrics(adapter, rows, campaign_ref="c-1")["arms"]) == 2
    assert sending._get({"a": [{"b": 4}]}, "a.0.b") == 4
    assert sending._get({"a": [1]}, "a.3") is sending._MISSING


def test_import_metrics_stores_a_sealed_snapshot(client_repo: Path) -> None:
    write_adapter(client_repo, ADAPTER)
    snap, path = sending.import_metrics(client_repo, RAW_OTHER, pulled_by="@alex-operator", now="2026-11-20T10:00:00Z")
    assert path == client_repo / "snapshots" / "2026-11-20T1000Z-sending-camp91.json"
    assert (snap["source"], snap["connector_version"]) == ("sending", "2.1.0")
    assert provenance.verify_snapshot(read_json(path)) == []
    assert "prospect" not in path.read_text()
    assert validate_repo(client_repo) == []


def test_cli_metrics_removes_the_scratch_copy(client_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_adapter(client_repo, ADAPTER)
    scratch = client_repo / ".gtm" / "pull.json"
    scratch.parent.mkdir()
    scratch.write_text(json.dumps(RAW_OTHER))
    rc = sending.main(["--root", str(client_repo), "metrics", "--file", str(scratch), "--now", "2026-11-20T10:00:00Z"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["raw_removed"] is True and not scratch.exists()
    assert out["path"] == "snapshots/2026-11-20T1000Z-sending-camp91.json"
    assert out["id"] == "snap-20261120T1000Z-sending-camp91"


def test_cli_keeps_raw_files_outside_scratch(
    client_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "raw.json"
    outside.write_text(json.dumps(RAW_IDENTITY))
    rc = sending.main(["--root", str(client_repo), "metrics", "--file", str(outside), "--pulled-by", "sam-ops"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["raw_removed"] is False and outside.exists()
    assert read_json(client_repo / out["path"])["pulled_by"] == "@sam-ops"
    scratch = client_repo / ".gtm" / "keep.json"
    scratch.parent.mkdir()
    scratch.write_text(json.dumps(RAW_IDENTITY))
    args = ["--root", str(client_repo), "metrics", "--file", str(scratch), "--keep-raw", "--campaign-ref", "c2"]
    assert sending.main([*args, "--no-index"]) == 0 and scratch.exists()


def test_cli_metrics_errors(client_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.json"
    for text, message in (("{x", "not valid JSON"), ("[1]", "JSON object"), ('{"arms": []}', "non-empty list")):
        bad.write_text(text)
        assert sending.main(["--root", str(client_repo), "metrics", "--file", str(bad)]) == 1
        assert message in capsys.readouterr().err
    assert sending.main(["--root", str(client_repo), "metrics", "--file", str(tmp_path / "none.json")]) == 1
    bad.write_text(json.dumps(RAW_IDENTITY))
    args = ["--root", str(client_repo), "metrics", "--file", str(bad), "--now", "2026-11-20T10:00:00Z"]
    assert sending.main(args) == 0
    capsys.readouterr()
    assert sending.main(args) == 1  # snapshots are immutable
    assert "already exists" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# Sequences -> playbooks
# --------------------------------------------------------------------------- #


def test_build_playbook_references_bodies() -> None:
    pb, bodies = sending.build_playbook(
        SEQUENCE, slug="fintech-cto", title="Fintech CTO opener", today=date(2026, 11, 20), compliance=ATTESTED,
        playbook_id="pb-20261120-fintech-cto-ab12", pattern_keys=["hook.question"],
        applies_to={"verticals": ["fintech"]},
    )  # fmt: skip
    assert (pb["status"], pb["scope"], pb["connector"], pb["source"]) == (
        "draft", "client", "sending", {"campaign_ref": "camp-91"},
    )  # fmt: skip
    step1, step2 = pb["sequence"]
    assert step1["stop_on"] == ["reply", "unsubscribe"]
    assert step1["variants"][1] == {
        "id": "b", "subject": None, "body_template_ref": "bodies/pb-20261120-fintech-cto-ab12-s1-b.md",
    }  # fmt: skip
    assert "send_window" not in step2 and step2["delay_days"] == 3
    assert bodies["bodies/pb-20261120-fintech-cto-ab12-s2-a.md"] == "Following up.\n"
    assert pb["deliverability"] == {"tracking": {"opens": False, "links": False}, "daily_cap_per_inbox": 30,
                                    "warmup_required": True}  # fmt: skip
    assert pb["compliance"]["suppression_honored"] is True
    assert pb["applies_to"] == {"verticals": ["fintech"]} and pb["pattern_keys"] == ["hook.question"]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda s: s.update(steps=[]), "steps must be a non-empty list"),
        (lambda s: s.update(sender="x"), "unknown sequence fields: sender"),
        (lambda s: s["steps"].append("x"), "step 3 must be an object"),
        (lambda s: s["steps"][1].update(delay_days=-1), "delay_days"),
        (lambda s: s["steps"][1].update(variants=[]), "variants must be a non-empty list"),
        (lambda s: s["steps"][1].update(variants=[{"id": "a b"}]), "every variant needs an id"),
        (lambda s: s["steps"][1].update(variants=[{"id": "a"}, {"id": "a"}]), "unique"),
        (lambda s: s["steps"][1].update(variants=[{"id": "a", "body": 3}]), "bodies must be text"),
        (lambda s: s["steps"][0]["send_window"].update(days=["monday"]), "send_window.days"),
        (lambda s: s["steps"][0]["send_window"].update(local_start="8am"), "HH:MM"),
        (lambda s: s["steps"][0].update(stop_on=["open"]), "stop_on"),
        (lambda s: s.update(tracking={"opens": "no"}), "tracking"),
        (lambda s: s.update(daily_cap_per_inbox=0), "daily_cap_per_inbox"),
    ],
)
def test_sequence_problems(mutate: Any, message: str) -> None:
    seq = json.loads(json.dumps(SEQUENCE))
    mutate(seq)
    with pytest.raises(sending.ConnectorError, match=message):
        sending.build_playbook(seq, slug="x-y", title="Some title", today=date(2026, 11, 20), compliance=ATTESTED)


def test_build_playbook_rejects_bad_slug_and_schema() -> None:
    with pytest.raises(sending.ConnectorError, match="not a slug"):
        sending.build_playbook(SEQUENCE, slug="Bad Slug", title="Some title", today=date(2026, 11, 20), compliance={})
    with pytest.raises(sending.ConnectorError, match="title"):
        sending.build_playbook(SEQUENCE, slug="ok", title="x", today=date(2026, 11, 20), compliance={})


def test_cli_sequence_writes_a_valid_draft(client_repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seq = client_repo / ".gtm" / "seq.json"
    seq.parent.mkdir()
    seq.write_text(json.dumps(SEQUENCE))
    rc = sending.main([
        "--root", str(client_repo), "sequence", "--file", str(seq), "--slug", "fintech-cto",
        "--title", "Fintech CTO opener", "--opt-out", "--physical-address", "--suppression", "--today", "2026-11-20",
    ])  # fmt: skip
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["status"] == "draft" and out["raw_removed"] is True
    pb = load_yaml((client_repo / out["path"]).read_text())
    assert pb["connector_version"] == "1.0.0"
    for step in pb["sequence"]:
        for v in step["variants"]:
            assert (client_repo / v["body_template_ref"]).is_file()
    assert validate_repo(client_repo) == []


def test_sequence_that_fails_validation_is_rolled_back(client_repo: Path) -> None:
    index_before = (client_repo / "index.json").read_text()
    seq = json.loads(json.dumps(SEQUENCE))
    seq["steps"][0]["variants"][0]["body"] = (
        "Write to jane" + "@acme.com for details."
    )  # split so this file is not itself flagged
    with pytest.raises(sending.ConnectorError, match="the playbook was not saved"):
        sending.import_sequence(client_repo, seq, slug="leaky", title="Leaky opener", compliance=ATTESTED)
    assert not list((client_repo / "playbooks").rglob("*.yaml"))
    assert not (client_repo / "bodies").exists() or not list((client_repo / "bodies").iterdir())
    assert (client_repo / "index.json").read_text() == index_before


def test_sequence_never_overwrites(client_repo: Path) -> None:
    kw: dict[str, Any] = {"slug": "x-y", "title": "Some title", "compliance": ATTESTED, "today": date(2026, 11, 20)}
    pb, _ = sending.import_sequence(client_repo, SEQUENCE, **kw)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sending, "rand4", lambda: pb["id"][-4:])
        with pytest.raises(sending.ConnectorError, match="already exists"):
            sending.import_sequence(client_repo, SEQUENCE, **kw)
