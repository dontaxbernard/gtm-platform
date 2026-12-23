"""Create the platform's repositories from `templates/` (spec §1, §2.1 to §2.3; personal topology D16).

- `shared`: the operator's shared brain (seed config, taxonomy, banned tactics, frameworks).
- `review`: the operator's personal home (company registry, offboarding receipts). Its `shared/`
  and `clients/` folders are local working copies and are git-ignored.
- `client`: one company's workspace. `shared/` is a git-ignored local clone of the shared brain,
  pinned to the release recorded in `SHARED_VERSION`, so nothing of the operator's brain is ever
  committed to the company's repo and nothing of the company's stays behind on offboarding.
- `register`: add a company to the registry with its `client_ref`.
- `sync`: refresh a workspace's `shared/` copy to the brain's latest (or a given) release.

Everything is local: no network, no GitHub calls. `--git` initializes repositories and makes the
first commit (and the `v1.0.0` tag for a new brain).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from gtm.brain import index as gindex
from gtm.core.config import DEFAULT_LIMITS
from gtm.core.schema import validate as schema_validate
from gtm.core.util import TEMP_GLOB, write_text
from gtm.safety import anonymize, audit_log
from gtm.safety.validation import validate_repo
from gtm.sending import connector as sending_connector
from gtm.setup import registry

REPO = Path(__file__).resolve().parents[2]
TEMPLATES = REPO / "templates"
ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*\Z")
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)\Z")
SHARED_VERSION_FILE = "SHARED_VERSION"


class BootstrapError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# git helpers (local only)
# --------------------------------------------------------------------------- #


def git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise BootstrapError(f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def is_repo(path: Path) -> bool:
    return (path / ".git").exists()


def semver(tag: str) -> tuple[int, int, int] | None:
    m = SEMVER_RE.match(tag.strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def latest_tag(path: Path) -> str | None:
    if not is_repo(path):
        return None
    tags = [t for t in git(path, "tag", "--list", "v*").splitlines() if semver(t)]
    return max(tags, key=lambda t: semver(t) or (0, 0, 0)) if tags else None


# A temporary file a hard kill left behind (gtm.core.util.write_text) is never committed, even in a repo whose
# .gitignore predates the rule.
NO_TEMP = ("--", ".", f":(exclude,glob)**/{TEMP_GLOB}")


def init_repo(path: Path, message: str, *, hooks: bool = True) -> None:
    """git init, first commit (hooks skipped: bootstrap validated the content), hooksPath set."""
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A", *NO_TEMP)
    git(path, "commit", "-q", "--no-verify", "-m", message)
    if hooks and (path / ".githooks").is_dir():
        git(path, "config", "core.hooksPath", ".githooks")


def commit_file(path: Path, name: str, message: str) -> bool:
    """Commit one file only, leaving the operator's other changes as they were. False if it didn't change."""
    git(path, "add", "--", name)
    if not git(path, "diff", "--cached", "--name-only", "--", name):
        return False
    git(path, "commit", "-q", "--no-verify", "-m", message, "--", name)
    return True


def commit_audit(workspace: Path) -> bool:
    """Commit the company's audit log lines written since the last commit (run by gtm start and gtm offboard).
    False if none. The message names each chain's length and last hash, so once pushed it pins the log's end:
    lines cut from the end later no longer match it. A log that fails its check is committed all the same, with
    the count in the message, so the break stays on record. The commit skips the repository's own pre-commit
    check (commit_file): it holds only audit/, which the guard keeps the assistant from writing."""
    if not (workspace / audit_log.COMPANY_AUDIT_DIR).is_dir() or not is_repo(workspace):
        return False
    report = audit_log.verify(workspace)
    message = "chore: company audit log\n\n" + "".join(
        f"{writer}: {count} lines, last line {head}\n" for writer, (count, head) in sorted(report.heads.items())
    )
    if report.problems:
        message += f"check: {len(report.keys)} problem(s), see gtm audit\n"
        print(f"warning: the audit log in {workspace} fails its check: run gtm audit", file=sys.stderr)
    try:
        return commit_file(workspace, audit_log.COMPANY_AUDIT_DIR, message)
    except BootstrapError as exc:
        raise BootstrapError(
            f"the audit log in {workspace} was not committed ({exc}); commit it yourself: "
            f"git -C {shlex.quote(str(workspace))} commit -m 'chore: company audit log' -- audit"
        ) from exc


def commit_all(path: Path, message: str) -> bool:
    """Commit every change in `path` (hooks skipped: callers validate first). False if nothing changed."""
    git(path, "add", "-A", *NO_TEMP)
    if not git(path, "diff", "--cached", "--name-only"):  # staged changes only: a left-behind temp file is not one
        return False
    git(path, "commit", "-q", "--no-verify", "-m", message)
    return True


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #


def _copy_template(name: str, dest: Path) -> None:
    if dest.exists() and any(dest.iterdir()):
        raise BootstrapError(f"{dest} already exists and is not empty")
    shutil.copytree(TEMPLATES / name, dest, dirs_exist_ok=True)


def _fail_on_issues(root: Path, denylist: Sequence[str] = ()) -> None:
    issues = validate_repo(root, denylist)
    if issues:
        raise BootstrapError("validation failed:\n" + "\n".join(str(i) for i in issues))


@contextlib.contextmanager
def _removed_on_failure(dest: Path) -> Iterator[None]:
    """A failed create removes the folder it made, so running it again starts clean."""
    existed = dest.exists() and any(dest.iterdir())  # an empty folder holds nothing to keep
    try:
        yield
    except BaseException:
        if not existed:
            shutil.rmtree(dest, ignore_errors=True)
        raise


def create_shared(dest: Path, *, version: str = "1.0.0", use_git: bool = False) -> Path:
    if not semver(version):
        raise BootstrapError(f"'{version}' is not a semantic version")
    with _removed_on_failure(dest):
        _copy_template("shared-brain", dest)
        write_text(dest / "VERSION", version + "\n")
        gindex.write_index(dest)
        _fail_on_issues(dest)
        if use_git:
            init_repo(dest, f"chore: create shared brain {version}")
            git(dest, "tag", "-a", f"v{version}", "-m", f"Shared brain {version}")
    return dest


def create_review(dest: Path, *, use_git: bool = False) -> Path:
    with _removed_on_failure(dest):
        _copy_template("review-runner", dest)
        (dest / "clients").mkdir(exist_ok=True)
        if use_git:
            init_repo(dest, "chore: create personal GTM home")
    return dest


def client_document(
    client_id: str,
    display_name: str,
    *,
    secret_ref: str,
    owners: Sequence[str],
    aliases: Sequence[str] = (),
    domains: Sequence[str] = (),
    verticals: Sequence[str] = (),
    personas: Sequence[str] = (),
    company_sizes: Sequence[str] = (),
    geos: Sequence[str] = (),
    offer_type: str | None = None,
    channels: Sequence[str] = ("email",),
    retention_days: int = 730,
    status: str = "active",
) -> dict[str, Any]:
    if not ID_RE.match(client_id):
        raise BootstrapError(f"invalid company id '{client_id}' (lowercase letters, digits, hyphens)")
    if not anonymize.is_valid_secret_ref(secret_ref):
        raise BootstrapError("secret_ref must be op://, vault:<path>#<field>, env:VAR or keychain:<item>")
    doc: dict[str, Any] = {
        "schema_version": 1,
        "id": client_id,
        "display_name": display_name,
        "aliases": sorted(set(aliases)),
        "domains": sorted({d.lower() for d in domains}),
        "segment": {
            "verticals": list(dict.fromkeys(verticals)),
            "company_sizes": list(dict.fromkeys(company_sizes)),
            "personas": list(dict.fromkeys(personas)),
            "geos": list(dict.fromkeys(geos)),
        },
        "channels": list(dict.fromkeys(channels)),
        "connectors": {"sending": {"secret_ref": secret_ref}},
        "crm": {"system": "none", "attribution_enabled": False},
        "owners": list(dict.fromkeys(owners)),
        "limits": dict(DEFAULT_LIMITS),
        "data_retention_days": retention_days,
        "status": status,
    }
    if offer_type:
        doc["offer_type"] = offer_type
    errors = schema_validate("client", doc)
    if errors:
        raise BootstrapError("client.json would be invalid: " + "; ".join(errors))
    return doc


def install_shared_copy(workspace: Path, shared_src: Path, version: str | None = None) -> str:
    """(Re)create `workspace/shared` from the brain at `version` (default: its latest release)."""
    dest = workspace / "shared"
    if is_repo(shared_src):
        tag = f"v{version}" if version else latest_tag(shared_src)
        if not tag:
            raise BootstrapError(f"{shared_src} has no release tags (v1.0.0, ...)")
        if dest.exists():
            if not is_repo(dest):
                raise BootstrapError(f"{dest} exists and is not a git clone; move it aside first")
            git(dest, "fetch", "-q", "--tags", "origin")
            git(dest, "checkout", "-q", "--detach", tag)
        else:
            git(workspace, "clone", "-q", "--no-hardlinks", str(shared_src.resolve()), "shared")
            git(dest, "checkout", "-q", "--detach", tag)
        pinned = tag.lstrip("v")
    else:
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(shared_src, dest, ignore=shutil.ignore_patterns(".git", TEMP_GLOB))
        pinned = (dest / "VERSION").read_text(encoding="utf-8").strip()
    write_text(workspace / SHARED_VERSION_FILE, pinned + "\n")
    return pinned


def create_client(
    dest: Path,
    doc: dict[str, Any],
    *,
    shared_src: Path | None = None,
    use_git: bool = False,
    denylist: Sequence[str] = (),
) -> Path:
    _copy_template("client-repo", dest)
    claude_md = dest / "CLAUDE.md"
    write_text(
        claude_md,
        claude_md.read_text(encoding="utf-8")
        .replace("{{display_name}}", doc["display_name"])
        .replace("{{client_id}}", doc["id"]),
    )
    write_text(dest / "client.json", json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    if shared_src is not None:
        install_shared_copy(dest, shared_src)
    gindex.write_index(dest)
    _fail_on_issues(dest, denylist)
    if use_git:
        init_repo(dest, "chore: set up GTM workspace")
    return dest


SENDING_SERVER = "sending"
SENDING_KEY_VAR = "GTM_SENDING_KEY"
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,64}\Z")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}\Z")


LOCAL_COMMAND_RE = re.compile(r"^/[A-Za-z0-9 ._~/+@-]{1,1023}\Z")  # no $, quotes, ?, = or line breaks
ENGINE_ROOT = Path(__file__).resolve().parents[2]
# The engine's own CLI fetches the key from the company's secret_ref when Claude Code connects the server, so the
# key is never in Claude Code's environment, where every shell command the assistant runs could print it (audit H4).
GTM_CLI = ENGINE_ROOT / "cli" / "gtm"
HEADERS_COMMAND = "mcp-headers"
LAUNCH_COMMAND = "sending-server"


def mcp_config(url: str, *, header: str = "Authorization", scheme: str = "Bearer") -> dict[str, Any]:
    """The workspace's `.mcp.json`: one server named `sending`. The key is never in the file, the URL or the session.

    `url` is a remote https address, or the absolute path of a local executable that speaks MCP over stdio.
    A remote server gets the key in a header from `headersHelper`: Claude Code runs `gtm mcp-headers` when it
    connects, which reads the key from the company's secret_ref. A local server is started through
    `gtm sending-server`, which reads the key the same way and passes it to the program only as `GTM_SENDING_KEY`
    in that program's environment, never as an argument. Its path is stored with symlinks resolved, so the file
    that runs is the file that was checked.
    `scheme` is the word before the key in the header (`Bearer` by default); `none` sends the key alone.
    """
    gtm_cli = str(GTM_CLI)
    if url.startswith("/"):
        real = os.path.realpath(url)
        for candidate in (url, real):
            if not LOCAL_COMMAND_RE.match(candidate) or "/../" in candidate + "/":
                raise BootstrapError(
                    f"{candidate}: a local sending tool's path may hold only letters, digits, spaces and ._~/+@-, "
                    "with no /../"
                )
        if (header, scheme) != ("Authorization", "Bearer"):
            raise BootstrapError("--header and --scheme only apply to an https address, not a local command")
        if not (Path(real).is_file() and os.access(real, os.X_OK)):
            raise BootstrapError(f"{url} is not an executable file")
        local = {"type": "stdio", "command": gtm_cli, "args": [LAUNCH_COMMAND, real]}
        return {"mcpServers": {SENDING_SERVER: local}}
    if not re.match(r"^https://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9._~/-]*)?\Z", url):
        raise BootstrapError(
            "the sending tool's MCP URL must be https://host/path with no credentials, query or fragment "
            "(or the absolute path of a local MCP server)"
        )
    if not HEADER_NAME_RE.match(header):
        raise BootstrapError(f"invalid header name '{header}'")
    if scheme != "none" and not SCHEME_RE.match(scheme):
        raise BootstrapError(f"invalid auth scheme '{scheme}' (a word such as Bearer, or none)")
    helper = f"{shlex.quote(gtm_cli)} {HEADERS_COMMAND} {header} {scheme}"
    return {"mcpServers": {SENDING_SERVER: {"type": "http", "url": url, "headersHelper": helper}}}


def _server_identity(server: Any) -> tuple[Any, ...]:
    """What a server is: its address, or the program it starts (the program behind `gtm sending-server`)."""
    if not isinstance(server, dict):
        return ()
    args = server.get("args") or []
    if server.get("command") == str(GTM_CLI) and args[:1] == [LAUNCH_COMMAND]:
        return ("stdio", None, args[1] if len(args) > 1 else None)
    return (server.get("type"), server.get("url"), server.get("command"))


def _old_sending_server(server: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """(url, header, scheme) of a `sending` server written before the key left the session, or None if it isn't
    one. Such a server reads `${GTM_SENDING_KEY}` from Claude Code's environment."""
    marker = f"${{{SENDING_KEY_VAR}}}"
    if server.get("type") == "stdio" and server.get("env") == {SENDING_KEY_VAR: marker} and not server.get("args"):
        return str(server.get("command") or ""), "Authorization", "Bearer"
    headers = server.get("headers") or {}
    for name, value in headers.items() if isinstance(headers, dict) else ():
        if isinstance(value, str) and value.endswith(marker):
            prefix = value[: -len(marker)]
            return str(server.get("url") or ""), str(name), prefix.strip() or "none"
    return None


