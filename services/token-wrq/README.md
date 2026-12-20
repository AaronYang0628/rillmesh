# WRQ entry — offline onboarding

Candidate `ecs-wrq-99` → `root@120.55.74.105:22`, 2 vCPU, 2 GiB,
nominal 3 Mbps. This directory prepares artifacts only. The environment
administrator must first authorize the alias in the active 72602-minipc
SSH contract. Do not start the units or connect before that. The presence
of a local SSH stanza, known-host entry, or skill is not that authorization.

## Build and review

The root SSH configuration is a dedicated stanza on `72602-minipc`.
After authorization, verify the execution host, effective destination, SSH
host key against trusted inventory, CPU architecture, OS, NIC, free ports
and current service ownership. Obtain the actual hostname from that
verified session. Check the `basic-components/ingress-nginx-controller`
ClusterIP and HTTPS port. Never use public DNS for origin forwarding.

Run `python3 -IB prepare.py --hostname "$verified_hostname" --ingress "$verified_ingress_ip" "$new_directory"`.
The output directory must not exist. It is a disposable, credential-free
bundle with separate `edge/` and `minipc/` trees. No copied runtime state.
The source templates come from the sibling `token-secondary/` tree and
are checked for references to foreign targets. Regenerate after template
updates. Build `token-gateway` and `token-direct` using the docs repository
`scripts/token-gateway` source with `-mod=readonly -trimpath`; use the same
gateway build on both ends and verify checksums. The dedicated router uses
TCP 80/443 directly and does not install redirection or test listeners.

## Scope and activation order

- New credentials only: independent minipc link CA, server/client leafs
  with `relay-origin.internal` / `relay-edge.internal` names, and two
  separate restricted forwarding keys. Keep private keys on their owners.
  Issue `token.72602.space` on WRQ via its own CSR, ACME state and timer
  on minipc, not the 115 leaf or renewal state. ACME requires separate
  DNS-01 authorization and may only manage its own TXT challenge.
- Use `/etc/token-wrq` (0700), `/opt/token-wrq/candidate` (root owned),
  and `~/.local/state/token-wrq` (0700). The verification scripts and
  `metrics` and `acme` trees belong under `services/token-wrq/` on minipc.
  Create a dedicated Certbot venv at `acme/venv` before renewal checks.
  Verify each unit with `systemd-analyze verify` on the relevant host.
- Start the WRQ origin and its own control socket first. Loopback
  `19851` is the minipc TLS origin; `19852` is its metrics port.
  `token-wrq-link@19851` and `token-wrq-link@19855` are user units;
  restrict each key to its one loopback listener on WRQ. Both return
  to minipc port 19851. Validate both returns with `verify-private.sh`.
- The WRQ edge uses loopback `19843`/`19844` on a different machine
  from 115. Check `eth0` and cgroup v2 before using `metrics/sample.sh`.
  Only start the dedicated public listener after private link and TLS
  checks. Run `verify-ingress.py` for strict directed checks. Validate
  authenticated login, OAuth, Helper, SSE and WebSocket, cancellation,
  request integrity and no replay before any release.
- `token-wrq-metrics.service` publishes `wrq-load.json` and
  `wrq-incidents.json` in `/run/uptime-traffic`. The operator socket is
  `limit-wrq.sock`, isolated from `limit.sock`; state uses
  `/var/lib/token-wrq-limit`. Verify the dashboard tab, synchronized
  limits and error attribution. The collector must never fall back to 115.
- The DNS writer pins exactly two records. Neither a third A record
  nor automatic publication is part of this bundle. Extend the reader,
  writer, pinned identities, rollback and UI together before adding DNS.

Before publication roll back only WRQ: stop its dedicated public listener,
then its edge, metrics, user links, origin, socket and renewal timer. If
previously published, verify withdrawal and wait for cache and stream drain
before stopping any of these components. Keep the two current entries live.
