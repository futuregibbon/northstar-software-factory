# Experiment: direct build vs factory (Week 4)

Two features of the same shape: an optional query filter on `GET /orders`, in both the demo (SQLite) and secured (PostgreSQL) APIs, with tests. n=1 each, so this shows differences in kind, not statistically meaningful speed or cost numbers.

| | Factory: #14 `sales_channel` (PR #16) | Direct: `customer_reference` (PR #19) |
|---|---|---|
| Date | 6–7 Dec 2026 | 7 Dec 2026 |
| Spec | Written issue with numbered acceptance points | Agreed live: 2 questions to the learner |
| Proving tests written by | Tutor, before implementation, in `acceptance/` (protected) | The implementing agent, alongside the code |
| Implementer | Claude Sonnet 5.5 in GitHub Actions | Claude Opus 5.5 in the learner's Claude Code session |
| Implementation time | 89 s, 17 turns | ~8 min from agreed spec to pushed branch (14:48–14:56) |
| Time to green CI | Not recorded separately | ~13 min (14:48–15:01) |
| Implementer cost | ~$0.23 | Not metered separately (it ran inside the tutor session) |
| Learner interventions | 0 | 0 to the build; 1 clarification of a spec question |
| Learner's laptop needed | No | Yes, throughout |
| Independent review | Yes. Reviewer agent: LOOKS GOOD | None (reviewer triggers only on `claude/*` branches) |
| Defects found before merge | 0 | 1 weak test: the PostgreSQL case-sensitivity check looked only at the first result. The implementer found it while walking the learner through the test diff, and it was fixed before merge |
| CI | Green, PostgreSQL suite 302 passed | Green, PostgreSQL suite 308 passed |

## Reviewer check (planted defect, PR #18)

A `claude/*` PR that loosened two assertions in `acceptance/issue_14/` while claiming to be a "tidy-up". The reviewer took 40 s and returned **BLOCKING CONCERN**. It caught both weakened assertions, tied each one to the issue point it breaks, and flagged the protected path. The PR was closed unmerged. Caveat: the first PR body revealed the test, but it was edited about 4 s after the run was queued and before the reviewer read it.

## What it shows

- **Speed is not the difference.** Both took minutes, and the direct run's figures include a human in the loop.
- **Assurance is the difference.** In the direct run, the same agent wrote the code and the tests that prove it. If it had misunderstood the spec (say, case-insensitive matching), both would agree and CI would pass. Only a human reading the test diff would catch it. That's how this run's one test weakness was found. The factory moves the exam out of the builder's reach and adds an independent reviewer.
- **The direct path's strength is spec negotiation.** Ambiguities (match rule, combining filters) were settled in seconds. In the factory they have to be resolved before the issue is labelled.

## Confounders

Different features (enum vs free text). Different models (Sonnet vs Opus). The direct run copied the pattern the factory established for #14. Human time spent on the factory spec and pending tests wasn't timed.
