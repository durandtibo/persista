r"""Codecs that are not built in, to check that a store takes any
codec."""

from __future__ import annotations

import gzip
from typing import Any

from persista.store import JsonCodec


class GzipJsonCodec:
    r"""A binary codec: compressed JSON."""

    name = "json+gzip"
    binary = True

    def encode(self, value: dict[str, Any]) -> bytes:
        return gzip.compress(JsonCodec().encode(value).encode(), mtime=0)

    def decode(self, payload: str | bytes) -> dict[str, Any]:
        return JsonCodec().decode(gzip.decompress(payload))


class TextJsonCodec:
    r"""A text codec that is not named ``"json"``: JSON after a prefix,
    which a JSON column would refuse."""

    name = "text"
    binary = False

    def encode(self, value: dict[str, Any]) -> str:
        return f"v1:{JsonCodec().encode(value)}"

    def decode(self, payload: str | bytes) -> dict[str, Any]:
        # A store gives a text codec a str, even if it keeps bytes.
        return JsonCodec().decode(payload.removeprefix("v1:"))
