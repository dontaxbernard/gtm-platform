"""Checks a pull request's description against the template, the diff and the repository (ENTERPRISE_RULES.md,
rule C10).

What it checks: every field and free-text section of the template is filled in and every box is ticked; the
linked issue and council transcript are links or files in the repository; the negative test names a test file
that exists (and is in the diff when code changed); every `shortcut:` the diff adds is listed word for word; a
changed approved answer, a new dependency or action (with its approval date and link), an outbound action (with
how the operator approves it), and a change under the sending or guard code or the stored formats are stated;
and the description itself holds no email address, phone number or banned vendor name.

What it can't check: whether the linked work is good, or whether a test proves what the description says. The
same author writes the description, and an edit after merge is not re-checked.

Standard library only, so the CI job runs it without installing anything.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path

from gtm.safety.anonymize import find_pii

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / ".github" / "pull_request_template.md"

COMMENT = re.compile(r"<!--.*?-->", re.S)
PLACEHOLDER = re.compile(r"<[^<>\n]*>")
BULLET = re.compile(r"^\s*(?:-\s*(?:\[[ xX]\]\s*)?)?")
BOX = re.compile(r"^\s*-\s*\[( |x|X)\]\s*(.*)")
LINK = re.compile(r"https?://[\w-]+(?:\.[\w-]+)+\S*")
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
NONE = re.compile(r"(?:none|n/a|no)\.?\Z", re.I)
SAYS_NONE = re.compile(r"(?:none|n/a)\b", re.I)  # "none" alone, or "none, because ..."
TEST_FILE = re.compile(r"\btests/[\w/.-]+\.py\b")
REPO_FILE = re.compile(r"(?<![\w/.-])(?:[\w.-]+/)+[\w.-]+\.md\b")
# A shortcut is marked in a code comment, or at the start of a docstring line.
SHORTCUT = re.compile(r"(?:#\s*|^\s*)shortcut:\s*(.+)")
GIT_HEADER = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?\Z')
# Files whose added `shortcut:` text is prose or test data about the marker, not a shortcut taken.
NOT_CODE = re.compile(r"(?:\.md|^tests/.*)\Z")
CODE_DIRS = ("gtm/", "hooks/", "scripts/", "cli/", "pull_capture/", "skills/", "agents/")
# A change under these paths must be described, not waved through with "none" (field prefix, paths, what to say).
CLAIMS = (
    ("Outbound actions", ("gtm/sending/", "hooks/", "skills/sending-tool/"), "the sending or guard code changed"),
    (
        "Stored state / config / schema changed",
        ("gtm/core/schemas/", "scripts/migrate", "templates/"),
        "stored formats or templates changed",
    ),
)
RUN = re.compile(r"[a-z0-9]+")


class DescriptionError(ValueError):
    pass


@dataclass
class Diff:
    files: set[str] = field(default_factory=set)
    added: list[tuple[str, str]] = field(default_factory=list)  # (file, added line)


def parse_diff(text: str) -> Diff:
    """Files and added lines of a `git diff`. A file starts only at a `diff --git` line, and a line counts as
    added only inside a hunk, so an added line that looks like a header can't switch files."""
    # shortcut: a path containing " b/" splits wrongly in the git header; revisit if such a path is ever added.
    diff, current, in_hunk = Diff(), "", False
    for line in text.splitlines():
        if m := GIT_HEADER.match(line):
            diff.files.update({m.group(1), m.group(2)})
            current, in_hunk = m.group(2), False
        elif line.startswith("@@") and current:
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            diff.added.append((current, line[1:]))
    return diff


def _clean(line: str) -> str:
    return BULLET.sub("", line).strip()


def template_fields(template: str) -> list[str]:
    """Each line of the template that ends in a colon waiting for an answer is a field, named by its text."""
    labels = []
    for raw in COMMENT.sub("", template).splitlines():
        line = PLACEHOLDER.sub("", _clean(raw)).strip()
        if not raw.lstrip().startswith("#") and line.endswith(":"):
            labels.append(line[:-1].strip())
    return labels


