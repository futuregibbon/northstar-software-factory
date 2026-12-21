# northstar-factory plugin

Claude Code tooling for the Northstar software factory.

| Skill | What it does |
|---|---|
| `/northstar-factory:retro PR` | Retrospective on one factory run: timings, reviewer verdicts, fix rounds, human interventions and cost (facts from a script, reading by the model) |

## Install

In any repo, inside Claude Code:

```
/plugin marketplace add futuregibbon/northstar-software-factory
/plugin install northstar-factory@northstar
```

To try a local change without installing: `claude --plugin-dir plugins/northstar-factory`.
