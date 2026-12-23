# Traffic fleet — production management plane

The snapshot timer executes the production `ops-private` checkout directly, and the preview unit
binds its control directory. Develop in a separate worktree. **Merging into the
operational checkout is a deployment.** The management plane was deployed on
2026-12-21. No test ratio is a deployment default. Read the current provider
state at cutover. The L7 traffic path requires separate verification.

## Start here: which service owns the change?

`token.72602.space` carries application traffic. `uptime.72602.space/traffic/`
is a separate management application. Neither is served by the Hugo handbook.
RillMesh contains the sources below. Production still references the original
`~/Ops/ops-private` checkout on `72602-minipc` until a separate migration.

| Task | Source and runtime | Verification / recovery |
|---|---|---|
| Change the dashboard or its API | [Traffic](../../scripts/token-traffic/README.md) and [traffic.yaml](../../manifests/uptimekuma/traffic.yaml). Kustomize packages the browser assets and the Node.js `observer.cjs` server. Manually applied to `monitor/uptime-traffic` on minipc. | Compare the ConfigMap, restart the dashboard, check Kuma login and `/traffic/dispatch.json`. Restore the old ConfigMap **and** restart to roll back. |
| Diagnose missing data | [AliDNS snapshot](../uptime-traffic/README.md), per-node load collectors and [SLB observers](#read-only-request-monitoring) on minipc write `/run/uptime-traffic/`. | Check file age and inventory revision. A missing sample is unknown. `traffic-slb-feed@` supplies **live dispatch** and must stay running. |
| Diagnose an admin operation | `../token-secondary/control/` and the member, limit and automatic DNS services expose separate sockets in `/run/token-secondary-control/`. | Check the operator session, socket unit, installed inventory and readback. Never retry an ambiguous write before checking its result. |
| Change request handling | [Gateway](../../scripts/token-gateway/README.md) builds the Go binaries. ECS runs the SNI router or HAProxy, scheduler and edge. The matching origin and return links run on minipc. | Read the [five-front procedure](e05-public/README.md), [47 exceptions](primary-mode.md) and [acceptance gaps](TODO.md). Verify new-connection bypass, worker drain and existing streams separately. |

Start with these read-only checks on minipc. They do not run staging probes:

```bash
kubectl -n monitor get deploy,svc uptime-traffic
systemctl is-active uptime-traffic-alidns-snapshot.timer
systemctl show traffic-slb-{observe,feed}@{47,115,120,e04,e05}.service -p Id,SubState,NRestarts
stat -c '%y %n' /run/uptime-traffic/{nodes,status,slb-*}.json
```

## Inventory and staging

`../token-secondary/control/fleet.json` holds 3–10 entries. Preserve the stable
IDs of 47 (recovery), 115 and 120. `mode` selects passthrough or relay metrics;
it does not change listeners. 47 prefers the healthy scheduler, falls back to
local compression, then Web passthrough. `mbps` is the provisioned rate, `plannedMbps` is
the lower planning ceiling. Do not count the temporary 10 Mbps on 47 as
permanent capacity. Account for unrelated Web traffic and the shared origin.

### Reserve, prepare and retire a slot

Traffic → 管理节点 → 登记新节点 reserves a public IPv4 and Mbps; the assigned
`eNN` is not a DNS record, SSH target or monitor. Only the signed-in operator
can list, add or cancel reservations. The local-only socket checks UID 65532,
both revisions and the ten-node ceiling. It keeps its own private
`/var/lib/token-fleet-members/reservations.json` (including retired slot high
water mark); retain it on rollback. No keys, cloud or SSH access are needed.

`rename` stores a display-only alias under the stable ID in that same file.
It checks the fleet and reservation revisions like add/cancel. Old files
without `aliases` load as an empty mapping. Names survive promotion, disappear
on cancellation or retirement, and do not alter `fleet.json`, SSH configuration
or DNS. Viewer responses include only installed names; pending slots are
operator-only. Roll out `members.py` before the UI. When reverting the UI,
keep the compatible alias-aware service: the old service cannot read a state
file containing `aliases`. Do not discard reservations to downgrade.

Install `members.py` as root-owned 0644 beside the matching `controller.py`,
`fleet.py` and `fleet.json` in `/opt/token-secondary-control/`. Install
`token-fleet-members.{socket,service}` in `/etc/systemd/system/`, verify both,
daemon-reload and enable `--now token-fleet-members.socket`. Verify GET
`/members` as UID 65532 through `/run/token-secondary-control/members.sock`;
other UIDs must receive 403. Restart the service after every installed fleet
change and read it back: matching reservations are consumed permanently;
conflicting slots or addresses fail closed. To roll back, restore the previous
Traffic ConfigMap, restart its Deployment and disable the socket and stop
the service. Keep the state directory.

On a trusted inventory copy, use `prepare.py` from this directory to generate
a **new** credential-free directory. Inputs come from a separately registered
SSH alias and verified inventory. It neither connects to SSH nor installs files.

```sh
python3 -IB prepare.py --slot e04 --address "$EDGE_IPV4" --alias "$EDGE_ALIAS" \
  --hostname "$EDGE_HOSTNAME" --fingerprint "$EDGE_ED25519_SHA256" \
  --ingress "$INGRESS_CLUSTER_IP" --reserved "$NEW_DIRECTORY"
```

`--reserved` is a local read on 72602-minipc as the operator. Supply the
independently verified address, not a value copied from the reservation.
For a completely offline rehearsal use `--mbps 3` instead. `--inventory`
can refer to a previous generated `fleet.json`. Reject reused
slots or addresses. Keep alias, host key, hostname, slot and address paired;
never reassign an old slot to another machine. Inspect `SHA256SUMS` and verify
it from inside the generated directory. The proposed registry is **private**,
not an edge asset. `recordId: null` means staged: metrics and a dedicated limit
socket are available after installation, but no DNS weight or record is expected.
For a registered entry, a paused DNS record still has a pinned ID and an effective
weight of zero. No missing or unknown record is silently adopted.

* `edge/`: dedicated 80/443 listener, loopback edge, service-account SSH
  restrictions, edge config. Never apply to a shared listener.
* `minipc/`: independent origin, versioned limit socket, link template,
  directed verifiers, metrics, certificate helper and renewal timer. Helper
  paths are relative to `/opt/token-<slot>/candidate/` on minipc. Install the
  matching gateway binaries there and on the edge. Use the corresponding
  `/etc/token-<slot>/` config, link identities and host-generated private keys.
  SSH return ports are `21000 + slot_number * 10 + {1,5}`, origin metrics `+2`.
  Per-edge local ports `19843/19844` are on different machines.
* Validate the actual alias, pinned host key, interface (`eth0`), free ports,
  systemd units, SSH restrictions, capacity and architecture before installation.
  Use independent per-slot trust, link keys, certificate issuance and renewal.
  Follow the [dedicated acceptance sequence](../token-wrq/README.md) with the
  new slot's own paths. Check certificate issuance quotas before batching nodes.
  Never run private test fixtures against a live origin. Validate both returns,
  strict HTTPS, business routes, streaming and cancellation, no replay,
  monitoring and two-sided limit acknowledgement.

This build does not create AliDNS records. `AddDomainRecord` does not provide
an atomic disabled/initial-weight option. Publication needs a tested creation
procedure and the corresponding independently scoped authority. Only bind a
new record ID to its staged node after checking the exact provider identity,
address, type, line, weighting, TTL, status and all existing records. A controller
release by itself must not publish or change any entry.

For removal of an expansion slot, verify alternative capacity and stop any
peer dispatch first. Use 预览暂停方案, review and separately authorize DNS pause.
Save a copy of `/run/uptime-traffic/status.json` after verified pause. Keep
serving; wait at least 600 s and drain cached connections, long streams and
both gates. Run from this directory:

```sh
python3 -IB retire.py --slot e04 --address "$EDGE_IPV4" \
  --paused "$SAVED_STATUS" "$NEW_DIRECTORY/next-fleet.json"
```

The proposal requires two matching-revision paused observations at least a TTL
apart and fresh, quiet per-slot metrics. It cannot prove continuous pause or
that every client has expired its cache. Confirm DNS and connection state
independently. Keep the writer locked during separately authorized cloud
record removal; install the proposal only after verifying the remaining
record set. Follow the coordinated cutover below, then decommission only the
slot's units, certificate, keys and routes. The three original IDs are pinned.

### Traffic onboarding jobs

`members.py` remains isolated (AF_UNIX only). An admin may submit only
`preflight`, `deploy` or `verify` for an existing pending ID and both current
revisions. A ten-minute preflight binds the exact reviewed bundle; deployment
rechecks it before use. `token-fleet-onboard.timer` activates the local
oneshot every ten seconds. Only UID 0 may claim and acknowledge tasks at
`POST /work` on the existing socket. `onboard.py` runs `commission.py` as
the local operator. No SSH settings, paths, credentials or installer arguments
are accepted from the browser. The worker does not depend on any agent process.

Build `token-gateway` and `token-direct` (the latter from `./cmd/ingress`)
with `CGO_ENABLED=0 go build -mod=readonly -trimpath` for Linux amd64.
Follow the reservation procedure above with `--binaries "$BUILD_DIR"` as
well as `--reserved`. Verify the approved SSH alias and ED25519 fingerprint
independently, including `ssh -TG -l token-eNN` and `sh minipc/check-alias`.
Check the issuer quota, signed-off host and ingress addresses, `SHA256SUMS`,
units and SSH restrictions. Install the reviewed bundle at a new
`/etc/token-fleet-onboard/eNN` (root:aaron 0750, no symlinks or group writes;
root-owned files 0644, executables 0755, subdirectories 0755, `fleet.json`
0640 root:aaron). This host grant is independent of the public display alias.
Never update a package with an outstanding job or grant SSH based solely on
an IP typed into the dashboard.

Install `members.py`, `onboard.py`, `commission.py` root:root 0644 beside
the installed controller; install and verify `token-fleet-onboard.{timer,service}`,
reload systemd, restart `token-fleet-members.service` and enable the timer.
Check `/work` is forbidden to UID 65532 and that the previous reservations
and aliases remain. Roll back the UI first; stop the timer when idle and keep
the jobs-aware members reader while records include `jobs`.

On `review` or an interrupted deployment inspect only that slot's local and
remote units, link state and certificate order. Never resubmit an install
or issue a second order for an uncertain result. Reconcile the interrupted
step, then **verify only**. A claimed task left running after a crash remains
locked; after confirming no process can still write, use the root-only
`/work` completion with its stored token and plan, `review` for deploy,
`environment` for preflight or `unverified` for verify. Keep those internal
fields off the dashboard. Reversal before DNS registration: stop the new
direct listener, edge, metrics, user links, origin/socket and cert timer only.
Preserve its state and private identities for audit. Do not change shared SSH
settings, other slots or any DNS records. Health is not business acceptance.
Promote the null-record inventory only via the coordinated cutover below.

## Offline validation and coordinated cutover

From this repository root:

```sh
python3 -IB -W error -m unittest discover -s services/uptime-traffic/tests -q
python3 -IB -W error -m unittest discover -s services/token-secondary/control/tests -q
python3 -IB -W error -m unittest discover -s services/token-fleet -q
```

The controller suite renders seven staged bundles, checks their scripts and
checksums, and tests fake provider transactions at every size from 3 to 10.
Use this repository's `scripts/token-traffic/README.md` for
browser tests and standalone HTML demos. No installed writer or cloud key
is needed for these tests.

1. Record the live allocation, active revision and file hashes. Back up the
   current snapshot program, preview source, installed publisher and Traffic
   ConfigMap. Finish in-flight changes and lock the writer for migration.
2. Update the snapshot and preview sources together. Check `nodes.json` and
   `status.json` agree on revision and match the current cloud allocation.
   Restart the preview and check a matching and stale preview.
3. Install the same inventory and code under the publisher's root-owned
   directory. Run its read-only verification. Roll out the matching Traffic
   ConfigMap and verify admin, viewer, stale registry, preview, monitoring and
   limit status. Re-enable manual control only after all revisions match.
   No sample `POST /rollout` is part of installation.
4. If verification fails, lock writes and restore the matching ConfigMap,
   collector, preview and writer together. Re-read the provider and verify
   dashboards. Do not reset percentages or restart gateways to roll back
   management software. Never install a smaller registry while additional
   records exist. Recover uncertain partial changes from the audited cloud
   state, not by blind retries.

The first production fleet release pairs private `f844e13` with docs
`50141bd` (`scripts/token-traffic/` only). Before this cutover the deployed
collector and controller matched private `ec8a0eb`, and the 13 ConfigMap
files matched docs `48ae51b`. These are recovery references for the original
three records only. Do not reset an entire operational checkout: extract the
specific files to a staging directory and verify them against the backup.

## Rolling gateway upgrades (115 and 120)

Build the same `token-gateway` for origin and edge, and `token-direct` from
`./cmd/ingress` with `CGO_ENABLED=0 go build -mod=readonly -buildvcs=false -trimpath`.
Run the Go race suite and vet. The reviewed release directory is
`/opt/token-<secondary|wrq>/p0-e9f910bf95e5` on each corresponding host,
root-only, with `<binary>.previous` for rollback. Check the complete SHA-256
of each binary against the reviewed build, both on disk and via the unit's
`/proc/<MainPID>/exe`. Do not run a fixture on a live origin.

Verified SHA-256 for this release only:

```text
e9f910bf95e56347442da9a11a1588c36f36523133faf2083ff1e7c85bb5e425  token-gateway
bc49c5a04564fd3a77bcf4a12b92dbc6a5f1ef7cf30900abca5db622c124991a  token-direct
```

1. Require explicit approval for the temporary DNS weights and verified spare
   capacity. Disable automatic DNS adjustments. Drain the worker in L7 first,
   confirming zero weight and no outstanding assignments at every front.
   Then withdraw only the chosen DNS entry, verify the cloud allocation and
   both authorities, and keep serving cached clients.
2. Require matching fresh provider observations at least one TTL apart and
   both live inflight gauges at zero. A TTL alone does not drain reused TLS
   connections. Check queues, last activity and paired sockets. Do not interrupt
   streams. Switch the origin first and verify the limit socket and metrics.
   Recheck both gauges before the edge's graceful HTTP shutdown. Wait for zero
   direct connections before restarting the SNI router. Keep the existing
   unit arguments and the 115 guard/redirect lifecycle; never enable `-slb`
   as part of a binary upgrade.
3. Run `sh verify-private.sh` and `python3 -IB verify-ingress.py --direct`
   in the respective private service directory. Verify the paired limit,
   compression threshold, independent test SNI on 115 and all public endpoints.
   Restore the approved allocation and confirm readback before the next node.
   On failure keep the entry drained, reconcile exact running versions and
   restore only changed files from the matching host's verified backups
   (edge/router before origin). Recheck health before restoring traffic.

## Automatic DNS (operator opt-in)

`token-auto-dns.service` on minipc starts in manual mode on first install.
The confirmed operator choice is persisted. It uses the existing narrow
`rollout.sock` publisher, not Aliyun keys. Never enable production writes
for an installation test. The administrator can take over without providing
an inventory revision. Taking over clears pending recovery targets and
retains the current weights, including any paused records.

* Install `auto_dns.py` and `slb.py` as root-owned 0644 next to the matching
  `controller.py`, `fleet.py`, `fleet.json` and `alidns_adapter.py` under
  `/opt/token-secondary-control/`. Pre-create `/var/lib/token-auto-dns`
  owner `65532:65532` mode 0700. The host has no NSS user for that UID;
  `setpriv` drops groups and all capabilities before Python starts. Install
  and verify both `token-auto-dns` units, daemon-reload and enable --now
  the socket and service. Confirm UID, empty capabilities, operator GET
  `/status`, other UID 403 and the original allocation before UI rollout.
* Status uses `auto-dns.sock` in `/run/token-secondary-control/`. POST `/mode`
  with `enabled`, `fleet` and `revision` to opt in. Emergency stop accepts
  just `{"enabled":false}`. Confirm `enabled:false` before any manual weight
  change, registry migration or rollback. Stop waits for an in-progress
  publish; always read back the provider. A failed write, changed allocation,
  uncertain in-flight restart or invalid DNS snapshot stops automation.
  Reconcile the provider before re-enabling. Keep the private state file
  and the matching UI and host versions together. Reverting the management
  plane does not revert a live DNS change.
* Once per minute, direct TLS probes and paired samples gate decisions.
  Normal adjustment requires a 20-minute observation window, sustained
  network or concurrency pressure across three minutes, available capacity
  and no recent errors. Move at most five points per 20 minutes. After
  three failures of a single non-primary entry, it may be fully withdrawn
  if the remaining healthy entries can absorb it. Multiple failures,
  compromised fallback or insufficient spare capacity require intervention.
  Keep 47 active. Recover only automatic withdrawals after five successful
  probes, at least one TTL and healthy samples, then return at most five
  points per step from the original recipients. The operator history displays
  the most recent ten events, including attempted actions and outcomes.
* During a fleet migration restart this service with the matching installed
  revision. Confirm every `p47`, `secondary`, `wrq` and expansion snapshot
  is readable by UID 65532. Test the decision engine with
  `python3 -IB -m unittest discover -s . -p test_auto_dns.py`.

## Request-level balancing (five live fronts)

Track grant cleanup and production acceptance in the
[five-node checklist](TODO.md). All five [production fronts](e05-public/README.md)
are enabled. Direct bypass is independent of DNS. Never run staging procedures
or interrupt feeds on a serving front. For 47 use the [HAProxy procedure](primary-mode.md);
the other four use their own SNI routers and local permit files.

The account owning 47 is the designated management account, not a transit
router. See the [cross-account handoff](peer-handoff.md) for the proposed
per-account roles. A designation or template is not evidence of a live grant.

47, 115, 120, e04 and e05 have ten non-transitive Hangzhou peer connections.
Each pair has one host route per direction. All twenty private paths passed directed TLS 1.3,
independent certificate and `/health` checks.
Use the [peer verification and rollback procedure](peer-handoff.md) to
reconfirm live state. SSH returns to minipc are not direct
peer links. Verify both security groups and a separately authenticated
private channel to each actual worker before putting L7 on a public path.
Do not target public SNI listeners or expose the loopback edge or metrics
port. Verify the bypass first, then canary the lower-traffic front and
observe real traffic before switching the second. The [47 compressor](primary-mode.md)
is separate from mesh membership; 47 is also an eligible worker.

The five schedulers use private TCP 23445 and an individual feed per
front. Each front can select its own edge and all four direct neighbors.
Every direction rejected clients without a certificate. Each front passed
two rounds of directed public HTTPS verification with a direct-bypass drill
in between. Previously established TLS connections keep their route.
All directions passed health, login UI, Helper and anonymous API/WebSocket
authentication checks. Before promotion, the operator verified
authenticated Responses SSE locally and via 115, plus an authenticated
WebSocket upgrade and Ping/Pong via 115. See the [acceptance checklist](TODO.md)
for remaining business and public failover checks.

`slb.py` reads local numeric fixtures and renders two inputs for the separate
`scripts/token-gateway/cmd/traffic-slb` binary in this repository. No
listener, SSH, credentials, AliDNS, installer or timer is involved. Use a
private scratch directory, not the live runtime or installed checkout.

```sh
python3 -IB slb.py --output "$TMP/routes.json" routes --local 115 --network "$PRIVATE_NETWORK"
python3 -IB slb.py --output "$TMP/state.json" state \
  --policy "$TMP/policy.json" --metrics "$TMP/measurements"
```

`routes.json` contains the membership, local worker (empty for an
independent front), revision and optional exact member-to-private-IPv4 mapping.
Apply `--include-p47` consistently to routes and state when including the
shared worker. The five-front request policy is
`{"fleet":"<same revision>","weights":{"47":1,"115":1,"120":1,"e04":1,"e05":1}}`.
Supply every registered dedicated worker; exclude staged nodes. Relative weights
0–100 are not DNS percentages. Set a worker to zero here before withdrawing
it in DNS; DNS changes alone do not drain L7. Never let a change of DNS
weights implicitly add a backend.

State is a per-worker projection of the existing 10-second measurements:
timestamp, weight, synchronized limit, larger in-flight gauge, host transmit
kbps and planned kbps. Incomplete, stale or unsynchronized samples withdraw
only that member. Do not send raw measurements, policy inputs, log files,
inventory record IDs or credentials to a front. The local L7 counters, original gateway
rejections and application 5xx counts have different meanings.

`slb_stream.py send --policy "$POLICY" --front "$SLOT"` emits bounded numeric JSON every five
seconds. It requires the operator on minipc, current pinned inventory and
matching provider snapshot. It cannot add an uncommissioned slot, increase
a policy weight or revive a paused DNS entry. Inventory drift stops the
sender. Missing, malformed or stale provider snapshots withdraw every worker
until the next valid read. Both receivers release the exclusive lock when an
SSH client fails to deliver a complete line within 20 seconds, even on a partial
write. `state.json` survives reconnect for replay protection. Use a dedicated SSH key per receiving host, pinned host key and
canonical alias, with only a forced `python3 -IB /opt/traffic-slb/slb_stream.py receive`
command under a restricted service account (no TTY, forwarding, or arbitrary
command). Send stdin without an SSH command. Keep `/etc/traffic-slb/routes.json`
root-owned, `/run/traffic-slb/` private to the receiver with group read for
the scheduler, and use `-state /run/traffic-slb/state.json`. The receiver
rejects replay, stale data and partial membership; writes are atomic.

`traffic-slb-feed@.service` runs on minipc as the operator, using
`slb_link.py`, `/etc/traffic-slb/policy.json` and a dedicated 0600 key at
`~/.local/state/traffic-slb/feed-<id>`. The sender pins the five current SSH
destinations; a sender allowlist entry alone is not an active link. For
each approved front provision the `traffic-feed` receiver and `traffic-slb`
reader separately, `d /run/traffic-slb 2750 traffic-feed traffic-slb -` via
tmpfiles, and a root-owned forced command in authorized_keys with `restrict`.
Install `slb_stream.py` under `/opt/traffic-slb/` and the compiled Linux
`traffic-slb` there. The service template loads the independent front and
peer keys from `/etc/traffic-slb` using systemd credentials. Never reuse the
edge-origin trust chain or an operator SSH identity. Verify the exact host
alias independently for every new slot before expanding the sender allowlist.
Start the sender before the scheduler. Check the local `/ready` response
and make sure all expected `slb_ready` labels are 1 before any SNI change.

Before exposing any new ingress, verify exact /32 security-group grants for
private TCP 23445, both host routes and the per-host mTLS identities. Test
removing the feed, process loss, recovery, and local bypass on `:23444/ready`.
An expired sample stops new scheduling. The ingress `-slb` flag is opt-in;
restore the original direct router to roll back and drain existing streams.
The loopback acceptance script does not activate mesh routing: build
`go test -mod=readonly -c -o "$TMP/slb.test" ./cmd/traffic-slb` from
`scripts/token-gateway`, then run `python3 -IB verify_slb.py "$TMP/slb.test"`
here. It temporarily forwards three pinned SSH paths on minipc and only
dispatches `GET /health`. This is not proof of direct ECS-to-ECS connectivity.

### Operator acceptance on isolated fronts only

All five installed IDs are production-locked. The following historical
examples require a separately isolated environment; never remove a lock
or reuse a production feed to run them. Use the appropriate per-site
`verify-ingress.py` and dispatch counters for current public checks.

From this directory on `72602-minipc`, use the fixed operator SSH aliases.
The client uses `scripts/token-gateway/probe.py` in this checkout and pins the front
certificate via the management channel, uses TLS 1.3 over an SSH socket pair
to the loopback scheduler, and never binds a listening port. The uncredentialed
default performs one health check. `--ws` and `--call` require a trusted
interactive terminal and a dedicated test user's key entered without echo.
Never send it through chat, environment variables, files or command arguments.

```sh
python3 -IB verify_request.py --front 120
python3 -IB verify_request.py --front 120 --via 115
python3 -IB verify_request.py --front 120 --ws
python3 -IB verify_request.py --front 120 --via 115 --call --protocol responses --model "$APPROVED_MODEL" --pad
```

Run the last two only with an approved test account and spend limit. The
WebSocket check requires a 101 handshake and matching Pong; it sends no model
payload. A confirmed `--call` sends exactly one potentially billable request,
up to 128 output tokens. `--pad` reaches the compression threshold with JSON
whitespace. No retry or redirect is allowed. Use one probe at a time; if the
counter difference is ambiguous or the result is uncertain, reconcile usage
without replay. A local assignment is not proof of a cross-node model call.

`--via` requires both endpoints to be isolated, mutually registered and ready.
The sender must run the version with `slb_trial.py` support. An exclusive
operator lock under `~/.local/state/traffic-slb/` narrows only that front's
outgoing numeric feed, never raises a weight and expires after 45 seconds at
most. A matching, fresh direct-mode observer snapshot is required. The CLI
checks the actual one-worker weights, readiness and counter generation before
sending, then verifies return to the full pool. The lock contains no secrets.
Never delete a live lock file. Do not switch listeners during a probe.

The current scheduler release is `af637d36226662be1965799b28c310281cefbaf9304bc996fcdff5a5dff3976f`.
Only on isolated hosts, roll back with the adjacent `traffic-slb.before-5090540945fe`
after verifying the full prior digest `5090540945fe4c974511120dc8d671715fe2c20a520b9dc7712b906f2e8e58f2`,
confirming staging isolation and no active streams. Restart only the isolated
unit, then verify all five ready labels on each front before proceeding.

### Read-only request monitoring

`traffic-slb-observe@.service` runs on minipc independently of the feed and
the gateways. `slb_observe.py` validates the management SSH alias, host key,
private interface and exact installed route file before reading each front.
It keeps a single SSH channel per front; the fixed remote command reads
loopback counters, numeric policy weights, sample time and direct routing
configuration. No monitoring port is exposed. A 30-second command timeout
ends orphan readers. Inventory or route changes require restarting the
matching observer. Never forward keys, private routes or raw SSH output to
the cluster.

From this directory on `72602-minipc`, after the matching code is merged:

```sh
python3 -IB -W error -m unittest discover -s . -p 'test_slb*.py'
systemd-analyze verify --man=no ./traffic-slb-observe@.service
sudo install -m0644 traffic-slb-observe@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now traffic-slb-observe@{47,115,120,e04,e05}.service
systemctl show traffic-slb-observe@{47,115,120,e04,e05}.service -p Id,SubState,NRestarts
```

Every ten seconds the observer atomically publishes `slb-<id>.json` in
`/run/uptime-traffic/`. Traffic reads the snapshots through its existing
read-only mount. At `/traffic/#dispatch`, verify all five rows and twenty
remote readiness indicators. A missing row or a snapshot older than 35 s is
unknown. Per-front 5/15/20/60 minute counts restart after a process change,
counter decrease or sampling gap. A new observer needs two samples. Direct
ingress is a configuration observation, not an estimate based on request
counts. Explicit requests through the scheduler appear in the matrix; its internal probes do
not. The gateway distribution uses completed encoded uploads only.

To roll back, restore the previous Traffic ConfigMap and roll its Deployment,
then disable only `traffic-slb-observe@{47,115,120,e04,e05}.service` with
`--now`. Do not disable `traffic-slb-feed@` or the existing load collectors.

### Direct staging and restoration (isolated environments only)

All five installed IDs are serving production. The examples below describe
initial provisioning. Do not stop a production feed, replace live state or
use a self-signed front on a serving node.

`slb_stage.py` only provisions the isolated path. `setup` is once per fleet,
not per addition. The private CA stays under `/etc/traffic-slb/issuer` on
minipc. Each worker generates its own key and supplies a CSR. The separate
90-day loopback front certificate is self-signed; use the local `front.pem`
as explicit trust for directed validation only. Never attach this test
certificate to public SNI. Check independent worker leaf and CA validity,
renewal, application acceptance and safe listener handoff before cutover.

For each confirmed direct neighbor run `paths 115:120 120:115`, then
`preflight 115 120`. Run `install "$BINARY" "$APPROVED_SHA256" 115 120`
and the reverse, then `start 115 120` and `inspect 115 120`. Check each
peer on 23445 (private IP only), 23443 and 23444 (loopback), `/ready` and
every expected per-peer `slb_ready`. `extend 115 e04` or `extend 115 e05`
requires a previously staged reciprocal route. Only one hop is permitted:
115 being connected to two nodes does not let them forward to each other.
The sender projects only the pinned direct neighbor subset from the full
numeric policy. A node with no verified neighbor has no active scheduler.

Stop the corresponding `traffic-slb-feed@<id>` and isolated `traffic-slb`
to back out staging. Never remove the origin, public router, or TLS gateway.
Verify a stale sample yields readiness 503 and an independent edge 200;
resume the sender and check all peers recover. Any isolated fixture that
temporarily replaces `/run/traffic-slb/state.json` must preserve its
`traffic-feed:traffic-slb` ownership and 0640 mode. A fresh SSH receiver
must read the previous generation to prevent replay. Recheck live origin
metrics, key restrictions and SSH identity after each change.

The primary has restricted interpreter and `/opt` traversal. Do not broaden
directory permissions. Build `./cmd/traffic-feed` statically with `CGO_ENABLED=0`
alongside `./cmd/traffic-slb`. For verified private neighbors only, use
`install-47 "$RECEIVER" "$FEED_SHA256" "$BINARY" "$SLB_SHA256" 47 ...`.
Its forced SSH command `traffic-feed-v1` is handled by the restricted account's
Go login executable under `/usr/local/libexec/traffic-slb/`, not a shell.
Only canonical compact, sorted JSON lines are accepted; preserve this format
for isolated tests and reconnects. `extend A B` checks both staging-only
listeners, validates direct TLS in both directions, adds only missing reciprocal
members, and rechecks readiness. It must never be used on publicly serving
fronts. Public HAProxy routing is outside this procedure.
