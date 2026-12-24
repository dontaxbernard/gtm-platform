"""Lead-list email check: `gtm leads check list.csv`.

It reads a CSV, checks each address's format, whether it is on a do-not-contact list
(--suppress), how many contacts share one company domain, how old the list is (--verified-on or a date in
the file name) and (unless --offline) whether its domain accepts email, and prints counts plus the
spreadsheet rows to fix. It never prints an address, never writes a file and never changes the list; its
exit code is 1 when a row must not be sent as is (do-not-contact, over the per-company hard limit) or the
list is too old. DNS lookups send only domain names, each one once per run.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

import dns.exception
import dns.resolver
from email_validator import EmailNotValidError, EmailUndeliverableError, ValidatedEmail, validate_email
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
HARD_PER_DOMAIN = 5  # past this many, a row is invalid and the check exits 1: one list may not crowd a company
OVER_LIMIT = "more than {} contacts at one company domain, the hard limit (its first contact is row {})"
# shortcut: fixed numbers for every company size; revisit when a company's own limits (client.json) hold them.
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
FIX_QUOTES = 'look for a lone or misplaced " (quote mark), fix the quoting, and run the check again'
LINE_BREAK = re.compile(r"\r\n|\r|\n")
PROGRESS_EVERY = 200  # domains between progress lines on stderr
MAX_SILENT = 5  # unanswered domains in a row before the check asks whether DNS still works at all
GIVE_UP = 50  # unanswered domains in a row before the check stops, whatever DNS says about itself
# shortcut: a fixed number, gentle enough for a home router; revisit if a DNS provider ever slows a run down.
AT_ONCE = 20  # domains looked up at the same time
LONG = 40  # rows to look at before the report says its counts again at the end, where the screen stops
SUSPECT_SHARE = 0.3  # more dead-domain rows than this gets a warning
# Addresses go bad as people change jobs. Older than OLD_DAYS needs a fresh verification before upload; older than
# STALE_DAYS the check exits 1. The age is the list's verification date (--verified-on) or a date in its file name.
# shortcut: one date for the whole list, not per row; revisit if lists start carrying a per-row verified date.
OLD_DAYS, STALE_DAYS = 90, 180
FRESH, OLD, STALE, UNKNOWN_AGE = "fresh", "old", "too old", "unknown"
FILE_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")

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
    list_age: str = UNKNOWN_AGE
    list_age_days: int | None = None
    list_age_from: str = "none"  # --verified-on, the file name, or none

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


class LeadsError(ValueError):
    pass


class Domains:
    """What DNS says about each domain, asked once per run. `ahead` asks about many at a time, so a list with
    thousands of companies takes minutes, not hours."""

    def __init__(self, resolver: Any) -> None:
        self.resolver = resolver
        self.seen: dict[str, str] = {}
        self.silent = 0  # unanswered lookups in a row, in the list's order

    def __call__(self, domain: str, domain_i18n: str) -> str:
        if domain not in self.seen:
            self._note(domain, self._ask(domain, domain_i18n))
        return self.seen[domain]

    def ahead(self, domains: Mapping[str, str]) -> None:
        """Look up these domains (ASCII form to the form as written) before the rows are read."""
        todo = [d for d in domains if d not in self.seen]
        pool = ThreadPoolExecutor(AT_ONCE)
        try:
            # A batch at a time: a network that stops answering is noticed within one batch, not after the whole list.
            for n in range(0, len(todo), PROGRESS_EVERY):
                some = todo[n:n + PROGRESS_EVERY]
                for domain, said in zip(some, pool.map(self._ask, some, [domains[d] for d in some]), strict=True):
                    self._note(domain, said)
        finally:
            pool.shutdown(cancel_futures=True)  # stopped early, the rest of the batch is not asked

    def _ask(self, domain: str, domain_i18n: str) -> str:
        """email-validator's deliverability check, as "ok", "no_mx", "unknown" or "no_mail"."""
        try:
            info = validate_email_deliverability(domain, domain_i18n, dns_resolver=self.resolver)
        except EmailUndeliverableError as exc:
            # The library also raises this when its own lookup code fails; only a DNS answer means "no mail".
            cause = exc.__cause__
            no_answer = cause is None or isinstance(cause, dns.resolver.NXDOMAIN | dns.resolver.NoAnswer)
            return "no_mail" if no_answer else "unknown"
        if "unknown-deliverability" in info:
            return "unknown"
        return "no_mx" if info.get("mx_fallback_type") else "ok"

    def _note(self, domain: str, said: str) -> None:
        self.seen[domain] = said
        if len(self.seen) % PROGRESS_EVERY == 0:
            print(f"gtm leads check: {len(self.seen):,} domains checked so far", file=sys.stderr)
        self.silent = self.silent + 1 if said == "unknown" else 0
        # An old list holds runs of dead companies whose name servers never answer. So after a few in a row ask for the
        # root servers again: only when those don't answer either, or the run goes on and on, has DNS stopped.
        if (self.silent == MAX_SILENT and not answers(self.resolver)) or self.silent == GIVE_UP:
            raise LeadsError(
                f"{self.silent} domains in a row got no answer: DNS has stopped working, or they are all dead "
                "companies. Try again later, or run with --offline to check the format only"
            )


