"""Operator CLI tests (spec §7): start, pre-flight, secret resolution, status, validate."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from conftest import build_client, build_shared
from hook_helpers import REPO, reindex

CLI = REPO / "cli" / "gtm"
SECRET = "inst-test-key-0000-not-real"


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    record = tmp_path / "claude-env.json"
    # Fake claude: records whether the key arrived (and its hash), never the key itself.
    _exe(
        bindir / "claude",
        f"""python3 - "$@" <<'PY'
import hashlib, json, os, sys
key = os.environ.get("SENDING_API_KEY", "")
json.dump({{"cwd": os.getcwd(), "client": os.environ.get("GTM_CLIENT"), "operator": os.environ.get("GTM_OPERATOR"),
           "key_sha": hashlib.sha256(key.encode()).hexdigest() if key else None, "mode": os.environ.get("GTM_MODE"),
           "args": sys.argv[1:], "salt": bool(os.environ.get("GTM_REF_SALT"))}},
          open({str(record)!r}, "w"))
PY
""",
    )
    _exe(bindir / "op", f'[[ "$1" == read ]] && printf %s {SECRET!r}\n')
    _exe(bindir / "vault", f'[[ "$1 $2" == "kv get" ]] && printf %s {SECRET!r}\n')
    e = {k: v for k, v in os.environ.items() if not k.startswith(("GTM_", "SENDING_", "CLAUDE_"))}
    e.update(
        {
            "PATH": f"{bindir}:{e['PATH']}",
            "HOME": str(tmp_path / "home"),
            "GTM_CLIENTS_DIR": str(tmp_path / "clients"),
            "GTM_OPERATOR": "@alex-operator",
            "GTM_MODE": "review",
        }
    )
    (tmp_path / "home").mkdir()
    return e


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    shared = build_shared(tmp_path / "shared-src")
    return build_client(tmp_path / "clients" / "gtm-client-northwind-pay", "northwind-pay", shared)


def gtm(env: dict[str, str], *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(CLI), *args], env=env, cwd=cwd, capture_output=True, text=True, timeout=120, check=False
    )


def recorded(env: dict[str, str]) -> dict[str, object]:
    path = Path(env["HOME"]).parent / "claude-env.json"
    data: dict[str, object] = json.loads(path.read_text())
    return data


def test_version_and_help(env: dict[str, str]) -> None:
    version = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())["version"]
    assert gtm(env, "version").stdout.strip() == f"gtm {version}"
    out = gtm(env, "help").stdout
    for cmd in ("start <client-id>", "status", "validate", "offboard <client-id>"):
        assert cmd in out
    bad = gtm(env, "frobnicate")
    assert bad.returncode == 2 and "unknown command" in bad.stderr


def test_start_resolves_op_secret_and_execs_claude(env: dict[str, str], workspace: Path) -> None:
    proc = gtm(env, "start", "northwind-pay")
    assert proc.returncode == 0, proc.stderr
    assert SECRET not in proc.stdout + proc.stderr
    rec = recorded(env)
    import hashlib

    assert rec["key_sha"] == hashlib.sha256(SECRET.encode()).hexdigest()
    assert rec["client"] == "northwind-pay" and rec["operator"] == "@alex-operator"
    assert Path(str(rec["cwd"])).resolve() == workspace.resolve()
    assert rec["mode"] is None  # GTM_MODE is cleared: one client session, never review mode


def test_start_env_and_vault_refs(env: dict[str, str], workspace: Path) -> None:
    data = json.loads((workspace / "client.json").read_text())
    data["connectors"]["sending"]["secret_ref"] = "env:NW_SENDING"
    (workspace / "client.json").write_text(json.dumps(data))
    reindex(workspace)
    assert "not set" in gtm(env, "start", "northwind-pay").stderr
    assert gtm({**env, "NW_SENDING": SECRET}, "start", "northwind-pay").returncode == 0
    data["connectors"]["sending"]["secret_ref"] = "vault:secret/gtm/nw#api_key"
    (workspace / "client.json").write_text(json.dumps(data))
    reindex(workspace)
    assert gtm(env, "start", "northwind-pay").returncode == 0
    data["connectors"]["sending"]["secret_ref"] = "vault:secret/gtm/nw"
    (workspace / "client.json").write_text(json.dumps(data))
    reindex(workspace)
    assert "vault:<path>#<field>" in gtm(env, "start", "northwind-pay").stderr


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d.update(id="ledgerly"), "expected 'northwind-pay'"),
        (lambda d: d.update(status="inactive"), "not active"),
        (lambda d: d.update(min_plugin_version="99.0.0"), "requires gtm plugin >= 99.0.0"),
        (lambda d: d["connectors"].pop("sending"), "no connectors.sending.secret_ref"),
        (lambda d: d["connectors"]["sending"].update(secret_ref="plain-key-value"), "unsupported secret_ref"),
    ],
)
def test_start_preflight_failures(env: dict[str, str], workspace: Path, mutate, message: str) -> None:  # type: ignore[no-untyped-def]
    data = json.loads((workspace / "client.json").read_text())
    mutate(data)
    (workspace / "client.json").write_text(json.dumps(data))
    if data.get("id") == "northwind-pay":
        reindex(workspace)
    proc = gtm(env, "start", "northwind-pay")
    assert proc.returncode != 0 and message in proc.stderr
    assert not (Path(env["HOME"]).parent / "claude-env.json").exists()


def test_start_requires_fresh_index_and_submodule(env: dict[str, str], workspace: Path) -> None:
    (workspace / "context" / "offer.md").write_text("# Offer\n")
    assert "index.json is stale" in gtm(env, "start", "northwind-pay").stderr
    reindex(workspace)
    shutil.rmtree(workspace / "shared")
    assert "submodule is not initialized" in gtm(env, "start", "northwind-pay").stderr


def test_start_warns_on_dirty_tree(env: dict[str, str], workspace: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    proc = gtm(env, "start", "northwind-pay")
    assert proc.returncode == 0 and "uncommitted changes" in proc.stderr


def test_start_rejects_bad_ids_and_missing_workspace(env: dict[str, str]) -> None:
    assert "invalid client id" in gtm(env, "start", "../etc").stderr
    assert "no workspace" in gtm(env, "start", "ledgerly").stderr
    assert "usage" in gtm(env, "start").stderr


def test_status(env: dict[str, str], workspace: Path) -> None:
    proc = gtm(env, "status", "northwind-pay")
    assert proc.returncode == 0 and "client mode" in proc.stdout and "northwind-pay" in proc.stdout
    assert "client mode" in gtm(env, "status", cwd=workspace).stdout


def test_validate_client_repo(env: dict[str, str], workspace: Path) -> None:
    proc = gtm(env, "validate", str(workspace))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "all checks passed" in proc.stderr
    (workspace / "context" / "offer.md").write_text("Reach jordan@realco.io\n")
    proc = gtm(env, "validate", str(workspace))
    assert proc.returncode != 0 and "some checks failed" in proc.stderr


@pytest.fixture
def review_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "home" / "gtm" / "gtm-review"
    build_shared(ws / "shared")
    (ws / "registry").mkdir(parents=True)
    entry = {
        "id": "northwind-pay",
        "display_name": "Northwind Pay",
        "domains": ["northwind-pay.test"],
        "repo": "northwind/gtm-client-northwind-pay",
        "owners": ["@alex-operator"],
        "status": "active",
    }
    (ws / "registry" / "clients.json").write_text(json.dumps({"schema_version": 1, "clients": [entry]}))
    return ws


def test_offboard_opens_review_session_with_salt(env: dict[str, str], review_ws: Path) -> None:
    proc = gtm(
        {**env, "GTM_REF_SALT_REF": "op://Personal/gtm-ref-salt/password", "SENDING_API_KEY": SECRET},
        "offboard",
        "northwind-pay",
    )
    assert proc.returncode == 0, proc.stderr
    assert SECRET not in proc.stdout + proc.stderr
    rec = recorded(env)
    assert rec["args"] == ["/gtm:offboard-client northwind-pay"] and rec["mode"] == "review" and rec["salt"]
    assert rec["key_sha"] is None and rec["client"] is None  # no company key in the review session
    assert Path(str(rec["cwd"])).resolve() == review_ws.resolve()


def test_offboard_failures(env: dict[str, str], review_ws: Path, tmp_path: Path) -> None:
    proc = gtm(env, "offboard", "northwind-pay")
    assert proc.returncode == 0 and "evidence removal (step 3) will be unavailable" in proc.stderr
    assert not recorded(env)["salt"]
    assert "not in" in gtm(env, "offboard", "ledgerly").stderr
    assert "invalid client id" in gtm(env, "offboard", "Bad_Id").stderr
    assert "usage" in gtm(env, "offboard").stderr
    assert "no review workspace" in gtm({**env, "GTM_REVIEW_DIR": str(tmp_path / "nope")}, "offboard", "x1").stderr
    shutil.rmtree(review_ws / "shared")
    assert "no shared/" in gtm(env, "offboard", "northwind-pay").stderr
    (review_ws / "registry" / "clients.json").unlink()
    assert "no registry" in gtm(env, "offboard", "northwind-pay").stderr
