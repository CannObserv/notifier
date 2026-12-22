# CI — what runs, what skips, and the gates behind it

The detail behind [AGENTS.md § Continuous Integration](../AGENTS.md#continuous-integration):
which runs skip which jobs and why, the lint policy CI's ruff step enforces,
and the local-gate attestation that feeds `merge-check`.

## Skip rules and the runner pin

- **An attested PR head skips CI's `test` job** (#182). With
  `.skills/attest-local-gate` committed `on`, shipping-work's `push.sh` gates
  the exact tree, pushes the branch and posts `gate/local` = success; `ci.yml`'s
  `merge-check` job reads it on the PR head. The merge commit on main is unattested,
  so `test` runs there. `migrations` (the gate never runs alembic; it carries
  CI's ruff) and every schedule, manual, bot or fork run never skip on it. `gate/local` is trust,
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

## Lint policy

`[tool.ruff.lint] select` is the entire static-analysis surface between a
commit and CI: `pre-commit` runs ruff and never pytest, and CI's `migrations`
job runs the same two ruff commands (the `lint` job until #163). The hook's one non-ruff entry,
`scripts/check_ruff_exclude.py`, checks ruff's *config* against the git index
rather than analysing code (#126). A family dropped from that list stops
checking without failing anything, so `tests/ci/test_lint_selectors.py`
asserts the list by name.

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

## Shipping: the local-gate attestation (#182)

`.skills/attest-local-gate` is committed `on`, so shipping-work's `push.sh`
gates before it pushes and attests the pass afterwards
([upstream reference](../skills/shipping-work/references/attestation.md)):

```bash
. scripts/load_env.sh                                   # exports GH_TOKEN for the status write
bash skills/shipping-work/scripts/push.sh               # gate, push, post gate/local
GATE_STAMP=off bash skills/shipping-work/scripts/push.sh  # force a fresh gate run
```

1. The tree must be strictly clean: no untracked file, no dirty submodule.
2. It asks `scripts/pre-ship.sh` about the tree. A pass already stamped for
   this exact tree answers in under a second; otherwise the full gate runs
   (~52s on this VM, 2026-11-22). A failing gate pushes nothing.
3. It pushes the branch, then posts the commit status `gate/local` = success
   on the pushed SHA and reads it back. Expect `Attestation: gate/local = success
   posted on <sha>`. `ATTESTATION NOT POSTED` (a token without **Commit
   statuses: Read and write**, or `GH_TOKEN` not exported) still pushes; CI
   then runs in full. Never post the status by hand.

`ci.yml`'s `merge-check` job reads that status on the PR head, and `test` is
skipped for an attested one. The merge commit on `main` is a new, unattested
SHA, so `test` runs there — unless an unattested PR run already passed on its
tree (below). `migrations`, which carries CI's ruff, never skips on
attestation, and `test` runs on the daily schedule, a manual run, a tag, a
bot's PR or a fork's.
`gate/local` is trust, not proof: anyone with push access can post it, so it is
never a required status on its own.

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
attestation read and the rule share the one job. Ask the same question by hand:

```bash
CI_TESTED_TOKEN=$GH_TOKEN scripts/ci_tested.sh --repo CannObserv/notifier <sha>
# exit 0 tested (evidence JSON on stdout), 1 not (reason on stderr), 2 no answer
```

Turn it off by committing `off` to the knob: CI then runs in full on every
commit, and `push.sh` pushes without gating.

A third hook, `ruff-exclude-symlinks`, runs `scripts/check_ruff_exclude.py`
on a commit that stages a symlink or a TOML file. A file symlink into
`skills-vendor/` resolves locally and dangles in CI, so ruff passes here on
exactly the commit that turns CI's ruff red on main (#45, #124); the script
reads the git index instead and refuses it, naming the `extend-exclude` entry
to add (#126). Stdlib only, no database, so it can run as a hook where pytest
cannot; `tests/ci/test_ruff_exclude.py` runs it again in CI:

```bash
uv run python scripts/check_ruff_exclude.py   # exit 1 names each unexcluded link
```
