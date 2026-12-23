"""One-off helper to create a tenant + API key.

Creates a **new** tenant, always. To attach a key to a tenant that already
exists, to revoke one, or to rotate — use ``scripts/rotate_key.py``. That
split is deliberate: a script named ``seed_tenant`` that sometimes deletes
credentials is the wrong thing to find during an incident (#62).

Usage (dev database — served by notifier-dev.service on :9001):
    . scripts/load_env.sh
    DATABASE_URL="$DEV_DATABASE_URL" \
        uv run python scripts/seed_tenant.py <name> <label> [environment]

Usage (production — deliberate, opt-in, from the live release):
    cd -P /srv/notifier/live && . scripts/load_env.sh
    NOTIFIER_ALLOW_PROD_DB=1 \
        .venv/bin/python scripts/seed_tenant.py <name> <label> [environment]

This script opens a connection through ``src.core.database``, so the guard in
``src/core/db_safety.py`` applies: seeding production requires the explicit
opt-in above. Pass it on the command line for the single invocation — never
add it to an env file.

``environment`` is ``production`` (default) or ``development``. A key minted
into ``notifier_dev`` is unknown to production, which answers it 401; a
``development`` key minted into the production database is refused there with
403 at the auth layer. Either way a key minted for a consumer's test suite
cannot reach production notifier even if it leaks into the wrong config
(issue #22, finding 3; #138).

Prints ``tenant_id``, ``key_id`` and the raw API key. **The raw key is shown
ONCE** — store it in the consumer's secrets immediately. Only the SHA-256 hash
is persisted.

The mint is recorded on the audit channel — ``journalctl -t notifier-keys``
— naming the tenant, the key id, its prefix, label and environment, and never
the raw key. stdout is left to the operator alone; see
``src/core/logging.py:configure_script_logging`` for why the two are split.

``key_id`` is what ``rotate_key.py --revoke`` takes. Minting a credential and
never printing the handle needed to retire it is what sends the next operator
to ad-hoc SQL to find it (#62).

The argv shape here is load-bearing beyond an operator's hands:
``clients/python/tests/conftest.py`` shells this script positionally and parses
its stdout. Adding a flag is fine; moving or renaming the two positional
arguments, or the ``key=value`` output lines, breaks that fixture.
"""

import asyncio
import sys

from src.core.api_keys import ENVIRONMENTS, mint
from src.core.database import get_session_factory
from src.core.logging import configure_script_logging
from src.core.models import Tenant


async def main(tenant_name: str, key_label: str, environment: str) -> None:
    factory = get_session_factory()
    async with factory() as session:
        tenant = Tenant(name=tenant_name)
        session.add(tenant)
        await session.flush()
        key, raw = await mint(session, tenant.id, key_label, environment)
        key_id = str(key.id)
        await session.commit()
        print(f"tenant_id={tenant.id}")
        print(f"key_id={key_id}")
        print(f"raw_key={raw}")
        print(f"environment={environment}")


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        print(
            "usage: seed_tenant.py <tenant_name> <key_label> [production|development]",
            file=sys.stderr,
        )
        sys.exit(2)
    env = sys.argv[3] if len(sys.argv) == 4 else "production"
    if env not in ENVIRONMENTS:
        print(f"environment must be production or development, got {env!r}", file=sys.stderr)
        sys.exit(2)
    # After the usage checks, so a mistyped invocation does not open a channel
    # it has nothing to write to. From here logs go to stderr and the mint to
    # the journal; stdout stays the four key=value lines main() prints (#67).
    configure_script_logging()
    asyncio.run(main(sys.argv[1], sys.argv[2], env))
