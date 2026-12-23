"""One company testing on email, LinkedIn and phone at once: each channel has its own adapter and its own guardrails.
All counts here are made up (simulated)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from conftest import ARMS_AB, T0, add_snapshot, ts
from test_sending_connector import capture, copy, hook_env, write_adapter  # noqa: F401  (hook_env is a fixture)

from gtm.brain import loop
from gtm.core.util import read_frontmatter, read_json, write_frontmatter, write_json
from gtm.digest import friday_prep
from gtm.digest.report import ledger, to_html
from gtm.experiments import entries, prereg, provenance, stats
from gtm.safety.validation import recheck_errors, validate_repo
from gtm.sending import connector as sending
from gtm.sending import snapshots
from gtm.sending.snapshots import SnapshotError, normalize_arm

ARMS = [{"id": "A", "role": "control"}, {"id": "B", "role": "treatment"}]
LINKEDIN = "linkedin_positive_reply_rate"
PHONE = "phone_meeting_rate"


def linkedin(accepted: int, positive: int, **extra: int) -> dict[str, int]:
    return {"contacted": accepted * 3, "connection_requests_sent": accepted * 3,
            "connection_requests_accepted": accepted, "replies": positive * 2, "positive_replies": positive,
            "unsubscribes": 0} | extra  # fmt: skip


def phone(connects: int, meetings: int, **extra: int) -> dict[str, int]:
    return {"contacted": connects * 4, "calls": connects * 5, "connects": connects, "meetings": meetings,
            "unsubscribes": 0} | extra  # fmt: skip


COUNTS = {"linkedin": linkedin(600, 30), "phone": phone(600, 30)}


def adapter(channel: str, **change: Any) -> dict[str, Any]:
    out: dict[str, Any] = copy(sending.IDENTITY_ADAPTER)
    out["metrics"]["counters"] = {name: name for name in COUNTS[channel]}
    return out | change


def write_channel(root: Path, channel: str, doc: Any) -> Path:
    path = root / "connectors" / f"sending-{channel}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    return path


def report(channel: str, **change: int) -> dict[str, Any]:
    rows = [{"arm_ref": ref, **COUNTS[channel], **change} for ref in ("A", "B")]
    return {"campaign_ref": f"opener:{channel}", "arms": rows}


def load(root: Path, channel: str, raw: Any, day: float = 1) -> Any:
    return sending.import_metrics(
        root, [capture(root, raw)], pulled_by="@alex-operator", channel=channel, now=ts(day).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


# --------------------------------------------------------------------------- #
# Adapters
# --------------------------------------------------------------------------- #


def test_email_linkedin_and_phone_each_read_through_their_own_adapter(hook_env: Path) -> None:  # noqa: F811
    write_adapter(hook_env, sending.IDENTITY_ADAPTER)
    for channel in COUNTS:  # both at version 1.0.0, like email's: a version belongs to one channel's file
        write_channel(hook_env, channel, adapter(channel))
    email = {k: 0 for k in sending.CONTRACT_COUNTERS} | {"contacted": 100, "delivered": 99, "bounces": 1}
    raw = {"campaign_ref": "opener:email", "arms": [{"arm_ref": r, **email} for r in "AB"]}
    snap, _, warnings = load(hook_env, "email", raw)
    assert snap["channel"] == "email" and warnings == []
    for channel, counts in COUNTS.items():
        snap, _, warnings = load(hook_env, channel, report(channel))
        assert snap["channel"] == channel and snap["arms"][0] == {"arm_ref": "A", **counts}
        assert warnings == [] and "not_measured" not in snap
    assert validate_repo(hook_env) == []


def test_a_channel_with_no_file_of_its_own_reads_the_shared_one(hook_env: Path) -> None:  # noqa: F811
    assert sending.load_adapter(hook_env, "linkedin") == sending.IDENTITY_ADAPTER
    write_adapter(hook_env, adapter("linkedin", version="3.0.0"))
    assert sending.load_adapter(hook_env, "linkedin")["version"] == "3.0.0"
    snap, _, _ = load(hook_env, "linkedin", report("linkedin"))
    assert snap["connector_version"] == "3.0.0" and validate_repo(hook_env) == []
    write_adapter(hook_env, adapter("phone", version="3.0.0"))  # the same version, another mapping
    assert any("bump the version" in str(i) and "sending.json" in str(i) for i in validate_repo(hook_env))


def test_a_channel_name_can_never_point_at_another_file(client_repo: Path) -> None:
    write_adapter(client_repo, sending.IDENTITY_ADAPTER)
    (client_repo / "connectors" / "sending-x").mkdir()
    write_json(client_repo / "connectors" / "secret.json", {"version": "9.9.9"})
    write_channel(client_repo, "email", adapter("phone", version="9.9.9"))
    for channel in ("email", "x/../secret", "../client", "carrier_pigeon", ""):
        assert sending.adapter_path(client_repo, channel) == sending.ADAPTER_PATH
        assert sending.load_adapter(client_repo, channel)["version"] == "1.0.0"


def test_errors_and_warnings_name_the_file_to_fix(hook_env: Path) -> None:  # noqa: F811
    write_adapter(hook_env, sending.IDENTITY_ADAPTER)
    doc = adapter("linkedin")
    del doc["metrics"]["counters"]["unsubscribes"]
    write_channel(hook_env, "linkedin", doc)
    _, _, warnings = load(hook_env, "linkedin", report("linkedin"))
    [warning] = warnings
    assert warning.startswith("connectors/sending-linkedin.json maps no unsubscribes count")
    short = report("linkedin")
    del short["arms"][1]["replies"]
    with pytest.raises(sending.ConnectorError, match=r"no 'replies' \(check connectors/sending-linkedin\.json\)"):
        load(hook_env, "linkedin", short, 2)
    doc["metrics"]["counters"]["replies"] = {"labels": "labels", "count": ["yes"], "ignore": ["no"]}
    write_channel(hook_env, "linkedin", doc | {"version": "1.1.0"})
    with pytest.raises(sending.ConnectorError, match=r"which connectors/sending-linkedin\.json neither counts"):
        load(hook_env, "linkedin", report("linkedin", labels={"maybe": 1}), 3)


@pytest.mark.parametrize(
    ("doc", "message"),
    [("{nope", "sending-linkedin.json is not valid JSON"), ("[]", "sending-linkedin.json must be a JSON object"),
     ('{"version": "1.0.0"}', "sending-linkedin.json: ")],
)  # fmt: skip
def test_a_broken_channel_adapter_stops_that_channel_and_fails_validation(
    client_repo: Path, doc: str, message: str
) -> None:
    write_adapter(client_repo, sending.IDENTITY_ADAPTER)
    write_channel(client_repo, "linkedin", doc)
    with pytest.raises(sending.ConnectorError, match=message):
        sending.load_adapter(client_repo, "linkedin")
    assert sending.load_adapter(client_repo) == sending.IDENTITY_ADAPTER  # email is not affected
    assert any(message in str(i) for i in validate_repo(client_repo))


@pytest.mark.parametrize("name", ["sending-linkdin.json", "sending-email.json", "sending_linkedin.json", "linkedin.json", "Phone.json"])
def test_an_adapter_file_no_channel_reads_fails_validation(client_repo: Path, name: str) -> None:
    """A misspelled name would leave the channel on the shared mapping without a word."""
    (client_repo / "connectors").mkdir()
    write_json(client_repo / "connectors" / name, sending.IDENTITY_ADAPTER)
    [issue] = validate_repo(client_repo)
    assert name in str(issue) and "no channel reads this file: use sending-linkedin.json, sending-phone.json" in str(issue)


def test_a_channel_mapping_changed_under_the_same_version_is_flagged(hook_env: Path) -> None:  # noqa: F811
    path = write_channel(hook_env, "phone", adapter("phone"))
    load(hook_env, "phone", report("phone"))
    doc = json.loads(path.read_text())
    doc["metrics"]["counters"]["meetings"] = "connects"
    write_channel(hook_env, "phone", doc)
    [issue] = validate_repo(hook_env)
    assert "sending-phone.json" in str(issue) and "bump the version" in str(issue)


@pytest.mark.parametrize(
    ("channel", "field"), [("linkedin", "connection_requests_sent"), ("phone", "calls"), ("phone", "contacted")]
)
def test_a_partial_pull_is_refused_on_every_channel(hook_env: Path, channel: str, field: str) -> None:  # noqa: F811
    write_channel(hook_env, channel, adapter(channel))
    load(hook_env, channel, report(channel))
    less = {field: COUNTS[channel][field] - 1}
    with pytest.raises(sending.ConnectorError, match=f"arm A: {field} is lower than in"):
        load(hook_env, channel, report(channel, **less), 2)


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #


def test_every_channel_with_a_metric_has_guardrails() -> None:
    assert set(stats.CHANNEL_GUARDRAILS) == set(stats.CHANNEL_PRIMARY_METRIC)
    for channel, metric in stats.CHANNEL_PRIMARY_METRIC.items():
        assert stats.guardrails_for(metric) == stats.channel_guardrails(channel) != ()
    for metric in ("reply_rate", "meetings_per_1k", "closed_won_per_1k"):
        assert stats.guardrails_for(metric) == stats.GUARDRAILS
    assert stats.channel_guardrails("carrier_pigeon") == stats.GUARDRAILS


@pytest.mark.parametrize(("metric", "make"), [(LINKEDIN, linkedin), (PHONE, phone)])
def test_a_channel_is_judged_on_its_own_guardrail(metric: str, make: Any) -> None:
    def judge(b: dict[str, int], engine: str = stats.ENGINE) -> dict[str, Any]:
        return stats.analyze({"A": make(1000, 20), "B": b}, ARMS, metric, engine=engine)

    clean = judge(make(1000, 60))
    assert (clean["outcome"], clean["confidence"], clean["guardrails_ok"]) == ("win", "high", True)
    assert "guardrails_not_measured" not in clean and "bounce_rate" not in clean["per_arm"]["B"]
    asked_to_stop = judge(make(1000, 60, unsubscribes=40))
    assert asked_to_stop["outcome"] == "loss" and asked_to_stop["guardrails_ok"] is False
    watched = judge(make(1000, 60, unsubscribes=11))
    assert (watched["outcome"], watched["confidence"]) == ("win", "low")
    blind = {k: v for k, v in make(1000, 60).items() if k != "unsubscribes"}
    unmeasured = judge(blind)  # not counted is never read as nobody asked
    assert (unmeasured["outcome"], unmeasured["confidence"]) == ("win", "low")
    assert unmeasured["guardrails_not_measured"] == ["unsubscribe_rate"]
    old = judge(make(1000, 60), "gtm.stats/2")  # how it was judged before: email's guardrails, never measured
    assert old["confidence"] == "low" and "bounce_rate" in old["guardrails_not_measured"]


def test_email_results_are_the_same_as_before() -> None:
    def email(positive: int, spam: int) -> dict[str, int]:
        return {"contacted": 1010, "delivered": 1000, "bounces": 10, "positive_replies": positive,
                "spam_complaints": spam, "unsubscribes": 2}  # fmt: skip

    for spam in (0, 1, 9):
        counts = {"A": email(20, 0), "B": email(60, spam)}
        old, new = (stats.analyze(counts, ARMS, "positive_reply_rate", engine=e) for e in ("gtm.stats/2", stats.ENGINE))
        assert new["method"].pop("engine") == "gtm.stats/3" and old["method"].pop("engine") == "gtm.stats/2"
        assert old == new


# --------------------------------------------------------------------------- #
# A LinkedIn test, plan to result
# --------------------------------------------------------------------------- #


@pytest.fixture
def linkedin_repo(client_repo: Path) -> entries.ClientRepo:
    client = read_json(client_repo / "client.json")
    write_json(client_repo / "client.json", client | {"channels": ["email", "linkedin", "phone"]})
    out = entries.ClientRepo(client_repo)
    out.reindex()
    return out


def start(repo: entries.ClientRepo) -> str:
    path = entries.plan(
        repo, daily_sends=10, planned_per_arm=1000, slug="opener", channel="linkedin", arms=ARMS_AB, now=T0,
        hypothesis="Question openers lift positive replies for technical buyers with an audit trigger.",
        pattern_keys=["subject_line.question"],
    )  # fmt: skip
    dec_id = "dec-" + path.stem[:10].replace("-", "") + path.stem[10:]
    entries.lock(repo, dec_id, T0)
    return dec_id


def pull(repo: entries.ClientRepo, day: float, a: dict[str, int], b: dict[str, int]) -> str:
    arms = {"A": a, "B": b}
    return str(add_snapshot(repo.root, arms, ts(day), campaign_ref="opener:linkedin", channel="linkedin")["id"])


def attach(repo: entries.ClientRepo, dec_id: str, snap: str) -> None:
    entries.attach_snapshot(repo, dec_id, {"A": (snap, "A"), "B": (snap, "B")})


def test_a_linkedin_win_reaches_medium_and_validates(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(600, 40)))
    results = entries.conclude(linkedin_repo, dec_id, ts(20))["results"]
    assert (results["outcome"], results["confidence"]) == ("win", "medium")
    assert validate_repo(linkedin_repo.root) == []


def test_people_asking_to_stop_can_end_a_linkedin_test_early_as_a_loss(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    few = pull(linkedin_repo, 2, linkedin(90, 3), linkedin(90, 6, unsubscribes=9))
    attach(linkedin_repo, dec_id, few)
    with pytest.raises(entries.EntryError) as err:
        entries.conclude(linkedin_repo, dec_id, ts(2))
    assert "arm B is over a guardrail limit on 90 connection_requests_accepted" in str(err.value)
    assert "an early stop needs 100 connection_requests_accepted" in str(err.value)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 3, linkedin(120, 3), linkedin(120, 8, unsubscribes=12)))
    results = entries.conclude(linkedin_repo, dec_id, ts(3))["results"]
    assert results["outcome"] == "loss" and results["per_arm"]["B"]["guardrail_breaches"] == ["unsubscribe_rate"]
    assert validate_repo(linkedin_repo.root) == []


def test_a_watched_linkedin_win_is_rechecked_on_accepted_requests(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(600, 40, unsubscribes=7)))
    d = entries.conclude(linkedin_repo, dec_id, ts(20))
    assert d["results"]["confidence"] == "low"
    assert prereg.recheck_target(d["results"]) == {"arm": "B", "at_delivered": 1200}
    pull(linkedin_repo, 30, linkedin(1100, 28), linkedin(1100, 74, unsubscribes=7))
    with pytest.raises(entries.EntryError, match="has 1100 connection_requests_accepted; the re-check waits for 1200"):
        entries.recheck(linkedin_repo, dec_id, ts(30))
    pull(linkedin_repo, 40, linkedin(1200, 30), linkedin(1200, 80, unsubscribes=8))
    with pytest.raises(entries.EntryError, match="reached 1200 connection_requests_accepted in"):
        entries.recheck(linkedin_repo, dec_id, ts(41))
    pull(linkedin_repo, 48, linkedin(1300, 32), linkedin(1300, 86, unsubscribes=9))
    done = entries.recheck(linkedin_repo, dec_id, ts(48))
    assert done["results"]["per_arm"]["B"]["unsubscribe_rate"] == 0.0075  # 9 of the 1,200 set at conclusion
    assert (done["results"]["outcome"], done["results"]["confidence"]) == ("win", "medium")
    assert "1200 connection_requests_accepted set at conclusion" in done["results"]["warnings"][0]
    assert validate_repo(linkedin_repo.root) == []
    done["recheck"]["late_snapshot"] = done["arm_map"]["B"]["snapshot"]  # chosen by hand, not by the rule
    [problem] = recheck_errors(done, provenance.load_snapshots(linkedin_repo.root), linkedin_repo.config)
    assert "with arm B at 1200 connection_requests_accepted)" in problem


def test_a_first_pull_far_past_a_linkedin_target_spends_the_recheck(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(600, 40, unsubscribes=7)))
    entries.conclude(linkedin_repo, dec_id, ts(20))
    pull(linkedin_repo, 40, linkedin(1500, 38), linkedin(1500, 100, unsubscribes=8))
    with pytest.raises(entries.EntryError, match="at 1500 connection_requests_accepted, more than 10% past 1200"):
        entries.recheck(linkedin_repo, dec_id, ts(48))


def test_a_linkedin_result_from_the_old_rules_still_verifies(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(600, 40)))
    entries.conclude(linkedin_repo, dec_id, ts(20))
    path, d, body = linkedin_repo.decision(dec_id)
    snaps = provenance.load_snapshots(linkedin_repo.root)
    d["results"], _, _ = provenance.compute_results(d, snaps, linkedin_repo.config, "gtm.stats/2")
    write_frontmatter(path, d, body)
    linkedin_repo.reindex()
    assert validate_repo(linkedin_repo.root) == []
    [row] = entries.rejudge(linkedin_repo)
    assert row["was"] == {"outcome": "win", "confidence": "low"}
    assert row["now"] == {"outcome": "win", "confidence": "medium"}


def test_rejudge_lists_nothing_when_only_the_engine_label_moved(run_experiment: Any, repo: entries.ClientRepo) -> None:
    dec_id, _ = run_experiment()
    path, d, body = repo.decision(dec_id)
    d["results"]["method"]["engine"] = "gtm.stats/2"
    write_frontmatter(path, d, body)
    repo.reindex()
    assert validate_repo(repo.root) == [] and entries.rejudge(repo) == []


def test_the_digest_counts_a_linkedin_test_in_accepted_requests(
    linkedin_repo: entries.ClientRepo, tmp_path: Path
) -> None:
    dec_id = start(linkedin_repo)
    shutil.copytree(linkedin_repo.root / "shared", tmp_path / "home" / "shared")
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(620, 40)))
    text, actions = loop.digest_text(linkedin_repo.root, tmp_path / "home", ts(20))
    assert "smallest arm 600 of 500 connection_requests_accepted (as of the last pull)" in text
    assert f"Conclude `{dec_id}`: its planned run and sample size are reached." in actions
    done = entries.conclude(linkedin_repo, dec_id, ts(20))
    assert friday_prep._smallest_arm(done) == 600  # a lesson's sample size, never a false 0


@pytest.mark.parametrize(
    ("counts", "message"),
    [
        (linkedin(5, 1, positive_replies=6, replies=6), "positive_replies exceeds connection_requests_accepted"),
        (phone(5, 1, calls=4), "connects exceeds calls"),
        (phone(5, 6), "meetings exceeds connects"),
    ],
)
def test_impossible_counts_are_refused_before_they_are_stored(counts: dict[str, int], message: str) -> None:
    with pytest.raises(SnapshotError, match=message):
        normalize_arm({"arm_ref": "A", **counts}, "phone" if "calls" in counts else "linkedin")


def test_email_rows_that_also_carry_linkedin_counts_are_not_held_to_linkedins_limits() -> None:
    arm = {"arm_ref": "A", "delivered": 490, "replies": 20, "positive_replies": 9, "connection_requests_accepted": 0}
    assert normalize_arm(arm) == arm


# --------------------------------------------------------------------------- #
# What the council found (2026-12-23)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("channel", "metric", "own"),
    [("linkedin", "meetings_per_1k", LINKEDIN), ("linkedin", "reply_rate", LINKEDIN), ("phone", LINKEDIN, PHONE),
     ("email", PHONE, "positive_reply_rate")],
)  # fmt: skip
def test_a_test_must_be_planned_on_its_own_channels_measure(
    linkedin_repo: entries.ClientRepo, channel: str, metric: str, own: str
) -> None:
    """Otherwise its sample could never fill, and no safety stop could fire however many people asked to stop."""
    plan = {"daily_sends": 10, "planned_per_arm": 1000, "slug": "opener", "arms": ARMS_AB, "now": T0,
            "hypothesis": "Question openers lift positive replies for technical buyers with an audit trigger.",
            "pattern_keys": ["subject_line.question"], "channel": channel}  # fmt: skip
    with pytest.raises(entries.EntryError, match=f"a {channel} test counts .*: use {own}"):
        entries.plan(linkedin_repo, primary_metric=metric, **plan)
    dec_id = "dec-" + entries.plan(linkedin_repo, **plan).stem[:10].replace("-", "")
    [path] = (linkedin_repo.root / "decisions").glob("*opener*.md")
    d, body = read_frontmatter(path)
    assert str(d["id"]).startswith(dec_id)
    d["prereg"]["primary_metric"] = metric  # edited by hand after planning
    write_frontmatter(path, d, body)
    linkedin_repo.reindex()
    with pytest.raises(prereg.PreregError, match=f"use {own}"):
        prereg.lock(d, T0)
    assert prereg.check_design(d) == []  # one locked before this rule can still finish


def test_metric_fit_is_only_asked_of_a_known_channel_and_metric() -> None:
    for d in ({"type": "strategy", "channel": "linkedin"}, {"type": "ab_test", "channel": "linkedin"},
              {"type": "ab_test", "channel": "carrier_pigeon", "prereg": {"primary_metric": PHONE}}):  # fmt: skip
        assert prereg.check_metric_fits(d) == []


def test_people_who_stop_without_accepting_are_never_read_as_zero_percent() -> None:
    rules = stats.channel_guardrails("linkedin")
    nobody = linkedin(0, 0, connection_requests_sent=600, unsubscribes=200)
    assert stats.guardrail_rates(nobody, rules) == {"unsubscribe_rate": 1.0}
    assert stats.guardrail_breaches(nobody, None, rules) == ["unsubscribe_rate"]
    assert stats.guardrail_rates(linkedin(0, 0), rules) == {"unsubscribe_rate": 0.0}


def test_two_channels_sharing_a_file_and_a_campaign_id_do_not_block_each_other(hook_env: Path) -> None:  # noqa: F811
    write_adapter(hook_env, adapter("linkedin"))
    big, small = report("linkedin"), report("linkedin", contacted=50, connection_requests_sent=50,
                                            connection_requests_accepted=30)  # fmt: skip
    load(hook_env, "phone", big)
    assert load(hook_env, "linkedin", small, 2)[0]["channel"] == "linkedin"


def test_a_new_mapping_needs_a_new_version_before_it_is_stored(hook_env: Path) -> None:  # noqa: F811
    """Copying sending.json for LinkedIn and keeping its version once left validation failing for good."""
    write_adapter(hook_env, sending.IDENTITY_ADAPTER)
    everything = {k: 0 for k in sending.IDENTITY_ADAPTER["metrics"]["counters"]}
    first = report("linkedin")
    first["arms"] = [everything | {"delivered": 1800} | a for a in first["arms"]]
    load(hook_env, "linkedin", first)
    write_channel(hook_env, "linkedin", adapter("linkedin"))
    with pytest.raises(sending.ConnectorError, match=r"sending-linkedin\.json is version 1\.0\.0.*Give the file a new"):
        load(hook_env, "linkedin", report("linkedin"), 2)
    assert len(list((hook_env / "snapshots").glob("*.json"))) == 1
    write_channel(hook_env, "linkedin", adapter("linkedin", version="1.1.0"))
    load(hook_env, "linkedin", report("linkedin"), 2)
    assert validate_repo(hook_env) == []


@pytest.mark.parametrize("kind", ["broken link", "folder"])
@pytest.mark.parametrize("name", ["sending.json", "sending-linkedin.json"])
def test_an_adapter_that_is_not_a_file_stops_the_import(client_repo: Path, name: str, kind: str) -> None:
    path = client_repo / "connectors" / name
    path.parent.mkdir()
    path.symlink_to(client_repo / "gone.json") if kind == "broken link" else path.mkdir()
    with pytest.raises(sending.ConnectorError, match=f"{name} is a folder or a broken link"):
        sending.load_adapter(client_repo, "linkedin")
    assert any("is a folder or a broken link" in str(i) for i in validate_repo(client_repo))


@pytest.mark.parametrize("main", [sending.main, snapshots.main])
def test_a_misspelled_channel_is_refused(main: Any, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["metrics", "--pull", "a" * 12] if main is sending.main else ["--source", "manual", "--stdin"]
    with pytest.raises(SystemExit):
        main([*args, "--channel", "linkdin"])
    assert "invalid choice: 'linkdin'" in capsys.readouterr().err


def test_the_report_says_what_linkedin_counts_are_out_of(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(600, 40)))
    entries.conclude(linkedin_repo, dec_id, ts(20))
    name, [row] = ledger(linkedin_repo.root)
    assert "B: 40 positive replies of 600 connection requests accepted (6.7%)" in row["counts"]
    page = to_html(name, [row], "2026-12-23")
    assert "email tests" not in page and "people asking to stop for LinkedIn and phone" in page


# --------------------------------------------------------------------------- #
# Tests planned or judged before channels had rules of their own
# --------------------------------------------------------------------------- #


def test_a_plan_on_the_wrong_measure_can_still_be_abandoned(linkedin_repo: entries.ClientRepo) -> None:
    path = entries.plan(
        linkedin_repo, daily_sends=10, planned_per_arm=1000, slug="opener", channel="linkedin", arms=ARMS_AB, now=T0,
        hypothesis="Question openers lift positive replies for technical buyers with an audit trigger.",
        pattern_keys=["subject_line.question"],
    )  # fmt: skip
    d, body = read_frontmatter(path)
    d["prereg"]["primary_metric"] = "positive_reply_rate"  # what a plan made before this was refused can hold
    write_frontmatter(path, d, body)
    linkedin_repo.reindex()
    with pytest.raises(entries.EntryError, match="use linkedin_positive_reply_rate"):
        entries.lock(linkedin_repo, d["id"], T0)
    assert entries.abandon(linkedin_repo, d["id"], "planned on email's measure", T0)["status"] == "abandoned"
    assert validate_repo(linkedin_repo.root) == []


def test_a_win_watched_only_under_the_old_rules_is_rejudged_not_rechecked(linkedin_repo: entries.ClientRepo) -> None:
    """Re-checking it once mixed two engines' rules and left validation failing for good."""
    dec_id = start(linkedin_repo)
    a, b = (linkedin(600, n, delivered=600, bounces=0, spam_complaints=c) for n, c in ((15, 0), (40, 1)))
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, a, b))
    entries.conclude(linkedin_repo, dec_id, ts(20))
    path, d, body = linkedin_repo.decision(dec_id)
    snaps = provenance.load_snapshots(linkedin_repo.root)
    d["results"], _, _ = provenance.compute_results(d, snaps, linkedin_repo.config, "gtm.stats/2")
    assert prereg.recheck_target(d["results"]) == {"arm": "B", "at_delivered": 1200}
    write_frontmatter(path, d, body)
    linkedin_repo.reindex()
    before = path.read_text()
    with pytest.raises(entries.EntryError, match=rf"rejudge {dec_id} --apply\. Nothing was changed"):
        entries.recheck(linkedin_repo, dec_id, ts(48))
    assert path.read_text() == before
    entries.rejudge(linkedin_repo, dec_id, apply=True, now=ts(48))
    assert linkedin_repo.decision(dec_id)[1]["results"]["confidence"] == "medium"
    assert validate_repo(linkedin_repo.root) == []


