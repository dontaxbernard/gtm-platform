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
from hook_helpers import REPO, key_fp, reindex

CLI = REPO / "cli" / "gtm"
FAKE_SECURITY = Path(__file__).resolve().parent / "fixtures" / "fake-security"
SECRET = "inst-test-key-0000-not-real"


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    record = tmp_path / "claude-env.json"
    # Fake claude: records whether the key arrived (it must not), and the fingerprint `gtm start` passes instead.
    _exe(
        bindir / "claude",
        f"""python3 - "$@" <<'PY'
import hashlib, json, os, sys
if sys.argv[1:] == ["--version"]:
    print(os.environ.get("FAKE_CLAUDE_VERSION", "2.1.340 (Claude Code)"))
    sys.exit(0)
key = os.environ.get("GTM_SENDING_KEY", "")
json.dump({{"cwd": os.getcwd(), "client": os.environ.get("GTM_CLIENT"), "operator": os.environ.get("GTM_OPERATOR"),
           "key_in_env": bool(key), "key_fp": os.environ.get("GTM_SENDING_KEY_FP"), "mode": os.environ.get("GTM_MODE"),
           "args": sys.argv[1:], "salt": bool(os.environ.get("GTM_REF_SALT"))}},
          open({str(record)!r}, "w"))
PY
""",
    )
    _exe(bindir / "op", f'[[ "$1" == read ]] && printf %s {SECRET!r}\n')
    shutil.copy(FAKE_SECURITY, bindir / "security")
    _exe(bindir / "vault", f'[[ "$1 $2" == "kv get" ]] && printf %s {SECRET!r}\n')
    e = {k: v for k, v in os.environ.items() if not k.startswith(("GTM_", "CLAUDE_"))}
    e.update(
        {
            "PATH": f"{bindir}:{e['PATH']}",
            "HOME": str(tmp_path / "home"),
            "GTM_CLIENTS_DIR": str(tmp_path / "clients"),
            "GTM_REVIEW_DIR": str(tmp_path / "home" / "gtm" / "gtm-review"),
            "GTM_KEYCHAIN_BACKEND": "macos",
            "FAKE_KEYCHAIN": str(tmp_path / "keychain"),
            "CLAUDE_PLUGIN_DATA": str(tmp_path / "plugin-data"),
            # Offboarding deletes Claude Code's records; keep it away from the real ones and running sessions.
            "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-config"),
            "GTM_TEST_CLOCK": "1",
            "GTM_TEST_PROCESSES": "[]",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@noreply.test",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@noreply.test",
            "GIT_CONFIG_GLOBAL": "/dev/null",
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


def gtm(env: dict[str, str], *args: str, cwd: Path | None = None, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(CLI), *args],
        env=env,
        cwd=cwd,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def recorded(env: dict[str, str]) -> dict[str, object]:
    path = Path(env["HOME"]).parent / "claude-env.json"
    data: dict[str, object] = json.loads(path.read_text())
    return data


def test_version_and_help(env: dict[str, str]) -> None:
    version = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())["version"]
    assert gtm(env, "version").stdout.strip() == f"gtm {version}"
    out = gtm(env, "help").stdout
    for cmd in (
        "onboard <company-id>",
        "start <company-id>",
        "key <company-id>",
        "offboard <company-id>",
        "sync",
        "status",
        "validate",
        "setup",
    ):
        assert cmd in out
    bad = gtm(env, "frobnicate")
    assert bad.returncode == 2 and "unknown command" in bad.stderr


def test_start_resolves_op_secret_and_execs_claude(env: dict[str, str], workspace: Path) -> None:
    proc = gtm(env, "start", "northwind-pay")
    assert proc.returncode == 0, proc.stderr
    assert SECRET not in proc.stdout + proc.stderr
    rec = recorded(env)
    # Audit H4: the session gets the key's fingerprint, never the key.
    assert rec["key_in_env"] is False and rec["key_fp"] == key_fp(SECRET)
    assert rec["client"] == "northwind-pay" and rec["operator"] == "@alex-operator"
    assert Path(str(rec["cwd"])).resolve() == workspace.resolve()
    assert rec["mode"] is None  # GTM_MODE is cleared: one client session, never review mode


def _no_username(env: dict[str, str]) -> dict[str, str]:
    _exe(Path(env["PATH"].split(":")[0]) / "gh", "exit 1\n")  # gh not signed in
    return {k: v for k, v in env.items() if k != "GTM_OPERATOR"}


def test_start_without_a_github_username_says_how_to_set_it(env: dict[str, str], workspace: Path) -> None:
    # Found by the first live trial run: "as unknown" with no hint.
    proc = gtm(_no_username(env), "start", "northwind-pay")
    assert proc.returncode == 0, proc.stderr
    assert "as unknown" in proc.stderr and "git config --global github.user YOUR-USERNAME" in proc.stderr
    assert "<" not in proc.stderr.split("github.user", 1)[1].split("\n", 1)[0]  # safe to paste: no shell redirect
    # The session gets no made-up owner, so "owner is required" still guards new records.
    assert recorded(env)["operator"] == ""
    named = gtm(env, "start", "northwind-pay")  # a known username: no hint
    assert "as @alex-operator" in named.stderr and "github.user" not in named.stderr


def test_the_username_advice_works(env: dict[str, str], workspace: Path) -> None:
    # What the hint tells the owner to run, given to git the way `git config --global` would.
    e = {**_no_username(env), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "github.user", "GIT_CONFIG_VALUE_0": "octocat"}
    proc = gtm(e, "start", "northwind-pay")
    assert proc.returncode == 0 and "as @octocat" in proc.stderr and "github.user" not in proc.stderr
    assert recorded(env)["operator"] == "@octocat"


def _saved_username(e: dict[str, str]) -> str:
    """github.user in the test's own global git config, or "" when gtm saved nothing."""
    path = Path(e["GIT_CONFIG_GLOBAL"])
    if not path.exists():
        return ""
    got = subprocess.run(["git", "config", "--file", str(path), "--get", "github.user"], capture_output=True, text=True)
    return got.stdout.strip()


ASKED = b"or press Enter"


def _ask_env(env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    """No GitHub username anywhere, and a global git config gtm can write to."""
    return {**_no_username(env), "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig")}


def test_start_on_a_terminal_asks_for_the_username_once_and_saves_it(
    env: dict[str, str], workspace: Path, tmp_path: Path
) -> None:
    e = _ask_env(env, tmp_path)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead="", answer="octocat\n", prompt=ASKED)
    assert code == 0, out
    assert "saved octocat as your GitHub username on this computer" in out
    assert "To change it, run: git config --global github.user NEW-NAME" in out and "press Enter to skip" in out
    assert "as @octocat" in out and "as unknown" not in out
    assert _saved_username(e) == "octocat" and recorded(env)["operator"] == "@octocat"
    again = gtm(e, "start", "northwind-pay")  # the next start finds it: no question, no hint
    assert again.returncode == 0 and "as @octocat" in again.stderr and "github.user" not in again.stderr
    assert recorded(env)["operator"] == "@octocat"


def test_a_pasted_line_is_not_taken_as_the_username(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead=PASTED, answer="@octocat\n", prompt=ASKED)
    assert code == 0, out
    assert "ignored 1 pasted line: not used as an answer, not run" in out and "/opt/next-command" not in out
    assert _saved_username(e) == "octocat"  # a typed @ is dropped


def test_skipping_the_username_question_saves_nothing(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead="", answer="\n", prompt=ASKED)
    assert code == 0, out
    assert "as unknown" in out and "git config --global github.user YOUR-USERNAME" in out
    assert _saved_username(e) == "" and recorded(env)["operator"] == ""


def test_a_wrong_username_is_not_saved_or_shown(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    for wrong in ("sk-live key 123", "-octocat", "a" * 40, "octo_cat"):
        code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead="", answer=f"{wrong}\n", prompt=ASKED)
        assert code == 0, out
        assert "that is not a GitHub username" in out and "clear your screen" in out
        assert wrong not in out  # it could have been a pasted key
        assert _saved_username(e) == "" and recorded(env)["operator"] == ""


