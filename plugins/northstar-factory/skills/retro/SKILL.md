---
name: retro
description: Retrospective on one factory run (issue → agent PR → review → merge) - timings, verdicts, fix rounds, human interventions and cost. Use when asked to review how a factory PR went.
argument-hint: PR_NUMBER
disable-model-invocation: true
---

# Factory run retrospective

1. Run `scripts/retro-facts.py $ARGUMENTS` from this skill's base directory, with the repository root as the working directory (so it can find `scripts/run-cost.py`). Add `--repo OWNER/NAME` if `gh` can't infer the repo. Print its output unchanged: these are the facts, and you must not restate or round them.
2. If you need more detail on a verdict or fix, read the reviewer comments with `gh pr view N --comments`. Read no more than that.
3. Then write at most five bullets under **## Reading**:
   - Where the time went: agent work or waiting for a human?
   - Did the review → fix loop earn its cost? Name what the fix round changed.
   - Any human intervention, and what it says about the spec or the factory.
   - One concrete change to the factory or the spec template, or "none".
4. Never invent a number. If a fact is missing, say it's missing.
