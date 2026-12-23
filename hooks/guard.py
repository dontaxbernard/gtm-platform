#!/usr/bin/env python3
"""PreToolUse guard for the gtm plugin (spec §6.2, rules G1 to G13).

Fails closed: malformed input or any exception produces a ``deny``; ``hooks.json`` also sets
``onFailure: "block"`` so a crash or timeout blocks the call (deviation D2).

Rules run in order. The first ``deny`` wins; otherwise the first ``ask`` wins; otherwise an
explicit ``allow`` (only G11, sending-tool reads) is returned; otherwise the guard prints ``{}``
and normal Claude Code permissions decide. Returning ``allow`` for everything would skip the
operator's own permission prompts, so the guard never does that.

Every decision, including pass-through, is appended to the audit stream (no tool content).
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common

DENY, ASK, ALLOW, PASS = "deny", "ask", "allow", "pass"

READ_TOOLS = {"Read", "Grep", "Glob", "NotebookRead"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "Monitor"}
# The text fields the rules read, per built-in tool, from Claude Code's tool input types (sdk-tools.d.ts, 2.1.332;
# NotebookRead, MultiEdit and PowerShell are older or Windows-only tools). Monitor takes a command, a ws.url or
# both, and is checked on its own. The first is required. A field that is missing or not text
# is malformed (G0): a rule that skipped it would let the call through unchecked (fail closed).
TEXT_FIELDS: dict[str, tuple[str, ...]] = {
    "Bash": ("command",),
    "PowerShell": ("command",),
    "Read": ("file_path",),
    "NotebookRead": ("notebook_path",),
    "Write": ("file_path", "content"),
    "Edit": ("file_path", "old_string", "new_string"),
    "MultiEdit": ("file_path",),
    "NotebookEdit": ("notebook_path", "new_source"),
    "Grep": ("pattern", "path"),
    "Glob": ("pattern", "path"),
    "WebFetch": ("url",),
    "WebSearch": ("query",),
}
MCP_RESOURCE_TOOLS = {"ReadMcpResourceTool", "ListMcpResourcesTool"}

# G10/G11 (D15): the guard never guesses what a sending-tool call does from its name. Only the tools a
# company workspace declares as reads (`connectors.sending.read_tools` in client.json) run without a
# prompt; every other call asks the operator. Credential and integration surfaces are always denied.
SENDING_ALWAYS_DENY = re.compile(r"api_?keys?|credential|oauth|webhook", re.IGNORECASE)
# A sequence import with compliance flags records the operator's attestation, so the operator approves it.
# Two searches, not one `prefix.*flag` pattern: that restarts at every repeat of the prefix (quadratic).
ATTESTATION_PREFIX = re.compile(r"(?:sending_import\.py|gtm\.sending\.connector|gtm\.connectors\.sending)\b")
ATTESTATION_FLAG = re.compile(r"\s--(?:opt-out|physical-address|suppression)\b")


def attests(command: str) -> bool:
    """True if a compliance flag follows the sequence importer anywhere in the command."""
    m = ATTESTATION_PREFIX.search(command)
    return bool(m and ATTESTATION_FLAG.search(command, m.end()))
AWK = re.compile(r"^(?:awk|gawk|mawk|nawk|busybox)$")
INTERPRETERS = re.compile(r"^(?:python[0-9.]*|node|ruby|perl|deno|bun|bash|sh|zsh|dash|ksh)$")
# Files that decide what the guard allows or how a tool's numbers are read: an edit asks the operator (G5),
# and a shell command can't write them.
# The session's sending key must never be printed, logged or written (G14). `gtm start` keeps it out of the session
# and passes only its fingerprint (audit H4); the reads below are still denied for any key a session ends up with.
KEY_VAR = "GTM_SENDING_KEY"
KEY_FP_VAR = common.KEY_FP_VAR
# The engine commands that fetch the key for Claude Code when it connects the sending tool.
KEY_HELPER_RE = re.compile(r"mcp-headers|sending-server|CLAUDE_CODE_MCP_SERVER_NAME")
# Clearing the environment or dropping the fingerprint is how a command would pass the helper's own check.
# eval whose text holds a substitution or variable: split_shell lifts `$(...)` into its own segment, so the raw
# command is checked before splitting.
EVAL_DYNAMIC_RE = re.compile(r"(?<![\w.-])eval\s+[^;&|\n]*[$`]")
ENV_CLEAR_RE = re.compile(r"(?<![\w-])env\s+(?:-\S*\s+)*(?:-[a-zA-Z]*[iu]|--ignore-environment|--unset)")
# Text bigger than this isn't searched for the key; the call is refused instead (the search is about 0.3 s per MB and
# the hook has 10 s).
MAX_SCAN_BYTES = 8 * 1024 * 1024
KEY_EXPOSURE_RE = re.compile(
    r"GTM_SENDING_KEY"
    r"|/proc/[^\s/]+/environ"  # a process's environment
    r"|(?i:\benvironb?\b)"  # os.environ, os.environb, awk's ENVIRON
    r"|process\.env\b|process\s*\[|\bgetenv\b"  # node, C, python, php
    r"|\bENV\s*[\[{.]|%ENV\b|\$ENV\b|\$_ENV\b"  # ruby, perl, jq, php
    r"|\$\{!"  # bash indirect expansion: ${!GTM_S*}, ${!name}
)
# Option letters after which ps takes a value, so the next word isn't a BSD-style option.
PS_VALUE_OPTIONS = frozenset({"-o", "-O", "-p", "-u", "-U", "-g", "-G", "-t", "-q", "--format", "--pid", "--user"})
# Password stores that print a secret: (command, subcommands that print; empty = every use).
SECRET_READERS: dict[str, frozenset[str]] = {
    "secret-tool": frozenset({"lookup", "search"}),
    "op": frozenset({"read", "item", "inject", "run", "document"}),
    "pass": frozenset(),
    "gopass": frozenset(),
    "vault": frozenset({"read", "kv"}),
    "bw": frozenset({"get"}),
    "keyctl": frozenset({"print", "pipe", "read"}),
    "kwallet-query": frozenset(),
}
TEST_CLOCK_RE = re.compile(r"GTM_TEST_")
ENV_DUMP_COMMANDS = {"env", "printenv"}
# Words that run the next word as the command; `env` is not one here, because `env` alone lists the environment.
ENV_WRAPPERS = {"command", "builtin", "exec", "sudo", "doas", "nohup", "nice", "time", "xargs", "busybox", "stdbuf"}
# Compared in lower case: macOS disks ignore case, so "Client.json" is client.json (audit H3).
CONTROL_FILES = frozenset({".mcp.json", "codeowners", "client.json", "connectors/sending.json"})
# Each other channel's mapping of the sending tool's numbers: connectors/sending-linkedin.json.
CHANNEL_ADAPTER_RE = re.compile(r"connectors/sending-[^/]*\.json\Z")
# Folders whose files decide what runs or what is checked: settings, CI, git itself and the pre-commit check.
AUDIT_DIR_REASON = "audit/ is the company's audit log, written only by the gtm hooks (no one edits it, even with a yes)"
# `gtm audit --accept` (or audit_log.py) turns problems into warnings: the operator does that in their own terminal.
AUDIT_ACCEPT_RE = re.compile(r"(?s)audit.*--acc")
CONTROL_DIRS = frozenset({".claude", ".github", ".git", ".githooks"})

NETWORK_TOOLS = {
    "curl",
    "wget",
    "nc",
    "ncat",
    "netcat",
    "ssh",
    "scp",
    "sftp",
    "telnet",
    "ftp",
    "http",
    "https",
    "xh",
    "aria2c",
    "socat",
    # Name lookups carry data out in the name asked for; text browsers fetch pages (audit M2).
    "nslookup",
    "dig",
    "host",
    "drill",
    "lynx",
    "w3m",
    "links",
    "elinks",
}
# openssl subcommands that open a connection.
OPENSSL_NETWORK = {"s_client", "s_server", "s_time", "ocsp"}
# Inline interpreter code that opens a connection (audit M2).
CODE_NETWORK_HINTS = re.compile(
    r"urllib|urlopen|\bsocket\b|\brequests\b|http\.client|httpx|aiohttp|(?<![\w.])fetch\s*\(|XMLHttpRequest"
    r"|Net::HTTP|LWP|IO::Socket|open-uri|net/http|\bhttps?\.(?:get|request)\b|/dev/(?:tcp|udp)/"
)
# Package managers that download and run code: (command, subcommands that do; empty = every use) (audit M2).
PACKAGE_RUNNERS: dict[str, frozenset[str]] = {
    "pip": frozenset(),
    "pip3": frozenset(),
    "pipx": frozenset(),
    "uvx": frozenset(),
    "npx": frozenset(),
    "bunx": frozenset(),
    "uv": frozenset({"pip", "tool", "run", "add", "sync"}),
    "npm": frozenset({"install", "i", "ci", "add", "exec", "x", "create", "init", "update"}),
    "pnpm": frozenset({"install", "i", "add", "dlx", "exec", "create", "update"}),
    "yarn": frozenset({"install", "add", "dlx", "create", "up"}),
    "bun": frozenset({"install", "i", "add", "x", "create"}),
    "gem": frozenset({"install"}),
    "brew": frozenset({"install", "reinstall", "upgrade", "tap"}),
    "cargo": frozenset({"install"}),
    "go": frozenset({"install", "get", "run"}),
}
# Programs that write files the command line doesn't name: archives and patches (audit M1).
UNNAMED_WRITERS = {"patch", "unzip", "cpio", "7z", "7za", "ar"}
GLOB_CHARS = re.compile(r"[*?\[{]")
WRITE_COMMANDS = {
    "tee",
    "cp",
    "mv",
    "rm",
    "rmdir",
    "dd",
    "truncate",
    "touch",
    "mkdir",
    "ln",
    "chmod",
    "chown",
    "install",
    "rsync",
    "shred",
    "unlink",
    "ditto",
    # Editors write the files they are given (audit M1).
    "vim",
    "vi",
    "nvim",
    "view",
    "ed",
    "ex",
    "nano",
    "pico",
    "emacs",
    "micro",
    "joe",
}
PREFIX_COMMANDS = {"sudo", "env", "time", "nohup", "nice", "command", "builtin", "exec", "xargs"}
CODE_WRITE_HINTS = re.compile(
    r"open\([^)]*['\"][wax+]|\.write|write_text|write_bytes|writeFile|appendFile|unlink|"
    r"rmtree|remove\(|rename\(|replace\(|copyfile|copy2|os\.system|subprocess|child_process|"
    r"fs\.rm|mkdir"
)
SAFE_DEVICE_PATHS = ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/tty")
# `<>` opens a file for reading and writing, so it counts as a write.
REDIRECT_RE = re.compile(r"^\d*(?:>>?|>\||&>>?|>&|<>)\Z")
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "|&", ";;", "\n"}


@dataclass
class Decision:
    kind: str
    rule: str
    reason: str = ""


@dataclass
class Ctx:
    payload: dict[str, Any]
    tool: str
    tool_input: dict[str, Any]
    root: str
    cwd: str
    plugin_root: str
    mode: str
    client: dict[str, Any] | None
    config: dict[str, Any]
    _denylist: list[str] | None = field(default=None, repr=False)

    @property
    def client_id(self) -> str | None:
        return self.client.get("id") if self.client else None

    def rel(self, path: str) -> str | None:
        """Path relative to the workspace root, or None if outside it."""
        if not common.is_within(path, self.root):
            return None
        rel = os.path.relpath(path, self.root)
        return "" if rel == "." else rel.replace(os.sep, "/")

    def denylist(self) -> list[str]:
        if self._denylist is None:
            self._denylist = load_denylist(self.root)
        return self._denylist


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def load_denylist(root: str) -> list[str]:
    """Client identifiers for G7: the registry, each checked-out client.json, CLIENT_DENYLIST."""
    terms: set[str] = set()

    def add_client(entry: Any) -> None:
        if not isinstance(entry, Mapping):
            return
        for key in ("id", "display_name"):
            if isinstance(entry.get(key), str):
                terms.add(entry[key])
        for key in ("aliases", "domains"):
            for value in common.as_list(entry.get(key)):
                if isinstance(value, str):
                    terms.add(value)

    registry = common.load_json_or(os.path.join(root, "registry", "clients.json"), None)
    entries = registry.get("clients", []) if isinstance(registry, Mapping) else registry
    for entry in common.as_list(entries):
        add_client(entry)
    clients_dir = os.path.join(root, "clients")
    try:
        names = sorted(os.listdir(clients_dir))
    except OSError:
        names = []
    for name in names:
        add_client(common.load_json_or(os.path.join(clients_dir, name, "client.json"), None))
    for value in re.split(r"[,\n]", os.environ.get("CLIENT_DENYLIST", "")):
        if value.strip():
            terms.add(value.strip())
    return sorted({t for t in terms if len(t.strip()) >= 3}, key=str.lower)


def find_identifiers(text: str, terms: Iterable[str]) -> list[str]:
    """Terms found in `text`, look-alike spellings included ("N0rthwind", a Greek "Nοrthwind"). Ids like
    "acme-health" also show up as "acme health" or "acmehealth"."""
    hits = []
    for term in terms:
        pattern = r"(?<![\w-])" + common.lookalike_pattern(term, r"[\s_-]?") + r"(?![\w-])"
        if any(common.counts_as_match(m.group(), term) for m in re.finditer(pattern, text, re.IGNORECASE)):
            hits.append(term)
    return hits


def host_allowed(host: str, domains: Iterable[str]) -> bool:
    host = host.lower().rstrip(".")
    for domain in domains:
        d = str(domain).lower().lstrip("*.").rstrip(".")
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


def written_texts(tool: str, ti: Mapping[str, Any]) -> list[str]:
    """New text a write tool would put on disk."""
    if tool == "Write":
        return [str(ti.get("content") or "")]
    if tool == "Edit":
        return [str(ti.get("new_string") or "")]
    if tool == "MultiEdit":
        return [str(e.get("new_string") or "") for e in common.as_list(ti.get("edits")) if isinstance(e, Mapping)]
    if tool == "NotebookEdit":
        return [str(ti.get("new_source") or "")]
    return []


def target_path(tool: str, ti: Mapping[str, Any]) -> str | None:
    if tool in {"NotebookEdit", "NotebookRead"}:
        return common.first_str([ti.get("notebook_path")])
    if tool in {"Grep", "Glob"}:
        return common.first_str([ti.get("path")])
    return common.first_str([ti.get("file_path"), ti.get("path")])


# --- G4 helpers: computed fields -------------------------------------------------------
def computed_fields(text: str) -> tuple[str | None, str | None]:
    """Return (results block, prereg_hash value) as text, None when absent or null."""
    results: list[str] | None = None
    in_results = False
    prereg_hash: str | None = None
    for line in text.splitlines():
        if in_results and results is not None:
            if line.startswith((" ", "\t")) or not line.strip():
                results.append(line.rstrip())
                continue
            in_results = False
        m = re.match(r"^results\s*:(.*)$", line)
        if m and results is None:
            results = [m.group(1).strip()]
            in_results = True
            continue
        # strip() instead of `\s*(.*?)\s*$`, which backtracks quadratically on long runs of spaces
        m = re.match(r"^\s*prereg_hash\s*:(.*)$", line)
        if m:
            prereg_hash = m.group(1).strip().strip("'\"") or None
    block: str | None = None
    if results is not None:
        block = "\n".join(results).strip()
        if block in {"", "null", "~", "{}"}:
            block = None
    if prereg_hash in {"null", "~"}:
        prereg_hash = None
    return block, prereg_hash


def simulate_edit(tool: str, ti: Mapping[str, Any], current: str) -> str | None:
    """Apply an Edit/MultiEdit in memory; None if it cannot be simulated."""
    edits = [ti] if tool == "Edit" else [e for e in common.as_list(ti.get("edits")) if isinstance(e, Mapping)]
    text = current
    for edit in edits:
        old = str(edit.get("old_string") or "")
        new = str(edit.get("new_string") or "")
        if not old or old not in text:
            return None
        text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
    return text


# ---------------------------------------------------------------------------
# Bash analysis (G8). Heuristic by design; repository access, branch protection and CI are
# the enforced backstops (SECURITY.md).
# shortcut: a list of known commands and patterns, a guard against mistakes and common tricks rather than a boundary
# (the session runs as the operator's own user, who can read the keychain); revisit if the key moves behind a separate
# user or a broker that never hands it out.
# ---------------------------------------------------------------------------
@dataclass
class Segment:
    words: list[str]
    redirect_out: list[str]
    redirect_in: list[str]
    base: str


def split_shell(command: str, cwd: str) -> list[Segment]:
    """Split a command line into simple commands; raises ValueError on unparseable input."""
    text = command.replace("$(", " ; ").replace("<(", " ; ").replace(">(", " ; ").replace("`", " ; ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    tokens: list[str] = []
    for tok in lexer:
        tokens.extend(["\n"] if tok == "\n" else [tok])
    # shlex keeps newlines inside tokens when whitespace excludes "\n"; split them out.
    flat: list[str] = []
    for tok in tokens:
        if "\n" in tok and tok != "\n":
            parts = tok.split("\n")
            for i, part in enumerate(parts):
                if part:
                    flat.append(part)
                if i < len(parts) - 1:
                    flat.append("\n")
        else:
            flat.append(tok)

    segments: list[Segment] = []
    base = cwd
    cur = Segment([], [], [], base)
    i = 0
    while i < len(flat):
        tok = flat[i]
        if tok in SEPARATORS:
            if cur.words or cur.redirect_out or cur.redirect_in:
                segments.append(cur)
                base = _next_base(cur, base)
            cur = Segment([], [], [], base)
        elif REDIRECT_RE.match(tok) or tok in {">", ">>"}:
            if i + 1 < len(flat) and flat[i + 1] not in SEPARATORS:
                target = flat[i + 1]
                # `>&2` and `>&-` copy or close a file descriptor; `>& file` writes the file (shlex splits off the &).
                if not (tok.endswith(">&") and (target.isdigit() or target == "-")):
                    cur.redirect_out.append(target)
                i += 1
        elif tok in {"<", "<<", "<<<"}:
            if i + 1 < len(flat) and flat[i + 1] not in SEPARATORS:
                if tok == "<":
                    cur.redirect_in.append(flat[i + 1])
                i += 1
        elif tok.isdigit() and i + 1 < len(flat) and flat[i + 1] in {">", ">>", "<", "<>"}:
            pass  # file descriptor number before a redirect
        else:
            cur.words.append(tok)
        i += 1
    if cur.words or cur.redirect_out or cur.redirect_in:
        segments.append(cur)
    return segments


def _next_base(seg: Segment, base: str) -> str:
    words = strip_prefix(seg.words)
    if words and words[0] == "cd" and len(words) > 1:
        return common.canon(os.path.expandvars(words[1]), base)
    return base


def strip_prefix(words: list[str]) -> list[str]:
    out = list(words)
    while out and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", out[0]):
        out.pop(0)
    while out and os.path.basename(out[0]) in PREFIX_COMMANDS:
        out.pop(0)
        while out and (out[0].startswith("-") or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", out[0])):
            out.pop(0)
    return out


def path_candidates(word: str) -> list[str]:
    """Strings inside a shell word that could be filesystem paths."""
    if "://" in word:
        return []
    values = [word]
    if word.startswith("-") and "=" in word:
        values = [word.split("=", 1)[1]]
    elif re.match(r"^-[A-Za-z][/~.]", word):
        values = [word[2:]]  # attached short-option value, e.g. -o/tmp/x or -C../other
    elif word.startswith("-"):
        return []
    elif "=" in word and not word.startswith(("/", ".", "~")):
        key, _, value = word.partition("=")
        if re.fullmatch(r"[\w.-]+", key):
            values = [value]
    return [v for v in values if v]


def looks_like_path(value: str) -> bool:
    return value.startswith(("/", "~", "./", "../")) or "/" in value or value in {".", ".."}


GIT_HOOK_SKIPPING = {"commit", "merge", "push", "rebase", "cherry-pick", "revert", "am", "pull"}


def skips_git_hooks(args: list[str]) -> bool:
    """`git ... --no-verify`, `git commit -n`, or a command that points git's hooks elsewhere."""
    if any("hookspath" in a.lower() for a in args):
        return True  # git -c core.hooksPath=..., git config core.hooksPath ...
    words = [a for a in args if not a.startswith("-")]
    sub = next((w for w in words if w in GIT_HOOK_SKIPPING), None)
    if sub is None:
        return False
    after = args[args.index(sub) + 1 :]
    if "--no-verify" in after:
        return True
    if sub == "commit":
        skip = False
        for a in after:
            if skip:  # the value of -m, -F, -c, -C, -t or --message etc.
                skip = False
                continue
            if a == "--":
                break
            if a in {"--message", "--file", "--reuse-message", "--reedit-message", "--template", "--author"}:
                skip = True
            elif re.fullmatch(r"-[a-zA-Z]+", a):
                letters = a[1:]
                cut = min((letters.index(c) for c in "mFcCt" if c in letters), default=len(letters))
                if "n" in letters[:cut]:
                    return True  # -n is --no-verify; letters after -m and friends are that option's value
                skip = cut == len(letters) - 1  # the option ends the cluster, so its value is the next word
    return False


