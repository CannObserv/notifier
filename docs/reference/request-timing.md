# Request timing lines (#200)

uvicorn writes its access line when a response starts, and **skips it if the
client has already gone**. Before #200, a caller that timed out left no line,
and nothing recorded when its request had arrived. Every `/api/v1/` request
now logs two lines from `src.api.timing`, sharing a `request_id`:

- **`request received`**, written on arrival.
- **`request completed`**, written when the response starts, even after the
  client has hung up. It carries `status`, `client_connected`, `tenant_id`,
  `dispatch_id`, `replayed`, `total_ms` and `phases_ms`.

`/health` and `/ready` aren't logged.

```bash
sudo journalctl -u notifier --since "…" --until "…" -o cat \
  | jq -R -c 'fromjson? | select(.logger == "src.api.timing")'
```

`-R` with `fromjson?` skips lines that aren't JSON instead of aborting on
them. `-u notifier` includes systemd's own plain-text lines for the unit
(`Stopping …`, `Started …`), and any window covering a restart has them. A
plain `jq` aborts at the first one, printing only what came before it: the
rest of the window is missing, and the only sign is a parse error on stderr
(#201).

`phases_ms` is in the order the request ran. Each value is the time since the
previous mark:

| phase | ends when |
|---|---|
| `auth` | the handler starts. Covers the body being read and validated, and the key lookup and its `last_used_at` commit |
| `lookup` | the idempotency-key SELECT (or redeliver's `FOR UPDATE`) has run. Includes a pool checkout |
| `render` | the template has been loaded and validated and both sections rendered |
| `channels` | the channels have been loaded |
| `row` | the dispatch row is written (its `created_at`) |
| `delivery` | the last channel finished (its `finished_at`) |
| `key_wait` | instead of `row`/`delivery`: the INSERT queued behind a concurrent request with the same key, which won |
| `commit` | the commit and refresh are done |
| `respond` | the response starts: serialising, then the line itself |

`client_connected: false` together with a missing access line means the caller
gave up first. The phases then show whether notifier or the wire spent the
time: a large `auth` or `lookup` points at the database, and a total far below
the caller's timeout means the time was lost before the request arrived.
