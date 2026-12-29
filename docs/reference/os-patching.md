# OS patching — this host's patch run (#113)

A weekly, owner-approved run under the vendored `patching-hosts` skill:
probe, recovery point, the apply in held steps, the reboot, post-boot checks.
Its procedure is the skill's `SKILL.md`; what only this host knows is the
knob, `.skills/patching-hosts`, held by `tests/deploy/test_patching_hosts_knob.py`:

- **The window is UTC**, Tue 13:00–15:30 (the owner's decision, 2026-12-25). It
  opens as the last `quiet` range ends, and overlaps the start of the day's
  traffic, so restarts go early in it. The `quiet` ranges are the callers'
  jobs whose `OnFailure=` handlers dispatch here: no caller retries for long,
  so an alert raised while the API is down is lost (#91).
- **One run a week** (`cadence weekly`), with no second window to fall back
  on. A window that opens more than six days after the last run and closes
  with no new one makes the host overdue. A week with nothing pending ends at the readings: no approval,
  no recovery point, no restart.
- **A run outside the window** adds a one-off `window` line to the working
  tree and removes it after; it is never committed.
- **The recovery point is the nightly backup** (#245). `recovery-point.sh`
  starts `notifier-backup.service`, needs that run to succeed, and reads the
  object's name from its log. The owner confirms the object is in the bucket
  (`--list` in [RECOVERY.md § Restore](../RECOVERY.md#restore)), and the bulk
  step takes its name: `--offnode-object notifier/<timestamp>.dump`. The record
  and its retention date land in `/var/backups/patching-hosts-<UTC>/`, root only.
- **If the backup can't stand in** (its last run failed, or `--dump`), the script
  dumps `notifier` into that directory instead. The owner copies it off the node
  with `ssh notifier.exe.xyz 'sudo cat <path>' > <file>` and gives the bulk step
  the copy's sha256, `--offnode-sha256`. The Fernet key never travels with it.
- **`notifier_dev` and `notifier_test` aren't captured**, by dated exceptions in
  the knob. Past its date, one is a finding and turns the local suite red.
- **Tailscale is its own held step**, scoped by
  `deploy/apt-preferences.d/tailscale.pref`; its own auto-update stays off,
  on the node and for the tailnet.

Each run's record goes on its issue; the first is #113.

## The patch-due check (#262)

Hourly, `patching-hosts-due.timer` reads the last run against the knob's
windows and checks in to co-status as `co-notifier-patch-due`
(CannObserv/status#233). It never starts a run.

| Alert | Means |
|---|---|
| `missed` | A window closed with updates or a reboot owed, and no run since |
| `no-run` | No run is on record at all, and something is owed |
| `unreadable` | A reading failed; the next hour reads again |
| `knob` | The knob's posture or windows no longer say when a run is due |
| `missing` | The check itself isn't reporting: timer, host, key or network |

**It runs the live release**, as root: the skill's scripts and the knob under
`/srv/notifier/live`, never a checkout. `build_extra` in
`scripts/deploy_hooks.sh` puts the skill in each release at the commit it pins.
So a knob change or a skills bump reaches the check only by a deploy, and the
drift check alerts when either waits over 8 h. After a rollback to a release
without the skill, the check fails until the next deploy.

**Keep the newest `/var/backups/patching-hosts-<UTC>/`**: the check dates the
last run by it. Older ones go at the end of their retention.

```bash
S=/srv/notifier/live/skills-vendor/gregoryfoster-skills/skills/patching-hosts/scripts
K=/srv/notifier/live/.skills/patching-hosts

# What it would send; sends nothing
sudo bash "$S/patch-due.sh" --host notifier --config "$K" --print
sudo journalctl -u patching-hosts-due -n 5

# Install or update the units; add --check to only compare. Never starts the timer
sudo bash "$S/install-due.sh" --host notifier --scripts-dir "$S" --config "$K"
```

A deploy moves the scripts and the knob, never these two units: run the
installer with `--check` after a skills bump.

**The key**, `/etc/patching-hosts/status-checkin.key` (`root:root 0600`), is a
third copy of the `co-notifier` tenant's one key
([the other two](../DEPLOYMENT.md#the-drift-check-223)).

**Turning it on** is one session, after a patch run is on record: `--print`
reads `ok` or `due`, the first check-in by hand, the monitor's enable, a test
alert, then the timer. The order and its limits are on #262 and in the skill's
`references/due.md`.
