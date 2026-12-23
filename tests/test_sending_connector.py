"""The vendor-neutral sending connector (D24): captures, adapter, metric mapping, sequence import and the CLI."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pull_capture  # type: ignore[import-not-found]
import pytest
from conftest import FIXTURES
from hook_helpers import REPO

from gtm.core.util import load_yaml, read_json
from gtm.experiments import provenance
from gtm.safety.validation import validate_repo
from gtm.sending import connector as sending
from gtm.sending import snapshots

REAL_CAPTURE_ROOT = sending.capture_root  # before conftest points it at tmp_path
TEMPLATE = REPO / "templates" / "client-repo" / "connectors" / "sending.json"
RAW_IDENTITY = json.loads((FIXTURES / "raw" / "sending-campaign.json").read_text())

# A tool whose output differs from the contract: nested rows, split bounces, labelled replies.
ADAPTER: dict[str, Any] = {
    "schema_version": 1,
    "contract": "sending/1",
    "version": "2.1.0",
    "metrics": {
        "counts": "cumulative",
        "campaign_ref": "campaign.id",
        "arms": "report.variants",
        "arm_ref": "key",
        "counters": {
            "contacted": "sent",
            "bounces": {"sum": ["bounce.hard", "bounce.soft"]},
            "delivered": {"difference": ["contacted", "bounces"]},
            "replies": "replied",
            "positive_replies": {
                "labels": "reply_labels",
                "count": ["Interested", "referral"],
                "ignore": ["not_interested", "out_of_office"],
            },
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
                "opt_outs": 2,
                "lead_email": "prospect@example.com",
            },
            {
                "key": "arm-b",
                "sent": 480.0,
                "bounce": {"hard": 5, "soft": 5},
                "replied": 25,
                "reply_labels": {"INTERESTED": 11, "out_of_office": 3},
                "opt_outs": 1,
            },
        ]
    },
}


def copy(obj: Any) -> Any:
    return json.loads(json.dumps(obj))


def write_adapter(root: Path, adapter: dict[str, Any]) -> None:
    (root / "connectors").mkdir(exist_ok=True)
    (root / "connectors" / "sending.json").write_text(json.dumps(adapter))


@pytest.fixture
def hook_env(client_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "plugin-data"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(client_repo))
    yield client_repo  # conftest points the capture folder at tmp_path


def pulls_dir(root: Path) -> Path:
    return sending.capture_root("northwind-pay")


def capture(root: Path, response: Any, tool: str = "mcp__sending__campaign_metrics") -> str:
    """Run the capture hook on one tool response and return the pull id it reports."""
    note = pull_capture.process({"tool_name": tool, "tool_input": {}, "tool_response": response}, str(root))
    assert note is not None, "nothing was captured"
    return str(note.split("as pull ")[1].split(".")[0])


# --------------------------------------------------------------------------- #
# Capture hook
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "response",
    [
        RAW_IDENTITY,
        json.dumps(RAW_IDENTITY),
        [{"type": "text", "text": json.dumps(RAW_IDENTITY)}],
        {"content": [{"type": "text", "text": json.dumps(RAW_IDENTITY)}]},
        {"content": [{"type": "text", "text": "ignored"}], "structuredContent": RAW_IDENTITY},
    ],
)
def test_capture_hook_saves_the_response_verbatim(hook_env: Path, response: Any) -> None:
    pull = capture(hook_env, response)
    path = sending.find_capture(hook_env, pull)
    digest, saved = sending.read_capture(hook_env, path)
    assert digest.startswith(pull) and saved == RAW_IDENTITY
    assert pull_capture.response_payload([{"id": 1}]) == [{"id": 1}]  # a bare JSON array is kept as is


def test_capture_hook_ignores_undeclared_and_non_json(hook_env: Path) -> None:
    def run(tool: str, response: Any) -> Any:
        return pull_capture.process({"tool_name": tool, "tool_response": response}, str(hook_env))

    assert run("mcp__sending__launch_campaign", RAW_IDENTITY) is None  # not a declared read
    assert run("mcp__sending__fetch_campaign_report", RAW_IDENTITY) is None  # a read, but not a metrics tool
    assert run("mcp__notion__fetch_campaign_report", RAW_IDENTITY) is None
    error = {"isError": True, "content": [{"type": "text", "text": json.dumps({"error": {"code": 429}})}]}
    assert "returned an error" in run("mcp__sending__campaign_metrics", error)
    assert not pulls_dir(hook_env).exists()


# Real answers from the first live trial call (2026-11-26): a wrong key, and an unknown campaign
# (HTTP 200 with an empty body). Plus the other shapes sending tools document, reworded.
def metrics_note(hook_env: Path, response: Any) -> str:
    note = pull_capture.process(
        {"tool_name": "mcp__sending__campaign_metrics", "tool_response": response}, str(hook_env)
    )
    assert note is not None
    assert not pulls_dir(hook_env).exists()
    return str(note)


@pytest.mark.parametrize(
    "response",
    [
        "",
        "  ",
        [{"type": "text", "text": ""}],
        {"content": [{"type": "text", "text": ""}]},
        None,
        {},
        [],
        42,
        [{"type": "image", "data": "x"}],
    ],
)
def test_empty_answers_mean_not_found(hook_env: Path, response: Any) -> None:
    note = metrics_note(hook_env, response)  # unknown campaign: 200 with an empty body
    assert "empty answer" in note and "not found" in note and "report no numbers" in note


@pytest.mark.parametrize(
    "response",
    ["Too many requests in the last minute, slow down.", [{"type": "text", "text": "plain text, not JSON"}]],
)
def test_text_answers_are_shown_not_called_not_found(hook_env: Path, response: Any) -> None:
    note = metrics_note(hook_env, response)  # a rate limit answers in plain text
    assert "text instead of a report" in note and "not found" not in note and "try once more" in note


@pytest.mark.parametrize(
    ("body", "shown", "account"),
    [
        ({"message": "Invalid API Key"}, "Invalid API Key", True),  # the trial's wrong key: 401
        (
            {"success": False, "error": {"code": "UNAUTHORIZED", "message": "Invalid or missing API key"}},
            "Invalid",
            True,
        ),
        ({"message": "Plan expired!"}, "Plan expired!", True),
        ({"ok": False, "error": "Contact limit reached"}, "Contact limit reached", False),
        ({"statusCode": 400, "error": "Bad Request", "message": "bad id", "validation": {}}, "bad id", False),
        ({"error": "Campaign 7 does not exist"}, "Campaign 7 does not exist", False),
        ({"errors": ["x"]}, '["x"]', False),
        ({"statusCode": 404}, "404", False),  # status-only bodies are errors too
        ({"code": "NOT_FOUND"}, "NOT_FOUND", False),
        ({"status": "error"}, "error", False),
        ({"ok": False}, "no error text", False),
        ({"error": {"code": 500}}, '{"code": 500}', False),
    ],
)
def test_error_bodies_are_refused(hook_env: Path, body: Any, shown: str, account: bool) -> None:
    for response in (
        body,
        json.dumps(body),
        {"isError": True, "content": [{"type": "text", "text": json.dumps(body)}]},
    ):
        note = metrics_note(hook_env, response)
        assert "returned an error" in note and shown in note
        assert ("don't retry" in note) is account


@pytest.mark.parametrize(
    "response",
    [
        {"isError": True, "content": [{"type": "text", "text": "HTTP 401: Invalid API Key"}]},  # MCP-wrapped, not JSON
        {"isError": True, "content": []},
    ],
)
def test_mcp_errors_show_their_text(hook_env: Path, response: Any) -> None:
    note = metrics_note(hook_env, response)
    assert "returned an error" in note
    assert ("Invalid API Key" in note) is bool(response["content"])
    assert ("no error text" in note) is not bool(response["content"])


@pytest.mark.parametrize(
    "leak",
    [
        {"message": "GET /campaigns/1?api_key=sk-live-123&x=1 failed"},
        {"errors": [{"url": "x", "api_key": "sk-live-123"}]},
        {"message": "Invalid API Key: sk-live-123"},
        {"message": "GET /campaigns/1?api_key%3Dsk-live-123"},
        {"message": "sent Authorization: Bearer sk-live-123"},
        {"isError": True, "content": [{"type": "text", "text": "GET /x?apikey=sk-live-123 -> 401"}]},
        "GET /x?token=sk-live-123 timed out",
    ],
)
def test_keys_never_reach_the_note(hook_env: Path, leak: Any) -> None:
    note = metrics_note(hook_env, leak)
    assert "sk-live-123" not in note and "[hidden]" in note


def tree_state(root: Path) -> dict[str, str]:
    """Every file under root (workspace, captures, audit log) and its content hash."""
    import hashlib

    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


BAD_ANSWERS = [
    "",  # the trial's unknown campaign: 200, empty body
    {"message": "Invalid API Key"},  # the trial's wrong key: 401
    {"isError": True, "content": [{"type": "text", "text": "HTTP 401: Invalid API Key"}]},
    {"statusCode": 404},
    {"ok": False, "error": "Contact limit reached"},
    "Too many requests in the last minute, slow down.",
    '{"arms": [{"id": "a", "sent": 5',  # garbled: cut-off JSON
    "<html>502 Bad Gateway</html>",
    [{"type": "image", "data": "x"}],
    {},
    None,
]


@pytest.mark.parametrize("response", BAD_ANSWERS)
def test_bad_answers_change_nothing_and_import_nothing(hook_env: Path, tmp_path: Path, response: Any) -> None:
    """The fail-closed promise as a check on state, not on lines run: after a bad answer, every file on
    disk (workspace, capture folder, audit log) is byte-for-byte the same, and the importer has nothing to read."""
    write_adapter(hook_env, ADAPTER)
    before = tree_state(tmp_path)
    note = pull_capture.process(
        {"tool_name": "mcp__sending__campaign_metrics", "tool_response": response}, str(hook_env)
    )
    assert note is not None and "nothing was captured" in note and "Captured" not in note
    assert tree_state(tmp_path) == before  # no capture, no audit line, no snapshot: nothing written anywhere
    for pulls in ([], ["0" * 12]):
        with pytest.raises(sending.ConnectorError):
            sending.import_metrics(hook_env, pulls, pulled_by="@alex-operator", now="2026-11-20T10:00:00Z")
    assert tree_state(tmp_path) == before
    assert not list((hook_env / "snapshots").glob("*sending*"))


def test_the_state_check_sees_a_real_capture(hook_env: Path, tmp_path: Path) -> None:
    """Control for the test above: a good report does change the state, so an unchanged state means something."""
    write_adapter(hook_env, ADAPTER)
    before = tree_state(tmp_path)
    capture(hook_env, RAW_OTHER)
    assert tree_state(tmp_path) != before


def test_error_text_leaves_reports_alone() -> None:
    assert pull_capture.error_text(RAW_IDENTITY) is None
    assert pull_capture.error_text({"message": "hello", "arms": []}) is None  # a report may carry a message
    assert pull_capture.error_text([{"message": "x"}]) is None
    assert pull_capture.error_text({}) is None
    assert pull_capture.text_of(42) == ""


def test_capture_hook_limits_size_and_age(hook_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pull_capture, "MAX_BYTES", 50)
    note = pull_capture.process(
        {"tool_name": "mcp__sending__campaign_metrics", "tool_response": RAW_IDENTITY}, str(hook_env)
    )
    assert note is not None and "larger than" in note
    monkeypatch.setattr(pull_capture, "MAX_BYTES", 5 * 1024 * 1024)
    old = capture(hook_env, RAW_IDENTITY)
    stale = sending.find_capture(hook_env, old)
    os.utime(stale, (1, 1))
    capture(hook_env, RAW_OTHER)
    assert not stale.exists()


def test_capture_hook_main_fails_open(
    hook_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io

    payload = {"tool_name": "mcp__sending__campaign_metrics", "tool_response": RAW_IDENTITY, "cwd": str(hook_env)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert pull_capture.main() == 0
    assert "as pull" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO("{not json"))
    assert pull_capture.main() == 0 and capsys.readouterr().out == ""


def test_capture_hook_main_says_so_when_it_crashes(
    hook_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io

    def boom(*_: Any) -> None:
        raise RuntimeError("bug")

    def stdin(tool: str) -> None:
        payload = {"tool_name": tool, "tool_response": RAW_IDENTITY, "cwd": str(hook_env)}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))

    monkeypatch.setattr(pull_capture, "process", boom)
    stdin("mcp__sending__campaign_metrics")
    assert pull_capture.main() == 0
    assert pull_capture.CRASH_NOTE in capsys.readouterr().out  # a crash still tells Claude to report no numbers
    stdin("mcp__notion__search")
    assert pull_capture.main() == 0 and capsys.readouterr().out == ""  # not a sending-tool answer: stay quiet
    monkeypatch.setattr(pull_capture.common, "emit", boom)
    stdin("mcp__sending__campaign_metrics")
    assert pull_capture.main() == 0  # even a failing note never blocks the tool call


def test_capture_hook_main_outside_a_company_and_for_other_tools(
    hook_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io

    for tool, cwd in (("mcp__sending__campaign_metrics", tmp_path / "elsewhere"), ("mcp__notion__search", hook_env)):
        cwd.mkdir(exist_ok=True)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(cwd))
        payload = {"tool_name": tool, "tool_response": RAW_IDENTITY, "cwd": str(cwd)}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert pull_capture.main() == 0 and capsys.readouterr().out == ""


def test_prune_skips_files_it_cannot_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.json").write_text("{}")

    def gone(_: str) -> float:
        raise OSError("vanished")

    monkeypatch.setattr(pull_capture.os.path, "getmtime", gone)
    pull_capture.prune(str(tmp_path), 10**12)
    assert (tmp_path / "a.json").exists()


def test_tampered_or_foreign_captures_are_refused(hook_env: Path) -> None:
    pull = capture(hook_env, RAW_IDENTITY)
    path = sending.find_capture(hook_env, pull)
    path.write_bytes(path.read_bytes().replace(b"1200", b"9200"))
    with pytest.raises(sending.ConnectorError, match="changed after it was captured"):
        sending.read_capture(hook_env, path)
    forged = pull_capture.capture_bytes("fetch_campaign_report", "2026-11-20T10:00:00Z", RAW_IDENTITY)
    import hashlib

    fake = path.parent / f"{hashlib.sha256(forged).hexdigest()}.json"
    fake.write_bytes(forged)
    with pytest.raises(sending.ConnectorError, match="not a declared metrics tool"):
        sending.read_capture(hook_env, fake)
    for blob, message in ((b"{nope", "not valid JSON"), (b"[]", "not a capture")):
        bad = path.parent / f"{hashlib.sha256(blob).hexdigest()}.json"
        bad.write_bytes(blob)
        with pytest.raises(sending.ConnectorError, match=message):
            sending.read_capture(hook_env, bad)
    with pytest.raises(sending.ConnectorError, match="not a pull id"):
        sending.find_capture(hook_env, "xyz")
    with pytest.raises(sending.ConnectorError, match="no captured pull"):
        sending.find_capture(hook_env, "0" * 12)


def test_ambiguous_pull_ids(hook_env: Path) -> None:
    folder = pulls_dir(hook_env)
    folder.mkdir(parents=True)
    for tail in ("a", "b"):
        (folder / f"{'1' * 63}{tail}.json").write_text("{}")
    with pytest.raises(sending.ConnectorError, match="ambiguous"):
        sending.find_capture(hook_env, "1" * 12)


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
    assert len(sending.adapter_sha256(ADAPTER)) == 64


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda a: a.update(contract="other/1"), "schema"),
        (lambda a: a.update(version="2"), "schema"),
        (lambda a: a["metrics"].update(counts="per_day"), "schema"),
        (lambda a: a["metrics"]["counters"].update(opens="opened"), "unknown counters opens"),
        (lambda a: a["metrics"]["counters"].update(replies={"sum": []}), "schema"),
        (lambda a: a["metrics"]["counters"].update(replies="a..b"), "schema"),
        (lambda a: a["metrics"]["counters"]["positive_replies"].pop("ignore"), "schema"),
        (
            lambda a: a["metrics"]["counters"]["positive_replies"]["ignore"].append("INTERESTED"),
            "both counted and ignored",
        ),
        (lambda a: a["metrics"]["counters"].update(delivered={"difference": ["contacted", "calls"]}), "unmapped"),
        (lambda a: a["metrics"]["counters"].update(delivered={"difference": ["delivered", "bounces"]}), "unmapped"),
        (
            lambda a: a["metrics"]["counters"].update(replies={"difference": ["delivered", "bounces"]}),
            "directly mapped",
        ),
    ],
)
def test_bad_adapters_are_rejected(change: Any, message: str) -> None:
    adapter = copy(ADAPTER)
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


def test_every_mapped_counter_must_be_present() -> None:
    raw = copy(RAW_IDENTITY)
    del raw["arms"][1]["spam_complaints"]
    with pytest.raises(
        sending.ConnectorError, match="arm 2 spam_complaints: the tool's output has no 'spam_complaints'"
    ):
        sending.map_metrics(sending.IDENTITY_ADAPTER, raw)
    adapter = copy(sending.IDENTITY_ADAPTER)
    del adapter["metrics"]["counters"]["spam_complaints"]  # a counter the tool doesn't report is left unmapped
    assert "spam_complaints" not in sending.map_metrics(adapter, raw)["arms"][1]


def test_declared_mapping_sums_labels_and_differences() -> None:
    mapped = sending.map_metrics(ADAPTER, RAW_OTHER)
    assert mapped["campaign_ref"] == "camp-91"
    a, b = mapped["arms"]
    assert a == {
        "arm_ref": "arm-a", "contacted": 500, "bounces": 10, "replies": 20, "positive_replies": 9,
        "unsubscribes": 2, "delivered": 490,
    }  # fmt: skip
    assert (b["contacted"], b["delivered"], b["positive_replies"]) == (480, 470, 11)
    assert sending.map_metrics(ADAPTER, RAW_OTHER, campaign_ref="camp-91")["campaign_ref"] == "camp-91"
    with pytest.raises(sending.ConnectorError, match="doesn't match the campaign the tool returned"):
        sending.map_metrics(ADAPTER, RAW_OTHER, campaign_ref="camp-other")


def test_adapter_guide_example_maps_to_the_numbers_it_states() -> None:
    """docs/SENDING_ADAPTER.md's worked example must map to exactly the numbers the guide states."""
    guide = (REPO / "docs" / "SENDING_ADAPTER.md").read_text(encoding="utf-8")
    blocks = [json.loads(b) for b in re.findall(r"```json\n(.*?)```", guide, re.S)]
    adapters = [b for b in blocks if b.get("contract") == "sending/1"]
    raws = [b for b in blocks if "report" in b]
    assert len(adapters) == 1 and len(raws) == 1, "the guide needs one example adapter and one example tool output"
    assert sending.map_metrics(adapters[0], raws[0])["arms"][0] == {
        "arm_ref": "arm-a", "contacted": 500, "bounces": 10, "delivered": 490, "replies": 20,
        "positive_replies": 9, "unsubscribes": 2,
    }  # fmt: skip
    assert "contacted 500, bounces 10, delivered 490, replies 20, positive_replies 9 and unsubscribes 2" in guide


