"""Stress trial 2, problem 6: launches fired at the same moment from two sessions must not all pass the checks."""

from __future__ import annotations

import multiprocessing
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import ARMS_AB, T0, ts

from gtm.brain import maintenance
from gtm.core import util
from gtm.experiments import entries
from gtm.sending import snapshots

HYPOTHESIS = "Question subjects lift positive replies for technical buyers with an audit trigger."


def _plan(repo: entries.ClientRepo, slug: str, **kw: object) -> str:
    keys = ["subject_line.question", "angle.trigger_event"]
    path = entries.plan(repo, slug=slug, hypothesis=HYPOTHESIS, arms=ARMS_AB, pattern_keys=keys, now=T0, planned_per_arm=1000, **kw)  # type: ignore[arg-type]
    return "dec-" + path.stem[:10].replace("-", "") + path.stem[10:]


def _launch(root: str, dec_id: str, barrier: object, results: object) -> None:
    repo = entries.ClientRepo(Path(root))
    barrier.wait()  # type: ignore[attr-defined]
    try:
        entries.lock(repo, dec_id, ts(0.1))
        results.put((dec_id, "launched"))  # type: ignore[attr-defined]
    except entries.EntryError as exc:
        results.put((dec_id, str(exc)))  # type: ignore[attr-defined]


def _race(root: Path, dec_ids: list[str]) -> list[tuple[str, str]]:
    """Launch every id at the same moment, each from its own process (a session of its own). The wait is long, so
    on a slow machine the last in line still gets its turn (and its real answer) instead of the busy message."""
    util.LOCK_WAIT, wait = 120.0, util.LOCK_WAIT
    try:
        return _forked(root, dec_ids)
    finally:
        util.LOCK_WAIT = wait


def _forked(root: Path, dec_ids: list[str]) -> list[tuple[str, str]]:
    ctx = multiprocessing.get_context("fork")
    barrier, results = ctx.Barrier(len(dec_ids)), ctx.Queue()
    procs = [ctx.Process(target=_launch, args=(str(root), d, barrier, results)) for d in dec_ids]
    for proc in procs:
        proc.start()
    out = [results.get(timeout=60) for _ in procs]
    for proc in procs:
        proc.join(timeout=60)
    return out


def test_one_plan_launched_24_times_at_once_launches_once(repo: entries.ClientRepo) -> None:
    dec_id = _plan(repo, "same-plan", daily_sends=10)
    out = _race(repo.root, [dec_id] * 24)
    assert sum(r == "launched" for _, r in out) == 1
    # The other 23 were refused because it was already running, not because they gave up waiting or crashed.
    assert all("only planned decisions can be locked (status is 'running')" in r for _, r in out if r != "launched")
    locked_at = repo.decision(dec_id)[1]["prereg"]["locked_at"]
    assert repo.decision(dec_id)[1]["status"] == "running" and locked_at


def test_ten_overlapping_tests_at_once_let_one_in(repo: entries.ClientRepo) -> None:
    ids = [_plan(repo, f"same-list-{i}", daily_sends=10) for i in range(10)]
    out = _race(repo.root, ids)
    assert sum(r == "launched" for _, r in out) == 1
    assert all("overlaps running experiment" in r for _, r in out if r != "launched")
    running = [d for d, (_, x, _) in repo.decisions().items() if x.get("status") == "running"]
    assert len(running) == 1


def test_ten_tests_at_100_a_day_at_once_stay_under_the_350_cap(repo: entries.ClientRepo) -> None:
    ids = [_plan(repo, f"own-list-{i}", daily_sends=100, audience=f"list-{i}") for i in range(10)]
    out = _race(repo.root, ids)
    assert sum(r == "launched" for _, r in out) == 3
    assert all("over the daily send cap" in r for _, r in out if r != "launched")
    sends = sum(
        int(x["prereg"]["daily_sends"]) for _, x, _ in repo.decisions().values() if x.get("status") == "running"
    )
    assert sends == 300


@contextmanager
def _held_elsewhere(root: Path, hold: float = 5.0) -> Iterator[threading.Event]:
    """Hold the workspace lock in another thread (another session), until released."""
    taken, release = threading.Event(), threading.Event()

    def holder() -> None:
        with util.workspace_lock(root):
            taken.set()
            release.wait(hold)

    thread = threading.Thread(target=holder)
    thread.start()
    taken.wait(5)
    try:
        yield release
    finally:
        release.set()
        thread.join(5)


def test_a_busy_workspace_stops_with_a_message_and_changes_nothing(
    repo: entries.ClientRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec_id = _plan(repo, "busy", daily_sends=10)
    path = repo.decision(dec_id)[0]
    before = path.read_bytes()
    monkeypatch.setattr(util, "LOCK_WAIT", 0.2)
    with _held_elsewhere(repo.root):
        with pytest.raises(entries.EntryError, match="another gtm command is changing this company's tests"):
            entries.lock(repo, dec_id, ts(0.1))
        with pytest.raises(snapshots.SnapshotError, match="another gtm command"):
            snapshots.retire(repo.root, "any", reason="a glitch in the tool's report", by="@alex-operator")
        with pytest.raises(maintenance.MaintenanceError, match="another gtm command"):
            maintenance.migrate(repo.root, apply=True)
        assert maintenance.migrate(repo.root) == []  # only reporting: no lock needed
    assert path.read_bytes() == before  # negative: nothing was written while it waited


def test_a_change_waits_for_the_one_before_it(repo: entries.ClientRepo) -> None:
    dec_id = _plan(repo, "waits", daily_sends=10)
    with _held_elsewhere(repo.root) as release:
        threading.Timer(0.3, release.set).start()
        assert entries.lock(repo, dec_id, ts(0.1))["status"] == "running"


def test_a_locked_step_can_call_another(repo: entries.ClientRepo) -> None:
    dec_id = _plan(repo, "nested", daily_sends=10)
    with util.workspace_lock(repo.root):
        entries.lock(repo, dec_id, ts(0.1))  # would wait on itself if the lock weren't re-entrant per thread
    assert repo.decision(dec_id)[1]["status"] == "running"
    assert (repo.root / ".gtm" / "decisions.lock").is_file()
