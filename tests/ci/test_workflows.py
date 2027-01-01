"""Drift tests for .github/workflows/ — the gates that run unattended.

Every other check in this repo is something a human or agent chose to run.
These workflows are the only ones that fire on their own, so the conditions
that make them meaningful have to be asserted somewhere that fails loudly.

The first thing asserted is that each gate still *does* something: a `test`
job that installs dependencies and stops would satisfy every other check in
this file, and "present in form, doing nothing" is precisely what #27 was
filed about. The rest are conditions a reader cannot see in the YAML:

* **The test database must be named with a ``_test`` suffix.** ``db_safety``
  matches the suffix, not a substring, and ``get_database_url()`` is the
  chokepoint every connection crosses. A container's database named ``notifier``
  fails the whole suite at fixture setup with what reads like a security
  refusal rather than the config typo it is.
* **The migrations job needs its own database.** ``tests/conftest.py`` builds
  schema with ``Base.metadata.create_all``; pointing ``alembic upgrade head``
  at a database pytest has touched fails on "relation already exists".
* **The interpreter must be pinned.** ``[tool.coverage.run] core = "sysmon"``
  falls back silently on CPython < 3.12 and reports ~6 points low against a
  live ``fail_under = 80`` (issue #27).
* **Dependencies must install from the lockfile.** ``coverage`` is pinned
  nowhere in ``pyproject.toml`` but sysmon needs >= 7.10, so an unlocked
  resolve can change what the coverage gate measures.
* **The test job must check out full history and tags.**
  ``actions/checkout`` defaults to ``fetch-depth: 1``, which fetches
  neither. ``test_release_tags.py`` would then find no tag, find no
  ``HEAD~1`` to compare against, and report green — a gate that has
  silently stopped being one (#50).
* **A skip must rest on proof or on stated trust, never on silence (#163).**
  ``migrations`` carries CI's lint and never skips on attestation; ``test``
  and ``migrations`` skip on a merge commit only when ``merge-check``'s
  tested-tree rule found a passing PR run of the same tree, and a rule that
  failed or never ran leaves them running.
* **No image may come from Docker Hub (#220).** Its auth outages fail every
  job that pulls from it. Docker resolves any name whose first segment is not
  a host to Docker Hub, so the check follows Docker's rule, not a list of
  spellings.
* **Postgres must have a second registry (#249).** ``services:`` takes one
  image, and ECR Public refused five pulls in a week. Both jobs start it from
  a step, ``scripts/ci_service.sh``, whose registries the Docker Hub check
  asks for by running it: an image it would pull is in no workflow file.
"""

import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import tomllib
import warnings
from pathlib import Path

import pytest
import yaml

from src.core import db_safety
from tests.ci.test_dependencies import TABLES

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
STALENESS = WORKFLOWS / "sdk-staleness.yml"
AUDIT = WORKFLOWS / "audit.yml"
CANARY_STEP_PATTERN = "uv audit --script"
GATE_JOB = "merge-check"
ATTEST_CONTEXT = "gate/local"
CI_SERVICE = REPO_ROOT / "scripts" / "ci_service.sh"
CI_SERVICE_ASSET = (
    REPO_ROOT
    / "skills-vendor/gregoryfoster-skills/skills/init-project-fastapi/assets"
    / "ci_service.sh"
)

# PyYAML resolves a bare `on:` key to the boolean True (the YAML 1.1 "Norway
# problem"). GitHub Actions means the string. Look up both rather than
# quoting the key in the workflow, which would be unidiomatic there.
ON = True


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def triggers(doc: dict) -> dict:
    return doc.get(ON, doc.get("on"))


def steps(job: dict) -> list[dict]:
    return job.get("steps", [])


def run_lines(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in steps(job))


def run_tokens(job: dict) -> list[str]:
    """Every run line split into shell words.

    Token-level, not substring: `"-m" in run_lines(job)` also matches
    `--no-modify-path` and would fail a step about something else entirely
    with a message about marker expressions.
    """
    return [token for step in steps(job) for token in shlex.split(step.get("run", ""))]


def python_jobs(doc: dict) -> list[tuple[str, dict]]:
    """Every job but ``merge-check``, which runs no Python (#182, #228).

    Exempt by name, not by "has no uv step": a job that dropped its uv steps
    by mistake must still fail the pin and lockfile checks, and
    test_gate_job_stays_a_status_read keeps the exemption honest.
    """
    return [(name, job) for name, job in doc["jobs"].items() if name != GATE_JOB]


def postgres_step(job: dict) -> dict:
    """The one step starting Postgres through scripts/ci_service.sh (#249)."""
    found = [step for step in steps(job) if CI_SERVICE.name in step.get("run", "")]
    assert len(found) == 1, f"expected one step running scripts/{CI_SERVICE.name}"
    return found[0]


def service_options(job: dict, option: str) -> list[str]:
    """Each value that step gives ci_service.sh for ``option``."""
    words = shlex.split(postgres_step(job)["run"])
    return [value for flag, value in zip(words, words[1:], strict=False) if flag == option]


def service_env(job: dict) -> dict[str, str]:
    return dict(value.split("=", 1) for value in service_options(job, "--env"))


@pytest.fixture(scope="module")
def ci() -> dict:
    return load(CI)


@pytest.fixture(scope="module")
def staleness() -> dict:
    return load(STALENESS)


@pytest.fixture(scope="module")
def audit() -> dict:
    return load(AUDIT) if AUDIT.is_file() else {}


def test_ci_workflow_exists():
    assert CI.is_file(), "the repo's only automated correctness gate"


def test_ci_fires_on_push_to_main(ci):
    """The trigger that matters: this repo commits straight to main.

    A pull_request-only gate is vacuous here — that is the whole of #27.
    """
    assert "main" in triggers(ci)["push"]["branches"]


def test_ci_also_covers_pull_requests_and_manual_runs(ci):
    on = triggers(ci)
    assert "main" in on["pull_request"]["branches"]
    assert "workflow_dispatch" in on


def test_ci_takes_read_only_permissions(ci):
    """Both extra keys are the merge-check job's: `statuses: read` to read
    `gate/local` (#182), `actions: read` for ci_tested.sh to list this
    workflow's pull_request runs and their jobs (#163). Unlisted keys are
    none, so each must be named; nothing here writes."""
    assert ci["permissions"] == {"contents": "read", "statuses": "read", "actions": "read"}


def test_ci_runs_merge_check_test_and_migrations_only(ci):
    """No `lint` job: its ruff steps live in `migrations` (#163). A job per
    few seconds of work pays its own checkout, uv sync and per-job minute.
    Exactly these three, since ruleset 29389393 requires `test` and
    `migrations` by name, and a `lint` coming back would report into a check
    nothing requires any more."""
    assert set(ci["jobs"]) == {GATE_JOB, "test", "migrations"}


def test_lint_names_its_own_failure(ci):
    """Separate, named steps in `migrations`, so a red run says whether it
    was style, format, shell or the migration chain without opening the log.
    In `migrations`, not `test`, because `test` skips on an attested head and
    `migrations` never does: CI's lint stays proof there (#163). shellcheck
    most of all: the local gate runs ruff and never it (#246)."""
    lint = {
        step.get("name"): step["run"]
        for step in steps(ci["jobs"]["migrations"])
        if re.search("ruff|shellcheck", step.get("run", ""))
    }
    assert lint == {
        "ruff check": "uv run ruff check .",
        "ruff format --check": "uv run ruff format --check .",
        "shellcheck": "scripts/shellcheck.sh",
    }


def test_test_job_database_carries_the_non_production_suffix(ci):
    """`db_safety` matches the suffix; any other name fails all 240 tests."""
    name = service_env(ci["jobs"]["test"])["POSTGRES_DB"]
    assert name.endswith("_test"), (
        f"{name!r} reads as production to src/core/db_safety.py, which every "
        f"connection path crosses"
    )


def test_test_job_passes_that_database_as_test_database_url(ci):
    job = ci["jobs"]["test"]
    assert service_env(job)["POSTGRES_DB"] in job["env"]["TEST_DATABASE_URL"]


