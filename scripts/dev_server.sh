#!/usr/bin/env bash
# Guarded dev-server launch. Use this instead of hand-running uvicorn.
#
# The old recipe sourced /etc/notifier/.env — which sets DATABASE_URL to
# production — and then ran uvicorn on 9001, so the "dev" server shared one
# database with the live service on 9000 (issue #22, root incident
# CannObserv/archiver#98).
#
# This script loads secrets the same way, then overrides DATABASE_URL with
# DEV_DATABASE_URL and hands the result to src.core.db_safety for the
# production check. The parsing lives in python only — bash never
# reimplements it, so the two cannot diverge.
set -euo pipefail

# The tree this script sits in, by its physical path (#223): from the unit, a
# release under /srv/notifier/dev; by hand, a checkout or worktree. Every
# tool below is that tree's own venv, never `uv run`, and never through the
# dev link, which a deploy may switch under a running process
# (gregoryfoster/skills#649).
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$ROOT/.venv/bin"
cd "$ROOT"

if [[ "${NOTIFIER_DEV_SERVER_SKIP_ENV_FILES:-}" != "1" ]]; then
  # Resolved from this script's own location, not the cwd — so it does not
  # silently depend on the cd above.
  # shellcheck disable=SC1091
  . "$(dirname "${BASH_SOURCE[0]}")/load_env.sh"
fi

# Never inherit the production opt-in: nothing this script runs may open production.
unset NOTIFIER_ALLOW_PROD_DB

if [[ -z "${DEV_DATABASE_URL:-}" ]]; then
  cat >&2 <<'MSG'
dev_server: DEV_DATABASE_URL is not set.

The dev server must not share the production database. Create a dev database
and point DEV_DATABASE_URL at it in /etc/notifier/dev.env, which
notifier-dev.service and scripts/load_env.sh both read:

  createdb notifier_dev
  sudo install -m 640 -o root -g exedev /dev/null /etc/notifier/dev.env
  echo 'DEV_DATABASE_URL=postgresql+asyncpg://USER@localhost/notifier_dev' |
    sudo tee /etc/notifier/dev.env >/dev/null
  DATABASE_URL="$DEV_DATABASE_URL" uv run alembic upgrade head

The name must end in _test or _dev; see src/core/db_safety.py.
MSG
  exit 1
fi

# load_env.sh skips an unreadable /etc/notifier/.env silently — its parser
# returns early on `[ -r … ] || return 0`. Without this check the server
# starts, answers /ready with db:true (the database URL comes from
# dev.env), and then fails on the first channel decrypt: a health check
# reporting green while the one thing the service exists to do is broken.
if [[ -z "${NOTIFIER_SECRET_KEY:-}" ]]; then
  cat >&2 <<'MSG'
dev_server: NOTIFIER_SECRET_KEY is not set.

Apprise URLs are encrypted at rest; without the key every dispatch fails at
decrypt time while the server still reports healthy. The key lives in
/etc/notifier/.env — check that file exists and is readable by this user:

  ls -l /etc/notifier/.env

MSG
  exit 1
fi

export DATABASE_URL="$DEV_DATABASE_URL"

# Every venv call below gets a named environment, never this shell's (#158).
# The loader exports every name in its env files — the GH_TOKEN* set,
# ANTHROPIC_API_KEY, EXE_API_TOKEN, DEV_TENANT_API_KEY — and a by-hand run
# inherits whatever its shell already sourced. An allowlist covers both
# sources; a denylist would leak the next token added to the repo .env.
#
# The script's own knobs (DEV_DATABASE_URL, NOTIFIER_DEV_RELOAD,
# NOTIFIER_BIND_HOST, ...) are read above and below, never by the child, so
# they stay here. What the child reads: DATABASE_URL (engine, alembic),
# NOTIFIER_SECRET_KEY (crypto), NOTIFIER_APP_URL (dispatcher),
# NOTIFIER_AUDIT_SOCKET (main.py's audit logging). The rest is the
# interpreter's. No uv runs since #223, so no UV_* name is passed. A host that
# needs one more (a proxy, a CA bundle) adds it to this list.
clean_env=(PYTHONDONTWRITEBYTECODE=1)
for name in PATH HOME USER LOGNAME LANG LC_ALL LC_CTYPE TZ \
  XDG_CACHE_HOME XDG_CONFIG_HOME XDG_DATA_HOME \
  DATABASE_URL NOTIFIER_SECRET_KEY NOTIFIER_APP_URL NOTIFIER_AUDIT_SOCKET; do
  if [[ -n "${!name+set}" ]]; then
    clean_env+=("$name=${!name}")
  fi
done
# One spelling for all three calls, the exec included, which a function cannot be.
# PYTHONDONTWRITEBYTECODE: a release is read-only, and compiled at build.
venv_clean=(env -i "${clean_env[@]}")

"${venv_clean[@]}" "$VENV/python" -m src.core.db_safety

# An unmigrated dev database starts cleanly and then 500s on every
# authenticated request with "relation ... does not exist" (issue #23), so
# check migration state here where the message can say what to do about it.
# `alembic current` prints the revision on stdout: non-zero means the database
# is unreachable, empty stdout means reachable but never migrated.
if ! revision="$("${venv_clean[@]}" "$VENV/alembic" current 2>/dev/null)"; then
  echo "dev_server: cannot read migration state — is the dev database reachable?" >&2
  exit 1
fi
if [[ -z "${revision//[[:space:]]/}" ]]; then
  cat >&2 <<'MSG'
dev_server: the dev database has no migrations applied.

  DATABASE_URL="$DEV_DATABASE_URL" uv run alembic upgrade head
MSG
  exit 1
fi

# --reload is right for a hand-run server and wrong for a service. Under
# systemd an edit mid-request drops a consumer's connection, and a syntax
# error on main leaves the reloader wedged and *running* — so
# no Restart= policy ever fires and the endpoint is silently dead.
# deploy/notifier-dev.service sets NOTIFIER_DEV_RELOAD=0 (issue #24).
reload_args=()
if [[ "${NOTIFIER_DEV_RELOAD:-1}" == "1" ]]; then
  reload_args=(--reload)
fi

# Same tailnet-only bind as production (#43 D3): the dev endpoint carries real
# consumer traffic from watcher's non-production processes, so it has no more
# business on 0.0.0.0 than :9000 does.
HOST="$("$ROOT/scripts/tailnet_bind.sh")"

exec "${venv_clean[@]}" "$VENV/uvicorn" src.api.main:app \
  --host "$HOST" \
  --port 9001 \
  "${reload_args[@]}" \
  --log-config src/core/log_config.json
