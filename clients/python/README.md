# notifier-client

Async Python SDK for the [notifier](https://github.com/CannObserv/notifier) service.

## Install

```toml
[project]
dependencies = ["notifier-client"]

[tool.uv.sources]
notifier-client = { git = "https://github.com/CannObserv/notifier.git", subdirectory = "clients/python", tag = "v0.5.0" }
```

`CannObserv/notifier` is public, so this needs no credential — no SSH key, no
deploy token, no index. To adopt a later release, change the tag and re-run
`uv sync`; to stay put, do nothing.

This is the canonical form: it is what the notifier repo's
[`docs/RELEASING.md`](https://github.com/CannObserv/notifier/blob/main/docs/RELEASING.md)
documents and what the sibling `cannobserv` library uses, so a service
consuming both pins them the same way. The one-liner below is equivalent and
writes a direct URL reference instead:

```bash
uv add "notifier-client @ git+https://github.com/CannObserv/notifier.git@v0.5.0#subdirectory=clients/python"
```

## Versioning

The SDK and the server carry **one version**: `notifier-client` `X.Y.Z` is
generated from notifier server `X.Y.Z`, and the tag `vX.Y.Z` is the pin.
This is enforced by `tests/ci/test_version_lockstep.py` in the notifier repo,
which fails if any version site disagrees — it is a gate, not a
convention. A second gate refuses a release whose tag was never cut.

Both directions cost a release: a change to the server's schema and a change
confined to this package each bump the shared version. The
[`CHANGELOG.md`](CHANGELOG.md) entry says which — an `Unchanged` section means
the public API of this package did not move.

**Historical note.** Versions through 0.3.1 predate the lockstep: the server
declared 0.1.0 while this package reached 0.3.1, and tags `v0.2.0`/`v0.2.1`
name SDK versions only. 0.3.1 is the first release where the two agree; the
server's version jumps 0.1.0 → 0.3.1 to meet it, and no server 0.2.x exists.
Tags are immutable and were not re-pointed.

See [`CHANGELOG.md`](CHANGELOG.md) for version history.

## Usage

notifier listens on the cohort's tailnet only, with no public URL. From a
tailnet node, `base_url` is `http://notifier:9000` for production, or
`http://notifier:9001` for development: the endpoint that accepts
`development`-marked keys.

```python
from notifier_client import NotifierClient

async with NotifierClient(base_url="http://notifier:9000", api_key="nk_...") as client:
    ch = await client.channels.create(name="ops", apprise_url="slack://...")
    print(ch.id, ch.apprise_url_masked)

    test_result = await client.channels.send_test(ch.id)
    print("test:", test_result.success, test_result.reason)

    tpl = await client.templates.create(
        name="alert",
        title_template="{{ event }}",
        body_template="...",
    )

    result = await client.dispatch(
        template_id=tpl.id,
        variables={"event": "fire"},
        channel_ids=[ch.id],
        idempotency_key="evt-1",
    )
    print(result.status, [a.status for a in result.attempts])

    # result.status is DispatchOutStatus; a.status is DispatchAttemptOutStatus.
    # Both are str subclasses, so string comparison works either way:
    from notifier_client import DispatchOutStatus, DispatchAttemptOutStatus

    if result.status == DispatchOutStatus.SUCCEEDED:
        print("all channels delivered")
    elif result.status == DispatchOutStatus.PARTIAL:
        failed = [a for a in result.attempts if a.status == DispatchAttemptOutStatus.FAILED]
        print(f"{len(failed)} channel(s) failed:", [a.channel_id for a in failed])
```

### Working with dispatch results

`result.status` is a `DispatchOutStatus` enum with values `SUCCEEDED`, `PARTIAL`, and `FAILED`. Each `result.attempts[n].status` is a `DispatchAttemptOutStatus` with values `SUCCEEDED` and `FAILED`. Both inherit from `str`, so `result.status == "succeeded"` works alongside the enum form.

A dispatch makes one attempt per channel. To retry the channels that failed, call `client.redeliver(result.id)`: it resends the stored render to each channel whose latest attempt failed, as that channel's next attempt under the same dispatch, and returns the updated `DispatchOut`. Channels that succeeded are not sent again. Once a channel has redelivery attempts, `result.attempts` holds several entries for it, and its outcome is the one with the highest `.attempt`. Each channel gets at most 5 attempts; after that the call raises `NotifierError` with `status_code == 409`. `redeliver()` is never auto-retried. A channel whose URL is revoked fails every time, so fix the channel before redelivering.

### Sub-clients

- `client.channels.{list, create, get, update, delete, send_test}` → `ChannelOut` / `ChannelTestResponse`
- `client.templates.{list, create, get, update, delete, preview}` → `TemplateOut` / `TemplatePreviewResponse`
- `client.preview(*, title_template, body_template, variables, variables_schema=None)` → `PreviewResponse` (stateless inline render; rendering failures return 200 OK with `.error` populated, no exception)
- `client.apprise.{list_plugins, get_plugin, assemble}` → `PluginListItem` / `PluginDetail` / `AssembleResponse`

`client.dispatch(...)` and `client.redeliver(dispatch_id)` return `DispatchOut`. `client.health()` and `client.ready()` continue to return `dict[str, Any]` because the server's response is a free-form key/value bag.

### Idempotency

`POST /dispatch` is auto-retried on 5xx and network errors **only when `idempotency_key` is non-None**. Three call shapes:

| `idempotency_key=` | Behavior |
|---|---|
| `"some-string"` | Server-side dedupe per `(tenant_id, key)`; SDK auto-retries on transient failures |
| `AUTO` | SDK generates a ULID; same retry semantics as the explicit string |
| `None` *(default)* | Field omitted from request body; SDK does **not** auto-retry — first failure surfaces immediately |

### Choosing a timeout for `dispatch()`

`dispatch()` doesn't answer until every channel has sent. The server renders, writes the record, sends to each channel in turn, commits, and only then responds. The time to an answer is roughly **the sum of your channels' send times**, plus a fraction of a second.

Measured on production between 2026-12-04 and 2026-12-08, over 57 answered dispatches:

| | p50 | max |
|---|---|---|
| one chat-webhook channel send | 0.19 s | 1.06 s |
| one email-API channel send | 0.25 s | 0.40 s |
| record written → answer sent | 0.23 s | 0.88 s |

**Floor:** set `timeout` to at least the sum of your channels' worst send times plus 2 s, and never below the 10 s default. Two channels like the ones above come to about 1.5 s at worst, so the default covers them. A dispatch to many channels, or to a slow one, needs more.

**Ceiling:** notifier gives each channel up to 60 s before it records the send as failed. A hung channel can hold the answer that long, for each channel. A timeout below that means you stop waiting; it doesn't mean the dispatch failed.

**A timeout doesn't mean nothing was sent.** By the time your client gives up, notifier may already have delivered to every channel. On 2026-12-05 a dispatch was delivered in 1.3 s, but its caller gave up at 8 s and recorded a failure (CannObserv/notifier#200). So:

- **Pass an `idempotency_key`** (or `AUTO`) on any dispatch you'd retry. The SDK then retries a timeout itself, and the retry replays the stored result rather than sending again. A retry that arrives while the first call is still sending waits for it and gets the same answer.
- **Without a key**, a timeout raises `RequestError` at once. A new call sends to every channel again.
- **If your caller has its own deadline**, the SDK's retries count against it: up to `max_attempts × timeout`, plus backoff. Keep that inside the deadline, or lower `max_attempts`.

`timeout` is passed to httpx2, which applies it to each phase of the request separately (connect, write, read, waiting for a pooled connection), not to the whole call. notifier sends nothing until its answer is complete, so the read phase spans the whole dispatch. That is the phase that runs out.

### Retry tuning

```python
from notifier_client import NotifierClient, RetryConfig

retry = RetryConfig(
    max_attempts=5,  # default 3
    backoff_base=0.25,  # exponential: base * 2^(attempt-1)
    retry_on=frozenset({500, 502, 503, 504}),  # default
    honor_retry_after=True,  # honor 429 Retry-After header
    retry_on_network_error=True,  # retry a RequestError raised before the response arrives
)
async with NotifierClient(
    base_url=...,
    api_key=...,
    retry_config=retry,
    timeout=30.0,  # per-request timeout in seconds; default 10.0
) as client:
    ...
```

### Errors

A call that doesn't succeed raises one of two names, in one of three cases:

1. **The server answered with an error**, or with a redirect: `NotifierError`,
   or one of its typed subclasses.
2. **Something answered with a 2xx the SDK can't use**: `MalformedResponse`,
   a `NotifierError`. That's a body that won't parse or is the wrong shape,
   such as a proxy's or captive portal's HTML page served with a 200, a body
   missing where one is required, or one present where none is.
3. **No usable response came back**: `RequestError`, which is *not* a
   `NotifierError`.

Catch the base, or branch on the typed subclass:

```python
from notifier_client import (
    AuthError,  # 401, 403
    MalformedResponse,  # a 2xx the SDK can't parse; never retried
    NotifierError,  # base — also catches 404, other 4xx, and any 3xx
    RateLimited,  # 429 after retries are exhausted; carries .retry_after_seconds
    ServerError,  # 5xx after retries are exhausted
    ValidationError,  # 422; carries .field_path and .section
)

try:
    await client.dispatch(...)
except ValidationError as e:
    log.warning("notifier rejected request: %s at %s", e, e.field_path)
except RateLimited as e:
    log.warning("notifier rate-limited; back off for %s", e.retry_after_seconds)
```

A network failure is not a `NotifierError`. It raises `RequestError`: the
connection was refused or dropped, the call timed out, or the body's content
encoding (gzip, say) would not decode. A failure before the response arrives is retried first, where the call
is retried at all. A failure while its body is being read, a stall or a body
that won't decode, is raised at once.

```python
from notifier_client import NotifierError, RequestError

try:
    await client.dispatch(...)
except NotifierError as e:  # an answer came back, and it wasn't a usable success
    ...
except RequestError as e:  # no usable response came back
    ...
```

Neither clause catches the other's errors, so keep both.

Catch `RequestError` and your code never imports the HTTP library. The name is
the SDK's to keep: if the library under it changes again, your `except` clause
doesn't. Today it is [httpx2](https://github.com/pydantic/httpx2)'s
`RequestError`, the same class under the SDK's name, so an `except
httpx2.HTTPError` or `except httpx2.TransportError` written for 0.4.0 still
matches. `httpx2.TransportError` is the narrower of the three: it misses a body
that fails to decode. An `except httpx.HTTPError` written for 0.3.x matches
nothing, and nothing fails to tell you so.

`MalformedResponse` carries `.status_code` and `.response` like any
`NotifierError`, and the parser's exception, where there was one, as
`__cause__`. It is never retried, `idempotency_key` or not: a dispatch
answered this way may already have landed, so resend under the same key if
you resend at all.

### Logging

The SDK emits no logs of its own. httpx2 logs each request on the `httpx2` logger; if you log that traffic and want to mask the API key:

```python
import logging
from notifier_client import RedactingFilter

logging.getLogger("httpx2").addFilter(RedactingFilter(api_key="nk_..."))
```

The filter masks the key wherever it appears verbatim in the text of the
record's message or of an argument. That includes arguments that aren't
strings, such as the `httpx2.URL` on httpx2's request line. A message or
argument that doesn't hold the key is passed through as the object it was.

It is a guardrail for that request line, not a guarantee. It doesn't read
`exc_info` tracebacks or fields passed as `extra`, and it won't recognise an
encoded or truncated copy of the key. The SDK sends the key in a header, which
the request line doesn't carry.

## Development

This package is co-located with the notifier server in [CannObserv/notifier](https://github.com/CannObserv/notifier). The `generated/` subdirectory is regenerated from `app.openapi()` — never edit by hand. See [PR #1](https://github.com/CannObserv/notifier/issues/1).

### Integration tests

Integration tests are gated on `TEST_DATABASE_URL`. The fixture creates the
schema in that DB, spawns a uvicorn subprocess wired to it on an ephemeral
port, seeds a tenant, and drops the schema on session teardown. Every
subprocess receives `DATABASE_URL=$TEST_DATABASE_URL`, so production cannot
be polluted even if `/etc/notifier/.env` is exported into the parent shell.

While that server is up, `_run_schema` refuses to rebuild the database it is
serving. Dropping it mid-session wipes the schema *and* the seeded tenant out
from under the subprocess, and the only symptom is an unrelated test getting a
500 several steps later (issue #23). Error-path tests point at a different
database, which the guard allows.

```bash
. ../../scripts/load_env.sh
uv run pytest -m integration
```

Skips with a message if `TEST_DATABASE_URL` is not set.
