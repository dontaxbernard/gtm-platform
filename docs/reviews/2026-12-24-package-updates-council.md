# AI review (llm-council): five package updates, 2026-12-24

Skill: llm-council (approved by the owner). Five advisors answered on their own, five reviewers judged the
anonymized answers, then a chairman gave the verdict. Every advisor, reviewer and chairman finished. Answers and
reviews are kept as condensed summaries, with every finding they raised.

## The question

Is this ready to propose as one pull request, with no follow-up needed? If not, exactly what must change first?
Dependabot opened five pull requests (62 to 66): autoevals 0.6.2, hypothesis 6.177.1, mypy 2.5.0, PyYAML 6.0.5 and
ruff 0.17.8. All were red because Dependabot's runs can't read `GTM_BANNED_DIGESTS`, and the autoevals one also
failed the test that names its exact version. This change holds all five, with that test and its doc updated.

## Advisors

Mapping for review: A = Executor, B = Contrarian, C = Outsider, D = Expansionist, E = First Principles.

- **A, Executor.** Ready when the suite is green. The "New dependency" line needs a real approval and a link. Close
  any of the five that stay open after the merge. Say that Dependabot's own problem remains.
- **B, Contrarian.** Not ready on the evidence: no defect in the change, but Bandit and Semgrep weren't listed, the
  regenerated `requirements-security.txt` had not been installed on Python 3.13, and the 4 December approval was for
  autoevals 0.6.0. Say why the root cause is deferred.
- **C, Outsider.** Not ready: PyYAML, the one package a customer's install uses, had no comparison. Explain why the
  security lock differs from Dependabot's.
- **D, Expansionist.** Ready. Offer the owner grouped Dependabot updates later, as a separate choice. Say whether the
  exact-version test is an approval step.
- **E, First Principles.** The change is ready; the cause is not solved. Don't loosen the exact-version test: it makes
  a person look when the scorer changes.

## Peer reviews

- Strongest: B (5 of 5). Biggest blind spot: D (3 of 5), C (2 of 5).
- Missed by all five: how to back out one bad package; main or a newer release moving before the merge; six open
  pull requests against "one at a time"; whether the other four fail only on the secret; how old the releases are,
  since new code would run in CI with the secret available.

## Checked before proposing

- Dependabot's logs: 62, 64, 65 and 66 failed only the secret test; 63 also failed the autoevals version test.
- `requirements-security.txt` installs with hashes on Python 3.13. Bandit and pip-audit are clean. It was regenerated
  with `uv` raising only PyYAML; Dependabot's version also dropped `pip` and rewrote unrelated lines.
- PyYAML 6.0.4 against 6.0.5: the 21 tracked YAML files and frontmatter blocks read the same. One difference: a number
  written with more than 1,000 colon-separated parts is now refused.
- autoevals 0.6.0 against 0.6.2: the two offline scorers the gate uses are unchanged.
- The releases were 7 to 11 days old, and none was withdrawn. The secret holds hashes, not names.
- Semgrep's rules are not available outside GitHub's run, so its result comes from the pull request's security scan.

## Chairman

Ready as one pull request with no code change, once the full suite passes on it, the description cites only approval
the owner gave, and it says that Dependabot's missing secret isn't fixed, what changed in PyYAML and how to roll
back. After the merge, confirm the five are closed.
