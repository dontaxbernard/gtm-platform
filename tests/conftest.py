"""Shared fixtures: build fake shared brains, client repos, and review workspaces in tmp dirs.

All client names, domains, and people here are fictional (`.test` domains).
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, settings

from gtm.brain import index as gindex
from gtm.core.util import parse_ts, render_frontmatter, write_json
from gtm.experiments import entries
from gtm.sending import snapshots

# Property tests (Hypothesis). "ci" is fixed and repeatable: the same examples every run, no saved
# example database, no timing limits. "deep" searches much harder for a local bug hunt:
#   HYPOTHESIS_PROFILE=deep pytest tests/test_prop_*.py
# The autouse fixtures below only set environment variables and temp paths, so sharing them across
# the examples of one test is safe.
_SHARED_FIXTURES_OK = [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]
settings.register_profile(
    "ci", max_examples=60, derandomize=True, database=None, deadline=None, suppress_health_check=_SHARED_FIXTURES_OK
)
settings.register_profile("deep", max_examples=2000, deadline=None, suppress_health_check=_SHARED_FIXTURES_OK)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


def examples(n: int) -> int:
    """Example budget for a slow property test: `n` in CI, at least 500 under the deep profile."""
    return n if os.environ.get("HYPOTHESIS_PROFILE", "ci") == "ci" else max(n, 500)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
T0 = parse_ts("2026-11-04T17:00:00Z")


def ts(days: float = 0, base: datetime = T0) -> datetime:
    from datetime import timedelta

    return base + timedelta(days=days)


def client_fixture(client_id: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / "clients" / f"{client_id}.json").read_text())
    return data


def build_shared(root: Path, version: str = "1.0.0") -> Path:
    shutil.copytree(FIXTURES / "shared", root, dirs_exist_ok=True)
    (root / "VERSION").write_text(version + "\n")
    (root / "frameworks").mkdir(exist_ok=True)
    (root / "frameworks" / "measurement-standard.md").write_text(
        render_frontmatter(
            {"schema_version": 1, "id": "fw-measurement-standard", "title": "Measurement standard", "status": "seed"},
            "\nPositive reply rate is the leading metric.\n",
        )
    )
    for d in ("lessons", "patterns", "anti-patterns", "playbooks", "review-log"):
        (root / d).mkdir(exist_ok=True)
    gindex.write_index(root)
    return root


def build_client(root: Path, client_id: str = "northwind-pay", shared: Path | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    write_json(root / "client.json", client_fixture(client_id))
    (root / "context").mkdir(exist_ok=True)
    (root / "context" / "icp.md").write_text("# ICP\n\nVP Engineering at 51-200 person fintechs.\n")
    for d in ("decisions", "snapshots", "winners", "anti-patterns", "playbooks"):
        (root / d).mkdir(exist_ok=True)
    if shared is not None:
        shutil.copytree(shared, root / "shared")
    gindex.write_index(root)
    return root


@pytest.fixture
def shared_brain(tmp_path: Path) -> Path:
    return build_shared(tmp_path / "gtm-shared-brain")


@pytest.fixture
def client_repo(tmp_path: Path, shared_brain: Path) -> Path:
    return build_client(tmp_path / "gtm-client-northwind-pay", "northwind-pay", shared_brain)


@pytest.fixture
def repo(client_repo: Path) -> entries.ClientRepo:
    return entries.ClientRepo(client_repo)


@pytest.fixture(autouse=True)
def _captures_in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Captured sending-tool responses never touch the real ~/.config/gtm/pulls during tests."""
    import importlib

    import hook_helpers  # noqa: F401  (puts hooks/ on sys.path)

    from gtm.sending import connector as sending

    common = importlib.import_module("common")

    root = tmp_path / "captures" / "pulls"  # like ~/.config/gtm/pulls
    monkeypatch.setattr(sending, "capture_root", lambda cid: root / cid)
    monkeypatch.setattr(common, "capture_root", lambda cid: str(root / cid))
    yield