def test_soft_bounces_count_toward_the_bounce_stop() -> None:
    raw = copy(RAW_OTHER)
    raw["report"]["variants"][0]["bounce"]["soft"] = 400  # a provider deferring a sender it no longer trusts
    arm = sending.map_metrics(ADAPTER, raw)["arms"][0]
    assert (arm["bounces"], arm["delivered"]) == (406, 94)
    raw["report"]["variants"][0]["bounce"]["soft"] = "4 soft"  # a malformed soft count is refused, not dropped
    with pytest.raises(sending.ConnectorError, match="non-negative count"):
        sending.map_metrics(ADAPTER, raw)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda r: r["report"].update(variants=[]), "non-empty list"),
        (lambda r: r.pop("campaign"), "no campaign ref"),
        (lambda r: r["report"]["variants"][0].update(sent=-1), "non-negative count"),
        (lambda r: r["report"]["variants"][0].update(sent=True), "must be a count"),
        (lambda r: r["report"]["variants"][0].update(sent="lots"), "non-negative count"),
        (lambda r: r["report"]["variants"][0].update(reply_labels=[1]), "must map labels to counts"),
        (lambda r: r["report"]["variants"][0]["reply_labels"].update({"Interested - hot": 4}), "neither counts nor"),
        (lambda r: r["report"]["variants"][0]["reply_labels"].update({"INTERESTED": 1}), "twice"),
        (lambda r: r["report"]["variants"][0]["bounce"].update(hard=600), "contacted minus bounces is negative"),
        (lambda r: r["report"]["variants"][0].pop("key"), "arm 1 arm_ref: the tool's output has no 'key'"),
        (lambda r: (r.clear(), r.update(error={"code": 500})), "returned an error instead of a campaign report"),
        (lambda r: (r.clear(), r.update(message="Invalid API Key")), "returned an error instead of a campaign report"),
        (lambda r: (r.clear(), r.update(ok=False)), "returned an error instead of a campaign report"),
        (lambda r: (r.clear(), r.update(success=False)), "returned an error instead of a campaign report"),
        (lambda r: r.update(report={}, errors=[]), "no 'report.variants'"),  # an empty errors list is not an error
    ],
)
def test_mapping_errors_name_the_problem(mutate: Any, message: str) -> None:
    raw = copy(RAW_OTHER)
    mutate(raw)
    with pytest.raises(sending.ConnectorError, match=message):
        sending.map_metrics(ADAPTER, raw)


