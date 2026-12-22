"""`gtm schedule`: run the automated weekly jobs (`gtm loop`) every week on the operator's computer.

macOS uses a per-user launchd agent (`~/Library/LaunchAgents/com.gtm.weekly.plist`); Linux and other
systems use the user's crontab, between marker lines so nothing else in it is touched. The job runs
an hour before the shared brain's `review_day` and `review_local_time`, on the computer's own clock
(launchd runs a missed job when the computer wakes; cron skips it until the next week), and
writes its one-line-per-repository summary (no company names) to `$GTM_HOME/logs/loop.log`.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from gtm.core.config import load_config
from gtm.core.util import write_text

LABEL = "com.gtm.weekly"
MARK_BEGIN = "# >>> gtm weekly jobs (managed by gtm schedule) >>>"
MARK_END = "# <<< gtm weekly jobs <<<"
DAYS = {"Sunday": 0, "Monday": 1, "Tuesday": 2, "Wednesday": 3, "Thursday": 4, "Friday": 5, "Saturday": 6}


class ScheduleError(ValueError):
    pass


def backend() -> str:
    forced = os.environ.get("GTM_SCHEDULE_BACKEND")
    if forced in {"launchd", "cron"}:
        return forced
    return "launchd" if sys.platform == "darwin" else "cron"


def when(shared: Path) -> tuple[int, int, int]:
    """(weekday 0=Sunday, hour, minute) from the shared brain's config."""
    config = load_config(shared)
    day = DAYS.get(str(config.get("review_day", "Friday")).capitalize())
    try:
        hour, minute = (int(x) for x in str(config.get("review_local_time", "13:00")).split(":"))
    except ValueError as exc:
        raise ScheduleError(f"review_local_time must be HH:MM, not {config.get('review_local_time')!r}") from exc
    if day is None or not (0 <= hour < 24 and 0 <= minute < 60):
        raise ScheduleError("review_day or review_local_time in config/gtm.json is not valid")
    return day, hour, minute


def job_time(shared: Path) -> tuple[int, int, int]:
    """The loop runs an hour before the review, so the review starts from fresh efficacy numbers and
    the two never touch the shared brain at the same time."""
    day, hour, minute = when(shared)
    if hour == 0:
        return (day - 1) % 7, 23, minute
    return day, hour - 1, minute


def _cron_escape(text: str) -> str:
    return text.replace("%", "\\%")  # cron turns a bare % into a newline


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _env(gtm_home: Path) -> dict[str, str]:
    env = {"GTM_HOME": str(gtm_home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    for var in ("GTM_REVIEW_DIR", "GTM_CLIENTS_DIR"):
        if os.environ.get(var):
            env[var] = os.environ[var]
    return env


def _run(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    # Callers pass fixed crontab/launchctl argument lists, never a shell string.
    try:
        # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False)
    except FileNotFoundError:  # a Linux computer without cron: nothing is scheduled, and nothing can be
        return subprocess.CompletedProcess(["not found"], 127, "", f"{cmd[0]} is not installed (on Linux, install cron)")


def _crontab_without_ours() -> list[str]:
    current = _run(["crontab", "-l"])
    lines = current.stdout.splitlines() if current.returncode == 0 else []
    out, inside = [], False
    for line in lines:
        if line == MARK_BEGIN:
            inside = True
        elif line == MARK_END:
            inside = False
        elif not inside:
            out.append(line)
    return out


def install(gtm: Path, gtm_home: Path, shared: Path) -> dict[str, Any]:
    day, hour, minute = job_time(shared)
    log = gtm_home / "logs" / "loop.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    kind = backend()
    if kind == "launchd":
        path = plist_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "Label": LABEL,
            "ProgramArguments": [str(gtm), "loop"],
            "StartCalendarInterval": {"Weekday": day, "Hour": hour, "Minute": minute},
            "EnvironmentVariables": _env(gtm_home),
            "StandardOutPath": str(log),
            "StandardErrorPath": str(log),
            "RunAtLoad": False,
        }
        write_text(path, plistlib.dumps(data))
        domain = f"gui/{os.getuid()}"
        _run(["launchctl", "bootout", domain, str(path)])  # replace an older copy; fine if none
        loaded = _run(["launchctl", "bootstrap", domain, str(path)])
        if loaded.returncode != 0:
            raise ScheduleError(f"launchctl could not load {path}: {loaded.stderr.strip()}")
        where = str(path)
    else:
        env = " ".join(f"{k}={shlex.quote(v)}" for k, v in _env(gtm_home).items())
        line = _cron_escape(
            f"{minute} {hour} * * {day} {env} {shlex.quote(str(gtm))} loop >> {shlex.quote(str(log))} 2>&1"
        )
        lines = [*_crontab_without_ours(), MARK_BEGIN, line, MARK_END]
        written = _run(["crontab", "-"], "\n".join(lines) + "\n")
        if written.returncode != 0:
            raise ScheduleError(f"crontab could not be updated: {written.stderr.strip()}")
        where = "your crontab"
    name = next(k for k, v in DAYS.items() if v == day)
    return {"backend": kind, "where": where, "when": f"{name}s at {hour:02d}:{minute:02d}", "log": str(log)}


def remove() -> dict[str, Any]:
    kind = backend()
    if kind == "launchd":
        path = plist_path()
        found = path.exists()
        if found:
            _run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)])
            path.unlink()
        return {"backend": kind, "removed": found}
    before = _run(["crontab", "-l"])
    kept = _crontab_without_ours()
    found = before.returncode == 0 and MARK_BEGIN in before.stdout.splitlines()
    if found:
        _run(["crontab", "-"], "\n".join(kept) + "\n" if kept else "")
    return {"backend": kind, "removed": found}


def show() -> dict[str, Any]:
    kind = backend()
    if kind == "launchd":
        path = plist_path()
        if not path.exists():
            return {"backend": kind, "scheduled": False}
        data = plistlib.loads(path.read_bytes())
        cal = data.get("StartCalendarInterval", {})
        name = next((k for k, v in DAYS.items() if v == cal.get("Weekday")), "?")
        return {
            "backend": kind,
            "scheduled": True,
            "when": f"{name}s at {cal.get('Hour', 0):02d}:{cal.get('Minute', 0):02d}",
        }
    current = _run(["crontab", "-l"])
    lines = current.stdout.splitlines() if current.returncode == 0 else []
    if MARK_BEGIN not in lines:
        return {"backend": kind, "scheduled": False}
    job = lines[lines.index(MARK_BEGIN) + 1].split()
    name = next((k for k, v in DAYS.items() if str(v) == job[4]), "?")
    return {"backend": kind, "scheduled": True, "when": f"{name}s at {int(job[1]):02d}:{int(job[0]):02d}"}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="schedule.py", description="Schedule the weekly automated jobs.")
    ap.add_argument("action", choices=("install", "remove", "show"))
    ap.add_argument("--gtm", type=Path, help="path to the gtm command")
    ap.add_argument("--gtm-home", type=Path, help="your GTM_HOME")
    ap.add_argument("--shared", type=Path, help="your shared brain (for the review day and time)")
    args = ap.parse_args(argv)
    try:
        if args.action == "install":
            if not (args.gtm and args.gtm_home and args.shared):
                raise ScheduleError("--gtm, --gtm-home and --shared are required")
            out = install(args.gtm, args.gtm_home, args.shared)
        elif args.action == "remove":
            out = remove()
        else:
            out = show()
    except (ScheduleError, OSError) as exc:
        print(f"schedule: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0
