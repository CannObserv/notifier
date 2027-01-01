# CI — what runs, what skips, and the gates behind it

The detail behind [AGENTS.md § Continuous Integration](../AGENTS.md#continuous-integration):
which runs skip which jobs and why, where the jobs' Postgres comes from, and the
lint policy CI's ruff and shellcheck steps enforce.
The attestation's commands are in [COMMANDS.md](COMMANDS.md#shipping-the-local-gate-attestation-182).

## Skip rules and the runner pin

- **An attested PR head skips CI's `test` job** (#182). With
  `.skills/attest-local-gate` committed `on`, shipping-work's `push.sh` gates
  the exact tree, pushes the branch and posts `gate/local` = success; `ci.yml`'s
  `merge-check` job reads it on the PR head. The merge commit on main is unattested,
  so `test` runs there. `migrations` (the gate never runs alembic; it carries
  CI's lint) and every schedule, manual, bot or fork run never skip on it. `gate/local` is trust,
  not proof — never a required status alone. Push with `GH_TOKEN` exported (`. scripts/load_env.sh`), else the write is refused and
  CI runs in full. Turn it off by committing `off`.
- **A merge commit whose tree a passing PR run tested skips `test` and
  `migrations`** (#163): `merge-check` runs `scripts/ci_tested.sh` on a push.
  Proof, not trust. An attested PR's run never counts (`test` skipped), so its
  merge commit still runs in full. **One gate job, named `merge-check`**
  (#228): the deploying-releases core reads a tested-tree skip from that name
  alone, and refuses a push run partly skipped.
- **CI pins CPython 3.12 and installs with `uv sync --locked`, deliberately.**
  `[tool.coverage.run] core = "sysmon"` needs ≥3.12 and coverage ≥7.10; below
  either it falls back silently and reports ~6 points low against the live
  `fail_under = 80`. `tests/ci/` asserts both, so a runner change fails loudly.

## The tested-tree rule and the one gate

**The tested-tree rule** (#163). On a push, `merge-check` runs
`scripts/ci_tested.sh "$GITHUB_SHA"`, a verbatim copy of init-project-fastapi's
asset, whose default gate is `merge-check`. A merge commit skips `test` and
`migrations` when a pull_request run of `ci.yml` on its second parent passed
with every job green (`merge-check` may also be skipped), and its `test` job's step `tested tree <sha>` names the merge
commit's own tree. A base that moved under the PR, a direct push, or GitHub
not answering runs in full. So does an attested PR's merge: its PR run skipped
`test`, so it never counts.

**One gate, by the deploy core's name** (#228). deploying-releases' core
reads a push run three ways: `merge-check` passed and every other job skipped
(a tested tree, its evidence read again), no job skipped (an ordinary pass), or
a mix (partly skipped, never a pass). The name is fixed in the core, so the
attestation read and the rule share the one job. The by-hand check is in
[COMMANDS.md](COMMANDS.md#shipping-the-local-gate-attestation-182).

## Where Postgres comes from

`test` and `migrations` each start their own Postgres 16 with a step, *start
Postgres*, that runs `scripts/ci_service.sh` (#249). It pulls `postgres:16` from
the first registry that serves it, then waits until the server is healthy:

1. `mirror.gcr.io`, Google's cache of Docker Hub.
2. ECR Public, which has its own copy, so it also covers Docker Hub being down.

**Never Docker Hub itself:** its auth outages turned main red twice (#220).
**Not `services:`:** it takes one image, and ECR Public, the only source until
#249, refused five pulls in a week. It caps anonymous pulls by source IP, and
GitHub's runners share theirs.

**When a pull is refused:**

- **By the mirror alone:** the job goes on with ECR Public, and the run's page
  shows a warning with the mirror's answer. Nothing to do.
- **By both:** *start Postgres* fails, with each registry's answer in its log.
  Re-run the failed job, which gets another runner and so another IP. If they
  both say the tag doesn't exist, fix the tag.

A job that fails or times out after Postgres started prints the server's log in
its last step, *Postgres's log*.

The script is a verbatim copy of init-project-fastapi's asset: never edit it
here. `tests/ci/test_workflows.py` checks it against its own sha256, warns when
the vendored skill has a newer version, and refuses any image, named in a
workflow or pulled by the script, that resolves to Docker Hub.

## Lint policy

Two linters are the entire static-analysis surface between a commit and CI:
ruff for Python, shellcheck for shell (#246). `pre-commit` runs both and never
pytest, and CI's `migrations` job runs the same commands (ruff's in the `lint`
job until #163). The ship gate, `scripts/pre-ship.sh`, runs ruff alone, so a
clone without the hook first hears of a shell finding from CI. The last hook,
`scripts/check_ruff_exclude.py`, checks ruff's *config* against the git index
rather than analysing code (#126).

**shellcheck** (#246). `scripts/shellcheck.sh` is the one entry point, for the
hook, CI and `reviewing-code` alike. It lints every tracked `*.sh` file, so a
new script is linted from its first commit, except:

- **symlinks:** they point into `skills-vendor/` and dangle in CI;
- **vendored copies,** listed in its `EXCLUDED`: never edited here, so a finding
  in one belongs upstream. Installing another copy means adding it there.

It selects by suffix, so `tests/ci/test_shellcheck.py` fails on a shell script
without `.sh`.

To suppress a finding, put the directive on its own line above the code, with
the reason after it: `# shellcheck disable=SC2154  # build: the core sets it`.
In a `case`, it goes above the `case`, never above a branch (SC1124). A
`.shellcheckrc` does nothing (`--norc`): a code disabled everywhere hides the
next real finding, and one in a home directory would pass here and fail in CI.

**ruff's families.** `[tool.ruff.lint] select` is the whole of its analysis. A family dropped from that list stops
checking without failing anything, so `tests/ci/test_lint_selectors.py`
asserts the list by name.

**The config hook, `ruff-exclude-symlinks`,** runs on a commit that stages a symlink or a TOML file. A file symlink into
`skills-vendor/` resolves locally and dangles in CI, so ruff passes here on
exactly the commit that turns CI's ruff red on main (#45, #124); the script
reads the git index instead and refuses it, naming the `extend-exclude` entry
to add (#126). Stdlib only, no database, so it can run as a hook where pytest
cannot; `tests/ci/test_ruff_exclude.py` runs it again in CI.

**`ASYNC` (#66).** Every route handler in `src/api/routes/` is `async def`,
sharing one event loop with the Apprise dispatch path. A blocking call in a
handler — sync `httpx`, `requests`, `time.sleep`, `open()`, a subprocess —
stalls every concurrent request, and the symptom is latency under load rather
than a failure anyone can attribute to a line. The family reported **0
findings** on adoption; its whole value is prospective, which is also why a
clean `ruff check .` is not evidence it is still selected.

Its limit is worth knowing before trusting it: **`ASYNC210` matches blocking
HTTP by call name** (`httpx.get`, `requests.post`) and does not infer the type
of an arbitrary client instance. `client.get(...)` inside an `async def`
passes, which is exactly the shape in `scripts/rotate_key.py` and why the
count was 0 rather than 1. The rule narrows the hole; it does not close it,
and a clean run is not proof no handler blocks.

**`FAST`.** 62 findings on adoption, none a bug — a style decision, landed
separately from the one-line `ASYNC` change and in two commits, because both
fixes are marked unsafe for real reasons:

- **`FAST001`** (20) drops `response_model=` where the return annotation says
  the same thing. Where the two *disagree*, `response_model=` is what
  serializes — so the check before adopting was the OpenAPI dump, which is
  byte-identical across the change, leaving
  `clients/python/.../generated/` unchanged and `sdk-staleness.yml` with
  nothing to trip on. `health.py`'s `ready()` is the site where they do
  disagree (it returns `JSONResponse`), and it correctly kept its
  `response_model=`.
- **`FAST002`** (42) replaces `x: X = Depends(...)` with
  `Annotated[X, Depends(...)]` across every route handler — its own commit
  because it touches the default-argument shape of every endpoint at once.
  Its reach stops at path operations, the family's blind spot alongside
  `ASYNC210`'s: the dependency *functions* in `src/api/deps.py` are not
  endpoints, so `require_api_key` keeps `= Depends(api_key_header)` with ruff
  clean. That shape is correct there, not an unconverted leftover.
