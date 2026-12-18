"""Acceptance tests 1-14 (spec §13), end to end in a temp dir.

Every test starts from the shipped templates (`bootstrap`), not from test fixtures, and runs the
real scripts and hooks as subprocesses wherever the operator or Claude Code would run them. Two
steps are stubbed, as the spec allows: numbers from the sending tool are stored through the
snapshot module (the connector's job, which needs a live tool), and the weekly review's LLM step
is a deterministic function that writes the reviewer's text. Test 15 (installing the plugin into a
live Claude Code) can't run here; its evidence is in docs/IMPLEMENTATION_NOTES.md.

All companies, domains and people are fictional (`.test` domains).
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from hook_helpers import REPO, key_fp, payload, run_hook
from test_stats import exact_p_beat

from gtm.brain import index as gindex
from gtm.core.util import parse_ts, read_frontmatter, render_frontmatter
from gtm.digest import review
from gtm.experiments import entries
from gtm.safety import anonymize
from gtm.sending import snapshots
from gtm.setup import bootstrap, registry

SCRIPTS = REPO / "scripts"
SALT = "e2e-salt-not-secret"
KEY = "e2e-sending-key-not-real"
START = parse_ts("2026-11-10T17:00:00Z")
REVIEW_DAY = date(2026, 12, 4)  # a Friday
COMPANIES = {
    # id: (display name, alias, domain, vertical)
    "northwind-pay": ("Northwind Pay", "Northwind", "northwind-pay.test", "fintech"),
    "ledgerly": ("Ledgerly", "Ledgerly", "ledgerly.test", "fintech"),
    "carewell-clinics": ("Carewell Clinics", "Carewell", "carewell.test", "healthtech"),
}
FINTECH = ("northwind-pay", "ledgerly")
AB = [
    {"id": "A", "role": "control", "description": "Statement subject"},
    {"id": "B", "role": "treatment", "description": "Question subject"},
]
MEDIUM_WIN = ((1170, 14), (1150, 23))
BIG_WIN = ((1000, 5), (1000, 40))  # +700%: ten times the medium win's +67%


# --------------------------------------------------------------------------- #
# The world: a home, a shared brain and three company workspaces, from templates
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("operator-home")))  # never the real ~/gtm or keychain
    for var, value in (
        ("GIT_AUTHOR_NAME", "Test"),
        ("GIT_COMMITTER_NAME", "Test"),
        ("GIT_AUTHOR_EMAIL", "test@noreply.test"),
        ("GIT_COMMITTER_EMAIL", "test@noreply.test"),
        ("GIT_CONFIG_GLOBAL", "/dev/null"),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GTM_REF_SALT", SALT),
    ):
        monkeypatch.setenv(var, value)
    monkeypatch.setenv("PATH", f"{REPO / 'cli'}{os.pathsep}{os.environ['PATH']}")  # `gtm`, for the pre-commit check


def company_doc(cid: str) -> dict[str, Any]:
    name, alias, domain, vertical = COMPANIES[cid]
    return bootstrap.client_document(
        cid,
        name,
        secret_ref=f"keychain:gtm-sending-{cid}",
        owners=["@alex-operator"],
        aliases=[alias],
        domains=[domain],
        verticals=[vertical],
        personas=["VP Engineering"],
        company_sizes=["51-200"],
        geos=["US"],
    )


def build_home(root: Path, share: tuple[str, ...] = tuple(COMPANIES)) -> Path:
    home = bootstrap.create_review(root / "gtm-review", use_git=True)
    bootstrap.create_shared(home / "shared", use_git=True)
    for cid in COMPANIES:
        ws = home / "clients" / f"gtm-client-{cid}"
        bootstrap.create_client(ws, company_doc(cid), shared_src=home / "shared", use_git=True)
        bootstrap.register(home, company_doc(cid), repo=f"example-org/gtm-client-{cid}", share_lessons=cid in share)
    return home


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return build_home(tmp_path)


def workspace(home: Path, cid: str) -> Path:
    return home / "clients" / f"gtm-client-{cid}"


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout.strip()


def commit(path: Path, message: str = "work") -> None:
    git(path, "add", "-A")
    if git(path, "status", "--porcelain"):
        git(path, "commit", "-q", "-m", message)


def script(name: str, *args: str | Path, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / name), *map(str, args)],
        capture_output=True,
        text=True,
        env=dict(env) if env is not None else None,
        timeout=120,
        check=False,
    )


def at(days: float, base: datetime = START) -> datetime:
    return base + timedelta(days=days)


def counts(delivered: int, positive: int, **extra: int) -> dict[str, int]:
    out = {
        "contacted": delivered,
        "delivered": delivered,
        "positive_replies": positive,
        "replies": positive * 2,
        "meetings": positive // 3,
        "bounces": 0,
        "spam_complaints": 0,
        "unsubscribes": 0,
    }
    out.update(extra)
    return out


_CAMPAIGNS = itertools.count(1)


def pull(ws: Path, arms: Mapping[str, Mapping[str, int]], when: datetime, *, source: str = "sending") -> str:
    """The sending connector's half (stubbed): store a sealed snapshot of one campaign report."""
    raw: dict[str, Any] = {"campaign_ref": f"c{next(_CAMPAIGNS):06d}"}
    raw["arms"] = [{"arm_ref": ref, **c} for ref, c in arms.items()]
    snap = snapshots.normalize(
        raw, source=source, pulled_by="@alex-operator", connector_version="1.0.0", channel="email", pulled_at=when
    )
    snapshots.store(ws, snap)
    return str(snap["id"])


