# Token secondary locked control

This document covers the locked **preview socket only**. Historical
two-record examples below do not apply to the live three-record set.
For three records, send `expected` and `target` maps with exact keys
`47`, `115`, `120`, integer weights summing to 100 and 47 positive. A
two-record preview cannot match a three-record snapshot. The separately
deployed, authenticated manual writer has a different socket and service;
see [rollout-adapter-README.md](rollout-adapter-README.md).

This is a local-only, permanently locked preview service. The active HTTP
handler has no AliDNS client, credentials, record identifiers, or write
backend. `POST /apply` returns HTTP 423 unconditionally. The mockable adjustment
coordinator is not constructed by the service and is exercised only by unit
tests.

## Runtime boundary

- Unix socket: `/run/token-secondary-control/control.sock`
- Socket owner: root, initial mode `0600`, explicit ACL `u:65532:rw`.
  The handler additionally checks `SO_PEERCRED` for UID `65532`.
- Service owner: a systemd-assigned dynamic UID; no root privileges, network,
  or credentials
- Snapshot input: `/run/uptime-traffic/status.json`, read-only
- HTTP routes: `GET /status`, `POST /preview`, and permanently locked
  `POST /apply`
- The source is bound read-only into the service's private mount namespace.
  The Pod mounts only the separate control socket directory read-only.

Only the socket is enabled at boot, not any traffic or DNS change. A read-only
directory mount permits connecting to the existing socket without giving the
Pod a way to replace it. The host does not need a UID 65532 account. Other
ordinary local users cannot open the socket and even a privileged process
using a different UID cannot read status or obtain a preview.

`GET /status` always reports `locked: true` and
`reason: "acceptance_required"`. When the snapshot is fresh and unambiguous it
also returns only its observation time, weighted/primary-only flags, and the
two percentages. It never returns the snapshot's address, record IDs, values,
credentials, SDK data, or errors. Snapshot freshness is five minutes; timestamps
more than 30 seconds in the future, unknown/error states, inconsistent
percentages, and malformed data fail closed.

`POST /preview` accepts exactly:

```json
{"secondaryPercent": 20, "expected": 0}
```

Both values must be JSON integers from 0 through 100. `expected` is compared
with the current integer secondary percentage before a preview is returned.
Non-integral live percentages fail with `state_unrepresentable`; a mismatch
returns HTTP 409. A fresh, matching request returns the requested primary and
secondary percentages with `locked: true` and `reason: "acceptance_required"`.
It makes no changes. `POST /apply` ignores its body and always returns HTTP 423
with `{"locked":true,"reason":"acceptance_required"}`.

## AliDNS API findings and future prerequisites

The local official `alibabacloud_alidns20150109` SDK model for
`AddDomainRecordRequest` contains no record `Status` or `Weight` parameter. It
cannot create a default-disabled candidate record. The implementation contains
no `AddDomainRecord` call and must never add one as a shortcut.

Any later, separately authorized write adapter must first verify that exactly
two pre-provisioned `token.72602.space` A records exist on the `default` line:
one exact record for `47.110.67.161`, one for `115.29.224.174`; their identities,
values, TTL, enabled states, and absence of conflicting records must be checked
through `DescribeDomainRecords`. The AliDNS weight feature must already be
configured and reported enabled. The locked service cannot verify record
count or identity from the sanitized observer snapshot alone, so a fresh
snapshot is not proof that these prerequisites hold.

The official SDK exposes `UpdateDNSSLBWeight` for existing record IDs with
weights 1–100, `SetDomainRecordStatus` to enable/disable an existing record,
and `SetDNSSLBStatus` to switch weighting for a subdomain. A future adapter
must not turn weighting on or create records implicitly: the two exact records
and enabled weight policy are prerequisites. For an integer target from 1–99,
weights can sum to 100; a 0% candidate must be disabled because
`UpdateDNSSLBWeight` does not accept zero. Keep 47 enabled as the recovery
anchor. Any future failure path must read back after an ambiguous API response,
then restore and verify primary-only (`47` enabled, candidate disabled, primary
weight 100). These SDK calls are not reachable from the active service.

The mock coordinator exercises serialized compare-and-swap, durable one-use
request IDs, response-loss readback, and verified recovery to primary. Its
SQLite replay ledger requires a private directory owned by the service account
with mode `0700` and files mode `0600`. It is not configured or mounted by the
LOCKED unit. A later write service must also remain a single authority and must
receive an independently reviewed, least-privilege credential and explicit
administrator-controlled unlock only after acceptance. The current `/apply`
route cannot be enabled through a request or environment variable.

## Verify and roll back

Run tests and validate the unit files before linking them:

```sh
python3 -m unittest discover \
  -s /home/aaron/Ops/ops-private/services/token-secondary/control/tests -v
systemd-analyze verify \
  /home/aaron/Ops/ops-private/services/token-secondary/control/token-secondary-control.socket \
  /home/aaron/Ops/ops-private/services/token-secondary/control/token-secondary-control.service
```

Install the reviewed units as root-owned files and enable socket activation:

```sh
base=/home/aaron/Ops/ops-private/services/token-secondary/control
sudo install -m 0644 "$base/token-secondary-control.socket" "$base/token-secondary-control.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now token-secondary-control.socket
getfacl -n /run/token-secondary-control/control.sock
```

After the Uptime Pod is separately mounted, check `/status`, `/preview`, and
`/apply` through the Unix socket as UID `65532`. Before that mount, a local
UID-65532 check can verify peer-UID enforcement and the protocol; it does not
prove container mount behavior.

First revert the dependent dashboard and its mount. Then roll back only this candidate listener:

```sh
sudo systemctl disable --now token-secondary-control.socket
sudo systemctl stop token-secondary-control.service
sudo rm -f /etc/systemd/system/token-secondary-control.service /etc/systemd/system/token-secondary-control.socket
sudo systemctl daemon-reload
```

`RemoveOnStop=yes` removes the socket. Remove this private `control/` source
directory only if the candidate implementation itself is being discarded.
The controller itself has no cloud access or DNS write path.

## Tests

```sh
python3 -m unittest discover \
  -s /home/aaron/Ops/ops-private/services/token-secondary/control/tests -v
```

Tests use temporary snapshots, SQLite replay state, and a mock backend. They do
not import or call the AliDNS SDK.