def upgrade_sending(workspace: Path) -> bool:
    """Rewrite a `sending` server that reads the key from the session (written before audit H4 was fixed), or
    whose helper points at another copy of the engine, to the current form. Its address or program, header and
    declared tools stay. True if the file changed; commits if a repo. Refuses a server that still names the key
    variable in a form it can't read, so a session never starts with the key in its environment."""
    path = workspace / ".mcp.json"
    if not path.is_file():
        return False
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BootstrapError(f"{path} is not valid JSON; fix or remove it first ({exc})") from exc
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    if not isinstance(servers, dict) or not isinstance(server := servers.get(SENDING_SERVER), dict):
        return False
    old = _old_sending_server(server)
    args = server.get("args")
    helper = server.get("headersHelper")
    if old is not None:
        new = mcp_config(old[0], header=old[1], scheme=old[2])["mcpServers"][SENDING_SERVER]
    elif server.get("type") == "stdio" and isinstance(args, list) and len(args) == 2 and args[0] == LAUNCH_COMMAND:
        new = mcp_config(str(args[1]))["mcpServers"][SENDING_SERVER]
    elif isinstance(helper, str) and f" {HEADERS_COMMAND} " in helper:
        header, scheme = helper.rsplit(" ", 2)[1:]
        new = mcp_config(str(server.get("url") or ""), header=header, scheme=scheme)["mcpServers"][SENDING_SERVER]
    else:
        new = server
    if SENDING_KEY_VAR in json.dumps(new):
        raise BootstrapError(
            f"{path}: the sending server reads {SENDING_KEY_VAR} from the session in a form this can't rewrite "
            "(extra arguments or settings, or the key outside a header); connect it again with gtm connect "
            "<company-id> <address>"
        )
    if new == server:
        return False
    _check_local_program(workspace, new)
    servers[SENDING_SERVER] = new
    write_text(path, json.dumps(config, indent=2) + "\n")
    if is_repo(workspace):  # only .mcp.json: the operator's unfinished work stays uncommitted
        try:
            commit_file(workspace, ".mcp.json", "chore: the sending tool reads its key outside the session")
        except BootstrapError as exc:
            raise BootstrapError(
                f"{path} was updated but not committed ({exc}); commit it yourself: git -C {workspace} commit -m "
                "'chore: the sending tool reads its key outside the session' -- .mcp.json"
            ) from exc
    return True