def _sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    name = ""
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = ""
        elif name:
            out[name] += line + "\n"
    return out


def free_text_sections(template: str) -> list[str]:
    """Sections that hold only a comment in the template: the author writes them in their own words."""
    return [n for n, body in _sections(template).items() if not COMMENT.sub("", body).strip()]


def boxes(template: str) -> list[str]:
    """Each checkbox's text up to its first colon or "(CI": the part the author leaves as it is."""
    out = []
    for m in filter(None, map(BOX.match, template.splitlines())):
        out.append(PLACEHOLDER.sub("", m.group(2)).split(" (CI")[0].split(":")[0].strip())
    return out


def fixed_lines(template: str) -> set[str]:
    """The template's own text that is not a field: it ends an answer and is never part of one."""
    return {_clean(line) for line in COMMENT.sub("", template).splitlines()} - {""}


def field_values(body: str, labels: Sequence[str], fixed: AbstractSet[str] = frozenset()) -> dict[str, str]:
    """The answer after each label: the rest of its line plus any lines up to the next label, heading or line of
    the template's own text."""
    values: dict[str, str] = {}
    current: str | None = None
    for line in (_clean(raw) for raw in COMMENT.sub("", body).splitlines()):
        plain = PLACEHOLDER.sub("", line)
        label = next((lb for lb in labels if plain.startswith(lb)), None)
        if label is not None:
            current = label
            values[label] = plain[len(label) :].lstrip(":").strip()
        elif line.startswith("#") or line in fixed:
            current = None
        elif current is not None and line:
            values[current] = f"{values[current]} {line}".strip()
    return {k: PLACEHOLDER.sub("", v).strip() for k, v in values.items()}


def _find(values: dict[str, str], start: str) -> tuple[str, str]:
    for label, value in values.items():
        if label.startswith(start):
            return label, value
    raise DescriptionError(f"the template has no field starting {start!r}")


def banned_names(text: str, banned: dict[str, int]) -> int:
    """How many words in the text, or runs inside longer words, hash to a banned vendor name."""
    hits = 0
    lengths = set(banned.values())
    for run in RUN.findall(text.lower()):
        for n in lengths:
            hits += sum(hashlib.sha256(run[i : i + n].encode()).hexdigest() in banned for i in range(len(run) - n + 1))
    return hits


def _evidence(values: dict[str, str], diff: Diff, repo: Path) -> list[str]:
    problems = []
    linked = _find(values, "Linked issue")
    if not (LINK.search(linked[1]) or "direct owner request" in linked[1].lower()):
        problems.append(f"{linked[0]}: needs a link, or 'direct owner request'")

    transcript = _find(values, "AI review")
    paths = REPO_FILE.findall(transcript[1])
    if not (LINK.search(transcript[1]) or any((repo / p).is_file() for p in paths)):
        problems.append(f"{transcript[0]}: needs a link, or the path of a transcript committed in this repository")

    negative = _find(values, "New logic has at least one negative test")
    named = TEST_FILE.findall(negative[1])
    code_changed = any(f.startswith(CODE_DIRS) for f in diff.files)
    if not named:
        if code_changed or not NONE.match(negative[1]):
            problems.append(f"{negative[0]}: name the test file (tests/....py); 'none' only when no code changed")
    else:
        missing = [t for t in named if not (repo / t).is_file()]
        if missing:
            problems.append(f"{negative[0]}: no such test file: {', '.join(missing)}")
        elif code_changed and not set(named) & diff.files:
            problems.append(f"{negative[0]}: code changed, so name a test file this diff adds or changes")

    listed = " ".join(_find(values, "Shortcuts marked")[1].split())
    for path, line in diff.added:
        m = SHORTCUT.search(line)
        if m and not NOT_CODE.search(path):
            text = " ".join(m.group(1).split())
            if text not in listed:
                problems.append(f"shortcut in {path} not listed word for word: {text}")

    blessed = _find(values, "Approved quality-gate answers")
    if any(f.startswith("quality/cases/") for f in diff.files) and NONE.match(blessed[1]):
        problems.append(f"{blessed[0]}: quality/cases/ changed, so say which answers changed and why")

    dependency = _find(values, "New dependency")
    new_action = any(p.startswith(".github/workflows/") and "uses:" in line for p, line in diff.added)
    if ("requirements.in" in diff.files or new_action) and (
        NONE.match(dependency[1]) or not (LINK.search(dependency[1]) and DATE.search(dependency[1]))
    ):
        problems.append(f"{dependency[0]}: dependencies or actions changed; name each, its approval date and a link")

    for start, prefixes, what in CLAIMS:
        label, value = _find(values, start)
        if NONE.match(value) and any(f.startswith(prefixes) for f in diff.files):
            problems.append(f"{label}: {what}; say what changes, or 'none, because ...'")

    outbound = _find(values, "Outbound actions")
    approval = _find(values, "Every listed action requires operator approval")
    if not SAYS_NONE.match(outbound[1]) and NONE.match(approval[1]):
        problems.append(f"{approval[0]}: say how each outbound action asks the operator first")
    return problems


