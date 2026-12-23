"""No unattended GitHub run can send email: the real workflows pass, and every way to break the rule fails."""

from __future__ import annotations

from pathlib import Path

import pytest
from hook_helpers import REPO

from gtm.safety import workflows

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
CHECKOUT = f"      - uses: actions/checkout@{SHA}\n"
READ = "permissions:\n  contents: read\n"


def _write(tmp_path: Path, body: str, name: str = "w.yml") -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def _scheduled(
    steps: str, extra_job: str = "", top: str = READ, trigger: str = "schedule:\n    - cron: '0 9 * * *'"
) -> str:
    return (
        f"name: w\non:\n  {trigger}\n{top}jobs:\n"
        f"  test:\n    runs-on: ubuntu-latest\n{extra_job}    steps:\n{CHECKOUT}{steps}"
    )


def _problems(tmp_path: Path, body: str) -> list[str]:
    return workflows.check_workflow(_write(tmp_path, body))


def test_the_real_workflows_pass() -> None:
    assert workflows.check_workflows(REPO / ".github" / "workflows") == []


def test_a_safe_scheduled_workflow_passes(tmp_path: Path) -> None:
    body = _scheduled(
        "      - run: |\n          pytest -q && mypy gtm\n          curl -s http://localhost:9000/api/system/status\n"
        "          curl -s http://127.0.0.1:9000/x\n          bandit -r gtm hooks\n"
        "        shell: bash\n"
        "        env:\n          GTM_BANNED_DIGESTS: ${{ secrets.GTM_BANNED_DIGESTS }}\n"
    )
    assert _problems(tmp_path, body) == []


def test_push_only_job_in_a_scheduled_workflow_is_skipped(tmp_path: Path) -> None:
    body = _scheduled("      - run: pytest\n") + (
        "  release:\n    if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')\n"
        "    permissions:\n      contents: write\n    runs-on: self-hosted\n    steps:\n"
        "      - run: gh release create v1\n        env:\n          GH_TOKEN: ${{ github.token }}\n"
    )
    assert _problems(tmp_path, body) == []
    wrapped = body.replace("if: github.event_name", "if: ${{ github.event_name").replace(
        "'refs/tags/v')\n", "'refs/tags/v') }}\n"
    )
    assert _problems(tmp_path, wrapped) == []


@pytest.mark.parametrize(
    "cond",
    [
        "\"!(github.event_name == 'push')\"",
        "github.event_name != 'push'",
        "github.event_name == 'push' || github.event_name == 'schedule'",
        "always() && github.event_name == 'push'",
        "contains(github.event_name, 'push')",
    ],
)
def test_conditions_that_a_schedule_can_still_meet_are_checked(tmp_path: Path, cond: str) -> None:
    body = _scheduled("      - run: gtm digest\n", f"    if: {cond}\n")
    assert any("runs the engine's own CLI" in p for p in _problems(tmp_path, body))


def test_unattended_triggers_other_than_schedule_are_checked(tmp_path: Path) -> None:
    for trigger in ("workflow_run:\n    workflows: [ci]", "repository_dispatch:"):
        body = _scheduled("      - run: gtm digest\n", trigger=trigger)
        assert any("runs the engine's own CLI" in p for p in _problems(tmp_path, body)), trigger


