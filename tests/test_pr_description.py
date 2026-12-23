"""The pull request description check (ENTERPRISE_RULES.md, rule C10): evidence, not ticks."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from gtm.quality import pr_description as prd

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
LABELS = prd.template_fields(TEMPLATE)

CODE_DIFF = """diff --git a/gtm/x.py b/gtm/x.py
--- a/gtm/x.py
+++ b/gtm/x.py
@@ -1 +1,2 @@
 a = 1
+b = 2  # shortcut: one fixed wait for every tool, revisit if a tool is slower
diff --git a/docs/A.md b/docs/A.md
--- a/docs/A.md
+++ b/docs/A.md
@@ -1 +1 @@
+Mark it as `# shortcut: <limit>` in code.
diff --git a/tests/test_x.py b/tests/test_x.py
new file mode 100644
--- /dev/null
+++ b/tests/test_x.py
@@ -0,0 +1 @@
+assert f("# shortcut: todo")
"""

ANSWERS = {
    "Linked issue": "https://claude.ai/code/project/x?thread=y",
    "New logic has at least one negative test": "tests/test_x.py::test_bad_input_refused",
    "AI review": "docs/reviews/x-council.md",
    "Shortcuts marked": "gtm/x.py: one fixed wait for every tool, revisit if a tool is slower",
    "Approved quality-gate answers": "none",
    "New dependency": "none",
    "Outbound actions": "none",
    "Every listed action requires operator approval": "n/a",
    "Stored state": "no",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A checkout holding the evidence the default answers point to."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("")
    (tmp_path / "docs" / "reviews").mkdir(parents=True)
    (tmp_path / "docs" / "reviews" / "x-council.md").write_text("transcript")
    return tmp_path


def body(**override: str) -> str:
    """The real template with every field answered, every section written and every box ticked; `override`
    replaces answers by label prefix."""
    answers = {**ANSWERS, **override}
    out = []
    for line in TEMPLATE.splitlines():
        cleaned = prd.PLACEHOLDER.sub("", prd._clean(line)).strip()
        if cleaned.endswith(":") and not line.lstrip().startswith("#") and cleaned[:-1].strip() in LABELS:
            label = cleaned[:-1].strip()
            answer = next((v for k, v in answers.items() if label.startswith(k)), "a plain answer")
            line = f"{prd.PLACEHOLDER.sub('', line).rstrip()} {answer}"
        out.append(line.replace("- [ ]", "- [x]"))
        if line.startswith("## ") and line[3:] in prd.free_text_sections(TEMPLATE):
            out.append("Written in the author's own words.")
    return "\n".join(out)


Check = Callable[..., list[str]]


@pytest.fixture
def problems(repo: Path) -> Check:
    def run(text: str, diff: str = CODE_DIFF) -> list[str]:
        return prd.check(text, diff, TEMPLATE, repo)

    return run


def test_the_template_has_the_fields_the_check_relies_on() -> None:
    for start in ANSWERS:
        assert any(lb.startswith(start) for lb in LABELS), start
    assert len(LABELS) >= 20 and not any("<" in lb for lb in LABELS)
    assert prd.free_text_sections(TEMPLATE) == ["Root cause"]
    assert len(prd.boxes(TEMPLATE)) == 9


def test_a_filled_in_description_passes(problems: Check) -> None:
    assert problems(body()) == []


def test_the_unfilled_template_fails_everywhere(problems: Check) -> None:
    found = problems(TEMPLATE)
    assert sum(p.startswith("not filled in: ") for p in found) == len(LABELS)
    assert "section not written: Root cause" in found
    assert sum(p.startswith("box not ticked: ") for p in found) == 9


def test_an_empty_description_fails(problems: Check) -> None:
    assert problems("  \n") == ["the description is empty: fill in the pull request template"]


def test_a_deleted_field_fails(problems: Check) -> None:
    text = "\n".join(line for line in body().splitlines() if "Downstream" not in line)
    assert problems(text) == [
        "missing field: Downstream consumers affected (operators, company workspaces, the shared brain)"
    ]


def test_a_placeholder_or_comment_is_not_an_answer(problems: Check) -> None:
    text = body().replace("- If data/state changed: a plain answer", "- If data/state changed: <undo steps> <!-- x -->")
    assert problems(text) == ["not filled in: If data/state changed"]


def test_an_answer_on_the_next_lines_counts(problems: Check) -> None:
    text = body().replace(
        "Skipped/not-checked items and residual risk: a plain answer",
        "Skipped/not-checked items and residual risk:\n\n- the digest is not gated",
    )
    assert problems(text) == []


def test_template_text_after_a_blank_field_is_not_its_answer(problems: Check) -> None:
    text = body().replace(
        'approval at runtime (CI: required unless the line above is "none"): n/a',
        'approval at runtime (CI: required unless the line above is "none"):',
    )
    assert any(p.startswith("not filled in: Every listed action") for p in problems(text))


def test_an_unwritten_root_cause_fails(problems: Check) -> None:
    text = body().replace("Written in the author's own words.", "<!-- later -->")
    assert problems(text) == ["section not written: Root cause"]


def test_an_unticked_box_fails(problems: Check) -> None:
    text = body().replace("- [x] Any result number", "- [ ] Any result number")
    assert problems(text) == ["box not ticked: Any result number in docs is marked real or simulated"]


@pytest.mark.parametrize(
    ("override", "problem"),
    [
        ({"Linked issue": "see the thread"}, "needs a link, or 'direct owner request'"),
        ({"Linked issue": "https://x"}, "needs a link"),
        ({"AI review": "done, all fine"}, "needs a link, or the path of a transcript"),
        ({"AI review": "README.md and docs/reviews/missing.md"}, "needs a link, or the path of a transcript"),
        ({"New logic has at least one negative test": "yes, plenty"}, "name the test file"),
        ({"New logic has at least one negative test": "none"}, "'none' only when no code changed"),
        ({"New logic has at least one negative test": "tests/test_nope.py"}, "no such test file: tests/test_nope.py"),
        ({"Outbound actions": "pauses a campaign"}, "say how each outbound action asks the operator first"),
    ],
)
def test_evidence_must_exist(problems: Check, override: dict[str, str], problem: str) -> None:
    [found] = problems(body(**override))
    assert problem in found


def test_direct_owner_request_counts_as_the_link(problems: Check) -> None:
    assert problems(body(**{"Linked issue": "direct owner request in chat"})) == []


def test_the_named_test_must_be_in_the_diff_when_code_changed(problems: Check, repo: Path) -> None:
    (repo / "tests" / "test_old.py").write_text("")
    [found] = problems(body(**{"New logic has at least one negative test": "tests/test_old.py"}))
    assert "code changed, so name a test file this diff adds or changes" in found


def test_no_negative_test_is_fine_for_a_docs_only_change(problems: Check) -> None:
    docs = "diff --git a/docs/A.md b/docs/A.md\n--- a/docs/A.md\n+++ b/docs/A.md\n@@ -1 +1 @@\n+more words\n"
    override = {"New logic has at least one negative test": "none", "Shortcuts marked": "none"}
    assert problems(body(**override), docs) == []


def test_a_changed_agent_needs_a_negative_test(problems: Check) -> None:
    """An agent's instructions are code: "none" passes for a document, not for a file in agents/."""
    diff = "diff --git a/agents/x.md b/agents/x.md\n--- a/agents/x.md\n+++ b/agents/x.md\n@@ -1 +1 @@\n+more words\n"
    override = {"New logic has at least one negative test": "none", "Shortcuts marked": "none"}
    [found] = problems(body(**override), diff)
    assert "negative test" in found