def test_paths_reach_into_lists() -> None:
    adapter = copy(ADAPTER)
    adapter["metrics"].update(arms="", campaign_ref="")
    rows = RAW_OTHER["report"]["variants"]
    assert len(sending.map_metrics(adapter, rows, campaign_ref="c-1")["arms"]) == 2
    assert sending._get({"a": [{"b": 4}]}, "a.0.b") == 4
    assert sending._get({"a": [1]}, "a.3") is sending._MISSING


def test_import_metrics_stores_a_sealed_traceable_snapshot(hook_env: Path) -> None:
    write_adapter(hook_env, ADAPTER)
    pull = capture(hook_env, RAW_OTHER)
    snap, path, _ = sending.import_metrics(hook_env, [pull], pulled_by="@alex-operator", now="2026-11-20T10:00:00Z")
    assert path == hook_env / "snapshots" / "2026-11-20T1000Z-sending-camp91734033.json"
    assert (snap["source"], snap["connector_version"]) == ("sending", "2.1.0")
    assert snap["captures"][0].startswith(pull) and snap["adapter_sha256"] == sending.adapter_sha256(ADAPTER)
    assert provenance.verify_snapshot(read_json(path)) == []
    assert "prospect" not in path.read_text()
    assert not list(pulls_dir(hook_env).iterdir())  # consumed
    assert validate_repo(hook_env) == []


