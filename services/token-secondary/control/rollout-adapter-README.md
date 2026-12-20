# Manual Uptime DNS publishing

The authenticated panel at `https://uptime.72602.space/traffic/#allocation-control`
uses `/traffic/rollout`. The classic `/traffic/preview` and locked `/traffic/apply`
are independent. On 2026-12-20 the operator added the WRQ record in the
console with an initial three-node split of 60:30:10. Use a recent AliDNS readback for
current state; no scheduler changes the weights.

## Boundary

Only the pinned Kuma administrator can use the panel endpoint. The observer
requires a same-origin control POST. Its only writer channel is
`/run/token-secondary-control/rollout.sock`, root owned with an ACL for UID
65532. The service independently checks `SO_PEERCRED`. The writer runs as
a separate systemd DynamicUser. No cloud credential is mounted in Kubernetes.

`GET /status` reports the administrator enable gate, inventory digest `fleet`
and registered node list. `POST /apply` accepts only that `fleet`, `expected`,
`target` and a UUIDv4 `requestId`. Both maps must contain exactly the DNS
entries in `fleet.json`, excluding staged nodes, with nonnegative
integer percentages summing to 100 and at least 1% on 47. A zero pauses a
record without deleting it. Legacy writes without a revision are rejected.
The backend rechecks all pinned weighted default-line A
records for `token.72602.space`, TTL 600, before writing:

| Entry | ID | Address |
|---|---|---|
| 47 | `2084532536059148288` | `47.110.67.161` |
| 115 | `2134504684118425600` | `115.29.224.174` |
| 120 | `2134660905840538624` | `120.55.74.105` |

`DescribeDomainRecords` supplies `LbaStatus` on every record. The only other
permitted SDK calls are `UpdateDNSSLBWeight` and `SetDomainRecordStatus`.
Scope all three to `acs:alidns::<account-id>:domain/72602.space` on a
dedicated, API-only RAM user. Never use shared credentials. The application
enforces the exact set; the RAM domain scope alone does not pin record IDs.

## Install and verify on 72602-minipc

Follow the [coordinated cutover](../../token-fleet/README.md) first.

1. Install `controller.py`, `alidns_adapter.py`, `fleet.py` and `fleet.json` as root-owned 0644 files
   under `/opt/token-secondary-control/`, and the pinned official SDK and
   dependencies from `requirements-rollout.txt` into its `python/` directory.
   Keep the runtime tree root-owned and non-writable by the service.
2. Install `token-secondary-rollout.{socket,service}` under `/etc/systemd/system`
   as 0644 and `token-dns-setup` under `/usr/local/sbin` as 0755. Ensure the
   root-owned directories `/etc/token-secondary` (0700) and
   `/etc/token-secondary-control` (0755) exist. Run `systemd-analyze verify`
   on both units and `systemctl daemon-reload`.
3. Run `sudo /usr/local/sbin/token-dns-setup` in an interactive terminal.
   Confirm the dedicated identity, enter the credentials at the hidden
   prompts, and explicitly enable the service after the read-only checks.
   No DNS write occurs during setup. The root-only file
   `/etc/token-secondary/rollout-credentials.json` is 0600. The unit uses
   `LoadCredential`; the separate opt-in file is
   `/etc/token-secondary-control/rollout-enabled`. Never print either key,
   put credentials in a command line, or include them in backups or Git.
4. Verify with `sudo /usr/local/sbin/token-dns-setup --verify`,
   `systemctl is-active token-secondary-rollout.{socket,service}` and the
   authenticated panel. Anonymous requests must return 401. The private
   `StateDirectory` is resolved to its fixed systemd path before checking
   ownership and permissions. Startup verifies a real SQLite transaction
   and rejects reuse of its test UUID before serving status.

## Change and rollback

Select a target using the per-node sliders and confirm the old and
new values. A lock and durable SQLite ledger serialize manual changes and
block replay. The writer checks 47 and every node gaining weight. It raises
receiving weights before reducing donor weights to avoid overshoot. Paused
entries are prepared before enabling. A fresh matching read is required at
each step; external edits stop the transaction. Do not change
the console at the same time: AliDNS does not offer a conditional write.

The writer re-reads after lost responses. A partial failure can restore the
previous allocation only while the gate is open, the intermediate state is
owned, and 47 and all nodes regaining share pass directed checks. A verified
restoration returns `previous_restored`, not a successful publication.
Check the structured result in the service
journal, independent cloud snapshot, both authorities and two public
resolvers; verify pinned and normal HTTPS. Do not blindly retry on timeout.
The observer snapshot refreshes every two minutes. DNS response percentages
are not HTTP request percentages.

To roll traffic back, verify 47 is healthy and enabled, then choose
`回退到 47 · 100%` only after confirming shared capacity. The writer restores
primary weight 100 and pauses all other records. For console recovery, follow the same order. Never disable
weighting with multiple active records. Allow DNS caches and existing connections to drain.
`sudo /usr/local/sbin/token-dns-setup --lock` removes the publish gate and
stops the writer; it does not change DNS. Check any in-flight action before
revoking the dedicated credential or replacing the controller.

Offline verification: `python3 -IB -W error -m unittest discover -s tests -q`.
