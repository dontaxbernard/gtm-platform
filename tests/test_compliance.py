"""Compliance lint (spec §3.7, §5.1; acceptance #8)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from gtm.core.util import write_json
from gtm.safety import compliance

BLOCK = {"opt_out_mechanism": True, "physical_address": True, "suppression_honored": True,
         "tracking": {"opens": False, "links": False}}  # fmt: skip


def pb(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "scope": "shared",
        "source": {"client_refs": ["c-12345678"]},
        "deliverability": {"tracking": {"opens": False, "links": False}},
        "compliance": copy.deepcopy(BLOCK),
        "sequence": [{"step": 1, "variants": [{"id": "A", "pattern_keys": ["cta.soft_interest"]}]}],
        "pattern_keys": ["angle.trigger_event", "cta.soft_interest"],
    }
    data.update(over)
    return data


def test_banned_and_taxonomy_keys(shared_brain: Path) -> None:
    banned = compliance.load_banned(shared_brain)
    taxonomy = compliance.load_taxonomy_keys(shared_brain)
    assert taxonomy is not None and "angle.trigger_event" in taxonomy
    errs = compliance.check_pattern_keys(
        ["angle.trigger_event", "subject_line.fake_reply_prefix", "angle.made_up"], banned, taxonomy
    )
    assert len(errs) == 2 and "banned" in errs[0] and "not in taxonomy" in errs[1]
    assert compliance.check_pattern_keys(["angle.made_up"], banned, None) == []


def test_loaders_fall_back_and_accept_map_form(tmp_path: Path) -> None:
    assert compliance.load_banned(None) == compliance.DEFAULT_BANNED
    assert compliance.load_banned(tmp_path) == compliance.DEFAULT_BANNED
    assert compliance.load_taxonomy_keys(tmp_path) is None
    write_json(tmp_path / "taxonomy" / "banned.json", {"schema_version": 1, "angle.x": "reason"})
    assert compliance.load_banned(tmp_path) == {"angle.x": "reason"}
    write_json(tmp_path / "taxonomy" / "banned.json", [{"key": "angle.y", "reason": "r"}, "junk"])
    assert compliance.load_banned(tmp_path) == {"angle.y": "r"}


def test_shared_playbook_passes() -> None:
    assert compliance.check_playbook_compliance(pb()) == []
    assert compliance.playbook_pattern_keys(pb()) == ["angle.trigger_event", "cta.soft_interest"]


@pytest.mark.parametrize(
    ("over", "msg"),
    [
        ({"compliance": None}, "missing its compliance block"),
        ({"compliance": {**BLOCK, "opt_out_mechanism": False}}, "opt_out_mechanism must be true"),
        ({"compliance": {**BLOCK, "physical_address": None}}, "physical_address must be true"),
        ({"compliance": {**BLOCK, "tracking": {"opens": False}}}, "tracking must declare"),
        ({"compliance": {**BLOCK, "tracking": {"opens": True, "links": False}}}, "must equal deliverability"),
        (
            {
                "compliance": {**BLOCK, "tracking": {"opens": True, "links": False}},
                "deliverability": {"tracking": {"opens": True, "links": False}},
            },
            "must not track opens or links",
        ),
        ({"source": {"campaign_ref": "camp-1"}}, "campaign_ref"),
        ({"performance_refs": ["snap-1"]}, "performance_refs"),
        (
            {"sequence": [{"step": 1, "variants": [{"id": "A", "body_template_ref": "bodies/a.md"}]}]},
            "inline body_template",
        ),
    ],
)
def test_shared_playbook_failures(over: dict[str, Any], msg: str) -> None:
    errs = compliance.check_playbook_compliance(pb(**over))
    assert any(msg in e for e in errs), errs


def test_client_playbook_rules() -> None:
    client = pb(scope="client", source={"campaign_ref": "camp-1"}, performance_refs=["snap-1"])
    client["compliance"]["tracking"] = {"opens": True, "links": True}
    client["deliverability"]["tracking"] = {"opens": True, "links": True}
    assert compliance.check_playbook_compliance(client) == []  # tracking allowed client-side
    assert compliance.check_playbook_compliance(pb(scope="client")) == [
        "client playbooks must not carry source.client_refs"
    ]
    assert compliance.check_playbook_compliance(pb(scope="client"), shared=True) == []
