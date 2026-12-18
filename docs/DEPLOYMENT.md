# Deployment

Own VM since #43: `notifier.exe.xyz` (exe.dev, `pdx`) runs this service and its
PostgreSQL 16 cluster and nothing else. Consumers reach it over the
`cannobserv.org.github` tailnet — see
[reference/tailscale.md](reference/tailscale.md).

## First-time setup

> **Moving to releases (#223).** `deploy/notifier*.service` now run
> `/srv/notifier/live` and `/srv/notifier/dev`, which `scripts/deploy.sh`
> builds; until the cutover in #223 none exists on this host, and the
> installed units are still the checkout-era copies. **Don't `sudo cp` the
> units below by hand before then:** they would find no release, and both
> endpoints would go down. The cutover installs them, after the one-time
> steps its design note names ([docs/plans/2026-12-18-releases-design.md](plans/2026-12-18-releases-design.md)),
> and rewrites this section.

```bash
# The exeuntu image already ships Python 3.12, uv, git — and, as of 2026-08,
# Tailscale itself (inactive). Join the tailnet first: both units bind this
# host's tailnet address and will not start without one.
sudo install -m 600 /dev/null /run/ts.key
sudo tee /run/ts.key >/dev/null <<< 'tskey-auth-...'   # pre-approved + tag:notifier + NOT ephemeral
sudo systemctl enable --now tailscaled
sudo tailscale up --auth-key=file:/run/ts.key --hostname=notifier
sudo shred -u /run/ts.key
tailscale ip -4

# The cohort's git identity (#94). Unset, git falls back to the image default
# `exe.dev user <exedev@notifier.exe.xyz>`, which GitHub attributes to no one.
git config --global user.name gregoryfoster
git config --global user.email gregoryfoster@users.noreply.github.com

sudo apt-get install -y postgresql-16 postgresql-client-16

# Create the production env file
sudo mkdir -p /etc/notifier
sudo tee /etc/notifier/.env > /dev/null <<'EOF'
DATABASE_URL=postgresql+asyncpg://notifier:notifier@localhost:5432/notifier
NOTIFIER_SECRET_KEY=<paste Fernet key here>
EOF
sudo chmod 640 /etc/notifier/.env

# Provision Postgres
sudo -u postgres psql -c "CREATE USER notifier WITH PASSWORD 'notifier';"
sudo -u postgres psql -c "CREATE DATABASE notifier OWNER notifier;"
sudo -u postgres psql -c "CREATE DATABASE notifier_test OWNER notifier;"
sudo -u postgres psql -c "CREATE DATABASE notifier_dev OWNER notifier;"

# Point the dev endpoint at the dev database. This MUST exist before
# notifier-dev is enabled below: the unit runs scripts/dev_server.sh, which
# refuses to start without DEV_DATABASE_URL, and five such refusals trip
# StartLimitBurst and leave the unit failed until `systemctl reset-failed`.
# The repo .env is git-ignored; DEV_DATABASE_URL never belongs in
# /etc/notifier/.env, which is the production file.
cd /home/exedev/notifier
grep -q '^DEV_DATABASE_URL=' .env 2>/dev/null || \
  echo 'DEV_DATABASE_URL=postgresql+asyncpg://notifier:notifier@localhost:5432/notifier_dev' >> .env

# Install dependencies + apply migrations — both databases, since an
# unmigrated notifier_dev also refuses to start (#23)
uv sync
. scripts/load_env.sh
uv run alembic upgrade head
DATABASE_URL="$DEV_DATABASE_URL" uv run alembic upgrade head

# Install systemd units — production on :9000, dev endpoint on :9001.
sudo cp deploy/notifier.service deploy/notifier-dev.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now notifier notifier-dev

# Memory reservation for the production units (#74). This host is 3.8 GiB with
# no swap and shares a kernel with agent sessions; see the section below.
sudo cp deploy/99-notifier-memory.conf /etc/sysctl.d/
sudo sysctl -p /etc/sysctl.d/99-notifier-memory.conf
# Install earlyoom BEFORE copying its config. The other order leaves dpkg
# asking whether to keep a modified conffile, which fails without a terminal
# and aborts the install half-configured (found building co-status,
# CannObserv/status#2).
sudo apt-get install -y earlyoom
sudo cp deploy/earlyoom.default /etc/default/earlyoom
sudo systemctl enable earlyoom && sudo systemctl restart earlyoom

# The PostgreSQL floor, and the grant on every slice above both floors (#85).
# Without the slice grants neither MemoryLow= protects anything. daemon-reload
# applies all three to the running units; nothing restarts.
for f in system.slice.d/10-memory-protection.conf \
         system-postgresql.slice.d/10-memory-protection.conf \
         postgresql@16-main.service.d/10-memory.conf; do
  sudo install -D -m 644 "deploy/$f" "/etc/systemd/system/$f"
done
sudo systemctl daemon-reload

# needrestart lists restarts, never performs them (#91). Takes effect at the
# next apt run; `sudo needrestart -m u -r l -b` prints "Disabling Ubuntu mode"
# once it is read, and restarts nothing.
sudo install -D -m 644 deploy/needrestart.conf.d/notifier.conf \
     /etc/needrestart/conf.d/notifier.conf

# Tailscale's apt origin, scoped to tailscale and its keyring (#113): the
# site's catch-all at 100 so it can never replace an Ubuntu package. Takes
# effect at once; `apt-cache policy tailscale` shows the candidate at 600.
sudo install -D -m 644 deploy/apt-preferences.d/tailscale.pref \
     /etc/apt/preferences.d/tailscale.pref

# Keeps PID 1's lines in the journal across a reload (#145); co-image-base's
# file, byte-identical (CannObserv/provisioner#62).
sudo install -D -m 644 deploy/system.conf.d/zz-cannobserv-log-target.conf \
     /etc/systemd/system.conf.d/zz-cannobserv-log-target.conf
sudo systemctl daemon-reload
```

## Production database opt-in

`deploy/notifier.service` carries `Environment=NOTIFIER_ALLOW_PROD_DB=1`. This
is what lets the live service open the production database past the guard in
`src/core/db_safety.py`. **Keep it in the unit.** `scripts/load_env.sh` loads
`/etc/notifier/.env` — the unit's one secrets file — and the repo `.env` into
the ordinary shells of humans and agents; a flag placed in either would be
inherited by every one of them and would re-open the hole the guard closes
(issue #22). The unit stopped loading the repo `.env` in #154: production
needs none of its names.

## The dev endpoint (:9001)

`deploy/notifier-dev.service` serves `notifier_dev` on port 9001, enabled at
boot alongside the production unit. It exists because consumers need a base
URL that accepts a `development`-marked key: production refuses those at the
auth layer by design, and before #24 the only such endpoint was a foreground
`scripts/dev_server.sh` that stopped whenever its shell went away.

Three properties are load-bearing, each with a drift test in
`tests/deploy/test_dev_systemd_unit.py`:

- **No `NOTIFIER_ALLOW_PROD_DB`.** The production opt-in belongs to
  `notifier.service` alone. On this unit it would let the dev endpoint open
  the production database, undoing the whole point of a development key.
- **`ExecStart` is `scripts/dev_server.sh`, not a uvicorn line.** The script
  unsets the opt-in, swaps in `DEV_DATABASE_URL`, delegates the URL check to
  `src.core.db_safety`, and refuses an unmigrated database (#23). A second
  uvicorn spelling in the unit would be a second code path that can drift out
  from under all four.
- **`NOTIFIER_DEV_RELOAD=0`.** A wedged reloader keeps running after a syntax
  error on `main`, so no `Restart=` policy fires and the endpoint dies
  silently while systemd reports it active.

`StartLimitBurst=10` at `RestartSec=15`, in `[Unit]` (#223,
gregoryfoster/skills#644), bounds the restart loop: an unreachable,
unconfigured, or unmigrated `notifier_dev` makes the script exit non-zero on
purpose, and without the bound that is a retry in the journal forever. 150
seconds of retries is long enough to ride out a slow Postgres at boot — `After=` orders startup but does not wait for the cluster to accept
connections — and short enough that a real misconfiguration gives up somewhere
a human will see it. A unit that trips the limit stays failed:

```bash
sudo systemctl reset-failed notifier-dev && sudo systemctl start notifier-dev
```

`:9001/health` names the build it serves: the dev release's `REVISION`,
read by `src/core/revision.py` (#223). Until the cutover, the installed
checkout-era unit still stamps `/run/notifier/build-id-dev` from git, which
that module reads when there is no `REVISION`.

To run a branch by hand, stop the unit first — it holds the port:

```bash
sudo systemctl stop notifier-dev
./scripts/dev_server.sh          # foreground, --reload on
sudo systemctl start notifier-dev
```

## Environment variables

The per-variable reference. The two-file model, and the trap that
`. scripts/load_env.sh` leaves `DATABASE_URL` pointing at **production**, are
in the policy file instead — nearly every task needs those two facts and almost
none needs this list.

A name `notifier-dev`'s process reads must also be on `scripts/dev_server.sh`'s
env allowlist, or it never arrives (#158).

Currently defined:
- `DATABASE_URL` — PostgreSQL connection string (in `/etc/notifier/.env`)
- `GH_TOKEN` — GitHub personal access token (in `.env`)
- `TEST_DATABASE_URL` — PostgreSQL connection string for the test database `notifier_test` (in `.env`); `tests/conftest.py` pins `DATABASE_URL` to it for the whole session
- `DEV_DATABASE_URL` — PostgreSQL connection string for the dev database `notifier_dev` (in `.env` for a hand-run server; in `/etc/notifier/dev.env`, that one name alone, for `notifier-dev.service` and the deploy's dev migration once #223 cuts over, since a release has no repo `.env`); `scripts/dev_server.sh` requires it
- `NOTIFIER_DEV_RELOAD` — `0` disables uvicorn's reloader in `scripts/dev_server.sh`; set in `deploy/notifier-dev.service` only, defaults to on for a hand-run server
- `DEV_TENANT_API_KEY` — API key for the `dev` tenant in `notifier_dev` (in `.env`); marked `development`. Production answers it **401**, since `notifier` holds no such row — the dev-key 403 is for a `development` key stored in production (#138)
- `NOTIFIER_ALLOW_PROD_DB` — the production opt-in, and the one variable that must never reach an env file. Rule and reasoning: [Production database opt-in](#production-database-opt-in) above
- `BUILD_ID` — (optional, until #223's cleanup) the checkout-era git stamp, which `/health` reports only when the tree has no `REVISION`; blank or unset both fall back to `"dev"`. The checkout-era units stamp `/run/notifier/build-id` and `build-id-dev` from `git rev-parse` at start; the release units (#223) stamp nothing, since a release carries its own `REVISION`
- `NOTIFIER_APP_URL` — (optional) branding URL embedded in delivered notifications. Unset means **no link**, which is the default: six Apprise plugins render it as a clickable link, and Apprise's own fallback is the Apprise GitHub repo. Set it only to an address that actually resolves. **Read once at import**, so a change needs a service restart before it takes effect
- `NOTIFIER_SECRET_KEY` — Fernet key for encrypting Apprise URLs at rest (in `/etc/notifier/.env`); `scripts/dev_server.sh` refuses to start without it, because a server that lacks it still answers `/ready` and fails only at the first dispatch; generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- `NOTIFIER_BIND_HOST` — **tests and diagnosis only.** Overrides the tailnet
  probe in `scripts/tailnet_bind.sh` with a literal bind address. Never put it
  in an env file or a unit, for the same reason as `NOTIFIER_ALLOW_PROD_DB`: it
  would move the bind off the tailnet silently while every health check stayed
  green. CI sets it because CI has no tailnet;
  `tests/deploy/test_systemd_unit.py` asserts neither unit nor either env file
  carries it
- `NOTIFIER_TAILNET_WAIT_SECONDS` — how long `scripts/tailnet_bind.sh` waits for
  tailscaled to assign an address before failing the start (default 60). The
  unit's `StartLimit*` bound is sized around it

Reserved, not set:
- `PROCRASTINATE_DATABASE_URL` — libpq-style DSN for the future async dispatch worker. Set nowhere, read by nothing; procrastinate is uninstalled (#29). **Not covered by the `db_safety` guard** — it crosses no chokepoint, so route it through `assert_safe_database_url` when the worker lands.

## Routine ops

```bash
# After a PR merges (#207): pull the tree both units run, sync its venv,
# restart both. Since #223 the launch scripts exec .venv/bin/uvicorn and never
# `uv run`, so nothing syncs at start: a dependency change needs the sync.
git -C /home/exedev/notifier pull --ff-only
(cd /home/exedev/notifier && uv sync --locked)
sudo systemctl restart notifier notifier-dev

# Apply pending migrations then restart. alembic/env.py reads DATABASE_URL
# directly and is deliberately exempt from the db_safety guard — production is
# the correct target here. The dev database needs the same migration, or
# notifier-dev refuses to start (#23).
. scripts/load_env.sh
uv run alembic upgrade head
DATABASE_URL="$DEV_DATABASE_URL" uv run alembic upgrade head
sudo systemctl restart notifier notifier-dev

# Logs
sudo journalctl -u notifier -f
sudo journalctl -u notifier-dev -f

# Every API key mint, revoke and cascade; each record names its `database`
journalctl -t notifier-keys
```

Until #223's cutover, **don't** install the units in `deploy/` by hand: they
run releases that don't exist yet (see the note under First-time setup).
After it, `scripts/deploy.sh` installs every `notifier*` unit that differs.

A clean restart logs no exit status: uvicorn, exec'd from the venv since
#223, dies of the SIGTERM systemd sent, which systemd counts as success (#143;
before, `uv run` reported it as exit 143, which the units listed as success). **Any `Main process exited` or
`Failed with result` line is real.** Under `Restart=always` an exit systemd did
not ask for (earlyoom, a crash) logs `Scheduled restart job` and bumps
`NRestarts`, until a sixth start inside `StartLimitIntervalSec` is refused and
the unit parks failed.

These are PID 1's lines, journaled only while
`systemd-analyze get-log-target` reads `journal-or-kmsg` (#145). A runtime
`systemctl log-target` blocks the drop-in until boot:
`sudo kill -s RTMIN+26 1`, then `sudo systemctl daemon-reload` until
`get-log-target` reads `journal-or-kmsg`.

### A slow or unanswered request (#200)

Every `/api/v1/` request logs `request received` and `request completed`
(`src.api.timing`). The second is written even when the caller has already
hung up, which is exactly when uvicorn skips its access line. Its fields, the
phases and how to read them: [reference/request-timing.md](reference/request-timing.md).

### OS patching (#113)

Monthly and owner-approved, under the vendored `patching-hosts` skill and this
host's knob, `.skills/patching-hosts`: windows, callers, recovery point and
the Tailscale step in [reference/os-patching.md](reference/os-patching.md).
Its free-space floor is the disk GC's alert line: [reference/disk-gc.md](reference/disk-gc.md).

### The credential audit channel (#67)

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
dispatched. [COMMANDS.md](COMMANDS.md#deleting-a-tenant) has the flags and the
rest of the reasoning.

### Worktrees here must not share this checkout's `.venv`

`.skills/worktree_venv` is committed holding `none`, which stops
`worktree-create.sh` symlinking this checkout's `.venv` into a new worktree.
Provision the worktree's own with `uv sync` — sub-second against a warm cache.

The reason is the line directly above: the units run *this* working tree
through `uv run`, so a shared `.venv` hands a worktree's test run an
environment the live service may be concurrently reinstalling into. Until #83
a sweep timer did that every 60 seconds; a restart still does. Two symptoms,
neither of which looks like its cause: `uv run` restamps
`importlib.metadata.version(...)` to *main's* version mid-run, and an `ExecStartPre=uv sync` prunes dependency groups it was not
asked for — turning modules that `pytest.importorskip` at import time into
**skips that still report green**.

It is committed rather than left untracked because the cost is asymmetric. On
a clone no unit runs from — a laptop, CI — `none` costs one `uv sync` per
worktree. On this VM rebuilt or re-cloned without it, the protection is
silently absent and the failure reports success. The `using-git-worktrees`
skill frames this as a property of one machine rather than of the repo, which
is true; committing it trades a trivial cost on clones that do not need it for
a silent one on the clone that does.

## Health checks

**On this VM, `curl http://127.0.0.1:9000/health` fails — so does
`http://notifier:9000`.** The units bind the tailnet address alone, and
Ubuntu's `/etc/hosts` maps the hostname `notifier` to `127.0.1.1`, so the short
name resolves locally instead of through MagicDNS:

```bash
curl "http://$(tailscale ip -4):9000/health"     # this VM
curl http://notifier:9000/health                 # any other tailnet node
```

Both ports answer, and the payload says which one you reached:

```json
{"status": "ok", "build": "4d949e8", "database": "notifier",     "environment": "production"}
{"status": "ok", "build": "4d949e8", "database": "notifier_dev", "environment": "development"}
```

**`build` is the same on both and always will be** — the two units serve one
working tree, so a matching SHA confirms nothing about which port answered
(#58). Read `environment`. `/health` reports it from the configured URL;
`/ready` reports the database actually connected, via `current_database()`, so
`/health` and `/ready` disagreeing means the running engine and `DATABASE_URL`
have diverged — nothing else surfaces that.

Unauthenticated on purpose: the case this serves is a consumer wiring up
before it has a working key. Neither the names nor the `_dev`/`_test` suffix
rule is a secret — both are published in this repo — and the ports are
tailnet-only regardless.

`https://notifier.exe.xyz:9000/` reaches the exe.dev login gate and stops
there: nothing listens on the interface the proxy forwards to. Deliberate.

## Dead-man's timers moved to co-status (#83)

Notifier ran the cohort's dead-man's timers from 2026-09-09 (#56) until
2026-10-02, with a 60-second sweep timer per database. They moved to
**co-status** (CannObserv/status), which sends its alerts through `/dispatch`
from its own `co-status` tenant. The `monitors` table was dropped in
`54d956e7453c`; the rows it held at the time were archived root-only to
`/var/backups/notifier/monitors-2026-10-02.sql` on this VM.

## The VM split (#43, done)

Notifier ran co-located on the `watcher` VM through v0, reached at
`http://localhost:9000`. #43 moved it here and replaced that hop with the
tailnet. The migration record — including the `pg_dump`/restore, the Fernet-key
verification gate, and the rollback path — is in that issue.

## The memory reservation

3.8 GiB, no swap, shared with agent sessions. Production gets four protections:
a memory floor (`MemoryLow=` on `notifier.service` and PostgreSQL), a lower OOM
score, a raised atomic-allocation reserve, and earlyoom. The floor does nothing
unless every slice above it also grants it (#85). The dev units carry none of
this. The reference covers why each one exists, what is easy to get wrong, and
how to check the *effective* value rather than the configured one:
[reference/memory-reservation.md](reference/memory-reservation.md).

## exe.dev's setup unit (#93, #99)

`exe-setup.service` is **disabled**, and `/exe.dev/setup` stays on disk at
**0600**. Don't shred it, and don't run `systemctl preset`: the platform
re-delivers a missing script at 0755, and the unit's preset is `enabled`. Why,
and how to check it: [reference/exe-setup.md](reference/exe-setup.md).

## SocratiCode indexing (agent tooling)

Cross-project semantic search and context-artifact retrieval rely on two files:

- **`.socraticodecontextartifacts.json`** — committed catalog of non-code knowledge to index alongside source (DB schema migrations, deployment doc, ops runbook, systemd unit). Edit when adding new authoritative reference material.
- **`.socraticode.json`** — committed. Names this project `notifier`, so its collections are addressable by name rather than by a hash of wherever the tree sits, and lists the cohort siblings under `linkedProjects` as **relative** paths, so the same committed file works on every cohort VM (#57).

`SOCRATICODE_LINKED_PROJECTS` no longer carries this. It was the per-VM,
gitignored mechanism before #57; linking is now committed in
`.socraticode.json`, and `.claude/settings.local.json` is left holding the one
thing that genuinely cannot be committed — `QDRANT_API_KEY`. Setting either
`QDRANT_COLLECTION_PREFIX` or `SOCRATICODE_BRANCH_AWARE` anywhere that reaches
the MCP server fragments the cohort's namespace while every health check stays
green; `tests/deploy/test_socraticode_config.py` asserts their absence across
all six such files.

### The sibling directories are link stubs, not clones

Established in #63. `../archiver`, `../broker`, `../replicator` and `../watcher`
**do exist on this host**, each holding only a `.socraticode.json` and a README — no source code.
They are not checkouts and must not be turned into any.

SocratiCode uses a linked project's path for exactly two things:
`effectiveBaseProjectId(path)` to name the collection and `path.basename(path)`
as a display label. The searchable content comes wholly from Qdrant, where each
sibling indexes *itself* from its own VM. So a stub is sufficient to resolve a
sibling's collection, and is safer than a clone: #57 D11 allows one host per
`projectId` (the index lock is host-local, so a shared store gives two hosts
nothing to contend on), and a directory with no source cannot be re-indexed by
anything running here.

Two failure modes, both silent:

- **Do not `git clone` over a stub.** A real checkout carries that repo's own
  `.socraticode.json`, so if it ever changes its `projectId` the stale clone
  resolves to the old collection with nothing reported.
- **Do not delete one.** `loadLinkedProjects` filters on `fs.existsSync` with
  no warning, so a removed directory makes that sibling vanish from cross-repo
  search silently.

Each stub's README carries this reasoning locally. Verify linking with a
cross-repo search (`codebase_search` with `includeLinked: true` — it is the
only tool that reaches them); results are tagged with the project name. The
daily health hook reports configured-vs-resolved, which is what catches a stub
that went missing.
