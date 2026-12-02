"""Synthetic credentials and authenticated test clients."""

from contextlib import contextmanager
import json
from secrets import token_urlsafe

from fastapi.testclient import TestClient

from northstar_orders.auth import HASHER
from northstar_orders.main import create_app

ORIGIN = "https://127.0.0.1"
LOGIN_HEADERS = {"Origin": ORIGIN, "X-Northstar-Login": "1"}
TENANT_A = "synthetic-tenant"
TENANT_B = "synthetic-tenant-b"


class FixtureCredentials(dict):
    def __repr__(self):
        return "<synthetic credentials>"


def prepare_accounts(directory, entries):
    accounts = []
    credentials = {}
    for login, tenant_id, role, enabled in entries:
        password = token_urlsafe(24)
        credentials[login] = FixtureCredentials(login=login, password=password)
        accounts.append({"user_id": login, "login": login, "tenant_id": tenant_id,
                         "role": role, "enabled": enabled, "password_hash": HASHER.hash(password)})
    path = directory / "accounts.json"
    path.touch(mode=0o600, exist_ok=False)
    path.write_text(json.dumps(accounts), encoding="utf-8")
    return path, credentials


def authenticate(client, credentials):
    assert client.post("/auth/login", headers=LOGIN_HEADERS, json=credentials).status_code == 204
    response = client.get("/auth/session")
    assert response.status_code == 200
    client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]})
    return response.json()


@contextmanager
def authenticated_client(credentials, *, app=None):
    with TestClient(app or create_app(), base_url=ORIGIN, raise_server_exceptions=False) as client:
        authenticate(client, credentials)
        yield client