def test_test_job_requires_the_deploy_harness_to_run(ci):
    """tests/deploy/deploy_harness.py skips off Linux, loudly; here that is a failure (#223).

    Its cases are CI's only check of the deploy core reading this repo's hooks
    and runs: CI checks out no submodule, so the core's own suite never runs
    here. A runner that lost jq or flock would otherwise turn them into skips
    under a green run.
    """
    assert ci["jobs"]["test"]["env"].get("GNUBIN_REQUIRED") == "1"


def test_test_job_actually_runs_the_suite(ci):
    """The absence checks below say what the step must not carry. This one
    says the step exists at all.

    Without it the whole file is satisfiable by a `test` job that installs
    dependencies and stops — present in form, doing nothing, which is the
    exact failure #27 was filed about.
    """
    assert "uv run pytest" in run_lines(ci["jobs"]["test"])


def test_test_job_does_not_restate_the_marker_expression(ci):
    """`-m 'not integration'` is already in addopts. A second spelling on the
    command line overrides rather than composes, and can drift."""
    assert "-m" not in run_tokens(ci["jobs"]["test"])


def test_migrations_job_uses_a_database_pytest_never_touches(ci):
    """conftest's create_all would leave tables behind and break upgrade head."""
    test_db = service_env(ci["jobs"]["test"])["POSTGRES_DB"]
    migrations_db = service_env(ci["jobs"]["migrations"])["POSTGRES_DB"]
    assert migrations_db != test_db


def test_migrations_job_builds_from_scratch_and_checks_for_drift(ci):
    """The one gate the suite structurally cannot be: conftest builds schema
    with create_all, so a broken migration chain surfaces only on deploy."""
    runs = run_lines(ci["jobs"]["migrations"])
    assert "alembic upgrade head" in runs
    assert "alembic check" in runs


def test_no_job_carries_the_production_opt_in(ci):
    """The migrations job's database ends in ``_test``, so alembic/env.py's
    guard (#233) passes it with no escape hatch — and nothing may grow one.

    Checked against the parsed workflow, not the raw text: ci.yml explains in
    a comment why the flag is absent, and matching raw text would make that
    comment fail the test it documents.
    """
    flag = db_safety.ALLOW_PROD_ENV_VAR
    assert flag not in ci.get("env", {})
    for name, job in ci["jobs"].items():
        assert flag not in job.get("env", {}), name
        for step in steps(job):
            assert flag not in step.get("env", {}), name
            assert flag not in step.get("run", ""), name


@pytest.mark.parametrize("workflow", [CI, STALENESS, AUDIT], ids=["ci", "staleness", "audit"])
def test_every_workflow_pins_the_interpreter(workflow):
    """sysmon falls back silently below 3.12 and reports ~6 points low."""
    doc = load(workflow)
    for name, job in python_jobs(doc):
        pinned = [
            step
            for step in steps(job)
            if "setup-uv" in step.get("uses", "") and step.get("with", {}).get("python-version")
        ]
        assert pinned, f"{workflow.name}:{name} does not pin python-version"


@pytest.mark.parametrize("workflow", [CI, STALENESS], ids=["ci", "staleness"])
def test_every_job_installs_from_the_lockfile(workflow):
    """`coverage` is pinned nowhere in pyproject but sysmon needs >= 7.10, so
    an unlocked resolve can change what the coverage gate measures.

    Walks parsed steps rather than grepping the file: raw text waves through
    `uv sync --no-dev`, misses a trailing `uv sync` with no newline after it,
    and cannot tell that *every* job installs this way.
    """
    for name, job in python_jobs(load(workflow)):
        syncs = [
            shlex.split(step["run"])
            for step in steps(job)
            if step.get("run", "").startswith("uv sync")
        ]
        assert syncs, f"{workflow.name}:{name} installs nothing"
        for tokens in syncs:
            assert "--locked" in tokens, f"{workflow.name}:{name} runs {' '.join(tokens)}"


def test_staleness_check_can_actually_fire(staleness):
    """It has never run once: a pull_request-only trigger on a repo that
    commits to main (#27)."""
    assert "main" in triggers(staleness)["push"]["branches"]


def test_staleness_check_covers_hand_written_sdk_code(staleness):
    """clients/python/src/notifier_client/ holds 12 hand-written modules and
    ~14 unit test files. Under the original filter an SDK-only change got no
    CI at all — the generated/ paths are not the only ones that can break."""
    paths = triggers(staleness)["push"]["paths"]
    assert any(p.startswith("clients/python/") and "scripts" not in p for p in paths)


def test_staleness_check_fires_on_a_service_dependency_bump(staleness):
    """fastapi and pydantic shape /openapi.json as surely as src/api/ does.
    Filtered out, a bump that changes the schema passes its own PR and fails
    the next unrelated src/api push instead (#103)."""
    paths = triggers(staleness)["push"]["paths"]
    assert {"pyproject.toml", "uv.lock"} <= set(paths)


def test_staleness_check_filters_push_and_pull_request_identically(staleness):
    """The two lists are duplicated because the Actions parser does not expand
    YAML aliases. Nothing but this test keeps them in step, and a drifted
    filter means pushes and PRs gate on different paths."""
    on = triggers(staleness)
    assert on["push"]["paths"] == on["pull_request"]["paths"]


def test_staleness_check_takes_read_only_permissions(staleness):
    assert staleness["permissions"] == {"contents": "read"}


@pytest.mark.parametrize("workflow", [CI, STALENESS, AUDIT], ids=["ci", "staleness", "audit"])
def test_every_job_bounds_its_own_runtime(workflow):
    """GitHub's default is 360 minutes. A wedged `uv sync` or a postgres that
    never comes up would burn six hours before anyone noticed; these runs
    finish in under a minute."""
    for name, job in load(workflow)["jobs"].items():
        assert job.get("timeout-minutes"), f"{workflow.name}:{name} has no timeout"


#: Each database job, and the first command in it that connects.
DATABASE_USERS = [("test", "uv run pytest"), ("migrations", "alembic upgrade head")]


@pytest.mark.parametrize("job_name", ["test", "migrations"], ids=["test", "migrations"])
def test_database_is_waited_for(ci, job_name):
    """Without a health check the job races container startup, and the failure
    surfaces as an intermittent red — the hardest kind to attribute. Over TCP
    (-h): while it initialises, the image runs a temporary server on the
    socket alone, and a check over the socket passes there."""
    job = ci["jobs"][job_name]
    env = service_env(job)
    assert service_options(job, "--health-cmd") == [
        f"pg_isready -h 127.0.0.1 -U {env['POSTGRES_USER']} -d {env['POSTGRES_DB']}"
    ]


@pytest.mark.parametrize(("job_name", "command"), DATABASE_USERS)
def test_database_starts_before_the_step_that_needs_it(ci, job_name, command):
    """`services:` started it before every step; a step has an order to get
    wrong. After the checkout, too, since that brings the script."""
    job = ci["jobs"][job_name]
    order = steps(job)
    start = order.index(postgres_step(job))
    first_use = next(i for i, s in enumerate(order) if command in s.get("run", ""))
    checkout = next(i for i, s in enumerate(order) if "actions/checkout" in s.get("uses", ""))
    assert checkout < start < first_use
    assert "if" not in order[start], "a skipped step leaves no database"


@pytest.mark.parametrize("job_name", ["test", "migrations"])
def test_the_url_reaches_the_published_database(ci, job_name):
    """The step and the job's `env:` are two places now, and nothing else
    holds the user, password, port and database in step."""
    job = ci["jobs"][job_name]
    env = service_env(job)
    assert service_options(job, "--publish") == ["5432:5432"]
    url = job["env"]["TEST_DATABASE_URL" if job_name == "test" else "DATABASE_URL"]
    assert url == (
        f"postgresql+asyncpg://{env['POSTGRES_USER']}:{env['POSTGRES_PASSWORD']}"
        f"@localhost:5432/{env['POSTGRES_DB']}"
    )


@pytest.mark.parametrize("job_name", ["test", "migrations"])
def test_a_failed_job_prints_the_servers_log_last(ci, job_name):
    """`services:` printed it when the job ended; a step doesn't. Not
    `failure()`: GitHub cancels a job that reaches timeout-minutes, and
    `failure()` is false there (gregoryfoster/skills#903). Last, so it covers
    every step that used the database."""
    job = ci["jobs"][job_name]
    start, last = postgres_step(job), steps(job)[-1]
    [name] = service_options(job, "--name")
    assert last["run"] == f"docker logs {name}"
    assert last["if"] == (f"${{{{ !success() && steps.{start['id']}.outcome == 'success' }}}}")


