r"""Provide the codecs that turn the values of a store into payloads.

A store never keeps the objects it is given: it keeps the payload that
its codec builds from a value, and decodes a new object from it on each
read. The codec therefore defines which values a store accepts and what
a read returns.
"""

from __future__ import annotations

__all__ = [
    "Codec",
    "DecodeError",
    "JsonCodec",
    "PickleCodec",
    "decode_items",
    "payload_decoder",
    "validate_codec",
    "validate_is_dict",
    "validate_json_content",
]

import contextlib
import json
import pickle
import re
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from coola.display import InlineDisplayMixin

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

# Reused by every encoding: json.dumps builds a new encoder on each call
# when an option, such as allow_nan, differs from its default.
_JSON_ENCODER = json.JSONEncoder(allow_nan=False)

# The first byte of a JSON object in UTF-8.
_OPEN_BRACE = ord("{")

# The names that a codec can have: they are used in file extensions.
_CODEC_NAME = re.compile(r"[a-z0-9+.-]+")


class DecodeError(ValueError):
    r"""Indicate that stored payloads cannot be turned into values.

    A store raises it from every operation that decodes a payload,
    chained to the error of the codec.

    Args:
        keys: The keys whose payloads cannot be decoded.

    Example:
        ```pycon
        >>> from persista.store import DecodeError, SQLiteStore
        >>> with SQLiteStore(":memory:") as store:
        ...     store.set("1", {"title": "Intro to Python"})
        ...     _ = store.connection.execute("UPDATE store SET value = '[1]'")
        ...     try:
        ...         store.get("1")
        ...     except DecodeError as error:
        ...         print(error.keys, type(error.__cause__).__name__)
        ...
        ['1'] TypeError

        ```
    """

    def __init__(self, keys: list[str]) -> None:
        super().__init__(keys)
        self.keys = keys

    def __str__(self) -> str:
        return f"Cannot decode the value of the key(s): {self.keys}"


def validate_is_dict(value: Any) -> None:
    r"""Check that a value of a store is a ``dict``.

    Args:
        value: The value to check.

    Raises:
        TypeError: If ``value`` is not a ``dict``.

    Example:
        ```pycon
        >>> from persista.store.codec import validate_is_dict
        >>> validate_is_dict({"title": "Intro to Python"})
        >>> validate_is_dict(["Intro to Python"])
        Traceback (most recent call last):
            ...
        TypeError: A value must be a dict, not list

        ```
    """
    if not isinstance(value, dict):
        msg = f"A value must be a dict, not {type(value).__name__}"
        raise TypeError(msg)


def validate_json_content(value: dict[str, Any]) -> None:
    r"""Check that encoding a value as JSON loses no data.

    This function only checks what :func:`json.dumps` accepts without
    error: it assumes that ``value`` can be serialized by
    ``json.dumps(value, allow_nan=False)``, which rejects the other
    unsupported values, including a value that contains itself.

    Args:
        value: The value to check.

    Raises:
        TypeError: If a ``dict``, at any depth, has a key that is not a
            ``str``.
        ValueError: If a ``dict``, at any depth, has two keys that are the
            same JSON string, or if a string contains a lone surrogate.

    Example:
        ```pycon
        >>> from persista.store.codec import validate_json_content
        >>> validate_json_content({"tags": ["python"]})
        >>> validate_json_content({"authors": [{1: "Alice"}]})
        Traceback (most recent call last):
            ...
        TypeError: dict keys must be str, not int: 1

        ```
    """
    # A stack instead of recursion: this runs for every value written.
    stack: list[Any] = [value]
    while stack:
        obj = stack.pop()
        if isinstance(obj, dict):
            _validate_json_keys(obj)
            obj = obj.values()
        for item in obj:
            if isinstance(item, str):
                if not str.isascii(item):
                    _validate_no_surrogate(item)
            elif isinstance(item, (dict, list, tuple)):
                stack.append(item)


