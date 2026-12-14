"""Lead-list email check: `gtm leads check list.csv`.

Advise only. It reads a CSV, checks each address's format, whether it is on a do-not-contact list
(--suppress), how many contacts share one company domain and (unless --offline) whether its domain
accepts email, and prints counts plus the spreadsheet rows to fix. It never prints an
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
SUPPRESSED = "on a do-not-contact list"
CROWDED = "more than {} contacts at one company domain (its first contact is row {})"
MAX_PER_DOMAIN = 3  # more cold emails than this to one company's mail server reads as a blast to its filter
# shortcut: counted within one file only, not across past uploads (pass earlier lists to --suppress), and
# eu.acme.com counts apart from acme.com; upgrade with a per-company send history.
# Personal mailbox providers: many prospects share these domains, so they are never "one company".
# shortcut: a short fixed list of big providers; extend it if a regional provider gets flagged.
FREEMAIL = frozenset({
    "aol.com", "gmail.com", "googlemail.com", "hotmail.com", "icloud.com", "live.com", "mac.com", "me.com",
    "msn.com", "outlook.com", "proton.me", "protonmail.com", "yahoo.com", "ymail.com", "yahoo.co.uk",
    "hotmail.co.uk", "hotmail.fr", "outlook.de", "gmx.de", "gmx.net", "web.de", "orange.fr", "free.fr", "t-online.de",
})  # fmt: skip

# Local parts that reach a shared inbox rather than a person.
ROLE_NAMES = frozenset({
    "abuse", "accounts", "admin", "billing", "careers", "contact", "enquiries", "feedback", "hello", "help", "hr",
    "info", "inquiries", "jobs", "mail", "marketing", "media", "no-reply", "noreply", "office", "postmaster", "press",
    "privacy", "sales", "security", "support", "team", "webmaster",
})  # fmt: skip
EMAIL_HEADERS = ("email", "email address", "e-mail", "work email", "email_address")
# Headers like "Email Status" describe an address rather than hold one.
NOT_ADDRESS_WORDS = ("status", "valid", "verif", "score", "type", "opt", "date", "count")
DELIMITERS = ",;\t"
DNS_TIMEOUT = 5.0
NOTICE = "gtm leads check: looking up domains through your DNS provider, which can see them; --offline keeps them private"  # noqa: E501
PROGRESS_EVERY = 200  # domains between progress lines on stderr
MAX_SILENT = 5  # unanswered domains in a row before the check stops
SUSPECT_SHARE = 0.3  # more dead-domain rows than this gets a warning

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
    silent = [0]  # unanswered lookups in a row

    def lookup(domain: str, domain_i18n: str) -> str:
        if domain not in seen:
            try:
                info = validate_email_deliverability(domain, domain_i18n, dns_resolver=resolver)
            except EmailUndeliverableError as exc:
                # The library also raises this when its own lookup code fails; only a DNS answer means "no mail".
                cause = exc.__cause__
                no_answer = cause is None or isinstance(cause, dns.resolver.NXDOMAIN | dns.resolver.NoAnswer)
                seen[domain] = "no_mail" if no_answer else "unknown"
            else:
                if "unknown-deliverability" in info:
                    seen[domain] = "unknown"
                else:
                    seen[domain] = "no_mx" if info.get("mx_fallback_type") else "ok"
            if len(seen) % PROGRESS_EVERY == 0:
                print(f"gtm leads check: {len(seen):,} domains checked so far", file=sys.stderr)
            silent[0] = silent[0] + 1 if seen[domain] == "unknown" else 0
            if silent[0] >= MAX_SILENT:
                raise LeadsError(
                    f"{MAX_SILENT} domains in a row got no answer, so DNS seems to have stopped working; "
                    "your list may be fine. Try again later, or run with --offline to check the format only"
                )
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
            "DNS isn't answering properly on this network, so domains can't be checked. Your list may be fine: "
            "this is a network problem. Run with --offline to check the format only"
        ) from exc


def is_role(local_part: str) -> bool:
    return local_part.lower().split("+", 1)[0] in ROLE_NAMES


@dataclass(frozen=True)
class Suppression:
    addresses: frozenset[str] = frozenset()  # from person_key()
    domains: frozenset[str] = frozenset()  # ASCII, lowercase; "@acme.com" also blocks every subdomain of it
    loaded: tuple[str, ...] = ()  # one line per file: what was read from which column, for the operator to check

    def blocks(self, person: str, domain: str) -> bool:
        return person in self.addresses or any(domain == d or domain.endswith("." + d) for d in self.domains)


def person_key(email: Any) -> str:
    """Lowercase address without a +tag, so jo+news@acme.com matches a do-not-contact entry for jo@acme.com."""
    # shortcut: provider rules such as Gmail ignoring dots are not applied; add them if a dotted variant slips by.
    return f"{email.local_part.lower().split('+', 1)[0]}@{email.ascii_domain.lower()}"


def load_suppression(paths: Iterable[Path], expected: Sequence[int] = ()) -> Suppression:
    """Read do-not-contact lists: an email column holding addresses or "@domain" entries. An entry that is neither
    stops the check, since silently skipping it would let that person be emailed. Blank cells are skipped."""
    addresses: set[str] = set()
    domains: set[str] = set()
    loaded: list[str] = []
    files = list(paths)
    if expected and len(expected) != len(files):
        raise LeadsError("supply one --suppress-count per --suppress file, in order")
    for i, path in enumerate(files):
        entries = 0
        counts = Counter[str]()
        try:
            column, cells = read_cells(path, None, counts)
            for row, raw in cells:
                value = raw.strip()
                if not value:
                    continue
                entries += 1
                if "@" not in value:
                    raise LeadsError(f"row {row} is not an address; to block a whole company write @{value}")
                try:
                    if value.startswith("@"):
                        domains.add(validate_email("x" + value, check_deliverability=False).ascii_domain.lower())
                    else:
                        addresses.add(person_key(validate_email(value, check_deliverability=False)))
                except EmailNotValidError:
                    if value.startswith("@"):
                        raise LeadsError(f"row {row} is not a usable @domain; fix or remove it") from None
                    if any(c.isspace() or c in '<>,;:"' for c in value):
                        # A display name, mailto: or a second address would be stored whole and never match anyone.
                        raise LeadsError(f"row {row} is not a single plain address; fix or remove it") from None
                    # Bounce exports hold malformed addresses; keep them as written so they still match.
                    local, _, domain = value.lower().rpartition("@")
                    addresses.add(f"{local.split('+', 1)[0]}@{domain.rstrip('.')}")
            if expected and entries != expected[i]:
                raise LeadsError(f"expected {expected[i]} nonempty entries, found {entries}")
            if not entries:
                raise LeadsError(f'column "{column}" holds no entries')
        except (OSError, LeadsError) as exc:
            # Name the do-not-contact file, so its problem is never read as the lead list's.
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            why = why.replace("; name it with --column", " (its header must name the email column)")
            raise LeadsError(f"do-not-contact list {path.name}: {why}; nothing was checked") from exc
        loaded.append(f'gtm leads check: do-not-contact list {path.name}: read column "{column}", '
                      f"entries: {entries:,}, records: {counts['rows']}, multiline fields: {counts['multi']}")
    return Suppression(frozenset(addresses), frozenset(domains), tuple(loaded))


def classify(
    values: Iterable[tuple[int, str]], lookup: Lookup | None, suppress: Suppression | None = None
) -> Iterator[Row]:
    """Yield one Row per (row number, cell value). `lookup` None means format checks only."""
    suppress = suppress or Suppression()
    first_row: dict[str, int] = {}
    per_domain: dict[str, list[int]] = {}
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
        company = email.ascii_domain.lower()
        if suppress.blocks(person_key(email), company):
            yield Row(row, INVALID, SUPPRESSED)
            continue
        if key in first_row:
            yield Row(row, RISKY, DUPLICATE.format(first_row[key]))
            continue
        first_row[key] = row
        domain = lookup(email.ascii_domain, email.domain) if lookup else "ok"
        if domain == "no_mail":
            yield Row(row, INVALID, NO_MAIL)
            continue
        # Every row that could still be emailed (a role inbox too) counts toward its company's share, in file order.
        seen = per_domain.setdefault(company, [])
        seen.append(row)
        if is_role(email.local_part):
            yield Row(row, RISKY, ROLE)
        elif domain == "no_mx":
            yield Row(row, RISKY, NO_MX)
        elif domain == "unknown":
            yield Row(row, RISKY, UNCHECKED)
        elif len(seen) > MAX_PER_DOMAIN and company not in FREEMAIL:
            yield Row(row, RISKY, CROWDED.format(MAX_PER_DOMAIN, seen[0]))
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
        if ("email" in name or "e-mail" in name) and not any(w in name for w in NOT_ADDRESS_WORDS):
            return i
    raise LeadsError("no email column found in the header; name it with --column")


def read_cells(
    path: Path, column: str | None, counts: Counter[str] | None = None,
) -> tuple[str, Iterator[tuple[int, str]]]:
    """Return the column's header and its (spreadsheet row, cell) pairs. Nothing is kept on disk."""
    if path.read_bytes()[:4] == b"PK\x03\x04":
        raise LeadsError("this looks like an Excel or other zipped file; in your spreadsheet, save it as 'CSV UTF-8'")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LeadsError("the file is not UTF-8; in your spreadsheet, save it as 'CSV UTF-8'") from exc
    if not text:
        raise LeadsError("the file is empty")
    # Only \r and \n end a CSV line; str.splitlines would also split on U+2028 and friends.
    reader = csv.reader(io.StringIO(text, newline=""), strict=True, delimiter=pick_delimiter(text.partition("\n")[0]))
    try:
        header = next(reader)
    except csv.Error as exc:
        raise LeadsError("the header row could not be read as CSV") from exc
    index = pick_column(header, column)

    def cells() -> Iterator[tuple[int, str]]:
        try:
            for n, record in enumerate(reader, start=2):
                if any(field.strip() for field in record):
                    if counts is not None:
                        counts["rows"] += 1
                        counts["multi"] += sum("\n" in v or "\r" in v for v in record)
                    yield n, record[index] if index < len(record) else ""
        except csv.Error as exc:
            raise LeadsError(f"row {reader.line_num} could not be read as CSV") from exc

    return header[index].strip(), cells()