# Docker Hub's hostnames. `docker.io` is what Docker normalizes a Hub name to;
# the others are spellings of the same registry and the same auth.docker.io.
DOCKER_HUB = {"docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com"}
ECR_POSTGRES = "public.ecr.aws/docker/library/postgres:16"


def registry_of(image: str) -> str:
    """The registry Docker pulls ``image`` from, lower-cased.

    Docker's own rule (distribution/reference ``splitDockerDomain``): the
    first path segment names a registry only if it contains ``.`` or ``:``,
    is ``localhost``, or has an upper-case letter. Any other name resolves to
    Docker Hub — ``bitnami/postgresql`` as surely as ``postgres:16`` (#220).
    """
    first, slash, _ = image.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost" or first != first.lower()):
        return first.lower()
    return "docker.io"


def workflow_images(doc: dict) -> list[tuple[str, str]]:
    """Every image a workflow file names a registry for, as ``(where, image)``.

    A job's ``container`` (a string or a mapping), each of its ``services``,
    and each step that runs ``uses: docker://…``, which pulls the same way.
    """
    images = []
    for name, job in doc.get("jobs", {}).items():
        container = job.get("container")
        if container:
            image = container if isinstance(container, str) else container.get("image")
            images.append((f"{name}.container", image))
        for service, spec in (job.get("services") or {}).items():
            image = spec if isinstance(spec, str) else spec.get("image")
            images.append((f"{name}.services.{service}", image))
        for index, step in enumerate(steps(job)):
            uses = step.get("uses", "")
            if uses.startswith("docker://"):
                images.append((f"{name}.steps[{index}]", uses.removeprefix("docker://")))
    return images


def asked_images(doc: dict) -> list[tuple[str, str]]:
    """Every ``--image`` a step gives ci_service.sh, as ``(where, image)``.

    Ported from init-project-fastapi's test-ci-workflow.py. An expression
    reads as ``$EXPR``, which the script refuses where a registry is named. An
    image in a step's own ``docker run`` or ``docker pull`` isn't read.
    """
    found = []
    for name, job in doc.get("jobs", {}).items():
        for step in steps(job):
            run = step.get("run", "")
            if CI_SERVICE.name not in run:
                continue
            run = re.sub(r"\$\{\{.*?\}\}", "$EXPR", run).replace("\\\n", " ")
            words = shlex.split(run, comments=True)
            images = [b for a, b in zip(words, words[1:], strict=False) if a == "--image"]
            # No --image still asks: the script refuses the empty name.
            found += [(f"{name}.{CI_SERVICE.name}", image) for image in images or [""]]
    return found


def service_refs(image: str) -> list[str]:
    """What ci_service.sh would pull for ``image``, in order: its own answer,
    so an edit to its registries is read too."""
    asked = subprocess.run(
        ["bash", str(CI_SERVICE), "--refs", image], capture_output=True, text=True
    )
    assert asked.returncode == 0, asked.stderr.strip()
    return asked.stdout.split()


@pytest.mark.parametrize(
    ("image", "registry"),
    [
        ("postgres:16", "docker.io"),
        ("library/postgres:16", "docker.io"),
        ("docker.io/library/postgres:16", "docker.io"),
        ("index.docker.io/library/postgres:16", "index.docker.io"),
        ("bitnami/postgresql:16", "docker.io"),
        ("postgres@sha256:" + "0" * 64, "docker.io"),
        (ECR_POSTGRES, "public.ecr.aws"),
        ("mirror.gcr.io/library/postgres:16", "mirror.gcr.io"),
        ("ghcr.io/owner/image:1", "ghcr.io"),
        ("localhost/image", "localhost"),
        ("localhost:5000/image", "localhost:5000"),
        ("Registry/image", "registry"),
    ],
)
def test_registry_resolution_follows_docker(image, registry):
    assert registry_of(image) == registry


def test_image_walk_reads_every_form_a_workflow_can_pull():
    doc = {
        "jobs": {
            "a": {"container": "alpine:3", "steps": [{"uses": "docker://busybox"}]},
            "b": {"container": {"image": "ghcr.io/o/i"}, "services": {"db": {"image": "redis"}}},
        }
    }
    assert workflow_images(doc) == [
        ("a.container", "alpine:3"),
        ("a.steps[0]", "busybox"),
        ("b.container", "ghcr.io/o/i"),
        ("b.services.db", "redis"),
    ]


def test_asked_image_walk_reads_every_spelling_of_the_step():
    """An image the walk misses is one the Docker Hub check passes unread."""
    runs = [
        "bash scripts/ci_service.sh --image postgres:16 --name db",
        "bash scripts/ci_service.sh \\\n  --image redis:7 --name r  # --image not:this",
        "bash scripts/ci_service.sh --image ${{ matrix.image }} --name m",
        "bash scripts/ci_service.sh --name none",
        "docker logs postgres",
    ]
    doc = {"jobs": {"a": {"steps": [{"run": run} for run in runs]}}}
    where = "a.ci_service.sh"
    assert asked_images(doc) == [
        (where, "postgres:16"),
        (where, "redis:7"),
        (where, "$EXPR"),
        (where, ""),
    ]


@pytest.mark.parametrize("image", ["", "$EXPR", "docker.io/library/postgres:16", "bitnami/x:1"])
def test_service_script_refuses_an_image_it_has_no_registry_for(image):
    with pytest.raises(AssertionError, match="ci_service: "):
        service_refs(image)


ALL_WORKFLOWS = sorted([*WORKFLOWS.glob("*.yml"), *WORKFLOWS.glob("*.yaml")])


@pytest.mark.parametrize("workflow", ALL_WORKFLOWS, ids=[w.name for w in ALL_WORKFLOWS])
def test_no_workflow_image_resolves_to_docker_hub(workflow):
    """When auth.docker.io fails, every pull from Docker Hub fails, and main
    goes red with no code at fault: 2026-09-18 and 2026-12-16 (#220). An
    image must name a registry Docker Hub's outages do not reach, whether a
    workflow names it or ci_service.sh would pull it (#249). Globbed, so a new
    workflow is covered without an edit here."""
    doc = load(workflow)
    pulled = workflow_images(doc)
    for where, image in asked_images(doc):
        pulled += [(where, ref) for ref in service_refs(image)]
    for where, image in pulled:
        assert "${{" not in image, f"{workflow.name}:{where} pulls an image this test cannot read"
        assert registry_of(image) not in DOCKER_HUB, f"{workflow.name}:{where} pulls {image}"


@pytest.mark.parametrize("job_name", ["test", "migrations"])
def test_database_jobs_start_postgres_16_with_a_fallback(ci, job_name):
    """Not vacuous: the walk above finds both steps. Two registries, since
    each refuses pulls of its own: ECR Public caps them by source IP, which
    GitHub's runners share, and mirror.gcr.io is a cache of Docker Hub (#249).
    No `services:` beside the step: it would pull from one registry again."""
    job = ci["jobs"][job_name]
    assert "services" not in job
    assert dict(asked_images(ci))[f"{job_name}.{CI_SERVICE.name}"] == "postgres:16"
    assert [registry_of(ref) for ref in service_refs("postgres:16")] == [
        "mirror.gcr.io",
        "public.ecr.aws",
    ]


SERVICE_MARK = "# init-project-fastapi-ci-service"


def service_version(text: str) -> int:
    found = re.search(rf"(?m)^{SERVICE_MARK}: version (\d+)$", text)
    assert found, "ci_service.sh has lost its version line"
    return int(found[1])


