#!/usr/bin/env bash
# Lint this repo's shell scripts with the shellcheck uv.lock pins (#246).
#
#   scripts/shellcheck.sh          lint every script below
#   scripts/shellcheck.sh --list   print them instead
#
# The one entry point: the pre-commit hook, CI's migrations job and
# reviewing-code's gather-context.sh all call it, with no arguments. It picks
# the files, so there is one exclusion list. Exits with shellcheck's status (1
# on a finding), or 2 if there is nothing to lint.
#
# Every tracked *.sh file is linted but two kinds:
#   - a symlink (git mode 120000): each points into skills-vendor/, and
#     dangles in CI, which checks out no submodules;
#   - a vendored copy, named in EXCLUDED: never edited here, so a finding in
#     one belongs upstream.
#
# To suppress a finding, put the directive above its line with the reason
# after it: `# shellcheck disable=SC2154  # the core sets it`. --norc ignores
# .shellcheckrc, which would disable a code everywhere, or on one machine only.
set -euo pipefail

EXCLUDED=(
  .skills/doctor.sh      # managing-skills
  scripts/ci_service.sh  # init-project-fastapi
  scripts/ci_tested.sh   # init-project-fastapi
  scripts/deploy.sh      # deploying-releases
)

is_excluded() { # <path>
  local excluded
  for excluded in "${EXCLUDED[@]}"; do
    [[ "$1" != "$excluded" ]] || return 0
  done
  return 1
}

if [[ $# -gt 1 || "${1:---list}" != --list ]]; then
  echo "usage: scripts/shellcheck.sh [--list]; it lints the whole tree, never one path" >&2
  exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")/.."  # its own repo, whatever the caller's

scripts=()
while IFS= read -r -d '' entry; do # <mode> <object> <stage>TAB<path>
  path=${entry#*$'\t'}
  [[ "$entry" != "120000 "* ]] || continue
  ! is_excluded "$path" || continue
  scripts+=("$path")
done < <(git ls-files -s -z -- '*.sh')

if [[ ${#scripts[@]} -eq 0 ]]; then
  echo "shellcheck.sh: nothing to lint: git lists no script of this repo's own" >&2
  exit 2
fi

if [[ "${1:-}" == --list ]]; then
  printf '%s\n' "${scripts[@]}"
  exit 0
fi

exec uv run shellcheck --norc "${scripts[@]}"
