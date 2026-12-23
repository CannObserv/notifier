# Tailscale — the notifier host's network

How consumers reach this service now that it has its own VM (#43). Companion
to [DEPLOYMENT.md](../DEPLOYMENT.md).

exe.dev VMs are **isolated from each other** — "there is not a private network
which connects them." Until #43 watcher reached notifier over `localhost`
because they shared a host; they no longer do. A tailnet replaces that hop.

The cluster-wide primer lives in `CannObserv/observo`
`docs/reference/tailscale.md` (what a tailnet is, WireGuard, MagicDNS, the
coordination server not being in the data path). This file covers only what is
specific to notifier.

## This deployment

- **Tailnet:** `cannobserv.org.github`, tied to the CannObserv GitHub org — so
  nodes are org-owned rather than owned by one person's login.
- **Index node:** `index`, tag `tag:index`, `100.65.25.88` — the `co-index`
  VM, which runs the cohort's shared SocratiCode store (#57). The only node
  this one is a **client of**: see the correction below.
- **This node:** `notifier`, tag `tag:notifier`, address `100.98.9.17`.
  **Non-ephemeral and tagged**, so it never expires. That matters more here
  than for a fleet worker: an expiring node key would take every dispatch with
  it, silently.
- **Former consumer node:** `watcher`, tag `tag:watcher`, `100.66.24.24` —
  the `watcher` VM. Watcher stopped dispatching at F3 (CannObserv/watcher#376),
  its keys were revoked (#118) and both its tenants deleted on 2026-11-10
  (#127). Its `tag:watcher → tag:notifier:9000,9001` rule was removed from the
  policy on 2026-11-09; this node's packet filter no longer admits it on either
  port. It is still a source in the index-store rule below; that edge is
  co-index's to keep or drop.
- **Former reporting node:** `broker`, tag `tag:broker`, `100.97.91.19` — the
  `co-broker` VM. It checked in to a dead-man's timer here every ten minutes
  (#56, CannObserv/broker#3) until that moved to co-status (#83, broker#66).
  It no longer calls notifier, and its `tag:broker → tag:notifier:9000` rule
  was removed from the policy on 2026-10-02 (#83 teardown).
- **Consumer node:** `replicator`, tag `tag:replicator`, `100.114.136.20` — the
  `co-replicator` VM. Its `OnFailure=` handler dispatches an incident when the
  worker's unit fails (#70). Uses `/dispatch`: notifier originates
  nothing (#83).
- **Consumer node:** `address-validator`, tag `tag:address-validator`,
  `100.75.8.39`. Its `OnFailure=` handler dispatches when one of its four
  timer-driven oneshots fails (#95, CannObserv/address-validator#232). It has
  the same shape as replicator's: `/dispatch` only, no monitor.
- **Consumer node:** `observo-primary`, tag `tag:observo-primary`,
  `100.105.63.31`. The `OnFailure=` handler on its nightly backup dispatches a
  failed run (#102, CannObserv/observo#640), from tenant `co-observo`. Same
  shape as replicator's: `/dispatch` only, `:9000` only. This file used to
  call it a *user-owned*, untagged node reached by a `hosts` entry, which is
  the form #44 scoped; it carries the tag as of 2026-10-01, so the rule's
  source is the tag. It is also one of the index store's clients.
- **Consumer node:** `power-map`, tag `tag:power-map`, `100.94.201.110`. An
  `OnFailure=` handler on `power-map.service`, its production API, dispatches
  when the unit fails (#114, CannObserv/power-map#566). Same shape as
  replicator's: `/dispatch` only, `:9000` only. Its scheduled timers check in
  to co-status instead (CannObserv/status#36), over its own
  `tag:power-map → tag:status:9000` rule, which is co-status's to record. It
  is also one of the index store's clients.
- **Consumer node:** `archiver`, tag `tag:archiver`, `100.109.138.101` — the
  `co-registrar` VM. It takes over Watcher's notifications (#116,
  CannObserv/archiver#368) as tenant `archiver`, held in both databases
  (#117). So it gets **both ports**: `:9001` is where its non-production
  processes point. It is also one of the index store's clients.
- **Monitor node:** `status`, tag `tag:status`, `100.88.216.92`: the
  `co-status` VM. This host's disk headroom sensor checks in there every ten
  minutes (#136, CannObserv/status#74), as monitor
  `co-notifier-disk-headroom` in tenant `co-notifier`, over the
  `tag:notifier → tag:status:9000` rule, as does the hourly drift check
  (#223). Both are host monitoring, not an API path. The edge is in the
  policy below. It is also a **consumer**: co-status sends its pages through
  `/dispatch` (#83), on **both ports**, over
  `tag:status → tag:notifier:9000,9001`. That edge dates from 2026-09-28, but
  went unrecorded until 2026-10-31 (see the note below the policy).

### ACL

```jsonc
{
  "tagOwners": {
    "tag:notifier": ["autogroup:admin"],
    "tag:watcher":  ["autogroup:admin"],
    "tag:broker":   ["autogroup:admin"],
    "tag:index":    ["autogroup:admin"]
  },
  "acls": [
    // Consumer host -> notifier's two API ports, and nothing else. The API
    // initiates nothing across the tailnet: its Apprise egress goes straight
    // to the internet. Two rules list tag:notifier as a source, both host
    // tooling: the index store's, and the disk sensor's to co-status.
    // tag:watcher's rule to notifier was removed 2026-11-09 (#118, #127).
    // #57, index D17: every cohort VM is a CLIENT of the shared index store.
    // Qdrant is TLS + API-key gated; Ollama has no auth and is gated by this
    // rule alone. One of two rules listing tag:notifier as a source.
    { "action": "accept",
      "src": ["tag:notifier", "tag:watcher", "tag:archiver", "tag:replicator",
              "tag:broker", "tag:status", "tag:observo-primary", "tag:power-map"],
      "dst": ["tag:index:6333,11434"] },
    // The disk headroom sensor's check-ins to co-status (#136, status#74).
    // :9000 only. Live since 2026-10-30.
    { "action": "accept", "src": ["tag:notifier"], "dst": ["tag:status:9000"] },
    // Replicator's OnFailure= handler dispatches here (#70). :9000 only — one
    // production unit, no dev process to point at :9001.
    { "action": "accept", "src": ["tag:replicator"], "dst": ["tag:notifier:9000"] },
    // Address Validator's OnFailure= handler, the same shape (#95). :9000 only.
    { "action": "accept", "src": ["tag:address-validator"], "dst": ["tag:notifier:9000"] },
    // Observo's backup OnFailure= handler (#102). :9000 only — no dev grant wanted.
    { "action": "accept", "src": ["tag:observo-primary"], "dst": ["tag:notifier:9000"] },
    // Power Map's API OnFailure= handler (#114). :9000 only — production alone.
    { "action": "accept", "src": ["tag:power-map"], "dst": ["tag:notifier:9000"] },
    // Archiver, Watcher's successor as the notifying tenant (#117, #116).
    // Both ports: it has a development tenant on :9001.
    { "action": "accept", "src": ["tag:archiver"], "dst": ["tag:notifier:9000,9001"] },
    // co-status dispatches its monitor pages here (#83). Both ports: it polls
    // and dispatches against :9001 too. Recorded 2026-10-31 (#136).
    { "action": "accept", "src": ["tag:status"], "dst": ["tag:notifier:9000,9001"] },
    { "action": "accept", "src": ["autogroup:member"], "dst": ["*:*"] }
  ]
}
```

> **History: the broker's rule, removed 2026-10-02 (#83).** The two notes
> below record why it had the shape it did, while it existed.
>
> **The broker gets `:9000` only; watcher got both.** Not an inconsistency.
> `:9001` exists because #24 made it the endpoint consumers point their
> *non-production* processes at, and watcher had some. `co-broker`'s probe is
> a single always-on production unit with no dev counterpart, so a grant
> covering `:9001` is wider than any use that node has.
>
> The rule was first provisioned as `9000,9001` by copying watcher's, and the
> broker caught it (#56). Worth recording what the probe actually found, since
> it is narrower than it first looked: `:9001` authenticates against
> `notifier_dev`, so a production key sent to a mistyped port gets **401**, not
> a silent success. Landing check-ins in the dev database — which would invert
> this monitor, alarming "co-broker is dead" while it is healthy — needs the
> wrong port *and* a `development`-marked key. Both halves are now gone: the
> port by this rule, the credential by revoking co-broker's dev tenant.
>
> **`tag:broker` as a `src` is a deliberate amendment, not an oversight.**
> CannObserv/broker#1 D8 originally said the broker initiates nothing, and its
> success criteria said `tag:broker` appears in no rule as a source — the
> reasoning being anti-centrality: nothing should make the broker a client of
> a bus participant. Notifier is not a bus participant, so the rule as written
> was stricter than its own reason required. broker#3 amends D8 to "the broker
> is a client of no bus participant", which this rule satisfies.
>
> **Correction (#57): notifier is no longer purely a server.** This file used
> to say notifier "lists no rule with itself as a `src`: notifier initiates
> nothing across the tailnet — verified, not assumed." That stopped being true
> when this host became a client of the shared index store. The claim now is
> narrower and still worth holding: notifier initiates nothing across the
> tailnet **on any production path**. The index rule serves developer
> tooling, whose entire outage budget is "search degrades to `grep`".
>
> **A second outbound rule, `tag:notifier → tag:status:9000` (#136).** The disk
> headroom sensor checks in to co-status from this host. It is host
> monitoring, not the API, so the claim above still holds. If the edge breaks,
> co-status pages *has stopped reporting* about 40 minutes after the last
> check-in, and that page reaches the operator through this host's own
> `/dispatch`. Verified 2026-10-30T21:13:41Z: `curl http://status:9000/health`
> returned 200 by name. Before the operator applied the rule it timed out,
> though `tailscale ping status` answered, which is how a missing grant looks
> here. Ports 8000, 22 and 443 on `status` still time out.
>
> **`tag:status → tag:notifier:9000,9001` was recorded late (2026-10-31,
> #136).** This file listed no rule for it. Yet this host's access logs show
> `100.88.216.92` on both ports from 2026-09-28T16:45:13Z onward:
> - on `:9000`, 150 `POST /api/v1/dispatch` (the #136 rehearsal's among them)
>   plus previews and channel reads;
> - on `:9001`, `/health` about every minute, plus dispatches, previews and
>   redelivers.
>
> The operator has updated the policy so that it grants both ports
> explicitly. Whatever grant carried the traffic before cannot be seen from
> this host. If co-status loses the edge, its pages stop arriving with it,
> and nothing on this host would notice.
>
> **`tag:index → tag:notifier:9000` is gone (2026-10-01, #98).** co-index has
> checked in to co-status since #83 (index D16), so nothing used it; from
> `co-index`, `notifier:9000` now times out. The edge to `index` is one-way.
>
> **Ollama has no authentication**, and none to enable — port 11434 is gated by
> the ACL alone, so anything in that rule's `src` can pull an arbitrary model
> onto the shared box. Accepted deliberately (#57 D4) rather than proxied, and
> written down here so it is a decision rather than an oversight.

> **The replicator rule was verified from both ends, 2026-09-23.** From here,
> `replicator` appeared in `tailscale status` once the policy was applied. From
> `co-replicator`, per replicator's own measurement, `:9000/health` answered with
> `"environment":"production"` and `:9001` **timed out** rather than being
> refused. A timeout is the expected result: the tailnet filter drops a
> disallowed packet, it doesn't send a reset. When checking that a port is
> closed, expect a hang, not "connection refused".
>
> **The address-validator rule was verified the same way, 2026-09-29.** From
> here, `address-validator` (`100.75.8.39`) shows in `tailscale status` as a
> tagged device. From its own end, per address-validator's measurement,
> `:9000/health` reported `"environment":"production"` (build `6d8b613`) and
> `:9001` timed out.
>
> **The observo-primary rule was verified the same way, 2026-10-07.** From its
> own end, per observo's measurement (#102), `:9000/health` reported
> `"environment":"production"` and `:9001` did not answer. The two `GET
> /health` requests from `100.105.63.31` that day (12:50:20Z, 13:42:59Z) are
> in `notifier.service`'s access log.
>
> **The power-map rule was verified the same way, 2026-10-12.** From its own
> end, per power-map's measurement (#114), `:9000/health` reported
> `"environment":"production"` (build `194f7fb`) and `:9001` timed out. The
> `GET /health` from `100.94.201.110` at 14:51:01Z is in `notifier.service`'s
> access log.
>
> **The archiver rule is verified from this end only, 2026-10-19 (#117).**
> `archiver` (`100.109.138.101`) shows in `tailscale status` here, and only
> this rule can put it there, since the two nodes share no other edge.
> `tailscale whois` reports `tag:archiver`. Neither unit's access log holds a
> request from it yet. The other end's proof is Archiver's first `/health` on
> `:9000` and on `:9001`, both of which should answer
> (CannObserv/archiver#368).

> **Peer visibility follows `acls`, not `ssh`.** A node absent from the peer's
> netmap does not resolve over MagicDNS at all, so this rule has to exist in
> the admin console *before* any of the check-in path can be tested — a
> missing rule looks like a DNS failure, not like a permission denial.

> **ACL granularity is per-VM, not per-service.** One node is one VM. That
> used to mean `tag:watcher` granted tailnet access to watcher *and* archiver
> *and* replicator; archiver and replicator have since moved to `co-registrar`
> and `co-replicator`, so the tags now separate the services they name. The
> client rule above lists `tag:archiver` and `tag:replicator`, **confirmed
> 2026-09-13** as the real tags on `co-registrar` and `co-replicator`, in
> the admin console, while this host had no ACL edge to either VM. Each
> one's own rule to notifier has since made it a peer here, and `tailscale whois`
> confirms both tags from this host (2026-10-19). Worth the check: a
> wrong name admits nobody while reading correctly, and surfaces on their side
> as a DNS failure rather than a permission denial.
>
> **The three sources [index D17](https://github.com/CannObserv/index/blob/main/docs/plans/2026-09-11-shared-qdrant-vm-design.md#acl) added** —
> `tag:status`, `tag:observo-primary`, `tag:power-map` — are confirmed by
> co-index's inbound packet filter (CannObserv/index#7). All three show in
> `tailscale status` here; `power-map` joined that list once its `:9000` rule
> made this host a peer (#114).

In steady state the ACL opens port 22 on no tagged node. Administering this
host goes over the public `ssh notifier.exe.xyz`, not the tailnet, and `index`
is the same — `ssh co-index.exe.xyz`.

> **No build-phase exceptions remain (2026-10-02).** `tag:notifier →
> tag:status:22`, with its `ssh` block, let an agent session here build
> `co-status` (#83): exe.dev VMs are isolated from one another, so there was
> no other path. It was removed in #83's teardown; `ssh status` from here now
> times out.
>
> **The index edge went first (2026-09-29).** `tag:notifier → tag:index:22` was
> removed once `co-index` got its own session for CannObserv/index (#90); from
> here `ssh index` now times out. It had been retired once before, on
> 2026-09-13 after #57 D13, and restored for #90.
>
> The `autogroup:member → *:*` rule below is why removing these does not lock
> *people* out: a user-owned device still has the network path to `:22`. What a
> retired `ssh` block takes with it is Tailscale SSH's identity-based auth on
> that node, not reachability.

## The bind, and the boot race it buys

Both units bind **this host's tailnet address alone** — never `0.0.0.0`. The
API is therefore unreachable from exe.dev's internal `10.42.0.0/16`, from the
exe.dev HTTPS proxy, and from the internet. `https://notifier.exe.xyz:9000/`
reaches the exe.dev login gate and stops there, because nothing listens on the
interface the proxy forwards to. That is the design, not a fault.

The cost is a startup race. `After=tailscaled.service` orders the two but does
**not** wait for an address to be *assigned*, and unlike Redis 7 — whose `-`
bind prefix makes an address optional — uvicorn cannot bind an address that is
not there yet. It exits non-zero, `Restart=always` fires, and a tight
`StartLimitBurst` converts a transient into a unit that stays failed until
someone runs `systemctl reset-failed`.

That is not hypothetical. **observo#473** is this exact race against
redis-server and left that project's broker down for two weeks of silently
starved jobs.

[`scripts/tailnet_bind.sh`](../../scripts/tailnet_bind.sh) is the wait. Two
rules it exists to hold, both learned there:

1. **Probe `/proc/net/fib_trie`, never a netlink client.** observo#479 found
   their wait used `ip addr`, which the stock unit's sandbox SIGSYS-kills while
   blocking `AF_NETLINK` — *silently*, so the probe still exited 0. The wait
   detected nothing and every start paid a blind 30-second sleep, boot
   included, while appearing to work. Reading a proc file needs no socket.
2. **Time out non-zero.** Redis could fall back to a local-only bind because a
   local-only broker still serves local pipelines. Notifier has no half
   service — an unreachable API is the whole outage — so exhausting the wait
   fails the start rather than quietly binding something reachable from
   somewhere it should not be.

It also matches only addresses the kernel marks `LOCAL`, so a *peer's* tailnet
route can never be read as this host's own address.

`ExecStart` on `notifier.service` is [`scripts/serve.sh`](../../scripts/serve.sh),
not a uvicorn line. Besides the one-spelling rule `notifier-dev.service` has
held since #24, **systemd reads every `EnvironmentFile=` before `ExecStartPre`
runs** — so no `ExecStartPre` can resolve the address into the environment
`ExecStart` would see. Resolving and binding have to share a process.

`tests/deploy/test_tailnet_bind.py` and `test_systemd_unit.py` guard all of it.

## Reaching the service

| From | Live | Dev |
|---|---|---|
| Another tailnet node | `http://notifier:9000` | `http://notifier:9001` |
| **This VM itself** | `http://$(tailscale ip -4):9000` | same, `:9001` |

On this VM, **both `127.0.0.1:9000` and `http://notifier:9000` fail.** Ubuntu's
`/etc/hosts` maps the hostname `notifier` to `127.0.1.1`, which nothing binds,
so the short name resolves locally instead of through MagicDNS. Use the tailnet
address:

```bash
curl "http://$(tailscale ip -4):9000/health"
```

`https://notifier.exe.xyz:9000/` reaches the exe.dev login gate and stops:
nothing listens on the interface the proxy forwards to. Deliberate, not broken.

Watcher, the first consumer, called `http://notifier:9000` from the `watcher`
VM (`lax`) until F3 (CannObserv/watcher#376); Archiver took over its
notifications (#116). Its credential file was shredded (watcher#379), its keys
revoked (#118), and both its tenants deleted on 2026-11-10 (#127).

## Joining or re-joining this host

```bash
# Key staged in a 0600 file, never in argv — PAM audits argv into journald
# (observo#264). Generate it Pre-approved + Tagged + NOT Ephemeral.
sudo install -m 600 /dev/null /run/ts.key
sudo tee /run/ts.key >/dev/null <<< 'tskey-auth-...'
sudo systemctl enable --now tailscaled
sudo tailscale up --auth-key=file:/run/ts.key --hostname=notifier
sudo shred -u /run/ts.key
```

**A key in a VM's `--setup-script` must be single-use and short-lived**
(the cohort rule, CannObserv/provisioner#1). exe.dev keeps the script and
delivers it again at any boot that finds it missing, so the key outlives the
join, both on the platform and on disk, and only revoking or expiring it
covers every copy. This VM's creation-time script holds an expired key:
[exe-setup.md](exe-setup.md).

**Tags bind at device registration.** Re-authenticating an existing node with a
differently-tagged key does *not* retag it — `tailscale up --reset` leaves the
old tags in place. Changing them takes `tailscale logout` followed by a fresh
`tailscale up`, which re-registers. Cheap on a new host; disruptive on one
peers already depend on, so **get the tag right before the first join.**

A key scoped to more than one tag applies *all* of them and cannot be narrowed
with `--advertise-tags` — that fails with `requested tags are invalid or not
permitted`. Generate one single-tag key per node.

## DNS

`tailscale up` takes over `/etc/resolv.conf`, pointing it at MagicDNS
(`100.100.100.100`); the previous file is preserved at
`/etc/resolv.pre-tailscale-backup.conf`. Kept deliberately (#43 D8) so short
names resolve with nothing to maintain.

**Accepted cost:** `tailscaled` is now in the DNS path for everything on the
host, including Apprise egress to Slack and Mailgun. If DNS turns flaky,
observo hardened theirs to dual nameservers with `options timeout:2 attempts:2`
after transient exe.dev failures (observo#2, `infra/resolv.conf`) — that
hardening is **not** in effect here, because Tailscale's resolver replaced it.
The alternative, rejected at the time, was `--accept-dns=false` plus an
`/etc/hosts` pin.

### Triage: public names SERVFAIL, tailnet names resolve

The cause is the `systemd-resolved` package's `/usr/sbin/resolvconf` shim,
installed here though the service is masked. A tailscaled start that finds its
own `/etc/resolv.conf` takes the shim for openresolv and keeps no upstream
(CannObserv/power-map#944; standard: CannObserv/provisioner#250).

**Silent here:** `/health` and `/ready` stay green and callers still reach the
API, while every Apprise send fails. Every channel failing at once: check this.

```bash
sudo journalctl -u tailscaled -b | grep 'dns: \['
#   failing: dns: [rc=resolvconf resolvconf=openresolv ret=openresolv]
#   healthy: dns: [rc=unknown ret=direct]
sudo journalctl -u tailscaled -b | grep dns-read-os-config-failed  # not in status --json
dpkg-divert --list | grep resolvconf   # the mitigation, below
```

**Mitigated 2026-12-03 (#190)**, then `systemctl restart tailscaled`:

```bash
sudo dpkg-divert --local --rename --divert /usr/sbin/resolvconf.disabled-by-cannobserv --add /usr/sbin/resolvconf
sudo dpkg-divert --local --rename --remove /usr/sbin/resolvconf   # revert; --rename is not the default
```

The restart cost ~2.4 s of tailnet;
both units kept their listeners. A clean restart doesn't exercise it:
`ExecStopPost=tailscaled --cleanup` restores the backup first. A **boot** is
the risk; the patching knob's `getent hosts` health check catches one at
post-boot verification.

## Token vocabulary

| Token | Direction | Where |
|---|---|---|
| Tailscale **auth key** (`tskey-auth-…`, pre-approved + tagged + non-ephemeral) | this VM → joins the tailnet | admin console → staged 0600, shredded after join |
| exe.dev **API token** (`exe1.…`) | agent → `POST https://exe.dev/exec` | operator's `.env`; default `cmds` scope is `new`/`ls`/`whoami` — **no `rm`** |
| `X-API-Key` (`nk_…`) | consumer → notifier | consumer-side, on each consumer's own host |

Independent secrets for independent hops. A tailnet key never authenticates an
API call, and the API key is not what gets a host onto the tailnet.

## The index store's certificate

`co-index` serves Qdrant over TLS because SocratiCode **refuses** to send
`QDRANT_API_KEY` to a non-HTTPS, non-localhost host — so an API-key-gated store
on a plaintext tailnet port cannot exist, however well WireGuard encrypts the
hop (#57 D14).

The certificate is Tailscale's own, issued on that host for its **full**
MagicDNS name:

```bash
sudo tailscale cert --cert-file /etc/socraticode/tls/qdrant.crt \
                    --key-file  /etc/socraticode/tls/qdrant.key \
                    index.taild0fb76.ts.net
```

Two things to know before touching it.

**Clients must use the full name.** `index` is not in the certificate's SAN, so
`https://index:6333` fails with `no alternative certificate subject name
matches target host name 'index'`. Every cohort client uses
`https://index.taild0fb76.ts.net:6333`.

**Issuing needs `DNS → HTTPS Certificates` enabled for the tailnet.** With it
off, `tailscale cert` fails with `your Tailscale account does not support
getting TLS certs`, which reads like a plan limit and is not one.

**Renewal is ours.** Tailscale renews automatically only where it also owns the
install location; a cert written to files by `tailscale cert` is the operator's,
and Let's Encrypt means 90 days. Left alone, the cohort's search would stop on a
date three months out **with no failed unit anywhere** — Qdrant would keep
serving while every client failed verification. `qdrant-cert-renew.timer` on
that host renews weekly and restarts Qdrant only when the file actually
changed, and its check-in to co-status (index D16) reports a cert inside 21
days of expiry so a stopped timer alerts rather than surprises.