def make_lookup(resolver: Any) -> Domains:
    return Domains(resolver)


def default_resolver() -> dns.resolver.Resolver:
    try:
        resolver = dns.resolver.Resolver()
    except dns.exception.DNSException as exc:
        raise LeadsError(
            "no DNS resolver is set up on this computer; run with --offline for a format-only check"
        ) from exc
    resolver.lifetime = DNS_TIMEOUT
    return resolver


def answers(resolver: Any) -> bool:
    """Whether DNS works at all: every working resolver knows the root servers."""
    try:
        resolver.resolve(".", "NS")
    except dns.exception.DNSException:
        return False
    return True


def check_resolver(resolver: Any) -> None:
    """Refuse a network that answers "no such domain" to everything: it would mark every address invalid."""
    if not answers(resolver):
        raise LeadsError(
            "DNS isn't answering properly on this network, so domains can't be checked. Your list may be fine: "
            "this is a network problem. Run with --offline to check the format only"
        )


def is_role(local_part: str) -> bool:
    return local_part.lower().split("+", 1)[0] in ROLE_NAMES


@dataclass(frozen=True)
class Suppression:
    addresses: frozenset[str] = frozenset()  # from person_key()
    domains: frozenset[str] = frozenset()  # ASCII, lowercase; "@acme.com" also blocks every subdomain of it
    loaded: tuple[str, ...] = ()  # one line per file: what was read from which column, for the operator to check

    def blocks(self, person: str, domain: str) -> bool:
        # The domain and each one above it are looked up, since going through 10,000 blocked companies for each of
        # 40,000 rows takes minutes.
        parts = domain.split(".")
        return person in self.addresses or any(".".join(parts[n:]) in self.domains for n in range(len(parts)))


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
        raise LeadsError("give one --suppress-count per --suppress file, in the same order")
    if any(n < 1 for n in expected):
        raise LeadsError("--suppress-count must be 1 or more")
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
                raise LeadsError(
                    f"--suppress-count says {expected[i]:,} entries, but the file has {entries:,} ({counts['rows']:,}"
                    f" rows, {counts['multi']:,} cells spanning lines)"
                )
            if not entries:
                raise LeadsError(f'column "{column}" holds no entries')
        except (OSError, LeadsError) as exc:
            # Name the do-not-contact file, so its problem is never read as the lead list's.
            why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            why = why.replace("; name it with --column", " (its header must name the email column)")
            raise LeadsError(f"do-not-contact list {path.name}: {why}; nothing was checked") from exc
        loaded.append(f'gtm leads check: do-not-contact list {path.name}: read column "{column}", '
                      f"entries: {entries:,}, rows: {counts['rows']:,}, cells spanning lines: {counts['multi']:,}")
    return Suppression(frozenset(addresses), frozenset(domains), tuple(loaded))


def parse(cell: str) -> ValidatedEmail | str:
    """The address in a cell, or why there is none."""
    if not (value := cell.strip()):
        return BLANK
    try:
        return validate_email(value, check_deliverability=False)
    except EmailNotValidError:
        return BAD_FORMAT


