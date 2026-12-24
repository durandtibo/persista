r"""Contain utilities to import a module the first time it is used."""

from __future__ import annotations

__all__ = ["LazyModule", "lazy_import"]

import importlib
from types import ModuleType
from typing import Any


class LazyModule(ModuleType):
    r"""Define a proxy of a module that is imported when it is used.

    The proxy is created with the fully-qualified name of the module,
    and the module is imported the first time one of its attributes is
    read.

    Example:
        ```pycon
        >>> from persista.utils.lazy import LazyModule
        >>> math = LazyModule("math")
        >>> math.floor(1.5)
        1

        ```
    """

    def __getattr__(self, name: str) -> Any:
        # Only called for the attributes that the proxy does not have.
        # ``import_module`` returns the module of ``sys.modules`` after
        # the first call.
        return getattr(importlib.import_module(self.__name__), name)

    def __dir__(self) -> list[str]:
        return dir(importlib.import_module(self.__name__))


def lazy_import(name: str) -> LazyModule:
    r"""Return a proxy of a module that is imported when it is used.

    Args:
        name: The fully-qualified name of the module.

    Returns:
        The proxy of the module.

    Example:
        ```pycon
        >>> from persista.utils.lazy import lazy_import
        >>> math = lazy_import("math")
        >>> math.floor(1.5)
        1

        ```
    """
    return LazyModule(name)
