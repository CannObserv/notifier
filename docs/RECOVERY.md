# Recovery — the nightly backup and the restore (#245)

`notifier-backup.timer` runs `python -m src.core.backup` from the live release
at 06:17 UTC, with up to 10 minutes of jitter. It dumps the production database
`notifier`, checks the archive, creates
`gs://co-gcs-notifier-backup/<hostname>/<UTC timestamp>.dump`, and checks in to
co-status's `co-notifier-backup`. The code is `src/core/backup.py` and
`src/core/restore.py`.

An OS patch run starts the same service as its recovery point, so an extra dump
and `ok` that day are expected, and a failure then pages like any other
([os-patching.md](reference/os-patching.md)).

**What isn't backed up:** `notifier_dev` and `notifier_test` (nothing in either
needs recovering, the owner's decision of 2026-12-23), the roles (cluster state,
which no dump carries), and the Fernet key.

**The dump is sensitive.** Tenant records and dispatch content are in plaintext.
Only the backup's service account and the owner should be able to read the
bucket. Restore into a scratch database only for as long as the check takes.

## The Fernet key

Channel URLs are stored encrypted under `NOTIFIER_SECRET_KEY`. A restored
database can't send anything without that key. It is held in two places: the
owner's password manager, and `/etc/notifier/.env` on this host, which is lost
with the host. It never goes in the dump, the bucket or a run record.

**A restore isn't proven until the password manager's copy opens a restored
channel URL.** `--check-key` below does that, printing neither.

## How it holds

| Property | How |
|---|---|
| No database credential | the unit's `DynamicUser=` is `notifier_backup`; peer auth maps it to the role of that name, which holds `pg_read_all_data` and `CONNECT` on `notifier`, nothing else (`scripts/setup-backup-role.sql`) |
| No secret in the environment | `LoadCredential=` for both keys, no `EnvironmentFile=`; the job refuses a GCS key path that isn't its own credential copy |
| Verified before upload | `pg_restore --list` must show data for every table; `pg_restore --file=/dev/null` must read every block |
| Create-only | `if_generation_match=0`, and a service account with no `delete`. The bucket's lifecycle rule deletes at 30 days |
| Never blocks a migration | `pg_dump --lock-wait-timeout=30s` fails instead of queueing |
| Bounded | its own deadline (3300 s) fires before the unit's (3600 s), so a hung run still alerts; `MemoryMax=256M` against a 64 MiB measured peak |
| No row content in logs | PostgreSQL's `DETAIL:` and `CONTEXT:` text is dropped from every error |

An older dump that lacks a newer table still restores: only the backup requires
every table.

## Setting it up (once)

**1. The bucket and its service account**, on a workstation with `gcloud`:

```bash
PROJECT=co-gcs BUCKET=co-gcs-notifier-backup SA=co-notifier-backup
LOCATION=$(gcloud storage buckets describe gs://co-gcs-blobs --format='value(location)')
gcloud storage buckets create "gs://$BUCKET" --project="$PROJECT" --location="$LOCATION" \
    --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=7d
printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":30}}]}\n' > lifecycle.json
gcloud storage buckets update "gs://$BUCKET" --lifecycle-file=lifecycle.json
gcloud iam service-accounts create "$SA" --project="$PROJECT" \
    --display-name="co-notifier DB backup writer"
for role in roles/storage.objectCreator roles/storage.objectViewer; do
    gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
        --member="serviceAccount:$SA@$PROJECT.iam.gserviceaccount.com" --role="$role"
done
gcloud iam service-accounts keys create co-notifier-backup.json \
    --iam-account="$SA@$PROJECT.iam.gserviceaccount.com"
gcloud storage buckets get-iam-policy "gs://$BUCKET"     # who else can read it?
gcloud projects get-iam-policy "$PROJECT"                # project-wide storage roles reach it too
```

**2. The key**, on this host. Then delete both loose copies of the file:

```bash
sudo install -m 0400 -o root -g root co-notifier-backup.json /etc/notifier/co-notifier-backup.json
```

