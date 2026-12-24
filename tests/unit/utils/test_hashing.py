from __future__ import annotations

import pytest

from persista.utils.hashing import hash_bytes

################################
#     Tests for hash_bytes     #
################################


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (b"", "0e5751c026e543b2e8ab2eb06099daa1d1e5df47778f7787faab45cdf12fe3a8"),
        (b"hello", "324dcf027dd4a30a932c441f365a25e86b173defa4b8e58948253471b81b72cf"),
    ],
)
def test_hash_bytes(value: bytes, expected: str) -> None:
    assert hash_bytes(value) == expected


def test_hash_bytes_different_values() -> None:
    assert hash_bytes(b"a") != hash_bytes(b"b")
