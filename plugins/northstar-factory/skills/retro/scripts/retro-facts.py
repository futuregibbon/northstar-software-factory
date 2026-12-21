#!/usr/bin/env python3
"""Facts about one factory run, gathered with gh. No model involved.

Usage: retro-facts.py PR_NUMBER [--repo OWNER/NAME]

Prints Markdown: timings, reviewer verdicts, fix rounds, human interventions,
and cost if the repo has scripts/run-cost.py.
"""

import argparse
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

BOTS = {"github-actions[bot]", "claude", "claude[bot]"}


def gh(*args):
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout)


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def span(a, b):
    if not (a and b):
        return "n/a"
    mins = int((b - a).total_seconds() // 60)
    return f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("pr", type=int)
    p.add_argument("--repo")
    a = p.parse_args()
    repo_args = ["-R", a.repo] if a.repo else []
    repo = a.repo or gh("repo", "view", "--json", "nameWithOwner")["nameWithOwner"]

    pr = gh("pr", "view", str(a.pr), *repo_args, "--json",
            "title,headRefName,createdAt,mergedAt,closedAt,state,closingIssuesReferences,commits,comments")
    issues = [i["number"] for i in pr["closingIssuesReferences"]]
    m = re.match(r"claude/issue-(\d+)-", pr["headRefName"])
    if not issues and m:
        issues = [int(m.group(1))]
    issue = issues[0] if issues else None

    labelled = None
    if issue:
        events = gh("api", f"repos/{repo}/issues/{issue}/timeline", "--paginate")
        for e in events:
            if e.get("event") == "labeled" and e["label"]["name"] == "claude":
                labelled = ts(e["created_at"])  # last 'claude' label wins (re-runs)

    opened, merged = ts(pr["createdAt"]), ts(pr["mergedAt"])
    verdicts = []
    for c in pr["comments"]:
        v = re.search(r"Verdict:\s*([A-Z ]+[A-Z])", c["body"])
        if v and c["author"]["login"] in BOTS:
            verdicts.append(v.group(1))
    stopped = any("stopping the review/fix loop" in c["body"] for c in pr["comments"])
    fix_rounds = sum(1 for c in pr["commits"] if c["messageHeadline"].startswith("Fix round"))
    human_commits = [c for c in pr["commits"]
                     if not ({x["login"] for x in c["authors"]} <= BOTS)]
    human_comments = [c for c in pr["comments"] if c["author"]["login"] not in BOTS]

    print(f"# Factory run: PR #{a.pr} — {pr['title']}\n")
    print(f"- Issue: {'#' + str(issue) if issue else 'none linked'}")
    print(f"- State: {pr['state']}")
    print(f"- Label → PR opened (agent build time): {span(labelled, opened)}")
    print(f"- PR opened → merged (review, fixes, human wait): {span(opened, merged)}")
    print(f"- Label → merged (end to end): {span(labelled, merged)}")
    print(f"- Reviewer verdicts in order: {', '.join(verdicts) or 'none'}")
    print(f"- Fix rounds: {fix_rounds}{' (round limit hit, loop stopped)' if stopped else ''}")
    print(f"- Human commits on the branch (interventions): {len(human_commits)}")
    for c in human_commits:
        print(f"  - {c['oid'][:7]} {c['messageHeadline']}")
    print(f"- Human comments on the PR: {len(human_comments)}")

    cost_script = Path("scripts/run-cost.py")
    print("\n## Cost\n")
    if cost_script.exists():
        cmd = ["python3", str(cost_script), "--pr", str(a.pr)] + (["--issue", str(issue)] if issue else [])
        r = subprocess.run(cmd, capture_output=True, text=True)
        print(r.stdout.strip() or f"run-cost.py gave no output: {r.stderr.strip()[:300]}")
    else:
        print("No scripts/run-cost.py in this repo, so cost is not measured.")


if __name__ == "__main__":
    main()