**3. The monitor**, on co-status: `co-notifier-backup`, tenant `co-notifier`,
created **disabled** (done, CannObserv/status#223). Its id is in
`deploy/notifier-backup.service`. The key is
the tenant's one key, `/etc/notifier/status-checkin.key`, which the drift check
already uses.

| Field | Value | Why |
|---|---|---|
| interval | 86400 s | one run a night |
| grace | 7200 s | the jitter plus the unit's one-hour timeout |
| re-alert | 86400 s | every failed night reports |
| title | `notifier backup {{ outcome }} on {{ source_host }}` | an alert always carries all three variables |
| body | `{{ error }}` | |

**4. The Postgres role**, from the primary checkout:

```bash
sudo -u postgres psql -d notifier < scripts/setup-backup-role.sql
```

Its first report row must read `t` for `login`, `inherit`, `no_password`,
`reads_all_data` and `can_connect`, and `f` for the rest. The second must be
three zeros.

## Turning it on (once)

After the deploy that installs the units. It leaves the timer off on purpose:
enabled before the steps above, it would page. The deploy suggests
`systemctl enable --now` for both new units. Ignore that: the service has no
`[Install]`, and `--now` would start a run.

```bash
sudo systemctl start notifier-backup.service
sudo journalctl -u notifier-backup -n 5 -o cat   # "backup uploaded: gs://…/<timestamp>.dump"
```

If it fails, it pages. Read the journal after each retry instead of waiting for a
page: a second failure within 12 h is recorded but not sent, whatever its cause.

**Then enable the monitor**, right after that `ok` and never before it: enabled
without one, it pages `missing`. From here each check-in must land within 26 h
of the last, so finish this section the same day.

```bash
monitor() { # <true|false>: the key goes in on stdin, never argv
  sudo sh -c 'printf "X-API-Key: "; cat /etc/notifier/status-checkin.key' |
    curl -fsS -X PATCH -H @- -H 'Content-Type: application/json' -d "{\"enabled\": $1}" \
      http://status:9000/api/v1/monitors/01MAMPEY264YH8XMDDWM6NECCQ
}
monitor true
```

**Prove the grant is create-only**, on an object of its own. Both lines must
answer 403: a success means this host could erase its own history. The object
has no `.dump` suffix, so no listing shows it, and the lifecycle rule removes it.

```bash
cd -P /srv/notifier/live && sudo env PYTHONDONTWRITEBYTECODE=1 \
  GOOGLE_APPLICATION_CREDENTIALS=/etc/notifier/co-notifier-backup.json .venv/bin/python - <<'PY'
from datetime import UTC, datetime

from google.api_core.exceptions import Forbidden
from google.cloud import storage

bucket = storage.Client().bucket("co-gcs-notifier-backup")
blob = bucket.blob(f"probe/{datetime.now(UTC):%Y%m%dT%H%M%SZ}")
blob.upload_from_string(b"probe", if_generation_match=0)
for name, act in (
    ("overwrite", lambda: blob.upload_from_string(b"again")),
    ("delete", blob.delete),
):
    try:
        act()
        print(f"{name}: ALLOWED, the grant is too wide")
    except Forbidden:
        print(f"{name}: 403, create-only holds")
PY
```

**Force a failure.** The real job, as the unit runs it, against a bucket that
doesn't exist. It must exit 1, and the alert must arrive **on both channels**:
co-status never retries an alert's notice, so look at each one.

```bash
MONITOR=$(systemctl show notifier-backup -p Environment --value | tr ' ' '\n' |
  sed -n 's/^NOTIFIER_BACKUP_MONITOR_ID=//p')
sudo systemd-run --wait --collect --pipe --expand-environment=no \
  -p DynamicUser=yes -p User=notifier_backup -p WorkingDirectory=/srv/notifier/live \
  -p LoadCredential=gcs:/etc/notifier/co-notifier-backup.json \
  -p LoadCredential=status-checkin-key:/etc/notifier/status-checkin.key \
  -E PYTHONDONTWRITEBYTECODE=1 -E NOTIFIER_BACKUP_MONITOR_ID="$MONITOR" \
  -E NOTIFIER_BACKUP_BUCKET=co-gcs-notifier-backup-does-not-exist \
  /bin/sh -c 'GOOGLE_APPLICATION_CREDENTIALS="$CREDENTIALS_DIRECTORY/gcs" exec .venv/bin/python -m src.core.backup'
```

To test the channels alone, append `--test-alert` inside the quotes: one alert,
no backup attempted. The next `ok` clears either. The same fault again within 12 h
is recorded but not sent, so do a good run between two forced failures.

**Then** clear the alert with a good run, and enable the timer:

```bash
sudo systemctl start notifier-backup.service
sudo systemctl enable --now notifier-backup.timer
systemctl list-timers notifier-backup.timer
```

## Restore

By hand, as root, from the live release. **Name the source host:** a
replacement host ships under its own name, and its newest dump is a real,
verifiable dump of the wrong database, so `--latest` needs `--prefix`.

```bash
cd -P /srv/notifier/live
R='sudo env PYTHONDONTWRITEBYTECODE=1 NOTIFIER_BACKUP_BUCKET=co-gcs-notifier-backup GOOGLE_APPLICATION_CREDENTIALS=/etc/notifier/co-notifier-backup.json .venv/bin/python -m src.core.restore'
$R --list
$R --latest --prefix notifier --download-only /root/notifier-restore   # fetch and verify, no database
```

`--object <host>/<timestamp>.dump` takes a named dump in place of `--latest`.

`--into` refuses a name without a `_test` or `_dev` suffix unless given
`--allow-production`, and refuses any database that isn't empty, whatever the
flags. It loads in one transaction and never drops anything, so a failure leaves
the target empty. It also refuses when the local `pg_restore`, or the `pg_dump`
that wrote the archive, is a newer major than the target server.

### The drill

Into a scratch database, compared with production, then dropped:

```bash
sudo -u postgres createdb notifier_restore_test
$R --latest --prefix notifier --into notifier_restore_test --run-as postgres

Q="SELECT 'head', version_num FROM alembic_version
   UNION ALL SELECT tablename || ' owner=' || tableowner,
     (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I', tablename),
       false, true, '')))[1]::text
   FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
summary() { sudo -u postgres psql -XAt -d "$1" -c "$Q"; }
diff <(summary notifier) <(summary notifier_restore_test) && echo same

$R --check-key notifier_restore_test --run-as postgres   # paste the password manager's key
```

`diff` compares the alembic head, and each table's owner and row count. Counts
can differ by what was dispatched since the dump. `--check-key` prompts without
echo and prints `pass` or `fail`.

Confirm the name before dropping it. It holds production's content:

```bash
sudo -u postgres psql -XAt -d notifier_restore_test -c 'SELECT current_database()'
sudo -u postgres dropdb notifier_restore_test
```

### A real recovery

On a replacement host, first follow
[DEPLOYMENT.md § First-time setup](DEPLOYMENT.md#first-time-setup) up to its
Postgres step. `/etc/notifier/.env` needs the Fernet key from the password
manager, and the database password you set here.

1. **Stop what touches the database.** A backup of a half-restored one would
   ship under this host's name.

   ```bash
   sudo systemctl stop notifier.service notifier-backup.timer
   ```

2. **Recreate the role and an empty database.** The dump carries neither. On a
   cluster that still has a damaged `notifier`, rename that database first
   (`ALTER DATABASE notifier RENAME TO notifier_damaged`), don't drop it.

   ```bash
   sudo -u postgres createuser notifier
   sudo -u postgres psql -c '\password notifier'     # the one in DATABASE_URL
   sudo -u postgres createdb -O notifier notifier
   sudo -u postgres psql -c 'REVOKE ALL ON DATABASE notifier FROM PUBLIC'
   ```

3. **Restore, then prove the key.** `<source>` is the host that shipped the dump.

   ```bash
   $R --latest --prefix <source> --into notifier --allow-production --run-as postgres
   $R --check-key notifier --run-as postgres
   ```

4. **Recreate the backup's role** (from a checkout), then start the service. If
   the dump's schema is behind the release, `scripts/deploy.sh` migrates it.

   ```bash
   sudo -u postgres psql -d notifier < scripts/setup-backup-role.sql
   sudo systemctl start notifier.service
   curl -sf "http://$(tailscale ip -4):9000/ready"
   sudo systemctl start notifier-backup.timer
   ```

Callers' API keys work again as they are: their hashes are in the dump.
`notifier_dev` and `notifier_test` start empty: create each one owned by
`notifier`, let the deploy migrate dev, and seed its tenant again
([COMMANDS.md](COMMANDS.md#generating-a-tenant--api-key-until-admin-ui-exists)).

## When it alerts

| Alert | What to do |
|---|---|
| `failed` | the text names the step. `bucket … not found`: the bucket, or the account's `objectViewer`. `pg_dump exited`: often a lock it wouldn't wait for after a deploy, so start the service again. A `google.auth` error: the key was revoked or rotated. `passed its 3300 s deadline`: something hung |
| `failed`, naming a variable | the unit was overridden: `NOTIFIER_BACKUP_BUCKET not set`, or `GOOGLE_APPLICATION_CREDENTIALS` points outside the unit's own credential. The run exits 2 |
| `missing` | nothing checked in. `systemctl status notifier-backup.timer`, then `sudo journalctl -u notifier-backup`. A failed start sends nothing (`243/CREDENTIALS` is the GCS key missing), and neither does a run killed at `MemoryMax=` |

`FATAL: role "notifier_backup" does not exist` is setup step 4 not run.

## Variables

The unit sets the first two, and nothing else needs any of them:

- `NOTIFIER_BACKUP_BUCKET`: the bucket. No default.
- `NOTIFIER_BACKUP_MONITOR_ID`: co-status's monitor. Never run the job by hand
  with the real id except as above: a stray `ok` hides a backup that stopped.
- `NOTIFIER_BACKUP_PREFIX`: replaces the hostname in the object's name.
- `NOTIFIER_STATUS_URL`: co-status's base URL, default `http://status:9000`.
