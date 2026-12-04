# What runs where: CI, merge, release and schedule

The engine (a tool for running and learning from cold outbound email A/B tests) is a Claude Code plugin plus a local CLI, so "deploying" it means publishing a version that operators install. Nothing in GitHub Actions sends email, touches a sending tool or holds a company's key.

## On every pull request

| Workflow | Job | What it checks | Blocks merge |
|---|---|---|---|
| `ci.yml` | test (py3.11, py3.12, py3.13) | Hash-checked install, `ruff`, `mypy gtm` and `mypy --strict hooks/*.py` (the package is strict through `pyproject.toml`), the full test suite with **100% line and branch coverage** of `gtm/` and the capture hook, and a check that no file names the excluded email vendor (`GTM_BANNED_DIGESTS` secret, which holds only hashes) | Not yet: the owner adds it (see "Settings the owner sets") |
| `ci.yml` | build plugin | Manifests agree, `claude plugin validate --strict`, packages the plugin as a tarball with a SHA-256 checksum | Not yet: the owner adds it |
| `security.yml` | security scan | Bandit (medium+), Semgrep (Python + secrets rules, ERROR), pip-audit on the pinned packages; lists every scanner suppression | **Yes** (required by the ruleset on `main`) |

## On merge to main

The same `ci.yml` and `security.yml` run again on the merged result. Every `ci.yml` run (pull request, merge, schedule) uploads the packaged plugin as a 14-day build artifact; only a version tag makes a release. Operators pick up the new version with `/plugin marketplace update` and `gtm sync`; nothing is pushed to anyone automatically.

## On a version tag (`v*.*.*`)

`ci.yml`'s release job runs only on a pushed tag (never from a manual or scheduled run), and only after tests and the plugin build pass. The build plugin job has already checked that the tag matches the version in `plugin.json`; the release job then creates a GitHub release with that tarball and its checksum. The security scan does not run on tags, so tag only a commit already on `main`, where it has passed. Rolling back means installing the previous tag.

## On a schedule (test, scan and build only)

| Workflow | When (UTC) | Why |
|---|---|---|
| `ci.yml` | daily 09:23 | Re-runs the full suite on `main`, so a test that depends on today's date (the engine schedules weekly reviews and dates its files) or a change in the hosted toolchain breaks the morning it happens, not on the next PR |
| `security.yml` | Mondays 09:41 | New vulnerabilities are published without any code change; this re-audits the pinned packages weekly |
| `sonarqube.yml` | Mondays 06:17 | SonarQube Community scan inside the job (no hosted service, no stored token) |
| Dependabot | weekly | Opens pull requests for pinned Python packages and GitHub Actions; each goes through the same checks (see the Dependabot secret below) |

Scheduled runs send nothing outside GitHub: they test, scan, and build the plugin tarball as a build artifact. `tests/test_workflow_safety.py` checks this in the workflow files on every pull request and every day. Any workflow may read only the `GTM_BANNED_DIGESTS` secret and no repository variables, so no sending-tool key can reach CI. A job that a schedule, a chained run or a dispatch can start must run on a GitHub-hosted runner with no container or service images, set read-only permissions, not use the GitHub token, run under bash, use only pinned checkout, Python setup and artifact actions, and not call a mail program, the engine's own CLI or any `http(s)://` address but `localhost`. It is a text check: a step can still reach the network in ways it can't read (a `curl` without `https://`, a `docker run`), which stay harmless only because no key is there. It is a hard gate only while the `test` checks are required on `main`, and a pull request could loosen the check itself, so the owner reviewing changes to `.github/` and `gtm/safety/` is part of the control. Manual runs ("Run workflow") are the owner's own action and are not held to these rules. `ci.yml` and `security.yml` can also be started by hand (Actions tab, "Run workflow"). GitHub emails the owner when a scheduled run fails. A red scheduled run is handled like a failing pull request: open the run, find the failing test, and fix it on a branch through the normal review; re-run it only if the log shows a GitHub outage. GitHub also pauses scheduled workflows in a repository with no activity for 60 days; re-enable them on the Actions tab.

On the operator's own computer, `gtm schedule` installs one weekly job (`gtm loop`) that does the only two automated engine tasks: the learning loop and the Friday digest. It runs locally, makes one commit per repository, pushes nothing, and `gtm undo` reverts a run.

## Review process

1. A change is built on a branch, never on `main`.
2. An AI review, the llm-council, checks it: five AI reviewers with different briefs, an anonymous peer review of their answers, and an AI chairman's verdict. The transcript is linked in the pull request. It is not a human approval.
3. CI and the security scan must be green.
4. The owner reads the diff and merges. One pull request is merged at a time.

## Supply chain

- Every Python dependency is pinned with hashes (`uv pip compile --generate-hashes`) and installed with `--require-hashes`.
- Every GitHub Action is pinned to a full commit SHA; the version is in a comment beside it.
- Workflows run with `contents: read` unless a job needs more (only the release job writes).
- Secrets: the only CI secret is `GTM_BANNED_DIGESTS` (hashes, not names). Sending-tool keys live in the operator's keychain and never reach GitHub. `.gitignore` excludes `.env*`, `*.key`, `*.pem`, `*.csv` and local state.

## Settings the owner sets (GitHub web, Settings → Rules → Rulesets → the `main` ruleset)

The ruleset already requires **security scan**. To make every check block a merge, also add these required status checks: `test (py3.11)`, `test (py3.12)`, `test (py3.13)` and `build plugin`. Keep "Require a pull request before merging" and "Block force pushes" on.

Dependabot pull requests can't read the repository's Actions secrets, so the vendor-name check fails on them by design. Add the same `GTM_BANNED_DIGESTS` value once more under Settings → Secrets and variables → **Dependabot**, and they pass like any other pull request. A required approving review is left off, because a solo owner can't approve their own pull request. The AI review stands in as the second look; it does not replace a human approval, and on a team this setting should be on.
