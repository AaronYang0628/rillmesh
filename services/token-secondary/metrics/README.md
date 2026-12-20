# Uptime entry metrics

Run on `72602-minipc` under the existing Uptime observer ownership. This
collector streams a fixed numeric allowlist every 10 seconds over one SSH
session per host. Each unit independently checks the execution host, alias,
address and port before connecting. No fallback between hosts is allowed.
`ecs-lc-99` runs the secondary sample as `nobody`. `ecs-99` uses its existing
administrative alias with `no-new-privs` and a bounding set limited to
`dac_override` because the HAProxy master socket and filesystem require
privileged access. Its sole runtime command is `@1 show stat` followed by
`quit`. Only the fixed HTTPS frontend and default Web backend counters are
selected. Do not expose the socket, raw CSV, SSH credentials or paths to the
observer. The remote samplers write no files on either host.
All access is read-only; no request or client metadata is collected. No new
listening ports, keys or cluster permissions are required.

```bash
cd /home/aaron/Ops/ops-private/services/token-secondary/metrics
sh ../check-alias
dash -n sample.sh
sudo systemd-analyze verify --man=no "$PWD/token-secondary-metrics.service"
sudo install -m 0644 token-secondary-metrics.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now token-secondary-metrics.service
systemctl show token-secondary-metrics.service -p ActiveState -p NRestarts -p MemoryCurrent
getfacl -np /run/uptime-traffic/secondary-load.json

sudo systemd-analyze verify --man=no "$PWD/token-primary-metrics.service"
sudo install -m 0644 token-primary-metrics.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now token-primary-metrics.service
systemctl show token-primary-metrics.service -p ActiveState -p NRestarts -p MemoryCurrent
getfacl -np /run/uptime-traffic/primary-load.json
```

The host requires `setfacl`. The directory is shared with the existing
read-only snapshot timer. Only the owner and observer UID 65532 can read these
files. `load.cjs` rejects stale, nonnumeric or inconsistent snapshots. Only
the authenticated `/traffic/load.json` and `/traffic/primary-load.json`
routes serve the projected metrics. The primary reports shared 443 TCP
connections, not token HTTP requests. `memory.max=max` maps to zero as the
unlimited sentinel; it is not a zero-byte cap.
The service retains the last hour in RAM and `/run`. The secondary sampler
restores its previous chart on restart and leaves a gap at the boundary.
The cumulative gateway counters survive collector restarts only
as long as the gateway process itself stays up.

In addition to the 115 SSH stream the secondary sampler reads only
`http://127.0.0.1:19842/metrics` on minipc. The two processes have separate
restart boundaries. Upstream 5xx responses are counted only at the origin;
local busy rejections, proxy errors and invalid compressed frames are distinct.
An unavailable origin is reported as null, never a synthetic zero.

`secondary-incidents.json` stores only numeric deltas of anomalous or
incomplete intervals for up to 24 hours (9000 rows). Its columns are the
sample end timestamp, admitted requests, completed encodings, edge and
origin proxy errors, edge and origin busy rejections, upstream 5xx, and
invalid compressed frames. Multiple errors in an interval do not identify
individual failed requests. The file is restored on sampler restart and
lost on host reboot. The authenticated `/traffic/incidents.json` route
validates the schema independently of the live load snapshot.

For updates restart only the affected sampler. Roll back the
observer ConfigMap first if retiring the panel. Then disable the collector:

```bash
sudo systemctl disable --now token-primary-metrics.service
sudo rm -f /etc/systemd/system/token-primary-metrics.service
rm -f /run/uptime-traffic/primary-load.json
sudo systemctl disable --now token-secondary-metrics.service
sudo rm -f /etc/systemd/system/token-secondary-metrics.service
sudo systemctl daemon-reload
rm -f /run/uptime-traffic/secondary-load.json
rm -f /run/uptime-traffic/secondary-incidents.json
```

Preserve the parent directory and the independent DNS and verification files.
