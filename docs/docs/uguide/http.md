# HTTP Utilities

:book: This page describes the transports of `persista.http.httpx`, which add automatic retries and
a response cache to a plain [`httpx`](https://www.python-httpx.org/) client.

**Prerequisites:** You'll need to know a bit of Python, and the `httpx` extra (`persista[httpx]`)
installed.

## Overview

`httpx` lets a client use a _transport_, the object that sends one request and returns one response.
`persista` plugs into this extension point, so you keep the whole interface of `httpx`: every
method (`get`, `head`, `stream`, `send`, ...) and option of the client keeps its meaning.

| Transport        | Async twin            | What it does                    |
| ---------------- | --------------------- | ------------------------------- |
| `RetryTransport` | `AsyncRetryTransport` | send a failed request again     |
| `CacheTransport` | `AsyncCacheTransport` | serve a response from a `Cache` |

Each one wraps another transport, usually `httpx.HTTPTransport` (or `httpx.AsyncHTTPTransport`),
does one thing, and works alone:

```python
import httpx

from persista.cache import Cache
from persista.http.httpx import CacheTransport, RetryTransport

with Cache(default_ttl=60) as cache:
    transport = CacheTransport(RetryTransport(httpx.HTTPTransport()), cache=cache)
    with httpx.Client(transport=transport, follow_redirects=True) as client:
        client.get("https://jsonplaceholder.typicode.com/todos/1")  # fetched and cached
        client.get("https://jsonplaceholder.typicode.com/todos/1")  # served from the cache
```

As with `httpx`, a 4xx or 5xx response does not raise: call `response.raise_for_status()`.

The async client takes the async transports:

```pycon
>>> import asyncio
>>> import httpx
>>> from persista.cache import Cache
>>> from persista.http.httpx import AsyncCacheTransport, AsyncRetryTransport
>>> async def main():
...     server = httpx.MockTransport(lambda request: httpx.Response(200, text="ok"))
...     async with Cache() as cache:
...         transport = AsyncCacheTransport(AsyncRetryTransport(server), cache=cache)
...         async with httpx.AsyncClient(transport=transport) as client:
...             return (await client.get("https://example.com")).text
>>> asyncio.run(main())
'ok'

```

:warning: `httpx` ignores the proxy environment variables (`HTTPS_PROXY`, ...) when a transport is
given. Proxies, `verify`, `cert` and `http2` are options of the inner transport, for example
`httpx.HTTPTransport(proxy="http://localhost:3128", http2=True)`.

## Properties

What the HTTP helpers guarantee, and where each guarantee stops. The
[properties of the package](package.md) apply too.

| Property           | Guarantee                                                                                                                   | Limits                                                                                                                                                                      |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The client `httpx` | Every method and option of the client keeps its meaning, with or without retries and cache.                                 | The proxy environment variables are not used with a transport. A miss that can be cached reads the whole body.                                                              |
| Safe retries       | Only the idempotent methods are retried by default, never sooner than the server asks.                                      | A method that HTTP defines as idempotent may not be on your server. An error raised while the body is read is not retried.                                                  |
| Faithful cache     | A response from the cache has the URL, status, headers, content and `history` of the one that the server sent.              | `extensions` (the HTTP version and reason phrase of the server) and `elapsed` are not those of the original.                                                                |
| Sound cache        | By default, a cached response is served only for a request with the same method, URL, headers and body.                     | A header named in `ignore_headers` is not compared. The key does not describe the inner transport (proxy, TLS), and `Cache-Control`, `ETag` and `Vary` are not interpreted. |
| Usable cache       | The caller can name the headers that do not change the answer, with `ignore_headers`, so that such a request can still hit. | Nothing checks that an ignored header does not change the answer.                                                                                                           |

## Retries

```pycon
>>> import httpx
>>> from persista.http.httpx import RetryTransport
>>> from persista.http.retry import RetryPolicy
>>> answers = iter([httpx.Response(503), httpx.Response(200, text="ok")])
>>> server = httpx.MockTransport(lambda request: next(answers))
>>> transport = RetryTransport(server, policy=RetryPolicy(max_retries=5, max_delay=0))
>>> with httpx.Client(transport=transport) as client:
...     client.get("https://example.com").text
'ok'

```

The rules are those of `persista.http.retry.RetryPolicy`:

| Argument             | Default                                            | Meaning                                        |
| -------------------- | -------------------------------------------------- | ---------------------------------------------- |
| `max_retries`        | `3`                                                | retries per request; `0` disables them         |
| `retry_status_codes` | `429`, `500`, `502`, `503`, `504`                  | statuses of the responses that are retried     |
| `retry_methods`      | `DELETE`, `GET`, `HEAD`, `OPTIONS`, `PUT`, `TRACE` | methods that are retried                       |
| `max_delay`          | `60.0`                                             | maximum delay between two attempts, in seconds |

To change them for one request, pass a policy in its extensions:

```python
client.get(url, extensions={"persista_retry": RetryPolicy(max_retries=0)})
```

### Which Requests Are Retried

A request is sent again after:

- a response whose status is in `retry_status_codes`;
- a transport error (`httpx.TransportError`): a timeout, a network or proxy error, or an invalid
  response of the server. `httpx.UnsupportedProtocol` and `httpx.LocalProtocolError` are not
  retried.

Only the methods in `retry_methods` are retried. By default these are the idempotent methods: a
`POST` or `PATCH` request that failed may have been applied by the server, so it is sent once. Add
them if your API accepts it (for example with an idempotency key):

```python
from persista.http.retry import IDEMPOTENT_METHODS, RetryPolicy

policy = RetryPolicy(retry_methods=IDEMPOTENT_METHODS | {"POST"})
```

A request whose body can only be read once is never retried: an iterator or a file passed as
`content` or `data`, and any `files` upload. Pass `bytes`, `str`, `json`, or a form (`data` as a
mapping) to allow retries.

After the last attempt, its response is returned or its transport error is raised. A transport
receives one request per redirect, and each one has its own retries. The `timeout` applies to each
attempt, not to the whole call.

### Delay Between Attempts

If the response has a `Retry-After` header (a number of seconds or an HTTP date), the transport
waits that long. If the header asks for more than `max_delay`, the request is **not** retried, and
the response is returned: a request is never sent again sooner than the server asks. Without a
header (or with one that cannot be read), the delay before the retry `n` is a random number between
one half and the whole of `2 ** (n - 1)` seconds, at most `max_delay`.

## Caching

Give `CacheTransport` an open `Cache` (see the [caching user guide](cache.md)). The methods in
`cacheable_methods`, by default `("GET",)`, are cached. The transport does not close the cache.

To send one request without the cache:

```python
client.get(url, extensions={"persista_cache": False})
```

### What Is Cached

The responses with a 2xx status, and the permanent redirects (301 and 308), without a `Set-Cookie`
header. A temporary redirect (302, 307) is sent again on every call, and only its target is cached.

An entry keeps the status, the list of header pairs and the raw body as the server sent it, so a
response from the cache is the same: repeated headers stay separate, a compressed body is decoded by
the client as usual, and `client.stream` works. The body is kept in base64, so any codec works,
also JSON. On a miss that can be cached, the whole body is read before the response is returned,
also inside `client.stream`.

### What Identifies a Cached Response

The transport receives the final request, after the `base_url`, the cookies and the `auth` of the
client. A cached response is served only for a request with the same:

- method;
- URL, with its query parameters;
- headers, including the `Authorization` header of `auth` and the cookies, except the
  [ignored ones](#ignored-headers);
- body.

So an authenticated request is cached, under a key that contains its credentials, and two users do
not see each other's responses. The cache then holds authenticated responses: protect it like the
data of the server. The `Cache-Control`, `ETag`, and `Vary` headers are not interpreted.

A request is not cached if its body is a one-shot stream (an iterator, a file or a `files` upload).

The key does not describe the inner transport (proxy, TLS settings): do not share a cache between
clients for which it changes the response. A read-only cache serves the hits, and the misses are not
written. A closed cache raises `RuntimeError`.

### Ignored Headers

A header that changes on each call, such as the `x-request-id` or `traceparent` that a tracing
library adds, gives each request its own key, so it never hits. Name such headers in
`ignore_headers` (case-insensitive). They are still sent to the server:

```pycon
>>> import httpx
>>> from persista.cache import Cache
>>> from persista.http.httpx import CacheTransport
>>> calls = []
>>> def handler(request):
...     calls.append(request.headers["x-request-id"])
...     return httpx.Response(200, text="ok")
...
>>> with Cache() as cache:
...     transport = CacheTransport(
...         httpx.MockTransport(handler), cache=cache, ignore_headers=("x-request-id",)
...     )
...     with httpx.Client(transport=transport) as client:
...         for request_id in ["1", "2"]:
...             _ = client.get("https://example.com", headers={"x-request-id": request_id})
...
>>> calls
['1']

```

:warning: Ignoring a header that changes the answer (such as `Authorization`, `Cookie` or
`Accept-Language`) gives a wrong hit, for example the response of one user served to another.

## Credentials in Errors and Logs

The log messages of `persista` show a URL without its username and password; the query string is
kept. The errors of `httpx` are not rewritten: their messages (for example the one raised by
`raise_for_status`, which quotes the URL with its password) and the `request` and `response` objects
that they carry can contain the credentials of a URL, and the request headers. The loggers of
`httpx` can show URLs too (`httpx` logs each request at the `INFO` level). Prefer the `auth`
argument to credentials in a URL, and take care when you log an error.

## API Reference

See the [reference documentation](../refs/http.md) for the full API.
