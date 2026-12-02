import hashlib
import importlib.util
from pathlib import Path
from subprocess import CompletedProcess

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ops/postgresql/rehearse_restore.py"
SPEC = importlib.util.spec_from_file_location("rehearse_restore", SCRIPT)
restore = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(restore)

INVENTORY = b" northstar | northstar_admin | 17.12\n(1 row)\n\n postgres | northstar_admin\n"
GLOBALS = b"CREATE ROLE northstar_admin;\nALTER ROLE northstar_admin WITH SUPERUSER LOGIN;\n"
TOC = b";     dbname: northstar\n;     Dumped from database version: 17.12\n"
CID = "b" * 64
TOKEN = "a" * 32


@pytest.fixture
def backup(tmp_path):
    source = tmp_path / "backup"
    source.mkdir()
    artifacts = {
        "before-inventory.txt": INVENTORY,
        "globals-no-passwords.sql": GLOBALS,
        "target.dump": b"synthetic archive",
        "target-archive-list.txt": TOC,
    }
    for name, content in artifacts.items():
        (source / name).write_bytes(content)
    (source / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256(content).hexdigest()}  ./{name}\n" for name, content in artifacts.items()
    ))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return source, scratch


@pytest.mark.parametrize("problem", ["hash", "missing", "symlink", "duplicate", "traversal"])
def test_bad_backup_fails_before_any_external_command(backup, monkeypatch, problem):
    source, scratch = backup
    archive = source / "target.dump"
    manifest = source / "SHA256SUMS"
    if problem == "hash":
        archive.write_bytes(b"changed")
    elif problem == "missing":
        manifest.write_text("\n".join(line for line in manifest.read_text().splitlines()
                                      if "target.dump" not in line))
    elif problem == "symlink":
        archive.rename(source / "elsewhere")
        archive.symlink_to(source / "elsewhere")
    elif problem == "duplicate":
        manifest.write_text(manifest.read_text() + manifest.read_text().splitlines()[0] + "\n")
    else:
        manifest.write_text(manifest.read_text().replace("./target.dump", "../target.dump"))
    monkeypatch.setattr(restore, "run", lambda *args, **kw: pytest.fail("external command attempted"))
    with pytest.raises(restore.RehearsalError):
        restore.rehearse(source, scratch)


def test_globals_preserve_role_attributes_and_reject_passwords():
    assert restore.globals_for_bootstrap(GLOBALS) == GLOBALS.split(b"\n", 1)[1]
    with pytest.raises(restore.RehearsalError, match="password"):
        restore.globals_for_bootstrap(GLOBALS + b"ALTER ROLE sample PASSWORD 'private';\n")
    with pytest.raises(restore.RehearsalError, match="exactly one"):
        restore.globals_for_bootstrap(GLOBALS * 2)


def test_data_check_compares_values_and_preserves_multiplicity():
    header = b"COPY northstar.orders (id, customer) FROM stdin;\n"
    end = b"\\.\n"
    expected = restore.data_contents(header + b"1\tone\n2\ttwo\n1\tone\n" + end)
    assert restore.data_contents(header + b"1\tone\n1\tone\n2\ttwo\n" + end) == expected
    assert restore.data_contents(header + b"1\tone\n2\tchanged\n1\tone\n" + end) != expected
    assert restore.data_contents(header + b"1\tone\n2\ttwo\n" + end) != expected
    with pytest.raises(restore.RehearsalError, match="Unterminated"):
        restore.data_contents(header + b"1\tone\n")


@pytest.mark.parametrize("endpoint", ["tcp://127.0.0.1:2375", "ssh://host", "unix:////tmp/docker.sock"])
def test_docker_endpoint_must_be_a_local_socket(monkeypatch, endpoint):
    monkeypatch.setenv("NORTHSTAR_TEST_DOCKER_HOST", endpoint)
    monkeypatch.setattr(Path, "is_socket", lambda path: pytest.fail("invalid endpoint probed"))
    with pytest.raises(restore.RehearsalError, match="local Unix socket"):
        restore.docker_host()


@pytest.mark.parametrize(("failure", "message"), [
    (None, None),
    ("start", "Start isolated PostgreSQL failed"),
    ("restore", "Replay PostgreSQL 19.0 archive SQL on 17.12 failed.*SQLSTATE 42601"),
    ("inventory", "differ from inventory"),
    ("data", "differ from the archive"),
    ("foreign", "Cleanup failed.*ownership"),
    ("remaining", "Cleanup failed.*removal"),
    ("both", "SQLSTATE 42601.*Cleanup failed"),
])
def test_isolated_lifecycle(backup, monkeypatch, failure, message):
    commands = []
    monkeypatch.setattr(restore, "docker_host", lambda: "unix:///synthetic.sock")
    monkeypatch.setattr(restore.secrets, "token_hex", lambda n: TOKEN if n == 16 else "c" * 64)
    monkeypatch.setenv("DOCKER_HOST", "tcp://retained.example")
    monkeypatch.setenv("PGPASSWORD", "must-not-forward")

    def execute(args, **kwargs):
        commands.append(args)
        env = kwargs["env"]
        assert "DOCKER_HOST" not in env and "PGPASSWORD" not in env
        output = b""
        code = 0
        if args[0] == "pg_restore":
            assert set(env) == {"PATH", "LC_ALL"}
            assert not any(arg in args for arg in ("-d", "--dbname", "--no-owner", "--no-acl"))
            if "--version" in args:
                output = b"pg_restore (PostgreSQL) 19.0\n"
            elif "--list" in args:
                output = TOC
            elif "--create" in args:
                output = b"CREATE DATABASE northstar;\n"
        elif "run" in args:
            assert args[3:5] == ["--host", "unix:///synthetic.sock"]
            assert args[-1] == restore.IMAGE
            assert "--network=none" in args and "--pull=never" in args
            assert "--tmpfs" in args
            assert not {"-p", "--publish", "-P", "--publish-all", "--mount", "-v", "--volume"} & set(args)
            assert env["POSTGRES_PASSWORD"] == "c" * 64
            code = int(failure == "start")
        elif "name=^/" in " ".join(args):
            label = "wrong" if failure == "foreign" else TOKEN
            output = f"{CID} {label}\n".encode()
        elif "rm" in args:
            assert args[-1] == CID
        elif f"id={CID}" in args:
            if failure in {"remaining", "both"}:
                output = CID.encode()
        elif "psql" in args:
            assert "ON_ERROR_STOP=1" in args and "/var/run/postgresql" in args
            sql = kwargs["input"]
            if sql.startswith(b"SHOW server_version"):
                output = b"170012\n"
            elif sql.startswith(b"SELECT count"):
                output = b"0\n"
            elif sql.startswith(b"CREATE DATABASE"):
                code = int(failure in {"restore", "both"}) * 3
            elif b"BEGIN READ ONLY" in sql:
                output = INVENTORY.replace(b"postgres |", b"postgres | changed ") if failure == "inventory" else INVENTORY
        elif "pg_dump" in args and failure == "data":
            output = b"COPY public.extra (id) FROM stdin;\n1\n\\.\n"
        return CompletedProcess(args, code, output, b"psql:<stdin>:9: ERROR:  42601\nprivate-value")

    monkeypatch.setattr(restore.subprocess, "run", execute)
    if message:
        with pytest.raises(restore.RehearsalError, match=message) as error:
            restore.rehearse(*backup)
        assert "private-value" not in str(error.value)
    else:
        assert restore.rehearse(*backup) == (0, 0)
    assert any("rm" in args for args in commands) == (failure != "foreign")
