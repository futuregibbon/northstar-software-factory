"""Authenticated Orders acceptance on disposable PostgreSQL."""

from contextlib import ExitStack, closing
import sqlite3
from uuid import UUID

from fastapi.testclient import TestClient
import pytest

from northstar_orders.auth import COOKIE, SESSION_SECONDS, Authentication, LoginLimited, Credentials
from northstar_orders.database import initialize_database
from northstar_orders.main import create_app
from northstar_orders.postgresql import import_orders
from security_fixtures import LOGIN_HEADERS, ORIGIN, TENANT_A, TENANT_B, authenticate, prepare_accounts
from test_postgresql_application import app_accounts, app_target, payload
from test_postgresql_stage2 import isolated_pg

FIRST = "10000000-0000-4000-8000-000000000001"
SECOND = "10000000-0000-4000-8000-000000000002"
THIRD = "10000000-0000-4000-8000-000000000003"
FOURTH = "10000000-0000-4000-8000-000000000004"
UNMAPPED = "10000000-0000-4000-8000-000000000005"
ABSENT = "10000000-0000-4000-8000-000000000006"


@pytest.fixture
def security_accounts(app_target, tmp_path, monkeypatch):
    directory = tmp_path / "security"
    directory.mkdir(mode=0o700)
    path, credentials = prepare_accounts(directory, [
        ("operator-a", TENANT_A, "operator", True),
        ("viewer-a", TENANT_A, "viewer", True),
        ("operator-b", TENANT_B, "operator", True),
        ("disabled", TENANT_A, "operator", False),
    ])
    monkeypatch.setenv("NORTHSTAR_AUTH_ACCOUNTS_FILE", str(path))
    return path, credentials


def persisted(db):
    return tuple(db.execute(statement).fetchall() for statement in (
        "SELECT * FROM northstar.orders ORDER BY id",
        "SELECT * FROM northstar.order_items ORDER BY order_id, line_position",
        "SELECT * FROM northstar_migrations.import_receipt",
    ))


def seed_import(app_target, tmp_path):
    settings, connect, _, _ = app_target
    source = tmp_path / "security-import.sqlite3"
    initialize_database(source)
    records = [
        (FIRST, TENANT_A, "2026-01-02", "A-only-1"),
        (SECOND, TENANT_B, "2026-01-03", "B-only-1"),
        (THIRD, TENANT_A, "2026-01-02", "A-only-2"),
        (FOURTH, TENANT_B, "2026-01-01", "B-only-2"),
        (UNMAPPED, "unmapped", "2026-01-04", "unmapped-only"),
    ]
    with sqlite3.connect(source) as db:
        for identifier, tenant, date, sku in records:
            db.execute("INSERT INTO orders VALUES (?, ?, ?, 'GBP', 100, ?, 'unknown')",
                       (identifier, tenant, sku, date + "T10:00:00+00:00"))
            db.execute("INSERT INTO order_items VALUES (?, 0, ?, 1, 100)", (identifier, sku))
    snapshot = import_orders.preflight(source)
    with connect("northstar_migrator") as db:
        import_orders.import_snapshot(db, snapshot, database=settings["NORTHSTAR_PG_DATABASE"],
                                      expected_sha256=snapshot.sha256,
                                      target_id=UUID(settings["NORTHSTAR_PG_TARGET_ID"]))
        return persisted(db)