@pytest.fixture(autouse=True)
def _deterministic_ids(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    counter = iter(f"{i:04d}" for i in range(10_000))
    monkeypatch.setattr("gtm.experiments.entries.rand4", lambda: next(counter))
    monkeypatch.delenv("CLIENT_DENYLIST", raising=False)
    monkeypatch.delenv("GTM_REF_SALT", raising=False)
    monkeypatch.setenv("GTM_OPERATOR", "@alex-operator")
    monkeypatch.setenv("GTM_TEST_CLOCK", "1")  # lets the suite use --now
    monkeypatch.delenv("GTM_SENDING_KEY", raising=False)
    # Offboarding deletes Claude Code's records of a workspace; never point it at the real ones.
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path_factory.mktemp("claude-config")))
    # The suite itself may run inside Claude Code: pretend no Claude Code is running (subprocesses too).
    monkeypatch.setenv("GTM_TEST_PROCESSES", "[]")
    yield


ARMS_AB = [
    {"id": "A", "role": "control", "description": "Statement subject"},
    {"id": "B", "role": "treatment", "description": "Question subject"},
]


def arm_counts(delivered: int, positive: int, **extra: int) -> dict[str, int]:
    out = {
        "contacted": delivered + extra.pop("bounces", 0),
        "delivered": delivered,
        "positive_replies": positive,
        "replies": positive * 2,
        "meetings": positive // 3,
        "bounces": 0,
        "spam_complaints": 0,
        "unsubscribes": 0,
    }
    out["bounces"] = out["contacted"] - delivered
    out.update(extra)
    return out


def add_snapshot(
    root: Path,
    arms: dict[str, dict[str, int]],
    at: datetime,
    source: str = "sending",
    campaign_ref: str = "camp-7f3a91c2",
    channel: str = "email",
) -> dict[str, Any]:
    raw = {"campaign_ref": campaign_ref, "arms": [{"arm_ref": ref, **c} for ref, c in arms.items()]}
    snap = snapshots.normalize(
        raw, source=source, pulled_by="@alex-operator", connector_version="1.0.0", channel=channel, pulled_at=at
    )
    snapshots.store(root, snap)
    return snap


RunExperiment = Callable[..., tuple[str, dict[str, Any]]]


@pytest.fixture
def run_experiment(repo: entries.ClientRepo) -> RunExperiment:
    """Plan, lock, snapshot, attach and conclude one A/B test. Returns (decision_id, decision)."""

    def _run(
        a: tuple[int, int] = (1170, 14),
        b: tuple[int, int] = (1150, 23),
        *,
        slug: str = "question-subjects",
        days: float = 8,
        source: str = "sending",
        conclude: bool = True,
        pattern_keys: tuple[str, ...] = ("subject_line.question", "angle.trigger_event"),
        lessons: tuple[str, ...] = (),
        b_extra: dict[str, int] | None = None,
        start: datetime = T0,
        arms: list[dict[str, Any]] = ARMS_AB,
    ) -> tuple[str, dict[str, Any]]:
        path = entries.plan(
            repo,
            daily_sends=10, planned_per_arm=1000,
            slug=slug,
            hypothesis="Question subjects lift positive replies for technical buyers with an audit trigger.",
            arms=arms,
            pattern_keys=list(pattern_keys),
            lessons_applied=list(lessons),
            now=start,
        )
        dec_id = path.stem
        dec_id = "dec-" + dec_id[:10].replace("-", "") + dec_id[10:]
        entries.lock(repo, dec_id, start)
        snap = add_snapshot(
            repo.root,
            {"arm-a": arm_counts(*a), "arm-b": arm_counts(*b, **(b_extra or {}))},
            ts(days, start),
            source=source,
            campaign_ref=f"camp-{slug[:4]}{int(start.timestamp()) % 10000}",
        )
        entries.attach_snapshot(repo, dec_id, {"A": (snap["id"], "arm-a"), "B": (snap["id"], "arm-b")})
        d = entries.conclude(repo, dec_id, ts(days, start)) if conclude else repo.decision(dec_id)[1]
        return dec_id, d

    return _run