def _check_local_program(workspace: Path, server: Mapping[str, Any]) -> None:
    """Refuse a local sending tool inside the workspace or the engine, where the assistant could edit a program that
    is handed the key."""
    command = _server_identity(server)[2]  # the program behind `gtm sending-server`
    if command:
        for root in (workspace.resolve(), ENGINE_ROOT):
            if Path(command).is_relative_to(root):
                raise BootstrapError(
                    f"{command} is inside {root}, where the assistant can edit it; keep the local sending tool "
                    "outside the company workspace and the engine"
                )


def connect_sending(workspace: Path, url: str, *, header: str = "Authorization", scheme: str = "Bearer") -> Path:
    """Add or replace the `sending` server in the workspace's `.mcp.json` (other servers are kept); commit if a repo.

    A local server must live outside the workspace and the engine, where the assistant can't edit it. When the
    server changes (another address or program), its declared read and campaign-report tools are cleared,
    because they were declared for the old one.
    """
    client_path = workspace / "client.json"
    if not client_path.is_file():
        raise BootstrapError(f"{workspace} is not a company workspace (no client.json)")
    new = mcp_config(url, header=header, scheme=scheme)["mcpServers"]
    _check_local_program(workspace, new[SENDING_SERVER])
    path = workspace / ".mcp.json"
    config: dict[str, Any] = {}
    if path.is_file():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise BootstrapError(f"{path} is not valid JSON; fix or remove it first ({exc})") from exc
        if not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict):
            raise BootstrapError(f"{path} has no mcpServers object; fix or remove it first")
    servers = dict(config.get("mcpServers") or {})
    changed = _server_identity(servers.get(SENDING_SERVER)) != _server_identity(new[SENDING_SERVER])
    servers.update(new)  # other servers are kept
    config["mcpServers"] = servers
    doc = json.loads(client_path.read_text(encoding="utf-8"))
    sending = (doc.get("connectors") or {}).get("sending") if isinstance(doc, dict) else None
    if changed and isinstance(sending, dict) and (sending.get("read_tools") or sending.get("metrics_tools")):
        sending.pop("read_tools", None)
        sending.pop("metrics_tools", None)
        write_text(client_path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")  # fails closed
        print(
            "bootstrap: the sending tool changed, so its read and campaign-report tools were cleared; declare the "
            "new tool's with --read-tool / --metrics-tool",
            file=sys.stderr,
        )
    write_text(path, json.dumps(config, indent=2) + "\n")
    if is_repo(workspace):
        commit_all(workspace, "chore: connect the sending tool")
    return path


TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}\Z")
NEVER_READ_RE = re.compile(r"api_?keys?|credential|oauth|webhook", re.IGNORECASE)  # same as the guard's G10 list