def test_ci_service_is_the_skills_own_and_current():
    """Never edited here: the next copy would drop the edit. Its header holds
    its own sha256, taken with that field zeroed, so an edit fails in CI too,
    where skills-vendor/ isn't checked out. A copy older than the vendored one
    only warns: a skills bump's own PR must stay green (#249). Ported from
    init-project-fastapi's test-ci-workflow.py."""
    text = CI_SERVICE.read_text()
    line = re.compile(rf"(?m)^({SERVICE_MARK}-sha256: )(.*)$")
    recorded = line.search(text)
    zeroed = line.sub(rf"\g<1>{'0' * 64}", text)
    assert recorded and recorded[2] == hashlib.sha256(zeroed.encode()).hexdigest(), (
        "scripts/ci_service.sh was edited by hand: copy it again from init-project-fastapi's "
        "assets/, and raise the change on gregoryfoster/skills"
    )
    if not CI_SERVICE_ASSET.is_file():
        return  # CI checks out no submodule; the sha256 above is the check there
    mine, theirs = service_version(text), service_version(CI_SERVICE_ASSET.read_text())
    if theirs > mine:
        warnings.warn(
            f"scripts/ci_service.sh is version {mine}, the vendored skill's is {theirs}: "
            f"cp {CI_SERVICE_ASSET.relative_to(REPO_ROOT)} scripts/ci_service.sh",
            stacklevel=1,
        )


def test_test_job_checks_out_full_history_and_tags(ci):
    """`tests/ci/test_release_tags.py` needs tags and history to mean anything.

    actions/checkout defaults to `fetch-depth: 1`, which fetches no tags and no
    parent commit. Under that default the tag gate finds no tag, finds no
    `HEAD~1` to compare against, and reports green — a gate that has quietly
    stopped being one, with nothing in the log to notice. The test itself
    refuses a shallow checkout rather than passing vacuously; this asserts the
    workflow keeps handing it a checkout it can accept.
    """
    checkouts = [
        step
        for step in steps(ci["jobs"]["test"])
        if str(step.get("uses", "")).startswith("actions/checkout")
    ]
    assert checkouts, "the test job has no actions/checkout step"
    assert all(step.get("with", {}).get("fetch-depth") == 0 for step in checkouts), (
        "the test job must check out with fetch-depth: 0 — tests/ci/test_release_tags.py "
        "needs full history and tags to distinguish an untagged release from a shallow clone"
    )


def audit_directories(doc: dict) -> set[str]:
    """The tables the audit matrix covers, in `working-directory` form."""
    return set(doc["jobs"]["audit"]["strategy"]["matrix"]["directory"])


def audit_run_steps(doc: dict) -> list[dict]:
    """Every `uv audit` step in the audit job. The one selector both the
    directory and the flag checks use, so neither can see a step the other
    skips."""
    return [
        step for step in steps(doc["jobs"]["audit"]) if step.get("run", "").startswith("uv audit")
    ]


def audit_steps(doc: dict) -> list[list[str]]:
    """Every `uv audit` step in the audit job, split into shell words."""
    return [shlex.split(step["run"]) for step in audit_run_steps(doc)]


def test_audit_workflow_exists():
    """Nothing else checks the lock against advisories. Dependabot's version
    updates cover direct dependencies only; starlette 1.0.0 sat in the lock
    with five open advisories, invisible to every gate (#103)."""
    assert AUDIT.is_file(), "no .github/workflows/audit.yml — the lock is never audited"


def test_audit_fires_on_a_schedule_as_well_as_on_change(audit):
    """Advisories publish independently of commits. A gate that only runs on
    push reports a new one on whichever unrelated commit lands next — or, on
    a quiet repo, never."""
    on = triggers(audit)
    assert "main" in on["push"]["branches"]
    assert "main" in on["pull_request"]["branches"]
    assert on["schedule"] and all(entry.get("cron") for entry in on["schedule"])
    assert "workflow_dispatch" in on


def test_audit_covers_every_dependency_table(audit):
    """Derived from TABLES, so a table added there without an audit fails
    here. The SDK's lock is what its own CI and tests install."""
    expected = {
        "." if path.parent == REPO_ROOT else path.parent.relative_to(REPO_ROOT).as_posix()
        for path in TABLES.values()
    }
    assert audit_directories(audit) == expected


def test_audit_runs_in_each_matrix_directory(audit):
    """A matrix whose step ignores `matrix.directory` audits the root twice."""
    runs = audit_run_steps(audit)
    assert runs and all(step.get("working-directory") == "${{ matrix.directory }}" for step in runs)


def test_one_table_failing_does_not_cancel_the_other(audit):
    """fail-fast would cancel the SDK's audit the moment the service's goes
    red, and the run would report one table's advisories instead of both."""
    assert audit["jobs"]["audit"]["strategy"]["fail-fast"] is False


def test_audit_reads_the_committed_lock(audit):
    """`--locked` audits what is deployed. Without it uv re-resolves first and
    can audit a lock nobody committed — a green run about the wrong versions."""
    commands = audit_steps(audit)
    assert commands, "the audit job never runs `uv audit`"
    assert all("--locked" in tokens for tokens in commands)


def test_audit_does_not_exclude_the_dev_group(audit):
    """Dev tools run on this VM and in CI. virtualenv (via pre-commit) carried
    four advisories in the first audit — eight OSV entries, each GHSA also
    filed as PYSEC (#103); excluding the group hides them."""
    excluding = {"--no-dev", "--no-default-groups", "--only-dev", "--only-group", "--no-group"}
    for tokens in audit_steps(audit):
        assert not excluding & set(tokens), " ".join(tokens)


def test_audit_takes_read_only_permissions(audit):
    assert audit["permissions"] == {"contents": "read"}


def canary_steps(doc: dict) -> list[dict]:
    """The canary job's `uv audit --script` steps."""
    return [
        step
        for step in steps(doc["jobs"].get("canary", {}))
        if CANARY_STEP_PATTERN in step.get("run", "")
    ]


def canary_script(doc: dict) -> Path:
    """The PEP 723 script the canary audits, as the workflow names it."""
    for step in canary_steps(doc):
        for line in step["run"].splitlines():
            words = shlex.split(line)
            if words[:3] == ["uv", "audit", "--script"]:
                return REPO_ROOT / words[3]
    raise AssertionError(f"no `{CANARY_STEP_PATTERN} <path>` line in the canary job")


def test_audit_has_a_canary_proving_it_can_still_fail(audit):
    """`uv audit` is a preview feature on an unpinned uv. A release that
    changed its exit status, or an OSV lookup failing quietly, would leave
    every run green — a gate that has stopped being one with nothing in the
    log to say so (#27, #50). The canary audits a pin with known advisories
    and must see them (CR 1, #103)."""
    assert canary_steps(audit), "no canary job running `uv audit --script`"


def test_canary_passes_only_on_exit_status_one(audit):
    """uv audit exits 1 on findings and 2 on a service or resolution error.
    A canary satisfied by any non-zero status would read an OSV outage as
    the gate working."""
    runs = "\n".join(step["run"] for step in canary_steps(audit))
    assert '"$rc" -eq 1' in runs


def test_canary_script_pins_a_version_with_known_advisories(audit):
    """An unpinned canary resolves to the latest release, which is exactly
    the version expected to be clean."""
    script = canary_script(audit)
    assert script.is_file(), f"{script} is missing"
    block = re.search(r"^# /// script\n(.*?)^# ///$", script.read_text(), re.S | re.M)
    assert block, f"{script.name} carries no PEP 723 metadata block"
    metadata = tomllib.loads(
        "\n".join(line.removeprefix("#").removeprefix(" ") for line in block[1].splitlines())
    )
    assert metadata["dependencies"] and all("==" in dep for dep in metadata["dependencies"])


def test_no_audit_job_or_step_is_advisory(audit):
    """`continue-on-error` is the one-line edit that turns the audit and its
    canary into reports nobody has to read: every other assertion here still
    passes, and the run goes green over findings (CR 9, #103)."""
    for name, job in audit["jobs"].items():
        assert "continue-on-error" not in job, f"audit.yml:{name} is advisory"
        for step in steps(job):
            assert "continue-on-error" not in step, f"audit.yml:{name} has an advisory step"


# --- The audit's path filter (#163) --------------------------------------------
#
# Push and pull_request run the audit only when something it reads changed;
# the schedule runs it daily whatever changed, and is what reports a newly
# published advisory (the header's point). What `uv audit --locked` reads was
# measured, not reasoned: strace over both matrix directories (2026-12-16,
# uv 0.11) showed each directory's pyproject.toml, uv.lock, uv.toml,
# .python-version(s), and the pyproject.toml / uv.toml of every directory
# above it (workspace discovery: the SDK's audit reads the root pyproject).
# Replayed over 90 days of main: 323 of 407 pushes and 18 of 70 PRs skip,
# zero false skips.