def experiment(
    ws: Path,
    arms: tuple[tuple[int, int], ...] = MEDIUM_WIN,
    *,
    slug: str = "question-subjects",
    keys: tuple[str, ...] = ("subject_line.question",),
    lessons: tuple[str, ...] = (),
    days: float = 8,
    start: datetime = START,
    source: str = "sending",
    extra: Mapping[str, Mapping[str, int]] | None = None,
    conclude: bool = True,
) -> str:
    """Plan, lock, pull and (optionally) conclude one experiment. Returns the decision id."""
    repo = entries.ClientRepo(ws)
    ids = [chr(ord("A") + i) for i in range(len(arms))]
    spec = (
        AB if len(arms) == 2 else [{"id": "A", "role": "control"}] + [{"id": i, "role": "treatment"} for i in ids[1:]]
    )
    path = entries.plan(
        repo,
        daily_sends=10, planned_per_arm=1000,
        slug=slug,
        hypothesis="Question subjects lift positive replies for technical buyers.",
        arms=spec,
        type_="ab_test" if len(arms) == 2 else "multivariate",
        pattern_keys=list(keys),
        lessons_applied=list(lessons),
        now=start,
    )
    dec_id = str(read_frontmatter(path)[0]["id"])
    entries.lock(repo, dec_id, start)
    snap = pull(
        ws,
        {f"arm-{i.lower()}": counts(*a, **(extra or {}).get(i, {})) for i, a in zip(ids, arms, strict=True)},
        at(days, start),
        source=source,
    )
    entries.attach_snapshot(repo, dec_id, {i: (snap, f"arm-{i.lower()}") for i in ids})
    if conclude:
        entries.conclude(repo, dec_id, at(days, start))
    return dec_id


def decision(ws: Path, dec_id: str) -> tuple[Path, dict[str, Any], str]:
    return entries.ClientRepo(ws).decision(dec_id)


def validate(root: Path, *extra: str | Path) -> subprocess.CompletedProcess[str]:
    return script("validate.py", root, "--no-env", *extra)


# --------------------------------------------------------------------------- #
# 1. Bootstrap from templates
# --------------------------------------------------------------------------- #


def test_01_bootstrap_creates_valid_repos_from_templates(tmp_path: Path) -> None:
    home = tmp_path / "gtm-review"
    assert script("bootstrap.py", "review", home, "--git").returncode == 0
    assert script("bootstrap.py", "shared", home / "shared", "--git").returncode == 0
    reg = home / "registry" / "clients.json"
    for cid, (name, alias, domain, vertical) in COMPANIES.items():
        ws = workspace(home, cid)
        proc = script(
            "bootstrap.py", "client", ws, "--id", cid, "--name", name, "--alias", alias, "--domain", domain,
            "--vertical", vertical, "--persona", "VP Engineering", "--secret-ref", f"keychain:gtm-sending-{cid}",
            "--owner", "@alex-operator", "--shared", home / "shared", "--registry", reg, "--git",
        )  # fmt: skip
        assert proc.returncode == 0, proc.stderr
        proc = script("bootstrap.py", "register", home, "--workspace", ws, "--repo", f"example-org/gtm-client-{cid}")
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == anonymize.client_ref(cid, SALT)

    verticals = sorted(json.loads((workspace(home, c) / "client.json").read_text())["segment"]["verticals"][0]
                       for c in COMPANIES)  # fmt: skip
    assert verticals == ["fintech", "fintech", "healthtech"]
    for root in [home / "shared", *(workspace(home, c) for c in COMPANIES)]:
        proc = validate(root, "--registry", reg)
        assert proc.returncode == 0, (root.name, proc.stdout, proc.stderr)
        assert git(root, "status", "--porcelain") == ""  # created and committed
    assert (workspace(home, "ledgerly") / "SHARED_VERSION").read_text().strip() == "1.0.0"

    # The review workspace, built from the home for the opted-in companies.
    registry.update(home, "ledgerly", share_lessons=True)
    registry.update(home, "carewell-clinics", share_lessons=True)
    session = tmp_path / "review-session"
    proc = script("review_session.py", "prepare", "--review", home, "--dest", session, "--now", "2026-12-04T21:00:00Z")
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in (session / "clients").iterdir()) == [
        "gtm-client-carewell-clinics",
        "gtm-client-ledgerly",
    ]
    proc = validate(session / "shared", "--registry", reg)
    assert proc.returncode == 0, proc.stdout


# --------------------------------------------------------------------------- #
# 2-4. Pre-registration, provenance and peeking
# --------------------------------------------------------------------------- #


def test_02_editing_a_running_hypothesis_breaks_the_prereg_seal(home: Path) -> None:
    ws = workspace(home, "northwind-pay")
    dec_id = experiment(ws, conclude=False)
    assert validate(ws).returncode == 0
    path, d, _ = decision(ws, dec_id)
    assert d["status"] == "running"
    path.write_text(path.read_text().replace("Question subjects lift", "Question subjects slightly lift"))
    proc = validate(ws)
    assert proc.returncode == 1 and "prereg" in proc.stdout and "hash" in proc.stdout, proc.stdout