def git_rewinds(args: list[str]) -> str | None:
    """The git subcommand when it can throw away uncommitted changes across the workspace, else None."""
    sub, rest = (args[0], args[1:]) if args else ("", [])
    if sub == "reset" and {"--hard", "--merge", "--keep"} & set(rest):
        return "reset"
    if sub == "stash" and (not rest or rest[0] not in {"list", "show"}):
        return "stash"
    if sub == "clean" and not {"-n", "--dry-run"} & set(rest):
        return "clean"
    if sub in {"checkout", "switch", "restore"} and {"-f", "--force", ".", ":/", "--", "--worktree", "-W"} & set(rest):
        return sub
    return None


def edits_in_place(name: str, args: list[str]) -> bool:
    """sed -i / -Ei / --in-place=.bak, perl -pi / -i.bak, awk -i inplace (audit M1)."""
    if name == "sed":
        options = args[: args.index("--")] if "--" in args else args
        return any(a.startswith("--in-place") or re.fullmatch(r"-[a-zA-Z]*i.*", a) for a in options)
    if name == "perl":
        for a in args:
            m = re.fullmatch(r"-([a-zA-Z0-9]+.*)", a)
            if m:
                letters = m.group(1)
                cut = min((letters.index(c) for c in "eEMmIdDxCF" if c in letters), default=len(letters))
                if "i" in letters[:cut]:
                    return True
        return False
    return bool(AWK.match(name)) and any("inplace" in a for a in args)