AUDIT_INPUT_NAMES = ("pyproject.toml", "uv.lock", "uv.toml", ".python-version", ".python-versions")


def github_path_match(pattern: str, path: str) -> bool:
    """GitHub's filter glob for the two shapes audit.yml uses: a literal path,
    or `**/<literal>`, which also matches at the root (auditing-ci-cost trap
    6). Anything else fails loudly rather than being half-evaluated."""
    literal = pattern.removeprefix("**/")
    assert not set(literal) & set("*?[]!+"), f"unsupported pattern {pattern!r}"
    if pattern.startswith("**/"):
        return path == literal or path.endswith("/" + literal)
    return path == pattern


def audit_paths(doc: dict, event_name: str) -> list[str]:
    return triggers(doc)[event_name].get("paths", [])


def audit_inputs(doc: dict) -> set[str]:
    """Every file uv audit or this workflow reads, as repo paths, whether or
    not it exists today: each input name in each audited directory and every
    directory above it, the workflow and the canary's script."""
    inputs = {".github/workflows/audit.yml", canary_script(doc).relative_to(REPO_ROOT).as_posix()}
    for directory in audit_directories(doc):
        parts = [] if directory == "." else directory.split("/")
        for depth in range(len(parts) + 1):
            prefix = "/".join(parts[:depth])
            inputs |= {f"{prefix}/{name}" if prefix else name for name in AUDIT_INPUT_NAMES}
    return inputs


@pytest.mark.parametrize("event_name", ["push", "pull_request"])
def test_audit_runs_on_change_only_when_an_input_changed(audit, event_name):
    assert audit_paths(audit, event_name), f"audit.yml's {event_name} has no paths filter"


def test_audit_filters_push_and_pull_request_identically(audit):
    """Two copies of one list drift; a PR that ran the audit must not merge
    into a push that skips it, or the reverse."""
    assert audit_paths(audit, "push") == audit_paths(audit, "pull_request")


def test_audit_schedule_and_dispatch_ignore_the_filter(audit):
    """A filter on the schedule would silence the one run that finds an
    advisory published with no commit behind it."""
    on = triggers(audit)
    assert "paths" not in (on.get("workflow_dispatch") or {})
    assert all(set(entry) == {"cron"} for entry in on["schedule"])


def test_audit_filter_matches_every_input(audit):
    """Zero false skips: no change to a file the audit reads may skip it."""
    patterns = audit_paths(audit, "push")
    missed = sorted(
        path
        for path in audit_inputs(audit)
        if not any(github_path_match(p, path) for p in patterns)
    )
    assert not missed, f"audit.yml's paths filter skips a change to {missed}"


def test_audit_filter_skips_ordinary_code(audit):
    """The filter must filter: a source or docs change skips the audit."""
    patterns = audit_paths(audit, "push")
    for path in ("src/api/main.py", "docs/ARCHITECTURE.md", ".github/workflows/ci.yml"):
        assert not any(github_path_match(p, path) for p in patterns), path


def test_path_matcher_follows_github():
    assert github_path_match("**/uv.lock", "uv.lock")
    assert github_path_match("**/uv.lock", "clients/python/uv.lock")
    assert not github_path_match("**/uv.lock", "clients/python/uv.lock.bak")
    assert not github_path_match("**/uv.lock", "notuv.lock")
    assert github_path_match(".github/audit-canary.py", ".github/audit-canary.py")
    with pytest.raises(AssertionError):
        github_path_match("clients/**", "clients/python/uv.lock")


# --- The local-gate attestation (#182, gregoryfoster/skills#688) -----------
#
# shipping-work's push.sh posts the commit status `gate/local` = success on a
# SHA whose tree passed the local gate. ci.yml reads it in a small `merge-check`
# job and skips the `test` job for that commit, at job level so its Postgres
# container never starts. The cases below are the contract: an attested push
# or a person's PR skips; a schedule, a manual run, a tag, a bot's PR, a
# fork's PR and a failed read never do.

STATUS_FUNCTIONS = ("success()", "failure()", "always()", "cancelled()")
_STRING = re.compile(r"('(?:[^']|'')*')")
_PATH = re.compile(r"\b[A-Za-z_][\w-]*(?:\.[\w-]+)+")


def _unwrap(expression: str) -> str:
    expression = expression.strip()
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2]
    return expression


def evaluate_if(expression: str, context: dict, *, upstream_ok: bool = True) -> bool:
    """Evaluate a GitHub Actions `if:` against a flat context, as Python.

    Covers what ci.yml's conditions use: property paths (an unset one is
    null, as on GitHub), '...' literals, ==, !=, !, &&, ||, startsWith() and
    the status functions. An `if:` naming no status function gets GitHub's
    implicit success() in front. A test of the YAML text would pass a
    condition with a clause in the wrong branch of an ||; this asks the
    condition the questions the brief asks of it.
    """
    expression = _unwrap(expression)
    if not any(fn in expression for fn in STATUS_FUNCTIONS):
        expression = f"success() && ({expression})"
    return bool(evaluate(expression, context, upstream_ok=upstream_ok))


def evaluate(expression: str, context: dict, *, upstream_ok: bool = True):
    """The value of a GitHub Actions expression, not just its truth.

    Python's `and`/`or` return an operand, as GitHub's `&&`/`||` do, so
    `github.head_ref || github.sha` yields the SHA when head_ref is ''.
    """
    expression = _unwrap(expression)
    parts = []
    for i, part in enumerate(_STRING.split(expression)):
        if i % 2:
            parts.append(repr(part[1:-1].replace("''", "'")))
            continue
        part = _PATH.sub(lambda m: f"_get({m.group(0)!r})", part)
        part = part.replace("||", " or ").replace("&&", " and ")
        part = part.replace("!=", "\0").replace("!", " not ").replace("\0", "!=")
        parts.append(part)
    namespace = {
        "_get": context.get,
        "startsWith": lambda s, prefix: (s or "").lower().startswith(prefix.lower()),
        "success": lambda: upstream_ok,
        "failure": lambda: not upstream_ok,
        "always": lambda: True,
        "cancelled": lambda: False,
    }
    return eval("".join(parts).replace("\n", " "), {"__builtins__": {}}, namespace)


