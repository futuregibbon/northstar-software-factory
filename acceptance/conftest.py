"""Shared acceptance fixtures, plus the no-skip rule.

This file is part of the exam: CI always uses main's copy, so a pull request
cannot weaken it.

`pg_client` is an authenticated client of the real product path: the API with
login, backed by a disposable PostgreSQL container. It reuses the integration
suite's harness. It needs local Docker and NORTHSTAR_STAGE2_DOCKER_TESTS=1;
without them its tests skip.

A skipped test counts as a pass. So when NORTHSTAR_ACCEPTANCE_NO_SKIPS=1 (set
by the Acceptance workflow), any skip is reported as a failure instead.
"""

import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "integration"))

from security_fixtures import authenticated_client  # noqa: E402
from test_postgresql_application import app_accounts, app_target  # noqa: E402,F401
from test_postgresql_stage2 import isolated_pg  # noqa: E402,F401


@pytest.fixture
def pg_client(app_target, app_accounts):
    with authenticated_client(app_accounts[1]["operator"]) as client:
        yield client


@pytest.fixture
def pg_admin(app_target):
    """Run SQL as the database administrator, to check what really landed."""
    _settings, _connect, _close, admin = app_target
    return admin


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.skipped and os.environ.get("NORTHSTAR_ACCEPTANCE_NO_SKIPS") == "1":
        report.outcome = "failed"
        report.longrepr = f"Skips are failures in this acceptance run: {report.longrepr}"