def test_attended_workflow_is_held_only_to_the_secret_rules(tmp_path: Path) -> None:
    body = "on: [push, pull_request, workflow_dispatch]\njobs:\n  x:\n    runs-on: self-hosted\n    steps:\n      - run: gtm digest\n"
    assert _problems(tmp_path, body) == []
    assert _problems(tmp_path, "on: push\njobs: {}\n") == []


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ("      - run: python -c 'import smtplib'\n", "calls a mail program (smtplib)"),
        ("      - run: echo hi | sendmail ops@example.test\n", "calls a mail program (sendmail)"),
        ("      - uses: actions/setup-python@" + SHA + "\n        with:\n          x: smtp\n", "calls a mail program"),
        ("      - run: gtm launch\n", "runs the engine's own CLI"),
        ("      - run: ./cli/gtm digest --send\n", "runs the engine's own CLI"),
        ("      - run: pytest && gtm undo\n", "runs the engine's own CLI"),
        ("      - run: FOO=1 gtm launch\n", "runs the engine's own CLI"),
        ("      - run: env gtm launch\n", "runs the engine's own CLI"),
        ("      - run: echo `gtm launch`\n", "runs the engine's own CLI"),
        ("      - run: echo $(gtm launch)\n", "runs the engine's own CLI"),
        ("      - run: bash -c 'gtm launch'\n", "runs the engine's own CLI"),
        ("      - run: python -m gtm.sending.leads x.csv\n", "runs the engine's own CLI"),
        ("      - run: python -mgtm\n", "runs the engine's own CLI"),
        ("      - run: python -c 'import gtm'\n", "runs the engine's own CLI"),
        ("      - run: pipx run gtm\n", "runs the engine's own CLI"),
        ("      - run: curl -X POST https://api.example.test/send\n", "reaches api.example.test"),
        ("      - run: pytest\n        env:\n          URL: https://api.example.test\n", "reaches api.example.test"),
        ("      - run: pytest\n        env:\n          T: ${{ github.token }}\n", "uses the GitHub token"),
        ("      - run: pytest\n        env:\n          T: ${{ secrets.GITHUB_TOKEN }}\n", "uses the GitHub token"),
        ("      - run: print(1)\n        shell: python {0}\n", "runs under shell 'python {0}'"),
        ("      - uses: actions/checkout@v7\n", "is not pinned to a full commit SHA"),
        (f"      - uses: someone/mailer@{SHA}\n", "'someone/mailer' is not on the unattended-run allowlist"),
        ("      - just-a-string\n", "step 2: is not a mapping"),
    ],
)
def test_unattended_steps_that_could_send_are_refused(tmp_path: Path, steps: str, message: str) -> None:
    problems = _problems(tmp_path, _scheduled(steps))
    assert any(message in p for p in problems), problems
    assert all(p.startswith("w.yml: ") for p in problems)


@pytest.mark.parametrize(
    ("extra_job", "top", "message"),
    [
        ("    permissions:\n      contents: write\n", READ, "job test: asks for write permissions"),
        ("    permissions: write-all\n", READ, "job test: asks for write permissions"),
        ("", "permissions: write-all\n", "job test: asks for write permissions"),
        ("", "permissions:\n  issues: write\n", "job test: asks for write permissions"),
        ("", "", "job test: sets no permissions"),
        ("    container: node:20\n", READ, "uses `container:` images"),
        ("    services:\n      db:\n        image: postgres\n", READ, "uses `services:` images"),
        ("    defaults:\n      run:\n        shell: pwsh\n", READ, "runs under shell 'pwsh'"),
        ("", READ + "defaults:\n  run:\n    shell: python {0}\n", "runs under shell 'python {0}'"),
    ],
)
def test_unattended_jobs_must_be_read_only_and_readable(tmp_path: Path, extra_job: str, top: str, message: str) -> None:
    problems = _problems(tmp_path, _scheduled("      - run: pytest\n", extra_job, top))
    assert any(message in p for p in problems), problems


def test_read_only_permissions_and_bash_defaults_are_fine(tmp_path: Path) -> None:
    for top in ("permissions: read-all\n", "permissions: {}\n", "permissions:\n  contents: read\n  issues: none\n"):
        body = _scheduled("      - run: pytest\n", "    defaults:\n      run:\n        shell: bash\n", top)
        assert _problems(tmp_path, body) == [], top


