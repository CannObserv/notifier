---
title: notifier runs releases, not its checkout
date: 2026-12-18
status: draft
---

# notifier on releases

notifier adopts the deploying-releases core (gregoryfoster/skills#372) under CannObserv/notifier#223, in epic #139. The core's contract is deploying-releases' `references/hook-contract.md`. This note records the inventory and each decision where notifier differs from it.

The work ships in four pieces, following the 2026-12-17 brief:

1. **PR 1 (this note's PR):** link the skill, install the core, harness and drift check from the vendored pin `daedb8e3` (core 2, drift 4, harness 1), rewrite the units, and set `.skills/deploy_command`. Nothing is installed on the host, cut over or enabled.
2. **The cutover** (§ Cutover), in the host's own session with the operator.
3. **The drift monitor**, once co-status has one.
4. **The cleanup PR** (§ For #223, step 10).

## Inventory

Read on `origin/main` = `b6fd5dd` and on this host, 2026-12-18, ~16:00Z.

| What | Found | Becomes |
|---|---|---|
| Units and timers | `notifier.service` and `notifier-dev.service`, both `WorkingDirectory=/home/exedev/notifier`, `User=exedev`. Installed copies: production is identical to `deploy/`; dev differs by one comment word ("sources"/"loads", #154). No cron, logrotate, sudoers entry or host timer touches the checkout. No `notifier*` drop-ins. | `/srv/notifier/live` and `/srv/notifier/dev`, plus `notifier-drift.service` and `.timer` (live, installed disabled). The rewrite supersedes the one-word drift. |
| `EnvironmentFile=`s, and the secrets each unit reads | Production: `/etc/notifier/.env` (`DATABASE_URL`, `NOTIFIER_SECRET_KEY`) and `/run/notifier/build-id`. Dev: `/run/notifier/build-id-dev`. `dev_server.sh` loads `/etc/notifier/.env` and the **repo `.env`**, for `DEV_DATABASE_URL`. That file also holds `GH_TOKEN`, every `GH_TOKEN_*`, `ANTHROPIC_API_KEY`, `DEV_TENANT_API_KEY` and `TEST_DATABASE_URL`. The script passes on named variables only (#158). | Production: `/etc/notifier/.env` alone. Dev: `/etc/notifier/dev.env`, which holds `DEV_DATABASE_URL` alone, plus `/etc/notifier/.env` loaded by the script, as today. A release has no repo `.env`. |
| Paths written under `WorkingDirectory` | None by the app: it logs to stdout, and grep finds no file writes. The units write `/run/notifier/build-id{,-dev}`, outside the tree. Bytecode was written beside the sources. | Nothing. `PYTHONDONTWRITEBYTECODE=1`; the build compiles `src` and `alembic`. |
| `ExecStartPre=` lines | `mkdir`/`chown /run/notifier` (runtime), and `git rev-parse --short HEAD` to the build-id file (a git stamp). | Both deleted. The build is `REVISION`, read by `src/core/revision.py`. The release units have no `ExecStartPre=`. |
| `uv` sources by kind | Registry only (PyPI). No git, path or find-links source, and no `.wheelhouse`. | `uv sync --locked` per release, `UV_WRAPPER` empty. |
| Hand-run production steps in the docs | `git pull` then restart both; `uv run alembic upgrade head`, the same against `DEV_DATABASE_URL`; `sudo cp` after a unit edit; the credential scripts `rotate_key.py`, `seed_tenant.py`, `delete_tenant.py` and `copy_channels.py` (production), and `seed_dev_channels.py` (dev), each `uv run python scripts/…` from the checkout with `NOTIFIER_ALLOW_PROD_DB=1` for production. | Pull and restart become `scripts/deploy.sh`. Both migrations become the `migrate` hook. Unit installs become the deploy's. The credential scripts run from the live release (§ Hand-run credential scripts). |
| Checkout guards in `src/` | None: no branch, checkout-path or `.git` check [grep]. The only git read is the units' stamp. | Nothing to delete beyond the stamp. |
| The oldest deployable commit | The merge commit of this PR. Any earlier commit's units run the checkout, so installing them would undo the move. | The rollback floor. The cutover's drill (step 5) needs a second deployable merge after it (§ Cutover). |

## Decisions

The rows answer CannObserv/broker#22's design questions. "As the core" means its answer is adopted unchanged.

| # | Question | Decision |
|---|---|---|
| D1 | Location and ownership | As the core: `/srv/notifier`, releases owned by root. Service user: `exedev` to start (retrofit D2). A dedicated user is a follow-up (§ For new issues). |
| D2 | Atomicity and rollback | As the core: `releases/<sha12>`, a link switched by `rename(2)`; a rollback is a deploy of the older build. **`KEEP=3`**: a release is ~119M [measured: scratch `git archive` + `uv sync --locked --no-dev --compile-bytecode --link-mode copy` of `b6fd5dd`]. On a 20G disk at 64–66% [measured, 6.5G free], three, plus the builds live and dev link and the ones a deploy replaced, comes to typically 4–5 releases and ~0.5–0.6G. The replaced build, which is always the rollback target, is kept on top of `KEEP`. |
| D3 | Git source | As the core: `git fetch` in the checkout; only a commit on `origin/main` deploys to live. `--target dev <branch commit>` can't pass the CI gate here, because `ci.yml` runs `push` on `main` alone. A branch reaches `/srv/notifier/dev` only with `--skip-ci`, which is journaled. Hand-running `dev_server.sh` from a worktree stays the tool for branches. |
| D4 | Who deploys, and how | As the core: `scripts/deploy.sh` from the primary checkout, as `exedev`, with `sudo -n` [measured: passwordless]. `.skills/deploy_command` is `scripts/deploy.sh`, without `setsid`: no unit it restarts runs the agent's session. shipping-work reads it from the primary checkout, so it is live from this PR's pull, before the cutover. Its post-merge pass offers the deploy, which refuses at once while `/srv/notifier` doesn't exist (`deploy.sh:222`), and does nothing. Once cutover step 1 creates it, an accepted offer *is* the cutover: decline it until step 2. |
| D5 | Dependencies and private wheels | `uv sync --locked` per release. No private index. |
| D6 | Env and state | `/etc/notifier/` only. **Ownership:** `root:exedev 0750` for the directory; `root:exedev 0640` for `.env` and `dev.env`; `root:root 0400` for `status-checkin.key` (step 9). It is `exedev:exedev 0750` today. Root-owned, so changing what production reads takes `sudo`, which journals it, as D7 does for releases. Group-readable, because the service user and the deploy user are both `exedev`: the units, the `migrate` hook and an operator's `load_env.sh` all read it. No state is written, so there's no `StateDirectory=`. |
| D7 | Restart semantics | As the core. Restart window: a deploy restarts dev, then live, each draining in `TimeoutStopSec=30`. |
| D8 | Guards, relocated | There is no checkout guard. `post_build_check` refuses a release with more than one Alembic head (`schema_state --head`). The production opt-in stays in `notifier.service` alone. |
| D9 | Build id and drift | `REVISION`, read by `src/core/revision.py`. `/health` and the core's `REVISION_PROBE` both call it (§ Build id). Drift check: installed and rendered in this PR, `monitor` unset (§ GitHub budget). |
| D10 | Failure visibility | No `OnFailure=` handler. A failed deploy is journaled (`journalctl -t notifier-deploy`), and a unit that parks failed is co-status's to see. |
| D11 | Dev services on the host | `notifier-dev.service` on `/srv/notifier/dev`, the core's dev target. A plain deploy moves dev, then live. Named exception: a branch served by hand from a worktree (D3). |
| D12 | Tests | The core's `test_deploy_contract.py` and `test_deploy_units.py`, copied in. The contract test also holds `CI_JOBS` to `ci.yml`'s jobs and `ENABLE_NEW` to `monitor`. `test_deploy_drift.py` comes from the drift install. `test_deploy_hooks.py` runs every hook through the core on the installed harness, including a tested-tree merge commit; CI's `test` job sets `GNUBIN_REQUIRED=1`. The unit, `serve.sh` and `dev_server.sh` tests are rewritten red-first. |
| D13 | Packaging | The core is installed; the hooks are in `scripts/deploy_hooks.sh`. |
| D14 | Rollout | This repo, under #223, in the four pieces above. |

## Hooks

`scripts/deploy_hooks.sh`, beyond the defaults:

- **`CI_JOBS=(merge-check test migrations)`**: every job `ci.yml` runs on a push to `main`. A merge commit whose tree a passing PR run tested skips `test` and `migrations`; the core reads that from `merge-check` alone (#163, #228). The harness plays it, and a tree that doesn't match is refused.
- **`IMPORT_MODULES=(src.api.main)`**: imports with no environment at all [measured]. **`REVISION_PROBE`** calls `src.core.revision.build_id()`, so the deploy verifies the reading `/health` reports.
- **`SOURCE_DIRS=(src alembic)`**: the `migrate` hook runs a read-only release's migrations.
- **`HOST_CONFIGS`**: the eight non-unit files under `deploy/` (sysctl, earlyoom, the three memory drop-ins, needrestart, the Tailscale apt pin and PID 1's log target). All eight are byte-identical to their installed copies and `root:root 0644` [measured], so the drift sandbox can read them. `pyproject.toml`'s `host_configs` is the same list, and `test_deploy_drift.py` holds the two equal.
- **`post_build_check`**: `python -I -m src.core.schema_state --head` exits 0 for exactly one head.
- **`migrate <target>`**: runs as `exedev`, from the release being deployed. No `migrate@` oneshot: observo needed one because its deploy user can't read the DSN, and here the deploy user is the service user. The steps:
  1. Read the target's file with `pre-ship.sh`'s `load_env()`, the one parser `load_env.sh` also lifts. Live reads `DATABASE_URL` from `/etc/notifier/.env`; dev reads `DEV_DATABASE_URL` from `/etc/notifier/dev.env`. **The value is the file's alone.** The harness found the first draft taking a `DATABASE_URL` the deploy user's shell had exported, and `. scripts/load_env.sh` leaves production's URL in every shell.
  2. Run `python -m src.core.schema_state` in a scrubbed subshell. The environment carries only `PATH`, `HOME`, `LANG`, `LC_ALL`, `TZ`, the URL, `PYTHONDONTWRITEBYTECODE`, and on live alone `NOTIFIER_ALLOW_PROD_DB=1`. So a dev migration can never open production: `db_safety` refuses it. The DSN is never in argv.
  3. Exit 3 runs `python -m alembic upgrade head`. Exit 0 (current, or ahead: a rollback) skips. Anything else refuses, with nothing switched.

  **Migrating `notifier_dev` is new behaviour:** today `dev_server.sh` only checks `alembic current` and refuses an unmigrated database (#23). Its two `alembic upgrade head` lines are text in refusal messages.
- **`verify <unit> <want>`**: `notifier.service` (:9000) and `notifier-dev.service` (:9001) at the address `scripts/tailnet_bind.sh` resolves. The unit fails unless both hold:
  - `/health` holds `.build == $want and .environment == "<production|development>"`;
  - `/ready` holds `.db == true` with the same environment.

  So a dev endpoint answering as production, the failure #22 began with, switches back, and so does a release that can't reach its database. `notifier-drift.service` and anything else return 2: the drift check's exit is GitHub's state, not the build's.
- **`ENABLE_NEW=()`** until co-status's monitor exists (step 9). `KEEP=3` (D2).

## The questions the brief left open

- **The dev unit's `DEV_DATABASE_URL`:** comes from `/etc/notifier/dev.env`, which holds that one name. The unit reads it with `EnvironmentFile=`, required, so a missing file fails the start and names the file. `dev_server.sh` still loads `/etc/notifier/.env` itself and swaps the URL in, so the unit and a hand-run server share one loader and one swap. Production never sees the dev DSN. The repo `.env` keeps its copy for agent shells and hand-run servers until step 10.
- **The migrate hooks:** see § Hooks.
- **Hand-run credential scripts:** after the cutover they run from the live release, so the code that writes production credentials is the code production runs:

  ```bash
  cd -P /srv/notifier/live && . scripts/load_env.sh
  NOTIFIER_ALLOW_PROD_DB=1 .venv/bin/python scripts/rotate_key.py --tenant-id <id> --list
  ```

  `cd -P` keeps a long session on one release if a deploy switches the link. The release's `load_env.sh` reads `/etc/notifier/.env` and finds no repo `.env`. `seed_dev_channels.py` is the same, against `DEV_DATABASE_URL`. They journal under `notifier-keys` as before. A checkout run stays possible, and runs whatever the checkout holds, so the docs move to the release form at step 10.
- **Start limits:** 10 starts in `[Unit]` (gregoryfoster/skills#644) on both units, but over **900 s, not 300 s**. Each start can wait out `tailnet_bind.sh`'s 60 s before failing, so ten slow failures take 10 × (60 + 5) = 650 s on production and 10 × (60 + 15) = 750 s on dev. A 300 s window counts four or five of them, never ten, so a configuration that fails slowly would retry forever, which is the failure #644 exists to end. A fast loop parks after 50 s (production) or 150 s (dev, still ≥ 60 s for a slow Postgres at boot). `SuccessExitStatus=143` goes: it was uv's report of a SIGTERM'd uvicorn, and uvicorn exec'd from the venv dies of the signal itself [measured, uvicorn 0.56: returncode −15], which systemd counts clean when it sent it.
- **Build sha12:** `/health`'s `build` goes from 7 characters (`git rev-parse --short`) to the release's 12. The OpenAPI schema and the SDK are unchanged in PR 1 [measured: `regen.sh` leaves `generated/` clean]. Until the cutover, the installed units still stamp `BUILD_ID` from git, and `revision.py` reads it when there's no `REVISION`, so `/health` doesn't fall to `dev` in between. Consumers assert `environment`, never `build` (#58). The coordinator's weekday review compares `build` with `main`'s tip: compare it as a 12-character prefix.
- **`/etc/notifier` ownership:** D6.
- **`test-ci-workflow.py`:** **depart**, as `ci.yml`'s header has recorded since #228. Run against this tree as a probe, it refuses exactly two things [measured]:
  - `UV_LOCKED: "1"` is missing on `test` and `migrations`. Each job runs `uv sync --locked` instead, which is the same lock check, and `tests/ci/test_workflows.py` asserts it.
  - `statuses: read` and `actions: read` sit at the workflow's level, not on `merge-check`.

  Its one deploy-relevant rule, job names equal to `CI_JOBS`, passes, and is ported into `test_deploy_contract.py`, which runs in CI.
- **The anonymous GitHub budget:** see § GitHub budget.

## GitHub budget

`CI_AUTH=anonymous` and the drift check's `auth = "anonymous"` both draw on GitHub's 60 unauthenticated requests an hour for this host's egress address (drift.md § GitHub's budget). That leaves no `GH_TOKEN` on the deploy path, and `notifier` is public.

**Measured** 2026-12-18, 15:48–16:51Z: `GET /rate_limit` with no token, every 150 s (26 samples). That call isn't counted against the limit itself.

| Window (UTC) | Used at first sample | Peak used | Ours |
|---|---|---|---|
| 15:24:20–16:24:20 (full) | 9 at 15:48 | **11** | none |
| 16:24:30–17:24:30 (to 16:51) | 2 | 3 | none |

Nothing in this session called GitHub anonymously: `gh` ran with a token, and the hook tests stub `curl`. So the 9–11 are another tenant of the address: this host's tooling, or a VM sharing its egress. drift.md lists that as unmeasured, and one hour can't settle it.

**The sum:** the drift check costs 1–2 an hour in steady state, 10 at most. A deploy's CI gate costs 2–22. The worst hour, a deploy beside a walking drift run, is about 32 of ours. With the 11 seen, that's 43 of 60.

**Decision: anonymous holds.** The cost of being wrong is bounded:
- A refused gate read refuses the deploy, and nothing switches.
- A refused drift read is silence, which co-status's grace reads as `missing` after 5,400 s.

The trigger to move to a read-only token (`CI_AUTH=gh` and drift's `auth = "token"`): a deploy refused for the rate limit, or a `missing` traced to a 403. Re-measure over a working day if either happens.

## Cutover

From retrofit.md §5, in the host's own session, with the operator's approval at each step. The commands, to be posted on #223 before any runs.

0. **Preconditions.**
   - This PR is merged and pulled into the primary checkout on `main`.
   - At least one more deployable merge has landed after it, for the drill (step 5). If not, the drill waits for the next merge.
   - No SocratiCode index is running: a release `uv sync` runs beside both units on 3.8 GiB with no swap.
   - `df -h /` is under 72%. Restarting the VS Code server on a current client frees ~2.5G first (the brief).
1. **One-time steps and credential paths:**

   ```bash
   sudo install -d -o root -g root -m 755 /srv/notifier
   sudo chown root:exedev /etc/notifier /etc/notifier/.env
   sudo chmod 750 /etc/notifier && sudo chmod 640 /etc/notifier/.env
   # The dev DSN, from the repo .env, never echoed:
   grep '^DEV_DATABASE_URL=' /home/exedev/notifier/.env | sudo tee /etc/notifier/dev.env >/dev/null
   sudo chown root:exedev /etc/notifier/dev.env && sudo chmod 640 /etc/notifier/dev.env
   test -r /etc/notifier/.env && test -r /etc/notifier/dev.env && grep -c '^DEV_DATABASE_URL=' /etc/notifier/dev.env
   ```

   No unit reads any other path under `/home/exedev/notifier`.
2. **`scripts/deploy.sh --no-restart`:** builds the release, runs `migrate` on dev then live (expected: "current or ahead; nothing to do"), switches both links, installs the four units, and restarts nothing.
3. **`scripts/deploy.sh --verify <sha12>`:** restarts `notifier-dev`, then `notifier`, and verifies each through `/health` and `/ready`. Then `journalctl -t notifier-deploy -n 30`.
4. **Branch-switch invariance:**

   ```bash
   git -C /home/exedev/notifier switch --detach HEAD~1
   sudo systemctl restart notifier-dev
   curl -s "http://$(tailscale ip -4):9001/health" | jq -r .build   # still <sha12>
   git -C /home/exedev/notifier switch main
   ```

5. **Rollback drill:** `scripts/deploy.sh <previous sha12>`, verified; then `scripts/deploy.sh <sha12>` again. The previous build must be at or after this PR's merge commit.
6. Record steps 3–5's outputs on #223.

## For #223

**Step 8 (the cutover):** § Cutover. Until then, each merge is still deployed by hand: `git pull --ff-only`, `uv sync --locked` (no unit syncs at start any more), then restart both (AGENTS.md § Server Lifecycle). With the knob set, shipping-work no longer lists the restart. On the day:
- Check `sudo -n true` again.
- Check the disk.
- Confirm that `notifier-drift.timer` is installed and **not** enabled afterwards (`systemctl is-enabled`).

**Step 9 (the drift monitor):**
1. co-status's monitor: a check-in every 3,600 s, grace 5,400 s (drift.md § Install).
2. Its key at `/etc/notifier/status-checkin.key`, `root:root 0400`.
3. The tailnet rule to `status:9000`. It was already met on 2026-12-17 (brief).
4. Set `monitor` in `pyproject.toml` and `ENABLE_NEW=("notifier-drift.timer")` in **one commit**: `test_deploy_contract.py` fails either one alone.
5. Prove the channel with drift.md's `--test-alert`.

**Step 10 (the cleanup PR):**
- Delete `.skills/worktree_venv`.
- Drop the `BUILD_ID` fallback from `src/core/revision.py` and from `dev_server.sh`'s allowlist.
- Reword the `HealthResponse` and `/health` docstrings ("both units serve one working tree"). That regenerates the SDK, so it needs a CHANGELOG entry per `docs/RELEASING.md`.
- In AGENTS.md:
  - Infrastructure: "pulled into the primary checkout, it is the deployed code";
  - Server Lifecycle: the pull+sync+restart row, the hand-run alembic row and the `sudo cp` row become `scripts/deploy.sh`;
  - point "Testing a worktree" at `dev_server.sh`'s need for a synced `.venv`.
- Rewrite DEPLOYMENT.md's first-time setup from deploying-releases' `assets/DEPLOYMENT.md.tmpl`, and drop the interim notes.
- Teach `scripts/load_env.sh` to read `/etc/notifier/dev.env`, and drop `DEV_DATABASE_URL` from the repo `.env`.
- Move the credential-script recipes in `docs/COMMANDS.md` to the live-release form.
- Retire memory and doc lines that say the checkout is production.
- `test_deploy_units.py`'s installed-unit check already compares with the live release, never the working tree (retrofit §6).

## For new issues

These are named here, not filed; the operator decides.
- **A dedicated service user (D1),** with it:
  - a `notifier-migrate@` oneshot (`assets/units/migrate@.tmpl`), since that user's DSN would no longer be the deploy user's;
  - the template's sandbox (`ProtectSystem=strict`, `ProtectHome=yes`, …), held back here because `User=exedev` makes it mostly theatre and a cutover is the wrong moment to find what it breaks.
- **`alembic/env.py` asserts no database safety** (CannObserv/status#15). The `migrate` hook asserts first, through `schema_state`, but a hand-run `alembic upgrade head` doesn't.
- **A branch on `/srv/notifier/dev` (D3)** needs a push run for branch commits, or `--skip-ci` each time. Name it if hand-running stops being enough.
- **Upstream candidates (gregoryfoster/skills, with consent):**
  - the harness's health fake answers one field, so `test_deploy_hooks.py` wraps `curl` to check `environment` and `/ready`;
  - fresh mode's `test_deploy_units.py` has no notion of a dev env file.

  Neither blocks.

## Skipped verification

- **No deploy has run on this host.** `/srv/notifier` doesn't exist. Every hook ran only through the harness's stubs for systemd, sudo, uv, curl and GitHub.
- **No unit was loaded by the host's systemd.** `systemd-analyze verify` passed on all four files [measured], but nothing ran them.
- **shellcheck didn't run:** it isn't installed here, and the core's floor is 0.11. `bash -n` passed on `deploy_hooks.sh`, `serve.sh` and `dev_server.sh`.
- **The real CI gate hasn't read a real run here.** On #228's push run 50228280395, the coordinator read `verify-ci.sh` green with tested-tree evidence. The core's own `ci_gate` jq over those jobs is stated by #228's implementer, not run by this PR. The harness plays the same shapes from stubs. CI's harness run (`GNUBIN_REQUIRED=1`) is first seen on this PR's push.
- **The real release venv ran `serve.sh`'s uvicorn only in a scratch tree:** the SIGTERM measurement and the import probe. It never served `/health` from `/srv`.
- **The GitHub budget is one full hour and part of a second** (§ GitHub budget). The other tenant of the address is unattributed, and the core's real anonymous call count for a deploy was never measured, only quoted from hook-contract.md and drift.md.
