from northstar_orders.cursors import key_fingerprint


def test_same_key_gives_the_same_fingerprint():
    key = b"synthetic-cursor-key-for-unit-tests-000"
    assert key_fingerprint(key) == key_fingerprint(bytes(key))


def test_keys_with_a_long_common_prefix_give_different_fingerprints():
    prefix = b"northstar-prod-shared-prefix-"
    assert key_fingerprint(prefix + b"A" * 8) != key_fingerprint(prefix + b"B" * 8)


def test_fingerprint_reveals_no_part_of_the_key():
    key = b"synthetic-cursor-key-for-unit-tests-000"
    fingerprint = key_fingerprint(key)
    assert key[:4].decode() not in fingerprint
    assert len(fingerprint) == 12


def test_non_ascii_key_does_not_crash():
    assert key_fingerprint("é".encode() * 20)


def test_different_keys_give_different_fingerprints():
    assert key_fingerprint(b"aaaaaaaaaa-synthetic-key-0123456789") != key_fingerprint(b"bbbbbbbbbb-synthetic-key-0123456789")