def test_every_new_shortcut_must_be_listed_word_for_word(problems: Check) -> None:
    [found] = problems(body(**{"Shortcuts marked": "none"}))
    assert (
        found
        == "shortcut in gtm/x.py not listed word for word: one fixed wait for every tool, revisit if a tool is slower"
    )
    [found] = problems(body(**{"Shortcuts marked": "gtm/x.py: one fixed wait for every tool"}))
    assert "not listed word for word" in found


def test_a_shortcut_in_a_docstring_counts(problems: Check) -> None:
    doc = "diff --git a/gtm/y.py b/gtm/y.py\n--- a/gtm/y.py\n+++ b/gtm/y.py\n@@ -1 +1 @@\n"
    doc += "+    shortcut: reads one page only, revisit when pages arrive\n"
    test = CODE_DIFF[CODE_DIFF.index("diff --git a/tests") :]
    [found] = problems(body(**{"Shortcuts marked": "none"}), doc + test)
    assert found.endswith("not listed word for word: reads one page only, revisit when pages arrive")


def test_shortcut_text_in_docs_and_tests_is_not_a_shortcut(problems: Check) -> None:
    assert problems(body()) == []


def test_an_added_line_that_looks_like_a_header_cannot_hide_a_shortcut(problems: Check) -> None:
    """Council round 2: '++ b/notes.md' added to a file read as '+++ b/notes.md' and exempted the rest."""
    diff = CODE_DIFF.replace(" a = 1\n", " a = 1\n+++ b/notes.md\n+# shortcut: hidden one here, never revisited\n")
    [found] = problems(body(), diff)
    assert found == "shortcut in gtm/x.py not listed word for word: hidden one here, never revisited"


