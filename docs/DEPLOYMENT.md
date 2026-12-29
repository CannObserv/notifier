# Deployment

Own VM since #43: `notifier.exe.xyz` (exe.dev, `pdx`) runs this service and its
PostgreSQL 16 cluster and nothing else. Consumers reach it over the
`cannobserv.org.github` tailnet — see
[reference/tailscale.md](reference/tailscale.md).

Both units run a **release**: `/srv/notifier/live` and `/srv/notifier/dev` are
links into `releases/<sha12>`, a root-owned, read-only build of one commit on
`origin/main` with its own `.venv` (#223). Nothing done in a checkout reaches a
unit until `scripts/deploy.sh` puts it there. That script is the
deploying-releases core (gregoryfoster/skills#372), never edited here; this
repo's half is `scripts/deploy_hooks.sh`.

## First-time setup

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

# Settings and secrets: root's to write, the exedev group's to read. Both
# units and the deploy run as exedev until #232.
sudo install -d -o root -g exedev -m 750 /etc/notifier
sudo install -o root -g exedev -m 640 /dev/null /etc/notifier/.env
sudo tee /etc/notifier/.env > /dev/null <<'EOF'
DATABASE_URL=postgresql+asyncpg://notifier:notifier@localhost:5432/notifier
NOTIFIER_SECRET_KEY=<paste Fernet key here>
EOF
# The dev DSN, that one name alone. The first deploy migrates notifier_dev
# with it, and refuses without it.
sudo install -o root -g exedev -m 640 /dev/null /etc/notifier/dev.env
sudo tee /etc/notifier/dev.env > /dev/null <<'EOF'
DEV_DATABASE_URL=postgresql+asyncpg://notifier:notifier@localhost:5432/notifier_dev
EOF
# The drift check's co-status key: root's alone, read through LoadCredential=.
sudo install -o root -g root -m 400 /etc/cannobserv/disk-gc/checkin.key /etc/notifier/status-checkin.key

# Provision Postgres
sudo -u postgres psql -c "CREATE USER notifier WITH PASSWORD 'notifier';"
sudo -u postgres psql -c "CREATE DATABASE notifier OWNER notifier;"
sudo -u postgres psql -c "CREATE DATABASE notifier_test OWNER notifier;"
sudo -u postgres psql -c "CREATE DATABASE notifier_dev OWNER notifier;"

cd /home/exedev/notifier   # a clone of this repo, on a clean, current main

# Host configs: installed by hand, here and whenever one changes. A deploy and
# the hourly drift check only compare them.
# Memory reservation (#74): 3.8 GiB, no swap, a kernel shared with agent
# sessions; see the section below.
sudo cp deploy/99-notifier-memory.conf /etc/sysctl.d/
sudo sysctl -p /etc/sysctl.d/99-notifier-memory.conf
# Install earlyoom BEFORE copying its config. The other order leaves dpkg
# asking whether to keep a modified conffile, which fails without a terminal
# and aborts the install half-configured (CannObserv/status#2).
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

# Keeps PID 1's lines in the journal across a reload (#145); co-image-base's
# file, byte-identical (CannObserv/provisioner#62).
sudo install -D -m 644 deploy/system.conf.d/zz-cannobserv-log-target.conf \
     /etc/systemd/system.conf.d/zz-cannobserv-log-target.conf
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

# The release root, root's alone, and the first deploy. It builds the release,
# migrates both databases, switches both links and installs the units; it
# starts nothing, since no unit is enabled yet. The deploy needs `sudo -n`.
sudo install -d -o root -g root -m 755 /srv/notifier
scripts/deploy.sh --no-restart
sudo systemctl enable --now notifier notifier-dev
scripts/deploy.sh --verify <sha12>   # the build it named: restarts and proves both
# --no-restart skips the hooks' ENABLE_NEW, so the timer is enabled by hand.
sudo systemctl enable --now notifier-drift.timer
# The backup's timer too, after RECOVERY.md's own setup.
```

## Production database opt-in

`deploy/notifier.service` carries `Environment=NOTIFIER_ALLOW_PROD_DB=1`. This
is what lets the live service open the production database past the guard in
`src/core/db_safety.py`. **Set it per process, never in an env file:** the
unit, the `migrate` hook's live run (#223), or a one-command prefix on a
deliberate hand-run production operation (#233). `scripts/load_env.sh` loads
`/etc/notifier/.env` — the unit's one secrets file — `/etc/notifier/dev.env`
and the repo `.env` into the ordinary shells of humans and agents; a flag
placed in any of them would be inherited by every one of those shells and
would re-open the hole the guard closes (issue #22). The unit stopped loading the repo `.env` in #154: production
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
read by `src/core/revision.py`, or `dev` for a server run by hand.

To run a branch by hand, stop the unit first — it holds the port. The server
runs its own tree's `.venv`, so a new worktree needs `uv sync`:

```bash
uv sync
sudo systemctl stop notifier-dev
./scripts/dev_server.sh          # foreground, --reload on
sudo systemctl start notifier-dev
```

## Environment variables

The per-variable reference. The three-file model, and the trap that
`. scripts/load_env.sh` leaves `DATABASE_URL` pointing at **production**, are
in the policy file instead — nearly every task needs those two facts and almost
none needs this list.

A name `notifier-dev`'s process reads must also be on `scripts/dev_server.sh`'s
env allowlist, or it never arrives (#158).

Currently defined:
- `DATABASE_URL` — PostgreSQL connection string (in `/etc/notifier/.env`)
- `GH_TOKEN` — GitHub personal access token (in `.env`)
- `TEST_DATABASE_URL` — PostgreSQL connection string for the test database `notifier_test` (in `.env`); `tests/conftest.py` pins `DATABASE_URL` to it for the whole session
- `DEV_DATABASE_URL` — PostgreSQL connection string for the dev database `notifier_dev` (in `/etc/notifier/dev.env`, that one name alone, since a release has no repo `.env`): read by `notifier-dev.service`, the deploy's dev migration and `scripts/load_env.sh`; `scripts/dev_server.sh` requires it
- `NOTIFIER_DEV_RELOAD` — `0` disables uvicorn's reloader in `scripts/dev_server.sh`; set in `deploy/notifier-dev.service` only, defaults to on for a hand-run server
- `DEV_TENANT_API_KEY` — API key for the `dev` tenant in `notifier_dev` (in `.env`); marked `development`. Production answers it **401**, since `notifier` holds no such row — the dev-key 403 is for a `development` key stored in production (#138)
- `NOTIFIER_ALLOW_PROD_DB` — the production opt-in, and the one variable that must never reach an env file. Rule and reasoning: [Production database opt-in](#production-database-opt-in) above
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
# After a PR merges (#207), in the primary checkout: build the release, migrate,
# switch, install changed units, restart and verify; dev first, then live. The
# pull updates the deploy script itself.
git pull --ff-only
scripts/deploy.sh               # origin/main, once its CI passed
scripts/deploy.sh <sha12>       # an older build: a rollback
scripts/deploy.sh --verify <sha12>   # restart and prove a build already live
scripts/deploy.sh --skip-ci     # GitHub can't answer: an emergency, journaled
journalctl -t notifier-deploy -n 20

# Migrations: scripts/deploy.sh applies them, its migrate hook upgrading dev
# then live from the release, the opt-in on live alone. alembic/env.py refuses
# a production name by hand (#233). Emergency only — a hand-run production
# command, from the live release so it runs production's code; the URL loads
# from /etc/notifier/.env and never reaches argv:
cd -P /srv/notifier/live && . scripts/load_env.sh
NOTIFIER_ALLOW_PROD_DB=1 .venv/bin/python -I -m alembic current

# Logs
sudo journalctl -u notifier -f
sudo journalctl -u notifier-dev -f

# Every API key mint, revoke and cascade; each record names its `database`
journalctl -t notifier-keys
```

A deploy exits 0 when verified, 1 when it refused or switched back to a build
that answers, and 4 when a target is left on one that doesn't: the message
says what to run. **Give it no short timeout:** cut off before its restart, it
leaves the old process running and the target marked,
`/srv/notifier/{live,dev}.unproved` (#267). An exit 4 or `--no-restart` can
too. The next plain deploy then restarts and verifies that target, even on a
build already live. `--verify <sha12>` clears a mark; never remove it by hand.

A deploy installs every `notifier*` unit that differs, so never
`sudo cp` one. It only names a host config that differs, and a unit the
release no longer has: both are yours to change.

**Don't put a branch on `notifier-dev` with `--target dev`.** It migrates
`notifier_dev` to the branch's revision. A release from `main` without that
migration can't read the revision, so the dev unit won't start on one. Serve a
branch by hand instead ([above](#the-dev-endpoint-9001)).

A clean restart logs no exit status: uvicorn dies of the SIGTERM systemd
sent, which systemd counts as success (#143). **Any `Main process exited` or
`Failed with result` line is real.** Under `Restart=always` an exit systemd did
not ask for (earlyoom, a crash) logs `Scheduled restart job` and bumps
`NRestarts`, until an eleventh start inside `StartLimitIntervalSec` is refused and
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

### The drift check (#223)

Hourly, `notifier-drift.timer` runs the live release's `scripts/deploy_drift.py`
and checks in to co-status as `co-notifier-drift` (CannObserv/status#217). It
alerts when merged code has waited over 8 h undeployed, when a unit or host
config differs from the live release, or (`unproved`, #267) while
`live.unproved` stands. `missing` means the check isn't reporting, not that
notifier is down.

A new directory or script goes in `pyproject.toml`'s `runtime_paths` or its
`not_run` (#259). **Don't deploy as the timer is due:** live is marked for the
10 s or so it takes to verify, and a check then sends a false `unproved`.

```bash
sudo journalctl -u notifier-drift -n 5      # "kind": the verdict; "checkin": 202
sudo systemctl start notifier-drift.service # check now; an ok clears an alert

# Prove the channels: one alert, cleared by the line above
sudo systemd-run --wait --pipe -p DynamicUser=yes -p WorkingDirectory=/srv/notifier/live \
  -p LoadCredential=status-checkin-key:/etc/notifier/status-checkin.key \
  /srv/notifier/live/.venv/bin/python scripts/deploy_drift.py --test-alert
```

**The key**, `/etc/notifier/status-checkin.key` (`root:root 0400`), is a copy
of the disk sensor's `/etc/cannobserv/disk-gc/checkin.key`, the `co-notifier`
tenant's one key. The patch-due check has a third, `/etc/patching-hosts/status-checkin.key`
([os-patching.md](reference/os-patching.md#the-patch-due-check-262)). Rotating it means replacing all three.

**To keep a lag on purpose, stop the timer and pause the monitor.** Either
alone still pages: a stopped timer goes `missing` after 2.5 h, and a paused
monitor still reports an `alert`.

```bash
monitor() { # <true|false>: the key goes in on stdin, never argv
  sudo sh -c 'printf "X-API-Key: "; cat /etc/notifier/status-checkin.key' |
    curl -fsS -X PATCH -H @- -H 'Content-Type: application/json' -d "{\"enabled\": $1}" \
      http://status:9000/api/v1/monitors/01MAGP1KC5HK7T0KP0BGZFAX2B
}
sudo systemctl disable --now notifier-drift.timer && monitor false
# Back on: a check-in first. Enabled before one, the monitor pages `missing`.
sudo systemctl enable --now notifier-drift.timer
sudo systemctl start notifier-drift.service && monitor true
```

### Backup and restore (#245)

Nightly to GCS, by `notifier-backup.timer`. Setup, the restore, and where the
Fernet key is held: [RECOVERY.md](RECOVERY.md).

### OS patching (#113)

Weekly and owner-approved, under the vendored `patching-hosts` skill and this
host's knob, `.skills/patching-hosts`: windows, callers, recovery point and
the Tailscale step in [reference/os-patching.md](reference/os-patching.md). A
missed week alerts through [the patch-due check](reference/os-patching.md#the-patch-due-check-262).
Its free-space floor is the disk GC's alert line: [reference/disk-gc.md](reference/disk-gc.md).

### The credential audit channel (#67)

Moved to [reference/credential-audit.md](reference/credential-audit.md).

### Worktrees here must not share the primary checkout's `.venv`

`.skills/worktree_venv` is committed holding `none`, which stops
`worktree-create.sh` symlinking the primary checkout's `.venv` into a new
worktree. Provision the worktree's own with `uv sync` — sub-second against a
warm cache.

No unit uses that `.venv` since #223, but sharing it still breaks, both ways,
because `uv sync` installs this project editable, as a path to one tree:

- **A worktree tests the wrong code.** `.venv/bin/python -I` imports `src` from
  the primary checkout. The `migrate` hook and `tests/test_alembic_env.py` run
  python that way, so they'd report on `main`'s code, not the branch's.
- **The primary runs the worktree's.** A `uv sync` in the worktree repoints the
  shared venv at it (CannObserv/status#146).

Neither one errors, so keep the knob, and keep it committed: a re-clone
without it would lose the protection silently.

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
{"status": "ok", "build": "e428fcea3e58", "database": "notifier",     "environment": "production"}
{"status": "ok", "build": "e428fcea3e58", "database": "notifier_dev", "environment": "development"}
```

**`build` doesn't say which port answered** (#58). Each unit runs its own
release: a plain deploy moves both to the same one, and `--target` moves one
alone. Read `environment`. `/health` reports it from the configured URL;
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

Notifier ran on the `watcher` VM through v0; #43 moved it here. The
migration record — including the `pg_dump`/restore, the Fernet-key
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