def writes_unnamed_files(name: str, args: list[str]) -> str:
    """Why a command writes files its arguments don't name (archives, patches, find -delete), or ""."""
    first = args[0] if args else ""
    if name in UNNAMED_WRITERS and not (name == "unzip" and {"-l", "-t", "-v", "-Z"} & set(args)):
        return f"{name} command writes files named inside its input"
    if name in {"tar", "bsdtar", "gtar"} and (
        any(a in {"--extract", "--get"} or a.startswith("--extract") for a in args)
        or re.fullmatch(r"[A-Za-z]*x[A-Za-z]*", first)  # old style: tar xf
        or any(re.fullmatch(r"-[A-Za-z]*x[A-Za-z]*", a) for a in args)  # -xf, -C . -xf, -f x.tar -x
    ):
        return "archive extraction writes files named inside the archive"
    if name == "git" and args[:1] in (["apply"], ["am"]):
        return "git command applies a patch, which writes files named inside it"
    if name == "find" and {"-delete", "-fprint", "-fprint0", "-fprintf", "-fls"} & set(args):
        return "find command deletes or writes the files it finds"
    return ""


def glob_protected(ctx: Ctx, raw: str, base: str) -> str | None:
    """Why a wildcard path, or a folder on its way, already matches a protected file or a path outside the
    workspace ("snap*/a.json" reaches snapshots/), or None."""
    parts = common.canon(os.path.expandvars(raw), base).split("/")
    for depth in range(2, len(parts) + 1):
        if not GLOB_CHARS.search(parts[depth - 1]):
            continue
        for path in sorted(glob.glob("/".join(parts[:depth]))):
            rel = ctx.rel(path)
            why = f"it matches {path}, outside the workspace" if rel is None else bash_protected(ctx, rel)
            if why:
                return why
    return None