def test_a_username_that_cannot_be_saved_still_names_this_session(
    env: dict[str, str], workspace: Path, tmp_path: Path
) -> None:
    e = {**_no_username(env), "GIT_CONFIG_GLOBAL": str(tmp_path / "missing-dir" / "gitconfig")}
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead="", answer="octocat\n", prompt=ASKED)
    assert code == 0, out
    assert "could not save it, so only this run uses octocat." in out and "git config --global github.user" in out
    assert recorded(env)["operator"] == "@octocat"


def test_start_without_a_terminal_never_asks(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    proc = gtm(e, "start", "northwind-pay", stdin="octocat\n")  # a script or schedule: no question, nothing read
    assert proc.returncode == 0 and "press Enter to skip" not in proc.stderr and "as unknown" in proc.stderr
    assert _saved_username(e) == "" and recorded(env)["operator"] == ""


def test_start_stops_when_pasted_input_before_the_username_question_cannot_be_cleared(
    env: dict[str, str], workspace: Path, tmp_path: Path
) -> None:
    e = _ask_env(_broken_drain(env, tmp_path), tmp_path)
    claude_log = Path(env["HOME"]).parent / "claude-env.json"
    claude_log.unlink(missing_ok=True)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead=PASTED, answer="octocat\n", prompt=ASKED)
    assert code != 0 and "this question was not asked; nothing was saved" in out
    assert not claude_log.exists() and _saved_username(e) == ""  # Claude Code never started


def test_onboard_on_a_terminal_saves_the_username_as_the_owner(env: dict[str, str], tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    code, out = gtm_tty(e, *QUIET_ONBOARD, "--name", "Acme", pasted_ahead="", answer="octocat\n", prompt=ASKED)
    assert code == 0, out
    doc = json.loads(Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme", "client.json").read_text())
    assert doc["owners"] == ["@octocat"] and _saved_username(e) == "octocat" and "press Enter to cancel setup" in out


def test_onboard_without_a_terminal_never_saves_a_piped_username(env: dict[str, str], tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    proc = gtm(e, *QUIET_ONBOARD, "--name", "Acme", stdin="octocat\n")  # a script: nothing read, nothing written
    assert proc.returncode != 0 and "each company needs an owner, so nothing was created: pass --owner" in proc.stderr
    assert "press Enter" not in proc.stderr and _saved_username(e) == ""
    assert not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists()


def test_lines_pasted_with_the_username_never_reach_claude_code(
    env: dict[str, str], workspace: Path, tmp_path: Path
) -> None:
    seen, probe = tmp_path / "claude-stdin.txt", tmp_path / "probe.py"
    probe.write_text(
        "import os, select\n"
        "data = b''\n"
        "while select.select([0], [], [], 0.5)[0]:\n"
        "    chunk = os.read(0, 4096)\n"
        "    if not chunk:\n"
        "        break\n"
        "    data += chunk\n"
        f"open({str(seen)!r}, 'wb').write(data)\n"
    )
    _exe(Path(env["PATH"].split(":")[0]) / "claude", f'exec python3 "{probe}"\n')  # records what it is typed
    e = _ask_env(env, tmp_path)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead="", answer="octocat\nrm -rf x\n", prompt=ASKED)
    assert code == 0, out
    assert "ignored 1 pasted line after your answer: not used, not run" in out and _saved_username(e) == "octocat"
    assert seen.read_bytes() == b""  # the second pasted line was never typed into the session


def test_start_stops_when_only_the_username_question_cannot_clear_pasted_input(
    env: dict[str, str], workspace: Path, tmp_path: Path
) -> None:
    e = {**_ask_env(_broken_drain(env, tmp_path), tmp_path), "BLOCK_TERMIOS_UNTIL": "1"}  # only the first drain fails
    claude_log = Path(env["HOME"]).parent / "claude-env.json"
    claude_log.unlink(missing_ok=True)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead=PASTED, answer="octocat\n", prompt=b"pasted input")
    assert code != 0 and "this question was not asked; nothing was saved" in out
    assert not claude_log.exists() and _saved_username(e) == ""


def test_start_stops_when_the_rest_of_a_paste_cannot_be_cleared(
    env: dict[str, str], workspace: Path, tmp_path: Path
) -> None:
    e = _ask_env(_broken_drain(env, tmp_path, after=1), tmp_path)  # the drain before the question works, after fails
    claude_log = Path(env["HOME"]).parent / "claude-env.json"
    claude_log.unlink(missing_ok=True)
    code, out = gtm_tty(e, "start", "northwind-pay", pasted_ahead="", answer="octocat\nrm -rf x\n", prompt=ASKED)
    assert code != 0 and "could not clear the rest of what was pasted, so gtm stopped here; nothing was saved" in out
    assert not claude_log.exists() and _saved_username(e) == ""


def test_onboard_stops_when_the_owner_question_is_skipped(env: dict[str, str], tmp_path: Path) -> None:
    e = _ask_env(env, tmp_path)
    code, out = gtm_tty(e, *QUIET_ONBOARD, "--name", "Acme", pasted_ahead="", answer="\n", prompt=ASKED)
    assert code != 0 and "each company needs an owner, so nothing was created" in out
    assert not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists() and _saved_username(e) == ""


def test_onboard_without_a_github_username_says_how_to_set_it(env: dict[str, str]) -> None:
    proc = gtm(_no_username(env), "onboard", "acme", "--yes", "--domain", "acme.test")
    assert proc.returncode != 0 and "pass --owner @YOUR-USERNAME" in proc.stderr
    assert "git config --global github.user YOUR-USERNAME" in proc.stderr
    assert not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists()


def test_declaring_tools_keeps_the_workspace_startable(env: dict[str, str], workspace: Path) -> None:
    proc = gtm(env, "connect", "northwind-pay", "--read-tool", "list_campaigns", "--metrics-tool", "campaign_report")
    assert proc.returncode == 0, proc.stderr
    assert gtm(env, "start", "northwind-pay").returncode == 0  # client.json changed; index.json must follow


def test_start_env_and_vault_refs(env: dict[str, str], workspace: Path) -> None:
    data = json.loads((workspace / "client.json").read_text())
    data["connectors"]["sending"]["secret_ref"] = "env:NW_SENDING_KEY"
    (workspace / "client.json").write_text(json.dumps(data))
    reindex(workspace)
    # Audit H4: an env: key sits in the shell that starts Claude Code, so every command it runs would have it.
    refused = gtm({**env, "NW_SENDING_KEY": SECRET}, "start", "northwind-pay")
    assert refused.returncode != 0 and "keeps the key in your shell" in refused.stderr
    assert "gtm key northwind-pay" in refused.stderr and SECRET not in refused.stdout + refused.stderr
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
    assert "no copy of your shared brain" in gtm(env, "start", "northwind-pay").stderr


def test_start_warns_on_dirty_tree(env: dict[str, str], workspace: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    proc = gtm(env, "start", "northwind-pay")
    assert proc.returncode == 0 and "uncommitted changes" in proc.stderr


def test_start_rejects_bad_ids_and_missing_workspace(env: dict[str, str]) -> None:
    assert "invalid company id" in gtm(env, "start", "../etc").stderr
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


# --------------------------------------------------------------------------- #
# setup / onboard / key / sync / offboard (one-command lifecycle, D16)
# --------------------------------------------------------------------------- #
INST_KEY = "inst-test-key-1111-not-real"


def review_dir(env: dict[str, str]) -> Path:
    return Path(env["GTM_REVIEW_DIR"])


def keychain(env: dict[str, str]) -> dict[str, str]:
    store = Path(env["FAKE_KEYCHAIN"])
    return {p.name: p.read_text() for p in store.iterdir()} if store.is_dir() else {}


def registry_entry(env: dict[str, str], cid: str) -> dict[str, object]:
    data = json.loads((review_dir(env) / "registry" / "clients.json").read_text())
    entry: dict[str, object] = next(c for c in data["clients"] if c["id"] == cid)
    return entry


_TEST_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@noreply.test",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@noreply.test",
}


def git_out(path: Path, *args: str) -> str:
    # CI runners have no git identity, so commits made by the tests bring their own.
    git_env = {**os.environ, **_TEST_GIT_IDENTITY}
    return subprocess.run(
        ["git", *args], cwd=path, env=git_env, capture_output=True, text=True, check=True
    ).stdout.strip()


def test_setup_is_idempotent(env: dict[str, str]) -> None:
    first = gtm(env, "setup")
    assert first.returncode == 0, first.stderr
    assert "stored a new anonymization salt" in first.stderr and set(keychain(env)) == {"gtm-ref-salt"}
    salt = keychain(env)["gtm-ref-salt"]
    second = gtm(env, "setup")
    assert second.returncode == 0 and "created" not in second.stderr and keychain(env)["gtm-ref-salt"] == salt
    assert (review_dir(env) / "shared" / "VERSION").is_file() and gtm(env, "setup", "extra").returncode != 0
    assert gtm(env, "validate", str(review_dir(env))).returncode == 0


def _no_git_identity(env: dict[str, str]) -> dict[str, str]:
    e = {k: v for k, v in env.items() if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_", "EMAIL"))}
    # No auto-detected name from the machine either: exactly a new Mac with git but no user.name.
    e.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.useConfigOnly",
              "GIT_CONFIG_VALUE_0": "true"})
    return e


