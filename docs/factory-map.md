# Factory map

Every control in the Northstar software factory: where it sits in the flow, why it exists, and the PR that added it.
Update this page in the same PR as any change to `.github/`, `acceptance/` or `scripts/verify.sh`.

## The flow

```mermaid
flowchart TD
    H1([Human writes issue + spec]):::human --> T[Tests PR: pending acceptance tests<br/>acceptance/pending/issue_N]:::human
    T --> L([Human adds label 'claude']):::human
    L --> I[Implementer agent<br/>Sonnet, ephemeral runner, 30 min, 40 turns]:::agent
    I --> V{{verify.sh before PR}}:::check
    V --> PR[PR on branch claude/...]:::agent
    PR --> CI{{CI: unit, PostgreSQL, frontend}}:::check
    PR --> ACC{{Acceptance: main's tests vs PR code<br/>required + pending, skips fail}}:::check
    CI & ACC --> GATE{Required checks green?}:::check
    GATE -- no --> STOP1[No AI review, no model cost]:::stop
    GATE -- yes --> RT{{Route model by changed paths}}:::check
    RT --> R[Reviewer agent<br/>Opus or Sonnet, read-only]:::agent
    R --> VER{{Shell reads verdict,<br/>counts rounds}}:::check
    VER -- CONCERNS, rounds left --> F[Fix agent pushes to same PR]:::agent
    F --> CI
    VER -- APPROVE, or limit hit --> HM([Human reviews + merges<br/>CODEOWNERS, ruleset]):::human
    HM --> P([Promote tests: pending -> required]):::human

    classDef human fill:#e8f0fd,stroke:#2f6fde
    classDef agent fill:#f2eafc,stroke:#8a4bd6
    classDef check fill:#e5f5ed,stroke:#1f8a5b
    classDef stop fill:#fdf3e1,stroke:#b7791f
```

Blue boxes are human decisions, purple boxes are agents (AI judgement) and green boxes are deterministic checks (code, not a model).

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
