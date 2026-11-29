"""Run the real Orders API and its Node HTTP integration tests in isolation."""

from contextlib import closing
import http.client
import os
from pathlib import Path
import signal
import socket
import sqlite3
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


def wait_for_api(server, port, check_interruption):
    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        check_interruption()
        if server.poll() is not None:
            raise RuntimeError(f"Uvicorn exited during startup (status {server.returncode})")
        probe = http.client.HTTPConnection("127.0.0.1", port, timeout=0.25)
        try:
            probe.request("GET", "/orders")
            status = probe.getresponse().status
        except (OSError, http.client.HTTPException):
            time.sleep(0.05)
        else:
            if status != 200:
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


def run_suite(directory, check_interruption, *, legacy=False):
    env = {key: value for key, value in os.environ.items() if not key.startswith("UVICORN_")}
    path = directory / "orders.sqlite3"
    if legacy:
        seed_legacy_database(path)
    env["NORTHSTAR_DATABASE_PATH"] = str(path)
    with (directory / "uvicorn.log").open("w+b") as server_log:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
                fd = listener.fileno()
                server = subprocess.Popen(
                    [sys.executable, "-m", "uvicorn", "northstar_orders.main:app",
                     "--fd", str(fd), "--lifespan", "on", "--timeout-graceful-shutdown", "2"],
                    cwd=REPO_ROOT, env=env, pass_fds=(fd,), start_new_session=True,
                    stdout=server_log, stderr=subprocess.STDOUT,
                )
            try:
                wait_for_api(server, port, check_interruption)
                tests = subprocess.Popen(
                    ["node", "--test", "--test-isolation=none", str(SUITE)],
                    cwd=REPO_ROOT, start_new_session=True,
                    env={
                        **os.environ,
                        "NORTHSTAR_TEST_ORIGIN": f"http://127.0.0.1:{port}",
                        "NORTHSTAR_TEST_DATABASE": "legacy" if legacy else "fresh",
                    },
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
