from northstar_orders.cursors import key_fingerprint


def test_same_key_gives_the_same_fingerprint():
    key = b"synthetic-cursor-key-for-unit-tests-000"
    assert key_fingerprint(key) == key_fingerprint(bytes(key))


def test_different_keys_give_different_fingerprints():
    assert key_fingerprint(b"aaaaaaaaaa-synthetic-key-0123456789") != key_fingerprint(b"bbbbbbbbbb-synthetic-key-0123456789")
