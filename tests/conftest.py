import pytest


@pytest.fixture(autouse=True)
def cursor_key(monkeypatch):
    """PostgreSQL-mode apps refuse to start without a cursor signing key (issue #44)."""
    key = "synthetic-test-cursor-key-0123456789"
    monkeypatch.setenv("NORTHSTAR_CURSOR_KEY", key)
    return key
