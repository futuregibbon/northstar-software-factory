from contextlib import contextmanager

from fastapi.testclient import TestClient

from northstar_orders.main import create_app
from northstar_orders.postgresql.runtime import StorageUnavailable


class FakeDatabase:
    def __init__(self, fail):
        self.fail = fail

    @contextmanager
    def operation(self):
        if self.fail:
            raise StorageUnavailable("connection_unavailable")
        yield self

    def execute(self, _sql):
        return None


class FakeRepository:
    def __init__(self, fail):
        self.database = FakeDatabase(fail)


def client(tmp_path, fail=None):
    app = create_app(tmp_path / "orders.db")
    test_client = TestClient(app)
    test_client.__enter__()
    if fail is not None:
        app.state.repository = FakeRepository(fail)
    return test_client


def test_liveness(tmp_path):
    assert client(tmp_path, True).get("/healthz").json() == {"status": "ok"}


def test_readiness_ok(tmp_path):
    response = client(tmp_path, False).get("/readyz")
    assert (response.status_code, response.json()) == (200, {"status": "ready"})


def test_readiness_503_without_details(tmp_path):
    response = client(tmp_path, True).get("/readyz")
    assert (response.status_code, response.json()) == (503, {"status": "unavailable"})


def test_unauthenticated_orders_carry_request_id():
    from uuid import UUID

    class Anonymous:
        @staticmethod
        def resolve(_cookie):
            return None

    app = create_app()
    app.state.authentication = Anonymous()
    http = TestClient(app, raise_server_exceptions=False)
    response = http.get("/orders")
    assert response.status_code == 401
    assert UUID(response.headers["X-Request-ID"]).version == 4
    echoed = http.get("/orders", headers={"X-Request-ID": "abc-1"})
    assert echoed.headers["X-Request-ID"] == "abc-1"


def test_failure_in_auth_still_carries_request_id():
    from uuid import UUID

    # No app.state.authentication: current_session raises AttributeError.
    response = TestClient(create_app(), raise_server_exceptions=False).get("/orders")
    assert response.status_code == 500
    assert UUID(response.headers["X-Request-ID"]).version == 4


def test_not_in_schema(tmp_path):
    paths = client(tmp_path).get("/openapi.json").json()["paths"]
    assert "/healthz" not in paths and "/readyz" not in paths
