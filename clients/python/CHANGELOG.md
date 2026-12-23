# Changelog

## Unreleased

### Changed
- The docstrings of `HealthResponse` and the generated `/health` endpoint no longer say that both endpoints always report the same `build`. Each runs its own release, so the builds are usually the same but can differ. The advice is unchanged: assert on `environment`, never `build` (CannObserv/notifier#223).

### Unchanged
- The public API, every generated signature and field, and all behaviour.

## 0.5.0 — 2026-12-04

Every method now raises a `NotifierError` for an answer it can't return as a success: any status outside 2xx, a 3xx included, and, as the new `MalformedResponse`, a 2xx it can't parse. Until now only a status of 400 or more was an error. A 3xx came back as a success, and an unparseable 2xx escaped as whatever the parser raised. No retry behaviour moves. A MINOR because the `except` clause that catches some of these moves (CannObserv/notifier#198).

### Breaking
Each moved case, measured on 0.4.1:
- **A 3xx is an error.** It raises a plain `NotifierError` with `.status_code` set and the message `http 302` (or whatever the status is).
  - `health()` and `ready()` returned `{}` on a 3xx with an empty body, as if they had succeeded.
  - `channels.delete()` and `templates.delete()` returned `None`.
  - `channels.list()`, `templates.list()` and `apprise.list_plugins()` raised `json.JSONDecodeError`.
  - `dispatch()` and every other method returning a typed model already raised `NotifierError` for a 3xx with an empty body. The class is the same, but the message is now `http 302` instead of `empty response body, expected …`. A 3xx with a body raised `json.JSONDecodeError`.
- **A 2xx whose body isn't JSON raises `MalformedResponse`, not `json.JSONDecodeError`.** That covers a proxy's or captive portal's HTML page with a 200, in every method. `MalformedResponse` is not a `ValueError`, so an `except ValueError` or `except json.JSONDecodeError` around an SDK call no longer matches it. Catch `NotifierError` or `MalformedResponse`.
- **A 2xx JSON body of the wrong shape raises `MalformedResponse`.** It used to raise whatever the parser hit: `KeyError` from `dispatch()` on `{}`, and `KeyError`, `TypeError` or `ValueError` from a list method given an object or a malformed item.
- **`health()` and `ready()` on an empty 2xx raise `MalformedResponse`** instead of returning `{}`. So does a JSON value that isn't an object.
- **A delete answered with a 2xx body raises `MalformedResponse`** instead of returning `None`. A 204, or an empty 200, still returns `None`.
- **A `NotifierError` handler can no longer assume `.response` holds notifier's JSON error body.** For a 3xx, or a `MalformedResponse`, `e.response.json()` can raise inside the handler. Check `e.status_code >= 400` before reading it, or catch the decode error, as status's `_detail_channel_ids` already does.
- **What this moves in the cohort's consumers:**
  - **status:** the three probes, `check_endpoint`, `check_template` and `known_channel_ids`, catch no `NotifierError`.
    - A 3xx or an empty 2xx from `health()` used to come back as `{}` and was reported as an environment mismatch. It now escapes `check_endpoint`.
    - An unusable answer to the other two probes escaped before this release, and it still does.
    - On the send and redeliver paths, a malformed 2xx used to escape. It now reaches their `NotifierError` branch and is classed as rejected.
  - **archiver:** a malformed answer moves from its last branch, `(KeyError, TypeError, ValueError, AttributeError)`, to its `NotifierError` branch. On the dispatch path, that branch decides whether to retry from the status code. So a malformed 2xx, or a 3xx with a body, is no longer marked retryable.
  - **power-map and address-validator:** a malformed answer moves from the last-resort `except Exception` to the `NotifierError` clause. A 3xx from `health()` is now raised into that clause, where before it was logged as environment `None`. Nothing is dispatched in either case, as before.

### Added
- **`notifier_client.MalformedResponse`**, a `NotifierError` raised for a 2xx the SDK can't use. That means a body that won't parse, a body of the wrong shape, an empty body where one is required, or a body where none is expected.
  - It carries `.status_code` and `.response`. The parser's exception, where there was one, is its `__cause__`.
  - Its only base is `NotifierError`: not `ValueError`, and not `ServerError`, which promises a 5xx the transport has already retried.
  - It is never retried, whatever the `idempotency_key`: a dispatch answered this way may already have landed.

### Changed
- The `empty response body, expected …` message now ends with the status, as in `(HTTP 200)`. A body that won't parse says so, followed by the status and the parser exception's type, as in `malformed response body, expected DispatchOut (HTTP 200; KeyError)`. The exception's text stays in `__cause__`, because it can quote the body.

### Fixed
- A 3xx no longer comes back as a success (above).
- The README's Usage example used `https://notifier.exe.xyz`, which times out, because the service binds the tailnet only. It now uses `http://notifier:9000` for production and names `http://notifier:9001` for development.

### Unchanged
- The server's API. No route, request body or response schema changed, and `notifier_client.generated` is identical to 0.4.1's.
- Every `NotifierClient` and sub-client method keeps its signature and return type. Every name in `notifier_client.__all__` and `notifier_client.types` is still there, and `MalformedResponse` is added.
- Retry, `Retry-After` and idempotency semantics. The transport retries the same statuses as before. The mapping of 4xx and 5xx to `AuthError`, `ValidationError`, `RateLimited`, `ServerError` and `NotifierError` is unchanged, and so is `RequestError`. So are the runtime dependencies.

## 0.4.1 — 2026-12-03

Nothing here needs a change in a consumer: every `except` clause written for 0.4.0 still matches (CannObserv/notifier#179, #180).

### Added
- **`notifier_client.RequestError` is the thing to catch for a network failure.** A call raises it when no usable response came back: the connection was refused or dropped, the call timed out, or the body would not decode. Catch it in place of `httpx2.HTTPError` or `httpx2.TransportError` and your code no longer imports the HTTP library. A project that declares `httpx2` only for that clause can then drop it. Adopting the name is optional: it is httpx2's `RequestError` itself, not a wrapper, so the clauses you have keep matching. It is not a `NotifierError`, and neither catches the other's errors. If you catch `httpx2.TransportError` today, `RequestError` is wider: it also catches `httpx2.DecodingError`, a body that fails to decode, which the SDK doesn't retry (CannObserv/notifier#179).

### Changed
- The server runs apprise 2.3.0 (was 2.2.0, CannObserv/notifier#187). No response schema moved. What a consumer can see through `client.apprise`:
  - `list_plugins()` lists 6 more plugin schemas (173 → 179): `acs`, `awswhatsapp`, `bale`, `instagram`, `notifyapp` and `opsimates`. None was removed.
  - In `get_plugin`, `slack` gains a third variant at index 2, with no required tokens. Indexes 0 and 1 are as they were, so `assemble`'s `variant_index` still picks the same template. `jsons`, `xmls`, `forms`, `apprises` and `synologys` gain a `path` token, and `pushplus` gains `target_topic` and `target_user`. `vapid`'s `subscriber` token is typed `email`, where it was `string`.

### Fixed
- `RedactingFilter` masks the API key inside a log message or argument that isn't a string. httpx2 logs the request URL as an `httpx2.URL` object, so a key inside a URL passed through unmasked; httpx did the same. No SDK call leaked a key this way, because the SDK sends it in a header and the request line doesn't carry headers. A message or argument that doesn't hold the key is left as the object it was, so nothing changes in how other records format (CannObserv/notifier#180).
- `RedactingFilter` no longer breaks a record logged with mapping arguments, as in `logger.info("%(status)s", {"status": ...})`. It rebuilt the mapping as a tuple, and the record then failed to format (CannObserv/notifier#180).
- The README and the filter's docstring now say what the filter covers and what it doesn't: `exc_info` tracebacks, `extra` fields, and any copy of the key that isn't verbatim.

### Unchanged
- The server's API. No route, request body or response schema changed, and `notifier_client.generated` is identical to 0.4.0's.
- Every `NotifierClient` and sub-client method keeps its signature and return type. Every name in `notifier_client.__all__` and `notifier_client.types` is still there.
- What the SDK raises, and when. `RequestError` names a class the SDK already raised. Retry, `Retry-After`, idempotency and error-mapping semantics are identical to 0.4.0, and so are the runtime dependencies.

## 0.4.0 — 2026-11-16

The SDK moves from httpx to [httpx2](https://github.com/pydantic/httpx2), Pydantic's maintained fork of httpx 0.28.1, the version 0.3.x pinned. The fork renamed the package, its logger and `httpcore`, and left the API as it was. Every `NotifierClient` method, argument and return type is unchanged. What a consumer changes is where its own code names httpx (CannObserv/notifier#141).

### Breaking
- **A network failure now raises httpx2's exception, not httpx's.** Once retries are exhausted, the SDK re-raises the transport error as it always has, but `except httpx.HTTPError` or `except httpx.TransportError` around an SDK call no longer matches it. Nothing fails to tell you: the clause just stops catching. Change it to `httpx2.HTTPError` or `httpx2.TransportError`, and declare `httpx2` yourself if your code imports it. A project that imported httpx only to catch these can drop it.
- `NotifierError.response` is an `httpx2.Response`. The attributes are the same.
- The request log line is on the `httpx2` logger, and httpcore's are on `httpcore2.*`. Move any `RedactingFilter`, level or handler you attached to `httpx` or `httpcore`. A filter left on `httpx` sees nothing.
- `notifier_client.retry.RetryTransport` subclasses `httpx2.AsyncBaseTransport` and wraps an httpx2 transport. It isn't exported from the package root.
- The generated client (`notifier_client.generated.Client` and `AuthenticatedClient`, which the package root has never exported) renames `httpx_args` to `httpx2_args`. The same goes for `get_httpx_client`, `set_httpx_client`, `get_async_httpx_client` and `set_async_httpx_client`, which become `*_httpx2_*`. That's openapi-python-client 0.30.0's output.
- **If your tests mock the SDK with respx:** respx mocks httpx only. Call `httpx2.alias_httpx()` before anything imports httpx. respx's own pytest plugin imports httpx at startup, so disable it with `-p no:respx` and load `respx.plugin` from `conftest.py` after the alias. This package's `tests/conftest.py` is a worked example.

### Changed
- The runtime dependency is `httpx2>=2.16.2,<3`, replacing `httpx>=0.28.0,<0.29`. It brings `httpcore2` and `truststore`.
- **TLS verification for an `https://` base URL now uses the operating system's trust store instead of certifi.** On macOS and Windows it goes through `truststore`. On Linux it uses OpenSSL's system CA paths. `SSL_CERT_FILE` and `SSL_CERT_DIR` still take precedence. A certificate chained to a CA that certifi carries but the OS store lacks will stop verifying. Plain `http://` base URLs, including the cohort's calls over the tailnet, are unaffected.
- The `User-Agent` header is `python-httpx2/<version>`.
- `generated/` was regenerated with openapi-python-client 0.30.0. Apart from the httpx2 rename above, the only change is `HealthResponse`'s docstring. It now says a key the server's database doesn't hold gets a 401, and a `development` key it does hold gets a 403 (CannObserv/notifier#138).
- The server runs apprise 2.2.0 (was 1.13.1: 2.1.0 under CannObserv/notifier#111, then 2.2.0 under #174, which carries the fix for GHSA-cfp4-m43r-v9q4). No response schema moved, but three things a consumer can see did:
  - `apprise.list_plugins()` lists 33 more plugin schemas, and `chime` is gone (141 → 173). A `chime://` channel stops delivering and can't be created again. In `get_plugin`, `mailto` loses its `pgpkey` arg and `tgram` gains `album`. For `mailgun`, `mailto`, `slack`, `json`, `syslog` and `tgram`, `assemble`'s `variant_index` still picks the same template.
  - Telegram channels now receive the Markdown source rather than notifier's HTML render. Email channels (`mailto`, `mailgun`) still get the HTML render, and a channel's `?format=` override still wins.
  - A channel that hasn't finished sending after 60 seconds is recorded as a failed attempt, even if apprise finishes delivering it in the background. The realistic case is an unbatched `mailgun` channel with a dozen or more recipients. If you `redeliver` that attempt, those recipients can get the notification twice.

### Removed
- The generated `notifier_client.generated.api.monitors` endpoints and their models (`MonitorCreate`, `MonitorOut`, `MonitorUpdate`, `CheckinRequest`, `CheckinResponse` and their nested types). The server no longer serves `/api/v1/monitors`: dead-man's timers moved to co-status (CannObserv/status), whose check-in contract is unchanged, so consumers switch base URL and key, not code. The public surface never exported these (CannObserv/notifier#83).

### Fixed
- `POST /dispatch` retried with the same `idempotency_key` while the first call is still sending now waits for it and returns 202 with the same dispatch record. Before this fix the retry got a 500 once the first call committed: sequential replay was safe, concurrent replay was not, and a client retries concurrently exactly when the first call timed out. No notification was ever sent twice. If the first call fails and rolls back, the retry delivers as a fresh dispatch (CannObserv/notifier#115).

### Unchanged
- Every `NotifierClient` and sub-client method keeps its signature and return type. Every name in `notifier_client.__all__` and `notifier_client.types` is still there.
- Request paths, bodies and headers are identical to 0.3.2, except `User-Agent` (above). So are retry, `Retry-After`, idempotency and error-mapping semantics. `RetryConfig` takes the same arguments.

## 0.3.2 — 2026-09-30

### Added
- `client.redeliver(dispatch_id)` — retry a dispatch's failed channels, as each one's next attempt under the same dispatch. Until now a transient failure was final: replaying the idempotency key returns the stored `failed` record, and a new key resends to every channel, including those that already succeeded. Channels that succeeded are never resent. Each channel gets at most 5 attempts, and past that the call is a 409. Never auto-retried. `DispatchOut.attempts` can now list a channel more than once; its outcome is the entry with the highest `attempt` (CannObserv/notifier#96).
- `health()` and `ready()` now return `database` and `environment` alongside the existing fields, and the server documents both in `/openapi.json` as `HealthResponse` and `ReadyResponse`. Nothing distinguished notifier's production endpoint from its dev one in-band before this: both serve one working tree, so `build` reports the same SHA on both and will keep doing so. Check `environment` (`"production"` | `"development"` — the same vocabulary an API key is marked with) when pointing a consumer at a notifier, especially a dead-man's timer, where the wrong endpoint inverts the alert rather than merely breaking it (CannObserv/notifier#58).

### Changed
- `/ready`'s 200 and 503 are documented as separate models, `ReadyResponse` and `NotReadyResponse`. The 200's `database` and `environment` are non-nullable — one model covering both statuses would have published them as optional on the path where they are always present. The 503 body is unchanged from every prior release: `{"status": "not_ready", "db": false}`.
- `ready()` raises on a 503 rather than returning the not-ready body, as it always has — now documented, because the server newly models that body and the generated client parses it, so the two layers differ in what a caller can observe. Retry behaviour is unchanged: the 5xx is retried before it is raised.
- `health()` and `ready()` still return `dict[str, Any]`, deliberately, though a typed model now exists for both. These are the first calls made against an endpoint the caller is not yet sure of; a mapping tolerates a field a newer server added.

### Fixed
- Every method that takes an ID or plugin schema (`channels.*`, `templates.*`, `apprise.get_plugin`/`assemble`, `redeliver`) now URL-escapes it as a single path segment, as the generated client always has. Before, the value went into the path unescaped, so `/`, `?`, `#` or `%` changed which URL was requested, and httpx resolved `..`: `redeliver("a/../b?c=1")` requested `/api/v1/dispatch/b?c=1`. The server validates ULIDs, and a key reaches only its own tenant, so the realistic effect was a wrong 404 or hitting a different resource of your own. An ID that is empty, `.` or `..` now raises `ValueError` before any request is sent, because escaping can't stop httpx resolving it: `templates.preview("..")` requested `POST /api/v1/preview`. Valid ULIDs and schema names produce the same URLs as before (CannObserv/notifier#97).
- `POST /dispatch` with a channel listed twice in `channel_ids` sends to it once and returns 202 with one attempt. Before this fix it sent twice, then failed with a 500 whose rollback left no record, so replaying the same idempotency key sent twice more (CannObserv/notifier#96).

## 0.3.1 — 2026-09-01

### Removed
- `python-dateutil` from the SDK's dependencies. openapi-python-client 0.29 parses date fields with `datetime.datetime.fromisoformat` instead of `dateutil.parser.isoparse`, so nothing this package ships imports it any more. A consumer that reached `dateutil` transitively through notifier-client must declare it directly (CannObserv/notifier#45).

### Changed
- **The SDK and the notifier server now carry one version, and this is the release where they meet.** The server's version moves 0.1.0 → 0.3.1; no server 0.2.x ever existed, and the earlier `v0.2.0`/`v0.2.1` tags name SDK versions only. A server you point this client at reports `0.3.1` as `info.version` in `/openapi.json` where it previously reported `0.1.0` — the one consumer-visible effect. Enforced by a gate, not a convention: `tests/ci/test_version_lockstep.py` fails if any version site disagrees, and `tests/ci/test_release_tags.py` fails a release whose tag was never cut — which is why 0.3.0 and 0.3.1 were both released untagged and unreachable until now (CannObserv/notifier#50, closing #49).
- Regenerated `generated/` with openapi-python-client 0.29. Alongside the date parsing above: the status enums derive from `enum.StrEnum` rather than `(str, Enum)`, and the underlying client's context managers and setters return `Self`.

### Unchanged
- **The public API is unaffected.** `str(DispatchOutStatus.SUCCEEDED)`, `f"{...}"` and `== "succeeded"` all behave exactly as they did under `(str, Enum)` on the supported interpreters — checked, not assumed. Wire format, retry, idempotency, and error semantics identical to 0.3.0.

## 0.3.0 — 2026-08-25

### Added
- `AuthErrorDetail` in the generated models. The server now documents `401` and `403` on every `/api/v1` operation, so authentication failures are visible in the OpenAPI spec instead of being undocumented runtime behavior (CannObserv/notifier#22).

### Changed
- Generated operation return types widened from `T | None` to `AuthErrorDetail | T | None`, reflecting the newly documented responses.

### Unchanged
- **The public API is unaffected.** `notifier_client`, `notifier_client.types`, and every sub-client method keep their existing signatures — `channels.list()` still returns `list[ChannelOut]`. The sub-clients issue their own HTTP requests rather than calling `generated/`, so the widening is confined to internals that `clients/python/README.md` already documents as regenerated and not hand-edited.
- Wire format, retry, idempotency, and error semantics identical to 0.2.1.

## 0.2.1 — 2026-05-02

### Added
- `DispatchOutStatus` and `DispatchAttemptOutStatus` enums exported from `notifier_client` and `notifier_client.types`. `DispatchOut.status` and `DispatchAttemptOut.status` are now typed as these enums (previously `str`). String equality is preserved — `result.status == "succeeded"` continues to work.
- `DispatchAttemptOut` exported from `notifier_client` and `notifier_client.types` (was accessible via `DispatchOut.attempts` but not importable directly).

## 0.2.0 — 2026-05-01

### Breaking
- `dispatch()` now returns `DispatchOut` (typed `attrs` model), not `dict`.

### Added
- `notifier_client.types` — stable public re-exports of generated models.
- `client.channels.{list, create, get, update, delete, send_test}` returning `ChannelOut` / `ChannelTestResponse`.
- `client.templates.{list, create, get, update, delete, preview}` returning `TemplateOut` / `TemplatePreviewResponse`.
- `client.preview()` — stateless inline render returning `PreviewResponse`.
- `client.apprise.{list_plugins, get_plugin, assemble}` returning `PluginListItem` / `PluginDetail` / `AssembleResponse`.
- `_typed_request` raises a clean `NotifierError` (not `KeyError`) when a typed endpoint returns 200 with empty body.

### Changed
- `client.channels.test()` renamed to `client.channels.send_test()` for clarity (test is an action, not a verification).
- `dispatch()` now omits `variables` from the request body when caller passes `None` (or omits the kwarg). Previously sent an empty dict; now consistent with how `metadata` is handled.
- Internal: `dispatch()`, `client.preview()`, `apprise.assemble()` now build request bodies via codegen `*Request` models for consistency with the rest of the SDK. Wire format unchanged for documented endpoints.

### Unchanged
- `health()` and `ready()` still return `dict[str, Any]` — server schema is free-form.
- Retry / 429 / idempotency / error semantics identical to 0.1.0.

## 0.1.0 — 2026-04-30

Initial release. `dispatch()`, `health()`, `ready()` only; dict returns; full retry + idempotency + typed errors.