def as_github_string(value) -> str:
    """GitHub's string coercion: null is '', booleans are lowercase."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def render(template: str, context: dict) -> str:
    """A string with `${{ … }}` interpolations, as GitHub renders it."""
    return re.sub(
        r"\$\{\{(.*?)\}\}",
        lambda m: as_github_string(evaluate(m.group(1), context)),
        template,
    )


REPO = "CannObserv/notifier"


def event(
    name: str,
    *,
    attested: bool,
    tested: str | None = None,
    ref: str = "refs/heads/main",
    **pr,
) -> dict:
    """The context a run sees, with the merge-check job's outputs. `tested` is
    unset (None) unless the tested-tree rule ran, which it does on a push."""
    context = {
        "github.event_name": name,
        "github.ref": ref,
        "github.repository": REPO,
        "needs.merge-check.outputs.attested": "yes" if attested else "no",
        "needs.merge-check.outputs.tested": tested,
    }
    if name == "pull_request":
        context["github.event.pull_request.user.type"] = pr.get("user_type", "User")
        context["github.event.pull_request.head.repo.full_name"] = pr.get("head_repo", REPO)
    return context


HEAVY_TIER_CASES = {
    "attested push to main skips": (event("push", attested=True), False),
    "unattested push to main runs": (event("push", attested=False), True),
    "attested PR from a person skips": (event("pull_request", attested=True), False),
    "unattested PR runs": (event("pull_request", attested=False), True),
    "bot PR runs even if attested": (
        event("pull_request", attested=True, user_type="Bot"),
        True,
    ),
    "fork PR runs even if attested": (
        event("pull_request", attested=True, head_repo="someone/notifier"),
        True,
    ),
    "schedule runs even if attested": (event("schedule", attested=True), True),
    "manual run runs even if attested": (event("workflow_dispatch", attested=True), True),
    "tag push runs even if attested": (
        event("push", attested=True, ref="refs/tags/v0.4.0"),
        True,
    ),
}


@pytest.fixture(scope="module")
def gate_job(ci) -> dict:
    assert GATE_JOB in ci["jobs"], "ci.yml has no merge-check job (#182, #228)"
    return ci["jobs"][GATE_JOB]


def test_evaluator_reads_the_upstream_reference_condition():
    """The evaluator itself, against upstream's step-level condition
    (shipping-work references/attestation.md), so a green table below means
    the condition is right, not that the evaluator says yes to everything."""
    upstream = """steps.attest.outputs.attested != 'yes'
      || (github.event_name != 'push' && github.event_name != 'pull_request')
      || startsWith(github.ref, 'refs/tags/')
      || (github.event_name == 'pull_request'
          && (github.event.pull_request.user.type == 'Bot'
              || github.event.pull_request.head.repo.full_name != github.repository))"""
    upstream = upstream.replace("steps.attest", "needs.merge-check")
    for case, (context, runs) in HEAVY_TIER_CASES.items():
        assert evaluate_if(upstream, context) is runs, case


def test_ci_runs_on_a_daily_schedule_off_the_audit_minute(ci, audit):
    """A directly shipped, attested commit gets no clean-runner test run from
    its push. The schedule is the one it gets: daily, always the full tier.
    Off the hour, where GitHub queues scheduled runs late or drops them, and
    off audit.yml's minute so the two don't contend for one runner slot."""
    crons = [entry["cron"] for entry in triggers(ci).get("schedule", [])]
    assert crons, "ci.yml has no schedule: an attested push to main is never re-tested"
    audit_crons = {entry["cron"] for entry in triggers(audit)["schedule"]}
    for cron in crons:
        minute, hour, day, month, weekday = cron.split()
        assert (day, month, weekday) == ("*", "*", "*"), f"{cron!r} is not daily"
        assert minute.isdigit() and hour.isdigit(), f"{cron!r} runs more than once a day"
        assert int(minute) % 15, f"{cron!r} is on a quarter hour, where runs queue late"
        assert cron not in audit_crons, f"{cron!r} is audit.yml's schedule"


def test_gate_job_stays_light(gate_job):
    """No uv, no service: a status read, and on a push a depth-2 checkout and
    ci_tested.sh's few API calls, so the jobs that wait on it wait seconds.
    That is also why python_jobs() may exempt it. The checkout is the
    tested-tree rule's only and runs on a push alone: no other event has a
    merge commit to read (#163)."""
    assert "services" not in gate_job
    for step in steps(gate_job):
        assert "uv " not in step.get("run", "")
        if "uses" in step:
            assert step["uses"].startswith("actions/checkout@"), f"merge-check runs {step['uses']}"
            assert step.get("if") == PUSH_ONLY
            assert step.get("with") == {"fetch-depth": 2}, (
                "the rule reads the commit and both parents"
            )


def test_gate_reads_the_combined_status_of_the_head_commit(gate_job):
    """The combined status keeps each context's latest state; /statuses lists
    every one ever posted. On pull_request, github.sha is the merge commit,
    which nobody gated: the PR's head is what push.sh attested."""
    reads = [step for step in steps(gate_job) if ATTEST_CONTEXT in step.get("run", "")]
    assert len(reads) == 1, "merge-check needs exactly one step reading gate/local"
    step = reads[0]
    assert step.get("name"), "unnamed, the Actions UI labels it with the script's first line"
    assert step["env"]["HEAD"] == "${{ github.event.pull_request.head.sha || github.sha }}"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "/commits/$HEAD/status" in step["run"]
    assert "per_page=100" in step["run"]
    assert '"success"' in step["run"]
    assert "attested=" in step["run"] and "GITHUB_OUTPUT" in step["run"]
    assert gate_job["outputs"]["attested"] == f"${{{{ steps.{step['id']}.outputs.attested }}}}"


def test_test_job_waits_on_the_gate(ci):
    assert ci["jobs"]["test"].get("needs") in (GATE_JOB, [GATE_JOB])


@pytest.mark.parametrize("case", HEAVY_TIER_CASES)
def test_test_job_skips_only_an_attested_push_or_persons_pr(ci, case):
    """Job level, not step level: the brief measured ~21s of the test job's
    ~62s as container init, which a skipped step still pays."""
    context, runs = HEAVY_TIER_CASES[case]
    assert evaluate_if(ci["jobs"]["test"]["if"], context) is runs, case


def test_job_conditions_fold_to_one_line(ci):
    """A more-indented continuation inside `>-` keeps its newline, and a
    condition carrying one has misbehaved silently before (auditing-ci-cost
    references/traps.md #7). The parsed value is what GitHub evaluates."""
    for name, job in ci["jobs"].items():
        assert "\n" not in job.get("if", ""), f"{name}'s if: parses across lines"


def test_a_failed_status_read_runs_the_suite(ci):
    """A refused read fails the merge-check job, which is loud. It must not also
    skip the suite: without a status check function in the `if:`, GitHub's
    implicit success() would skip `test` whenever `merge-check` failed."""
    context = event("push", attested=False)
    context["needs.merge-check.outputs.attested"] = None
    assert evaluate_if(ci["jobs"]["test"]["if"], context, upstream_ok=False)


@pytest.mark.parametrize("case", HEAVY_TIER_CASES)
def test_migrations_never_skips_on_attestation(ci, case):
    """migrations is the one check the local gate never makes: shipping-work's
    gate runs ruff and pytest, and conftest builds schema with create_all, so
    `alembic upgrade head` and `alembic check` run only here. Skipping it on
    an attested head would leave a broken chain to surface on deploy, which
    is what the job exists to prevent. `gate/local` is trust; only a CI pass
    of the same tree (the tested-tree rule, below) may skip it (#163)."""
    context, _ = HEAVY_TIER_CASES[case]
    assert evaluate_if(ci["jobs"]["migrations"]["if"], context), case


# --- The tested-tree rule (#163, gregoryfoster/skills#537 step 11) -----------
#
# A merge commit whose tree a passing pull_request run already tested skips
# `test` and `migrations` on its push run. The rule is a step of the one gate
# job, `merge-check`, which also reads `gate/local` and so runs on every
# event (#228); init-project-fastapi's template runs it on a push alone. The
# reader is scripts/ci_tested.sh, copied verbatim from the vendored asset and
# run with its default gate, `merge-check`. It accepts a PR run only if every
# job but the gate succeeded, so an attested PR (its `test` skipped) never
# counts, and its merge commit runs in full: the clean-runner run #182 relies
# on.

PUSH_ONLY = "github.event_name == 'push'"
CI_TESTED = REPO_ROOT / "scripts" / "ci_tested.sh"
CI_TESTED_ASSET = (
    REPO_ROOT / "skills-vendor/gregoryfoster-skills/skills/init-project-fastapi/assets/ci_tested.sh"
)
VERIFY_CI = REPO_ROOT / "skills/coordinating-epics/scripts/_verify_ci.py"

TESTED_TREE_CASES = {
    "tested merge commit skips": (event("push", attested=False, tested="true"), False),
    "untested push runs": (event("push", attested=False, tested="false"), True),
    "a rule that never wrote runs": (event("push", attested=False, tested=None), True),
    "a tested tree outranks every run-anyway clause": (
        event("pull_request", attested=False, tested="true", user_type="Bot"),
        False,
    ),
}


def rule_step(gate_job: dict) -> dict:
    found = [s for s in steps(gate_job) if "ci_tested.sh" in s.get("run", "")]
    assert len(found) == 1, "merge-check needs exactly one step running scripts/ci_tested.sh"
    return found[0]


@pytest.mark.parametrize("job_name", ["test", "migrations"])
@pytest.mark.parametrize("case", TESTED_TREE_CASES)
def test_a_tested_tree_skips_test_and_migrations(ci, job_name, case):
    context, runs = TESTED_TREE_CASES[case]
    assert evaluate_if(ci["jobs"][job_name]["if"], context) is runs, case


@pytest.mark.parametrize("job_name", ["test", "migrations"])
def test_jobs_behind_the_rule_wait_on_the_gate(ci, job_name):
    assert ci["jobs"][job_name].get("needs") in (GATE_JOB, [GATE_JOB])


def test_a_failed_gate_runs_migrations(ci):
    """merge-check failing (a refused status read, a broken rule) leaves its
    outputs unset. Without `!cancelled()` GitHub's implicit success() would
    skip migrations whenever merge-check failed."""
    context = event("push", attested=False)
    context["needs.merge-check.outputs.attested"] = None
    assert evaluate_if(ci["jobs"]["migrations"]["if"], context, upstream_ok=False)


def test_gate_exports_the_rule_verdict(gate_job):
    step = rule_step(gate_job)
    assert step.get("id"), "unnamed outputs cannot be read"
    assert gate_job["outputs"]["tested"] == f"${{{{ steps.{step['id']}.outputs.tested }}}}"


def test_the_rule_runs_on_a_push_alone(gate_job):
    """Only a push has a merge commit to read. On a PR, a schedule or a
    dispatch `tested` stays unset and everything runs."""
    assert rule_step(gate_job).get("if") == PUSH_ONLY


def test_the_rule_runs_after_the_status_read(gate_job):
    """A refused status read fails merge-check before the rule writes anything,
    so `tested` stays unset and the jobs run: fail open."""
    names = [s.get("id") for s in steps(gate_job)]
    assert names.index("read") < names.index(rule_step(gate_job)["id"])


def test_the_rule_reads_with_the_job_token_from_env(gate_job):
    """ci_tested.sh sends CI_TESTED_TOKEN from a file, never argv."""
    step = rule_step(gate_job)
    assert step["env"] == {"CI_TESTED_TOKEN": "${{ github.token }}"}
    assert "github.token" not in step["run"]


STUB_RULE = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$GITHUB_WORKSPACE/args"
[ "{code}" = 0 ] && echo '{{"id":1,"html_url":"https://example.invalid/run/1","tree":"t"}}'
exit {code}
"""


@pytest.mark.parametrize(("code", "tested"), [(0, "true"), (1, "false"), (2, "false")])
def test_the_rule_step_skips_only_on_a_clean_tested(gate_job, tmp_path, code, tested):
    """Run the step's own script under GitHub's bash flags against a stub
    ci_tested.sh: exit 0 alone sets `tested=true`; 1 (not tested) and 2 (no
    usable answer) both run in full."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "ci_tested.sh").write_text(STUB_RULE.format(code=code))
    output = tmp_path / "output"
    output.touch()
    env = {
        "PATH": "/usr/bin:/bin",
        "GITHUB_WORKSPACE": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_SHA": "f" * 40,
    }
    script = rule_step(gate_job)["run"]
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert output.read_text().splitlines() == [f"tested={tested}"]
    assert (tmp_path / "args").read_text().split() == ["f" * 40]


def test_test_job_states_the_tree_it_tests(ci):
    """The evidence ci_tested.sh reads from a PR run: a step named exactly
    `tested tree <tree sha>`, after the checkout whose tree it names. On a
    pull_request that is GitHub's merge of the head into the base."""
    job_steps = steps(ci["jobs"]["test"])
    named = [
        i for i, s in enumerate(job_steps) if str(s.get("name", "")).startswith("tested tree ")
    ]
    assert len(named) == 1, "test needs one step named `tested tree ${{ … }}`"
    reader_id = re.fullmatch(
        r"tested tree \$\{\{ steps\.([\w-]+)\.outputs\.sha \}\}", job_steps[named[0]]["name"]
    )
    assert reader_id, job_steps[named[0]]["name"]
    reader = [i for i, s in enumerate(job_steps) if s.get("id") == reader_id[1]]
    assert reader and "git rev-parse 'HEAD^{tree}'" in job_steps[reader[0]]["run"]
    checkout = next(
        i for i, s in enumerate(job_steps) if str(s.get("uses", "")).startswith("actions/checkout")
    )
    assert checkout < reader[0] < named[0]


def test_tree_step_prefix_is_the_readers(ci):
    """The step name and ci_tested.sh's TREE_STEP must agree, or no PR run
    ever counts and every merge commit runs in full, silently."""
    assert 'TREE_STEP="tested tree"' in CI_TESTED.read_text()


def test_ci_tested_is_the_vendored_asset_verbatim():
    """Copied, not adapted: the coordinator's verify-ci.sh reads skips by the
    same rule, so a local edit would make the two disagree on a skipped
    merge commit. The gate's name is a flag, not an edit."""
    if not CI_TESTED_ASSET.is_file():
        pytest.skip("skills-vendor/ not checked out")
    assert CI_TESTED.read_bytes() == CI_TESTED_ASSET.read_bytes(), (
        "scripts/ci_tested.sh has drifted from init-project-fastapi/assets/ci_tested.sh"
    )


def test_ci_tested_is_executable():
    assert os.access(CI_TESTED, os.X_OK)


def test_the_coordinator_reads_the_skip_as_a_gate(ci):
    """verify-ci.sh calls a job skipped on evidence a pass only when its `if:`
    reads a gate's output negated, with the gate in its needs. Asked of the
    coordinator's own parser, not restated here."""
    if not VERIFY_CI.is_file():
        pytest.skip("skills-vendor/ not checked out")
    spec = importlib.util.spec_from_file_location("_verify_ci", VERIFY_CI)
    verify_ci = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify_ci)
    gated, readers, _ = verify_ci.gates(ci)
    assert gated == {"test": {GATE_JOB}, "migrations": {GATE_JOB}}
    assert readers == {"test", "migrations"}


