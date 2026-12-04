"""The "no unattended GitHub run sends email" rule, checked in the workflow files rather than only promised.

Only two jobs run on their own, and both run on the operator's computer (the learning loop and the Friday
digest). On GitHub, a run nobody starts by hand (a schedule, a run chained to another, a dispatch) may only
test, scan and build. Sending needs a sending-tool key, so this check reads `.github/workflows/`:

1. Every workflow may read only the secrets in `ALLOWED_SECRETS` and no repository variables, so no
   sending-tool key can reach CI.
2. Every job an unattended trigger can start runs on a GitHub-hosted runner (never a computer that could
   hold the operator's keychain), with no container or service images, explicit read-only permissions,
   no GitHub token in its steps, bash or sh as its shell, only the pinned actions in `ALLOWED_ACTIONS`,
   no mail program, no call to the engine's own CLI, and no `http(s)://` address but `localhost`.

`tests/test_workflow_safety.py` runs it on the real workflows on every pull request and every day. It binds
only while that test is a required check on `main`, and a pull request could loosen this file along with a
workflow, so the owner's review (CODEOWNERS names this file and `.github/`) is part of the control.

shortcut: it reads workflow text, so a run step can still reach the network in ways it can't see (a
scheme-less `curl host`, a `docker run`, a program the step starts); rule 1 keeps those harmless because no
key is there to use. Revisit if a sending-tool key ever has to live in GitHub.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

# Adding a secret here is an owner decision in a reviewed pull request, never a sending-tool key.
ALLOWED_SECRETS = frozenset({"GTM_BANNED_DIGESTS"})
ALLOWED_ACTIONS = frozenset(
    {"actions/checkout", "actions/setup-python", "actions/upload-artifact", "actions/download-artifact"}
)
UNATTENDED = frozenset({"schedule", "workflow_run", "repository_dispatch"})  # runs nobody starts by hand
SHELLS = frozenset({"bash", "sh"})
HOSTED_RUNNER = re.compile(r"(ubuntu|windows|macos)-[\w.-]+\Z")
SECRET_REF = re.compile(r"\bsecrets\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)")
SECRET_WHOLE = re.compile(r"\bsecrets\s*\[|\(\s*secrets\s*\)|secrets\s*:\s*inherit\b")
VARS_REF = re.compile(r"\bvars\s*[.\[]|\(\s*vars\s*\)")
TOKEN_REF = re.compile(r"\bgithub\s*\.\s*token\b|\bGITHUB_TOKEN\b")
PINNED = re.compile(r"([\w.-]+/[\w.-]+)@[0-9a-f]{40}\Z")
MAIL = re.compile(r"\b(smtplib|smtp|sendmail|mailx|msmtp|swaks)\b", re.I)
# The engine's CLI as a command: at the start of a line or after ; & | ( ` $( , after env/exec/xargs/nohup/
# time/sudo or VAR=value prefixes, inside `sh -c '...'`, or through Python (`-m gtm`, `import gtm`) or pipx.
ENGINE_CLI = re.compile(
    r"(^|[;&|(`]|\$\()\s*((env|exec|xargs|nohup|time|sudo)\s+|[A-Za-z_]\w*=\S*\s+)*(\S*/)?gtm(\s|\Z|[;)`])"
    r"|\b(ba|z)?sh\s+-c\s+['\"]\s*(\S*/)?gtm\b|-m\s*gtm\b|\bimport\s+gtm\b|\bpipx\s+run\s+gtm\b",
    re.M,
)
URL_HOST = re.compile(r"\bhttps?://([^/\s:'\"]+)", re.I)
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
# Push-only (a schedule can't start it): the plain push test, optionally `&& more`, with no `!` or `||`.
PUSH_ONLY = re.compile(r"github\.event_name\s*==\s*'push'(\s*&&.*)?\Z", re.S)


def _triggers(doc: dict[Any, Any]) -> set[str]:
    on = doc.get("on", doc.get(True))  # YAML 1.1 reads a bare `on:` key as true
    if isinstance(on, str):
        return {on}
    if isinstance(on, (list, dict)):
        return {str(t) for t in on}
    raise ValueError("has no `on:` triggers")


def _permission_problem(permissions: Any) -> str | None:
    """None when permissions are explicitly read-only; otherwise what is wrong with them."""
    if permissions is None:
        return "sets no permissions (the token would get the repository's default, which can write)"
    if permissions in ("read-all", {}):
        return None
    if isinstance(permissions, dict) and all(str(v) in ("read", "none") for v in permissions.values()):
        return None
    return "asks for write permissions"


def _shell(defaults: Any) -> Any:
    return ((defaults or {}).get("run") or {}).get("shell") if isinstance(defaults, dict) else None


def _push_only(job: dict[str, Any]) -> bool:
    cond = str(job.get("if", "")).strip()
    if cond.startswith("${{") and cond.endswith("}}"):
        cond = cond[3:-2].strip()
    return "!" not in cond and "||" not in cond and PUSH_ONLY.match(cond) is not None


def _check_step(where: str, step: Any, shell: Any, problems: list[str]) -> None:
    if not isinstance(step, dict):
        problems.append(f"{where}: is not a mapping")
        return
    if "uses" in step:
        ref = str(step["uses"])
        pinned = PINNED.match(ref)
        if pinned is None:
            problems.append(f"{where}: action {ref!r} is not pinned to a full commit SHA")
        elif pinned.group(1) not in ALLOWED_ACTIONS:
            problems.append(f"{where}: action {pinned.group(1)!r} is not on the unattended-run allowlist")
    step_shell = step.get("shell", shell)
    if "run" in step and step_shell is not None and str(step_shell) not in SHELLS:
        problems.append(f"{where}: runs under shell {step_shell!r}, which this check can't read (use bash)")
    everything = yaml.safe_dump(step, width=10_000)  # run, env and with values alike
    if TOKEN_REF.search(everything):
        problems.append(f"{where}: uses the GitHub token")
    mail = MAIL.search(everything)
    if mail:
        problems.append(f"{where}: calls a mail program ({mail.group(1)})")
    if ENGINE_CLI.search(str(step.get("run", ""))):
        problems.append(f"{where}: runs the engine's own CLI, which only the operator runs")
    for host in URL_HOST.findall(everything):
        if host.lower() not in LOCAL_HOSTS:
            problems.append(f"{where}: reaches {host} (unattended runs may reach only localhost by URL)")


def _check_job(name: str, job: Any, doc: dict[Any, Any], problems: list[str]) -> None:
    if not isinstance(job, dict):
        problems.append(f"job {name}: is not a mapping")
        return
    if _push_only(job):
        return
    if "uses" in job:
        problems.append(f"job {name}: calls a reusable workflow, which this check can't see into")
        return
    runs_on = job.get("runs-on")
    labels = runs_on if isinstance(runs_on, list) else [runs_on]
    if not labels or not all(isinstance(x, str) and HOSTED_RUNNER.match(x) for x in labels):
        problems.append(f"job {name}: runs-on {runs_on!r} is not a GitHub-hosted runner")
    for key in ("container", "services"):
        if key in job:
            problems.append(f"job {name}: uses `{key}:` images, which this check can't see into")
    permission = _permission_problem(job.get("permissions", doc.get("permissions")))
    if permission:
        problems.append(f"job {name}: {permission}")
    shell = _shell(job.get("defaults")) or _shell(doc.get("defaults"))
    for i, step in enumerate(job.get("steps") or [], 1):
        _check_step(f"job {name} step {i}", step, shell, problems)


def check_workflow(path: Path) -> list[str]:
    """Problems with one workflow file, each starting with its name. Unreadable input is a problem."""
    label = path.name
    try:
        text = path.read_text(encoding="utf-8")
        doc = yaml.safe_load(text)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        return [f"{label}: can't be read ({type(exc).__name__})"]
    if not isinstance(doc, dict):
        return [f"{label}: is not a workflow mapping"]
    problems: list[str] = []
    if SECRET_WHOLE.search(text):
        problems.append("hands over secrets in bulk (secrets[...], toJSON(secrets) or `secrets: inherit`)")
    for secret in sorted(set(SECRET_REF.findall(text)) - ALLOWED_SECRETS):
        problems.append(f"reads secret {secret}, which is not on the allowlist")
    if VARS_REF.search(text):
        problems.append("reads repository variables (`vars`), which could hold a key")
    try:
        triggers = _triggers(doc)
    except ValueError as exc:
        return [f"{label}: {exc}"]
    if triggers & UNATTENDED:
        jobs = doc.get("jobs")
        if not isinstance(jobs, dict) or not jobs:
            problems.append("has no jobs")
        else:
            for name, job in jobs.items():
                _check_job(str(name), job, doc, problems)
    return [f"{label}: {p}" for p in problems]


def check_workflows(directory: Path) -> list[str]:
    """Every problem in a workflows directory. A missing or empty directory is a problem (fail closed)."""
    files = sorted([*directory.glob("*.yml"), *directory.glob("*.yaml")]) if directory.is_dir() else []
    if not files:
        return [f"{directory}: no workflow files found"]
    return [p for f in files for p in check_workflow(f)]
