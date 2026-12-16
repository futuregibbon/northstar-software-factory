"""Acceptance for issue #40: keyset (cursor) pagination for GET /orders.

A client walking the cursor chain must see every order that existed when the
walk began exactly once: no skips, no repeats, even when new orders arrive
mid-walk or several orders share a created_at. Cursors are opaque, tenant
bound, and a bad one gets a 400 that leaks nothing.
"""

import pytest

from security_fixtures import authenticated_client


def order(number, channel="online"):
    return {
        "customer_reference": f"synthetic-customer-{number % 2}",
        "currency": "GBP",
        "sales_channel": channel,
        "items": [{"sku": f"DEMO-{number}", "quantity": 1, "unit_price_minor": 100 + number}],
    }


def create(client, count, start=0, channel="online"):
    ids = []
    for number in range(start, start + count):
        response = client.post("/orders", json=order(number, channel))
        assert response.status_code == 201
        ids.append(response.json()["id"])
    return ids


def walk(client, limit, between_pages=None, **filters):
    """Follow next_cursor to the end. Returns order ids in the order seen."""
    seen = []
    page = client.get("/orders", params={"limit": limit, **filters})
    assert page.status_code == 200
    while True:
        body = page.json()
        seen += [item["id"] for item in body["items"]]
        if body["next_cursor"] is None:
            assert body["has_more"] is False
            return seen
        assert body["has_more"] is True
        if between_pages:
            between_pages()
        page = client.get("/orders", params={"limit": limit, "cursor": body["next_cursor"], **filters})
        assert page.status_code == 200


def test_1_the_cursor_chain_visits_every_order_once_in_list_order(pg_client):
    create(pg_client, 7)
    offset_order = [item["id"] for item in pg_client.get("/orders", params={"limit": 100}).json()["items"]]
    assert walk(pg_client, limit=3) == offset_order


def test_2_the_last_page_has_no_next_cursor(pg_client):
    create(pg_client, 2)
    body = pg_client.get("/orders", params={"limit": 5}).json()
    assert body["next_cursor"] is None
    assert body["has_more"] is False


def test_3_orders_created_mid_walk_cause_no_skips_or_repeats(pg_client):
    existing = create(pg_client, 6)
    counter = iter(range(100, 200))
    seen = walk(pg_client, limit=2, between_pages=lambda: create(pg_client, 1, start=next(counter)))
    assert len(seen) == len(set(seen))
    assert sorted(seen) == sorted(existing)


def test_4_orders_sharing_a_created_at_are_neither_skipped_nor_repeated(pg_client, pg_admin):
    ids = create(pg_client, 7)
    pg_admin("UPDATE northstar.orders SET created_at = '2026-01-01T00:00:00Z' "
             f"WHERE id IN ({', '.join(repr(i) for i in ids)});")
    seen = walk(pg_client, limit=2)
    assert len(seen) == len(set(seen))
    assert sorted(seen) == sorted(ids)


@pytest.mark.parametrize("cursor", ["not-a-cursor", "", "A" * 400, "eyJpZCI6IDF9", "%00", "' OR 1=1 --"])
def test_5_a_malformed_cursor_is_a_400_that_leaks_nothing(pg_client, cursor):
    create(pg_client, 3)
    response = pg_client.get("/orders", params={"limit": 2, "cursor": cursor})
    assert response.status_code == 400
    for leak in ("Traceback", "psycopg", "SELECT", "northstar.", "created_at"):
        assert leak not in response.text


def test_6_a_tampered_cursor_is_rejected(pg_client):
    create(pg_client, 5)
    cursor = pg_client.get("/orders", params={"limit": 2}).json()["next_cursor"]
    flipped = cursor[:-2] + ("A" if cursor[-2] != "A" else "B") + cursor[-1]
    response = pg_client.get("/orders", params={"limit": 2, "cursor": flipped})
    assert response.status_code == 400


def test_7_another_tenants_cursor_never_reveals_their_orders(pg_client, app_accounts):
    tenant_a_ids = set(create(pg_client, 5))
    cursor_a = pg_client.get("/orders", params={"limit": 2}).json()["next_cursor"]
    with authenticated_client(app_accounts[1]["http"]) as tenant_b:
        create(tenant_b, 2, start=50)
        response = tenant_b.get("/orders", params={"limit": 2, "cursor": cursor_a})
        assert response.status_code in (200, 400)
        if response.status_code == 200:
            assert not tenant_a_ids & {item["id"] for item in response.json()["items"]}


def test_8_cursor_with_a_non_zero_offset_is_rejected(pg_client):
    create(pg_client, 4)
    cursor = pg_client.get("/orders", params={"limit": 2}).json()["next_cursor"]
    response = pg_client.get("/orders", params={"limit": 2, "cursor": cursor, "offset": 2})
    assert 400 <= response.status_code < 500


def test_9_filters_hold_across_the_cursor_chain(pg_client):
    online = create(pg_client, 5, channel="online")
    create(pg_client, 4, start=20, channel="partner")
    assert sorted(walk(pg_client, limit=2, sales_channel="online")) == sorted(online)


def test_10_offset_paging_is_unchanged(pg_client):
    create(pg_client, 5)
    body = pg_client.get("/orders", params={"limit": 2, "offset": 2}).json()
    assert len(body["items"]) == 2
    assert body["offset"] == 2
    assert body["has_more"] is True
