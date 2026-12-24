# `gtm/`: deterministic core

Everything here is deterministic and stdlib-plus-`jsonschema`/`PyYAML`. Hooks stay stdlib-only and read `index.json` directly; scripts and CI import this package.

The code is grouped into one folder per job:

| Folder | What it does |
|---|---|
| `core/` | Shared basics everything uses: settings, file helpers, data formats (JSON Schemas) |
| `experiments/` | A/B tests and winner calling: the stats engine, locked plans, sealed results, promotion bars |
| `sending/` | The bridge to the sending tool: importing results and sequences, snapshots, lead-list checks |
| `safety/` | Privacy and rule checks: anonymizing, leak scans, compliance, repository validation |
| `brain/` | The shared brain: lessons index, releases, repository maintenance, the learning loop |
| `digest/` | The Friday digest, the weekly review session, the weekly schedule, the test ledger and the sales playbook |
| `offboarding/` | Removing a company completely, its data breakdown, its Claude Code history |
| `setup/` | Setting up workspaces and the company registry |

The folders group code by topic, not by layer: a module may import from any other folder (for example, `offboarding/` uses most of them).

The guard is not in this package: it lives in `hooks/`, where Claude Code loads it, and stays stdlib-only.

| Module | What it owns |
|---|---|
| `experiments/stats.py` | Measurement standard (spec §4). `analyze(counts, arms, primary_metric, config, provenance=, verified_by=, engine=)` is the only results engine; `engine` (one of `ENGINES`) lets a result stored under `gtm.stats/1` be checked the way it was computed. Beta(1,1) prior, exact `p_beat` (`p_beat_exact`), 40,000 draws for the lift interval and multi-arm chance of being best, seed `20261121`, own Marsaglia-Tsang sampler on `random.random()` so stored results are identical across Python versions. Metrics per channel in `METRICS` / `CHANNEL_PRIMARY_METRIC`. |
| `experiments/prereg.py` | `prereg_hash`, `lock`, `verify`, `conclude_blockers`, `early_conclusion_error` (peeking; a guardrail breach may conclude early, only as a loss). |
| `experiments/provenance.py` | Snapshot `seal`/`verify_snapshot`, `load_snapshots`, `resolve_arm_map`, `compute_results`, `verify_results`. |
| `safety/compliance.py` | Banned keys and taxonomy membership; playbook compliance block (A1). |
| `safety/anonymize.py` | Secret references accept `op://`, `vault:`, `env:` and `keychain:`. `client_ref(client_id, salt=None)` = `"c-"` + first 8 hex of HMAC-SHA256(key=`GTM_REF_SALT`, msg=client_id); denylists from `client.json`, the registry, or `CLIENT_DENYLIST`; `find_identifiers`, `find_pii`, `find_secrets`, `redact`, `anonymize_playbook`. |
| `brain/index.py` | `build_index`, `write_index`, `is_fresh`, `repo_kind` (`client`/`shared`/`review`/`platform`). |
| `experiments/efficacy.py` | `evaluate_lesson` / `evaluate_all` with `record_from_decision(decision, client_ref)`; returns efficacy blocks and `deprecate` proposals. |
| `safety/validation.py` | `validate_repo(root, denylist)` for client repos, shared brains and review workspaces (registry used as denylist). CLI: `scripts/validate.py`. |
| `experiments/entries.py` | Decision lifecycle behind `scripts/new_entry.py`: `plan`, `lock`, `attach-snapshot`, `conclude`, `verify`, `abandon`, `promote-winner`, `log-anti-pattern`. |
| `sending/snapshots.py` | `normalize` (whitelisted aggregates only) and immutable `store`. CLI: `scripts/snapshot.py --source manual --stdin`. |
| `sending/connector.py` | Contract `sending/1`: `load_adapter`/`check_adapter`/`adapter_sha256` (`connectors/sending.json`, and `sending-linkedin.json` or `sending-phone.json` when a channel has its own), `capture_root`/`find_capture`/`read_capture` (`~/.config/gtm/pulls/<company>/`), `map_metrics`, `import_metrics`, `check_sequence`, `build_playbook`, `import_sequence`. CLI: `scripts/sending_import.py metrics` and `sequence`. |
| `safety/leaks.py` | `scan` for identifiers, PII and secrets. CLI: `scripts/scan_leaks.py`. |
| `core/config.py` | `load_config(root)` merges `config/gtm.json` or `shared/config/gtm.json` over `DEFAULT_CONFIG` (spec §5 plus A3 fields). |
| `experiments/promotion.py` | Promotion bars as pure functions: `scope_problems`, `effect_range`, `effect_ratio`, `weakest_confidence`. |
| `offboarding/offboard.py` | `remove_client` (one `client_ref` out of every shared entry and playbook, with demotions) and `offboard_company` (the whole `gtm offboard` flow and its receipt). CLIs: `scripts/offboard_evidence.py`, `scripts/offboard_company.py`. |
| `setup/registry.py` | The operator's company registry: `load`, `get`, `add` (reactivation keeps old names), `update`, `ids`. |
| `setup/bootstrap.py` | Create the shared brain, personal review workspace and company workspaces from `templates/`; `register`; `install_shared_copy` (`gtm sync`). CLI: `scripts/bootstrap.py`. |
| `digest/sales_playbook.py` | `lessons` compares every finished test and sorts each into worked, failed, hurt, ask, hint or unclear, with a warning for every version over a safety limit; `to_html` writes the page; `playbook` refuses a workspace that fails `validate_repo` or holds another company. CLI: `scripts/sales_playbook.py`. |
| `brain/release.py` | Shared-brain releases: bump `VERSION`, `CHANGELOG.md` entry, index rebuild, commit and tag. |
| `core/schema.py` + `core/schemas/` | JSON Schemas (draft 2020-12) for every file type. |

