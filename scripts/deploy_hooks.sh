# scripts/deploy_hooks.sh — this repo's half of its release deploy.
#
# Sourced by scripts/deploy.sh, the deploying-releases core
# (gregoryfoster/skills#372), which is installed, never edited here. This file
# is the repo's own: its configuration, and the hooks it needs. Every variable
# has a default in the core and every hook a default that does nothing
# (verify's: "no check for this unit"). The contract, each hook's arguments
# and exit codes, and every pilot's hooks filled in: deploying-releases'
# references/hook-contract.md. Why each value is what it is:
# docs/plans/2026-12-18-releases-design.md (#223).
#
# A hook runs in a subshell with errexit on, from the checkout (build hooks:
# the release). Return non-zero to refuse (before the switch) or fail (after
# it). tests/deploy/test_deploy_hooks.py runs each hook through the core.
#
# Every variable below is read by the core, which sources this file.
# shellcheck shell=bash disable=SC2034

# --- configuration -------------------------------------------------------------

# notifier.service, notifier-dev.service and notifier-drift.{service,timer};
# the journal tag notifier-deploy; knobs NOTIFIER_DEPLOY_*.
PROJECT="notifier"

SERVICE_DIR=.
UNITS_DIR=deploy

# A public repo, read anonymously. Every job ci.yml runs on a push to main:
# merge-check is the one gate job, and a merge commit whose tree a passing PR
# run tested skips the other two, which the core reads from merge-check alone
# (#163, #228). tests/deploy/test_deploy_contract.py holds this list to ci.yml.
CI=github
CI_AUTH=anonymous
CI_WORKFLOW=ci.yml
GITHUB_REPO="CannObserv/notifier"
CI_JOBS=("merge-check" "test" "migrations")

PYTHON=/usr/bin/python3.12
# Every dependency is on PyPI: no private index.
UV_WRAPPER=
# alembic/ too: the migrate hook runs a read-only release's migrations.
SOURCE_DIRS=(src alembic)
# The app the units serve, imported with no environment (measured: it needs none).
IMPORT_MODULES=(src.api.main)
# The build as /health reads it, so the deploy verifies what the app reports.
REVISION_PROBE='from src.core.revision import build_id; print(build_id())'
REQUIRED_ARTIFACTS=()

# Installed by hand from deploy/ (docs/DEPLOYMENT.md, first-time setup), never
# by a deploy: compared after each, and hourly by the drift check, which reads
# pyproject.toml's host_configs, the same list. All root:root 0644.
HOST_CONFIGS=(
  "99-notifier-memory.conf=/etc/sysctl.d/99-notifier-memory.conf"
  "earlyoom.default=/etc/default/earlyoom"
  "system.slice.d/10-memory-protection.conf=/etc/systemd/system/system.slice.d/10-memory-protection.conf"
  "system-postgresql.slice.d/10-memory-protection.conf=/etc/systemd/system/system-postgresql.slice.d/10-memory-protection.conf"
  "postgresql@16-main.service.d/10-memory.conf=/etc/systemd/system/postgresql@16-main.service.d/10-memory.conf"
  "needrestart.conf.d/notifier.conf=/etc/needrestart/conf.d/notifier.conf"
  "apt-preferences.d/tailscale.pref=/etc/apt/preferences.d/tailscale.pref"
  "system.conf.d/zz-cannobserv-log-target.conf=/etc/systemd/system.conf.d/zz-cannobserv-log-target.conf"
)
DERIVED_CONFIGS=()
# Started once the deploy that installs it verifies, and only by that deploy, so
# a timer the operator disables stays off. A new host's first deploy is
# --no-restart, which skips this: first-time setup enables the timer by hand
# (docs/DEPLOYMENT.md), as #223 step 9 did here.
ENABLE_NEW=("notifier-drift.timer")
# ~119M a release on a 20G disk at 64%: three, besides the builds live and dev
# link and the ones a deploy replaced, which is always the rollback target.
KEEP=3

# --- hooks -------------------------------------------------------------------

# In the release, before it is made read-only: the patching-hosts skill, which
# git archive leaves out with the rest of its submodule. The patch-due check
# runs it, and the knob beside it, through /srv/notifier/live (#262). Taken at
# the commit this release pins, never the checkout's own HEAD.
build_extra() {
  local vendor=skills-vendor/gregoryfoster-skills pin
  # shellcheck disable=SC2154  # sha: the core sets it
  pin="$(git -C "$SRC" rev-parse --verify "$sha:$vendor")"
  if ! git -C "$SRC/$vendor" cat-file -e "$pin^{commit}" 2>/dev/null; then
    note "build_extra: $SRC/$vendor has no commit $pin; run git submodule update --init there"
    return 1
  fi
  # shellcheck disable=SC2154  # release: the core sets it
  mkdir -p "$release/$vendor"
  git -C "$SRC/$vendor" archive "$pin" skills/patching-hosts | tar -x -C "$release/$vendor"
}

