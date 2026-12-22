# Dedicated public scheduler canaries

Only the dedicated direct unit handles public 80/443; the HTTP redirect stays
on the same router. The e05 example below is scoped to `ecs-rxt-99`. For yh,
use `ecs-yh-99` and replace `e05` with `e04` in unit, marker and directory names.
Never install e05 files verbatim on e04. Generate the five target-specific
files from `services/token-fleet/` using a new, private output directory:

```sh
python3 -IB expansion_public.py e04 "$NEW_DIRECTORY"
bash -n "$NEW_DIRECTORY/traffic-slb-cert"
```

The e04 release is `f91800147c2db6a2f7cafd03749540f9eeb3465d75f43573520260008f7422d4`,
with a Linux five-minute TCP unacknowledged/zero-window write bound, not an
SSE idle deadline. Its prior router is `e722d6c80b03f28354f82780e5f849041e9b588087e1a24e0e623efa0aeff322`,
backed up in `/etc/token-e04/pre-public-f91800147c2d/` on yh. The original
rxt build and backup below remain independent.

Before draining any live worker, withdraw only that worker in the request
policy and check every scheduler's weight, readiness and inflight labels.
DNS and L7 are separate. Restore the reviewed policy only after the worker
has passed both private and public checks. A paused DNS record continues to
mask its weight until verified DNS restoration. Do not change other entries
or automate DNS. Confirm the pinned alias with the fleet helper from
`72602-minipc`. Preserve both return links and the direct edge.

* Before promotion create `/etc/traffic-slb/production-e05` on minipc under
  the exclusive verifier lock. Keep the marker for the whole production
  lifecycle, including direct bypass. Restart only its matching observer
  and feed. No directed staging, fixture, route rewrite or test key is permitted.
* `front.conf` is `/etc/systemd/system/traffic-slb.service.d/20-public.conf`.
  PID 1 loads the e05 site's public chain and key into the service's protected
  credentials directory; the key stays on this host. The e05 edge renewal
  service remains authoritative upstream. Install `traffic-slb-cert` as
  root:root 0755 under `/usr/local/sbin`, and the two matching units under
  `/etc/systemd/system`. The timer verifies the rotated leaf is already served
  by the edge and the scheduler is idle before refreshing its credentials.
  Check both timers, force no order and verify strict TLS on 23443 and 19843.
* Require an approved maintenance window, exact DNS receipt and two fresh
  paused snapshots at least 600 s apart before replacing the direct router.
  Confirm the worker has been withdrawn by all five feeds, local queues and
  both gates are idle, and other entries have headroom. Drain idle TLS sessions
  via graceful edge shutdown only when both live gauges are zero. Never stop
  the direct router with outstanding connections. `direct.conf` is
  `/etc/systemd/system/token-e05-direct.service.d/20-slb.conf`. Use the
  verified router build `49b8b2fb9133237be0a03913c2ae15992a46b45822cf1bcc19480aa4cafb6536`.
  Backup: `/etc/token-e05/pre-public-49b8b2fb9133/` on rxt, with original router
  `b87d6cf22bef63d33cd022e906c2b76d63d95dbae259598a6da516d53946ac11`.
* Validate units, daemon-reload and verify direct mode first. Run
  `sh verify-private.sh` and `python3 -IB verify-ingress.py` under
  `/opt/token-e05/candidate` on minipc. Only after explicit rollout approval
  install the empty root-owned 0644 `/etc/traffic-slb/public-enabled` on
  rxt. Confirm requests directed to the public IP using the production Host
  and SNI increase real per-worker dispatch counters. Remove the permit and
  verify new connections bypass, then re-enable and reconfirm before resuming
  DNS. Restoring DNS and enabling request scheduling are separate actions.

**Immediate rollback:** remove `/etc/traffic-slb/public-enabled` on rxt.
Do not restart serving units. Check strict TLS, redirect, health, Helper,
API auth and that new connections no longer increment scheduler assignments.
Allow old streams to finish. If the direct binary itself needs rollback, first
drain the entry, remove only its direct drop-in, atomically restore the pinned
backup, verify the service, reload and restart the drained router. Leave the
public identity in place until all consumers are drained. Never restore a test
identity to a live front. Do not remove other hosts' routes, permissions or keys.
