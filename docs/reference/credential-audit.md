# The credential audit channel

An annex of [DEPLOYMENT.md](../DEPLOYMENT.md#routine-ops): what the key and
tenant scripts record, and where.

## The credential audit channel (#67)

`scripts/seed_tenant.py`, `scripts/rotate_key.py`,
`scripts/delete_tenant.py` and `scripts/copy_channels.py` record every mint,
every revoke, every key a tenant deletion cascades and every channel copy, to
journald under the syslog identifier `notifier-keys`:

```bash
journalctl -t notifier-keys                       # everything
journalctl -t notifier-keys --since "7 days ago" -o cat | jq .
```

Each key record names the tenant, the key id, its 8-character prefix, its
label and its environment — and never the raw key, which reaches stdout once
and nothing else. Every record also carries `database`: the name the script's
session was bound to, `notifier` or `notifier_dev`, never the URL (#101).
`environment` cannot stand in for it — it is how the *key* is marked, and a
`production` key can be minted into `notifier_dev`:

```bash
journalctl -t notifier-keys -o cat | jq 'select(.database == "notifier")'
```

Records before #101 (through 2026-10-03) have no `database`. A dev-database
change among them reads exactly like a production one; the only tell is
looking the key id up in both databases, which a revoke's DELETE forecloses. All three leave stdout to the operator: the `key=value` lines
they print themselves, nothing interleaved. Logs go to stderr, audit records
go to the journal.

**This is what pays for there being no `revoked_at` column.** #62 chose DELETE
because a filter every lookup must remember fails open where a missing row
fails closed, and took the audit value as a log line instead. A revoke deletes
the row, so this record is the only thing that will ever say which key died,
or when.

Durability is journald's: `/var/log/journal` exists here, so records survive
reboots, bounded by the default cap of 10% of `/` (about 2 GiB; at the
~3.7 MiB/day measured while a minute-by-minute sweep still ran here, order of
a year and a half, and longer since it went in #83 — not an archive guarantee). If the journal socket is ever unreachable the
scripts print the records on stderr and say loudly that they are not durable;
they are never dropped silently, which is what happened for the whole life of
the feature before #67.

**Records through 2026-09-23 include the test suite's** (#84): test mints
that read exactly like production ones (`environment: production`, an `nk_`
prefix, label `smoke` among others). A `tenant_id` absent from the production
`tenants` table is the only tell. journald cannot delete single entries, so
they age out with rotation; both test suites now send the channel elsewhere.

**Two `api key revoked` records name keys that were still live** (#100). Until
then `mint` and `revoke` emitted as they flushed, before the caller chose
between commit and rollback, so each `rotate_key.py --dry-run` that preceded
a real revoke recorded it first. The real record follows its phantom by
seconds to minutes:

| Phantom (rolled back) | Real | Key |
|---|---|---|
| 2026-10-01T14:30:54.884Z | 2026-10-01T14:51:46.664Z | `01M29D3MSWMEFR8F6HE8TZW8PJ` |
| 2026-10-02T18:48:01.519Z | 2026-10-02T18:48:02.081Z | `01M2GNMPF37BPA8K3EW3HE9F13` |

No other revoke is duplicated. A rolled-back *mint* never duplicates — its key
id recurs nowhere — so the tell is a mint record matching no key and no later
record: every one since #84 matches a live key in production or `notifier_dev`
or a later revoke, and earlier ones cannot be told from #84's test leakage.
Records now follow the commit: a dry run, a refusal or a failed commit leaves
nothing.

**Three production credential changes predate this channel** and exist only in
an agent transcript. They are recorded here because nothing else records them:

| Date | Change | Tenant | Key |
|---|---|---|---|
| 2026-09-14 | Tenant deleted (key cascaded) | `watcher-backup` | `01M2E8ARPEH40779MBFDWC1MNV` |
| 2026-09-14 | Key minted | `watcher` | `01M2GNMPF37BPA8K3EW3HE9F13` "watcher nightly backup check-in" |
| 2026-09-14 | Key revoked | `watcher` | `01KQE8352TXKQ60WDJA5PDE42M` "watcher-prod", dormant since 2026-04-30 |

They were not backfilled into the journal: a synthesized record carrying a
2026-09-22 timestamp and a reconstructed payload would be indistinguishable
from an observed one, which is worse than a gap that names itself.

**Deleting a tenant records every key it destroys** since #79 —
`scripts/delete_tenant.py` emits one `api key destroyed with tenant` record
per cascaded key, then a closing `tenant deleted` summary. The first row above
is the hole that closed. The summary comes last on purpose: per-key records
with nothing after them are a run that died mid-recording.

It fires on the sanctioned path only. A hand-run `DELETE` still records
nothing — the cost #62 declined a database-level trail to avoid — and it does
not work anyway: `dispatch_attempts.channel_id` is `ON DELETE RESTRICT`, so
the bare statement raises a foreign-key violation for any tenant that has ever
dispatched. [COMMANDS.md](../COMMANDS.md#deleting-a-tenant) has the flags and the
rest of the reasoning.