## `index.json`

No timestamps. A fresh build of an unchanged tree is byte-identical, which is the freshness check (`scripts/build_index.py --check`, exit 1 when stale). Each index carries `source_digest`: sha256 over `[relpath, sha256(file bytes)]` of every indexed file, sorted by path.

Client repo:

```json
{
  "schema_version": 1, "kind": "client", "generated_by": "build_index", "source_digest": "<sha256>",
  "client": { "id": "...", "display_name": "...", "segment": {}, "channels": ["email"], "offer_type": "...", "status": "active" },
  "entries": {
    "decisions": [{ "id": "dec-...", "path": "decisions/...md", "type": "ab_test", "channel": "email", "status": "running",
                    "owner": "@op", "started": "2026-11-04", "ended": null, "primary_metric": "positive_reply_rate",
                    "min_days": 7, "min_delivered_per_arm": 500, "segment": {}, "pattern_keys": [], "lessons_applied": [],
                    "arm_progress": { "A": 1170, "B": 1150 }, "provenance": "api", "verified": false,
                    "outcome": null, "confidence": null, "p_beat_control": null }],
    "snapshots": [{ "id": "snap-...", "path": "snapshots/...json", "source": "sending", "campaign_ref": "...", "pulled_at": "..." }],
    "winners": [{ "id", "path", "decision_ref", "channel", "confidence", "pattern_keys" }],
    "anti_patterns": [{ "id", "path", "decision_ref", "channel", "confidence", "failure_class", "pattern_keys" }],
    "playbooks": [{ "id", "path", "title", "scope", "status", "channel", "applies_to", "pattern_keys" }],
    "context": ["context/icp.md"]
  }
}
```

`arm_progress` is the primary-metric denominator (delivered for email) per arm from the attached snapshots, or `null` before any snapshot is attached. Days running = today minus `started`.

Shared brain:

```json
{
  "schema_version": 1, "kind": "shared", "generated_by": "build_index", "source_digest": "<sha256>", "version": "1.0.0",
  "entries": {
    "lessons": [{ "id", "path", "title", "status", "scope", "polarity", "channel", "applies_to", "pattern_keys",
                  "confidence", "validation_level", "efficacy_status", "review_by", "released_in" }],
    "patterns": [], "anti_patterns": [],
    "frameworks": [{ "id", "path", "title" }],
    "playbooks": [{ "id", "path", "title", "scope", "status", "channel", "applies_to", "pattern_keys" }],
    "review_logs": ["review-log/2026-11-28.md"]
  }
}
```

## File conventions

- Decisions: `decisions/YYYY-MM-DD-<slug>-<rand4>.md`, id `dec-YYYYMMDD-<slug>-<rand4>`. Winners `win-…`, client anti-patterns `anti-…`, shared lessons `les-…`, patterns `pat-…`, shared anti-patterns `anti-…`.
- Snapshots: `snapshots/YYYY-MM-DDTHHMMZ-<source>-<ref>.json`, id `snap-YYYYMMDDTHHMMZ-<source>-<ref>` where `<ref>` is the first 7 alphanumerics of `campaign_ref`. Source `manual` marks hand-entered numbers.
- Playbooks: `playbooks/<channel>/<id>.yaml` (IMPLEMENTATION_NOTES A1).
- Dates and timestamps stay strings in YAML (`YYYY-MM-DD`, `YYYY-MM-DDTHH:MM:SSZ`).
