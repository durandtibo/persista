# Security Policy

## Supported Versions

Security fixes are only released for the latest version on PyPI. Older versions are not patched, so
please upgrade to the latest release before reporting an issue.

## Reporting a Vulnerability

The `persista` team takes security bugs seriously. We appreciate your efforts to responsibly
disclose your findings.

### Where to Report

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, please report security vulnerabilities privately using
[GitHub Security Advisories](https://github.com/durandtibo/persista/security/advisories/new).

### What to Expect

- We will acknowledge receipt of your report within **5 business days**.
- We will provide an initial assessment (including whether the report is accepted, and an estimated
  timeline for a fix) within **10 business days** of acknowledgment.

### What to Include

Please include the following information in your report:

- Type of issue (e.g., arbitrary code execution, SQL injection, path traversal, information
  disclosure, denial of service via crafted input, etc.)
- Full paths of source file(s) related to the manifestation of the issue
- The location of the affected source code (tag/branch/commit or direct URL)
- Any special configuration required to reproduce the issue, such as the store backend and codec
- Step-by-step instructions to reproduce the issue
- Proof-of-concept or exploit code (if possible)
- Impact of the issue, including how an attacker might exploit the issue

This information will help us triage your report more quickly.

### Security Update Policy

- Security updates will be released as soon as possible
- Security updates will be clearly marked in release notes
- We will notify users through GitHub releases and other appropriate channels

## Known Security Considerations

`persista` stores and caches data in memory, files, databases and servers, and can cache HTTP
responses. Keep the following in mind:

- **`PickleCodec` executes arbitrary code by design**: decoding a `pickle` payload can run any code.
  **Only use `PickleCodec` with data that only trusted writers can change.** Anyone who can write to
  the directory, database or server of such a store (or of a cache or memoized function that uses it)
  can run code in the programs that read it. The default `JsonCodec` does not have this risk.
- **Configurations can execute arbitrary code**: the stores and caches can be built from a
  configuration with `coola.factory.resolve_object`, which imports and calls whatever the `_target_`
  key names. **Never pass it a configuration that comes from untrusted input.** See the
  [security policy of `coola`](https://github.com/durandtibo/coola/blob/main/SECURITY.md).
- **Credentials**: the representations and log messages of `persista`, and the errors that it raises
  itself, do not show the password of a URL or of a connection string. This does not cover everything:
  errors of the underlying libraries (database drivers and HTTP libraries) are not rewritten and
  can contain credentials, and a connection string, a URL or a configuration of a server store can
  contain its password. Treat them as secrets.
- **Sensitive data at rest**: `persista` does not encrypt what it stores. Restrict the access to the
  files, databases and servers that hold your data, and use an encrypted connection (such as
  `rediss://`, or `sslmode=verify-full` for PostgreSQL) to reach a server over a network.
- **Cached data**: a cache keeps results in its store, including HTTP responses, which can hold
  personal data or secrets. A store shared between users or programs shares these entries, and a
  writer of the store controls what the readers receive. The keys of a cache are written in the log
  messages at the `DEBUG` level: do not put a secret in a key.
- **Untrusted keys and values**: the number and the size of the entries are not limited, and there is
  no eviction. Check what untrusted callers can write, to avoid filling the memory or the disk.