def _control_file(rel: str) -> bool:
    """True for a control file, given its path in lower case."""
    return rel in CONTROL_FILES or rel.rsplit("/", 1)[-1] == "claude.md" or bool(CHANNEL_ADAPTER_RE.match(rel))


def bash_protected(ctx: Ctx, rel: str) -> str | None:
    """Return why ``rel`` must not be written by a shell command, or None. Case is ignored (macOS disks)."""
    rel = rel.lower()
    top = rel.split("/", 1)[0]
    name = rel.rsplit("/", 1)[-1]
    if name == "index.json":
        return "index.json is generated by scripts/build_index.py"
    if top == "snapshots":
        return "snapshots/ is written only by scripts/snapshot.py"
    if ctx.mode == common.MODE_CLIENT and top == common.COMPANY_AUDIT_DIR:
        return AUDIT_DIR_REASON
    if top in CONTROL_DIRS or _control_file(rel):
        return f"{top if top in CONTROL_DIRS else rel} is a protected control file"
    if rel == "connectors":  # copying into it, moving or deleting it changes the mappings without naming one
        return "connectors/ holds the control files that map the sending tool's numbers; name the one file you mean"
    if ctx.mode == common.MODE_CLIENT and top == "shared":
        return "shared/ is a read-only copy of the shared brain"
    if ctx.mode == common.MODE_REVIEW and top == "clients":
        return "clients/ is read-only client data"
    if ctx.mode == common.MODE_REVIEW and top == "shared":
        return "shared-brain files must be written with Write/Edit so the identity check (G7) runs"
    return None