def test_03_results_are_sealed_and_manual_numbers_are_capped(home: Path) -> None:
    ws = workspace(home, "northwind-pay")
    dec_id = experiment(ws)
    path, d, _ = decision(ws, dec_id)
    assert d["provenance"] == "api" and d["results"]["outcome"] == "win"
    original = path.read_text()
    delivered = d["results"]["per_arm"]["B"]["delivered"]
    path.write_text(original.replace(f"delivered: {delivered}", f"delivered: {delivered - 1}", 1))
    assert path.read_text() != original
    proc = validate(ws)
    assert proc.returncode == 1 and "results" in proc.stdout, proc.stdout
    path.write_text(original)
    assert validate(ws).returncode == 0

    # Hand-typed numbers with nobody checking them: low confidence, never a winner.
    manual = experiment(ws, ((1200, 20), (1200, 45)), slug="manual-subjects", source="manual")
    _, m, _ = decision(ws, manual)
    assert m["provenance"] == "manual" and m["verified_by"] is None and m["results"]["confidence"] == "low"
    proc = script(
        "new_entry.py", "--root", ws, "promote-winner", manual, "--mechanism", "m" * 90,
        "--falsifier", "falsifier text", "--boundary", "boundary text",
    )  # fmt: skip
    assert proc.returncode == 1 and "manual" in proc.stderr, proc.stderr
    assert not list((ws / "winners").glob("*.md"))


def test_04_no_peeking_except_a_guardrail_breach_loss(home: Path) -> None:
    ws = workspace(home, "northwind-pay")
    early = experiment(ws, days=3, conclude=False)
    proc = script("new_entry.py", "--root", ws, "--now", at(3).strftime("%Y-%m-%dT%H:%M:%SZ"), "conclude", early)
    assert proc.returncode == 1 and "peeking" in proc.stderr, proc.stderr
    assert decision(ws, early)[1]["status"] == "running"
    # Two overlapping experiments may not run at once, so end the first before the next.
    stamp = at(3).strftime("%Y-%m-%dT%H:%M:%SZ")
    proc = script("new_entry.py", "--root", ws, "--now", stamp, "abandon", early, "--reason", "Peeking check done.")
    assert proc.returncode == 0, proc.stderr

    breach = experiment(
        ws, ((200, 2), (200, 3)), slug="spam-breach", days=2, conclude=False, extra={"B": {"spam_complaints": 2}}
    )
    proc = script("new_entry.py", "--root", ws, "--now", at(2).strftime("%Y-%m-%dT%H:%M:%SZ"), "conclude", breach)
    assert proc.returncode == 0, proc.stderr
    d = decision(ws, breach)[1]
    assert d["status"] == "concluded" and d["results"]["outcome"] == "loss" and d["results"]["guardrails_ok"] is False
    assert validate(ws).returncode == 0


# --------------------------------------------------------------------------- #
# 5. Statistics: stored results match the closed form
# --------------------------------------------------------------------------- #

# (control delivered, control positives, treatment delivered, treatment positives); every arm at the
# 500-per-arm floor so each one can conclude.
STATS_CASES = [
    (1170, 14, 1150, 23),  # the spec's example
    (500, 10, 500, 10),  # identical
    (1000, 20, 1000, 35),
    (1000, 35, 1000, 20),  # treatment worse
    (2000, 40, 2000, 52),
    (800, 0, 800, 6),  # zero-event control
    (800, 6, 800, 0),  # zero-event treatment
    (5000, 100, 5000, 130),
    (650, 13, 640, 19),
    (1200, 30, 1100, 31),
]


def test_05_concluded_results_match_the_closed_form(home: Path) -> None:
    ws = workspace(home, "northwind-pay")
    for i, (na, sa, nb, sb) in enumerate(STATS_CASES):
        dec_id = experiment(ws, ((na, sa), (nb, sb)), slug=f"stats-case-{i}", start=at(10 * i))
        r = decision(ws, dec_id)[1]["results"]
        assert r["p_beat_control"] == pytest.approx(exact_p_beat(sa, na, sb, nb), abs=0.01), (na, sa, nb, sb)
        if 0 in (sa, sb):
            assert r["confidence"] == "insufficient"  # a zero-event arm never supports a claim

    # Multivariate: two treatments, so the bar is Bonferroni-adjusted from 0.90 to 0.95.
    multi = experiment(ws, ((1500, 30), (1500, 45), (1500, 33)), slug="three-arms", start=at(200))
    r = decision(ws, multi)[1]["results"]
    assert r["required_p_beat"] == pytest.approx(0.95)
    assert r["treatments"]["B"]["p_beat"] == pytest.approx(exact_p_beat(30, 1500, 45, 1500), abs=0.01)
    assert r["treatments"]["C"]["p_beat"] == pytest.approx(exact_p_beat(30, 1500, 33, 1500), abs=0.01)
    assert validate(ws).returncode == 0


# --------------------------------------------------------------------------- #
# 6-11. Hooks, run as Claude Code runs them: a subprocess reading JSON on stdin
# --------------------------------------------------------------------------- #

READ_TOOL = "fetch_campaign_report"
FRIDAY = "2026-12-04T21:30:00Z"  # Friday 13:30 in the brain's time zone (America/Los_Angeles)


