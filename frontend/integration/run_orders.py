"""Run the real Orders API and its Node HTTP integration tests in isolation."""

from contextlib import closing
import http.client
import os
from pathlib import Path
import signal
import socket
import sqlite3
import ssl
import json
import subprocess
import sys
import tempfile
import time

READY_TIMEOUT = 10
TEST_TIMEOUT = 30
SHUTDOWN_TIMEOUT = 5
SUITE = Path(__file__).with_name("orders-http.mjs").resolve()
REPO_ROOT = SUITE.parents[2]
LEGACY_FIXTURES = REPO_ROOT / "tests" / "fixtures"


def wait_for_api(server, port, check_interruption, *, certificate=None):
    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        check_interruption()
        if server.poll() is not None:
            raise RuntimeError(f"Uvicorn exited during startup (status {server.returncode})")
        probe = (http.client.HTTPSConnection("127.0.0.1", port, timeout=0.25,
                                             context=ssl.create_default_context(cafile=certificate))
                 if certificate else http.client.HTTPConnection("127.0.0.1", port, timeout=0.25))
        try:
            probe.request("GET", "/orders")
            status = probe.getresponse().status
        except (OSError, http.client.HTTPException):
            time.sleep(0.05)
        else:
            if status != (401 if certificate else 200):
                raise RuntimeError(f"Orders readiness probe returned HTTP {status}")
            return
        finally:
            probe.close()
    raise RuntimeError(f"Orders API did not become ready within {READY_TIMEOUT} seconds")


def wait_for_tests(tests, check_interruption):
    deadline = time.monotonic() + TEST_TIMEOUT
    while (remaining := deadline - time.monotonic()) > 0:
        check_interruption()
        try:
            return tests.wait(timeout=min(remaining, 0.25))
        except subprocess.TimeoutExpired:
            continue
    raise RuntimeError(f"Node integration tests exceeded {TEST_TIMEOUT} seconds")


def stop_process(process, name):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=SHUTDOWN_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=SHUTDOWN_TIMEOUT)
        raise RuntimeError(f"{name} required forced shutdown")


def seed_legacy_database(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for name in ("orders-v0.sql", "orders-v0-seed.sql"):
            connection.executescript((LEGACY_FIXTURES / name).read_text())


def sqlite_test_app():
    from northstar_orders.main import create_app

    return create_app(Path(os.environ["NORTHSTAR_TEST_SQLITE_PATH"]))


def issue_test_certificate(directory):
    key, certificate = directory / "https-key.pem", directory / "https-cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-out", str(certificate), "-keyout", str(key)],
                   check=True, capture_output=True, timeout=10)
    return key, certificate


def run_suite(directory, check_interruption, *, legacy=False, pg_environment=None,
              account_file=None, credentials=None):
    env = {"PATH": os.environ["PATH"]}
    certificate = None
    if pg_environment is None:
        path = directory / "orders.sqlite3"
        if legacy:
            seed_legacy_database(path)
        env["NORTHSTAR_TEST_SQLITE_PATH"] = str(path)
        entrypoint = ["frontend.integration.run_orders:sqlite_test_app", "--factory"]
    else:
        env.update(pg_environment)
        env["NORTHSTAR_CURSOR_KEY"] = "synthetic-http-test-cursor-key-0123456789"
        if account_file is None or credentials is None:
            raise ValueError("PostgreSQL HTTP tests require isolated authentication fixtures")
        key, certificate = issue_test_certificate(directory)
        env["NORTHSTAR_AUTH_ACCOUNTS_FILE"] = str(account_file)
        entrypoint = ["northstar_orders.main:app", "--ssl-keyfile", str(key), "--ssl-certfile", str(certificate)]
        credential_path = directory / "http-test-account.json"
        credential_path.touch(mode=0o600, exist_ok=False)
        credential_path.write_text(json.dumps(credentials), encoding="utf-8")
    with (directory / "uvicorn.log").open("w+b") as server_log:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
                fd = listener.fileno()
                origin = f"{'https' if certificate else 'http'}://127.0.0.1:{port}"
                if certificate:
                    env["NORTHSTAR_AUTH_ORIGIN"] = origin
                server = subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", *entrypoint,
                     "--fd", str(fd), "--lifespan", "on", "--timeout-graceful-shutdown", "2"],
                    cwd=REPO_ROOT, env=env, pass_fds=(fd,), start_new_session=True,
                    stdout=server_log, stderr=subprocess.STDOUT,
                )
            try:
                wait_for_api(server, port, check_interruption, certificate=certificate)
                node_env = {"PATH": os.environ["PATH"], "NORTHSTAR_TEST_ORIGIN": origin,
                            "NORTHSTAR_TEST_DATABASE": "legacy" if legacy else "fresh"}
                if certificate:
                    node_env.update(NODE_EXTRA_CA_CERTS=str(certificate),
                                    NORTHSTAR_TEST_AUTH_FILE=str(credential_path))
                tests = subprocess.Popen(
                    ["node", "--test", "--test-isolation=none", str(SUITE)],
                    cwd=REPO_ROOT, start_new_session=True,
                    env=node_env,
                )
                try:
                    status = wait_for_tests(tests, check_interruption)
                    if status:
                        raise RuntimeError(f"Node integration tests exited with status {status}")
                finally:
                    stop_process(tests, "Node")
                if server.poll() is not None:
                    raise RuntimeError(f"Uvicorn exited during verification (status {server.returncode})")
            finally:
                stop_process(server, "Uvicorn")
            check_interruption()
        except Exception:
            server_log.seek(max(0, os.fstat(server_log.fileno()).st_size - 16_384))
            diagnostics = server_log.read().decode(errors="replace").strip()
            if diagnostics:
                print(f"Uvicorn log (last 16 KiB):\n{diagnostics}", file=sys.stderr)
            raise


def main():
    interrupted = None

    def record_signal(signum, _frame):
        nonlocal interrupted
        if interrupted is None:
            interrupted = signum

    def check_interruption():
        if interrupted is not None:
            raise RuntimeError(f"Interrupted by {signal.Signals(interrupted).name}")

    signal.signal(signal.SIGINT, record_signal)
    signal.signal(signal.SIGTERM, record_signal)
    try:
        with tempfile.TemporaryDirectory(prefix="northstar-orders-http-") as directory:
            for mode in ("fresh", "legacy"):
                check_interruption()
                sandbox = Path(directory) / mode
                sandbox.mkdir()
                run_suite(sandbox, check_interruption, legacy=mode == "legacy")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"Orders HTTP integration failed: {error}", file=sys.stderr)
        return 128 + interrupted if interrupted is not None else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