def classify(
    values: Iterable[tuple[int, str]], lookup: Lookup | None, suppress: Suppression | None = None
) -> Iterator[Row]:
    """Yield one Row per (row number, cell value). `lookup` None means format checks only."""
    suppress = suppress or Suppression()
    first_row: dict[str, int] = {}
    per_domain: dict[str, list[int]] = {}
    cells = [(row, parse(raw)) for row, raw in values]
    if isinstance(lookup, Domains):
        lookup.ahead({e.ascii_domain: e.domain for _, e in cells
                      if not isinstance(e, str) and not suppress.blocks(person_key(e), e.ascii_domain.lower())})
    for row, email in cells:
        if isinstance(email, str):
            yield Row(row, INVALID, email)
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
        # The hard limit outranks every risky reason, so a role inbox or a slow domain can't slip past it.
        if len(seen) > HARD_PER_DOMAIN and company not in FREEMAIL:
            yield Row(row, INVALID, OVER_LIMIT.format(HARD_PER_DOMAIN, seen[0]))
        elif is_role(email.local_part):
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
    path: Path, column: str | None, counts: Counter[str] | None = None
) -> tuple[str, Iterator[tuple[int, str]]]:
    """Return the column's header and its (spreadsheet row, cell) pairs. Nothing is kept on disk. `counts`, if
    given, gets the records read ("rows") and the cells spanning lines ("multi")."""
    if path.read_bytes()[:4] == b"PK\x03\x04":
        raise LeadsError("this looks like an Excel or other zipped file; in your spreadsheet, save it as 'CSV UTF-8'")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LeadsError("the file is not UTF-8; in your spreadsheet, save it as 'CSV UTF-8'") from exc
    if not text:
        raise LeadsError("the file is empty")
    # Only \r and \n end a CSV line; str.splitlines would also split on U+2028 and friends. strict: a quote left
    # open to the end of the file, or text after a closing quote, is an error rather than being read loosely.
    reader = csv.reader(io.StringIO(text, newline=""), strict=True, delimiter=pick_delimiter(text.partition("\n")[0]))
    try:
        header = next(reader)
    except csv.Error as exc:
        raise LeadsError(f"the header row could not be read as CSV ({exc}); {FIX_QUOTES}") from exc
    index = pick_column(header, column)

    def cells() -> Iterator[tuple[int, str]]:
        try:
            for n, record in enumerate(reader, start=2):
                if any(field.strip() for field in record):
                    spans = [v for v in record if "\n" in v or "\r" in v]
                    # A stray quote closed further down folds the rows between into one valid cell, hiding their
                    # addresses from this check (and maybe not from the sending tool): an "@" after a line break
                    # inside a cell is refused. A notes cell spanning lines with no address still passes.
                    if any("@" in line for v in spans for line in LINE_BREAK.split(v)[1:]):
                        raise LeadsError(
                            f"row {n} has a cell spanning several lines with an address after a line break, so a"
                            f" stray quote has probably folded the rows below it into one cell; {FIX_QUOTES}"
                        )
                    if counts is not None:
                        counts["rows"] += 1
                        counts["multi"] += len(spans)
                    yield n, record[index] if index < len(record) else ""
        except csv.Error as exc:
            raise LeadsError(f"row {reader.line_num} could not be read as CSV ({exc}); {FIX_QUOTES}") from exc

    return header[index].strip(), cells()


def list_age(path: Path, verified_on: date | None, today: date) -> tuple[str, int | None, str]:
    """(fresh/old/too old/unknown, age in days, where the date came from): --verified-on, else the first date in
    the file name."""
    source = "--verified-on"
    if verified_on is None:
        source = "the file name"
        found = FILE_DATE.search(path.name)
        if found is None:
            return UNKNOWN_AGE, None, "none"
        try:
            verified_on = date.fromisoformat(found.group(1))
        except ValueError as exc:
            raise LeadsError(f"the file name's date {found.group(1)} is not a real date; pass --verified-on") from exc
    days = (today - verified_on).days
    if days < 0:
        raise LeadsError(f"the list's date {verified_on} is in the future; pass --verified-on with the real date")
    return (FRESH if days <= OLD_DAYS else OLD if days <= STALE_DAYS else STALE), days, source