def declare_tools(workspace: Path, read_tools: list[str], metrics_tools: list[str]) -> dict[str, list[str]]:
    """Add sending-tool names to `client.json`: read tools run without asking; metrics tools are also captured.

    A metrics tool is always a read tool too. Names are added, never removed; commit if a repo.
    """
    path = workspace / "client.json"
    if not path.is_file():
        raise BootstrapError(f"{workspace} is not a company workspace (no client.json)")
    for name in [*read_tools, *metrics_tools]:
        if not TOOL_NAME_RE.match(name):
            raise BootstrapError(f"'{name}' is not a tool name (use the name without the mcp__sending__ prefix)")
        if NEVER_READ_RE.search(name):
            raise BootstrapError(f"'{name}' looks like a key or credential tool; it can never run without asking")
        if sending_connector.named_like_write(name):
            raise BootstrapError(f"'{name}' is named like a tool that changes something; it always asks first")
    doc = json.loads(path.read_text(encoding="utf-8"))
    sending = doc.setdefault("connectors", {}).setdefault("sending", {})
    reads = list(dict.fromkeys([*(sending.get("read_tools") or []), *read_tools, *metrics_tools]))
    metrics = list(dict.fromkeys([*(sending.get("metrics_tools") or []), *metrics_tools]))
    sending["read_tools"] = reads
    if metrics:
        sending["metrics_tools"] = metrics
    errors = schema_validate("client", doc)
    if errors:
        raise BootstrapError("; ".join(errors))
    write_text(path, json.dumps(doc, indent=2) + "\n")
    gindex.write_index(workspace)  # client.json is part of the index digest; gtm start refuses a stale one
    if is_repo(workspace):
        commit_all(workspace, "chore: declare sending-tool read and report tools")
    return {"read_tools": reads, "metrics_tools": metrics}