def test_pages_combine_and_must_share_a_campaign(hook_env: Path) -> None:
    write_adapter(hook_env, ADAPTER)
    page1, page2 = copy(RAW_OTHER), copy(RAW_OTHER)
    page1["report"]["variants"] = page1["report"]["variants"][:1]
    page2["report"]["variants"] = page2["report"]["variants"][1:]
    pulls = [capture(hook_env, page1), capture(hook_env, page2)]
    snap, _, _ = sending.import_metrics(hook_env, pulls, pulled_by="@alex-operator", now="2026-11-20T10:00:00Z")
    assert [a["arm_ref"] for a in snap["arms"]] == ["arm-a", "arm-b"] and len(snap["captures"]) == 2
    page2["campaign"]["id"] = "camp-92"
    pulls = [capture(hook_env, page1), capture(hook_env, page2)]
    with pytest.raises(sending.ConnectorError, match="different campaigns"):
        sending.import_metrics(hook_env, pulls, pulled_by="@alex-operator", now="2026-11-21T10:00:00Z")
    assert not list(pulls_dir(hook_env).iterdir())  # deleted even when the import fails
    with pytest.raises(sending.ConnectorError, match="at least one"):
        sending.import_metrics(hook_env, [], pulled_by="@alex-operator")


def test_cumulative_counts_cannot_go_down(hook_env: Path) -> None:
    write_adapter(hook_env, ADAPTER)
    kw: dict[str, Any] = {"pulled_by": "@alex-operator"}
    sending.import_metrics(hook_env, [capture(hook_env, RAW_OTHER)], now="2026-11-20T10:00:00Z", **kw)
    partial = copy(RAW_OTHER)
    partial["report"]["variants"][0]["sent"] = 300
    with pytest.raises(sending.ConnectorError, match="arm arm-a: contacted is lower than"):
        sending.import_metrics(hook_env, [capture(hook_env, partial)], now="2026-11-21T10:00:00Z", **kw)
    one_page = copy(RAW_OTHER)
    one_page["report"]["variants"] = one_page["report"]["variants"][:1]
    with pytest.raises(sending.ConnectorError, match=r"arms arm-b were in .* but not in this pull"):
        sending.import_metrics(hook_env, [capture(hook_env, one_page)], now="2026-11-21T10:00:00Z", **kw)
    # Late bounces lower delivered and relabelled replies lower positive replies: reported, not refused.
    later = copy(RAW_OTHER)
    later["report"]["variants"][0]["bounce"]["hard"] = 9
    later["report"]["variants"][0]["reply_labels"]["interested"] = 6
    later["report"]["variants"][0]["reply_labels"]["not_interested"] = 10
    _, _, warnings = sending.import_metrics(hook_env, [capture(hook_env, later)], now="2026-11-21T10:00:00Z", **kw)
    assert warnings == [
        "arm arm-a: delivered, positive_replies lower than in 2026-11-20T1000Z-sending-camp91734033.json",
        "connectors/sending.json maps no spam_complaints count, so the spam complaint rate guardrail can't fire; "
        "map it if the tool reports it, or watch that rate in the sending tool",
    ]
    # A new mapping (new version) starts a new series, so it isn't compared with the old one.
    write_adapter(hook_env, {**ADAPTER, "version": "2.2.0", "notes": "remapped"})
    sending.import_metrics(hook_env, [capture(hook_env, partial)], now="2026-11-22T10:00:00Z", **kw)