def check(
    path: Path, *, column: str | None = None, lookup: Lookup | None = None, suppress: Suppression | None = None
) -> Report:
    name, cells = read_cells(path, column)
    rows = list(classify(cells, lookup, suppress))
    reasons = Counter(r.reason for r in rows)
    skipped = reasons[BLANK] + reasons[BAD_FORMAT] + reasons[SUPPRESSED]
    looked_up = len(rows) - skipped - sum(r.reason.startswith("duplicate") for r in rows)
    if lookup is not None and looked_up >= MAX_SILENT and reasons[NO_MAIL] == looked_up:
        raise LeadsError(
            "every domain came back as not accepting email, which usually means this network's DNS blocks or "
            "filters lookups. Your list may be fine. Run with --offline to check the format only"
        )
    counts = Counter(r.status for r in rows)
    return Report(
        column=name,
        dns_checked=lookup is not None,
        rows_checked=len(rows),
        counts={s: counts[s] for s in (VALID, RISKY, INVALID)},
        rows=[r for r in rows if r.status != VALID],
    )


def short(reason: str) -> str:
    """A reason without its row numbers, for counting."""
    if reason.startswith("duplicate"):
        return "duplicate"
    return f"more than {MAX_PER_DOMAIN} at one company" if reason.startswith("more than") else reason