def test_setup_without_git_identity_makes_nothing_and_reruns_clean(env: dict[str, str]) -> None:
    bare = _no_git_identity(env)
    for _ in range(2):  # running it again gives the same clear answer, not a different error
        proc = gtm(bare, "setup")
        assert proc.returncode != 0 and "\n  git config --global user.name \"Jane Doe\"\n" in proc.stderr
        assert not review_dir(env).exists() and not (Path(env["HOME"]) / "gtm").exists() and keychain(env) == {}
    ok = gtm(env, "setup")  # once git knows the name, setup works with no cleanup by hand
    assert ok.returncode == 0, ok.stderr
    assert git_out(review_dir(env), "log", "--oneline") and git_out(review_dir(env) / "shared", "tag") == "v1.0.0"
    onboard = gtm(bare, "onboard", "acme", "--domain", "acme.test", "--no-interview", "--yes")
    assert onboard.returncode != 0 and "git doesn't know who you are" in onboard.stderr
    assert not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists()


def test_setup_names_a_half_made_folder_and_leaves_it(env: dict[str, str]) -> None:
    assert gtm(env, "setup").returncode == 0
    shared = review_dir(env) / "shared"
    subprocess.run(["rm", "-rf", str(shared)], check=True)
    shared.mkdir()
    (shared / "note.md").write_text("half made")
    git_out(shared, "init", "-q")  # what an older version left: a repo with no saved version
    proc = gtm(env, "setup")
    assert proc.returncode != 0 and "stopped halfway" in proc.stderr and "rm -rf" not in proc.stderr
    assert f'\n  mv "{shared}" "{shared}.unfinished"\n' in proc.stderr  # alone on its line, so it copies cleanly
    assert (shared / "note.md").read_text() == "half made" and not (shared / "VERSION").exists()
    shared.rename(f"{shared}.unfinished")
    assert gtm(env, "setup").returncode == 0 and git_out(shared, "tag") == "v1.0.0"
    assert Path(f"{shared}.unfinished", "note.md").read_text() == "half made"


def test_half_made_home_keeps_the_workspaces_inside_it(env: dict[str, str]) -> None:
    e = {k: v for k, v in env.items() if k != "GTM_CLIENTS_DIR"}  # default layout: workspaces live inside the home
    home = review_dir(env)
    workspace = home / "clients" / "gtm-client-acme"
    workspace.mkdir(parents=True)
    (workspace / "client.json").write_text("{}")
    git_out(home, "init", "-q")  # the old bug: the home was never committed (onboard's commit is best-effort)
    proc = gtm(e, "setup")
    assert proc.returncode != 0 and "rm -rf" not in proc.stderr and f'mv "{home}" "{home}.unfinished"' in proc.stderr
    assert "clients/ folder(s) hold files; they move with it" in proc.stderr
    assert (workspace / "client.json").read_text() == "{}" and not (home / "shared").exists() and keychain(env) == {}
    Path(f"{home}.unfinished").mkdir()
    taken = gtm(e, "setup")
    assert taken.returncode != 0 and ".unfinished already exists" in taken.stderr and (workspace / "client.json").exists()


def test_setup_stops_on_a_git_folder_it_cannot_read(env: dict[str, str]) -> None:
    home = review_dir(env)
    home.mkdir(parents=True)
    (home / ".git").write_text("gitdir: /nonexistent/elsewhere\n")  # unreadable, not "unfinished"
    proc = gtm(env, "setup")
    assert proc.returncode != 0 and "cannot read the git folder" in proc.stderr and "mv " not in proc.stderr
    assert sorted(p.name for p in home.iterdir()) == [".git"] and keychain(env) == {}


def test_onboard_interactive(env: dict[str, str], tmp_path: Path) -> None:
    # name, domains, other names, share lessons?, hidden key, run interview?
    proc = gtm(
        env,
        "onboard",
        "acme-health",
        stdin=f"Acme Health\nacmehealth.test, acme.test\n AcmeCare , Acme Pulse\nn\n{INST_KEY}\n\nn\n",
    )
    assert proc.returncode == 0, proc.stderr
    assert INST_KEY not in proc.stdout + proc.stderr
    assert keychain(env)["gtm-sending-acme-health"] == INST_KEY
    ws = tmp_path / "clients" / "gtm-client-acme-health"
    doc = json.loads((ws / "client.json").read_text())
    assert doc["display_name"] == "Acme Health" and doc["domains"] == ["acme.test", "acmehealth.test"]
    assert doc["aliases"] == ["Acme Pulse", "AcmeCare"]
    assert doc["connectors"]["sending"]["secret_ref"] == "keychain:gtm-sending-acme-health"
    assert doc["owners"] == ["@alex-operator"] and doc["status"] == "active"
    entry = registry_entry(env, "acme-health")
    assert entry["share_lessons"] is False and str(entry["client_ref"]).startswith("c-")
    assert entry["repo"] == "local/gtm-client-acme-health"
    assert git_out(review_dir(env), "log", "-1", "--format=%s") == "onboard: acme-health"
    assert git_out(ws, "log", "-1", "--format=%s") == "chore: set up GTM workspace"
    assert "gtm connect acme-health <mcp-url>" in proc.stderr and not (ws / ".mcp.json").exists()
    assert "next: gtm start acme-health" in proc.stderr and not (Path(env["HOME"]).parent / "claude-env.json").exists()

    started = gtm(env, "start", "acme-health")
    assert started.returncode == 0, started.stderr
    assert recorded(env)["key_fp"] == key_fp(INST_KEY) and recorded(env)["key_in_env"] is False
    assert gtm(env, "onboard", "acme-health", "--yes").returncode != 0  # workspace exists


def test_onboard_with_flags_interview_and_github(env: dict[str, str], tmp_path: Path) -> None:
    bindir = Path(env["PATH"].split(":")[0])
    _exe(bindir / "gh", f'echo "$@" > {str(tmp_path / "gh-args")!r}\n')
    proc = gtm(
        env,
        "onboard",
        "ledgerly",
        "--name",
        "Ledgerly",
        "--domain",
        "ledgerly.test",
        "--alias",
        "LDG",
        "--share-lessons",
        "--github",
        "ledgerly-hq",
        "--mcp-url",
        "https://mcp.sender.example/mcp",
        stdin=f"{INST_KEY}\ny\ny\n",
    )
    assert proc.returncode == 0, proc.stderr
    server = json.loads((tmp_path / "clients" / "gtm-client-ledgerly" / ".mcp.json").read_text())["mcpServers"]
    assert server == {
        "sending": {
            "type": "http",
            "url": "https://mcp.sender.example/mcp",
            "headersHelper": f"{CLI} mcp-headers Authorization Bearer",
        }
    }
    assert (tmp_path / "gh-args").read_text().split()[:4] == [
        "repo",
        "create",
        "ledgerly-hq/gtm-client-ledgerly",
        "--private",
    ]
    entry = registry_entry(env, "ledgerly")
    assert entry["share_lessons"] is True and entry["aliases"] == ["LDG"]
    assert entry["repo"] == "ledgerly-hq/gtm-client-ledgerly"
    assert recorded(env)["args"] == ["/gtm:new-client"] and recorded(env)["client"] == "ledgerly"