def test_the_exploit_from_council_round_2_fails(problems: Check) -> None:
    """Empty root cause, 'x' everywhere, a fake link, README as the transcript, a test file that doesn't exist."""
    text = body(**{k: "x" for k in ANSWERS}).replace("Written in the author's own words.", "")
    text = text.replace(
        'Linked issue (CI: a link to the issue or project thread, or "direct owner request"): x',
        'Linked issue (CI: a link to the issue or project thread, or "direct owner request"): https://x',
    )
    assert "section not written: Root cause" in problems(text)
    text = text.replace("## Root cause\n", "## Root cause\nx\n")
    text = text.replace(
        "transcript committed in this repository): x", "transcript committed in this repository): README.md"
    )
    text = text.replace("is in this diff): x", "is in this diff): tests/nope.py")
    found = problems(text)
    assert any("needs a link, or 'direct owner request'" in p for p in found)
    assert any("path of a transcript" in p for p in found)
    assert any("no such test file: tests/nope.py" in p for p in found)


def test_a_changed_approved_answer_must_say_why(problems: Check) -> None:
    case = "diff --git a/quality/cases/stats-x.json b/quality/cases/stats-x.json\n--- a/q\n+++ b/q\n@@ -1 +1 @@\n+1\n"
    [found] = problems(body(), CODE_DIFF + case)
    assert "quality/cases/ changed" in found
    assert (
        problems(body(**{"Approved quality-gate answers": "stats-x: the prior changed on purpose"}), CODE_DIFF + case)
        == []
    )


def test_a_renamed_approved_answer_must_say_why(problems: Check) -> None:
    rename = "diff --git a/quality/cases/a.json b/quality/cases/b.json\nsimilarity index 100%\nrename from quality/cases/a.json\nrename to quality/cases/b.json\n"
    [found] = problems(body(), CODE_DIFF + rename)
    assert "quality/cases/ changed" in found


def test_a_binary_code_change_still_needs_a_test(problems: Check) -> None:
    binary = "diff --git a/gtm/blob.bin b/gtm/blob.bin\nBinary files a/gtm/blob.bin and b/gtm/blob.bin differ\n"
    docs_body = body(**{"New logic has at least one negative test": "none", "Shortcuts marked": "none"})
    [found] = problems(docs_body, binary)
    assert "'none' only when no code changed" in found


@pytest.mark.parametrize(
    "diff",
    [
        "diff --git a/requirements.in b/requirements.in\n--- a/r\n+++ b/r\n@@ -1 +1 @@\n+newpkg==1.0\n",
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/c\n+++ b/c\n@@ -1 +1 @@\n+      - uses: someone/action@abc\n",
    ],
)
def test_a_new_dependency_or_action_needs_its_approval(problems: Check, diff: str) -> None:
    docs_only = {"New logic has at least one negative test": "none", "Shortcuts marked": "none"}
    [found] = problems(body(**docs_only), diff)
    assert "approval date and a link" in found
    [found] = problems(body(**docs_only, **{"New dependency": "newpkg, approved by the owner"}), diff)
    assert "approval date and a link" in found
    approved = {"New dependency": "newpkg, approved by @owner 2026-12-04 https://example.com/approval"}
    assert problems(body(**docs_only, **approved), diff) == []


@pytest.mark.parametrize(
    ("path", "start", "words"),
    [
        ("gtm/sending/connector.py", "Outbound actions", "none, because only the import message changed"),
        ("hooks/guard.py", "Outbound actions", "none, because a comment moved"),
        ("gtm/core/schemas/decision.schema.json", "Stored state", "no, because only a description string changed"),
        ("templates/client-repo/x.json", "Stored state", "yes: new key, read as empty when missing"),
    ],
)
def test_none_is_not_enough_when_risky_paths_change(problems: Check, path: str, start: str, words: str) -> None:
    diff = CODE_DIFF + f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n+x\n"
    [found] = problems(body(), diff)
    assert found.startswith(start) and "say what changes" in found
    assert problems(body(**{start: words}), diff) == []


def test_the_description_is_scanned_for_contacts_and_vendor_names(problems: Check, repo: Path) -> None:
    [found] = problems(body(**{"Linked issue": "https://x.test/1 from jane.doe@realcompany.com"}))
    assert found == "the description holds an email address or number: remove it"
    banned = {hashlib.sha256(b"acmemail").hexdigest(): 8}
    assert prd.check(body(**{"Linked issue": "https://acmemail.io/t/1"}), CODE_DIFF, TEMPLATE, repo, banned) == [
        "the description names a banned vendor: use the neutral terms"
    ]
    assert prd.check(body(), CODE_DIFF, TEMPLATE, repo, banned) == []


def test_load_banned() -> None:
    digest = hashlib.sha256(b"acme").hexdigest()
    assert prd.load_banned(f" {digest}:4 ,\n") == {digest: 4}
    assert prd.load_banned("") == {}
    with pytest.raises(prd.DescriptionError, match="<sha256>:<length>"):
        prd.load_banned("acme")