def render(report: Report) -> str:
    checks = "format and domain checks" if report.dns_checked else "format checks only, --offline"
    passed = "Valid:" if report.dns_checked else "Format OK:"
    c = report.counts
    out = [
        f'Checked {report.rows_checked:,} rows in column "{report.column}" ({checks}).',
        *(f"  {label:<10} {n:,}" for label, n in ((passed, c[VALID]), ("Risky:", c[RISKY]), ("Invalid:", c[INVALID]))),
    ]
    if report.rows:
        out.append("Rows to look at (spreadsheet row numbers; the header is row 1):")
        out += [f"  row {r.row:<6} {r.status:<8} {r.reason}" for r in report.rows]
    reasons = Counter(short(r.reason) for r in report.rows)
    if reasons:
        out.insert(4, "By reason: " + ", ".join(f"{n:,} {reason}" for reason, n in sorted(reasons.items())))
    bad_format = reasons[BAD_FORMAT]
    if bad_format * 2 > report.rows_checked:
        out.append(f'Most rows are not addresses. Is "{report.column}" the right column? Name it with --column.')
    with_domain = report.rows_checked - bad_format - reasons[BLANK]
    if report.dns_checked and reasons[NO_MAIL] > SUSPECT_SHARE * with_domain:
        out.append("That is an unusually high share of dead domains. If your network filters DNS, "
                   "run again with --offline and compare.")
    if any(r.reason == UNCHECKED for r in report.rows):
        out.append(f"Some domains gave no answer within {DNS_TIMEOUT:g} seconds; run the check again later.")
    if reasons[SUPPRESSED]:
        out.append("Rows on a do-not-contact list are counted as invalid: delete them before upload. This check "
                   "blocks nothing, and emailing them again ignores an unsubscribe or repeats a bounce.")
    if reasons[short(CROWDED)]:
        out.append(f"Rows past the first {MAX_PER_DOMAIN} at one company (counted in this file only) are flagged: "
                   "move them to a later send.")
    if report.rows:
        out.append("Other invalid rows will bounce or reach no one: fix or remove them. Risky rows are worth a look.")
    out.append("This can't tell whether a mailbox exists, or whether a domain accepts mail for any name. "
               "For a bought or very old list, a mailbox check before sending is worth it.")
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
    ap.add_argument(
        "--suppress",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="a do-not-contact CSV (unsubscribes, bounces, customers, past uploads): addresses or @domain entries"
        " in its email column; repeatable",
    )
    ap.add_argument("--suppress-count", action="append", type=int, default=[],
                    help="expected nonempty entries per suppression file, in order")
    args = ap.parse_args(argv)
    try:
        suppress = load_suppression(args.suppress, args.suppress_count)
        for line in suppress.loaded:
            print(line, file=sys.stderr)
        lookup = None
        if not args.offline:
            resolver = resolver if resolver is not None else default_resolver()
            check_resolver(resolver)
            lookup = make_lookup(resolver)
            print(NOTICE, file=sys.stderr)
        report = check(args.file, column=args.column, lookup=lookup, suppress=suppress)
    except (OSError, LeadsError) as exc:
        print(f"gtm leads check: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # an unexpected error's message could hold a cell's value: name its type only
        print(f"gtm leads check: unexpected {type(exc).__name__}; nothing was saved", file=sys.stderr)
        return 2
    print(json.dumps(report.to_json(), indent=2) if args.json else render(report))
    # Still advice only, but a script that uploads on success must not go ahead with do-not-contact rows in.
    return 1 if any(r.reason == SUPPRESSED for r in report.rows) else 0
