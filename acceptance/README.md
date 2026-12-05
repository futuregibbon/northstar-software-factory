# Acceptance tests

These tests define **what "done" means** for a change. They are written by the
person asking for the change, not by the agent (or person) implementing it.

CI always runs the copy of this folder that is on `main`. Any edits a pull
request makes here are ignored when its own checks run. Changes to these tests
take effect only after they have been reviewed and merged on their own.

Run locally: `uv run pytest acceptance`
