"""Builders for hook tests: client, review and platform workspaces plus hook runners.

All names, domains and people are fictional (`.test` domains, 555-01xx numbers).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from gtm.brain import index as gindex
from gtm.core.util import render_frontmatter, write_json

REPO = Path(__file__).resolve().parent.parent
HOOKS = REPO / "hooks"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
HOOK_PAYLOADS = FIXTURES / "hooks"


def key_fp(key: str) -> str:
    """The fingerprint `gtm start` gives a session for `key` (length in bytes, then SHA-256)."""
    return f"{len(key.encode())}:{hashlib.sha256(key.encode()).hexdigest()}"


TEST_KEY = "test-key-not-real"
TEST_KEY_FP = key_fp(TEST_KEY)

if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))

LESSON_BASE: dict[str, Any] = {
    "schema_version": 1,
    "status": "active",
    "scope": "segment",
    "polarity": "positive",
    "channel": "email",
    "applies_to": {"verticals": ["fintech"], "personas": [], "company_sizes": [], "offer_types": [], "geos": []},
    "pattern_keys": ["subject_line.question"],
    "confidence": "medium",
    "validation_level": "leading",
    "efficacy": {"applications": 0, "wins_when_applied": 0, "baseline_win_rate": None, "status": "unmeasured"},
    "review_by": "2027-02-26",
}


def add_lesson(shared: Path, lesson_id: str, title: str, **fields: Any) -> None:
    data = {**LESSON_BASE, "id": lesson_id, "title": title, **fields}
    (shared / "lessons" / f"{lesson_id}.md").write_text(render_frontmatter(data, "\nMechanism.\n"))


def fake_submodule_tags(shared: Path, tags: list[str]) -> None:
    """Make shared/ look like a submodule checkout whose git dir has these tags."""
    gitdir = shared.parent / ".git" / "modules" / "shared"
    (gitdir / "refs" / "tags").mkdir(parents=True, exist_ok=True)
    for tag in tags:
        (gitdir / "refs" / "tags" / tag).write_text("0" * 40 + "\n")
    (shared / ".git").write_text("gitdir: ../.git/modules/shared\n")


def write_decision(root: Path, dec_id: str, status: str, started: str, **fields: Any) -> Path:
    """A minimal decision file for guard tests (not schema-complete)."""
    data = {"schema_version": 1, "id": dec_id, "status": status, "started": started, **fields}
    path = root / "decisions" / f"{dec_id[4:8]}-{dec_id[8:10]}-{dec_id[10:12]}{dec_id[12:]}.md"
    path.write_text(render_frontmatter(data, "\nNotes.\n"))
    return path


def build_review(root: Path, shared_src: Path, clients: Mapping[str, Path]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(shared_src, root / "shared")
    (root / "clients").mkdir()
    registry = []
    for cid, src in clients.items():
        shutil.copytree(src, root / "clients" / cid, ignore=shutil.ignore_patterns("shared"))
        data = json.loads((src / "client.json").read_text())
        registry.append(
            {
                "id": cid,
                "display_name": data["display_name"],
                "aliases": data.get("aliases", []),
                "domains": data.get("domains", []),
                "repo": f"example-org/gtm-client-{cid}",
                "owners": data.get("owners", []),
                "status": "active",
            }
        )
    (root / "registry").mkdir()
    write_json(root / "registry" / "clients.json", {"schema_version": 1, "clients": registry})
    return root


def reindex(root: Path) -> None:
    gindex.write_index(root)


def hook_env(project: Path, data: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GTM_", "CLAUDE_"))}
    env.pop("CI", None)
    env.pop("GITHUB_ACTIONS", None)
    env.update(
        {
            "CLAUDE_PROJECT_DIR": str(project),
            "CLAUDE_PLUGIN_ROOT": str(REPO),
            "CLAUDE_PLUGIN_DATA": str(data),
            "GTM_OPERATOR": "@alex-operator",
        }
    )
    env.update(extra)
    return env


def unmeasured(env: Mapping[str, str]) -> dict[str, str]:
    """`env` without coverage's subprocess settings, so a timing test times the hook, not coverage starting up
    inside it (pyproject's patch = ["subprocess"] measures every other hook run)."""
    return {k: v for k, v in env.items() if not k.startswith("COVERAGE_")}


def run_hook(
    script: str, payload: Any, env: Mapping[str, str]
) -> tuple[dict[str, Any], subprocess.CompletedProcess[str]]:
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(HOOKS / script)],
        input=stdin,
        capture_output=True,
        text=True,
        env=dict(env),
        timeout=20,
        check=False,
    )
    out = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return out, proc


def payload(tool: str, tool_input: Mapping[str, Any], cwd: Path, **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "session_id": "sess-1",
        "transcript_path": "/dev/null",
        "cwd": str(cwd),
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": dict(tool_input),
    }
    data.update(extra)
    return data
