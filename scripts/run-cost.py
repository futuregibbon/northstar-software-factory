#!/usr/bin/env python3
"""Cost per factory run, read from the agents' own transcripts.

Every agent step (implementer, reviewer, fix round) uploads the
claude-code-action execution file as an artifact. Its final "result" record
holds turns, duration, tokens and a cost per model. This script adds them up.

Costs are API list-price equivalents (costBasis "list"). The factory
authenticates with a subscription token, so they are not what was billed per
run, but they are the right unit for comparing designs and models.

Usage:
  scripts/run-cost.py --issue 44 --pr 48     # download transcripts with gh
  scripts/run-cost.py path/to/*.json          # or read local files
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

# Artifact names the workflows use. Order is the order steps happen in.
STEP_PATTERNS = [
    (r"implementer-transcript-issue-(\d+)$", "issue"),
    (r"review-transcript-pr-(\d+)-run-(\d+)$", "pr"),
    (r"fix-transcript-pr-(\d+)-round-(\d+)$", "pr"),
]


def artifact_matches(name, issue, pr):
    for pattern, kind in STEP_PATTERNS:
        m = re.match(pattern, name)
        if m:
            wanted = issue if kind == "issue" else pr
            return wanted is not None and int(m.group(1)) == wanted
    return False


def download(issue, pr, dest):
    """Fetch matching, unexpired transcript artifacts into dest/<name>/."""
    listing = subprocess.run(
        ["gh", "api", "--paginate", "repos/{owner}/{repo}/actions/artifacts?per_page=100",
         "--jq", ".artifacts[] | select(.expired | not) | [.name, .workflow_run.id, .created_at] | @tsv"],
        check=True, capture_output=True, text=True,
    ).stdout
    found = []
    for line in listing.splitlines():
        name, run_id, created = line.split("\t")
        if artifact_matches(name, issue, pr):
            subprocess.run(["gh", "run", "download", run_id, "-n", name, "-D", str(dest / name)],
                           check=True, capture_output=True)
            found.append((created, name))
    return [dest / name for _, name in sorted(found)]


def summarise(path):
    """One row from a transcript: the last 'result' record carries the totals."""
    files = [path] if path.is_file() else sorted(path.glob("*.json"))
    records = json.loads(files[0].read_text())
    result = next(r for r in reversed(records) if r.get("type") == "result")
    models = result.get("modelUsage", {})
    main = max(models, key=lambda m: models[m].get("costUSD", 0)) if models else "?"
    usage = result.get("usage", {})
    return {
        "step": path.name if path.is_dir() else path.stem,
        "model": main,
        "outcome": result.get("subtype", "?"),
        "turns": result.get("num_turns", 0),
        "minutes": result.get("duration_ms", 0) / 60000,
        "input": usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0),
        "cache_read": usage.get("cache_read_input_tokens", 0),
        "output": usage.get("output_tokens", 0),
        "cost": result.get("total_cost_usd", 0.0),
    }


def print_table(rows):
    print(f"{'step':<38} {'model':<18} {'outcome':<8} {'turns':>5} {'min':>5} "
          f"{'in+write':>9} {'cache rd':>9} {'out':>7} {'USD':>7}")
    for r in rows:
        print(f"{r['step']:<38} {r['model']:<18} {r['outcome']:<8} {r['turns']:>5} "
              f"{r['minutes']:>5.1f} {r['input']:>9,} {r['cache_read']:>9,} {r['output']:>7,} "
              f"{r['cost']:>7.3f}")
    total = sum(r["cost"] for r in rows)
    print(f"{'TOTAL (' + str(len(rows)) + ' agent runs)':<38} {'':<18} {'':<8} "
          f"{sum(r['turns'] for r in rows):>5} {sum(r['minutes'] for r in rows):>5.1f} "
          f"{sum(r['input'] for r in rows):>9,} {sum(r['cache_read'] for r in rows):>9,} "
          f"{sum(r['output'] for r in rows):>7,} {total:>7.3f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--issue", type=int, help="issue whose implementer transcript to include")
    parser.add_argument("--pr", type=int, help="PR whose review and fix transcripts to include")
    parser.add_argument("files", nargs="*", type=Path, help="local transcript files instead of gh")
    args = parser.parse_args()

    if args.files:
        paths = args.files
    elif args.issue or args.pr:
        tmp = Path(tempfile.mkdtemp(prefix="run-cost-"))
        paths = download(args.issue, args.pr, tmp)
    else:
        parser.error("give --issue/--pr or transcript files")
    if not paths:
        sys.exit("No transcripts found (artifacts expire after 7 days).")
    print_table([summarise(p) for p in paths])


if __name__ == "__main__":
    main()
