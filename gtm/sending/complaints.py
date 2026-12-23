"""Count spam complaints from complaint reports: `scripts/complaints.py report.eml ...`.

Some mailbox providers send the sender a complaint report (ARF, RFC 5965: a `multipart/report` email with a
`message/feedback-report` part) each time a recipient presses "report spam". The sending tool's per-arm report
may have no complaint count (then the snapshot lists `spam_complaints` under `not_measured`), so these reports
are the operator's own measure of that rate.

It reads saved `.eml` files and prints counts only: reports by feedback type and by day, and the providers that
sent them. It never prints, stores or returns an address, an IP or any text from the original email, and keeps
no suppression list (the sending tool already suppresses an address that complained). The same complaint saved
twice counts once. Any file it can't read as a complaint report stops the run with the file named, so a count is
never quietly short.

shortcut: counts are not split by arm, since a report carries no arm the engine knows; revisit if the sending
tool stamps a campaign or variant header on every email.
shortcut: Gmail sends no per-message reports (only Postmaster Tools totals), so complaints from Gmail users are
not in this count; revisit if Gmail starts sending them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Sequence
from email import message_from_bytes, policy
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, cast

MAX_BYTES = 10 * 1024 * 1024  # a complaint report is a few kilobytes; a bigger file is something else
# RFC 5965 (abuse, fraud, other, virus), RFC 6591 (auth-failure) and RFC 6650's not-spam.
FEEDBACK_TYPES = ("abuse", "fraud", "virus", "other", "auth-failure", "not-spam")
COMPLAINT_TYPES = frozenset({"abuse", "fraud"})  # what a recipient's "report spam" sends
AGENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._!/()-]{0,79}\Z")  # a provider's User-Agent, never free text


class ComplaintError(ValueError):
    pass


def _feedback_part(msg: Message) -> Message:
    if msg.get_content_type() != "multipart/report" or msg.get_param("report-type") != "feedback-report":
        raise ComplaintError("is not a complaint report (no multipart/report; report-type=feedback-report)")
    for part in msg.walk():
        if part.get_content_type() == "message/feedback-report":
            # The email package parses a message/* body as one inner message: its headers are the report's fields.
            return cast(Message, part.get_payload(0))
    raise ComplaintError("has no readable message/feedback-report part")


def _original_id(msg: Message) -> str:
    for part in msg.walk():
        if part.get_content_type() == "message/rfc822":
            return str(cast(Message, part.get_payload(0)).get("Message-ID", "")).strip()
        if part.get_content_type() == "text/rfc822-headers":
            found = re.search(r"^Message-ID:\s*(\S+)", str(part.get_payload()), re.I | re.M)
            return found.group(1) if found else ""
    return ""


def read_report(data: bytes) -> dict[str, Any]:
    """One report -> {feedback_type, day, agent, key}.

    `key` dedupes repeats: a hash, never an address, held in memory for one run and never printed or saved.
    """
    msg = message_from_bytes(data, policy=policy.compat32)
    report = _feedback_part(msg)
    kind = str(report.get("Feedback-Type", "")).strip().lower()
    if kind not in FEEDBACK_TYPES:
        raise ComplaintError(f"has an unknown Feedback-Type ({kind[:20] or 'none'})")
    if str(report.get("Version", "")).strip() != "1":
        raise ComplaintError("is not a version 1 report")
    agent = str(report.get("User-Agent", "")).strip()
    if not agent:
        raise ComplaintError("has no User-Agent (RFC 5965 requires one)")
    day = None
    if report.get("Arrival-Date"):
        try:
            day = parsedate_to_datetime(str(report["Arrival-Date"])).date().isoformat()
        except (TypeError, ValueError, IndexError):
            raise ComplaintError("has an unreadable Arrival-Date") from None
    recipient = str(report.get("Original-Rcpt-To", "")).strip().lower()
    original = _original_id(msg)
    basis = f"{recipient}\n{original}" if recipient or original else data.decode("latin-1")
    return {
        "feedback_type": kind,
        "day": day,
        "agent": agent if AGENT.match(agent) else "unnamed provider",
        "key": hashlib.sha256(basis.encode("utf-8")).hexdigest(),
    }


def count(paths: Sequence[Path]) -> dict[str, Any]:
    if not paths:
        raise ComplaintError("give at least one saved complaint report (.eml)")
    seen: dict[str, dict[str, Any]] = {}
    for path in paths:
        try:
            if path.stat().st_size > MAX_BYTES:
                raise ComplaintError(f"is over {MAX_BYTES // (1024 * 1024)} MB")
            report = read_report(path.read_bytes())
        except OSError as exc:
            raise ComplaintError(f"{path.name}: can't be read ({exc.strerror or type(exc).__name__})") from exc
        except ComplaintError as exc:
            raise ComplaintError(f"{path.name}: {exc}; nothing was counted") from exc
        seen.setdefault(report["key"], report)
    reports = list(seen.values())
    complaints = [r for r in reports if r["feedback_type"] in COMPLAINT_TYPES]
    return {
        "files": len(paths),
        "reports": len(reports),
        "repeats_ignored": len(paths) - len(reports),
        "complaints": len(complaints),
        "by_type": dict(sorted(Counter(r["feedback_type"] for r in reports).items())),
        "by_day": dict(sorted(Counter(r["day"] or "no date" for r in complaints).items())),
        "providers": sorted({r["agent"] for r in reports}),
    }


def render(out: dict[str, Any]) -> str:
    lines = [
        f"Read {out['files']:,} files: {out['reports']:,} complaint reports"
        + (f" ({out['repeats_ignored']:,} repeats ignored)" if out["repeats_ignored"] else "")
        + f", {out['complaints']:,} of them spam complaints (abuse or fraud).",
        "By type: " + ", ".join(f"{n:,} {k}" for k, n in out["by_type"].items()),
    ]
    if out["by_day"]:
        lines.append("Complaints by day: " + ", ".join(f"{d} {n:,}" for d, n in out["by_day"].items()))
    lines.append("From: " + ", ".join(out["providers"]))
    lines.append("Gmail sends no per-message reports, so its users' complaints are not counted here. Compare the "
                 "count with what the campaign delivered in the same days. Nothing was saved, and no address was "
                 "printed.")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="complaints.py", description="Count spam complaints in saved complaint reports (.eml). Counts only."
    )
    ap.add_argument("files", nargs="*", type=Path, help="saved complaint report emails (.eml)")
    ap.add_argument("--json", action="store_true", help="print the counts as JSON")
    args = ap.parse_args(argv)
    try:
        out = count(args.files)
    except ComplaintError as exc:
        print(f"complaints: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2) if args.json else render(out))
    return 0