@pytest.mark.parametrize("engine", ["gtm.stats/1", "gtm.stats/2"])
def test_older_engines_keep_emails_guardrails_by_name(engine: str) -> None:
    assert stats.guardrails_for(LINKEDIN, engine) is stats.GUARDRAILS
    assert stats.guardrails_for(LINKEDIN, "gtm.stats/4") is stats.CHANNEL_GUARDRAILS["linkedin"]


# --------------------------------------------------------------------------- #
# What an import tells a person
# --------------------------------------------------------------------------- #


def test_an_import_names_every_version_over_its_limit_however_small(hook_env: Path) -> None:  # noqa: F811
    write_channel(hook_env, "linkedin", adapter("linkedin"))
    small = {"campaign_ref": "opener:linkedin", "arms": [
        {"arm_ref": "A", **linkedin(20, 2, unsubscribes=1)}, {"arm_ref": "B", **linkedin(20, 2)}]}  # fmt: skip
    _, _, warnings = load(hook_env, "linkedin", small)
    assert warnings == [
        "arm A: unsubscribe rate is over its limit (1 unsubscribes so far, limit 1.0%). Look at it now: the engine"
        " ends a test for this only on enough numbers"
    ]


def test_a_drop_after_a_mapping_change_is_said_not_hidden(hook_env: Path) -> None:  # noqa: F811
    write_channel(hook_env, "linkedin", adapter("linkedin"))
    load(hook_env, "linkedin", report("linkedin"))
    write_channel(hook_env, "linkedin", adapter("linkedin", version="1.1.0"))
    partial = report("linkedin", contacted=900)
    partial["arms"] = partial["arms"][:1]
    _, path, warnings = load(hook_env, "linkedin", partial, 2)
    assert path.is_file()
    assert [w.split(" sim-")[0].split(" in ")[0] for w in warnings] == ["arms B are not", "arm A: contacted lower than"]
    assert all("read with another mapping: check that this pull has every page" in w for w in warnings)


