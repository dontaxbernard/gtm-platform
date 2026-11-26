# Runbook: cross-company data leak

Use this runbook when one company's information may have reached somewhere it shouldn't. That includes:
- another company's workspace;
- your shared brain (which every workspace reads);
- a review workspace that should have excluded the company;
- any GitHub copy of those.

"Information" means names, domains, numbers, copy or prospect data. Treat it as an incident from the moment you suspect it. You owe the affected employer a prompt and honest notice.

## Detect

You may have a leak if:
- `gtm validate` or the pre-commit hook reports "names a registered company" or personal data, or `scripts/check_diff_isolation.py --base <commit> --registry <home>/registry/clients.json` flags a change.
- `gtm release`, `gtm review --accept` or the learning loop refuses because the brain doesn't validate. Its message names the file and the term.
- The guard denied a write under **G7** (a company name in shared-brain content) or **G1** (a path outside the workspace). A denial means it was stopped; check why.
- You or Claude notice a company's name, a product or a domain in a lesson, a playbook, a digest or another company's files.
- A company that isn't sharing lessons shows up as evidence in a lesson. Its `client_ref` is in your registry.

## Contain

1. **Stop syncing.** Don't run `gtm release` or `gtm sync` until it's cleaned up. If the bad content is already in a release, don't push the brain or home.
2. **Find every copy.** Search with the company's names and domains:
   - `python3 <gtm-platform>/scripts/scan_leaks.py --root <repo> --registry ~/gtm/gtm-review/registry/clients.json`, run on the brain, on each workspace, and on the review session if one exists;
   - `git log -S '<term>' --all` in each of those, to find which commits brought it in.
3. **Remove it from the current files.**
   - In the brain: edit or delete the entry, or `git revert` the commit.
   - If a whole company's evidence shouldn't be there (sharing was off), withdraw it: `python3 <gtm-platform>/scripts/offboard_evidence.py --shared ~/gtm/gtm-review/shared --client-ref <its client_ref from the registry>`. That removes the ref from every lesson, pattern, anti-pattern and playbook and recomputes their confidence. Commit the result.
   - Validate, then release a patch: `gtm release patch --note "Removed content that didn't belong in the shared brain."`.
4. **Bring every workspace up**: `gtm sync <company-id>` for each, then commit `SHARED_VERSION`. Workspaces pinned to the leaked release keep a copy until they move.
5. **Delete review leftovers**: `python3 <gtm-platform>/scripts/review_session.py clean --review ~/gtm/gtm-review --dest ~/gtm/review-session` removes the review workspace. Delete any `friday-review/*` branch that holds the content: `git -C ~/gtm/gtm-review/shared branch -D <branch>`.

## Purge history

Removing the content from the current files isn't enough if it was committed: it's still in history, in old tags, and in every clone.
- **Not pushed anywhere**: rewrite your local history (for example `git rebase` to drop or edit the commit), and delete and recreate any tag that contains it. Tags are normally never moved; this is the one exception.
- **Pushed to your personal GitHub** (brain or home): rewrite history following GitHub's guide "Removing sensitive data from a repository", force-push, delete the affected tags on GitHub and push the rewritten ones. Then ask GitHub support to purge cached views.
- **Reached another company's repository** (for example in a digest or a winner): that repository belongs to them. Tell that company too, and ask them how they want it removed. Don't rewrite their history yourself.
- Every workspace's `shared/` copy is a local clone. Delete it and `gtm sync` again so the old objects go: `rm -rf <workspace>/shared && gtm sync <company-id>`.

## Notify

- **The company whose information leaked**: tell them what leaked, where it went, who could see it, and what you removed. Do this as soon as you know the scope, and within a day.
- **The company it reached**, if it reached another company's repository or your brain copy in their workspace: tell them that content that wasn't theirs was in their repository, and that it has been removed.
- Keep it factual. Don't speculate, and don't copy the leaked content into the notice.

## Review

Write down within a week how it got through:
- which control should have stopped it (the guard's G1, G7 or G8, validation, the denylist, the sharing gate);
- why it didn't. Was a company name missing from the registry? Was the alias too short, since terms under 3 characters are ignored?

Add the missing name or alias to the registry (`gtm-review/registry/clients.json`). If the code missed it, fix the gap with a test before the next weekly review.