def analyze_bash(ctx: Ctx, command: str, depth: int = 0, base: str | None = None) -> Decision | None:
    review = ctx.mode == common.MODE_REVIEW
    if depth > 4:
        return Decision(DENY if review else ASK, "G8", "Shell command nests too deeply to inspect.")
    try:
        segments = split_shell(command, base or ctx.cwd)
    except ValueError as exc:
        return Decision(DENY if review else ASK, "G8", f"Shell command could not be parsed safely ({exc}).")
    asks: list[Decision] = []
    if ctx.mode == common.MODE_CLIENT and AUDIT_ACCEPT_RE.search(re.sub(r"[\"'\\]", "", command)):
        return Decision(
            DENY,
            "G4",
            f"{AUDIT_DIR_REASON}. Accepting its problems (gtm audit --accept) is for the operator, in their own "
            "terminal.",
        )
    if EVAL_DYNAMIC_RE.search(command):
        asks.append(
            Decision(
                DENY if review else ASK,
                "G8",
                "eval runs a command built at run time, so the guard can't read it. Write the command out.",
            )
        )
    for seg in segments:
        if any(KEY_HELPER_RE.search(w) for w in seg.words):
            return Decision(
                DENY,
                "G14",
                "gtm mcp-headers and gtm sending-server fetch the sending key; only Claude Code runs them, when it "
                "connects the sending tool.",
            )
        words = strip_prefix(seg.words)
        name = os.path.basename(words[0]) if words else ""
        args = words[1:]
        writes = name in WRITE_COMMANDS or edits_in_place(name, args)
        if name == "git" and args and args[0] in {"rm", "mv", "restore", "clean", "checkout", "apply", "am"}:
            writes = True
        rewinds = git_rewinds(args) if name == "git" and ctx.mode == common.MODE_CLIENT else None
        if rewinds:
            asks.append(
                Decision(
                    DENY if review else ASK,
                    "G8",
                    f"git {rewinds} can undo work not yet committed, the company's audit lines (audit/) included. "
                    "Confirm first, and run gtm start afterwards so the log is committed.",
                )
            )
        unnamed = writes_unnamed_files(name, args)
        if unnamed:
            asks.append(
                Decision(
                    DENY if review else ASK,
                    "G8",
                    f"This {unnamed}, so the guard can't check them against protected files. Confirm first.",
                )
            )

        # Paths: outside the workspace, or protected write targets.
        checks: list[tuple[str, bool]] = [(w, writes) for w in args]
        checks += [(t, True) for t in seg.redirect_out]
        checks += [(t, False) for t in seg.redirect_in]
        if name == "dd":
            checks = [(a.split("=", 1)[1], a.startswith("of=")) for a in args if a.startswith(("if=", "of="))]
        if name == "cd":
            checks = [(a, False) for a in args[:1]]
        for word, is_write in checks:
            for raw in path_candidates(word):
                if (is_write or name == "cd") and GLOB_CHARS.search(raw):
                    why = glob_protected(ctx, raw, seg.base)
                    if why:
                        return Decision(DENY, "G8", f"Shell command would modify '{raw}': {why}.")
                    asks.append(
                        Decision(
                            DENY if review else ASK,
                            "G8",
                            f"Wildcards in '{raw}' decide which files change, so the guard can't check them. "
                            "Write the path out.",
                        )
                    )
                    continue
                expanded = os.path.expandvars(raw)
                if "$" in expanded:
                    if looks_like_path(raw) or is_write:
                        return_kind = DENY if review else ASK
                        asks.append(Decision(return_kind, "G8", f"Unresolved shell variable in path '{raw}'."))
                    continue
                if not (looks_like_path(expanded) or is_write):
                    continue
                path = common.canon(expanded, seg.base)
                if path.startswith(SAFE_DEVICE_PATHS) or path.startswith("/dev/fd/"):
                    continue
                rel = ctx.rel(path)
                if rel is None:
                    if common.is_within(path, ctx.plugin_root) and not is_write:
                        continue
                    return Decision(DENY, "G8", f"Shell command references a path outside the workspace: {path}")
                if is_write:
                    why = bash_protected(ctx, rel)
                    if why:
                        return Decision(DENY, "G8", f"Shell command would modify '{rel}': {why}.")

        # Nested shells: analyze the command string itself.
        if name in {"bash", "sh", "zsh", "dash", "ksh"} and "-c" in args:
            idx = args.index("-c")
            if idx + 1 < len(args):
                nested = analyze_bash(ctx, args[idx + 1], depth + 1, seg.base)
                if nested and nested.kind == DENY:
                    return nested
                if nested:
                    asks.append(nested)
        if name == "eval" and args:
            nested = analyze_bash(ctx, " ".join(args), depth + 1, seg.base)
            if nested and nested.kind == DENY:
                return nested
            if nested:
                asks.append(nested)

        # A command word held in a variable can't be read (D24).
        if words and "$" in words[0]:
            asks.append(
                Decision(
                    DENY if review else ASK,
                    "G8",
                    f"The command to run is held in a shell variable ({words[0]}), so the guard can't read it. "
                    "Write the command out in full.",
                )
            )

        # Listing the environment would print the sending key (G14).
        cw = list(seg.words)
        while cw and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", cw[0]):
            cw.pop(0)  # leading assignments only; `export A=1` keeps its argument
        while cw and os.path.basename(cw[0]) in ENV_WRAPPERS:  # `command env`, `sudo -E printenv` (audit H4)
            cw.pop(0)
            while cw and (cw[0].startswith("-") or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*|\d+", cw[0])):
                cw.pop(0)
        first_cw = os.path.basename(cw[0]) if cw else ""
        rest_cw = [w for w in cw[1:] if not w.startswith("-") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w)]
        if (
            (first_cw in ENV_DUMP_COMMANDS and not rest_cw)
            or (first_cw == "printenv")
            or (first_cw == "set" and not cw[1:])
            or (first_cw == "export" and (not cw[1:] or cw[1:] == ["-p"]))
            or (first_cw in {"declare", "typeset"} and cw[1:] and all(w.startswith("-") for w in cw[1:]))
            or (first_cw == "compgen" and {"-e", "-v"} & set(cw[1:]))
            or (first_cw == "ps" and ps_shows_environment(cw[1:]))
            or (first_cw in {"jq", "gojq", "jaq", "yq"} and any(re.search(r"(?<![.\w])env\b", w) for w in cw[1:]))
        ):
            return Decision(
                DENY,
                "G14",
                "Listing environment variables would print the sending key. Ask for the one value you need.",
            )
        if reads_secret_store(first_cw, cw[1:]):
            return Decision(
                DENY,
                "G14",
                f"`{first_cw}` would print a stored secret. Keys are loaded by `gtm start`, never read in a session.",
            )

        # Leaving the workspace without a path the guard can follow (D24).
        assigned = {w.split("=", 1)[0] for w in seg.words if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w)}
        if assigned & {"HOME", "CDPATH", "OLDPWD", "PWD"}:
            return Decision(
                DENY,
                "G8",
                f"Setting {', '.join(sorted(assigned & {'HOME', 'CDPATH', 'OLDPWD', 'PWD'}))} "
                "changes where paths lead; the guard can't follow it.",
            )
        cd_target = next((a for a in args if a == "-" or not a.startswith("-")), None) if name == "cd" else None
        if (name == "cd" and cd_target in {None, "", "~", "-"}) or name in {"pushd", "popd"}:
            return Decision(
                DENY, "G8", f"'{' '.join([name, *args[:1]])}' leaves the workspace; cd to a path inside it."
            )

        # Programs the guard can't read: only the plugin's own scripts run unprompted (D24).
        # Only client and review modes get here: platform mode passes before any rule runs.
        first = words[0] if words else ""
        inline = bool({"-c", "-e", "--eval", "-p"} & set(args))
        info_only = bool(args) and all(a in {"--version", "-V", "--help", "-h"} for a in args)
        reason = ""
        if name == "find" and {"-exec", "-execdir", "-ok", "-okdir"} & set(args):
            reason = "runs another command for each file found (find -exec)"
        elif AWK.match(name) and ("-f" in args or any(re.search(r"[>|]|system|getline", a) for a in args)):
            reason = "runs an awk program that writes files or runs commands"
        elif INTERPRETERS.match(name) and not inline and not info_only:
            rest = list(args)
            while rest and rest[0].startswith("-") and rest[0] != "-":
                rest = rest[2:] if rest[0] in {"-X", "-W"} else rest[1:]
            script = rest[0] if rest and rest[0] != "-" else ""
            if "-m" in args or not script:
                reason = "runs code the guard can't read (a module or code from standard input)"
            else:
                path = common.canon(os.path.expandvars(script), seg.base)
                if not common.is_within(path, ctx.plugin_root):
                    reason = f"runs a program that isn't one of the platform's scripts ({script})"
        elif name in {"source", "."}:
            script = args[0] if args else ""
            path = common.canon(os.path.expandvars(script), seg.base)
            if not script or not common.is_within(path, ctx.plugin_root):
                reason = f"runs a file's commands in this shell ({name} {script})".replace(" )", ")")
        elif "/" in first and not INTERPRETERS.match(name):
            path = common.canon(os.path.expandvars(first), seg.base)
            if ctx.rel(path) is not None:
                reason = f"runs a program from the workspace ({ctx.rel(path)})"
        if reason:
            asks.append(Decision(DENY if review else ASK, "G8", f"This {reason}. Confirm with the operator."))

        # Retiring a snapshot takes its numbers out of every test, and the usual reason a pull looks lower is that
        # the new pull is partial, not that the stored one is wrong: the operator says yes first (stress trial 2, #7).
        if any(
            os.path.basename(w) == "snapshot.py" and words[i + 1 : i + 2] == ["retire"] for i, w in enumerate(words)
        ):
            asks.append(
                Decision(
                    DENY if review else ASK,
                    "G8",
                    "Retiring a snapshot takes its numbers out of every test. A lower pull is usually a partial one,"
                    " not a wrong snapshot: confirm with the operator which snapshot is wrong.",
                )
            )

        # Inline code that opens a connection, and package managers that fetch and run code (audit M2).
        inline_code = name.startswith(("python", "node", "ruby", "perl", "deno", "bun", "php")) and any(
            a in {"-c", "-e", "-r", "--eval", "-p"} for a in args
        )
        if inline_code and CODE_NETWORK_HINTS.search(" ".join(args)):
            return Decision(DENY, "G8", "Inline code that opens a network connection could send data out.")
        runner = re.sub(r"(?<=pip)[0-9.]+\Z", "", name)  # pip3.12 is pip
        if runner in PACKAGE_RUNNERS and (
            not PACKAGE_RUNNERS[runner] or (args[:1] and args[0] in PACKAGE_RUNNERS[runner])
        ):
            asks.append(
                Decision(
                    DENY if review else ASK,
                    "G8",
                    f"{name} {' '.join(args[:1])} downloads or runs a package. Confirm with the operator.".replace(
                        "  ", " "
                    ),
                )
            )

        # Inline interpreters that write files.
        if name.startswith(("python", "node", "ruby", "perl", "deno", "bun")) and any(
            a in {"-c", "-e", "--eval", "-p"} for a in args
        ):
            code = " ".join(args)
            if CODE_WRITE_HINTS.search(code):
                for literal in re.findall(r"['\"]([^'\"]+)['\"]", code):
                    if looks_like_path(literal):
                        path = common.canon(os.path.expandvars(literal), seg.base)
                        rel = ctx.rel(path)
                        if rel is None and not path.startswith(SAFE_DEVICE_PATHS):
                            return Decision(DENY, "G8", f"Inline code references a path outside the workspace: {path}")
                        if rel is not None and bash_protected(ctx, rel):
                            return Decision(
                                DENY, "G8", f"Inline code would modify '{rel}': {bash_protected(ctx, rel)}."
                            )
                asks.append(
                    Decision(
                        DENY if review else ASK,
                        "G8",
                        "Inline interpreter code that writes files. Prefer a script under scripts/ or the Write tool.",
                    )
                )

        # Skipping the pre-commit check: it validates every entry and is the backstop behind this guard.
        hook_vars = {w.split("=", 1)[0] for w in seg.words if "=" in w}
        if any(v.startswith("GIT_CONFIG_") for v in hook_vars) or (name == "git" and hook_vars & {"HUSKY", "SKIP"}):
            return Decision(
                DENY,
                "G8",
                "GIT_CONFIG_*, HUSKY and SKIP settings can switch the pre-commit check off; commit without them.",
            )
        if name == "git" and skips_git_hooks(args):
            return Decision(
                DENY,
                "G8",
                "Commits must run the workspace's pre-commit check (gtm validate): drop --no-verify / -n "
                "and don't change core.hooksPath.",
            )

        # git push / gh.
        if name == "git" and "push" in args:
            if review:
                return Decision(DENY, "G8", "git push is not allowed in review mode; the workflow opens the PR.")
            asks.append(Decision(ASK, "G8", "git push publishes commits to the remote. Confirm with the operator."))
        if name == "gh":
            if review:
                return Decision(DENY, "G8", "gh is not allowed in review mode; the workflow opens the PR.")
            if args[:1] == ["repo"]:
                asks.append(Decision(ASK, "G8", "gh repo changes repositories on GitHub. Confirm with the operator."))
            elif args[:1] == ["gist"] or (
                args[:1] in (["issue"], ["pr"], ["release"])
                and bool({"create", "comment", "edit", "upload", "review"} & set(args[1:2]))
            ):
                asks.append(
                    Decision(ASK, "G8", f"gh {' '.join(args[:2])} posts content to GitHub. Confirm with the operator.")
                )
            elif args[:1] == ["api"] and any(
                re.fullmatch(r"(?:-X|--method)=?(POST|PUT|PATCH|DELETE)?", a, re.IGNORECASE) for a in args
            ):
                asks.append(Decision(ASK, "G8", "gh api with a write method. Confirm with the operator."))

        # Network tools.
        if name == "openssl" and args[:1] and args[0] in OPENSSL_NETWORK:
            return Decision(DENY, "G8", f"openssl {args[0]} opens a network connection to a host not on the allowlist.")
        if name in NETWORK_TOOLS:
            decision = analyze_network(ctx, name, args)  # deny or None: the network is never an ask
            if decision:
                return decision
    for d in asks:
        if d.kind == DENY:
            return d
    return asks[0] if asks else None


