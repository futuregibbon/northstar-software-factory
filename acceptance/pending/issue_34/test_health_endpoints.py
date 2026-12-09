"""Acceptance for issue #34: liveness and readiness endpoints.

Liveness (/healthz) must not depend on the database, so a database outage does
not get healthy tasks restarted. Readiness (/readyz) must report the outage
with a 503 that leaks nothing. Neither needs a login.
"""

from fastapi.testclient import TestClient
import pytest

from security_fixtures import ORIGIN


@pytest.fixture
def anonymous(app_target, app_accounts):
    """A client with no session, cookie, CSRF token or Origin header."""
    from northstar_orders.main import create_app
    with TestClient(create_app(), base_url=ORIGIN, raise_server_exceptions=False) as client:
        yield client


def database_down(app_target):
    _settings, _connect, _close, admin = app_target
    admin("ALTER ROLE northstar_app NOLOGIN;")


def test_1_liveness_answers_without_a_login(anonymous):
    response = anonymous.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_2_readiness_answers_without_a_login_when_the_database_is_up(anonymous):
    response = anonymous.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_3_readiness_is_503_and_leaks_nothing_when_the_database_is_down(anonymous, app_target):
    settings = app_target[0]
    database_down(app_target)
    response = anonymous.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    for secret in (settings["NORTHSTAR_PG_HOST"], settings["NORTHSTAR_PG_PORT"],
                   settings["NORTHSTAR_PG_DATABASE"], "northstar_app", "psycopg"):
        assert secret not in response.text


def test_4_liveness_stays_200_when_the_database_is_down(anonymous, app_target):
    database_down(app_target)
    response = anonymous.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_5_readiness_recovers_when_the_database_comes_back(anonymous, app_target):
    _settings, _connect, _close, admin = app_target
    database_down(app_target)
    assert anonymous.get("/readyz").status_code == 503
    admin("ALTER ROLE northstar_app LOGIN;")
    assert anonymous.get("/readyz").status_code == 200


def test_6_health_endpoints_are_not_in_the_public_api_schema(anonymous):
    paths = anonymous.get("/openapi.json").json()["paths"]
    assert "/healthz" not in paths and "/readyz" not in paths
