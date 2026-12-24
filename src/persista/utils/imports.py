r"""Contain utilities for optional dependencies.

Each optional library has two functions: ``is_<name>_available``, which
indicates if the library can be imported, and ``check_<name>``, which
raises an error if it cannot. ``is_<name>_available`` imports the
library, so a broken installation counts as missing.
"""

from __future__ import annotations

__all__ = [
    "check_duckdb",
    "check_faker",
    "check_httpx",
    "check_lmdb",
    "check_psycopg",
    "check_redis",
    "check_requests",
    "check_rich",
    "is_duckdb_available",
    "is_faker_available",
    "is_httpx_available",
    "is_lmdb_available",
    "is_psycopg_available",
    "is_redis_available",
    "is_requests_available",
    "is_rich_available",
]

from coola.utils.imports import (
    availability_cache,
    check_rich,
    is_rich_available,
    module_available,
    raise_package_missing_error,
)

##################
#     duckdb     #
##################


def check_duckdb() -> None:
    r"""Check if the ``duckdb`` package is installed.

    Raises:
        RuntimeError: if the ``duckdb`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_duckdb
        >>> check_duckdb()

        ```
    """
    if not is_duckdb_available():
        raise_package_missing_error("duckdb")


@availability_cache
def is_duckdb_available() -> bool:
    r"""Indicate if the ``duckdb`` package can be imported.

    Returns:
        ``True`` if ``duckdb`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_duckdb_available
        >>> is_duckdb_available()

        ```
    """
    return module_available("duckdb")


#################
#     faker     #
#################


def check_faker() -> None:
    r"""Check if the ``faker`` package is installed.

    Raises:
        RuntimeError: if the ``faker`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_faker
        >>> check_faker()

        ```
    """
    if not is_faker_available():
        raise_package_missing_error("faker")


@availability_cache
def is_faker_available() -> bool:
    r"""Indicate if the ``faker`` package can be imported.

    Returns:
        ``True`` if ``faker`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_faker_available
        >>> is_faker_available()

        ```
    """
    return module_available("faker")


#################
#     httpx     #
#################


def check_httpx() -> None:
    r"""Check if the ``httpx`` package is installed.

    Raises:
        RuntimeError: if the ``httpx`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_httpx
        >>> check_httpx()

        ```
    """
    if not is_httpx_available():
        raise_package_missing_error("httpx")


@availability_cache
def is_httpx_available() -> bool:
    r"""Indicate if the ``httpx`` package can be imported.

    Returns:
        ``True`` if ``httpx`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_httpx_available
        >>> is_httpx_available()

        ```
    """
    return module_available("httpx")


################
#     lmdb     #
################


def check_lmdb() -> None:
    r"""Check if the ``lmdb`` package is installed.

    Raises:
        RuntimeError: if the ``lmdb`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_lmdb
        >>> check_lmdb()

        ```
    """
    if not is_lmdb_available():
        raise_package_missing_error("lmdb")


@availability_cache
def is_lmdb_available() -> bool:
    r"""Indicate if the ``lmdb`` package can be imported.

    Returns:
        ``True`` if ``lmdb`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_lmdb_available
        >>> is_lmdb_available()

        ```
    """
    return module_available("lmdb")


###################
#     psycopg     #
###################


def check_psycopg() -> None:
    r"""Check if the ``psycopg`` package is installed.

    Raises:
        RuntimeError: if the ``psycopg`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_psycopg
        >>> check_psycopg()

        ```
    """
    if not is_psycopg_available():
        raise_package_missing_error("psycopg", install="psycopg[binary]")


@availability_cache
def is_psycopg_available() -> bool:
    r"""Indicate if the ``psycopg`` package can be imported.

    Returns:
        ``True`` if ``psycopg`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_psycopg_available
        >>> is_psycopg_available()

        ```
    """
    return module_available("psycopg")


#################
#     redis     #
#################


def check_redis() -> None:
    r"""Check if the ``redis`` package is installed.

    Raises:
        RuntimeError: if the ``redis`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_redis
        >>> check_redis()

        ```
    """
    if not is_redis_available():
        raise_package_missing_error("redis")


@availability_cache
def is_redis_available() -> bool:
    r"""Indicate if the ``redis`` package can be imported.

    Returns:
        ``True`` if ``redis`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_redis_available
        >>> is_redis_available()

        ```
    """
    return module_available("redis")


####################
#     requests     #
####################


def check_requests() -> None:
    r"""Check if the ``requests`` package is installed.

    Raises:
        RuntimeError: if the ``requests`` package is not installed.

    Example:
        ```pycon
        >>> from persista.utils.imports import check_requests
        >>> check_requests()

        ```
    """
    if not is_requests_available():
        raise_package_missing_error("requests")


@availability_cache
def is_requests_available() -> bool:
    r"""Indicate if the ``requests`` package can be imported.

    Returns:
        ``True`` if ``requests`` is available otherwise ``False``.

    Example:
        ```pycon
        >>> from persista.utils.imports import is_requests_available
        >>> is_requests_available()

        ```
    """
    return module_available("requests")
