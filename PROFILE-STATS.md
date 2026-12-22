# What updates daily

The existing 06:30 UTC GitHub Action rebuilds the README, its wide/narrow and light/dark images, and the versioned last-good snapshot. It needs no PAT. Run `python scripts/build_profile.py --offline` to reproduce the checked-in view; omit the flag for a live refresh. Run `python -m unittest discover -s tests` to check the policy.

**PRs:** Complete public GitHub searches update authored, merged and open counts. The upstream panel explicitly excludes owner-repository and fork PRs, including collaborator-fork merges. It orders by merger timestamp, shows at most three and retains their full titles in accessible text. In the source table, “merged by” is distinct from authorship: for the five named projects only, a paginated GitHub GraphQL query counts actual merger logins, using the workflow token or retaining its last known value. An unmeasured value is not zero. API failures, truncated searches and inconsistent pagination retain the previous measurement, not a floor.

**Issues:** Two issue-only public searches count open and closed issues authored by ZenzerJs, including issues in owner repositories. Closed does not necessarily mean fixed. Both searches must finish before replacing the last verified pair; an old snapshot without a measurement displays “not yet verified.”

**Tests:** Counts are passed suite executions, not assertions, lines of test code, or unique test cases across every repository. Header scope: ResumeForge, Ai-Lab, portfolio and Stacktris (2,087 at seed). Ripple is reported separately: its last offline push CI need not test the latest ledger commit. Verify the date, SHA, run and attempt in the README. Stable snapshots don't change just because a refresh ran.

## Producing fresh, machine-readable counts

The initial suite counts come from the linked CI runs. None of those historical runs exported this protocol. Until a project adopts it, its verified seed is retained; an ordinary successful run with no report does not update the number or date. Producer changes are separate from this profile patch.

In a trusted workflow's existing test job, parse the real runner's structured JSON or JUnit output (not console text) after a successful test command. Write a validated positive integer to a step output named `passed`. Add a no-op reporting step whose display name publishes the count to the jobs API:

```yaml
- name: profile-tests/v1 vitest ${{ steps.test_count.outputs.passed }}
  run: ':'
```

For each tracked repo, `scripts/profile_stats.py:SPECS` is the allowlist of workflow IDs, expected suite keys and reporting job names. One complete report per suite is required. For Stacktris report once from the canonical 3.12 matrix job; identical reports from multiple allowed jobs are deduplicated, inconsistent ones reject the snapshot. Use the original source run's own repository, successful main push, workflow file and ID, exact attempt and head SHA. Partial jobs, failed/ambiguous suites and mismatched inputs never promote the snapshot. A changed default branch, workflow path/ID, suite selection or job name requires an explicit configuration update. The public API does not expose structured test totals automatically. No logs, workflows or downloaded artifacts are executed by the profile builder.

Out of scope: privately visible work, badge awards, synthetic PR credit, and claims that all five projects were tested on the same date.
