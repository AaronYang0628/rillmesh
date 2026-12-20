# Uptime traffic AliDNS snapshot

This host-only bridge reads the exact `token.72602.space` records through the
existing official AliDNS SDK and atomically publishes a small JSON snapshot at
`/run/uptime-traffic/status.json`. It runs as `aaron` every two minutes. It has
no TCP listener and accepts no client commands. Its only AliDNS operation is
`DescribeDomainRecords`; no write or weight-adjustment method is present in the
bridge.

The SDK reads only `ACCESS_KEY_ID` and `ACCESS_KEY_SECRET` from
`/home/aaron/.aliyun-keys` inside the process that invokes the SDK. It does not
export credentials, read other credential assignments, or print SDK errors.
The source file is expected to remain owned by `aaron` and mode `0600`.

## Snapshot

The file is replaced atomically, mode `0644`, in a directory mode `0755`.
`observedAt` is Unix epoch milliseconds. `primary` is the fixed reference
address `47.110.67.161`. `primaryOnly` is true only when the API response proves
that all exact owner-name records are A records and the only enabled,
effective address is the primary. It is false when exclusivity is not proven;
when `error` is non-null, treat false as unknown rather than as evidence of a
different address.

`weighted` reflects the AliDNS record `lba_status` field. Percentages are
reported only when all pinned records match and weighting is enabled. Other
record types, unsupported addresses, incomplete API responses, or inconsistent
weight state produce null percentages and a fixed error tag. Error tags are
limited to `sdk_unavailable`, `credential_unavailable`, `permission_denied`,
`api_unavailable`, and `state_ambiguous`.

The collector first projects the [private inventory](../token-fleet/README.md)
to `nodes.json` so monitoring can work during provider outages. `fleet` in
`status.json` must match the `revision` in `nodes.json`. `shares` and `enabled`
are keyed by stable node ID. Only a complete set of distinct, unlocked
default-line A records, TTL 600, with 47 active and effective weights summing
to 100, produces the `weights` map for manual adjustment. Disabled records
have effective weight zero. Other totals are normalized for display only.
The independent publisher checks all pinned identities before each write;
neither projection contains provider record IDs.

## Deploy

The unit files remain in this directory and are linked into systemd:

```sh
base=/home/aaron/Ops/ops-private/services/uptime-traffic
sudo systemd-analyze verify \
  "$base/uptime-traffic-alidns-snapshot.service" \
  "$base/uptime-traffic-alidns-snapshot.timer"
sudo systemctl link "$base/uptime-traffic-alidns-snapshot.service"
sudo systemctl link "$base/uptime-traffic-alidns-snapshot.timer"
sudo systemctl daemon-reload
sudo systemctl start uptime-traffic-alidns-snapshot.service
sudo systemctl enable --now uptime-traffic-alidns-snapshot.timer
```

Inspect only the non-secret snapshot and unit state:

```sh
stat -c '%a %U:%G %n' /run/uptime-traffic /run/uptime-traffic/status.json
cat /run/uptime-traffic/status.json
systemctl list-timers uptime-traffic-alidns-snapshot.timer
systemctl show uptime-traffic-alidns-snapshot.service -p Result -p ExecMainStatus
```

The observation Pod runs as UID/GID `65532`. The Uptime `traffic.yaml` manifest
mounts the snapshot directory read-only so atomic replacements are visible.
Never put credentials, provider responses, logs, or sockets in that directory.
Before removing the timer restore the preceding observer manifest without that
mount and confirm its availability.

## Tests

Run isolated tests without live credentials or network access:

```sh
PYTHONDONTWRITEBYTECODE=1 \
  /home/aaron/.local/venvs/alidns/bin/python -m unittest discover \
  -s /home/aaron/Ops/ops-private/services/uptime-traffic/tests -v
```

The tests cover rejection of incomplete sets, multiple weighted records, API failure,
additional AAAA data, fuzzy RR keyword matches, a disabled secondary, and
atomic file permissions.

## Rollback

```sh
sudo systemctl disable --now uptime-traffic-alidns-snapshot.timer
sudo systemctl stop uptime-traffic-alidns-snapshot.service
sudo rm -f \
  /etc/systemd/system/uptime-traffic-alidns-snapshot.timer \
  /etc/systemd/system/uptime-traffic-alidns-snapshot.service \
  /etc/systemd/system/timers.target.wants/uptime-traffic-alidns-snapshot.timer
sudo systemctl daemon-reload
sudo rm -f /run/uptime-traffic/status.json
sudo rmdir /run/uptime-traffic
```

Retain the source directory for rollback and redeployment.
