"""Counting spam complaints from saved complaint reports (ARF, RFC 5965). Counts only, never an address."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from hook_helpers import REPO

from gtm.sending import complaints

# A made-up report in the RFC 5965 shape (example.com addresses, documentation IP). Simulated, not a real report.
REPORT = """From: <feedback@provider.example>
To: <abuse@sender.example>
Subject: FW: Quick question
MIME-Version: 1.0
Content-Type: multipart/report; report-type=feedback-report; boundary="part"

--part
Content-Type: text/plain; charset="US-ASCII"

This is an email abuse report for an email message received from IP 192.0.2.1.

--part
Content-Type: message/feedback-report

Feedback-Type: {kind}
User-Agent: {agent}
Version: {version}
Original-Rcpt-To: <{rcpt}>
Arrival-Date: {arrival}
Source-IP: 192.0.2.1

--part
Content-Type: {original_type}

From: <sender@sender.example>
To: <{rcpt}>
Subject: Quick question
Message-ID: <{msgid}@sender.example>

Hello, would a short call next week be useful?
--part--
"""


def report(
    kind: str = "abuse",
    rcpt: str = "pat@example.com",
    msgid: str = "m1",
    agent: str = "SomeProvider-Feedback/2.0",
    version: str = "1",
    arrival: str = "Thu, 03 Dec 2026 17:03:00 +0000",
    original_type: str = "message/rfc822",
) -> bytes:
    return REPORT.format(kind=kind, rcpt=rcpt, msgid=msgid, agent=agent, version=version, arrival=arrival,
                         original_type=original_type).encode()  # fmt: skip


def save(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_a_report_is_read_without_keeping_an_address() -> None:
    r = complaints.read_report(report())
    assert (r["feedback_type"], r["day"], r["agent"]) == ("abuse", "2026-12-03", "SomeProvider-Feedback/2.0")
    assert "example.com" not in json.dumps(r) and "192.0.2.1" not in json.dumps(r)


def test_counts_by_type_and_day_and_repeats_count_once(tmp_path: Path) -> None:
    files = [
        save(tmp_path, "1.eml", report()),
        save(tmp_path, "1-again.eml", report()),  # the same complaint saved twice
        save(tmp_path, "2.eml", report(rcpt="lee@example.com", msgid="m2", arrival="Fri, 04 Dec 2026 01:00:00 -0800")),
        save(tmp_path, "3.eml", report(kind="fraud", rcpt="kim@example.com", msgid="m3")),
        save(tmp_path, "4.eml", report(kind="not-spam", rcpt="lou@example.com", msgid="m4")),
    ]
    out = complaints.count(files)
    assert out == {
        "files": 5, "reports": 4, "repeats_ignored": 1, "complaints": 3,
        "by_type": {"abuse": 2, "fraud": 1, "not-spam": 1},
        "by_day": {"2026-12-03": 2, "2026-12-04": 1},
        "providers": ["SomeProvider-Feedback/2.0"],
    }  # fmt: skip
    # Running it again over the same files gives the same answer.
    assert complaints.count(list(reversed(files))) == out


def test_the_original_can_be_headers_only_or_missing(tmp_path: Path) -> None:
    headers = complaints.read_report(report(original_type="text/rfc822-headers"))
    full = complaints.read_report(report())
    assert headers["key"] == full["key"]  # same recipient and Message-ID, so the same complaint
    no_id = report(original_type="text/rfc822-headers").replace(b"Message-ID: <m1@sender.example>\n", b"")
    assert complaints.read_report(no_id)["key"] != full["key"]
    bare = report().split(b"--part\nContent-Type: message/rfc822")[0] + b"--part--\n"
    bare = bare.replace(b"Original-Rcpt-To: <pat@example.com>\n", b"")
    assert complaints.read_report(bare)["key"]  # nothing to dedupe on: the whole file is the key


def test_a_report_without_arrival_date_counts_under_no_date(tmp_path: Path) -> None:
    data = report().replace(b"Arrival-Date: Thu, 03 Dec 2026 17:03:00 +0000\n", b"")
    assert complaints.count([save(tmp_path, "a.eml", data)])["by_day"] == {"no date": 1}


def test_an_odd_user_agent_is_never_echoed() -> None:
    assert complaints.read_report(report(agent="<script>alert(1)</script>"))["agent"] == "unnamed provider"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"From: a@example.com\n\nhello\n", "is not a complaint report"),
        (report().replace(b"report-type=feedback-report", b"report-type=delivery-status"), "is not a complaint report"),
        (report().replace(b"Content-Type: message/feedback-report", b"Content-Type: text/plain"), "no readable"),
        (report(kind="praise"), r"unknown Feedback-Type \(praise\)"),
        (report(kind=""), r"unknown Feedback-Type \(none\)"),
        (report(version="2"), "not a version 1 report"),
        (report(agent=""), "has no User-Agent"),
        (report(arrival="yesterday"), "unreadable Arrival-Date"),
    ],
)
def test_anything_but_a_complaint_report_is_refused(data: bytes, message: str) -> None:
    with pytest.raises(complaints.ComplaintError, match=message):
        complaints.read_report(data)


def test_one_bad_file_stops_the_run_and_is_named(tmp_path: Path) -> None:
    good = save(tmp_path, "good.eml", report())
    bad = save(tmp_path, "bad.eml", b"not an email")
    with pytest.raises(complaints.ComplaintError, match=r"bad\.eml: is not a complaint report.*nothing was counted"):
        complaints.count([good, bad])
    with pytest.raises(complaints.ComplaintError, match=r"missing\.eml: can't be read"):
        complaints.count([tmp_path / "missing.eml"])
    with pytest.raises(complaints.ComplaintError, match="at least one"):
        complaints.count([])


def test_a_huge_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(complaints, "MAX_BYTES", 100)
    with pytest.raises(complaints.ComplaintError, match=r"big\.eml: is over 0 MB"):
        complaints.count([save(tmp_path, "big.eml", report())])


def test_main_prints_counts_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = [str(save(tmp_path, "1.eml", report())), str(save(tmp_path, "2.eml", report()))]
    assert complaints.main(files) == 0
    text = capsys.readouterr().out
    assert "1 complaint reports (1 repeats ignored), 1 of them spam complaints" in text
    assert "Complaints by day: 2026-12-03 1" in text and "Gmail sends no per-message reports" in text
    assert "@" not in text
    assert complaints.main([str(save(tmp_path, "3.eml", report(kind="not-spam", msgid="x")))]) == 0
    assert "Complaints by day" not in capsys.readouterr().out
    assert complaints.main(["--json", files[0]]) == 0
    assert json.loads(capsys.readouterr().out)["complaints"] == 1
    assert complaints.main([]) == 2
    assert "give at least one" in capsys.readouterr().err


def test_the_script_runs_standalone(tmp_path: Path) -> None:
    path = save(tmp_path, "1.eml", report())
    run = subprocess.run([sys.executable, str(REPO / "scripts" / "complaints.py"), str(path)],
                         capture_output=True, text=True, check=False)  # fmt: skip
    assert run.returncode == 0 and "1 of them spam complaints" in run.stdout
