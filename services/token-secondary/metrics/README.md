# Direct candidate metrics

Run on `72602-minipc` under the existing Uptime observer ownership. This
collector streams a fixed numeric allowlist every 10 seconds over one SSH
session to the verified `ecs-lc-99` alias. The remote shell drops privileges to
`nobody` before reading the sample script. It writes no files on that host.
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
```

The host requires `setfacl`. The directory is shared with the existing
read-only snapshot timer. Only the owner and observer UID 65532 can read this
file. `load.cjs` rejects stale, nonnumeric or inconsistent snapshots. Only
the authenticated `/traffic/load.json` route serves the projected metrics.
The service retains the last hour in RAM and `/run`; an interruption resets
the chart. The cumulative gateway counters survive collector restarts only
as long as the gateway process itself stays up.

For updates restart only `token-secondary-metrics.service`. Roll back the
observer ConfigMap first if retiring the panel. Then disable the collector:

```bash
sudo systemctl disable --now token-secondary-metrics.service
sudo rm -f /etc/systemd/system/token-secondary-metrics.service
sudo systemctl daemon-reload
rm -f /run/uptime-traffic/secondary-load.json
```

Preserve the parent directory and the independent DNS and verification files.