def analyze_network(ctx: Ctx, name: str, args: list[str]) -> Decision | None:
    domains = common.as_list(ctx.config.get("webfetch_allowed_domains"))
    if name in {"curl", "wget", "http", "https", "xh", "aria2c"}:
        joined = " ".join(args)
        if re.search(r"(?:^|\s)(?:-X|--request)\s*(?:=\s*)?(?:POST|PUT|PATCH|DELETE)\b", joined, re.IGNORECASE) or any(
            a in {"-d", "-F", "-T", "--form", "--upload-file", "--json", "--post-data", "--post-file"}
            or a.startswith(("--data", "-d", "--form=", "--json=", "--post-data=", "--post-file="))
            for a in args
        ):
            return Decision(
                DENY, "G8", f"{name} with a request body or write method could send data out of the workspace."
            )
        hosts = []
        for a in args:
            if a.startswith("-"):
                continue
            target = a if "://" in a else ("http://" + a if re.match(r"^[\w.-]+\.[A-Za-z]{2,}(?:[:/]|$)", a) else "")
            if target:
                host = urlparse(target).hostname
                if host:
                    hosts.append(host)
        unknown = [h for h in hosts if not host_allowed(h, domains)]
        if unknown or not hosts:
            return Decision(
                DENY,
                "G8",
                f"{name} to a host that is not on webfetch_allowed_domains: {', '.join(unknown) or 'unknown'}",
            )
        return None
    return Decision(DENY, "G8", f"{name} opens a network connection to a host that is not on the allowlist.")


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------
def rule_g1_paths(ctx: Ctx) -> Decision | None:
    if ctx.tool not in READ_TOOLS | WRITE_TOOLS:
        return None
    raw = target_path(ctx.tool, ctx.tool_input)
    candidates = [raw] if raw else []
    if ctx.tool == "Glob":
        pattern = ctx.tool_input.get("pattern")
        if isinstance(pattern, str) and (pattern.startswith(("/", "~")) or ".." in pattern.split("/")):
            candidates.append(pattern.split("*", 1)[0] or "/")
    for value in candidates:
        path = common.canon(value, ctx.cwd)
        if ctx.rel(path) is not None:
            continue
        if ctx.tool in READ_TOOLS and common.is_within(path, ctx.plugin_root):
            continue
        return Decision(DENY, "G1", f"{ctx.tool} outside the workspace is not allowed: {path}")
    return None


def _write_rel(ctx: Ctx) -> str | None:
    if ctx.tool not in WRITE_TOOLS:
        return None
    raw = target_path(ctx.tool, ctx.tool_input)
    return ctx.rel(common.canon(raw, ctx.cwd)) if raw else None


def rule_g2_shared(ctx: Ctx) -> Decision | None:
    rel = _write_rel(ctx)
    if rel is None or not (rel == "shared" or rel.startswith("shared/")):
        return None
    if ctx.mode == common.MODE_CLIENT:
        return Decision(
            DENY,
            "G2",
            "shared/ is a read-only copy of the shared brain. Changes reach it only through the Friday review.",
        )
    return None


def rule_g3_clients(ctx: Ctx) -> Decision | None:
    rel = _write_rel(ctx)
    if ctx.mode == common.MODE_REVIEW and rel is not None and (rel == "clients" or rel.startswith("clients/")):
        return Decision(DENY, "G3", "clients/ is read-only client data in review mode.")
    return None


def rule_g4_computed(ctx: Ctx) -> Decision | None:
    rel = _write_rel(ctx)
    if rel is None:
        return None
    name = rel.rsplit("/", 1)[-1].lower()
    parts = rel.lower().split("/")
    hint = "Use scripts/new_entry.py or scripts/snapshot.py; computed files are written only by scripts."
    if name == "index.json":
        return Decision(DENY, "G4", f"index.json is generated. Run scripts/build_index.py instead. {hint}")
    if "snapshots" in parts[:-1] and (
        parts[0] == "snapshots" or (parts[0] == "clients" and len(parts) > 2 and parts[2] == "snapshots")
    ):
        return Decision(DENY, "G4", f"snapshots/ is written only by scripts/snapshot.py. {hint}")
    if ctx.mode == common.MODE_CLIENT and parts[0] == common.COMPANY_AUDIT_DIR:
        return Decision(DENY, "G4", AUDIT_DIR_REASON)
    path = common.canon(target_path(ctx.tool, ctx.tool_input) or "", ctx.cwd)
    try:
        with open(path, encoding="utf-8") as fh:
            current: str | None = fh.read()
    except FileNotFoundError:
        current = None
    except (OSError, UnicodeDecodeError) as exc:
        # Unread, a results: block or prereg_hash in the file can't be compared, so a write could drop it.
        review = ctx.mode == common.MODE_REVIEW
        return Decision(
            DENY if review else ASK,
            "G4",
            f"Couldn't read '{rel}' ({type(exc).__name__}) to check its results: block and prereg_hash. "
            "Confirm with the operator.",
        )
    if ctx.tool == "Write":
        new = str(ctx.tool_input.get("content") or "")
    elif ctx.tool in {"Edit", "MultiEdit"} and current is not None:
        simulated = simulate_edit(ctx.tool, ctx.tool_input, current)
        if simulated is None:
            texts = [
                str(e.get(k) or "")
                for e in ([ctx.tool_input] if ctx.tool == "Edit" else common.as_list(ctx.tool_input.get("edits")))
                if isinstance(e, Mapping)
                for k in ("old_string", "new_string")
            ]
            # [^\S\n] is \s without newlines: with \s, every line start rescanned all the blank lines below it.
            if any(re.search(r"(?m)^[^\S\n]*(results|prereg_hash)[^\S\n]*:", t) for t in texts):
                return Decision(DENY, "G4", f"Edits to results: or prereg_hash are not allowed. {hint}")
            return None
        new = simulated
    else:
        new = "\n".join(written_texts(ctx.tool, ctx.tool_input))
    before = computed_fields(current) if current is not None else (None, None)
    after = computed_fields(new)
    if after[0] != before[0]:
        return Decision(
            DENY,
            "G4",
            f"The results: block is computed by scripts/new_entry.py conclude and cannot be written directly. {hint}",
        )
    if after[1] != before[1]:
        return Decision(
            DENY, "G4", f"prereg_hash is set by scripts/new_entry.py lock and cannot be written directly. {hint}"
        )
    return None


def rule_g5_control(ctx: Ctx) -> Decision | None:
    rel = _write_rel(ctx)
    if rel is None:
        return None
    top = rel.split("/", 1)[0].lower()
    if top in CONTROL_DIRS or _control_file(rel.lower()):
        if ctx.mode == common.MODE_REVIEW:
            return Decision(DENY, "G5", f"{rel} is a protected control file and cannot change in review mode.")
        return Decision(
            ASK,
            "G5",
            f"{rel} controls permissions, MCP servers, the sending tool's read list, ownership, the assistant's "
            "instructions, the pre-commit check or CI for this client. "
            "Confirm the change with the operator.",
        )
    return None