def test_onboard_without_key_and_failures(env: dict[str, str], tmp_path: Path) -> None:
    proc = gtm(env, "onboard", "carewell", "--yes", "--domain", "carewell.test")
    assert proc.returncode == 0, proc.stderr
    # What the copy at offboarding leaves out is said when they sign up, not when they leave.
    assert "not lead lists, spreadsheets, keys, exports or settings" in proc.stderr and "full copy" not in proc.stderr
    assert "gtm key carewell" in proc.stderr and "gtm-sending-carewell" not in keychain(env)
    assert "no keychain item" in gtm(env, "start", "carewell").stderr
    assert "already exists" in gtm(env, "onboard", "carewell", "--yes", "--domain", "carewell.test").stderr
    assert "domain is required" in gtm(env, "onboard", "theta", "--yes").stderr
    assert "invalid company id" in gtm(env, "onboard", "Bad_Id").stderr
    assert "unknown option" in gtm(env, "onboard", "x1", "--frob").stderr
    assert "usage" in gtm(env, "onboard").stderr
    assert "invalid GitHub organization" in gtm(env, "onboard", "x2", "--github", "a b").stderr
    # A bad secret_ref stops onboarding and leaves nothing behind.
    bad = gtm(env, "onboard", "zeta", "--yes", "--domain", "zeta.test", "--secret-ref", "plain-key-value")
    assert bad.returncode != 0 and "nothing was kept" in bad.stderr
    assert not (tmp_path / "clients" / "gtm-client-zeta").exists()
    # A key with unexpected characters is refused before anything is written.
    odd = gtm(env, "onboard", "eta", "--name", "Eta", "--domain", "eta.test", stdin='\nn\nkey"with;quote\n')
    assert odd.returncode != 0 and "unexpected characters" in odd.stderr


def test_onboard_with_external_secret_ref(env: dict[str, str]) -> None:
    proc = gtm(
        env,
        "onboard",
        "omega",
        "--yes",
        "--domain",
        "omega.test",
        "--secret-ref",
        "op://Work/omega-sending/credential",
    )
    assert proc.returncode == 0, proc.stderr
    assert gtm(env, "start", "omega").returncode == 0
    assert "change it there" in gtm(env, "key", "omega").stderr


