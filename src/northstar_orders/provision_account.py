"""Create or replace one synthetic account in a private operator manifest."""

import argparse
from getpass import GetPassWarning, getpass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import warnings

from pydantic import ValidationError

from northstar_orders.auth import Account, HASHER, load_accounts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--login", required=True)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--role", choices=("viewer", "operator"), required=True)
    parser.add_argument("--disabled", action="store_true")
    options = parser.parse_args()
    path = options.file
    if not path.is_absolute():
        parser.error("Use an absolute account file path")
    temporary = None
    try:
        directory = path.parent.stat()
        if directory.st_uid != os.getuid() or directory.st_mode & 0o077 or path.parent.is_symlink():
            raise ValueError("Account directory must be private")
        accounts = load_accounts(path) if path.exists() or path.is_symlink() else []
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Synthetic account password: ")
            confirmation = getpass("Repeat password: ")
        if password != confirmation or not 12 <= len(password) <= 256:
            raise ValueError("Password confirmation or length failed")
        account = Account(user_id=options.user_id, login=options.login, tenant_id=options.tenant_id,
                          role=options.role, enabled=not options.disabled, password_hash=HASHER.hash(password))
        accounts = [other for other in accounts if other.user_id != account.user_id]
        if len(accounts) >= 100 or any(other.login == account.login for other in accounts):
            raise ValueError("Duplicate login or account capacity reached")
        with NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            json.dump([entry.model_dump() for entry in [*accounts, account]], file)
            file.flush()
            os.fsync(file.fileno())
        load_accounts(temporary)
        temporary.replace(path)
    except (GetPassWarning, EOFError, OSError, ValueError, ValidationError):
        parser.exit(1, "Account provisioning failed. Check the private file, account and password input.\n")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