@pytest.mark.parametrize("runs_on", ["self-hosted", "[self-hosted, macOS]", "my-mac", "[]", "${{ matrix.os }}"])
def test_unattended_jobs_must_run_on_github_hosted_runners(tmp_path: Path, runs_on: str) -> None:
    body = _scheduled("      - run: pytest\n").replace("runs-on: ubuntu-latest", f"runs-on: {runs_on}")
    assert any("is not a GitHub-hosted runner" in p for p in _problems(tmp_path, body))
    hosted = body.replace(f"runs-on: {runs_on}", "runs-on: [ubuntu-24.04, macos-15]")
    assert _problems(tmp_path, hosted) == []


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("KEY: ${{ secrets.SENDING_TOOL_KEY }}", "reads secret SENDING_TOOL_KEY, which is not on the allowlist"),
        ("KEY: ${{ secrets . sending_key }}", "reads secret sending_key"),
        ("ALL: ${{ toJSON(secrets) }}", "hands over secrets in bulk"),
        ("ONE: ${{ secrets['SENDING_TOOL_KEY'] }}", "hands over secrets in bulk"),
        ("KEY: ${{ vars.SENDING_KEY }}", "reads repository variables"),
        ("ALL: ${{ toJSON(vars) }}", "reads repository variables"),
    ],
)
def test_only_allowlisted_secrets_and_no_variables_in_any_workflow(tmp_path: Path, line: str, message: str) -> None:
    body = f"on: [push]\njobs:\n  x:\n    runs-on: ubuntu-latest\n    env:\n      {line}\n    steps:\n      - run: pytest\n"
    problems = _problems(tmp_path, body)
    assert any(message in p for p in problems), problems
    assert _problems(tmp_path, body.replace(line, "D: ${{ secrets.GTM_BANNED_DIGESTS }}")) == []


def test_secrets_inherit_is_refused(tmp_path: Path) -> None:
    body = "on: [push]\njobs:\n  x:\n    uses: ./.github/workflows/other.yml\n    secrets: inherit\n"
    assert _problems(tmp_path, body) == [
        "w.yml: hands over secrets in bulk (secrets[...], toJSON(secrets) or `secrets: inherit`)"
    ]


def test_a_reusable_workflow_called_unattended_is_refused(tmp_path: Path) -> None:
    body = "on:\n  schedule:\n    - cron: '0 9 * * *'\njobs:\n  x:\n    uses: ./.github/workflows/other.yml\n"
    assert _problems(tmp_path, body) == ["w.yml: job x: calls a reusable workflow, which this check can't see into"]


@pytest.mark.parametrize("on", ["schedule", "[schedule, push]"])
def test_schedule_given_as_a_string_or_list_still_counts(tmp_path: Path, on: str) -> None:
    body = f"on: {on}\n{READ}jobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n      - run: gtm digest\n"
    assert _problems(tmp_path, body) == ["w.yml: job x step 1: runs the engine's own CLI, which only the operator runs"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("on: [push\n", "can't be read (ParserError)"),
        ("- just\n- a list\n", "is not a workflow mapping"),
        ("name: no triggers\njobs: {}\n", "has no `on:` triggers"),
        ("on: 5\njobs: {}\n", "has no `on:` triggers"),
        ("on: schedule\njobs: {}\n", "has no jobs"),
        ("on: schedule\n", "has no jobs"),
        ("on: schedule\njobs:\n  x: nope\n", "job x: is not a mapping"),
    ],
)
def test_unreadable_or_malformed_workflows_fail_closed(tmp_path: Path, body: str, message: str) -> None:
    problems = _problems(tmp_path, body)
    assert any(message in p for p in problems), problems


def test_undecodable_file_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "w.yml"
    path.write_bytes(b"on: \xff\xfe\n")
    assert workflows.check_workflow(path) == ["w.yml: can't be read (UnicodeDecodeError)"]


def test_missing_or_empty_workflow_directory_fails_closed(tmp_path: Path) -> None:
    assert workflows.check_workflows(tmp_path / "nope") == [f"{tmp_path / 'nope'}: no workflow files found"]
    assert workflows.check_workflows(tmp_path) == [f"{tmp_path}: no workflow files found"]


def test_directory_check_reads_yml_and_yaml(tmp_path: Path) -> None:
    _write(tmp_path, "on: [push]\njobs: {}\n", "a.yml")
    _write(
        tmp_path,
        f"on: schedule\n{READ}jobs:\n  x:\n    runs-on: ubuntu-latest\n    steps:\n      - run: gtm digest\n",
        "b.yaml",
    )
    assert workflows.check_workflows(tmp_path) == [
        "b.yaml: job x step 1: runs the engine's own CLI, which only the operator runs"
    ]
