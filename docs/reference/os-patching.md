# OS patching — this host's patch run (#113)

A weekly, owner-approved run under the vendored `patching-hosts` skill:
probe, recovery point, the apply in held steps, the reboot, post-boot checks.
Its procedure is the skill's `SKILL.md`; what only this host knows is the
knob, `.skills/patching-hosts`, held by `tests/deploy/test_patching_hosts_knob.py`:

- **Windows are UTC**, Tue and Wed 08:00–11:30, the hours the `dispatches`
  table shows near-silent. The `quiet` ranges are the callers' jobs whose
  `OnFailure=` handlers dispatch here: no caller retries for long, so an alert
  raised while the API is down is lost (#91).
- **One run a week, in either window** (`cadence weekly`). A window that opens
  more than six days after the last run and closes with no new one makes the
  host overdue. A week with nothing pending ends at the readings: no approval,
  no recovery point, no restart.
- **A run outside the windows** adds a one-off `window` line to the working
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
