# Runbook: bad lesson rollback

Use this runbook when a released lesson, pattern, anti-pattern or playbook is wrong. For example, it was promoted on evidence that later fell apart, it's hurting results where it's applied, or it breaks a company's rules. The fix is a new release that retires it. Released tags are never moved.

First decide how fast you need to act:
- **It's hurting results now**: do all three steps today.
- **It's wrong but nobody relies on it yet**: retire it at the next weekly review.

The learning loop also retires lessons by itself: those that score as `hurting` once applied, and those that high-confidence evidence contradicts. If it already did, there's nothing to roll back. Just `gtm sync` each workspace.

## Revert in gtm-shared-brain

Work in your shared brain (`~/gtm/gtm-review/shared`), on its main branch, with nothing uncommitted (`git status` says "nothing to commit"). If the scheduled loop might run while you work, pause it with `gtm schedule --remove` and turn it back on with `gtm schedule` at the end.

1. **Find the change** that brought it in: `git log --oneline -- lessons/<id>.md` (or `patterns/`, `anti-patterns/`, `playbooks/`).
2. **Pick one of two ways**:
   - **Retire it** (usually best, because it keeps the record). Ask Claude, in a review session (`gtm review`) or by editing the file directly, to set `status: deprecated` with a `deprecation_reason` in one plain sentence. Add `contradicted_by` if specific evidence disproves it.
   - **Revert the commit** if the change was wrong as a whole, for example a bad accepted review: `git revert <commit>`. If `git status` then shows conflicts only in `VERSION`, `CHANGELOG.md` or `index.json` (files every release rewrites), keep the current versions with `git checkout HEAD -- VERSION CHANGELOG.md index.json`, rebuild the index with `python3 ~/gtm/gtm-platform/scripts/build_index.py --root .`, then `git add VERSION CHANGELOG.md index.json && git revert --continue`. If any other file conflicts, run `git revert --abort` (nothing changes) and retire the entry instead.
3. **If it came from an automated run**, `gtm undo <run-id>` reverts the whole run in every repository it touched. The run id is in `~/gtm/logs/loop.log` and in the commit's `Gtm-Run` trailer.
4. **Validate**: `gtm validate ~/gtm/gtm-review/shared`.

## Patch release

```
gtm release patch --note "Retired <lesson-id>: <one-line reason>."
```

`gtm release` validates first and refuses if anything is wrong. A retirement publishes nothing new, so it's a patch. If the change also brings in new lessons, leave out `patch` and it picks `minor`. Then push the brain: `git push && git push --tags`.

## Client bump or pin previous tag

For each company workspace that uses the brain:
- **Bump** (normal): `gtm sync <company-id>`, then commit `SHARED_VERSION` in the workspace. Sessions stop offering the retired lesson. The Friday digest lists it as retired for any experiment that applied it.
- **Pin the previous tag** (when you can't release a fix yet): `gtm sync <company-id> --version <earlier X.Y.Z>`, then commit `SHARED_VERSION`. Remember to `gtm sync` forward once the fix is released. `gtm status` and session start show the version gap until you do.

Then check what used it:
- Running experiments that applied the lesson keep running. Their pre-registration is sealed, and changing them mid-test would spoil the result. Let them conclude, and note the rollback in the decision's notes.
- Planned experiments that apply it should be re-planned without it before launch.
- Tell the employer if a rollback changes what they were told to expect.
