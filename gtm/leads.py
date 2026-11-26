"""Lead-list email check: `gtm leads check list.csv`.

Advise only. It reads a CSV, checks each address's format and (unless --offline) whether its
domain accepts email, and prints counts plus the spreadsheet rows to fix. It never prints an
address, never writes a file and never blocks anything. DNS lookups send only domain names,
each one once per run.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import dns.exception
import dns.resolver
from email_validator import EmailNotValidError, EmailUndeliverableError, validate_email
from email_validator.deliverability import validate_email_deliverability

VALID, RISKY, INVALID = "valid", "risky", "invalid"

BLANK = "blank"
BAD_FORMAT = "bad format"
NO_MAIL = "domain does not accept email"
DUPLICATE = "duplicate of row {}"
ROLE = "role address (reaches a team, not a person)"
NO_MX = "domain has no mail server record"
UNCHECKED = "domain could not be checked"

# Local parts that reach a shared inbox rather than a person.
ROLE_NAMES = frozenset({
    "abuse", "accounts", "admin", "billing", "careers", "contact", "enquiries", "feedback", "hello", "help", "hr",
    "info", "inquiries", "jobs", "mail", "marketing", "media", "no-reply", "noreply", "office", "postmaster", "press",
    "privacy", "sales", "security", "support", "team", "webmaster",
})  # fmt: skip
EMAIL_HEADERS = ("email", "email address", "e-mail", "work email", "email_address")
DELIMITERS = ",;\t"
DNS_TIMEOUT = 5.0

# Domain lookup result: "ok", "no_mx", "unknown" or "no_mail".
Lookup = Callable[[str, str], str]


@dataclass(frozen=True)
class Row:
    row: int  # spreadsheet row number; the header is row 1
    status: str
    reason: str


@dataclass
class Report:
    column: str
    dns_checked: bool
    rows_checked: int
    counts: dict[str, int]
    rows: list[Row]

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


class LeadsError(ValueError):
    pass


def make_lookup(resolver: Any) -> Lookup:
    """Wrap email-validator's deliverability check. Each domain is looked up once per run."""
    seen: dict[str, str] = {}

    def lookup(domain: str, domain_i18n: str) -> str:
        if domain not in seen:
            try:
                info = validate_email_deliverability(domain, domain_i18n, dns_resolver=resolver)
            except EmailUndeliverableError:
                seen[domain] = "no_mail"
            else:
                if "unknown-deliverability" in info:
                    seen[domain] = "unknown"
                else:
                    seen[domain] = "no_mx" if info.get("mx_fallback_type") else "ok"
        return seen[domain]

    return lookup


def default_resolver() -> dns.resolver.Resolver:
    try:
        resolver = dns.resolver.Resolver()
    except dns.exception.DNSException as exc:
        raise LeadsError(
            "no DNS resolver is set up on this computer; run with --offline for a format-only check"
        ) from exc
    resolver.lifetime = DNS_TIMEOUT
    return resolver


def check_resolver(resolver: Any) -> None:
    """Ask for the root servers first. A network that answers "no such domain" to everything would
    otherwise mark every address invalid."""
    try:
        resolver.resolve(".", "NS")
    except dns.exception.DNSException as exc:
        raise LeadsError(
            "DNS isn't answering properly on this network, so domains can't be checked; "
            "run with --offline for a format-only check"
        ) from exc


def is_role(local_part: str) -> bool:
    return local_part.lower().split("+", 1)[0] in ROLE_NAMES


def classify(values: Iterable[tuple[int, str]], lookup: Lookup | None) -> Iterator[Row]:
    """Yield one Row per (row number, cell value). `lookup` None means format checks only."""
    first_row: dict[str, int] = {}
    for row, raw in values:
        value = raw.strip()
        if not value:
            yield Row(row, INVALID, BLANK)
            continue
        try:
            email = validate_email(value, check_deliverability=False)
        except EmailNotValidError:
            yield Row(row, INVALID, BAD_FORMAT)
            continue
        key = email.normalized.lower()
        if key in first_row:
            yield Row(row, RISKY, DUPLICATE.format(first_row[key]))
            continue
        first_row[key] = row
        domain = lookup(email.ascii_domain, email.domain) if lookup else "ok"
        if domain == "no_mail":
            yield Row(row, INVALID, NO_MAIL)
        elif is_role(email.local_part):
            yield Row(row, RISKY, ROLE)
        elif domain == "no_mx":
            yield Row(row, RISKY, NO_MX)
        elif domain == "unknown":
            yield Row(row, RISKY, UNCHECKED)
        else:
            yield Row(row, VALID, "")