def _validate_json_keys(mapping: dict[Any, Any]) -> None:
    r"""Check that the keys of a ``dict`` are different JSON strings.

    Args:
        mapping: The ``dict`` whose keys are checked.

    Raises:
        TypeError: If a key is not a ``str``.
        ValueError: If two keys are the same JSON string, or if a key
            contains a lone surrogate.
    """
    has_str_subclass = False
    for key in mapping:
        if type(key) is not str:
            if not isinstance(key, str):
                msg = f"dict keys must be str, not {type(key).__name__}: {key!r}"
                raise TypeError(msg)
            has_str_subclass = True
        if not str.isascii(key):
            _validate_no_surrogate(key)
    # A subclass of str can define its own equality, so two keys of the
    # dict can be one JSON string.
    if has_str_subclass and len({str.__str__(key) for key in mapping}) != len(mapping):
        msg = f"dict keys must be different JSON strings: {list(mapping)!r}"
        raise ValueError(msg)


def _validate_no_surrogate(text: str) -> None:
    r"""Check that a string contains no lone surrogate.

    Args:
        text: The string to check.

    Raises:
        ValueError: If ``text`` contains a lone surrogate.
    """
    try:
        str.encode(text, "utf-8")
    except UnicodeEncodeError as exc:
        msg = f"A string must be valid Unicode, but it contains a lone surrogate: {text!r}"
        raise ValueError(msg) from exc


def validate_codec(codec: Codec) -> None:
    r"""Check that a codec has a name and says whether it is binary.

    Args:
        codec: The codec to check.

    Raises:
        TypeError: If ``name`` is not a ``str``, or ``binary`` is not a
            ``bool``.
        ValueError: If ``name`` is empty or has another character than a
            lower-case letter, a digit, ``+``, ``-`` or ``.``.

    Example:
        ```pycon
        >>> from persista.store import JsonCodec
        >>> from persista.store.codec import validate_codec
        >>> validate_codec(JsonCodec())

        ```
    """
    name = getattr(codec, "name", None)
    if not isinstance(name, str):
        msg = f"The name of a codec must be a str, not {type(name).__name__}"
        raise TypeError(msg)
    if not _CODEC_NAME.fullmatch(name):
        msg = (
            f"Invalid codec name: {name!r}. A name has lower-case letters, digits, '+', '-' "
            "and '.' only"
        )
        raise ValueError(msg)
    if not isinstance(getattr(codec, "binary", None), bool):
        msg = f"The codec {name!r} must have a bool attribute 'binary'"
        raise TypeError(msg)


def payload_decoder(codec: Codec) -> Callable[[str | bytes], dict[str, Any]]:
    r"""Return the function that decodes the payloads that a store reads.

    A store that keeps bytes (a file, LMDB, Redis) reads the payload of a
    text codec as ``bytes``, which are decoded as UTF-8 first.

    Args:
        codec: The codec of the store.

    Returns:
        ``codec.decode``, or a function that turns ``bytes`` into a
        ``str`` before calling it, for a codec that is not binary.

    Example:
        ```pycon
        >>> from persista.store import JsonCodec
        >>> from persista.store.codec import payload_decoder
        >>> payload_decoder(JsonCodec())(b'{"a": 1}')
        {'a': 1}

        ```
    """
    # JsonCodec reads bytes itself, without this extra call.
    if codec.binary or type(codec) is JsonCodec:
        return codec.decode
    return partial(_decode_text, codec.decode)


def _decode_text(
    decode: Callable[[str | bytes], dict[str, Any]], payload: str | bytes
) -> dict[str, Any]:
    r"""Decode the payload of a text codec.

    Args:
        decode: The function of the codec.
        payload: The payload, as a ``str`` or as UTF-8 ``bytes``.

    Returns:
        The value.
    """
    if isinstance(payload, bytes):
        payload = payload.decode()
    return decode(payload)