def check(
    body: str, diff_text: str, template: str, repo: Path = ROOT, banned: dict[str, int] | None = None
) -> list[str]:
    if not body.strip():
        return ["the description is empty: fill in the pull request template"]
    labels = template_fields(template)
    if not labels:
        raise DescriptionError("the template has no fields")
    values = field_values(body, labels, fixed_lines(template))
    problems = [f"missing field: {lb}" for lb in labels if lb not in values]
    problems += [f"not filled in: {lb}" for lb in labels if lb in values and not values[lb]]
    sections = _sections(COMMENT.sub("", body))
    for name in free_text_sections(template):
        if not PLACEHOLDER.sub("", sections.get(name, "")).strip():
            problems.append(f"section not written: {name}")
    ticked = [_clean(m.group(2)) for m in filter(None, map(BOX.match, body.splitlines())) if m.group(1) in "xX"]
    for box in boxes(template):
        if not any(t.startswith(box) for t in ticked):
            problems.append(f"box not ticked: {box}")
    if problems:
        return problems
    problems = _evidence(values, parse_diff(diff_text), repo)
    problems += [f"the description holds an {f.kind} address or number: remove it" for f in find_pii(body)]
    if banned and banned_names(body, banned):
        problems.append("the description names a banned vendor: use the neutral terms")
    return problems


def load_banned(raw: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in re.split(r"[\s,]+", raw.strip().lower()):
        if not item:
            continue
        m = re.fullmatch(r"([0-9a-f]{64}):([1-9][0-9]?)", item)
        if not m:
            raise DescriptionError("banned digests must be <sha256>:<length>")
        out[m.group(1)] = int(m.group(2))
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a pull request description against its template and diff.")
    ap.add_argument("--body", type=Path, required=True, help="file holding the pull request description")
    ap.add_argument("--diff", type=Path, required=True, help="unified diff of the pull request (git diff)")
    ap.add_argument("--template", type=Path, default=TEMPLATE)
    ap.add_argument("--repo", type=Path, default=ROOT, help="checkout of the pull request, for evidence files")
    args = ap.parse_args(argv)
    try:
        banned = load_banned(os.environ.get("GTM_BANNED_DIGESTS", ""))
        if os.environ.get("CI") and not banned:
            raise DescriptionError("GTM_BANNED_DIGESTS is not set, so vendor names can't be checked")
        problems = check(
            args.body.read_text(encoding="utf-8"),
            args.diff.read_text(encoding="utf-8", errors="replace"),
            args.template.read_text(encoding="utf-8"),
            args.repo,
            banned,
        )
    except (OSError, UnicodeDecodeError, DescriptionError) as exc:
        print(f"pull request description: {exc}")
        return 2
    for p in problems:
        print(f"FAIL  {p}")
    print("pull request description: " + (f"{len(problems)} problem(s)" if problems else "OK"))
    return 1 if problems else 0