# In the release: one Alembic head, or nothing is switched. A second head has
# no "behind", so migrate could not answer for it.
post_build_check() {
  PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -I -m src.core.schema_state --head >/dev/null
}

# Before the switch, per target, from the release being deployed: upgrade a
# database that is behind, skip one current or ahead (a rollback: expand-only).
# The deploy user is the service user, exedev, and reads /etc/notifier/ as the
# units do, so no oneshot unit is needed for the DSN.
#   live: DATABASE_URL from /etc/notifier/.env, with the production opt-in, as
#         notifier.service carries it;
#   dev:  DEV_DATABASE_URL from /etc/notifier/dev.env, as notifier-dev.service
#         reads it, without the opt-in, so src.core.db_safety refuses anything
#         but a _dev or _test database.
# Parsed by scripts/pre-ship.sh's load_env(), the one parser scripts/load_env.sh
# also lifts; never sourced. The DSN reaches python through the environment of
# a scrubbed subshell, never argv, which any user's ps can read. /etc is read
# beside UNIT_DIR, so the harness's host tree stands in for the host's.
migrate() { # <target>
  # shellcheck disable=SC2153  # UNIT_DIR is the core's, not a typo of UNITS_DIR
  local etc="${UNIT_DIR%/systemd/system}/notifier" file key url state=0
  local opt_in=""
  case "$1" in
    live) file="$etc/.env" key=DATABASE_URL opt_in=1 ;;
    dev) file="$etc/dev.env" key=DEV_DATABASE_URL ;;
    *)
      note "migrate: no database for target $1"
      return 1
      ;;
  esac
  if [[ ! -r "$file" ]]; then
    note "migrate $1: $file is missing or unreadable by $(id -un); nothing migrated"
    return 1
  fi
  eval "$(sed -n '/^load_env() [{]/,/^[}]/p' scripts/pre-ship.sh)"
  local PRE_SHIP_ENV_NAMES=""
  # The file's value or none: never one the deploy user's shell exported, such
  # as the production URL `. scripts/load_env.sh` leaves in every shell.
  url="$(unset "$key" && load_env "$file" && printf '%s' "${!key:-}")"
  if [[ -z "$url" ]]; then
    note "migrate $1: no $key in $file; nothing migrated"
    return 1
  fi
  run_from_release() { # <python args...>: the release's python, a scrubbed environment
    (
      cd "$release"
      for name in $(compgen -e); do
        case "$name" in PATH | HOME | LANG | LC_ALL | TZ) ;; *) unset "$name" ;; esac
      done
      export DATABASE_URL="$url" PYTHONDONTWRITEBYTECODE=1
      [[ -z "$opt_in" ]] || export NOTIFIER_ALLOW_PROD_DB=1
      exec .venv/bin/python -I "$@"
    )
  }
  run_from_release -m src.core.schema_state || state=$?
  # shellcheck disable=SC2154  # build: the core sets it
  case "$state" in
    0) note "migrate $1: schema current or ahead of $build; nothing to do" ;;
    3)
      note "migrate $1: schema behind $build; alembic upgrade head"
      run_from_release -m alembic upgrade head
      ;;
    *)
      note "migrate $1: schema_state exited $state; nothing migrated"
      return 1
      ;;
  esac
}

# After the restart, per unit this deploy changed: 0 verified, 1 failed (the
# core switches back), 2 no check for this unit.
#   notifier.service, notifier-dev.service: /health names the build and the
#     environment the port promises, and /ready reaches that database. Each
#     binds the tailnet address alone, so the address is tailnet_bind.sh's.
#   notifier-drift.service, and anything else: 2. The drift check's exit is
#     GitHub's state, not the build's (deploying-releases' drift.md).
verify() { # <unit> <want>
  local port env host
  case "$1" in
    notifier.service) port=9000 env=production ;;
    notifier-dev.service) port=9001 env=development ;;
    *) return 2 ;;
  esac
  host="$(scripts/tailnet_bind.sh)"
  verify_http_health "http://$host:$port/health" "$2" ".build == \$want and .environment == \"$env\"" &&
    verify_http_health "http://$host:$port/ready" "$2" ".db == true and .environment == \"$env\""
}
