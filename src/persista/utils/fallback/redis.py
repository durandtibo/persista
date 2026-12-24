r"""Provide a stand-in for ``redis``, used when it cannot be
imported."""

from __future__ import annotations

__all__ = ["aredis", "redis", "redis_exceptions"]

from coola.utils.fallback.factory import make_fake_class, make_fake_module

redis_exceptions = make_fake_module(
    "redis.exceptions",
    MaxConnectionsError=make_fake_class("redis"),
    NoPermissionError=make_fake_class("redis"),
)
aredis = make_fake_module(
    "redis.asyncio",
    Redis=make_fake_class("redis"),
)
redis = make_fake_module(
    "redis",
    Redis=make_fake_class("redis"),
    WatchError=make_fake_class("redis"),
    asyncio=aredis,
    exceptions=redis_exceptions,
)