def register(
    review: Path, doc: dict[str, Any], *, repo: str, share_lessons: bool = False, salt: str | None = None
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": doc["id"],
        "display_name": doc["display_name"],
        "aliases": doc.get("aliases", []),
        "domains": doc.get("domains", []),
        "repo": repo,
        "owners": doc["owners"],
        "status": "active",
        "share_lessons": share_lessons,
        "client_ref": anonymize.client_ref(doc["id"], salt),
    }
    secret_ref = ((doc.get("connectors") or {}).get("sending") or {}).get("secret_ref")
    if secret_ref:
        entry["secret_ref"] = secret_ref  # a reference such as keychain:<item>, never the key itself
    return registry.add(review, entry)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _csv(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        out.extend(p.strip() for p in v.split(",") if p.strip())
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bootstrap.py", description="Create GTM repositories from templates.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("shared", help="create a shared brain")
    p.add_argument("dest", type=Path)
    p.add_argument("--version", default="1.0.0")
    p.add_argument("--git", action="store_true")

    p = sub.add_parser("review", help="create the personal review workspace")
    p.add_argument("dest", type=Path)
    p.add_argument("--git", action="store_true")

    p = sub.add_parser("client", help="create a company workspace")
    p.add_argument("dest", type=Path)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--secret-ref", required=True)
    p.add_argument("--owner", action="append", required=True)
    for flag in ("alias", "domain", "vertical", "persona", "company-size", "geo", "channel"):
        p.add_argument(f"--{flag}", action="append", help="repeatable; commas also split")
    p.add_argument("--offer-type")
    p.add_argument("--retention-days", type=int, default=730)
    p.add_argument("--shared", type=Path, help="shared brain to copy into shared/")
    p.add_argument("--registry", type=Path, help="registry used as the identity denylist")
    p.add_argument("--git", action="store_true")

    p = sub.add_parser("register", help="add a company workspace to the registry")
    p.add_argument("review", type=Path)
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--repo", required=True, help="<owner>/gtm-client-<id>")
    p.add_argument("--share-lessons", action="store_true")

    p = sub.add_parser("connect", help="write the workspace's .mcp.json for its sending tool")
    p.add_argument("workspace", type=Path)
    p.add_argument("--url", required=True, help="https address, or absolute path of a local MCP server")
    p.add_argument("--header", default="Authorization")
    p.add_argument("--scheme", default="Bearer")

    p = sub.add_parser("upgrade-mcp", help="move the sending server's key out of the session (run by gtm start)")
    p.add_argument("workspace", type=Path)

    p = sub.add_parser("commit-audit", help="commit the company's audit log lines (run by gtm start)")
    p.add_argument("workspace", type=Path)

    p = sub.add_parser("tools", help="declare sending-tool read and campaign-report tools in client.json")
    p.add_argument("workspace", type=Path)
    p.add_argument("--read-tool", action="append", default=[])
    p.add_argument("--metrics-tool", action="append", default=[])

    p = sub.add_parser("sync", help="refresh a workspace's shared/ copy")
    p.add_argument("workspace", type=Path)
    p.add_argument("--shared", type=Path, required=True)
    p.add_argument("--version")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "shared":
            create_shared(args.dest, version=args.version, use_git=args.git)
        elif args.cmd == "review":
            create_review(args.dest, use_git=args.git)
        elif args.cmd == "client":
            doc = client_document(
                args.id,
                args.name,
                secret_ref=args.secret_ref,
                owners=_csv(args.owner),
                aliases=_csv(args.alias),
                domains=_csv(args.domain),
                verticals=_csv(args.vertical),
                personas=_csv(args.persona),
                company_sizes=_csv(args.company_size),
                geos=_csv(args.geo),
                offer_type=args.offer_type,
                channels=_csv(args.channel) or ["email"],
                retention_days=args.retention_days,
            )
            deny: list[str] = []
            if args.registry and args.registry.is_file():
                reg = json.loads(args.registry.read_text(encoding="utf-8"))
                deny = anonymize.denylist_from_registry(reg)
                # A company onboarded again keeps every old name in the registry (registry.add), so its
                # workspace lists them too; otherwise they would read as another company's names in it.
                for old in reg.get("clients", []):
                    if old.get("id") == args.id and old.get("status") == "inactive":
                        added = sorted(
                            {*(old.get("aliases") or []), *(old.get("domains") or [])}
                            - {*doc["aliases"], *doc["domains"]}
                        )
                        for key in ("aliases", "domains"):
                            doc[key] = sorted(set(doc[key]) | set(old.get(key) or []))
                        if added:
                            print(
                                f"bootstrap: kept names from the earlier onboarding: {', '.join(added)}",
                                file=sys.stderr,
                            )
            create_client(args.dest, doc, shared_src=args.shared, use_git=args.git, denylist=deny)
        elif args.cmd == "register":
            doc = json.loads((args.workspace / "client.json").read_text(encoding="utf-8"))
            entry = register(args.review, doc, repo=args.repo, share_lessons=args.share_lessons)
            print(entry["client_ref"])
        elif args.cmd == "connect":
            print(connect_sending(args.workspace, args.url, header=args.header, scheme=args.scheme))
        elif args.cmd == "upgrade-mcp":
            print("upgraded" if upgrade_sending(args.workspace) else "current")
        elif args.cmd == "commit-audit":
            print("committed" if commit_audit(args.workspace) else "current")
        elif args.cmd == "tools":
            print(json.dumps(declare_tools(args.workspace, args.read_tool, args.metrics_tool)))
        else:  # sync
            print(install_shared_copy(args.workspace, args.shared, args.version))
    except (BootstrapError, registry.RegistryError, anonymize.AnonymizeError, OSError) as exc:
        print(f"bootstrap: {exc}", file=sys.stderr)
        return 2
    return 0