def check(
    path: Path,
    *,
    column: str | None = None,
    lookup: Lookup | None = None,
    suppress: Suppression | None = None,
    verified_on: date | None = None,
    today: date | None = None,
) -> Report:
    age, days, source = list_age(path, verified_on, today or date.today())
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
        list_age=age,
        list_age_days=days,
        list_age_from=source,
    )


def short(reason: str) -> str:
    """A reason without its row numbers, for counting."""
    if reason.startswith("duplicate"):
        return "duplicate"
    if reason.startswith("more than"):
        limit = HARD_PER_DOMAIN if "hard limit" in reason else MAX_PER_DOMAIN
        return f"more than {limit} at one company" + (" (hard limit)" if limit == HARD_PER_DOMAIN else "")
    return reason


def blocking(report: Report) -> bool:
    """True when the list must not be uploaded as is: exit code 1."""
    hard = (SUPPRESSED, short(OVER_LIMIT))
    return report.list_age == STALE or any(short(r.reason) in hard for r in report.rows)


def render(report: Report) -> str:
    checks = "format and domain checks" if report.dns_checked else "format checks only, --offline"
    passed = "Valid:" if report.dns_checked else "Format OK:"
    c = report.counts
    out = [
        f'Checked {report.rows_checked:,} rows in column "{report.column}" ({checks}).',
        *(f"  {label:<10} {n:,}" for label, n in ((passed, c[VALID]), ("Risky:", c[RISKY]), ("Invalid:", c[INVALID]))),
    ]
    summary = out[:]
    if report.rows:
        out.append("Rows to look at (spreadsheet row numbers; the header is row 1):")
        out += [f"  row {r.row:<6} {r.status:<8} {r.reason}" for r in report.rows]
    reasons = Counter(short(r.reason) for r in report.rows)
    if reasons:
        summary.append("By reason: " + ", ".join(f"{n:,} {reason}" for reason, n in sorted(reasons.items())))
        out[:4] = summary
    if len(report.rows) > LONG:  # the counts above have scrolled away
        out += ["", *summary]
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
    if reasons[short(OVER_LIMIT)]:
        out.append(f"Rows past the first {HARD_PER_DOMAIN} at one company are invalid: take them out of this list.")
    from_name = " (date taken from the file name; pass --verified-on if that isn't when it was verified)"
    out.append({
        FRESH: f"List age: {report.list_age_days} days since it was verified.",
        OLD: f"List age: {report.list_age_days} days, older than {OLD_DAYS}. Verify the addresses again before upload.",
        STALE: f"List age: {report.list_age_days} days, older than {STALE_DAYS}, so it is too old to send. Verify it "
               "again and pass the new date with --verified-on.",
        UNKNOWN_AGE: "List age: unknown. Pass --verified-on YYYY-MM-DD, the date the list was pulled or verified.",
    }[report.list_age] + (from_name if report.list_age_from == "the file name" else ""))
    if report.rows:
        out.append("Other invalid rows will bounce or reach no one: fix or remove them. Risky rows are worth a look.")
    out.append("This can't tell whether a mailbox exists, or whether a domain accepts mail for any name. "
               "For a bought or very old list, a mailbox check before sending is worth it.")
    out.append("This is advice only. Nothing was saved, and no address was printed.")
    return "\n".join(out)


def main(argv: Sequence[str] | None = None, *, resolver: Any = None, today: date | None = None) -> int:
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
    ap.add_argument(
        "--verified-on",
        type=date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="the date the list was pulled or last verified (default: a date in the file name)",
    )
    ap.add_argument(
        "--suppress-count",
        action="append",
        type=int,
        default=[],
        metavar="N",
        help="how many non-blank cells (duplicates and @company entries included) the email column of the matching"
        " --suppress file holds; give one per --suppress, in the same order. A different count stops the check",
    )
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
        report = check(
            args.file, column=args.column, lookup=lookup, suppress=suppress, verified_on=args.verified_on, today=today
        )
    except (OSError, LeadsError) as exc:
        print(f"gtm leads check: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # an unexpected error's message could hold a cell's value: name its type only
        print(f"gtm leads check: unexpected {type(exc).__name__}; nothing was saved", file=sys.stderr)
        return 2
    print(json.dumps(report.to_json(), indent=2) if args.json else render(report))
    # Still advice only, but a script that uploads on success must not go ahead with a row that can't be sent.
    return 1 if blocking(report) else 0