def hook_env(project: Path, data: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GTM_", "CLAUDE_"))}
    for name in ("CI", "GITHUB_ACTIONS"):
        env.pop(name, None)
    env.update({"CLAUDE_PROJECT_DIR": str(project), "CLAUDE_PLUGIN_ROOT": str(REPO), "CLAUDE_PLUGIN_DATA": str(data)})
    env.update({"GTM_OPERATOR": "@alex-operator", **extra})
    return env


@pytest.fixture
def company(home: Path, tmp_path: Path) -> Iterator[tuple[Path, dict[str, str]]]:
    """Northwind's workspace with its sending tool connected, and the environment `gtm start` gives Claude Code."""
    ws = workspace(home, "northwind-pay")
    bootstrap.connect_sending(ws, "https://mcp.sending-tool.test/mcp")
    bootstrap.declare_tools(ws, [READ_TOOL], ["campaign_metrics"])
    yield ws, hook_env(ws, tmp_path / "plugin-data", GTM_CLIENT="northwind-pay", GTM_SENDING_KEY_FP=key_fp(KEY))


@pytest.fixture
def session(home: Path, tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """The weekly review workspace and the environment `gtm review` gives Claude Code."""
    for cid in COMPANIES:
        experiment(workspace(home, cid), slug=f"review-{cid[:4]}")
        commit(workspace(home, cid))
    dest = tmp_path / "review-session"
    review.prepare(home, dest, REVIEW_DAY)
    return dest, hook_env(dest, tmp_path / "plugin-data", GTM_MODE="review")


def guard(env: Mapping[str, str], tool: str, tool_input: Mapping[str, Any], **extra: Any) -> tuple[str, str]:
    out, proc = run_hook("guard.py", payload(tool, tool_input, Path(env["CLAUDE_PROJECT_DIR"]), **extra), env)
    assert proc.returncode == 0, proc.stderr
    if not out:
        return "allow", "-"  # no opinion: Claude Code's own permissions apply
    spec = out["hookSpecificOutput"]
    rule = re.match(r"\[gtm (G\d+)\]", spec["permissionDecisionReason"])
    return spec["permissionDecision"], rule.group(1) if rule else "?"


def sending(tool: str, source: str = "project") -> dict[str, Any]:
    return {"tool": f"mcp__sending__{tool}", "tool_input": {}, "mcp_server": {"name": "sending", "source": source}}


EMAIL = "Reach jordan@realco.io today"
COMPANY_CASES: list[tuple[str, dict[str, Any], tuple[str, str]]] = [
    ("Read", {"file_path": "client.json"}, ("allow", "-")),
    ("Read", {"file_path": "/etc/hosts"}, ("deny", "G1")),
    ("Write", {"file_path": "shared/lessons/x.md", "content": "x"}, ("deny", "G2")),
    ("Write", {"file_path": "index.json", "content": "{}"}, ("deny", "G4")),
    ("Write", {"file_path": ".mcp.json", "content": "{}"}, ("ask", "G5")),
    ("Write", {"file_path": "context/notes.md", "content": EMAIL}, ("deny", "G6")),
    ("Bash", {"command": "git commit --no-verify -m wip"}, ("deny", "G8")),
    ("Bash", {"command": "git push origin main"}, ("ask", "G8")),
    ("WebFetch", {"url": "https://news.example.org/x", "prompt": "x"}, ("ask", "G13")),
    ("Bash", {"command": "printenv GTM_SENDING_KEY"}, ("deny", "G14")),
]
REVIEW_CASES: list[tuple[str, dict[str, Any], tuple[str, str]]] = [
    ("Write", {"file_path": "shared/lessons/x.md", "content": "Question subjects for {{persona}}."}, ("allow", "-")),
    ("Read", {"file_path": "/etc/hosts"}, ("deny", "G1")),
    ("Write", {"file_path": "clients/gtm-client-ledgerly/context/x.md", "content": "x"}, ("deny", "G3")),
    ("Write", {"file_path": "shared/index.json", "content": "{}"}, ("deny", "G4")),
    ("Write", {"file_path": ".mcp.json", "content": "{}"}, ("deny", "G5")),
    ("Write", {"file_path": "shared/lessons/x.md", "content": EMAIL}, ("deny", "G6")),
    ("Write", {"file_path": "shared/lessons/x.md", "content": "Ledgerly saw a lift"}, ("deny", "G7")),
    ("Bash", {"command": "git push origin main"}, ("deny", "G8")),
    ("WebSearch", {"query": "cold email benchmarks"}, ("deny", "G13")),
    ("Bash", {"command": "printenv GTM_SENDING_KEY"}, ("deny", "G14")),
]


def test_06_guard_rules_in_every_mode(
    company: tuple[Path, dict[str, str]], session: tuple[Path, dict[str, str]]
) -> None:
    ws, env = company
    for tool, tool_input, expected in COMPANY_CASES:
        assert guard(env, tool, tool_input) == expected, ("company", tool, tool_input)
    mcp_cases = [
        (sending(READ_TOOL), ("allow", "G11")),
        (sending("draft_sequence"), ("ask", "G10")),
        (sending("create_api_key"), ("deny", "G10")),
        (sending(READ_TOOL, source="user"), ("deny", "G9")),
        ({"tool": "mcp__notion__search", "tool_input": {}, "mcp_server": {"name": "notion", "source": "user"}},
         ("ask", "G12")),
    ]  # fmt: skip
    for spec, expected in mcp_cases:
        extra = {k: v for k, v in spec.items() if k not in {"tool", "tool_input"}}
        assert guard(env, spec["tool"], spec["tool_input"], **extra) == expected, ("company", spec["tool"])
    # The sending tool needs the session `gtm start` opened: the right company and its key.
    read = sending(READ_TOOL)
    assert guard({**env, "GTM_CLIENT": "ledgerly"}, read["tool"], {}, mcp_server=read["mcp_server"]) == ("deny", "G9")
    no_key = {k: v for k, v in env.items() if k != "GTM_SENDING_KEY_FP"}
    assert guard(no_key, read["tool"], {}, mcp_server=read["mcp_server"]) == ("deny", "G9")

    _, renv = session
    for tool, tool_input, expected in REVIEW_CASES:
        assert guard(renv, tool, tool_input) == expected, ("review", tool, tool_input)
    for spec in (sending(READ_TOOL), sending("draft_sequence")):
        assert guard(renv, spec["tool"], {}, mcp_server=spec["mcp_server"]) == ("deny", "G9")
    github = {"name": "github", "source": "user"}
    assert guard(renv, "mcp__github__create_issue", {}, mcp_server=github) == ("deny", "G12")

    # Platform mode (working on the engine itself): only the sending tool is off.
    platform = hook_env(REPO, Path(env["CLAUDE_PLUGIN_DATA"]))
    assert guard(platform, "Write", {"file_path": str(REPO / "notes.md"), "content": "x"}) == ("allow", "-")
    assert guard(platform, read["tool"], {}, mcp_server=read["mcp_server"]) == ("deny", "G9")

    # Fail closed: bad input and an error inside the guard both deny.
    for stdin in ("not json", "", "[]", json.dumps({"tool_name": "Read", "tool_input": "x"})):
        out, _ = run_hook("guard.py", stdin, env)
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny", stdin
    out, _ = run_hook(
        "guard.py", payload("Read", {"file_path": "client.json"}, ws), {**env, "GTM_GUARD_TEST_RAISE": "1"}
    )
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


# --------------------------------------------------------------------------- #
# 7-8. Anonymization and compliance
# --------------------------------------------------------------------------- #


def test_07_a_company_alias_in_shared_content_is_caught(home: Path, session: tuple[Path, dict[str, str]]) -> None:
    _, renv = session
    lesson = "Carewell saw question subjects lift positive replies."
    assert guard(renv, "Write", {"file_path": "shared/lessons/les-x.md", "content": lesson}) == ("deny", "G7")

    # If it got into the brain some other way, the leak scan and validation still fail.
    shared, reg = home / "shared", home / "registry" / "clients.json"
    framework = shared / "frameworks" / "icp-rubric.md"
    assert validate(shared, "--registry", reg).returncode == 0  # valid before, so the leak is the only problem
    framework.write_text(framework.read_text() + f"\n{lesson}\n")
    proc = script("scan_leaks.py", "--root", shared, "--registry", reg, "--no-env")
    assert proc.returncode != 0 and "Carewell" in proc.stdout + proc.stderr
    proc = validate(shared, "--registry", reg)
    assert proc.returncode == 1 and "icp-rubric.md" in proc.stdout and "Carewell" in proc.stdout, proc.stdout

    # client_ref is a keyed hash: without the salt it can't be computed, or guessed from the id.
    refs = {c["id"]: c["client_ref"] for c in json.loads(reg.read_text())["clients"]}
    assert refs["carewell-clinics"] == anonymize.client_ref("carewell-clinics", SALT)
    os.environ.pop("GTM_REF_SALT")
    with pytest.raises(anonymize.AnonymizeError):
        anonymize.client_ref("carewell-clinics")
    import hashlib

    assert refs["carewell-clinics"] != "c-" + hashlib.sha256(b"carewell-clinics").hexdigest()[:8]
    assert refs["carewell-clinics"] != anonymize.client_ref("carewell-clinics", "a-guessed-salt")


def shared_playbook(**over: Any) -> dict[str, Any]:
    pb: dict[str, Any] = {
        "schema_version": 1,
        "id": "pb-20261204-audit-trigger-3step-m4k8",
        "title": "3-step audit-trigger sequence for technical buyers",
        "scope": "shared",
        "status": "active",
        "channel": "email",
        "connector": "sending",
        "connector_version": "1.0.0",
        "source": {"decision_refs": [], "client_refs": [anonymize.client_ref("ledgerly", SALT)]},
        "applies_to": {"verticals": ["fintech"]},
        "pattern_keys": ["angle.trigger_event", "subject_line.question"],
        "sequence": [
            {
                "step": 1,
                "delay_days": 0,
                "variants": [
                    {"id": "A", "subject": "{{trigger_event}} at {{company}}?", "body_template": "Saw {{trigger_event}}."}
                ],
                "stop_on": ["reply", "unsubscribe"],
            }
        ],
        "deliverability": {"daily_cap_per_inbox": 30, "warmup_required": True,
                           "tracking": {"opens": False, "links": False}},
        "compliance": {"opt_out_mechanism": True, "physical_address": True, "suppression_honored": True,
                       "tracking": {"opens": False, "links": False}},
        "created": "2026-12-04",
        "updated": "2026-12-04",
    }  # fmt: skip
    pb.update(over)
    return pb


def test_08_banned_winners_and_playbooks_without_compliance_are_rejected(home: Path) -> None:
    ws = workspace(home, "northwind-pay")
    dec_id = experiment(ws)
    args = ["new_entry.py", "--root", ws, "promote-winner", dec_id, "--mechanism", "m" * 90,
            "--falsifier", "falsifier text", "--boundary", "boundary text"]  # fmt: skip
    proc = script(*args, "--pattern-key", "subject_line.fake_reply_prefix")
    assert proc.returncode == 1 and "banned" in proc.stderr, proc.stderr
    proc = script(*args)
    assert proc.returncode == 0, proc.stderr
    winner = ws / json.loads(proc.stdout)["path"]
    data, body = read_frontmatter(winner)
    data["why_it_won"]["pattern_keys"].append("subject_line.fake_reply_prefix")  # a hand edit
    winner.write_text(render_frontmatter(data, body))
    script("build_index.py", "--root", ws)
    proc = validate(ws)
    assert proc.returncode == 1 and "banned" in proc.stdout, proc.stdout

    shared = home / "shared"
    path = shared / "playbooks" / "email" / "pb-20261204-audit-trigger-3step-m4k8.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(shared_playbook(), sort_keys=False))
    script("build_index.py", "--root", shared)
    assert validate(shared).returncode == 0, validate(shared).stdout
    path.write_text(yaml.safe_dump({k: v for k, v in shared_playbook().items() if k != "compliance"}, sort_keys=False))
    proc = validate(shared)
    assert proc.returncode == 1 and "missing its compliance block" in proc.stdout, proc.stdout


# --------------------------------------------------------------------------- #
# 9-11. SessionStart, workflow counter and review nudge
# --------------------------------------------------------------------------- #


def session_context(env: Mapping[str, str], now: str = "2026-11-20T18:00:00Z") -> str:
    data = {"session_id": "s1", "hook_event_name": "SessionStart", "source": "startup",
            "cwd": env["CLAUDE_PROJECT_DIR"]}  # fmt: skip
    out, proc = run_hook("session_start.py", data, {**env, "GTM_FAKE_NOW": now})
    assert proc.returncode == 0, proc.stderr
    text = str(out["hookSpecificOutput"]["additionalContext"])
    assert len(text) < 2500, len(text)
    return text


def test_09_session_start_context_in_every_case(
    company: tuple[Path, dict[str, str]], session: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    ws, env = company
    running = experiment(ws, slug="running-subjects", conclude=False)
    text = session_context(env)
    assert "client mode" in text and "northwind-pay" in text and "Shared brain: v1.0.0 pinned" in text
    assert running in text and "/gtm:experiment" in text and "Warnings:" not in text

    # Read from the index only: garbling the entry files themselves changes nothing.
    path = decision(ws, running)[0]
    path.write_text("not front matter at all")
    assert session_context(env) == text

    assert "key mismatch" in session_context({**env, "GTM_CLIENT": "ledgerly"})
    (ws / "context" / "pricing.md").write_text("# Pricing\n")  # a new file nobody indexed
    assert "index.json looks stale" in session_context(env)

    _, renv = session
    assert session_context(renv).startswith("GTM Brain: review mode. 3 client workspace(s)")

    empty = tmp_path / "not-a-workspace"
    empty.mkdir()
    platform = hook_env(empty, Path(env["CLAUDE_PLUGIN_DATA"]))
    assert session_context(platform).startswith("GTM Brain: platform development mode")
    missing = session_context({**platform, "GTM_CLIENT": "northwind-pay"})
    assert "no client.json" in missing and "gtm start northwind-pay" in missing


def post_tool(env: Mapping[str, str], tool: str, tool_input: Mapping[str, Any], when: datetime) -> str | None:
    data = {"session_id": "s1", "hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": dict(tool_input),
            "tool_response": {}, "cwd": env["CLAUDE_PROJECT_DIR"]}  # fmt: skip
    out, proc = run_hook("workflow_counter.py", data, {**env, "GTM_FAKE_NOW": when.strftime("%Y-%m-%dT%H:%M:%SZ")})
    assert proc.returncode == 0
    return out.get("hookSpecificOutput", {}).get("additionalContext") if out else None


def test_10_workflow_counter_suggests_once_after_five_runs(company: tuple[Path, dict[str, str]]) -> None:
    _, env = company
    run = [
        (f"mcp__sending__{READ_TOOL}", {}),
        ("mcp__sending__campaign_metrics", {"campaign_id": "camp-1"}),
        ("Bash", {"command": f"python3 {SCRIPTS}/sending_import.py metrics --pull camp-1"}),
    ]
    t0 = datetime(2026, 11, 20, 17, 0)
    suggestions: list[tuple[int, str]] = []
    minute = 0
    for n in range(1, 7):
        for tool, tool_input in run:
            text = post_tool(env, tool, tool_input, t0 + timedelta(minutes=minute))
            minute += 1
            if text:
                suggestions.append((n, text))
    assert len(suggestions) == 1, suggestions
    n, text = suggestions[0]
    assert n == 5 and "completed 5 times" in text and "/gtm:crystallize" in text


def stop(env: Mapping[str, str], when: str = FRIDAY, **extra: Any) -> str | None:
    data = {"session_id": "s1", "hook_event_name": "Stop", "stop_hook_active": False,
            "cwd": env["CLAUDE_PROJECT_DIR"], **extra}  # fmt: skip
    out, proc = run_hook("review_nudge.py", data, {**env, "GTM_FAKE_NOW": when})
    assert proc.returncode == 0
    return out.get("hookSpecificOutput", {}).get("additionalContext") if out else None


def test_11_review_nudge_once_a_week_and_never_headless_or_in_review(
    company: tuple[Path, dict[str, str]], session: tuple[Path, dict[str, str]]
) -> None:
    ws, env = company
    experiment(ws, slug="ready-subjects", conclude=False)  # running, past min_days and min sample
    assert stop(env, stop_hook_active=True) is None
    assert stop({**env, "GTM_HEADLESS": "1"}) is None
    assert stop({**env, "CI": "true"}) is None
    first = stop(env)
    assert first and "ready to conclude" in first
    assert stop(env) is None  # once per week
    assert stop(env, "2026-12-11T21:30:00Z")  # and again the next Friday
    _, renv = session
    assert stop(renv) is None


# --------------------------------------------------------------------------- #
# 12-14. The weekly loop, efficacy and releases
# --------------------------------------------------------------------------- #

MEDIUM_LOSS = ((1150, 23), (1170, 9))
REVIEW_NOW = "2026-12-04T21:00:00Z"


def reviewer_stub(shared: Path) -> list[str]:
    """The review's LLM step, made deterministic: write the reviewer's text into every drafted entry."""
    done = []
    for path in sorted(shared.glob("*/*.md")):
        data, body = read_frontmatter(path)
        if not any(isinstance(v, str) and v.startswith("TODO(review)") for v in data.values()):
            continue
        keys = ", ".join(data.get("pattern_keys") or [])
        data["title"] = f"What the evidence says about {keys}"
        data["mechanism"] = f"Buyers like {{{{persona}}}} respond to {keys} because it speaks to their own context."
        data["how_to_apply"] = f"Use {keys} in the first touch for {{{{persona}}}}."
        data["boundary"] = "Untested outside the segments in the evidence."
        path.write_text(render_frontmatter(data, body))
        done.append(path.relative_to(shared).as_posix())
    gindex.write_index(shared)
    return done


def weekly_review(home: Path, dest: Path, now: str = REVIEW_NOW) -> dict[str, Any]:
    """`gtm review` with the stub in Claude's place, then `gtm review --accept`. Returns report.json."""
    for cid in COMPANIES:
        commit(workspace(home, cid))
    proc = script("review_session.py", "prepare", "--review", home, "--dest", dest, "--now", now)
    assert proc.returncode == 0, proc.stderr
    report: dict[str, Any] = json.loads((dest / "report.json").read_text())
    proc = script("friday_prep.py", "--workspace", dest, "--apply", dest / "report.json", "--now", now)
    assert proc.returncode == 0, proc.stderr
    reviewer_stub(dest / "shared")
    proc = script("review_session.py", "collect", "--review", home, "--dest", dest, "--now", now)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert script("review_session.py", "clean", "--review", home, "--dest", dest).returncode == 0
    proc = script("review_session.py", "accept", "--review", home)
    assert proc.returncode == 0, proc.stderr
    return report


def verdicts(report: Mapping[str, Any]) -> dict[str, tuple[str, str | None]]:
    return {g["key"].split("|")[1]: (g["verdict"], g["reason"]) for g in report["groups"]}


def seed_week(home: Path) -> None:
    """One week of concluded experiments across the three companies."""
    nw, lg, cw = (workspace(home, c) for c in COMPANIES)
    for ws, tag in ((nw, "nw"), (lg, "lg")):
        experiment(ws, slug=f"question-{tag}", keys=("subject_line.question",))  # 2 fintech
    for ws, tag in ((nw, "nw"), (lg, "lg"), (cw, "cw")):
        experiment(ws, slug=f"peer-proof-{tag}", keys=("angle.peer_proof",))  # 3 companies, 2 verticals
    experiment(nw, slug="audit-nw", keys=("offer.free_audit",))
    experiment(lg, slug="audit-lg", keys=("offer.free_audit",))
    experiment(cw, BIG_WIN, slug="audit-cw", keys=("offer.free_audit",))  # 10x the others' lift
    experiment(nw, slug="soft-cta-nw", keys=("cta.soft_interest",))  # 1 company


def test_12_weekly_review_verdicts(home: Path, tmp_path: Path) -> None:
    seed_week(home)
    report = weekly_review(home, tmp_path / "review-session")
    v = verdicts(report)
    assert v["subject_line.question"] == ("promote_segment", None)
    assert v["angle.peer_proof"] == ("promote_universal", None)
    assert v["offer.free_audit"] == ("promote_segment", "heterogeneous_effect")  # effect range above 5x
    # Not promoted: kept as an unproven candidate until a second company agrees (IMPLEMENTATION_NOTES, Phase 9).
    assert v["cta.soft_interest"] == ("candidate", "single_client")
    audit = next(g for g in report["groups"] if g["key"].startswith("email|offer.free_audit|"))
    # Downgraded: the lesson is built from, and shown to, only the vertical that clears the segment bar alone.
    assert audit["applies_to"]["verticals"] == ["fintech"] and len(audit["used_decisions"]) == 2

    shared = home / "shared"
    lessons = {read_frontmatter(p)[0]["pattern_keys"][0]: read_frontmatter(p)[0] for p in shared.glob("lessons/*.md")}
    assert lessons["subject_line.question"]["scope"] == "segment"
    assert lessons["angle.peer_proof"]["scope"] == "universal"
    assert lessons["offer.free_audit"]["scope"] == "segment"
    assert lessons["cta.soft_interest"]["status"] == "candidate"
    text = "".join(p.read_text() for p in shared.rglob("*.md"))
    for name, alias, domain, _ in COMPANIES.values():
        assert name not in text and alias not in text and domain not in text
    assert validate(shared, "--registry", home / "registry" / "clients.json").returncode == 0


def test_13_a_lesson_that_hurts_is_proposed_for_deprecation(home: Path, tmp_path: Path) -> None:
    nw, lg = workspace(home, "northwind-pay"), workspace(home, "ledgerly")
    for ws, tag in ((nw, "nw"), (lg, "lg")):
        experiment(ws, slug=f"question-{tag}")
    weekly_review(home, tmp_path / "review-session")
    reg = home / "registry" / "clients.json"
    assert script("release_shared.py", "--shared", home / "shared", "--registry", reg).returncode == 0
    lesson_path = next((home / "shared" / "lessons").glob("les-*.md"))
    lesson_id = lesson_path.stem
    for ws in (nw, lg):
        assert script("bootstrap.py", "sync", ws, "--shared", home / "shared").returncode == 0

    # Applied in 8 tests: 1 win, 7 losses. 4 comparable tests without it: all wins.
    start = parse_ts("2026-12-07T17:00:00Z")
    for i in range(8):
        ws = (nw, lg)[i % 2]
        arms = MEDIUM_WIN if i == 0 else MEDIUM_LOSS
        experiment(ws, arms, slug=f"applied-{i}", keys=("offer.trial",), lessons=(lesson_id,), start=at(i / 4, start))
    for i in range(4):
        experiment((nw, lg)[i % 2], slug=f"baseline-{i}", keys=("offer.benchmark",), start=at(2 + i / 4, start))
    for ws in (nw, lg):
        assert validate(ws).returncode == 0
        commit(ws)

    out = tmp_path / "report.json"
    proc = script(
        "friday_prep.py", "--workspace", home, "--out", out, "--mode", "loop", "--now", "2026-12-18T21:00:00Z"
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(out.read_text())
    row = next(r for r in report["efficacy"] if r["lesson_id"] == lesson_id)
    assert row["status"] == "hurting" and row["applications"] == 8 and row["proposal"] == "deprecate"
    assert any(d["lesson_id"] == lesson_id for d in report["deprecations"])

    # The automated loop acts on it: one commit, which `gtm undo` can revert.
    proc = script("learning_loop.py", "run", "--review", home, "--json", "--now", "2026-12-18T21:00:00Z")
    assert proc.returncode == 0, proc.stderr
    data = read_frontmatter(lesson_path)[0]
    assert data["status"] == "deprecated" and "efficacy hurting" in data["deprecation_reason"]
    proc = script("learning_loop.py", "undo", "--review", home, "--json")
    assert proc.returncode == 0, proc.stderr
    assert read_frontmatter(lesson_path)[0]["status"] == "active"


def test_14_release_bumps_tags_and_the_workspace_shows_the_new_version(home: Path, tmp_path: Path) -> None:
    shared, reg = home / "shared", home / "registry" / "clients.json"
    seed_week(home)
    weekly_review(home, tmp_path / "review-session")  # the merged review branch
    assert all(read_frontmatter(p)[0]["released_in"] is None for p in shared.glob("lessons/*.md"))
    proc = script("release_shared.py", "--shared", shared, "--registry", reg, "--note", "Weekly review 2026-12-04.")
    assert proc.returncode == 0, proc.stderr
    assert (shared / "VERSION").read_text().strip() == "1.1.0"  # new lessons: a minor release
    assert "v1.1.0" in git(shared, "tag", "--list")
    changelog = (shared / "CHANGELOG.md").read_text()
    assert "1.1.0" in changelog and "Weekly review 2026-12-04." in changelog
    for path in shared.glob("lessons/*.md"):
        data = read_frontmatter(path)[0]
        assert data["released_in"] == "v1.1.0"  # active and candidate entries alike
    assert git(shared, "status", "--porcelain") == ""

    # The company workspace moves to the release, and SessionStart shows it.
    ws = workspace(home, "ledgerly")
    env = hook_env(ws, tmp_path / "plugin-data", GTM_CLIENT="ledgerly", GTM_SENDING_KEY_FP=key_fp(KEY))
    assert "Shared brain: v1.0.0 pinned" in session_context(env)
    assert script("bootstrap.py", "sync", ws, "--shared", shared).returncode == 0
    assert (ws / "SHARED_VERSION").read_text().strip() == "1.1.0"
    text = session_context(env)
    assert "Shared brain: v1.1.0 pinned" in text and "question" in text  # the new segment lesson shows up
