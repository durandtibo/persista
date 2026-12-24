from __future__ import annotations

import pytest

from persista.store.encoding import encode_key, encode_keys, payload_to_bytes

SURROGATE = chr(0xD800)


################################
#     Tests for encode_key     #
################################


@pytest.mark.parametrize(("key", "encoded"), [("", b""), ("a", b"a"), ("é", b"\xc3\xa9")])
def test_encode_key(key: str, encoded: bytes) -> None:
    assert encode_key(key, store="MyStore") == encoded


def test_encode_key_surrogate() -> None:
    with pytest.raises(ValueError, match=r"A key of MyStore must be valid Unicode"):
        encode_key(SURROGATE, store="MyStore")


#################################
#     Tests for encode_keys     #
#################################


@pytest.mark.parametrize(
    ("keys", "encoded"), [([], []), (["a"], [b"a"]), (["a", "é", "a"], [b"a", b"\xc3\xa9", b"a"])]
)
def test_encode_keys(keys: list[str], encoded: list[bytes]) -> None:
    assert encode_keys(keys, store="MyStore") == encoded


def test_encode_keys_surrogate() -> None:
    with pytest.raises(ValueError, match=r"A key of MyStore .* lone surrogate"):
        encode_keys(["a", SURROGATE], store="MyStore")


######################################
#     Tests for payload_to_bytes     #
######################################


@pytest.mark.parametrize(("payload", "expected"), [("é", b"\xc3\xa9"), (b"a", b"a"), ("", b"")])
def test_payload_to_bytes(payload: str | bytes, expected: bytes) -> None:
    assert payload_to_bytes(payload) == expected