# --- One gate, as the deploy core reads it (#228) -----------------------------
#
# deploying-releases' core (version 2) reads a push run's jobs three ways: the
# gate `merge-check` passed and every other job skipped is a tested tree, its
# evidence read again from the PR run; no job skipped is an ordinary pass; any
# mix is "partly", never a pass. The gate's name is fixed in the core
# (`GATE_JOB=merge-check`), not a knob. So the attestation read and the rule
# live in one job of that name: a second gate job would make every push run a
# mix one way or the other. The core's own jq is run below, taken from the
# vendored deploy.sh, over the jobs a run of this ci.yml reports.

DEPLOY_CORE = (
    REPO_ROOT / "skills-vendor/gregoryfoster-skills/skills/deploying-releases/assets/deploy.sh"
)
TREE = "c" * 40


def core_programs() -> dict[str, str]:
    """The core's jq programs, verbatim from deploy.sh: its skip classifier,
    its list of jobs that did not pass, and its PR-run evidence verdict."""
    if not DEPLOY_CORE.is_file():
        pytest.skip("skills-vendor/ not checked out")
    if not shutil.which("jq"):
        pytest.skip("jq is not installed")
    text = DEPLOY_CORE.read_text()
    found = {
        "skipped": re.search(
            r"""skipped="\$\(jq -r --arg gate "\$GATE_JOB" '(.*?)' <<<"\$jobs"\)\"""",
            text,
            re.S,
        ),
        "problems": re.search(r"""problems="\$\(jq -r '(.*?)' <<<"\$jobs"\)\"""", text, re.S),
        "tree": re.search(r"^TREE_VERDICT='(.*?)'$", text, re.S | re.M),
    }
    missing = [k for k, m in found.items() if not m]
    assert not missing, f"deploy.sh's ci_gate changed shape: {missing} not found"
    return {k: m[1] for k, m in found.items()}