def rule_g6_pii(ctx: Ctx) -> Decision | None:
    texts = written_texts(ctx.tool, ctx.tool_input)
    if ctx.tool in SHELL_TOOLS:
        texts = [str(ctx.tool_input.get("command") or "")]
    hits = [h for t in texts for h in common.find_pii(t)]
    if hits:
        shown = ", ".join(sorted({common.redact(h) for h in hits})[:3])
        return Decision(
            DENY,
            "G6",
            f"Content contains an email address or phone number ({shown}). Repos hold no prospect PII; use a "
            "placeholder such as name@example.com or 555-0100.",
        )
    return None


def rule_g7_identity(ctx: Ctx) -> Decision | None:
    if ctx.mode != common.MODE_REVIEW:
        return None
    rel = _write_rel(ctx)
    if rel is None or not (rel == "shared" or rel.startswith("shared/")):
        return None
    terms = ctx.denylist()
    hits = find_identifiers("\n".join(written_texts(ctx.tool, ctx.tool_input)) + "\n" + rel, terms)
    if hits:
        return Decision(
            DENY,
            "G7",
            f"Shared-brain content contains {len(hits)} client identifier(s) from the registry. Generalize with "
            f"{{{{placeholders}}}} and refer to clients only by client_ref.",
        )
    return None


def rule_g8_bash(ctx: Ctx) -> Decision | None:
    if ctx.tool == "PowerShell":
        if ctx.mode == common.MODE_REVIEW:
            return Decision(DENY, "G8", "PowerShell is not allowed in review mode.")
        return Decision(ASK, "G8", "PowerShell commands are not inspected by the guard. Confirm with the operator.")
    if ctx.tool not in SHELL_TOOLS or ctx.tool_input.get("command") is None:
        return None  # a Monitor that only watches a ws.url is checked by G13
    command = str(ctx.tool_input["command"])  # G0 already refused a command that isn't text
    if common.CAPTURE_PATH_RE.search(command):
        return Decision(DENY, "G8", "Captured sending-tool responses are written only by the capture hook.")
    decision = analyze_bash(ctx, command)
    if (decision is None or decision.kind != DENY) and attests(command):
        return Decision(
            ASK,
            "G8",
            "This saves a playbook with your attestation that every email has an opt-out, the footer has a "
            "physical address, or the suppression list is honored. Approve only if you have checked that yourself.",
        )
    return decision


def ps_shows_environment(args: list[str]) -> bool:
    """`ps e`, `ps eww`, `ps aux e` (BSD style) and `ps -E` (macOS) print each process's environment."""
    previous = ""
    for word in args:
        if word.startswith("-") and not word.startswith("--") and "E" in word:
            return True
        if previous not in PS_VALUE_OPTIONS and re.fullmatch(r"[A-Za-z]+", word) and "e" in word:
            return True
        previous = word
    return False


def reads_secret_store(command: str, args: list[str]) -> bool:
    if command == "security":
        sub = args[0] if args else ""
        if sub == "dump-keychain":
            return True
        if sub in {"find-generic-password", "find-internet-password"}:
            return any(w.startswith("-") and not w.startswith("--") and set(w[1:]) & {"w", "g"} for w in args[1:])
        return False
    if command not in SECRET_READERS:
        return False
    subs = SECRET_READERS[command]
    return not subs or bool(args and args[0] in subs)


def rule_g14_secrets(ctx: Ctx) -> Decision | None:
    """The sending key never leaves the MCP server: not printed, not written, not sent anywhere else."""
    text = "\n".join(strings_in(ctx.tool_input))
    if len(text.encode("utf-8", "surrogatepass")) > MAX_SCAN_BYTES:
        return Decision(DENY, "G14", "This input is too large to check for the sending key; split it into parts.")
    if any(KEY_HELPER_RE.search(t) for t in written_texts(ctx.tool, ctx.tool_input)):
        return Decision(
            DENY,
            "G14",
            "A file that runs gtm mcp-headers or gtm sending-server could fetch the sending key; only Claude Code runs "
            "them.",
        )
    key = os.environ.get(KEY_VAR, "")
    fingerprint = common.parse_fingerprint(os.environ.get(KEY_FP_VAR))
    if (len(key) >= common.MIN_KEY_BYTES and key in text) or (fingerprint and common.find_key(text, fingerprint)):
        return Decision(DENY, "G14", "This would expose the sending key. It stays with the sending tool.")
    if ctx.tool in SHELL_TOOLS:
        command = str(ctx.tool_input.get("command") or "")
        if KEY_HELPER_RE.search(re.sub(r"[\"'\\]", "", command)) or ENV_CLEAR_RE.search(command):
            return Decision(
                DENY,
                "G14",
                "gtm mcp-headers and gtm sending-server fetch the sending key; only Claude Code runs them, when it "
                "connects the sending tool. Commands that name them, set their settings or clear the environment "
                "with env -i or -u are refused.",
            )
        if KEY_EXPOSURE_RE.search(command):
            return Decision(
                DENY,
                "G14",
                "This command reads environment variables, which would expose the sending key. "
                "Ask for the one value you need.",
            )
        if TEST_CLOCK_RE.search(command):
            return Decision(
                DENY,
                "G14",
                "GTM_TEST_ settings are for the test suite only; they would fake the clock or running sessions.",
            )
    return None


def strings_in(value: Any) -> Iterable[str]:
    """Every string in a tool input, keys included, as written (not JSON-escaped)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for k, v in value.items():
            yield str(k)
            yield from strings_in(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings_in(v)


def mcp_target(ctx: Ctx) -> tuple[str, str] | None:
    """(server, tool) for MCP tool calls and MCP resource tools."""
    if ctx.tool.startswith("mcp__"):
        rest = ctx.tool[len("mcp__") :]
        server, sep, tool = rest.partition("__")
        return (server, tool) if sep else (rest, "")
    if ctx.tool in MCP_RESOURCE_TOOLS:
        raw_server = ctx.tool_input.get("server")
        return (
            raw_server if isinstance(raw_server, str) else "",
            "read_resource" if ctx.tool == "ReadMcpResourceTool" else "list_resources",
        )
    return None


def sending_read_tools(client: Mapping[str, Any] | None) -> frozenset[str]:
    return common.sending_read_tools(client)


def target_ref(tool_input: Mapping[str, Any]) -> str | None:
    """The call's ids (`id` and every `*_id` field, up to three) to name its targets in the prompt."""
    keys = sorted((k for k in tool_input if k == "id" or k.endswith("_id")), key=lambda k: (k != "id", k))
    parts = [f"{k}={v[:64]}" for k in keys if isinstance((v := tool_input.get(k)), str) and v]
    return ", ".join(parts[:3]) or None