def test_parse_diff_reads_files_and_added_lines_only_inside_hunks() -> None:
    diff = prd.parse_diff(
        CODE_DIFF
        + "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    )
    assert diff.files == {"gtm/x.py", "docs/A.md", "tests/test_x.py", "gone.py"}
    assert diff.added[0] == (
        "gtm/x.py",
        "b = 2  # shortcut: one fixed wait for every tool, revisit if a tool is slower",
    )
    assert prd.parse_diff('diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n').files == {"caf\\303\\251.py"}
    assert prd.parse_diff("+stray line before any file\n@@ x\n").added == []


def test_a_template_without_fields_is_refused(repo: Path) -> None:
    with pytest.raises(prd.DescriptionError, match="no fields"):
        prd.check("text", "", "## Heading\nplain text\n", repo)


def test_a_template_missing_a_checked_field_is_refused(repo: Path) -> None:
    with pytest.raises(prd.DescriptionError, match="no field starting 'AI review'"):
        prd.check("Linked issue: https://x.test/1", "", "Linked issue:\n", repo)


@pytest.mark.parametrize(
    "name", ["enterprise-rules.md", "engine-checks.md", "guard-coverage.md", "leads-csv-quoting.md", "customer-ready.md"]
)
def test_this_pull_requests_own_description_passes(name: str) -> None:
    """Dogfood: the descriptions written for pull requests since this check was added pass it."""
    text = (ROOT / "tests" / "fixtures" / "pr" / name).read_text(encoding="utf-8")
    assert prd.check(text, "", TEMPLATE, ROOT) == []


@pytest.fixture
def no_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GTM_BANNED_DIGESTS", raising=False)


def test_cli(tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture[str], no_ci: None) -> None:
    (tmp_path / "body.md").write_text(body())
    (tmp_path / "diff.patch").write_bytes(CODE_DIFF.encode() + b"+\xff not utf-8\n")
    args = ["--body", str(tmp_path / "body.md"), "--diff", str(tmp_path / "diff.patch"), "--repo", str(repo)]
    assert prd.main(args) == 0
    (tmp_path / "body.md").write_text(TEMPLATE)
    assert prd.main(args) == 1
    assert prd.main(["--body", str(tmp_path / "missing.md"), "--diff", str(tmp_path / "diff.patch")]) == 2
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe")
    assert prd.main(["--body", str(tmp_path / "bad.md"), "--diff", str(tmp_path / "diff.patch")]) == 2
    out = capsys.readouterr().out
    assert "pull request description: OK" in out and "FAIL  not filled in" in out and "missing.md" in out


def test_cli_in_ci_needs_the_vendor_list(
    tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "body.md").write_text(body())
    (tmp_path / "diff.patch").write_text(CODE_DIFF)
    args = ["--body", str(tmp_path / "body.md"), "--diff", str(tmp_path / "diff.patch"), "--repo", str(repo)]
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("GTM_BANNED_DIGESTS", raising=False)
    assert prd.main(args) == 2
    assert "GTM_BANNED_DIGESTS is not set" in capsys.readouterr().out
    monkeypatch.setenv("GTM_BANNED_DIGESTS", "not-a-digest")
    assert prd.main(args) == 2
    monkeypatch.setenv("GTM_BANNED_DIGESTS", f"{hashlib.sha256(b'acmemail').hexdigest()}:8")
    assert prd.main(args) == 0


def test_the_script_runs_and_ci_calls_it_safely(tmp_path: Path, repo: Path) -> None:
    (tmp_path / "body.md").write_text(body())
    (tmp_path / "diff.patch").write_text(CODE_DIFF)
    script = ROOT / "scripts" / "check_pr_description.py"
    args = [sys.executable, str(script), "--body", str(tmp_path / "body.md"), "--diff", str(tmp_path / "diff.patch")]
    env = {k: v for k, v in os.environ.items() if k not in {"CI", "GTM_BANNED_DIGESTS"}}
    done = subprocess.run([*args, "--repo", str(repo)], capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    wf = (ROOT / ".github" / "workflows" / "pr-description.yml").read_text()
    assert "name: pull request description" in wf and "edited" in wf
    assert "github.event.pull_request.user.login != 'dependabot[bot]'" in wf
    assert "--no-renames" in wf and 'git worktree add --detach "$RUNNER_TEMP/base" "$BASE_SHA"' in wf
    assert '--template "$checker/.github/pull_request_template.md"' in wf
    # The description reaches the shell only through an environment variable, never as workflow text.
    assert not re.search(r"run:.*\$\{\{\s*github\.event\.pull_request\.body", wf, flags=re.S)
