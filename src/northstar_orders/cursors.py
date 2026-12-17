"""Opaque, tenant-bound, tamper-evident cursors for keyset pagination."""

import os
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from hmac import compare_digest, new as hmac_new
from secrets import token_bytes
from uuid import UUID

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAC_BYTES = 16
# Per-process key unless configured; set NORTHSTAR_CURSOR_KEY when running several workers.
_KEY = os.environ.get("NORTHSTAR_CURSOR_KEY", "").encode() or token_bytes(32)


class InvalidCursor(ValueError):
    pass


def _mac(tenant_id: str, payload: bytes) -> bytes:
    return hmac_new(_KEY, tenant_id.encode() + b"\0" + payload, "sha256").digest()[:MAC_BYTES]


def encode_cursor(tenant_id: str, created_at: datetime, order_id: UUID) -> str:
    micros = (created_at - EPOCH) // timedelta(microseconds=1)
    payload = f"{micros}.{order_id}".encode()
    return urlsafe_b64encode(payload + _mac(tenant_id, payload)).decode().rstrip("=")


def decode_cursor(tenant_id: str, cursor: str) -> tuple[datetime, UUID]:
    try:
        if len(cursor) > 256 or not cursor.isascii():
            raise ValueError
        raw = urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload, mac = raw[:-MAC_BYTES], raw[-MAC_BYTES:]
        if not compare_digest(mac, _mac(tenant_id, payload)):
            raise ValueError
        micros, order_id = payload.decode().split(".")
        return EPOCH + timedelta(microseconds=int(micros)), UUID(order_id)
    except (ValueError, OverflowError):
        raise InvalidCursor("Invalid cursor") from None