def test_permissions_bidirectional_isolation_and_preserved_import(app_target, security_accounts, tmp_path):
    baseline = seed_import(app_target, tmp_path)
    _, connect, _, _ = app_target
    _, credentials = security_accounts
    app = create_app()
    with TestClient(app, base_url=ORIGIN) as anonymous, ExitStack() as stack:
        for method, path in [("GET", "/orders"), ("GET", f"/orders/{FIRST}"), ("POST", "/orders")]:
            response = anonymous.request(method, path, json=payload() if method == "POST" else None)
            assert response.status_code == 401
            assert response.headers["Cache-Control"] == "no-store"

        assert anonymous.post("/orders", content="{", headers={"Content-Type": "application/json"}).status_code == 401

        clients = {}
        for name in ("viewer-a", "operator-a", "operator-b"):
            client = stack.enter_context(closing(TestClient(app, base_url=ORIGIN)))
            authenticate(client, credentials[name])
            clients[name] = client
        a, b, viewer = (clients[name] for name in ("operator-a", "operator-b", "viewer-a"))
        assert viewer.get(f"/orders/{FIRST}").status_code == 200
        assert viewer.get("/orders").json() == a.get("/orders").json()
        assert viewer.post("/orders", json=payload()).status_code == 403

        for client, tenant, own, foreign in (
            (a, TENANT_A, [FIRST, THIRD], SECOND),
            (b, TENANT_B, [SECOND, FOURTH], FIRST),
        ):
            missing = client.get(f"/orders/{ABSENT}")
            for identifier in (foreign, UNMAPPED):
                hidden = client.get(f"/orders/{identifier}")
                assert hidden.status_code == missing.status_code == 404
                assert hidden.content == missing.content
            pages = [client.get(f"/orders?limit=1&offset={offset}").json()["items"] for offset in range(3)]
            assert [[order["id"] for order in page] for page in pages] == [[own[0]], [own[1]], []]
            assert client.get("/orders?offset=9223372036854775808").json()["items"] == []
            for order in (pages[0][0], pages[1][0]):
                assert order["tenant_id"] == tenant
                assert order["items"][0]["sku"] == order["customer_reference"]
                assert order["sales_channel"] == "unknown"
            assert client.get("/orders?tenant_id=forged").status_code == 422
            assert client.post("/orders", json={**payload(), "tenant_id": "forged"}).status_code == 422
            assert client.post("/orders", json={**payload(), "role": "operator"}).status_code == 422
            assert client.get(f"/orders/{foreign}", headers={"X-Tenant-ID": "forged"}).status_code == 404

        with connect("northstar_migrator") as db:
            assert persisted(db) == baseline
        for client, tenant, other in ((a, TENANT_A, b), (b, TENANT_B, a)):
            response = client.post("/orders", json=payload(),
                                   headers={"X-Tenant-ID": "forged", "X-Role": "viewer", "X-User-ID": "forged"})
            assert response.status_code == 201
            assert response.json()["tenant_id"] == tenant
            assert client.get(response.headers["Location"]).json() == response.json()
            assert other.get(response.headers["Location"]).status_code == 404
        with connect("northstar_migrator") as db:
            orders, items, receipt = persisted(db)
            assert receipt == baseline[2]
            assert len(orders) == len(baseline[0]) + 2
            assert len(items) == len(baseline[1]) + 4
            assert set(baseline[0]) <= set(orders) and set(baseline[1]) <= set(items)


def test_cookie_rotation_csrf_expiry_logout_and_restart(app_target, security_accounts, caplog):
    _, credentials = security_accounts
    app = create_app()
    with TestClient(app, base_url=ORIGIN) as client, closing(TestClient(app, base_url=ORIGIN)) as other:
        clock = [100.0]
        app.state.authentication._clock = lambda: clock[0]
        supplied = credentials["operator-a"]
        for rejected in ({"login": "unknown", "password": supplied["password"]},
                         {"login": supplied["login"], "password": "incorrect-synthetic"},
                         credentials["disabled"]):
            failure = client.post("/auth/login", headers=LOGIN_HEADERS, json=rejected)
            assert failure.status_code == 401 and failure.json() == {"detail": "Invalid credentials"}
        assert client.post("/auth/login", headers={**LOGIN_HEADERS, "Origin": "https://alien.invalid"},
                           json=supplied).status_code == 403
        assert client.post("/auth/login", headers={"Origin": ORIGIN}, json=supplied).status_code == 403
        assert client.post("/auth/login", headers=LOGIN_HEADERS, json={"password": "x" * 5000}).status_code == 413
        login = client.post("/auth/login", headers=LOGIN_HEADERS, json=supplied)
        assert login.status_code == 204
        cookie = login.headers["Set-Cookie"].lower()
        assert cookie.startswith(COOKIE.lower() + "=")
        assert all(value in cookie for value in ("secure", "httponly", "samesite=strict", "path=/", "max-age=1800"))
        assert "domain=" not in cookie
        first = client.cookies[COOKIE]
        old_csrf = client.get("/auth/session").json()["csrf_token"]
        current = authenticate(client, supplied)
        second = client.cookies[COOKIE]
        assert first != second and current["csrf_token"] != old_csrf
        assert client.get("/orders", headers={"Cookie": f"{COOKIE}={first}"}).status_code == 401
        assert client.get("/orders", headers={"X-CSRF-Token": old_csrf}).status_code == 401
        foreign = authenticate(other, credentials["operator-b"])["csrf_token"]
        no_csrf = {"Cookie": f"{COOKIE}={second}", "Origin": ORIGIN}
        with closing(TestClient(app, base_url=ORIGIN)) as raw:
            assert raw.post("/orders", headers=no_csrf, json=payload()).status_code == 403
        for forged in ({"Origin": "https://alien.invalid"}, {"X-CSRF-Token": foreign}):
            assert client.post("/orders", headers=forged, json=payload()).status_code == 403
            assert client.post("/auth/logout", headers=forged).status_code == 403
        assert client.post("/orders", json=payload()).status_code == 201
        logout = client.post("/auth/logout")
        assert logout.status_code == 204 and "Max-Age=0" in logout.headers["Set-Cookie"]
        assert client.get("/orders", headers={"Cookie": f"{COOKIE}={second}"}).status_code == 401

        authenticate(client, supplied)
        active = client.cookies[COOKIE]
        clock[0] += SESSION_SECONDS - 1
        assert client.get("/orders").status_code == 200
        clock[0] += 1
        assert client.get("/orders").status_code == 401
        authenticate(client, supplied)
        active_on_restart = client.cookies[COOKIE]
    with TestClient(create_app(), base_url=ORIGIN) as restarted:
        assert restarted.get("/orders", headers={"Cookie": f"{COOKIE}={active_on_restart}"}).status_code == 401
    for forbidden in (supplied["password"], first, second, active, active_on_restart, foreign):
        assert forbidden not in caplog.text


