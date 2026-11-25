# GTM shared brain

Your personal, portable library of what works in outbound: anonymized lessons, patterns and anti-patterns learned across the companies you have worked at, plus the frameworks and taxonomy every company workspace uses.

- **Nothing here identifies a company or a person.** Companies appear only as `client_ref` hashes, and every commit is checked against your registry of company names and domains.
- **Lessons arrive only from companies that opted in** (`share_lessons` in your registry), through the Friday review.
- **When you leave a company**, `gtm offboard <id>` withdraws its evidence from this brain.

Layout: `config/gtm.json` (thresholds), `taxonomy/` (pattern keys and banned tactics), `frameworks/`, `lessons/`, `patterns/`, `anti-patterns/`, `playbooks/<channel>/`, `review-log/`, and the generated `index.json`. Don't hand-edit `index.json`; run `python3 <gtm-platform>/scripts/build_index.py --root .`.

Each company workspace reads a local copy of this repo, pinned to a release tag (`vX.Y.Z`).
