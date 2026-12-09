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


def test_not_in_schema(tmp_path):
    paths = client(tmp_path).get("/openapi.json").json()["paths"]
    assert "/healthz" not in paths and "/readyz" not in paths
