"""The guides and runbooks quote real commands: every `gtm <command>`, every script, and every option
quoted with them must exist, so a stressed operator is never sent to a command that fails."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = sorted([*ROOT.glob("docs/*.md"), *ROOT.glob("docs/runbooks/*.md"), ROOT / "README.md"])
CODE = re.compile(r"`([^`\n]+)`")


def _quoted(pattern: str) -> list[tuple[str, str]]:
    out = []
    for doc in DOCS:
        for span in CODE.findall(doc.read_text(encoding="utf-8")):
            for part in re.split(r"\s*(?:&&|;|\|)\s*", span):
                if re.match(pattern, part.strip()):
                    out.append((doc.relative_to(ROOT).as_posix(), part.strip()))
    return out


def _commands() -> dict[str, str]:
    """Command word -> its function, from the CLI's dispatch table (aliases included)."""
    text = (ROOT / "cli" / "gtm").read_text(encoding="utf-8")
    table = text[text.rindex('case "${1:-help}" in') :]
    out = {}
    for words, rest in re.findall(r"^  ([a-z|-]+)\) (.*)$", table, flags=re.M):
        fn = re.search(r"cmd_([a-z_]+)", rest)
        for w in words.split("|"):
            out[w] = fn.group(1) if fn else w
    return out


def _options(command: str) -> set[str]:
    """Options the CLI's own parser accepts for one command (read from its case arms)."""
    text = (ROOT / "cli" / "gtm").read_text(encoding="utf-8")
    m = re.search(rf"^cmd_{command}\(\) \{{\n(.*?)^\}}", text, flags=re.M | re.S)
    body = m.group(1) if m else ""
    return set(re.findall(r"(--[a-z][a-z-]*)", body))


GTM = _quoted(r"gtm [a-z]")


@pytest.mark.parametrize(("doc", "command"), GTM, ids=[f"{d}:{c}" for d, c in GTM])
def test_quoted_gtm_commands_exist(doc: str, command: str) -> None:
    words = command.split()
    commands = _commands()
    assert words[1] in commands, f"{doc}: `{command}` is not a gtm command"
    for opt in [w.split("=")[0] for w in words[2:] if w.startswith("--")]:
        assert opt in _options(commands[words[1]]), f"{doc}: `{command}`: {opt} is not an option"


SCRIPTS = _quoted(r"(?:python3 )?(?:\S*/)?scripts/[a-z_]+\.py")


@pytest.mark.parametrize(("doc", "command"), SCRIPTS, ids=[f"{d}:{c}" for d, c in SCRIPTS])
def test_quoted_scripts_and_options_exist(doc: str, command: str) -> None:
    name = re.search(r"scripts/([a-z_]+\.py)", command)
    assert name, command
    script = ROOT / "scripts" / name.group(1)
    assert script.is_file(), f"{doc}: {script.name} doesn't exist"
    words = command.split()
    sub = [w for w in words[words.index(next(w for w in words if w.endswith(".py"))) + 1 :] if not w.startswith("<")]
    helps = [subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True).stdout]
    if sub and re.fullmatch(r"[a-z][a-z-]*", sub[0]):
        helps.append(
            subprocess.run([sys.executable, str(script), sub[0], "--help"], capture_output=True, text=True).stdout
        )
    for opt in [w.split("=")[0] for w in sub if w.startswith("--")]:
        assert any(opt in h for h in helps), f"{doc}: `{command}`: {opt} is not an option of {script.name}"


def test_docs_quote_commands_at_all() -> None:
    assert len(GTM) > 40 and len(SCRIPTS) > 10