def decode_items(
    decode: Callable[[Any], dict[str, Any]], payloads: Mapping[str, str | bytes]
) -> dict[str, dict[str, Any]]:
    r"""Decode the payloads of some keys.

    The keys that cannot be decoded are only searched for after a
    failure, so a successful call costs one decoding per payload.

    Args:
        decode: The function that decodes one payload, such as the result
            of :func:`payload_decoder`.
        payloads: The payload of each key.

    Returns:
        The value of each key, in the order of ``payloads``.

    Raises:
        DecodeError: If a payload cannot be decoded. It names every such
            key, and is chained to the error of the first one.

    Example:
        ```pycon
        >>> from persista.store import JsonCodec
        >>> from persista.store.codec import decode_items
        >>> decode_items(JsonCodec().decode, {"1": '{"a": 1}'})
        {'1': {'a': 1}}
        >>> decode_items(JsonCodec().decode, {"1": "{}", "2": "[1]", "3": "{"})
        Traceback (most recent call last):
            ...
        persista.store.codec.DecodeError: Cannot decode the value of the key(s): ['2', '3']

        ```
    """
    with contextlib.suppress(Exception):
        return {key: decode(payload) for key, payload in payloads.items()}
    # Decoded again, one by one, to find the keys.
    values: dict[str, dict[str, Any]] = {}
    errors: list[DecodeError] = []
    for key, payload in payloads.items():
        try:
            values[key] = _decode_one(decode, key, payload)
        except DecodeError as error:
            errors.append(error)
    if errors:
        keys = [key for error in errors for key in error.keys]
        raise DecodeError(keys) from errors[0].__cause__
    return values


def _decode_one(
    decode: Callable[[Any], dict[str, Any]], key: str, payload: str | bytes
) -> dict[str, Any]:
    r"""Decode the payload of one key.

    Args:
        decode: The function that decodes the payload.
        key: The key of the payload.
        payload: The payload.

    Returns:
        The value.

    Raises:
        DecodeError: If ``decode`` raises, chained to its error.
    """
    try:
        return decode(payload)
    except Exception as error:
        raise DecodeError([key]) from error


class Codec(Protocol):
    r"""Define the interface of the codec of a store.

    A codec turns a value (a ``dict``) into a payload (``str`` or
    ``bytes``) and back. A read of a store returns
    ``codec.decode(codec.encode(value))``. A codec that has these four
    members works with every store.

    Example:
        ```pycon
        >>> from persista.store import Codec, JsonCodec
        >>> codec: Codec = JsonCodec()
        >>> codec.decode(codec.encode({"point": (1, 2)}))
        {'point': [1, 2]}

        ```
    """

    #: Name of the codec, such as ``"json"``, ``"pickle"`` or
    #: ``"json+gzip"``: lower-case letters, digits, ``+``, ``-`` and ``.``.
    #: It is part of the file extension of a
    #: ``FileStore`` and, for ``"json"``, selects the type of the value
    #: column of a SQL store.
    name: str

    #: Whether :meth:`encode` returns ``bytes``. Otherwise it returns
    #: ``str``, and :meth:`decode` receives a ``str``.
    binary: bool

    def encode(self, value: dict[str, Any]) -> str | bytes:
        r"""Turn a value into a payload.

        Args:
            value: The value to encode.

        Returns:
            The payload.

        Raises:
            TypeError: If ``value`` is not a ``dict``, or contains an
                object that the codec cannot encode.
            ValueError: If ``value`` cannot be encoded without losing
                data.
        """
        raise NotImplementedError

    def decode(self, payload: str | bytes) -> dict[str, Any]:
        r"""Turn a payload back into a value.

        Args:
            payload: A payload built by :meth:`encode`.

        Returns:
            A new value, which shares no object with the value that was
            encoded.

        Raises:
            Exception: If ``payload`` cannot be turned into a ``dict``. A
                codec must not return another object: check the result with
                :func:`validate_is_dict`. A store raises the error as a
                :class:`DecodeError`.
        """
        raise NotImplementedError


