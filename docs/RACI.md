# RACI

Who does what. The engine has one operator (D16), so most rows are the operator's. What matters is who is **consulted** and who is **informed**: the company, and Claude.

- **R**: does the work.
- **A**: accountable, and signs off.
- **C**: consulted before.
- **I**: informed after.

## Roles

| Role | Who | Notes |
|---|---|---|
| **Operator** | the GTM engineer using the engine (you) | Owns the platform, the home and the shared brain. Runs every command, approves every prompt. |
| **Company** | the customer or employer you run it for: your contact there, and its security or data contact | Owns its workspace and its sending-tool account. Decides whether anonymized lessons may be shared. |
| **Claude** | Claude Code, in a company session or in review mode | Drafts, computes and explains. It can't send, publish or change settings without the operator's yes, and the guard enforces that. |
| **Automated jobs** | `gtm loop` on a schedule | Only the learning loop and the Friday digest (owner decision, 2026-11-25). Every run can be undone. |

## Matrix

| Activity | Operator | Company | Claude | Automated jobs |
|---|---|---|---|---|
| Install and update the platform | A, R | | | |
| Onboard a company (`gtm onboard`) | A, R | C (data handling, sharing opt-in, key scope) | | |
| Decide lesson sharing for a company | R | **A** | | |
| Issue and rotate the sending-tool key | R (stores it with `gtm key`) | A (issues it in the tool) | | |
| Plan and lock an experiment | A | C (when the campaign needs approval) | R (drafts the pre-registration) | |
| Launch, pause or change a campaign | A (approves each prompt) | C (per the company's own rules) | R (proposes the call) | never |
| Pull metric snapshots | A | | R (calls the report tool, imports the capture) | |
| Conclude an experiment, record winner or anti-pattern | A | I | R (computes; drafts mechanism and falsifier) | |
| Friday digest in the company workspace | I (reads the actions) | I (if they read the repository) | | R |
| Learning loop (efficacy, retirements, review dates, patch release) | A (can `gtm undo`) | | | R |
| Weekly review: write new lessons | A (reads the branch, accepts) | | R (in review mode, from read-only copies) | |
| Release the shared brain (`gtm release`) | A, R | | | |
| Update a workspace to a new release (`gtm sync`) | A, R | | | |
| Roll back a bad lesson | A, R | I (if a workspace applied it) | C (finds affected experiments) | |
| Respond to a key leak | A, R | **C, I** (revokes on their side) | | |
| Respond to a cross-company leak | A, R | **I** (each affected company, promptly) | | |
| Connector outage fallback | A, R | I (if numbers will be late) | R (records manual numbers) | |
| Offboard a company (`gtm offboard`) | A, R | I (receives the receipt, revokes the key and access) | | |
| Managed settings on a company laptop | C | A, R (company IT) | | |