def pick_delimiter(header_line: str) -> str:
    return max(DELIMITERS, key=header_line.count) if any(d in header_line for d in DELIMITERS) else ","


def pick_column(header: Sequence[str], column: str | None) -> int:
    names = [h.strip().lower() for h in header]
    if column is not None:
        if column.strip().lower() in names:
            return names.index(column.strip().lower())
        raise LeadsError(f"no column named '{column}' in the header")
    for wanted in EMAIL_HEADERS:
        if wanted in names:
            return names.index(wanted)
    for i, name in enumerate(names):
        if "email" in name or "e-mail" in name:
            return i
    raise LeadsError("no email column found in the header; name it with --column")


def read_cells(path: Path, column: str | None) -> tuple[str, Iterator[tuple[int, str]]]:
    """Return the column's header and its (spreadsheet row, cell) pairs. Nothing is kept on disk."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LeadsError("the file is not UTF-8; in your spreadsheet, save it as 'CSV UTF-8'") from exc
    if not text:
        raise LeadsError("the file is empty")
    # Only \r and \n end a CSV line; str.splitlines would also split on U+2028 and friends.
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=pick_delimiter(text.partition("\n")[0]))
    try:
        header = next(reader)
    except csv.Error as exc:
        raise LeadsError("the header row could not be read as CSV") from exc
    index = pick_column(header, column)

    def cells() -> Iterator[tuple[int, str]]:
        try:
            for n, record in enumerate(reader, start=2):
                if any(field.strip() for field in record):
                    yield n, record[index] if index < len(record) else ""
        except csv.Error as exc:
            raise LeadsError(f"row {reader.line_num} could not be read as CSV") from exc

    return header[index].strip(), cells()


def check(path: Path, *, column: str | None = None, lookup: Lookup | None = None) -> Report:
    name, cells = read_cells(path, column)
    rows = list(classify(cells, lookup))
    counts = Counter(r.status for r in rows)
    return Report(
        column=name,
        dns_checked=lookup is not None,
        rows_checked=len(rows),
        counts={s: counts[s] for s in (VALID, RISKY, INVALID)},
        rows=[r for r in rows if r.status != VALID],
    )


def render(report: Report) -> str:
    checks = "format and domain checks" if report.dns_checked else "format checks only, --offline"
    c = report.counts
    out = [
        f'Checked {report.rows_checked:,} rows in column "{report.column}" ({checks}).',
        f"  Valid:   {c[VALID]:,}",
        f"  Risky:   {c[RISKY]:,}",
        f"  Invalid: {c[INVALID]:,}",
    ]
    if report.rows:
        out.append("Rows to look at (spreadsheet row numbers; the header is row 1):")
        out += [f"  row {r.row:<6} {r.status:<8} {r.reason}" for r in report.rows]
    if any(r.reason == UNCHECKED for r in report.rows):
        out.append(f"Some domains gave no answer within {DNS_TIMEOUT:g} seconds; run the check again later.")
    out.append("This is advice only. Nothing was saved, and no address was printed.")
    return "\n".join(out)


def main(argv: Sequence[str] | None = None, *, resolver: Any = None) -> int:
    ap = argparse.ArgumentParser(
        prog="gtm leads check", description="Check a lead list's email addresses. Prints counts and row numbers only."
    )
    ap.add_argument("file", type=Path, help="the lead list, as a CSV file")
    ap.add_argument("--column", help="the header of the email column (found automatically if left out)")
    ap.add_argument("--offline", action="store_true", help="check format only; make no DNS lookups")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)
    try:
        lookup = None
        if not args.offline:
            resolver = resolver if resolver is not None else default_resolver()
            check_resolver(resolver)
            lookup = make_lookup(resolver)
        report = check(args.file, column=args.column, lookup=lookup)
    except (OSError, LeadsError) as exc:
        print(f"gtm leads check: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report.to_json(), indent=2) if args.json else render(report))
    return 0