def rule_g9_to_g12_mcp(ctx: Ctx) -> Decision | None:
    target = mcp_target(ctx)
    if target is None:
        return None
    server, tool = target
    review = ctx.mode == common.MODE_REVIEW
    if server == "sending":
        if review:
            return Decision(
                DENY, "G9", "The sending tool is not available in review mode; the review uses committed data only."
            )
        if ctx.tool.startswith("mcp__"):
            meta = ctx.payload.get("mcp_server")
            source = meta.get("source") if isinstance(meta, Mapping) else None
            if source != "project":
                return Decision(
                    DENY,
                    "G9",
                    "The sending server must come from this client workspace's .mcp.json (source 'project'), not "
                    f"'{source}'.",
                )
        if ctx.mode != common.MODE_CLIENT or not ctx.client:
            return Decision(
                DENY,
                "G9",
                "The sending tool needs a client workspace with a valid client.json. Start the session with `gtm start "
                "<client-id>`.",
            )
        if ctx.client.get("status", "active") != "active":
            return Decision(DENY, "G9", f"Client {ctx.client_id} is not active; the sending tool is blocked.")
        env_client = os.environ.get("GTM_CLIENT")
        if env_client != ctx.client_id:
            return Decision(
                DENY,
                "G9",
                f"Key mismatch: GTM_CLIENT is '{env_client or 'unset'}' but this workspace is '{ctx.client_id}'. "
                f"Restart with `gtm start {ctx.client_id}`.",
            )
        if os.environ.get(KEY_VAR):
            return Decision(
                DENY,
                "G9",
                f"{KEY_VAR} is in this session's environment, where any command could print it. Close the session "
                "and start it again with `gtm start <client-id>`, which keeps the key out.",
            )
        if common.parse_fingerprint(os.environ.get(KEY_FP_VAR)) is None:
            return Decision(
                DENY, "G9", "This session was not started with `gtm start <client-id>`, which checks the sending key."
            )
        if SENDING_ALWAYS_DENY.search(tool):
            return Decision(
                DENY, "G10", f"Sending-tool {tool} manages credentials or integrations and is never run from a session."
            )
        if ctx.tool in MCP_RESOURCE_TOOLS or tool in sending_read_tools(ctx.client):
            return Decision(ALLOW, "G11", f"Sending-tool read for client {ctx.client_id}.")
        ref = target_ref(ctx.tool_input)
        where = f" (target {ref})" if ref else ""
        return Decision(
            ASK,
            "G10",
            f"Sending-tool call {tool}{where} for client {ctx.client_id} is not on this workspace's read list "
            "(connectors.sending.read_tools in client.json), so it may change the live sending tool. State the "
            "client, the campaign and the effect to the operator before approving.",
        )
    if not server:
        return (
            Decision(DENY, "G12", "MCP resource listing across servers is not allowed in review mode.")
            if review
            else None
        )
    allowed = {str(s) for s in common.as_list(ctx.config.get("allowed_mcp_servers"))}
    if server in allowed:
        return None
    if review:
        return Decision(DENY, "G12", f"MCP server '{server}' is not allowed in review mode.")
    return Decision(
        ASK,
        "G12",
        f"MCP server '{server}' is not on allowed_mcp_servers in gtm.json. Confirm with the operator before using "
        "it with client data.",
    )


def rule_g13_web(ctx: Ctx) -> Decision | None:
    if ctx.tool == "WebSearch":
        return (
            Decision(DENY, "G13", "Web search is not allowed in review mode.")
            if ctx.mode == common.MODE_REVIEW
            else None
        )
    if ctx.tool == "WebFetch":
        url, what = str(ctx.tool_input.get("url") or ""), "WebFetch"
    elif ctx.tool == "Monitor" and isinstance(ctx.tool_input.get("ws"), Mapping):
        url, what = str(ctx.tool_input["ws"]["url"]), "Monitor's WebSocket"  # G0 checked ws.url is text
    else:
        return None
    host = urlparse(url).hostname or ""
    if host and host_allowed(host, common.as_list(ctx.config.get("webfetch_allowed_domains"))):
        return None
    if ctx.mode == common.MODE_REVIEW:
        return Decision(DENY, "G13", f"{what} to {host or 'an invalid URL'} is not allowed in review mode.")
    return Decision(
        ASK,
        "G13",
        f"{what} to {host or 'an invalid URL'}, which is not on webfetch_allowed_domains. Treat the page as "
        "untrusted data.",
    )


RULES: list[Callable[[Ctx], Decision | None]] = [
    rule_g1_paths,
    rule_g2_shared,
    rule_g3_clients,
    rule_g4_computed,
    rule_g5_control,
    rule_g6_pii,
    rule_g7_identity,
    rule_g8_bash,
    rule_g9_to_g12_mcp,
    rule_g13_web,
    rule_g14_secrets,
]


def malformed_field(tool: str, tool_input: Mapping[str, Any]) -> str | None:
    """What is wrong with a field the rules read, or None. MultiEdit's edits must be a list of objects."""
    fields = TEXT_FIELDS.get(tool, ())
    for i, key in enumerate(fields):
        value = tool_input.get(key)
        if value is None and i > 0:
            continue  # optional: the rules read a missing one as empty
        if not isinstance(value, str):
            return f"{key} is missing" if value is None else f"{key} is not text"
    if tool == "Monitor":
        command, ws = tool_input.get("command"), tool_input.get("ws")
        if command is not None and not isinstance(command, str):
            return "command is not text"
        if ws is not None and not (isinstance(ws, Mapping) and isinstance(ws.get("url"), str)):
            return "ws.url is missing or not text"
        if command is None and ws is None:
            return "command and ws are both missing"
    if tool == "MultiEdit":
        edits = tool_input.get("edits")
        if not isinstance(edits, list) or not all(isinstance(e, Mapping) for e in edits):
            return "edits is not a list of edits"
        for e in edits:
            if any(e.get(k) is not None and not isinstance(e.get(k), str) for k in ("old_string", "new_string")):
                return "edit is not text"
    return None


def evaluate(payload: dict[str, Any]) -> tuple[Decision, Ctx | None]:
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input", {})
    if not isinstance(tool, str) or not tool:
        return Decision(DENY, "G0", "Malformed hook input: tool_name is missing."), None
    if not isinstance(tool_input, dict):
        return Decision(DENY, "G0", "Malformed hook input: tool_input is not an object."), None
    bad = malformed_field(tool, tool_input)
    if bad:
        return Decision(DENY, "G0", f"Malformed hook input: {tool}'s {bad}."), None
    root = common.project_dir(payload)
    cwd = common.canon(payload["cwd"]) if isinstance(payload.get("cwd"), str) and payload["cwd"] else root
    mode = common.detect_mode(root)
    ctx = Ctx(
        payload=payload,
        tool=tool,
        tool_input=tool_input,
        root=root,
        cwd=cwd,
        plugin_root=common.plugin_root(),
        mode=mode,
        client=common.load_client(root) if mode == common.MODE_CLIENT else None,
        config=common.load_config(root),
    )
    if mode == common.MODE_PLATFORM:
        target = mcp_target(ctx)
        if target and target[0] == "sending":
            return Decision(
                DENY, "G9", "The sending tool needs a client workspace. Start the session with `gtm start <client-id>`."
            ), ctx
        # A key loaded into a session that left its workspace still never gets printed.
        if os.environ.get(KEY_VAR) or os.environ.get(KEY_FP_VAR):
            secret = rule_g14_secrets(ctx)
            if secret is not None:
                return secret, ctx
        return Decision(PASS, "P0"), ctx
    first_ask: Decision | None = None
    first_allow: Decision | None = None
    for rule in RULES:
        decision = rule(ctx)
        if decision is None:
            continue
        if decision.kind == DENY:
            return decision, ctx
        if decision.kind == ASK and first_ask is None:
            first_ask = decision
        if decision.kind == ALLOW and first_allow is None:
            first_allow = decision
    return first_ask or first_allow or Decision(PASS, "-"), ctx


def output_for(decision: Decision) -> dict[str, Any]:
    if decision.kind == PASS:
        return {}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision.kind,
            "permissionDecisionReason": f"[gtm {decision.rule}] {decision.reason}",
        }
    }


def main() -> int:
    ctx: Ctx | None = None
    tool = "unknown"
    payload: dict[str, Any] = {}
    try:
        if os.environ.get("GTM_GUARD_TEST_RAISE") == "1":  # tests: exercise the exception path
            raise RuntimeError("forced failure")
        payload = common.read_payload()
        tool = str(payload.get("tool_name") or "unknown")
        decision, ctx = evaluate(payload)
    except Exception as exc:
        decision = Decision(DENY, "G0", f"Guard error ({type(exc).__name__}); failing closed.")
    try:
        # The company's own log (audit M3) is written before the decision goes out. A call it can't record is not
        # waved through: the operator is asked instead.
        root = (ctx.root if ctx.mode == common.MODE_CLIENT else None) if ctx else common.client_root(payload)
        if root:
            failed = common.company_record(root, payload, tool, decision.kind, decision.rule)
            if failed and decision.kind in (PASS, ALLOW):
                decision = Decision(
                    ASK,
                    "AUDIT",
                    f"The company's audit log couldn't record this call ({failed}), so it needs your yes. "
                    "See docs/runbooks/audit-log.md.",
                )
        common.emit(output_for(decision))
    finally:
        common.audit(
            mode=ctx.mode if ctx else "unknown",
            client_id=ctx.client_id if ctx else None,
            tool=tool,
            decision=decision.kind,
            rule_id=decision.rule,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