def test_lesson_volume_leaves_out_tests_not_counted_in_delivered(linkedin_repo: entries.ClientRepo) -> None:
    dec_id = start(linkedin_repo)
    attach(linkedin_repo, dec_id, pull(linkedin_repo, 20, linkedin(600, 15), linkedin(600, 40)))
    d = entries.conclude(linkedin_repo, dec_id, ts(20))
    email = {**d, "id": "dec-email", "channel": "email", "prereg": {**d["prereg"], "primary_metric": "reply_rate"}}
    email["results"] = {**d["results"], "per_arm": {k: {**v, "delivered": 900} for k, v in d["results"]["per_arm"].items()}}
    company = type("C", (), {"decisions": [d, email], "client_ref": "x"})()
    assert 900 in friday_prep._ops_metrics([company], None, None).values()  # not 600, and not between the two
    company.decisions = [d]
    assert 600 not in friday_prep._ops_metrics([company], None, None).values()


def test_typed_numbers_get_the_same_warning(
    linkedin_repo: entries.ClientRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    typed = linkedin_repo.root.parent / "typed.json"
    arms = [{"arm_ref": "A", **linkedin(20, 2)}, {"arm_ref": "B", **linkedin(20, 2, unsubscribes=8)}]
    typed.write_text(json.dumps({"campaign_ref": "opener:linkedin", "arms": arms}))
    args = ["--root", str(linkedin_repo.root), "--source", "manual", "--channel", "linkedin", "--file", str(typed)]
    assert snapshots.main([*args, "--pulled-by", "@alex-operator"]) == 0
    [warning] = json.loads(capsys.readouterr().out)["warnings"]
    assert warning.startswith("arm B: unsubscribe rate is over its limit (8 unsubscribes so far, limit 1.0%)")


@pytest.mark.parametrize(
    "config",
    ["{bad", "[]", '{"thresholds": 5}', '{"thresholds": {"max_unsubscribe_rate": "1%"}}',
     '{"thresholds": {"max_unsubscribe_rate": true}}', '{"thresholds": {"max_unsubscribe_rate": NaN}}'],
)  # fmt: skip
def test_a_broken_config_stops_both_imports_and_keeps_the_report(
    hook_env: Path, config: str, capsys: pytest.CaptureFixture[str]  # noqa: F811
) -> None:
    write_channel(hook_env, "linkedin", adapter("linkedin"))
    pull_id = capture(hook_env, report("linkedin"))
    path = hook_env / "shared" / "config" / "gtm.json"
    good = path.read_text()
    path.write_text(config)
    typed = hook_env.parent / "typed.json"
    typed.write_text(json.dumps(report("linkedin")))
    root, common = ["--root", str(hook_env)], ["--channel", "linkedin", "--pulled-by", "@alex-operator"]
    pulled = [*root, "metrics", "--pull", pull_id, *common]
    for main, args in ((sending.main, pulled), (snapshots.main, [*root, "--source", "manual", "--file", str(typed), *common])):
        assert main(args) == 1
        said = capsys.readouterr()
        assert said.out == "" and "gtm.json can't be used" in said.err and "Nothing was stored" in said.err
    assert not list((hook_env / "snapshots").glob("*.json"))
    path.write_text(good)
    assert sending.main(pulled) == 0  # the captured report was kept
