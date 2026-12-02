"""Distinct adversarial cases retained from the independent Week 3 review."""

from contextlib import closing

from fastapi.testclient import TestClient

from northstar_orders.auth import COOKIE
from northstar_orders.main import create_app
from security_fixtures import LOGIN_HEADERS, ORIGIN, authenticate
from test_postgresql_application import app_accounts, app_target, payload  # noqa: F401
from test_postgresql_stage2 import isolated_pg  # noqa: F401
from test_week3_security import FIRST, SECOND, persisted, security_accounts, seed_import  # noqa: F401


def test_independent_adversarial_probes(app_target, security_accounts, tmp_path):
    baseline = seed_import(app_target, tmp_path)
    _, connect, _, _ = app_target
    _, credentials = security_accounts
    app = create_app()
    with TestClient(app, base_url=ORIGIN) as anon, closing(TestClient(app, base_url=ORIGIN)) as operator, \
            closing(TestClient(app, base_url=ORIGIN)) as viewer:
        aliases = [
            ("GET", "/orders/"), ("GET", f"/orders/{FIRST}/"), ("HEAD", "/orders"),
            ("OPTIONS", "/orders"), ("GET", "/%6Frders"), ("GET", "/orders?limit=1"),
            ("GET", f"/orders/{FIRST.upper()}"), ("GET", f"/orders/{FIRST.replace('-', '')}"),
        ]
        for method, path in aliases:
            result = anon.request(method, path, follow_redirects=False)
            assert result.status_code in (401, 404, 405, 307) and b"only" not in result.content, (method, path)
        for path in ("/docs", "/openapi.json", "/redoc"):
            assert b"only" not in anon.get(path).content, path
        preflight = anon.options("/orders", headers={"Origin": "https://evil.invalid",
                                                     "Access-Control-Request-Method": "POST"})
        assert "access-control-allow-origin" not in preflight.headers
        assert anon.post("/orders", json={**payload(), "tenant_id": "x"},
                         headers={"Origin": ORIGIN}).status_code == 401
        assert anon.get("/auth/session").status_code == 401
        assert anon.post("/auth/logout", headers={"Origin": ORIGIN}).status_code == 401

        planted = "A" * 43
        result = viewer.post("/auth/login", headers={**LOGIN_HEADERS, "Cookie": f"{COOKIE}={planted}"},
                             json=credentials["viewer-a"])
        issued = viewer.cookies.get(COOKIE)
        assert result.status_code == 204 and issued and issued != planted
        assert anon.get("/orders", headers={"Cookie": f"{COOKIE}={planted}"}).status_code == 401
        viewer_account = credentials["viewer-a"]
        for change in ({"role": "operator"}, {"login": "viewer-a "}, {"login": "VIEWER-A"}):
            result = anon.post("/auth/login", headers=LOGIN_HEADERS, json={**viewer_account, **change})
            assert result.status_code == 401 and result.json() == {"detail": "Invalid credentials"}, change
        assert anon.post("/auth/login", headers={**LOGIN_HEADERS, "Content-Type": "text/plain"},
                         content=b"{}").status_code == 415

        authenticate(viewer, viewer_account)
        assert viewer.post("/orders", json=payload(), headers={"X-Role": "operator"}).status_code == 403
        session = authenticate(operator, credentials["operator-a"])
        session_cookie = f"{COOKIE}={operator.cookies[COOKIE]}"
        csrf = session["csrf_token"]
        for origin in (None, "null", ORIGIN + "/", ORIGIN.replace("https:", "http:")):
            headers = {"Cookie": session_cookie, "X-CSRF-Token": csrf}
            if origin is not None:
                headers["Origin"] = origin
            assert anon.post("/orders", json=payload(), headers=headers).status_code == 403, origin
        assert operator.post("/orders", json=payload(), headers={"X-CSRF-Token": ""}).status_code == 403
        duplicates = [("Origin", ORIGIN), ("Origin", ORIGIN), ("X-CSRF-Token", csrf),
                      ("Cookie", session_cookie)]
        assert anon.post("/orders", json=payload(), headers=duplicates).status_code == 403
        assert operator.get(f"/orders/{SECOND.upper()}").status_code == 404
        for query in ("tenant=synthetic-tenant-b", "limit=1&limit=2&tenant_id=x", "Limit=1"):
            assert operator.get(f"/orders?{query}").status_code == 422, query
        validation = operator.get("/orders?limit=0")
        assert validation.status_code == 422 and "input" not in validation.text

        assert operator.post("/auth/logout").status_code == 204
        replay = {"Cookie": session_cookie, "Origin": ORIGIN, "X-CSRF-Token": csrf}
        assert anon.post("/orders", json=payload(), headers=replay).status_code == 401
        replacement = authenticate(operator, credentials["operator-a"])
        assert replacement["csrf_token"] != csrf
        assert operator.post("/orders", json=payload(), headers={"X-CSRF-Token": csrf}).status_code == 403

        before_switch = f"{COOKIE}={operator.cookies[COOKIE]}"
        login = operator.post("/auth/login", headers=LOGIN_HEADERS, json=credentials["operator-b"])
        assert login.status_code == 204 and login.headers.get("cache-control") == "no-store"
        # Supply only the old cookie. A stale CSRF header could mask failed revocation.
        assert anon.get("/orders", headers={"Cookie": before_switch}).status_code == 401
        switched = operator.get("/auth/session")
        assert switched.status_code == 200 and switched.headers.get("cache-control") == "no-store"
        assert switched.json()["user_id"] == "operator-b"

    with connect("northstar_migrator") as db:
        assert persisted(db) == baseline