def gtm_tty(
    env: dict[str, str], *args: str, pasted_ahead: str, answer: str, echo: bool = False, prompt: bytes = b"input hidden"
) -> tuple[int, str]:
    """Run gtm on a terminal. `pasted_ahead` is typed before gtm asks anything (a multi-line paste);
    `answer` is typed once `prompt` shows. Echo is off, so the output is only what gtm prints."""
    import pty
    import select
    import termios
    import time

    pid, fd = pty.fork()
    if pid == 0:  # child: becomes gtm
        os.execvpe("bash", ["bash", str(CLI), *args], env)
    if not echo:
        attrs = termios.tcgetattr(fd)  # echo off before typing anything (the pair shares one setting)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
    if pasted_ahead:
        os.write(fd, pasted_ahead.encode())
    out, sent, slow_hide, deadline = b"", False, False, time.monotonic() + 60
    while time.monotonic() < deadline:
        if not sent and prompt in out:
            # gtm prints the prompt, then `read -s` turns echo off (bash 3.2 can't do it the other way round).
            # A person types after that; wait for it, but fail if echo stays on long enough for a person to hit.
            # shortcut: 100 ms bound; tighten it if CI shows a clear margin, loosen only with a product fix.
            shown_at = time.monotonic()
            while echo and termios.tcgetattr(fd)[3] & termios.ECHO and time.monotonic() - shown_at < 0.1:
                time.sleep(0.002)
            if echo and termios.tcgetattr(fd)[3] & termios.ECHO:
                slow_hide = True
                break
            os.write(fd, answer.encode())
            sent = True
        ready, _, _ = select.select([fd], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:  # the terminal closes when gtm exits
                break
            if not chunk:
                break
            out += chunk
    done, status = os.waitpid(pid, os.WNOHANG)
    if done == 0:  # still waiting for input: fail the test instead of hanging it
        os.kill(pid, 9)
        _, status = os.waitpid(pid, 0)
    os.close(fd)
    assert not slow_hide, "the hidden prompt was shown while typing still echoed for over 100 ms"
    return os.waitstatus_to_exitcode(status), out.decode(errors="replace")


PASTED = "gtm connect acme /opt/next-command\n"


def test_key_question_ignores_lines_pasted_before_it(env: dict[str, str]) -> None:
    # What happened in the live run: the next pasted command was read as the key.
    code, out = gtm_tty(env, "onboard", "acme", "--yes", "--domain", "acme.test", "--no-interview",
                        pasted_ahead=PASTED, answer=f"{INST_KEY}\n")
    assert code == 0, out
    assert keychain(env)["gtm-sending-acme"] == INST_KEY and "ignored 1 pasted line: not used as the key, not run" in out
    assert "/opt/next-command" not in out and "unexpected characters" not in out  # never shown, never used
    code, out = gtm_tty(env, "key", "acme", pasted_ahead=PASTED + "second line\n", answer="replacement-key-2222\n")
    assert code == 0 and keychain(env)["gtm-sending-acme"] == "replacement-key-2222" and "ignored 2 pasted lines:" in out
    assert "second line" not in out and "/opt/next-command" not in keychain(env)["gtm-sending-acme"]
    assert "still checks for the old key: close it and run gtm start acme" in out  # a rotated key needs a restart


def test_key_question_clears_half_a_pasted_line(env: dict[str, str]) -> None:
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test", "--no-interview").returncode == 0
    code, out = gtm_tty(env, "key", "acme", pasted_ahead="gtm connect acme /opt/no-enter-yet", answer=f"{INST_KEY}\n")
    assert code == 0 and keychain(env)["gtm-sending-acme"] == INST_KEY, out  # not glued onto the key


BLOCK_TERMIOS = """import os, sys
class _NoTermios:  # termios is built into some Pythons, so a fake termios.py can't hide it; a finder can
    def find_spec(self, name, path=None, target=None):
        if name != "termios":
            return None
        count = os.environ["BLOCK_TERMIOS_COUNT"]
        calls = int(open(count).read()) if os.path.exists(count) else 0
        open(count, "w").write(str(calls + 1))
        if calls < int(os.environ["BLOCK_TERMIOS_AFTER"]) or calls >= int(os.environ.get("BLOCK_TERMIOS_UNTIL", "99")):
            return None
        raise ImportError("no terminal control here")
sys.meta_path.insert(0, _NoTermios())
"""


def _broken_drain(env: dict[str, str], tmp_path: Path, after: int = 0) -> dict[str, str]:
    """Every python3 gtm runs can't import termios, after the first `after` imports, so the drain fails."""
    site = tmp_path / "no-termios"
    site.mkdir(exist_ok=True)
    (site / "sitecustomize.py").write_text(BLOCK_TERMIOS)
    return {**env, "PYTHONPATH": str(site), "BLOCK_TERMIOS_COUNT": str(tmp_path / "termios-imports"),
            "BLOCK_TERMIOS_AFTER": str(after)}


def test_key_question_is_skipped_when_pasted_input_cannot_be_cleared(env: dict[str, str], tmp_path: Path) -> None:
    e = _broken_drain(env, tmp_path)
    code, out = gtm_tty(e, "onboard", "acme", "--yes", "--domain", "acme.test", "--no-interview",
                        pasted_ahead=PASTED, answer=f"{INST_KEY}\n")
    assert code == 0 and "key question was skipped and nothing was saved" in out and "input hidden" not in out
    assert "gtm-sending-acme" not in keychain(env) and "add the sending-tool key when you have it: gtm key acme" in out
    code, out = gtm_tty(e, "key", "acme", pasted_ahead="", answer=f"{INST_KEY}\n")
    assert code != 0 and "no key entered" in out and "gtm-sending-acme" not in keychain(env)


QUIET_ONBOARD = ("onboard", "acme", "--domain", "acme.test", "--alias", "Acme", "--share-lessons",
                 "--mcp-url", "https://mcp.acme.test/mcp", "--secret-ref", "env:ACME_KEY", "--no-interview")


def test_plain_questions_ignore_lines_pasted_before_them(env: dict[str, str]) -> None:
    # Only the company-name question is left; a pasted command must not become the name.
    code, out = gtm_tty(env, *QUIET_ONBOARD, pasted_ahead=PASTED, answer="Acme Corp\n", prompt=b"Company name")
    assert code == 0, out
    doc = json.loads(Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme", "client.json").read_text())
    assert doc["display_name"] == "Acme Corp" and "ignored 1 pasted line: not used as an answer, not run" in out
    assert "/opt/next-command" not in json.dumps(doc) and "/opt/next-command" not in json.dumps(registry_entry(env, "acme"))


def test_plain_question_stops_when_pasted_input_cannot_be_cleared(env: dict[str, str], tmp_path: Path) -> None:
    code, out = gtm_tty(_broken_drain(env, tmp_path), *QUIET_ONBOARD, pasted_ahead=PASTED, answer="Acme Corp\n",
                        prompt=b"Company name")
    assert code != 0 and "this question was not asked" in out and "Company name" not in out
    assert not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists() and "gtm-sending-acme" not in keychain(env)
    reg = review_dir(env) / "registry" / "clients.json"
    assert not reg.exists() or "acme" not in reg.read_text()


def test_yes_no_question_stops_when_pasted_input_cannot_be_cleared(env: dict[str, str], tmp_path: Path) -> None:
    # The share-lessons yes/no is the first question asked. It must stop gtm, not read as "no" and carry on.
    args = ("onboard", "acme", "--name", "Acme", "--domain", "acme.test", "--alias", "Acme",
            "--mcp-url", "https://mcp.acme.test/mcp", "--secret-ref", "env:ACME_KEY", "--no-interview")
    code, out = gtm_tty(_broken_drain(env, tmp_path), *args, pasted_ahead=PASTED, answer="y\n", prompt=b"[y/N]")
    assert code != 0 and "this question was not asked; nothing was saved; run the command again on its own" in out
    assert "onboarded" not in out and not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists()
    reg = review_dir(env) / "registry" / "clients.json"
    assert not reg.exists() or "acme" not in reg.read_text()


def test_question_after_the_key_says_the_key_was_kept(env: dict[str, str], tmp_path: Path) -> None:
    # The key question clears pasted input and saves the key; the next question then can't. Say what was kept.
    e = _broken_drain(env, tmp_path, after=1)
    args = ("onboard", "acme", "--name", "Acme", "--domain", "acme.test", "--alias", "Acme", "--share-lessons",
            "--no-interview")
    code, out = gtm_tty(e, *args, pasted_ahead="", answer=f"{INST_KEY}\n")
    assert code != 0 and "this question was not asked; your sending-tool key was already saved" in out
    assert "nothing was saved" not in out and keychain(env)["gtm-sending-acme"] == INST_KEY
    assert not Path(env["GTM_CLIENTS_DIR"], "gtm-client-acme").exists()


def test_key_question_with_nothing_pasted_says_nothing_extra(env: dict[str, str]) -> None:
    code, out = gtm_tty(env, "onboard", "acme", "--yes", "--domain", "acme.test", "--no-interview",
                        pasted_ahead="", answer=f"{INST_KEY}\n", echo=True)  # a normal terminal: the key stays hidden
    assert code == 0 and keychain(env)["gtm-sending-acme"] == INST_KEY and "ignored" not in out and INST_KEY not in out
    code, out = gtm_tty(env, "key", "acme", pasted_ahead="", answer="\n")  # Enter alone: nothing saved
    assert code != 0 and "no key entered" in out and keychain(env)["gtm-sending-acme"] == INST_KEY and "ignored" not in out


def test_key_add_replace_remove(env: dict[str, str]) -> None:
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test").returncode == 0
    assert gtm(env, "key", "acme", stdin=f"{INST_KEY}\n").returncode == 0
    assert keychain(env)["gtm-sending-acme"] == INST_KEY
    assert gtm(env, "key", "acme", stdin="replacement-key-2222\n").returncode == 0
    assert keychain(env)["gtm-sending-acme"] == "replacement-key-2222"
    assert "no key entered" in gtm(env, "key", "acme", stdin="\n").stderr
    assert "deleted gtm-sending-acme" in gtm(env, "key", "acme", "--remove").stderr
    assert "no keychain item" in gtm(env, "key", "acme", "--remove").stderr
    assert "no workspace" in gtm(env, "key", "ghost").stderr
    assert "usage" in gtm(env, "key").stderr and "unknown option" in gtm(env, "key", "acme", "--x").stderr


def test_sync(env: dict[str, str], tmp_path: Path) -> None:
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test").returncode == 0
    shared = review_dir(env) / "shared"
    (shared / "VERSION").write_text("1.1.0\n")
    reindex(shared)
    subprocess.run(["git", "commit", "-q", "--no-verify", "-am", "bump"], cwd=shared, env=env, check=True)
    subprocess.run(["git", "tag", "v1.1.0"], cwd=shared, env=env, check=True)
    proc = gtm(env, "sync", "acme")
    assert proc.returncode == 0 and "now v1.1.0" in proc.stderr
    ws = tmp_path / "clients" / "gtm-client-acme"
    assert (ws / "SHARED_VERSION").read_text().strip() == "1.1.0"
    assert gtm(env, "sync", cwd=ws).returncode == 0
    assert "usage" in gtm(env, "sync", cwd=tmp_path).stderr
    # Rollback: pin the earlier release.
    pinned = gtm(env, "sync", "acme", "--version", "v1.0.0")
    assert pinned.returncode == 0 and "now v1.0.0" in pinned.stderr
    assert (ws / "SHARED_VERSION").read_text().strip() == "1.0.0"
    assert "usage" in gtm(env, "sync", "acme", "--bogus").stderr


HAND_MADE = "gtm-sending-key@donta"  # what Keychain Access or `security add-generic-password -s` saves: the Mac user's account


def _hand_made_setup(env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    store = Path(env["FAKE_KEYCHAIN"])
    store.mkdir(parents=True, exist_ok=True)
    (store / HAND_MADE).write_text(SECRET)
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test", "--no-interview",
               "--secret-ref", "keychain:gtm-sending-key").returncode == 0
    return {**env, "FAKE_SECURITY_LOG": str(tmp_path / "security-calls")}


def test_key_saved_by_hand_is_named_but_never_used(env: dict[str, str], tmp_path: Path) -> None:
    # Found by the first live trial run: the key was saved under the Mac user's name, and gtm said only "no keychain item".
    e = _hand_made_setup(env, tmp_path)
    proc = gtm(e, "start", "acme")
    assert proc.returncode != 0 and "saved by you, not by gtm" in proc.stderr and "gtm key <company-id>" in proc.stderr
    assert SECRET not in proc.stdout + proc.stderr and not Path(env["HOME"]).parent.joinpath("claude-env.json").exists()
    calls = Path(e["FAKE_SECURITY_LOG"]).read_text().splitlines()
    assert all("-w" not in c.split() for c in calls if "-a gtm" not in c)  # the hand-made item is never read
    assert set(keychain(env)) - {"gtm-ref-salt"} == {HAND_MADE}  # nothing copied, renamed or deleted


def test_hand_made_key_is_not_mistaken_when_the_keychain_refuses(env: dict[str, str], tmp_path: Path) -> None:
    e = _hand_made_setup(env, tmp_path)
    assert gtm(e, "key", "acme", stdin=f"{INST_KEY}\n").returncode == 0  # gtm's own item exists too
    proc = gtm({**e, "FAKE_SECURITY_FAIL": "51"}, "start", "acme")  # the user clicked Deny on gtm's own item
    assert proc.returncode != 0 and "no keychain item 'gtm-sending-key'" in proc.stderr
    assert "saved by you" not in proc.stderr


def test_key_remove_names_a_key_saved_by_hand_and_leaves_it(env: dict[str, str], tmp_path: Path) -> None:
    e = _hand_made_setup(env, tmp_path)
    proc = gtm(e, "key", "acme", "--remove")
    assert proc.returncode == 0 and "saved by you, not by gtm, so gtm left it" in proc.stderr
    assert "no keychain item" not in proc.stderr and keychain(env)[HAND_MADE] == SECRET
    assert gtm(e, "key", "acme", stdin=f"{INST_KEY}\n").returncode == 0  # the gtm way: its own item, same name
    assert gtm(e, "start", "acme").returncode == 0 and keychain(env)["gtm-sending-key"] == INST_KEY
    assert "deleted gtm-sending-key" in gtm(e, "key", "acme", "--remove").stderr and keychain(env)[HAND_MADE] == SECRET


def test_offboard_deletes_a_key_copy_saved_by_hand(env: dict[str, str], tmp_path: Path) -> None:
    # Offboarding is final: no key stays, whoever saved it.
    e = _hand_made_setup(env, tmp_path)
    proc = gtm(e, "offboard", "acme", "--yes")
    assert proc.returncode == 0, proc.stderr
    assert "deleted from your keychain" in proc.stdout and "NOT COMPLETE" not in proc.stdout
    assert set(keychain(env)) - {"gtm-ref-salt"} == set()
    calls = Path(e["FAKE_SECURITY_LOG"]).read_text().splitlines()
    assert all("-w" not in c.split() for c in calls if "-a gtm" not in c)  # deleted, never read


def test_offboard_is_not_complete_while_a_hand_saved_copy_stays(env: dict[str, str], tmp_path: Path) -> None:
    e = _hand_made_setup(env, tmp_path)
    proc = gtm({**e, "FAKE_SECURITY_DELETE_FAIL": "51"}, "offboard", "acme", "--yes")  # the user clicked Deny
    assert proc.returncode != 0 and "offboarding is NOT complete" in proc.stderr
    assert "NOT COMPLETE: 1 step is left" in proc.stdout and "Keychain Access" in proc.stdout
    assert "`gtm-sending-key`" in proc.stdout and keychain(env)[HAND_MADE] == SECRET
    # A keychain that says it deleted but didn't is caught too.
    stuck = gtm({**e, "FAKE_SECURITY_DELETE_NOOP": "1"}, "offboard", "acme", "--yes")
    assert stuck.returncode != 0 and "NOT COMPLETE" in stuck.stdout
    # Once the copy is gone, a rerun writes a complete receipt.
    (Path(env["FAKE_KEYCHAIN"]) / HAND_MADE).unlink()
    done = gtm(e, "offboard", "acme", "--yes")
    assert done.returncode == 0 and "NOT COMPLETE" not in done.stdout


def test_offboard_end_to_end(env: dict[str, str], tmp_path: Path) -> None:
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test", stdin=f"{INST_KEY}\n").returncode == 0
    ws = tmp_path / "clients" / "gtm-client-acme"
    aborted = gtm(env, "offboard", "acme", stdin="nope\n")
    assert aborted.returncode != 0 and "nothing was changed" in aborted.stderr and ws.exists()
    assert "withdraw every lesson" in aborted.stderr and "no upstream" in aborted.stderr
    removed = gtm(env, "offboard", "acme", "--keep-lessons", "--yes")
    assert removed.returncode != 0 and "--keep-lessons was removed" in removed.stderr and ws.exists()
    assert "including any copy you saved by hand" in aborted.stderr and "unaccepted weekly review" in aborted.stderr

    live = gtm({**env, "GTM_TEST_PROCESSES": json.dumps([[77, str(ws)]])}, "offboard", "acme", "--yes")
    assert live.returncode != 0 and "still running inside" in live.stderr and "process 77" in live.stderr
    assert ws.exists() and "gtm-sending-acme" in keychain(env)  # stopped before deleting anything

    (Path(env["HOME"]) / "Downloads").mkdir(parents=True, exist_ok=True)
    # A breakdown path inside gtm's folders stops offboarding before the key or anything else is deleted.
    inside = gtm(env, "offboard", "acme", "--yes", "--breakdown", str(ws / "x.md"))
    assert inside.returncode != 0 and "nothing was deleted" in inside.stderr
    assert ws.exists() and "gtm-sending-acme" in keychain(env) and not (ws / "x.md").exists()
    # So does a damaged shared-brain file (stress trial S5), named in a plain message.
    damaged = Path(env["GTM_REVIEW_DIR"]) / "shared" / "lessons" / "half.md"
    damaged.write_text("---\nid: les-half\nevidence:\n  - client_ref: c-1")
    bad = gtm(env, "offboard", "acme", "--yes")
    assert bad.returncode != 0 and "lessons/half.md: it has no complete frontmatter block" in bad.stderr
    assert "Traceback" not in bad.stderr
    assert ws.exists() and "gtm-sending-acme" in keychain(env)
    damaged.unlink()
    proc = gtm(env, "offboard", "acme", stdin="acme\n")
    assert proc.returncode == 0, proc.stderr
    # The company's data breakdown goes to Downloads by default, named in the plan and at the end.
    made = sorted((Path(env["HOME"]) / "Downloads").glob("acme-data-breakdown-*.md"))
    assert len(made) == 1 and "Offboarding is complete." in made[0].read_text()
    assert f"first write a breakdown of the company's data: {made[0]} (gtm keeps no other copy" in proc.stderr
    assert f"breakdown is at {made[0]}" in proc.stdout
    assert "Not touched by this command" in proc.stdout and "revoke the sending-tool key" in proc.stdout
    assert "# Offboarding receipt: Acme" in proc.stdout and "deleted from your keychain" in proc.stdout
    assert "none of the company's names or domains appear" in proc.stdout
    assert not ws.exists() and "gtm-sending-acme" not in keychain(env)
    assert registry_entry(env, "acme")["status"] == "inactive"
    assert (review_dir(env) / "offboarding").glob("*-acme.md")
    again = gtm(env, "offboard", "acme", "--yes")
    assert again.returncode == 0 and "already offboarded" in again.stderr
    assert "no keychain item" not in again.stdout
    # A rerun never overwrites the first breakdown: it writes a numbered one.
    assert len(list((Path(env["HOME"]) / "Downloads").glob("acme-data-breakdown-*.md"))) == 2
    assert gtm(env, "offboard", "acme", "--yes", "--breakdown").returncode != 0
    picked = tmp_path / "picked.md"
    assert gtm(env, "offboard", "acme", "--yes", "--breakdown", str(picked)).returncode == 0 and picked.is_file()
    # A new company with the same id can be onboarded again later.
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test").returncode == 0


def test_offboard_failures(env: dict[str, str], tmp_path: Path) -> None:
    assert "no registry" in gtm(env, "offboard", "acme").stderr
    assert gtm(env, "setup").returncode == 0
    assert "not in" in gtm(env, "offboard", "ghost", "--yes").stderr
    assert "invalid company id" in gtm(env, "offboard", "Bad_Id").stderr
    assert "usage" in gtm(env, "offboard").stderr and "unknown option" in gtm(env, "offboard", "a", "--x").stderr
    assert (
        gtm(env, "onboard", "omega", "--yes", "--domain", "omega.test", "--secret-ref", "env:OMEGA_KEY").returncode == 0
    )
    proc = gtm(env, "offboard", "omega", "--yes")
    # gtm can't delete or check a key kept outside it, so the offboarding stays open until the operator says so.
    assert proc.returncode != 0 and "env:OMEGA_KEY" in proc.stderr and "NOT COMPLETE" in proc.stdout
    assert "gtm offboard omega --key-deleted" in proc.stdout and "offboarding is NOT complete" in proc.stderr
    done = gtm(env, "offboard", "omega", "--yes", "--key-deleted")
    assert done.returncode == 0 and "NOT COMPLETE" not in done.stdout and "you confirmed it" in done.stdout
    # The confirmation is recorded: a later rerun stays complete without repeating it.
    later = gtm(env, "offboard", "omega", "--yes")
    assert later.returncode == 0 and "NOT COMPLETE" not in later.stdout


def test_connect(env: dict[str, str], tmp_path: Path) -> None:
    assert gtm(env, "onboard", "acme", "--yes", "--domain", "acme.test", stdin=f"{INST_KEY}\n").returncode == 0
    ws = tmp_path / "clients" / "gtm-client-acme"
    proc = gtm(env, "connect", "acme", "https://mcp.sender.example/v1/mcp", "--header", "X-Api-Key", "--scheme", "none")
    assert proc.returncode == 0, proc.stderr
    assert "X-Api-Key: <key>" in proc.stderr and INST_KEY not in proc.stdout + proc.stderr
    server = json.loads((ws / ".mcp.json").read_text())["mcpServers"]["sending"]
    assert server["headersHelper"] == f"{CLI} mcp-headers X-Api-Key none" and "headers" not in server
    assert git_out(ws, "log", "-1", "--format=%s") == "chore: connect the sending tool"
    assert gtm(env, "connect", "acme", "https://mcp.sender.example/v1/mcp").returncode == 0
    assert json.loads((ws / ".mcp.json").read_text())["mcpServers"]["sending"]["headersHelper"].endswith(
        " mcp-headers Authorization Bearer"
    )
    tools = gtm(env, "connect", "acme", "--read-tool", "list_campaigns", "--metrics-tool", "campaign_metrics")
    assert tools.returncode == 0, tools.stderr
    assert "read tools (run without asking): list_campaigns, campaign_metrics" in tools.stderr
    sending = json.loads((ws / "client.json").read_text())["connectors"]["sending"]
    assert sending["metrics_tools"] == ["campaign_metrics"]
    assert gtm(env, "connect", "acme").returncode != 0  # nothing to do
    bridge = tmp_path / "sending-bridge"
    bridge.write_text("#!/bin/sh\n")
    bridge.chmod(0o755)
    local = gtm(env, "connect", "acme", str(bridge))
    assert local.returncode == 0, local.stderr
    assert "never in the session's" in local.stderr and INST_KEY not in local.stdout + local.stderr
    assert json.loads((ws / ".mcp.json").read_text())["mcpServers"]["sending"]["args"] == ["sending-server", str(bridge)]
    assert gtm(env, "connect", "acme", str(bridge), "--header", "X-Api-Key").returncode != 0
    assert gtm(env, "connect", "acme", "--read-tool", "get_api_key").returncode != 0
    for bad in (
        ("connect", "acme", "http://mcp.sender.example/mcp"),
        ("connect", "acme", "https://mcp.sender.example/mcp?key=x"),
        ("connect", "acme", "https://user:pw@mcp.sender.example/mcp"),
        ("connect", "acme", "https://mcp.sender.example/mcp", "--header", "Bad Header"),
        ("connect", "acme", "https://mcp.sender.example/mcp", "--scheme", "two words"),
    ):
        assert gtm(env, *bad).returncode != 0, bad
    for usage in (("connect",), ("connect", "acme"), ("connect", "acme", "u", "extra"), ("connect", "acme", "--x")):
        assert gtm(env, *usage).returncode != 0
    assert "no workspace" in gtm(env, "connect", "nobody", "https://mcp.sender.example/mcp").stderr


# --------------------------------------------------------------------------- audit H4: the key stays out of the session
def helper_env(env: dict[str, str], **extra: str) -> dict[str, str]:
    """What Claude Code gives a project's headersHelper: the session's variables less those named like a credential."""
    return {**env, "GTM_CLIENT": "northwind-pay", "CLAUDE_CODE_MCP_SERVER_NAME": "sending", **extra}


def test_mcp_headers_gives_claude_code_the_header(env: dict[str, str], workspace: Path) -> None:
    out = gtm(helper_env(env), "mcp-headers", "Authorization", "Bearer", cwd=workspace)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"Authorization": f"Bearer {SECRET}"}
    alone = gtm(helper_env(env), "mcp-headers", "X-Api-Key", "none", cwd=workspace)
    assert json.loads(alone.stdout) == {"X-Api-Key": SECRET}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"GTM_SENDING_KEY_FP": key_fp(SECRET)}, "never from a session"),  # run by a command in the session
        ({"CLAUDE_CODE_MCP_SERVER_NAME": "other"}, "never from a session"),
        ({"GTM_CLIENT": "ledgerly"}, "but the session is 'ledgerly'"),
        ({"GTM_CLIENT": ""}, "not started with gtm start"),
    ],
)
def test_mcp_headers_refuses_outside_claude_codes_connect(
    env: dict[str, str], workspace: Path, change: dict[str, str], message: str
) -> None:
    out = gtm(helper_env(env, **change), "mcp-headers", "Authorization", "Bearer", cwd=workspace)
    assert out.returncode != 0 and message in out.stderr
    assert SECRET not in out.stdout + out.stderr