def jq(program: str, data: dict, *args: str) -> str:
    done = subprocess.run(
        ["jq", "-r", *args, program],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def jobs_of_a_run(ci: dict, context: dict, *, gate_ok: bool = True) -> dict:
    """The jobs answer GitHub would give for a run of ci.yml in `context`,
    every job that runs passing: each job's `if:` decides run or skip, and
    the test job's tree step is named as it would render."""
    jobs = []
    for key, job in ci["jobs"].items():
        if key == GATE_JOB:
            conclusion = "success" if gate_ok else "failure"
        else:
            ran = evaluate_if(job["if"], context, upstream_ok=gate_ok)
            conclusion = "success" if ran else "skipped"
        names = [
            render(str(step["name"]), {"steps.tree.outputs.sha": TREE})
            for step in steps(job)
            if step.get("name") and conclusion == "success"
        ]
        jobs.append(
            {
                "name": job.get("name", key),
                "status": "completed",
                "conclusion": conclusion,
                "steps": [{"name": n} for n in names],
            }
        )
    return {"total_count": len(jobs), "jobs": jobs}


def core_reads(answer: dict) -> str:
    """ci_gate's verdict on a push run: `tested-tree <skips, sorted>` (passes once
    the evidence reads ok), `pass`, or `refused: …`. Its control flow,
    restated; its jq, its own."""
    programs = core_programs()
    skipped = jq(programs["skipped"], answer, "--arg", "gate", GATE_JOB)
    problems = jq(programs["problems"], answer)
    failed = any(j["conclusion"] == "failure" for j in answer["jobs"])
    if not failed and skipped.startswith("all "):
        return "tested-tree " + ",".join(sorted(json.loads(skipped.removeprefix("all "))))
    if skipped == "partly":
        problems += "; partly skipped"
    return f"refused: {problems}" if problems else "pass"


PUSH_RUNS = {
    "tested merge commit": (
        event("push", attested=False, tested="true"),
        True,
        "tested-tree migrations,test",
    ),
    "untested merge commit": (event("push", attested=False, tested="false"), True, "pass"),
    "a failed gate": (
        {**event("push", attested=False), "needs.merge-check.outputs.attested": None},
        False,
        "refused: merge-check (failure)",
    ),
    # Unreachable while main is PR-only (GitHub makes the merge commit; no
    # one gates it), and refused if it ever happens: fail closed, never a pass.
    "an attested push": (
        event("push", attested=True, tested="false"),
        True,
        "refused: test (skipped); partly skipped",
    ),
}


def test_no_job_is_named_attest(ci):
    """The core reads the gate by the name `merge-check` alone. A job still
    named `attest` beside it would read as a job skipped or run, and every
    push run would be partly skipped (#228)."""
    assert "attest" not in ci["jobs"]
    assert all(job.get("name") != "attest" for job in ci["jobs"].values())


def test_every_job_reports_under_the_name_its_readers_use(ci):
    """The jobs API reports `name:`, else the id. The ruleset requires `test`
    and `migrations`; the core and ci_tested.sh read `merge-check`. The gate
    carries `name:` as the template's does, so a display-name edit fails here."""
    names = {key: job.get("name", key) for key, job in ci["jobs"].items()}
    assert names == {GATE_JOB: GATE_JOB, "test": "test", "migrations": "migrations"}
    assert ci["jobs"][GATE_JOB].get("name") == GATE_JOB


def test_the_rule_runs_with_ci_tested_default_gate(gate_job):
    """No `--gate`: the job is named as ci_tested.sh's default."""
    assert f'GATE="{GATE_JOB}"' in CI_TESTED.read_text()
    assert "--gate" not in rule_step(gate_job)["run"]


def test_the_gate_is_named_as_the_deploy_core_reads():
    if not DEPLOY_CORE.is_file():
        pytest.skip("skills-vendor/ not checked out")
    assert re.findall(r"^GATE_JOB=(\S+)$", DEPLOY_CORE.read_text(), re.M) == [GATE_JOB]


@pytest.mark.parametrize("case", PUSH_RUNS)
def test_the_deploy_core_reads_each_push_run(ci, case):
    """A tested tree reads all-skipped, a full run an ordinary pass, and no
    push run of this workflow reads as a pass it isn't."""
    context, gate_ok, verdict = PUSH_RUNS[case]
    assert core_reads(jobs_of_a_run(ci, context, gate_ok=gate_ok)) == verdict


PR_RUNS = {
    "an unattested PR is the evidence": (event("pull_request", attested=False), "ok"),
    "an attested PR never is": (
        event("pull_request", attested=True),
        "jobs test (skipped)",
    ),
}


@pytest.mark.parametrize("case", PR_RUNS)
def test_the_deploy_core_reads_the_pr_run_as_evidence(ci, case):
    """The core's evidence verdict on the PR run behind a tested-tree push:
    the gate ran (success, not skipped, since it reads gate/local on every
    event), the skipped jobs are there, and the tree step names the tree."""
    context, verdict = PR_RUNS[case]
    programs = core_programs()
    answer = jobs_of_a_run(ci, context)
    args = ["--arg", "gate", GATE_JOB, "--arg", "tree", TREE]
    args += ["--argjson", "skipped", '["migrations","test"]']
    assert jq(programs["tree"], answer, *args) == verdict


@pytest.mark.parametrize("case", PR_RUNS)
def test_the_coordinator_reads_the_pr_run_as_the_core_does(ci, case):
    """verify-ci.sh's own evidence verdict agrees with the core's."""
    if not VERIFY_CI.is_file():
        pytest.skip("skills-vendor/ not checked out")
    spec = importlib.util.spec_from_file_location("_verify_ci", VERIFY_CI)
    verify_ci = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verify_ci)
    context, verdict = PR_RUNS[case]
    jobs = jobs_of_a_run(ci, context)["jobs"]
    skip = {"gate": GATE_JOB, "skipped": ["migrations", "test"]}
    assert (verify_ci.tree_verdict(jobs, skip, TREE) or "ok") == verdict


# --- Concurrency (#194) -------------------------------------------------------
#
# A concurrency group holds one running run and at most ONE pending run.
# `cancel-in-progress: false` protects only the running one: a third arrival
# cancels the pending run and takes its place. Grouped by ref, three quick
# pushes to main cost the middle commit its only CI run (f140cb2, 2026-12-03,
# cancelled with 0 jobs). So each main SHA gets its own group, and a PR keeps
# one group per branch, where superseding the older run is the point.

GROUPED_WORKFLOWS = pytest.mark.parametrize(
    "workflow", [CI, STALENESS, AUDIT], ids=["ci", "staleness", "audit"]
)
MAIN_EVENTS = ("push", "schedule", "workflow_dispatch")
SHA_A, SHA_B = "a" * 40, "b" * 40


def run_context(event_name: str, sha: str, *, head_ref: str = "") -> dict:
    """What a run's `concurrency:` sees. head_ref is '' off pull_request."""
    pr = event_name == "pull_request"
    return {
        "github.workflow": "W",
        "github.event_name": event_name,
        "github.ref": "refs/pull/7/merge" if pr else "refs/heads/main",
        "github.sha": sha,
        "github.head_ref": head_ref,
    }


def concurrency_of(workflow: Path, context: dict) -> tuple[str, bool]:
    concurrency = load(workflow)["concurrency"]
    cancels = evaluate(str(concurrency["cancel-in-progress"]), context)
    return render(concurrency["group"], context), bool(cancels)


def test_render_stringifies_as_github_does():
    """Null renders as '' and booleans lowercase, so a group's text here is
    the text GitHub would compare, not Python's 'None' or 'True'."""
    assert render("w-${{ github.head_ref }}", {}) == "w-"
    assert render("${{ github.event_name == 'push' }}", {"github.event_name": "push"}) == "true"
    assert render("${{ github.event_name == 'push' }}", {"github.event_name": "x"}) == "false"


@GROUPED_WORKFLOWS
@pytest.mark.parametrize("first", MAIN_EVENTS)
@pytest.mark.parametrize("second", MAIN_EVENTS)
def test_two_main_commits_never_share_a_concurrency_group(workflow, first, second):
    """Sharing one lets a third run replace a pending one: that commit then
    has no CI result, and on this VM main is what is deployed. The schedule
    matters as much as a push: since #182 it is an attested commit's only
    clean-runner `test`."""
    group_a, _ = concurrency_of(workflow, run_context(first, SHA_A))
    group_b, _ = concurrency_of(workflow, run_context(second, SHA_B))
    assert group_a != group_b


@GROUPED_WORKFLOWS
@pytest.mark.parametrize("event_name", MAIN_EVENTS)
def test_nothing_on_main_cancels_a_run_in_progress(workflow, event_name):
    _, cancels = concurrency_of(workflow, run_context(event_name, SHA_A))
    assert not cancels


@GROUPED_WORKFLOWS
def test_a_new_pr_push_supersedes_the_last(workflow):
    """Same branch, new head: one group, and the older run is cancelled."""
    old = concurrency_of(workflow, run_context("pull_request", SHA_A, head_ref="feature"))
    new = concurrency_of(workflow, run_context("pull_request", SHA_B, head_ref="feature"))
    assert old[0] == new[0]
    assert new[1], "a PR push must cancel its branch's run in progress"


@GROUPED_WORKFLOWS
def test_prs_on_different_branches_do_not_supersede_each_other(workflow):
    one, _ = concurrency_of(workflow, run_context("pull_request", SHA_A, head_ref="one"))
    two, _ = concurrency_of(workflow, run_context("pull_request", SHA_A, head_ref="two"))
    assert one != two
