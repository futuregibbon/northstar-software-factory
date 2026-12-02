"""Single-worker authentication for synthetic Orders users."""

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import stat
from threading import BoundedSemaphore, Lock
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit

from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from northstar_orders.postgresql.runtime import StartupError

COOKIE = "__Host-northstar-session"
SESSION_SECONDS = 1800
SESSION_CAPACITY = 256
LOGIN_LIMIT = 20
LOGIN_WINDOW_SECONDS = 60
LOGIN_CONCURRENCY = 2
LOGIN_BODY_BYTES = 4096
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1, type=Type.ID)


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    user_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    login: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    password_hash: str
    enabled: bool
    tenant_id: str = Field(min_length=1, max_length=100)
    role: Literal["viewer", "operator"]

    @field_validator("tenant_id")
    @classmethod
    def exact_tenant(cls, value: str) -> str:
        if value != value.strip() or "\x00" in value:
            raise ValueError("Invalid tenant ID")
        return value

    @field_validator("password_hash")
    @classmethod
    def supported_hash(cls, value: str) -> str:
        try:
            parameters = extract_parameters(value)
            if not HASHER.check_needs_rehash(value) and parameters.type is Type.ID:
                # Parsing verification also rejects a malformed encoded salt or digest.
                try:
                    HASHER.verify(value, "northstar-configuration-validation")
                except VerifyMismatchError:
                    pass
                return value
        except (InvalidHashError, VerificationError, ValueError):
            pass
        raise ValueError("Unsupported password hash")


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    login: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    role: Literal["viewer", "operator"]


@dataclass(frozen=True)
class Session:
    user_id: str
    csrf_token: str
    expires_at: float


class AuthConfigurationError(StartupError):
    pass


class LoginLimited(Exception):
    pass


def load_accounts(path: Path) -> list[Account]:
    # O_NONBLOCK lets a FIFO fail the regular-file check without blocking startup.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) not in (0o400, 0o600):
            raise ValueError("Accounts require a private regular file")
        data = file.read(131_073)
    if len(data) > 131_072:
        raise ValueError("Accounts file exceeds capacity")
    records = json.loads(data)
    if not isinstance(records, list) or not 1 <= len(records) <= 100:
        raise ValueError("Expected 1 to 100 accounts")
    accounts = [Account.model_validate(record) for record in records]
    if len({a.login for a in accounts}) != len(accounts) or len({a.user_id for a in accounts}) != len(accounts):
        raise ValueError("Duplicate account identity")
    return accounts


def session_key(token: str | None) -> bytes | None:
    return sha256(token.encode("ascii")).digest() if token and TOKEN_PATTERN.fullmatch(token) else None


class Authentication:
    def __init__(self, origin: str, accounts: list[Account], *, clock=monotonic,
                 capacity=SESSION_CAPACITY, login_limit=LOGIN_LIMIT):
        self.origin = origin
        self._by_login = {account.login: account for account in accounts}
        self._principals = {
            account.user_id: Principal(account.user_id, account.tenant_id, account.role)
            for account in accounts if account.enabled
        }
        self._dummy_hash = HASHER.hash(token_urlsafe(32))
        self._clock = clock
        self._capacity = capacity
        self._login_limit = login_limit
        self._sessions: dict[bytes, Session] = {}
        self._attempts: deque[float] = deque()
        self._lock = Lock()
        self._password_slots = BoundedSemaphore(LOGIN_CONCURRENCY)

    @classmethod
    def from_environment(cls):
        try:
            origin = os.environ["NORTHSTAR_AUTH_ORIGIN"]
            parsed = urlsplit(origin)
            if (parsed.scheme != "https" or parsed.hostname not in {"localhost", "127.0.0.1"}
                    or parsed.username is not None or origin != f"https://{parsed.netloc}"
                    or parsed.netloc != parsed.hostname + (f":{parsed.port}" if parsed.port else "")):
                raise ValueError("Expected a canonical loopback HTTPS origin")
            path = Path(os.environ["NORTHSTAR_AUTH_ACCOUNTS_FILE"])
            if not path.is_absolute():
                raise ValueError("Expected an absolute account file path")
            return cls(origin, load_accounts(path))
        except (KeyError, OSError, ValueError, ValidationError):
            raise AuthConfigurationError("Invalid Northstar authentication configuration") from None

    def admit_login(self) -> None:
        with self._lock:
            now = self._clock()
            while self._attempts and self._attempts[0] <= now - LOGIN_WINDOW_SECONDS:
                self._attempts.popleft()
            if len(self._attempts) >= self._login_limit:
                raise LoginLimited
            self._attempts.append(now)

    def login(self, credentials: Credentials, previous: str | None) -> str | None:
        if not self._password_slots.acquire(blocking=False):
            raise LoginLimited
        try:
            account = self._by_login.get(credentials.login)
            try:
                HASHER.verify(account.password_hash if account else self._dummy_hash, credentials.password)
            except VerificationError:
                return None
            if account is None or not account.enabled:
                return None
            with self._lock:
                now = self._clock()
                self._sessions = {key: value for key, value in self._sessions.items() if value.expires_at > now}
                prior_key = session_key(previous)
                if len(self._sessions) >= self._capacity and prior_key not in self._sessions:
                    raise LoginLimited
                self._sessions.pop(prior_key, None)
                token = token_urlsafe(32)
                key = sha256(token.encode("ascii")).digest()
                self._sessions[key] = Session(account.user_id, token_urlsafe(32), now + SESSION_SECONDS)
                return token
        finally:
            self._password_slots.release()

    def resolve(self, token: str | None) -> tuple[Principal, Session] | None:
        key = session_key(token)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if session.expires_at <= self._clock():
                self._sessions.pop(key)
                return None
            return self._principals[session.user_id], session

    def revoke(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(session_key(token), None)


def csrf_matches(expected: str, supplied: str | None) -> bool:
    return bool(supplied and TOKEN_PATTERN.fullmatch(supplied) and compare_digest(expected, supplied))