def test_mcp_headers_refuses_bad_calls(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    usage = gtm(helper_env(env), "mcp-headers", "Authorization", cwd=workspace)
    assert usage.returncode != 0 and "usage: gtm mcp-headers" in usage.stderr
    elsewhere = gtm(helper_env(env), "mcp-headers", "Authorization", "Bearer", cwd=tmp_path)
    assert elsewhere.returncode != 0 and "no client.json" in elsewhere.stderr
    data = json.loads((workspace / "client.json").read_text())
    data["connectors"]["sending"]["secret_ref"] = "env:NW_SENDING_KEY"
    (workspace / "client.json").write_text(json.dumps(data))
    env_ref = gtm(helper_env(env, NW_SENDING_KEY=SECRET), "mcp-headers", "Authorization", "Bearer", cwd=workspace)
    assert env_ref.returncode != 0 and "keeps the key in your shell" in env_ref.stderr
    assert SECRET not in env_ref.stdout + env_ref.stderr
    data["connectors"]["sending"]["secret_ref"] = "keychain:gtm-sending-missing"
    (workspace / "client.json").write_text(json.dumps(data))
    missing = gtm(helper_env(env), "mcp-headers", "Authorization", "Bearer", cwd=workspace)
    assert missing.returncode != 0 and "could not resolve the sending-tool key" in missing.stderr


def test_sending_server_gives_the_key_only_to_the_program(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    server = tmp_path / "tools" / "bridge"
    server.parent.mkdir()
    _exe(server, f'[[ "$GTM_SENDING_KEY" == {SECRET!r} ]] && echo "key ok $#"\n')
    run = {**env, "GTM_CLIENT": "northwind-pay", "GTM_SENDING_KEY_FP": key_fp(SECRET)}  # as Claude Code spawns it

    def names(program: Path) -> None:
        launcher = {"type": "stdio", "command": "gtm", "args": ["sending-server", str(program)]}
        (workspace / ".mcp.json").write_text(json.dumps({"mcpServers": {"sending": launcher}}))

    # Refused: a program .mcp.json doesn't name, one inside the workspace, and a missing or broken .mcp.json.
    inside = workspace / "bridge"
    _exe(inside, 'echo "$GTM_SENDING_KEY"\n')
    names(server)
    for program in (inside, Path(env["HOME"]) / ".." / "other"):
        if not program.exists():
            _exe(program, 'echo "$GTM_SENDING_KEY"\n')
        refused = gtm(run, "sending-server", str(program), cwd=workspace)
        assert refused.returncode != 0 and "only the local sending tool that .mcp.json names" in refused.stderr
        assert SECRET not in refused.stdout + refused.stderr
    names(inside)
    refused = gtm(run, "sending-server", str(inside), cwd=workspace)
    assert refused.returncode != 0 and SECRET not in refused.stdout + refused.stderr
    for text in ("not json", "{}"):
        (workspace / ".mcp.json").write_text(text)
        broken = gtm(run, "sending-server", str(server), cwd=workspace)
        assert broken.returncode != 0 and "only the local sending tool that .mcp.json names" in broken.stderr
    names(server)
    out = gtm(run, "sending-server", str(server), cwd=workspace)
    assert out.returncode == 0 and out.stdout.strip() == "key ok 0", out.stderr  # no arguments carry it
    for args in (("tools/bridge",), (str(server), "extra"), (str(tmp_path / "missing"),)):
        bad = gtm(run, "sending-server", *args, cwd=workspace)
        assert bad.returncode != 0 and "usage: gtm sending-server" in bad.stderr
    wrong = gtm({**run, "GTM_CLIENT": "ledgerly"}, "sending-server", str(server), cwd=workspace)
    assert wrong.returncode != 0 and SECRET not in wrong.stdout + wrong.stderr
    (workspace / "client.json").write_text(
        (workspace / "client.json").read_text().replace("op://GTM/northwind-pay-sending/credential", "keychain:gone")
    )
    gone = gtm(run, "sending-server", str(server), cwd=workspace)
    assert gone.returncode != 0 and "could not resolve the sending-tool key" in gone.stderr


def test_start_upgrades_an_old_sending_server(env: dict[str, str], workspace: Path) -> None:
    old = {"type": "http", "url": "https://mcp.sender.example/mcp", "headers": {"Authorization": "Bearer ${GTM_SENDING_KEY}"}}
    (workspace / ".mcp.json").write_text(json.dumps({"mcpServers": {"sending": old}}))
    assert gtm(env, "start", "northwind-pay").returncode == 0
    server = json.loads((workspace / ".mcp.json").read_text())["mcpServers"]["sending"]
    assert server == {"type": "http", "url": old["url"], "headersHelper": f"{CLI} mcp-headers Authorization Bearer"}
    stuck = {"type": "http", "url": "https://mcp.sender.example/${GTM_SENDING_KEY}"}
    (workspace / ".mcp.json").write_text(json.dumps({"mcpServers": {"sending": stuck}}))
    started = gtm(env, "start", "northwind-pay")  # it can't be rewritten: warn, and start without the tool
    assert started.returncode == 0 and "gtm connect northwind-pay <address or program>" in started.stderr
    assert json.loads((workspace / ".mcp.json").read_text())["mcpServers"]["sending"] == stuck


def _audit_line(workspace: Path) -> None:
    from gtm.safety import audit_log

    rec = {"seq": 1, "ts": "2026-12-18T10:00:00Z", "tool": "Read", "tool_use_id": "t1", "call_ref": None, "decision": "ask",
           "rule_id": "G10", "permission_mode": "default", "operator": "@alex-operator",
           "prev": audit_log.CHAIN_START}  # fmt: skip
    (workspace / "audit" / "w-0000abcd").mkdir(parents=True, exist_ok=True)
    (workspace / "audit" / "w-0000abcd" / "2026-12.jsonl").write_text(json.dumps(rec, separators=(",", ":")) + "\n")


def test_start_commits_the_company_audit_log(env: dict[str, str], workspace: Path) -> None:
    if not (workspace / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", "main", str(workspace)], check=True)
    _audit_line(workspace)
    lock = workspace / ".git" / "index.lock"
    lock.write_text("")  # git can't commit while another git holds the index
    stuck = gtm(env, "start", "northwind-pay")
    assert stuck.returncode == 0 and "the company audit log was not committed" in stuck.stderr
    assert "commit it yourself" in stuck.stderr
    lock.unlink()
    assert gtm(env, "start", "northwind-pay").returncode == 0
    log = subprocess.run(["git", "-C", str(workspace), "log", "-1", "--name-only", "--format=%s"],
                         capture_output=True, text=True, check=True).stdout.split()  # fmt: skip
    assert log[-1] == "audit/w-0000abcd/2026-12.jsonl" and "audit" in log[:-1]


def test_gtm_audit_checks_the_chain(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    _audit_line(workspace)
    by_id = gtm(env, "audit", "northwind-pay")
    assert by_id.returncode == 0 and "1 calls asked for a yes: 0 ran after the operator was shown" in by_id.stdout
    assert gtm(env, "audit", cwd=workspace).returncode == 0
    (workspace / "audit" / "w-0000abcd" / "2026-12.jsonl").write_text("changed\n")
    broken = gtm(env, "audit", cwd=workspace)
    assert broken.returncode == 1 and "not a JSON line" in broken.stderr
    checked = gtm(env, "validate", str(workspace))  # gtm validate runs the same check
    assert checked.returncode != 0 and "not a JSON line" in checked.stderr
    for bad in (["--accept"], ["--accept", "x", "y"], ["--json"], ["--accept", ""]):  # refused plainly, nothing written
        refused = gtm(env, "audit", "northwind-pay", *bad)
        assert refused.returncode != 0 and "Traceback" not in refused.stderr
    assert not (workspace / "audit" / "accepted.json").exists()
    accepted = gtm(env, "audit", "--accept", "cut off by a crash, checked with the company", cwd=workspace)
    assert accepted.returncode == 0 and "accepted 1 problem(s)" in accepted.stdout, accepted.stdout + accepted.stderr
    after = gtm(env, "audit", "northwind-pay")
    assert after.returncode == 0 and "accepted earlier: cut off by a crash" in after.stderr
    usage = gtm(env, "audit", cwd=tmp_path)
    assert usage.returncode != 0 and "usage: gtm audit <company-id>" in usage.stderr
    assert gtm(env, "audit", "Bad Id").returncode != 0


def test_gtm_report_writes_the_ledger(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    page = gtm(env, "report", "northwind-pay")
    assert page.returncode == 0 and page.stdout.startswith("<!DOCTYPE html>") and "No tests yet." in page.stdout
    table = gtm(env, "report", "--csv", cwd=workspace)
    assert table.returncode == 0 and table.stdout.startswith("Test,What it tried,Status")
    for folder in (REPO, workspace.parent, workspace):  # the engine, and any company's workspace
        inside = gtm(env, "report", "northwind-pay", "--out", str(folder / "tests.html"))
        assert inside.returncode == 1 and "a gtm folder that must not hold" in inside.stderr, inside.stderr
        assert not (folder / "tests.html").exists()
    demo = gtm(env, "report", "northwind-pay", "--simulated", "--out", str(tmp_path / "demo.html"))
    assert demo.returncode == 0 and "SIMULATED DATA" in (tmp_path / "demo.html").read_text()
    usage = gtm(env, "report", cwd=tmp_path)
    assert usage.returncode != 0 and "usage: gtm report <company-id>" in usage.stderr
    assert gtm(env, "report", "Bad Id").returncode != 0


def test_gtm_sales_playbook(env: dict[str, str], workspace: Path, tmp_path: Path) -> None:
    early = gtm(env, "sales-playbook", "northwind-pay")  # no list of companies to check names against: refused
    assert early.returncode == 1 and "can't read the list of companies" in early.stderr
    registry = Path(env["HOME"]) / "gtm" / "gtm-review" / "registry" / "clients.json"
    registry.parent.mkdir(parents=True)
    entry = {"id": "northwind-pay", "display_name": "Northwind Pay", "domains": ["northwindpay.test"],
             "repo": "acme-org/gtm-client-northwind-pay", "owners": ["@alex-operator"], "status": "active"}
    registry.write_text(json.dumps({"schema_version": 1, "clients": [entry]}))
    page = gtm(env, "sales-playbook", "northwind-pay")
    assert page.returncode == 0 and "No test has finished yet" in page.stdout, page.stderr
    out = tmp_path / "playbook.html"
    demo = gtm(env, "sales-playbook", "--simulated", "--out", str(out), cwd=workspace)
    assert demo.returncode == 0 and "SIMULATED DATA" in out.read_text(), demo.stderr
    inside = gtm(env, "sales-playbook", "northwind-pay", "--out", str(workspace / "p.html"))
    assert inside.returncode == 1 and "a gtm folder" in inside.stderr
    (workspace / "context" / "icp.md").write_text("Ask pat@buyerco.com\n")
    refused = gtm(env, "sales-playbook", "northwind-pay")
    assert refused.returncode == 1 and "no playbook was made" in refused.stderr and "Traceback" not in refused.stderr
    assert "pat@buyerco.com" not in refused.stderr and refused.stdout == ""
    usage = gtm(env, "sales-playbook", cwd=tmp_path)
    assert usage.returncode != 0 and "usage: gtm sales-playbook <company-id>" in usage.stderr
    assert gtm(env, "sales-playbook", "Bad Id").returncode != 0
    for flag in ("--help", "-h"):
        shown = gtm(env, "sales-playbook", flag, cwd=tmp_path)
        assert shown.returncode == 0 and "--out" in shown.stdout and "registry" not in shown.stdout
    shutil.copytree(workspace, workspace.parent / "gtm-client-ledgerly")  # one company's files under another's name
    wrong = gtm(env, "sales-playbook", "ledgerly")
    assert wrong.returncode == 1 and "holds the company 'northwind-pay'" in wrong.stderr and wrong.stdout == ""


@pytest.mark.parametrize(("version", "warns"), [("2.1.331 (Claude Code)", True), ("2.1.332", False), ("3.0.0", False),
                                                ("unknown", False)])  # fmt: skip
def test_start_warns_when_claude_code_is_too_old_for_the_key_helper(
    env: dict[str, str], workspace: Path, version: str, warns: bool
) -> None:
    out = gtm({**env, "FAKE_CLAUDE_VERSION": version}, "start", "northwind-pay")
    assert out.returncode == 0, out.stderr
    assert ("Claude Code 2.1.332 or later" in out.stderr) is warns
