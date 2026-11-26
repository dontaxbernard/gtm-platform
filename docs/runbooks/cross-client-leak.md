# Runbook: cross-company data leak

Use this runbook when one company's information may have reached somewhere it shouldn't. That means another company's workspace, your shared brain (which every workspace reads), a review workspace that should have excluded the company, or a GitHub copy of any of those. "Information" means names, domains, numbers, copy or prospect data. Treat it as an incident from the moment you suspect it. You owe the affected employer a prompt and honest notice.

**If you only do three things:**
1. `gtm schedule --remove`, and don't push or release anything.
2. Find and remove every copy (Contain).
3. Tell the affected company (Notify).

Paths used below:
- **home**: `~/gtm/gtm-review`, your private folder with the registry, `registry/clients.json`;
- **brain**: `~/gtm/gtm-review/shared`;
- **workspace**: `~/gtm/gtm-review/clients/gtm-client-<company-id>`;
- **platform**: wherever you cloned `gtm-platform`, for example `~/gtm/gtm-platform`.

## Detect

You may have a leak if:
- `gtm validate` or the pre-commit hook reports "names a registered company" or personal data;
- `python3 ~/gtm/gtm-platform/scripts/check_diff_isolation.py --root <repo> --base <commit> --registry ~/gtm/gtm-review/registry/clients.json` flags a change;
- `gtm release`, `gtm review --accept` or the learning loop refuses because the brain doesn't validate (the message names the file and the term);
- the guard refused a write under **G7** (a company name in shared-brain content during a review) or **G1** (a path outside the workspace). A refusal means it was stopped, but still check why;
- you or Claude notice a company's name, a product or a domain in a lesson, a playbook, a digest or another company's files;
- a company that isn't sharing lessons shows up as evidence in a lesson. Its `client_ref` is in your registry.

## Contain

1. **Pause the automated jobs**: `gtm schedule --remove`. Otherwise the weekly loop could release the brain and write digests while you clean up.
2. **Freeze publishing.** Don't run `gtm release` or `gtm sync`, and don't push the brain or the home until this is cleaned up.
3. **Find every copy.** Use the company's names and domains.
   - Scan each place: `python3 ~/gtm/gtm-platform/scripts/scan_leaks.py --root <folder> --registry ~/gtm/gtm-review/registry/clients.json`. Run it on the brain, on each workspace, and on `~/gtm/review-session` if that exists.
   - In each of those git folders, find the commits that brought it in: `git -C <folder> log --oneline -S '<name>' --all`.
4. **Remove it from the current files.**
   - **In the brain**: edit or delete the entry, or undo the commit with `git -C ~/gtm/gtm-review/shared revert <commit>`.
   - **If a whole company's evidence shouldn't be there** (its sharing was off), withdraw it: `python3 ~/gtm/gtm-platform/scripts/offboard_evidence.py --shared ~/gtm/gtm-review/shared --client-ref <its client_ref from the registry>`. That removes the ref from every lesson, pattern, anti-pattern and playbook, and recomputes their confidence. Commit the result.
   - **Validate and release** (the one release allowed during the freeze): `gtm validate ~/gtm/gtm-review/shared`, then `gtm release patch --note "Removed content that didn't belong in the shared brain."`.
5. **Bring every workspace up**: `gtm sync <company-id>` for each one, then commit `SHARED_VERSION` in it. A workspace keeps a copy of the leaked release until it moves.
6. **Delete review leftovers.**
   - Remove the review workspace: `python3 ~/gtm/gtm-platform/scripts/review_session.py clean --review ~/gtm/gtm-review --dest ~/gtm/review-session`.
   - List review branches with `git -C ~/gtm/gtm-review/shared branch --list 'friday-review/*'`. Delete any that holds the content with `git -C ~/gtm/gtm-review/shared branch -D <branch>`. This can't be undone, so check the name first.

## Purge history

Removing the content from the current files isn't enough if it was committed: it's still in history, in old tags, and in every clone. Rewriting history is hard to undo. If another computer has a clone, it will need to be re-cloned.
- **Not pushed anywhere**: rewrite your local history to drop or edit the commit (`git rebase -i <commit>^` in a terminal), and recreate any tag that contains it. Tags are normally never moved; this is the one exception.
- **Pushed to your personal GitHub** (brain or home): follow GitHub's guide "Removing sensitive data from a repository". It ends with a force push, `git push --force --all` and `git push --force --tags`. Then ask GitHub support to purge cached views.
- **Reached another company's repository** (for example in a digest or a winner): that repository belongs to them. Tell that company too, and ask how they want it removed. Don't rewrite their history yourself.
- **Every workspace's `shared/` folder** is a local copy of the brain and may still hold the old content. Re-create it: first check that `<workspace>/shared` is the folder you mean (`ls <workspace>/shared` should show `lessons/` and `VERSION`), then `rm -rf <workspace>/shared` and `gtm sync <company-id>`.

**You're done when:**
- the `scan_leaks.py` command from Contain step 3 finds nothing on the brain and on every workspace;
- `git -C <folder> log --oneline -S '<name>' --all` prints nothing in any folder you rewrote;
- `gtm validate ~/gtm/gtm-review/shared` passes.

Then turn the automated jobs back on with `gtm schedule`, and push the brain: `git -C ~/gtm/gtm-review/shared push`, then the same with `push --tags`.

## Notify

- **The company whose information leaked**: tell them what leaked, where it went, who could see it, and what you removed. Do this as soon as you know the scope, and within a day. Use the security or data contact you agreed at onboarding.
- **The company it reached**, if it reached another company's repository or the brain copy in their workspace: tell them content that wasn't theirs was in their repository, and that it has been removed.
- Keep it factual. Don't speculate, and don't copy the leaked content into the notice.

## Review

Within a week, write down how it got through:
- which control should have stopped it (the guard's G1, G7 or G8, validation, the denylist, the sharing gate);
- why it didn't. Was a name missing from the registry? Was an alias too short (terms under 3 characters are ignored)?

Add the missing name or alias to `~/gtm/gtm-review/registry/clients.json`. If the code missed it, fix the gap with a test before the next weekly review.