def test_bounded_login_and_session_capacity(app_target, security_accounts):
    from northstar_orders.auth import load_accounts

    path, credentials = security_accounts
    now = [0.0]
    app = create_app()
    with TestClient(app, base_url=ORIGIN) as client:
        app.state.authentication = Authentication(ORIGIN, load_accounts(path), clock=lambda: now[0],
                                                  capacity=1, login_limit=2)
        authenticate(client, credentials["operator-a"])
        first = client.cookies[COOKIE]
        with closing(TestClient(app, base_url=ORIGIN)) as other:
            response = other.post("/auth/login", headers=LOGIN_HEADERS, json=credentials["operator-b"])
            assert response.status_code == 429
        assert client.post("/auth/login", headers=LOGIN_HEADERS, json=credentials["operator-a"]).status_code == 429
        now[0] += 60
        authenticate(client, credentials["operator-a"])
        assert client.cookies[COOKIE] != first
        auth = app.state.authentication
        assert auth._password_slots.acquire(blocking=False) and auth._password_slots.acquire(blocking=False)
        try:
            with pytest.raises(LoginLimited):
                auth.login(Credentials.model_validate(credentials["operator-a"]), None)
        finally:
            auth._password_slots.release()
            auth._password_slots.release()


def test_browser_https_identity_transition(app_target, security_accounts, tmp_path):
    from base64 import b64encode
    from hashlib import sha256
    import json
    import os
    from pathlib import Path
    import runpy
    import socket
    import ssl
    import subprocess
    import sys
    from time import monotonic, sleep
    from urllib.error import URLError
    from urllib.request import urlopen

    settings, _, close, _ = app_target
    account_file, credentials = security_accounts
    seed_import(app_target, tmp_path)
    close("northstar_migrator")
    root = Path(__file__).resolve().parents[2]
    runner = runpy.run_path(root / "frontend/integration/run_orders.py")
    key, certificate = runner["issue_test_certificate"](tmp_path)
    public = subprocess.check_output(["openssl", "x509", "-in", str(certificate), "-pubkey", "-noout"], timeout=5)
    spki = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=public, timeout=5)
    pin = b64encode(sha256(spki).digest()).decode()
    private = tmp_path / "browser-accounts.json"
    private.touch(mode=0o600, exist_ok=False)
    private.write_text(json.dumps(credentials), encoding="utf-8")

    browser = os.environ.get("NORTHSTAR_TEST_BROWSER")
    assert browser and Path(browser).is_file(), "Set NORTHSTAR_TEST_BROWSER to installed Chrome or Chromium"
    base_env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
                "NORTHSTAR_CURSOR_KEY": os.environ["NORTHSTAR_CURSOR_KEY"]}
    dist = tmp_path / "dist"
    subprocess.run(["node", str(root / "frontend/node_modules/vite/bin/vite.js"),
                    "build", "--outDir", str(dist)], cwd=root / "frontend", env=base_env,
                   check=True, timeout=30)
    with (tmp_path / "uvicorn.log").open("w+b") as api_log:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            fd = listener.fileno()
            origin = f"https://127.0.0.1:{port}"
            api = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "northstar_orders.web:create_web_app",
                 "--factory", "--fd", str(fd), "--no-access-log", "--lifespan", "on",
                 "--ssl-certfile", str(certificate), "--ssl-keyfile", str(key)],
                cwd=root, pass_fds=(fd,),
                env={**base_env, **settings, "NORTHSTAR_AUTH_ORIGIN": origin,
                     "NORTHSTAR_AUTH_ACCOUNTS_FILE": str(account_file), "NORTHSTAR_WEB_DIST": str(dist)},
                stdout=api_log, stderr=subprocess.STDOUT,
            )
        try:
            deadline = monotonic() + 12
            context = ssl.create_default_context(cafile=certificate)
            while True:
                assert api.poll() is None, "HTTPS test service exited"
                try:
                    with urlopen(origin, timeout=0.5, context=context) as response:
                        assert response.status == 200
                    break
                except URLError:
                    if monotonic() >= deadline:
                        raise
                    sleep(0.05)
            browser_env = {**base_env, "NORTHSTAR_BROWSER_ORIGIN": origin,
                           "NORTHSTAR_BROWSER_CERT_PIN": pin, "NORTHSTAR_BROWSER_ACCOUNTS": str(private),
                           "TMPDIR": str(tmp_path), "NODE_EXTRA_CA_CERTS": str(certificate),
                           "NORTHSTAR_TEST_BROWSER": browser}
            subprocess.run(["node", str(root / "frontend/integration/auth-browser.mjs")],
                           cwd=root, env=browser_env, check=True, timeout=45)
        except Exception:
            api_log.seek(0)
            print(api_log.read().decode(errors="replace")[-4000:])
            raise
        finally:
            runner["stop_process"](api, "Uvicorn")
