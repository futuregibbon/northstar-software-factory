# Acceptance tests

These tests define **what "done" means** for a change. They are written by the
person asking for the change, not by the agent (or person) implementing it.

CI always runs the copy of this folder that is on `main`. Any edits a pull
request makes here are ignored when its own checks run. Changes to these tests
take effect only after they have been reviewed and merged on their own.

## Pending tests (features not built yet)

Tests for a new feature are written from its issue and merged into
`pending/issue_<N>/` **before** the feature is built (like a BDD `@wip` tag).
They run in the separate `acceptance-pending` check, which doesn't block
other PRs. The PR implementing issue N must turn them green. Once it has
merged, a small PR moves the folder out of `pending/`, and from then on the
tests are required.

Run locally: `uv run pytest acceptance`