class JsonCodec(InlineDisplayMixin):
    r"""Implement a codec that encodes values as JSON.

    This is the default codec of the stores. A payload is a ``str``.

    A value that JSON cannot represent without losing data is rejected.
    The other differences between a value and the value read back only
    widen a type:

    - a tuple is read back as a list;
    - an instance of a subclass of ``str``, ``int``, ``float``, ``list``
      or ``dict`` (for example a ``str`` enum or a named tuple) is read
      back as an instance of the built-in type.

    The following values are rejected, at any depth:

    - a ``dict`` key that is not a ``str`` (``TypeError``): JSON would turn
      ``1`` into ``"1"``, and could merge two entries into one;
    - two keys of a ``dict`` that are the same JSON string, which is only
      possible with a subclass of ``str`` (``ValueError``);
    - ``NaN`` and infinity (``ValueError``), which are not valid JSON;
    - a string with a lone surrogate (``ValueError``), which is not valid
      Unicode and which some databases reject;
    - an object of another type, such as a ``set`` or ``bytes``
      (``TypeError``);
    - a value that contains itself (``ValueError``).

    Example:
        ```pycon
        >>> from persista.store import JsonCodec
        >>> codec = JsonCodec()
        >>> codec.encode({"title": "Intro to Python", "tags": ("python",)})
        '{"title": "Intro to Python", "tags": ["python"]}'
        >>> codec.encode({1: "one"})
        Traceback (most recent call last):
            ...
        TypeError: dict keys must be str, not int: 1

        ```
    """

    name: str = "json"
    binary: bool = False

    def encode(self, value: dict[str, Any]) -> str:
        r"""Turn a value into a JSON string.

        Args:
            value: The value to encode.

        Returns:
            The JSON string.

        Raises:
            TypeError: If ``value`` is not a ``dict``, contains a ``dict``
                key that is not a ``str``, or contains an object that JSON
                cannot represent.
            ValueError: If ``value`` contains ``NaN``, infinity, a lone
                surrogate, duplicate JSON keys, or itself.
        """
        validate_is_dict(value)
        # The encoder runs first: it rejects a value that contains itself,
        # so the walk below always ends.
        payload = _JSON_ENCODER.encode(value)
        validate_json_content(value)
        return payload

    def decode(self, payload: str | bytes) -> dict[str, Any]:
        r"""Turn a JSON string back into a value.

        Args:
            payload: A JSON object, as a ``str`` or as UTF-8 ``bytes``.

        Returns:
            The value.

        Raises:
            TypeError: If ``payload`` is valid JSON but not an object.
            ValueError: If ``payload`` is not valid JSON.
        """
        # json.loads is slower with bytes, which it has to inspect to find
        # their encoding. An object in UTF-8 starts with "{" and a
        # non-null byte; json.loads handles the other cases.
        if type(payload) is bytes and len(payload) > 1 and payload[0] == _OPEN_BRACE and payload[1]:
            payload = payload.decode("utf-8", "surrogatepass")
        value = json.loads(payload)
        # Checked here first: a call on every decoding is measurable.
        if type(value) is not dict:
            validate_is_dict(value)
        return value

    def _display_fields(self) -> dict[str, Any]:
        return {}


class PickleCodec(InlineDisplayMixin):
    r"""Implement a codec that encodes values with :mod:`pickle`.

    A payload is ``bytes``. A value is read back with its types, so this
    codec accepts any ``dict`` that can be pickled, including tuples,
    sets, ``bytes``, non-``str`` keys, and instances of classes that can
    be imported.

    .. warning::
        Decoding a payload can execute arbitrary code. Only use this
        codec with data from trusted sources.

    Example:
        ```pycon
        >>> from persista.store import PickleCodec
        >>> codec = PickleCodec()
        >>> codec.decode(codec.encode({"point": (1, 2), 3: {4}}))
        {'point': (1, 2), 3: {4}}

        ```
    """

    name: str = "pickle"
    binary: bool = True

    def encode(self, value: dict[str, Any]) -> bytes:
        r"""Pickle a value.

        Args:
            value: The value to encode.

        Returns:
            The pickled value.

        Raises:
            TypeError: If ``value`` is not a ``dict``.
            Exception: Any error that :func:`pickle.dumps` raises for an
                object that cannot be pickled, such as ``TypeError`` or
                ``pickle.PicklingError``.
        """
        validate_is_dict(value)
        return pickle.dumps(value)

    def decode(self, payload: str | bytes) -> dict[str, Any]:
        r"""Unpickle a value.

        Args:
            payload: A payload built by :meth:`encode`.

        Returns:
            The value.

        Raises:
            TypeError: If ``payload`` is a ``str``, or if the pickled object
                is not a ``dict``.
            Exception: Any error that :func:`pickle.loads` raises.
        """
        if isinstance(payload, str):
            msg = "A pickle payload must be bytes, not str"
            raise TypeError(msg)
        value = pickle.loads(payload)  # noqa: S301
        validate_is_dict(value)
        return value

    def _display_fields(self) -> dict[str, Any]:
        return {}
