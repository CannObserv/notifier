#!/usr/bin/env bash
# Guarded production launch. deploy/notifier.service ExecStart's this, never a
# uvicorn line of its own.
#
# Two reasons, the second specific to #43:
#
#   * One spelling. notifier-dev.service has argued since #24 that a second
#     uvicorn line is a second code path that drifts out from under the guards.
#   * systemd cannot hand us the address. The service binds this host's tailnet
#     address alone (#43 D3), and systemd reads every EnvironmentFile= *before*
#     ExecStartPre runs — so no ExecStartPre can resolve the address into the
#     environment ExecStart sees. Resolving and binding must happen in one
#     process, which makes that process a script.
#
# Unlike dev_server.sh this does NOT load env files or touch DATABASE_URL:
# the unit supplies both, and production is the database it is supposed to
# open. NOTIFIER_ALLOW_PROD_DB stays the unit's business.
set -euo pipefail

# The tree this script sits in, by its physical path (#223). The unit starts
# it from /srv/notifier/live, a link into releases/<sha12>: resolved here, the
# exec below is the release's own uvicorn, whose shebang names the release's
# interpreter. Never through the link, or a process still draining after the
# deploy switches it would import the next release's packages
# (gregoryfoster/skills#649).
ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Blocks until tailscaled has assigned an address, then fails loudly rather
# than falling back to a bind reachable from anywhere else (observo#473/#479).
HOST="$("$ROOT/scripts/tailnet_bind.sh")"

# The venv's entry point, never `uv run` (#223): a release is root's and
# read-only, built once by the deploy, and no start syncs anything. A
# checkout's own .venv is whatever `uv sync` last left there.
exec "$ROOT/.venv/bin/uvicorn" src.api.main:app \
  --host "$HOST" \
  --port 9000 \
  --log-config src/core/log_config.json