def test_metrics_tools_must_be_reads(client_repo: Path) -> None:
    client = read_json(client_repo / "client.json")
    client["connectors"]["sending"]["metrics_tools"] = ["export_everything"]
    (client_repo / "client.json").write_text(json.dumps(client))
    assert any("metrics_tools not in read_tools" in str(i) for i in validate_repo(client_repo))
    assert sending.metrics_tools(client) == frozenset()
    with pytest.raises(sending.ConnectorError, match=r"no readable client\.json"):
        sending._client(client_repo / "nowhere")
    (client_repo / "client.json").write_text("[]")
    with pytest.raises(sending.ConnectorError, match="no company id"):
        sending._client(client_repo)


def test_same_minute_pull_has_a_clear_error(hook_env: Path) -> None:
    kw: dict[str, Any] = {"pulled_by": "@alex-operator", "now": "2026-11-20T10:00:00Z"}
    sending.import_metrics(hook_env, [capture(hook_env, RAW_IDENTITY)], **kw)
    with pytest.raises(sending.ConnectorError, match="after the minute turns"):
        sending.import_metrics(hook_env, [capture(hook_env, RAW_IDENTITY)], **kw)


def test_changed_mapping_without_a_version_bump_is_flagged(
    hook_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_adapter(hook_env, ADAPTER)
    kw: dict[str, Any] = {"pulled_by": "@alex-operator"}
    sending.import_metrics(hook_env, [capture(hook_env, RAW_OTHER)], now="2026-11-20T10:00:00Z", **kw)
    changed = copy(ADAPTER)
    changed["metrics"]["counters"]["positive_replies"]["count"].append("not_interested")
    changed["metrics"]["counters"]["positive_replies"]["ignore"].remove("not_interested")
    write_adapter(hook_env, changed)
    issues = [str(i) for i in validate_repo(hook_env)]
    assert any("bump the version" in i for i in issues)
    with pytest.raises(sending.ConnectorError, match=r"is version 2\.1\.0, which .* Give the file a new version"):
        sending.import_metrics(hook_env, [capture(hook_env, RAW_OTHER)], now="2026-11-21T10:00:00Z", **kw)
    monkeypatch.setattr(sending, "_check_version", lambda *a: None)  # a workspace from before imports refused it
    sending.import_metrics(hook_env, [capture(hook_env, RAW_OTHER)], now="2026-11-21T10:00:00Z", **kw)
    issues = [str(i) for i in validate_repo(hook_env)]
    assert any("adapter 2.1.0 used 2 different mappings" in i for i in issues)


def test_cli_metrics(hook_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_adapter(hook_env, ADAPTER)
    pull = capture(hook_env, RAW_OTHER)
    rc = sending.main(["--root", str(hook_env), "metrics", "--pull", pull, "--now", "2026-11-20T10:00:00Z"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["path"] == "snapshots/2026-11-20T1000Z-sending-camp91734033.json"
    assert (out["id"], out["adapter_version"]) == ("snap-20261120T1000Z-sending-camp91734033", "2.1.0")
    pull = capture(hook_env, RAW_IDENTITY)
    args = ["--root", str(hook_env), "metrics", "--pull", pull, "--pulled-by", "sam-ops", "--no-index"]
    assert sending.main([*args, "--campaign-ref", "c2"]) == 1  # identity paths don't fit this adapter
    assert "no 'report.variants'" in capsys.readouterr().err
    write_adapter(hook_env, sending.IDENTITY_ADAPTER)
    pull = capture(hook_env, RAW_IDENTITY)
    assert sending.main(["--root", str(hook_env), "metrics", "--pull", pull, "--pulled-by", "sam-ops"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert read_json(hook_env / out["path"])["pulled_by"] == "@sam-ops"
    assert sending.main(["--root", str(hook_env), "metrics", "--pull", "deadbeef0000"]) == 1
    assert "no captured pull" in capsys.readouterr().err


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
    assert rc == 0 and out["status"] == "draft" and out["file_removed"] is True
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


# --------------------------------------------------------------------------- #
# Edge cases
# --------------------------------------------------------------------------- #


def test_real_capture_root_is_under_the_home_folder() -> None:
    assert REAL_CAPTURE_ROOT("acme").parts[-4:] == (".config", "gtm", "pulls", "acme")


def test_build_playbook_without_cap_or_warmup() -> None:
    seq = {k: v for k, v in SEQUENCE.items() if k not in ("daily_cap_per_inbox", "warmup_required")}
    pb, _ = sending.build_playbook(seq, slug="x-y", title="Some title", today=date(2026, 11, 20), compliance=ATTESTED)
    assert set(pb["deliverability"]) == {"tracking"}


def test_read_object_and_discard_raw(client_repo: Path) -> None:
    bad = client_repo / "bad.json"
    bad.write_text("{nope")
    with pytest.raises(sending.ConnectorError, match="not valid JSON"):
        sending._read_object(bad)
    bad.write_text("[]")
    with pytest.raises(sending.ConnectorError, match="JSON object"):
        sending._read_object(bad)
    assert sending._discard_raw(client_repo, bad, keep=True) is False
    assert sending._discard_raw(client_repo, bad, keep=False) is False  # outside the scratch folder
    assert bad.exists()


def test_import_metrics_passes_other_store_errors_through(hook_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(root: Path, snap: Any) -> Path:
        raise sending.SnapshotError("disk says no")

    monkeypatch.setattr(sending, "store", broken)
    with pytest.raises(sending.SnapshotError, match="disk says no"):
        sending.import_metrics(hook_env, [capture(hook_env, RAW_IDENTITY)], pulled_by="@alex-operator")


def test_import_metrics_without_reindex(hook_env: Path) -> None:
    before = (hook_env / "index.json").read_text()
    sending.import_metrics(hook_env, [capture(hook_env, RAW_IDENTITY)], pulled_by="@alex-operator", reindex=False)
    assert (hook_env / "index.json").read_text() == before


def test_rollback_keeps_other_files_and_removes_a_new_index(client_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import gtm.safety.validation

    real = gtm.safety.validation.validate_repo
    calls: list[int] = []

    def flaky(root: Path, *a: Any, **kw: Any) -> list[Any]:
        calls.append(1)
        if len(calls) == 1:
            return list(real(root, *a, **kw))
        (root / "bodies" / "keep.md").write_text("someone else's file")
        return ["new problem"]

    (client_repo / "index.json").unlink()
    monkeypatch.setattr(gtm.safety.validation, "validate_repo", flaky)
    with pytest.raises(sending.ConnectorError, match="not saved"):
        sending.import_sequence(client_repo, SEQUENCE, slug="x-y", title="Some title", compliance=ATTESTED)
    assert (client_repo / "bodies" / "keep.md").exists()
    assert not (client_repo / "index.json").exists()


def test_an_impossible_count_is_refused_and_a_stored_glitch_can_be_retired(hook_env: Path) -> None:
    """Stress trial 2, problem 7: one absurd report must not be stored, and one that was must not lock the
    campaign out."""
    write_adapter(hook_env, ADAPTER)
    kw: dict[str, Any] = {"pulled_by": "@alex-operator"}
    absurd = copy(RAW_OTHER)
    absurd["report"]["variants"][0]["sent"] = 10**18
    with pytest.raises(snapshots.SnapshotError, match="arm arm-a: contacted is 1,000,000,000,000,000,000, more than"):
        sending.import_metrics(hook_env, [capture(hook_env, absurd)], now="2026-11-20T10:00:00Z", **kw)
    assert not (hook_env / "snapshots").exists() or not list((hook_env / "snapshots").glob("*.json"))
    assert list(pulls_dir(hook_env).glob("*.json")) == []
    # A glitch under the cap gets stored, and the next real pull looks like it went backwards...
    glitch = copy(RAW_OTHER)
    glitch["report"]["variants"][0]["sent"] = 9_000_000
    _, bad, _ = sending.import_metrics(hook_env, [capture(hook_env, glitch)], now="2026-11-20T11:00:00Z", **kw)
    with pytest.raises(sending.ConnectorError, match=rf"usual cause. Only if {bad.name} itself is wrong .*retire"):
        sending.import_metrics(hook_env, [capture(hook_env, RAW_OTHER)], now="2026-11-21T10:00:00Z", **kw)
    # ...until it is retired with a reason; then the real pull imports.
    snapshots.retire(hook_env, bad.name, reason="the tool reported 9 million sends", by="@alex-operator")
    snap, _, warnings = sending.import_metrics(
        hook_env, [capture(hook_env, RAW_OTHER)], now="2026-11-21T10:01:00Z", **kw
    )
    assert snap["arms"][0]["contacted"] == 500 and warnings == sending.unguarded(ADAPTER)
