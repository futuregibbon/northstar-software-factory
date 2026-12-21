# Factory map

Every control in the Northstar software factory: where it sits in the flow, why it exists, and the PR that added it.
Update this page in the same PR as any change to `.github/`, `acceptance/` or `scripts/verify.sh`.

## The flow

Each box group is one actor. The heading says what that actor is allowed to do.

```mermaid
flowchart TD
    subgraph YOU["You, the human: decide what to build, approve, merge"]
        H1([Describe the feature<br/>and write the tests that define done])
        H2([Say go: label the issue])
        H3([Final review and merge<br/>only you can approve changes<br/>to tests or factory rules])
        H4([Make the new tests permanent])
    end

    subgraph BUILD["Builder agent, Sonnet: on a throwaway machine, can push a branch and open a PR, cannot merge"]
        B1[Write the code]
        B2[Run the full test suite itself<br/>before asking for review]
        B3[Open a pull request]
    end

    subgraph CHECKS["Automatic checks, no AI: read-only, same answer every time"]
        C1{{Run the project's tests}}
        C2{{Run the agreed tests from main<br/>the PR's own copy is ignored}}
        C3{All passed?}
        C4{{Pick reviewer strength<br/>by what the PR changes}}
        C5{Problems found and<br/>fewer than 2 fix rounds used?}
    end

    subgraph REVIEW["Reviewer agent, Opus or Sonnet: can read code and comment, cannot change it"]
        R1[Review and give a verdict]
    end

    subgraph FIX["Fixer agent, Sonnet: can push to the same PR only"]
        F1[Address the review comments]
    end

    H1 --> H2 --> B1 --> B2 --> B3
    B3 --> C1 & C2 --> C3
    C3 -- no --> STOP[Stop: no AI review,<br/>no money spent]
    C3 -- yes --> C4 --> R1 --> C5
    C5 -- yes --> F1 --> C1
    C5 -- no --> H3 --> H4

    classDef human fill:#e8f0fd,stroke:#2f6fde
    classDef agent fill:#f2eafc,stroke:#8a4bd6
    classDef check fill:#e5f5ed,stroke:#1f8a5b
    classDef stop fill:#fdf3e1,stroke:#b7791f
    class H1,H2,H3,H4 human
    class B1,B2,B3,R1,F1 agent
    class C1,C2,C3,C4,C5 check
    class STOP stop
```

Blue is a human decision, purple is AI judgement, green is plain code that gives the same answer every time.

## Who can do what

| Actor | Can | Cannot | Limits |
|---|---|---|---|
| You | Write the tests, start work, approve changes to tests and factory rules, merge | (no limits: you are the final say) | |
| Builder agent (Sonnet) | Read the repo, push a `claude/` branch, open a PR | Merge; get its changes to tests or factory rules through without your approval; keep anything after the run | Fresh throwaway machine per run, deleted afterwards. 30 minutes, 40 steps. GitHub access token lasts about an hour. |
| Automatic checks | Read the code and run tests | Change anything | Run on every PR and every push to main |
| Reviewer agent (Opus or Sonnet) | Read the code, post a review comment | Push code, merge | 15 minutes, 20 steps. Opus for anything risky, Sonnet for docs only. |
| Fixer agent (Sonnet) | Push to the same PR | Merge, start new work | At most 2 rounds per PR, then it stops and waits for you |

## Controls

| # | Control | Where | Why it exists | Added |
|---|---|---|---|---|
| 1 | Acceptance tests come from `main`, not the PR | `acceptance.yml` | An agent must not mark its own homework. The PR's copy of `acceptance/` is replaced with main's copy before running. | #5 |
| 2 | Tests land before the code (pending → required) | `acceptance/pending/issue_N` | The definition of done is fixed by a human before any agent starts, so the target can't move. | #6, #14 |
| 3 | CODEOWNERS on `acceptance/` and `.github/` | `.github/CODEOWNERS` + ruleset | The files that define "checked" need a human's approval to change. | #8 |
| 4 | Label-triggered implementer | `claude-implementer.yml` | Work starts from a human decision (the label), runs without your laptop and leaves an audit trail on the issue. | #8 |
| 5 | Ephemeral runner, scoped token, timeouts, turn limits | implementer and reviewer jobs | A disposable sandbox and a short-lived GitHub App token limit how much damage a bad run can do and how much it can cost. | #8 |
| 6 | Implementer gets the same checks as CI (`verify.sh`) | `scripts/verify.sh` | Shift left: the agent finds its own failures before opening a PR, so fewer red PRs. | #10 |
| 7 | Reviewer agent, read-only, separate from implementer | `claude-reviewer.yml` | An independent second opinion. Different prompt and permissions, and it can't push. | #13 |
| 8 | Acceptance against real PostgreSQL; a skip is a failure | `acceptance.yml`, `conftest.py` | A test that silently skips looks green. Treating skips as failures closes that hole. | #20 |
| 9 | Implementer runs the PostgreSQL tests too (Docker in runner) | `claude-implementer.yml` | Same reason as 6: the agent's environment matches the gate's. | #23 |
| 10 | Run fails if no PR is opened; transcript kept | `claude-implementer.yml` | A silent "success" with no output hides failure. The transcript makes runs debuggable. | #29 |
| 11 | AI review waits for required checks and skips if any fail | `claude-reviewer.yml` | Deterministic gates before AI judgement. No money is spent reviewing code the tests already reject. | #33 |
| 12 | Review → fix rounds, at most 2; shell reads the verdict | `claude-reviewer.yml` | Lets the factory fix its own mistakes without looping for ever. The limit lives in code, not a prompt, so a model can't talk past it. | #39 |
| 13 | Agent commands stay in the foreground | implementer and fix prompts | In headless runs, a backgrounded `verify.sh` never reports back and the agent stalls. | #50 |
| 14 | Cost per run from transcripts | `scripts/run-cost.py` | You can't manage what you don't measure. The #52 run cost $0.78, and 56% of that was review. | #51 |
| 15 | Reviewer model routed by risk of changed paths | `claude-reviewer.yml` | Spend the strong model where a mistake is expensive. Docs-only PRs get Sonnet. Anything unclear defaults to Opus (fail safe). | #55 |
| 16 | Every test change goes to Opus | `claude-reviewer.yml` | Tests define "done". A weakened test is the most expensive defect to miss. | #57 |
| 17 | Human merges; branch ruleset | GitHub ruleset | Final accountability stays with a person. Agents never merge. | Week 4 |

## Known gaps (tracked in the course checkpoint)

- Nothing fails CI when a PR adds a skip or deletes a non-acceptance test.
- A PR that adds or moves acceptance tests is graded on main's old layout.
- `acceptance-pending` runs every pending test, not only the linked issue's.
- The implementer runner has open internet access, and its OAuth token is long-lived (Week 7).
