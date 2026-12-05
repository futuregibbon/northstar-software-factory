# Software Factory Trust Boundaries and Separation of Duties

- **Identifier** ADR-002
- **Status** Accepted
- **Decision date** 3 December 2026
- **Scope** Northstar Software Factory v1
- **Approved by** Human engineering authority

## Context

AI implementation agents must be prevented from controlling their own acceptance criteria, weakening verification mechanisms, fabricating authoritative evidence, or authorising their own delivery.

## Decision

Separate these logical responsibilities. They may share a deployment where the trust boundaries and permissions can be enforced.

| Responsibility | Authority and duties |
| --- | --- |
| Human engineering authority | Approves intent and material architecture decisions, authorises exceptions, accepts risk, and approves delivery. |
| Specification agent | Proposes requirements and acceptance criteria. |
| Implementation agent | Implements approved changes and writes permitted development tests. |
| Independent verification service | Executes protected acceptance checks. |
| Independent review agent | Challenges implementation correctness, security, and architectural compliance. |
| Factory controller | Coordinates execution, enforces policy, and controls workflow transitions. |
| Delivery service | Performs explicitly authorised repository operations. |

## Mandatory architectural controls

- Separate the trusted control plane from untrusted agent execution. Apply least-privilege permissions and use isolated execution environments.
- Keep approved specifications, protected acceptance tests, fixtures, verification configuration, and factory policies outside the implementation agent's unilateral modification authority.
- Permit implementation agents to create and modify development tests within approved scope.
- Allow agents to propose changes to protected tests and specifications. Reserve authorisation for the human engineering authority and escalate disagreements about acceptance criteria to that authority for resolution.
- Bind independent verification and review evidence to the exact candidate revision. Material changes to the candidate invalidate affected verification and approval evidence.
- Block progression if mandatory evidence fails, is missing, or is invalid.
- Enforce permissions, workflow transitions, and acceptance gates deterministically.
- Bound retries, execution time, resource usage, and model expenditure.
- Make identities, decisions, changes, verification results, and approvals auditable.
- Prohibit agents from authorising their own acceptance or merge.
- Treat agent output, repository issues, and external content as untrusted inputs.

## Alternatives considered

1. **Single unrestricted implementation agent.** Rejected.
2. **Multiple agents or models with shared unrestricted permissions.** Rejected. Model diversity provides no security boundary.
3. **Fully manual verification.** Retained as a fallback. Independent verification through the factory is the default.
4. **Role-separated agents with deterministic enforcement.** Accepted.

## Consequences

This design improves assurance, traceability, reproducibility, and governance. It adds orchestration complexity, execution latency, policy maintenance, and potential model costs.

Git worktrees alone provide no security sandbox. Independent models may share blind spots, and protected acceptance tests may be incomplete.

## Incremental implementation

Week 4 targets a minimum viable local software factory with Codex as the implementation agent, Claude Code as the independent reviewer, a lightweight controller, scoped execution, deterministic gates, structured evidence, and human-controlled delivery.

Managed execution sandboxes, durable distributed orchestration, centralised policy, dynamic context assembly, specialised agent pools, centralised telemetry, and risk-tiered approval are deferred. Consider them in later increments when justified.

## Required verification

This ADR records accepted architectural requirements. Implementation status and independent verification results must be established separately. Claims of enforcement require independent verification.

The factory must ultimately demonstrate that each of the following prevents progression at its applicable workflow gate.

- Unauthorised changes to protected files
- Failed acceptance tests
- Missing mandatory evidence
- Stale approvals
- Attempted approval bypasses
