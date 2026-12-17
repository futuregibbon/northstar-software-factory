"""Opaque, tenant-bound, tamper-evident cursors for keyset pagination."""

import os
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from hmac import compare_digest, new as hmac_new
from uuid import UUID

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAC_BYTES = 16
MIN_KEY_CHARACTERS = 32
KEY_VARIABLE = "NORTHSTAR_CURSOR_KEY"


class InvalidCursor(ValueError):
    pass


def load_cursor_key() -> bytes:
    """Read the signing key at startup; the error names the variable, never the value."""
    value = os.environ.get(KEY_VARIABLE, "")
    if len(value) < MIN_KEY_CHARACTERS:
        raise ValueError(f"{KEY_VARIABLE} must be set to at least {MIN_KEY_CHARACTERS} characters")
    return value.encode()


def key_fingerprint(key: bytes) -> str:
    """Short identifier operators can compare across replicas' startup logs."""
    return hmac_new(key, b"northstar-cursor-key-fingerprint", "sha256").hexdigest()[:12]


def _mac(key: bytes, tenant_id: str, payload: bytes) -> bytes:
    return hmac_new(key, tenant_id.encode() + b"\0" + payload, "sha256").digest()[:MAC_BYTES]


def encode_cursor(key: bytes, tenant_id: str, created_at: datetime, order_id: UUID) -> str:
    micros = (created_at - EPOCH) // timedelta(microseconds=1)
    payload = f"{micros}.{order_id}".encode()
    return urlsafe_b64encode(payload + _mac(key, tenant_id, payload)).decode().rstrip("=")


def decode_cursor(key: bytes, tenant_id: str, cursor: str) -> tuple[datetime, UUID]:
    try:
        if len(cursor) > 256 or not cursor.isascii():
            raise ValueError
        raw = urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload, mac = raw[:-MAC_BYTES], raw[-MAC_BYTES:]
        if not compare_digest(mac, _mac(key, tenant_id, payload)):
            raise ValueError
        micros, order_id = payload.decode().split(".")
        return EPOCH + timedelta(microseconds=int(micros)), UUID(order_id)
    except (ValueError, OverflowError):
        raise InvalidCursor("Invalid cursor") from None
