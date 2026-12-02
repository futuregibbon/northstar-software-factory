"""Rehearse a protected Stage 2 backup against disposable PostgreSQL 17.12."""

import argparse
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

ARTIFACTS = {
    "before-inventory.txt", "globals-no-passwords.sql", "target.dump",
    "target-archive-list.txt",
}
OWNER_LABEL = "northstar.stage2.restore"
IMAGE = "postgres:17.12-bookworm"
USER = "northstar_admin"
DATABASE = "northstar"


class RehearsalError(Exception):
    pass


def checked_backup(source, scratch):
    """Copy regular files to private staging and verify the exact copies used."""
    if not source.is_dir():
        raise RehearsalError("Backup directory does not exist")
    for name in sorted(ARTIFACTS | {"SHA256SUMS"}):
        try:
            with os.fdopen(os.open(source / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
                           "rb") as artifact:
                if not stat.S_ISREG(os.fstat(artifact.fileno()).st_mode):
                    raise RehearsalError(f"Backup artifact is not a regular file: {name}")
                with (scratch / name).open("wb") as staged:
                    shutil.copyfileobj(artifact, staged)
        except OSError:
            raise RehearsalError(f"Cannot read or stage required artifact: {name}") from None
    verified = set()
    for line in (scratch / "SHA256SUMS").read_bytes().splitlines():
        match = re.fullmatch(rb"([0-9a-fA-F]{64}) [ *](?:\./)?([^/]+)", line)
        if match is None:
            raise RehearsalError("Invalid SHA256SUMS entry")
        name = match[2].decode("ascii", errors="replace")
        if name not in ARTIFACTS or name in verified:
            raise RehearsalError("Unexpected or duplicate SHA256SUMS entry")
        with (scratch / name).open("rb") as staged:
            digest = hashlib.file_digest(staged, "sha256").hexdigest()
        if digest.encode("ascii") != match[1].lower():
            raise RehearsalError(f"Checksum mismatch: {name}")
        verified.add(name)
    if verified != ARTIFACTS:
        raise RehearsalError("SHA256SUMS does not cover all four required artifacts")


def globals_for_bootstrap(script):
    # initdb creates the original bootstrap identity and built-in objects.
    # Only its CREATE collides. Replay ALTER ROLE and grants unchanged.
    create = b"CREATE ROLE northstar_admin;"
    lines = script.split(b"\n")
    if lines.count(create) != 1:
        raise RehearsalError("Expected exactly one bootstrap CREATE ROLE in globals")
    if re.search(rb"(?i)\bPASSWORD\b", script):
        raise RehearsalError("Globals contain a password clause or unexpected password text")
    lines.remove(create)
    return b"\n".join(lines)


def data_contents(script):
    """Compare COPY text as row multisets, including duplicate and empty rows."""
    tables = {}
    sequences = Counter()
    table = None
    for line in script.split(b"\n"):
        if table is not None:
            if line == rb"\.":
                table = None
            else:
                tables[table][line] += 1
        elif line.startswith(b"COPY ") and line.endswith(b" FROM stdin;"):
            if line in tables:
                raise RehearsalError("Duplicate COPY block in data script")
            table = line
            tables[table] = Counter()
        elif line.startswith(b"SELECT pg_catalog.setval("):
            sequences[line] += 1
        elif line.startswith((b"INSERT ", b"SELECT pg_catalog.lo_", b"SELECT pg_catalog.lowrite")):
            raise RehearsalError("Data script uses an unsupported representation")
    if table is not None:
        raise RehearsalError("Unterminated COPY block in data script")
    return tables, sequences


def verify_inventory(before, after):
    def sections(inventory):
        identity, separator, rest = inventory.partition(b"(1 row)\n")
        if not separator or not re.search(
            rb"(?m)^ northstar +\| northstar_admin +\| 17\.12(?:[ \t(]|$)", identity
        ):
            raise RehearsalError("Inventory does not identify Northstar on PostgreSQL 17.12")
        return [line.rstrip() for line in rest.splitlines()]
    if sections(before) != sections(after):
        raise RehearsalError("Restored ownership, objects, ACLs or effective privileges differ from inventory")


def docker_host():
    endpoint = os.environ.get("NORTHSTAR_TEST_DOCKER_HOST", "unix:///var/run/docker.sock")
    if not re.fullmatch(r"unix:///(?!/)[^\s?#%\x00]+", endpoint) or not Path(endpoint[7:]).is_socket():
        raise RehearsalError("NORTHSTAR_TEST_DOCKER_HOST must point to a local Unix socket")
    return endpoint


def run(args, env, step, *, stdin=None, check=True):
    try:
        result = subprocess.run(args, env=env, input=stdin, capture_output=True, timeout=300)
    except FileNotFoundError:
        raise RehearsalError(f"{step} could not start (command unavailable)") from None
    except (OSError, subprocess.TimeoutExpired):
        raise RehearsalError(f"{step} did not complete") from None
    if check and result.returncode:
        state = re.search(rb"(?m)(?:ERROR|FATAL): +([0-9A-Z]{5})(?:$|:)", result.stderr)
        detail = f", SQLSTATE {state[1].decode()}" if state else ""
        raise RehearsalError(f"{step} failed (exit {result.returncode}{detail})")
    return result


def cleanup(docker, name, token):
    listing = docker("Find rehearsal container", "ps", "--all", "--no-trunc",
                     "--filter", f"name=^/{name}$",
                     "--format", '{{.ID}} {{.Label "' + OWNER_LABEL + '"}}').stdout.strip()
    if not listing:
        return
    match = re.fullmatch(rb"([a-f0-9]{64}) " + token.encode(), listing)
    if match is None:
        raise RehearsalError("Container ownership could not be established")
    container_id = match[1].decode()
    removed = docker("Remove rehearsal container", "rm", "-f", "-v", container_id, check=False)
    remaining = docker("Confirm removal", "ps", "--all", "--no-trunc",
                       "--filter", f"id={container_id}", "--format", "{{.ID}}").stdout.strip()
    if removed.returncode or remaining:
        raise RehearsalError("Container removal could not be confirmed")


def rehearse(source, scratch):
    checked_backup(source, scratch)
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"}
    version = run(["pg_restore", "--version"], env, "Check pg_restore version").stdout
    if not re.match(rb"pg_restore \(PostgreSQL\) 19\.0(?:\s|$)", version):
        raise RehearsalError("Put PostgreSQL 19.0 pg_restore on PATH")
    archive = str(scratch / "target.dump")

    def render(step, *options):
        return run(["pg_restore", *options, archive], env, step).stdout

    listing = render("Read archive TOC with pg_restore 19.0", "--list")
    recorded = (scratch / "target-archive-list.txt").read_bytes()

    def entries(toc):
        return [line for line in toc.splitlines() if line and not line.startswith(b";")]

    toc = entries(listing)
    if (toc != entries(recorded)
            or not re.search(rb"(?m)^;\s+dbname: northstar$", listing)
            or not re.search(rb"(?m)^;\s+Dumped from database version: 17\.12(?:[ (]|$)", listing)):
        raise RehearsalError("Archive identity or TOC differs from the expected Northstar backup")
    if any(re.match(rb"\d+; \d+ \d+ (?:BLOB|BLOBS|LARGE OBJECT|MATERIALIZED VIEW DATA)\b", line)
           for line in toc):
        raise RehearsalError("Archive contains an unsupported data object")
    globals_sql = globals_for_bootstrap((scratch / "globals-no-passwords.sql").read_bytes())
    restore_sql = render("Render archive with pg_restore 19.0", "--create", "--file=-")
    expected_data = data_contents(render("Render archive data", "--data-only", "--file=-"))
    table_count = sum(bool(re.match(rb"\d+; \d+ \d+ TABLE DATA ", line)) for line in toc)
    sequence_count = sum(bool(re.match(rb"\d+; \d+ \d+ SEQUENCE SET ", line)) for line in toc)
    if len(expected_data[0]) != table_count or expected_data[1].total() != sequence_count:
        raise RehearsalError("Rendered data does not cover archive table and sequence entries")
    baseline = (scratch / "before-inventory.txt").read_bytes()
    verify_inventory(baseline, baseline)
    inventory = Path(__file__).with_name("inventory.sql").read_bytes()

    token = secrets.token_hex(16)
    name = f"northstar-stage2-restore-{token}"
    config = scratch / "docker"
    config.mkdir()
    command = ["docker", "--config", str(config), "--host", docker_host()]
    docker_env = {**env, "POSTGRES_PASSWORD": secrets.token_hex(32)}

    def docker(step, *args, **options):
        return run([*command, *args], docker_env, step, **options)

    def psql(step, script, database="postgres", *options):
        return docker(step, "exec", "-i", name, "psql", "-X", "-w", "-v",
                      "ON_ERROR_STOP=1", "-v", "VERBOSITY=sqlstate", "-P", "pager=off",
                      "-h", "/var/run/postgresql", "-U", USER, "-d", database,
                      *options, "-f", "-", stdin=script).stdout

    try:
        docker("Start isolated PostgreSQL", "run", "--detach", "--pull=never", "--name", name,
               "--label", f"{OWNER_LABEL}={token}", "--network=none", "--log-driver=none",
               "--tmpfs", "/var/lib/postgresql/data:rw", "--env", "POSTGRES_PASSWORD",
               "--env", f"POSTGRES_USER={USER}", "--env", "POSTGRES_DB=postgres",
               "--env", "POSTGRES_HOST_AUTH_METHOD=scram-sha-256", IMAGE)
        deadline = time.monotonic() + 45
        # The image's temporary init server listens only on a Unix socket.
        while docker("Wait for PostgreSQL", "exec", name, "pg_isready", "-h", "127.0.0.1",
                     "-t", "1", check=False).returncode:
            if time.monotonic() >= deadline:
                raise RehearsalError("Isolated PostgreSQL did not become ready")
            time.sleep(0.25)
        if psql("Verify server version", b"SHOW server_version_num;\n", "postgres", "-At") != b"170012\n":
            raise RehearsalError("Isolated server version is not 17.12")
        psql("Restore password-free globals", globals_sql, "postgres", "--single-transaction")
        psql("Clear temporary bootstrap password", b"ALTER ROLE northstar_admin PASSWORD NULL;\n")
        psql("Replay PostgreSQL 19.0 archive SQL on 17.12", restore_sql)
        if psql("Check recovered role passwords",
                b"SELECT count(*) FROM pg_catalog.pg_authid WHERE rolpassword IS NOT NULL;\n",
                "postgres", "-At") != b"0\n":
            raise RehearsalError("A role password verifier remains in the rehearsal")
        verify_inventory(baseline, psql("Read restored inventory", inventory, DATABASE))
        restored_data = docker("Read restored table and sequence contents", "exec", name,
                               "pg_dump", "--data-only", "--no-password", "-h", "/var/run/postgresql",
                               "-U", USER, "-d", DATABASE).stdout
        if data_contents(restored_data) != expected_data:
            raise RehearsalError("Restored rows or sequence values differ from the archive")
    finally:
        # A failed Docker run can still leave a stopped container.
        active_error = sys.exc_info()[1]
        try:
            cleanup(docker, name, token)
        except (RehearsalError, KeyboardInterrupt) as error:
            previous = f"{active_error}. " if isinstance(active_error, RehearsalError) else ""
            detail = str(error) or "interrupted"
            raise RehearsalError(f"{previous}Cleanup failed for {name} ({detail})") from None
    return len(expected_data[0]), sum(map(Counter.total, expected_data[0].values()))


def interrupt(_signal, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup_directory", type=Path)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, interrupt)
    try:
        with tempfile.TemporaryDirectory(prefix="northstar-restore-") as private:
            tables, rows = rehearse(args.backup_directory, Path(private))
    except KeyboardInterrupt:
        print("Rehearsal interrupted", file=sys.stderr)
        return 1
    except (OSError, RehearsalError) as error:
        detail = str(error) if isinstance(error, RehearsalError) else "local file or scratch cleanup error"
        print(f"Rehearsal failed: {detail}", file=sys.stderr)
        return 1
    print("PASS Northstar on PostgreSQL 17.12; four checksums, password-free globals, "
          f"inventory and archive data verified ({tables} tables, {rows} rows); cleanup confirmed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
