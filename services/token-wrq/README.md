# WRQ entry — third weighted token entry

Candidate `ecs-wrq-99` → `root@120.55.74.105:22`, 2 vCPU, 2 GiB,
nominal 3 Mbps. The alias is authorized for onboarding from 72602-minipc
only. Verify `hostname`, `ssh -G ecs-wrq-99`, and `sh check-alias` first.
The March 2027 public leaf was issued using a WRQ key and a dedicated
CertificateRequest. Trust and credential files remain outside Git.
Acceptance is independent of DNS publication.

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
updates. Build `token-gateway` and `token-direct` using the RillMesh repository
`scripts/token-gateway` source with `-mod=readonly -trimpath`; use the same
gateway build on both ends and verify checksums. The dedicated router uses
TCP 80/443 directly and does not install redirection or test listeners.

## Scope and activation order

- New credentials only: independent minipc link CA, server/client leafs
  with `relay-origin.internal` / `relay-edge.internal` names, and two
  separate restricted forwarding keys. Keep private keys on their owners.
  Restrict the `token-wrq` service account with `10-token-wrq.conf` and
  one `restrict,port-forwarding,permitlisten=...` key per port. Validate
  `sshd -t` and the effective root and service-account configurations before reload.
  Issue `token.72602.space` via `certificate.py` on minipc. Only the CSR and
  public chain cross hosts, not the WRQ private key. The existing HTTP-01
  ClusterIssuer is used without a DNS challenge or any new A record.
- Use `/etc/token-wrq` (0700), `/opt/token-wrq/candidate` (root owned),
  and `~/.local/state/token-wrq` (0700). The verification scripts and
  `metrics` and `cert` trees belong under `services/token-wrq/` on minipc.
  Install `token-wrq-cert.service` and `token-wrq-cert.timer` as system units.
  The timer checks the pinned public certificate daily, starts renewal inside
  30 days and refuses to restart an edge with in-flight requests. Check
  `systemctl show token-wrq-cert.service -p Result -p ExecMainStatus` and the
  WRQ CertificateRequest/Order in `application` if verification fails.
  A failed Order must be investigated before starting another request.
  To revoke, first drain WRQ, stop the timer and edge, then obtain explicit
  approval to revoke **only** the WRQ leaf via its issuing ACME service with
  its own key on WRQ. Do not revoke the Kubernetes or 115 certificates.
  Verify each unit with `systemd-analyze verify` on the relevant host.
- Start the WRQ origin and its own control socket first. Loopback
  `19851` is the minipc TLS origin; `19852` is its metrics port.
  `token-wrq-link@19851` and `token-wrq-link@19855` are user units;
  restrict each key to its one loopback listener on WRQ. Both return
  to minipc port 19851. Validate both returns with `verify-private.sh`.
  The optional `TestPrivateLink` requires `CANDIDATE_LINK_INSTANCE=wrq` on
  both ends, a private fixture instead of the WRQ origin, and the public
  listener stopped. Never run the fixture against another active origin.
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
- The operator manually enabled the WRQ A record on 2026-12-20. The
  verified initial three-node weights were 60:30:10, TTL 600. Treat WRQ
  as live. Check the current snapshot and provider before maintenance.
  No DNS action is part of the deployment bundle. See the three-node
  publisher contract in `../token-secondary/control/rollout-adapter-README.md`.

## Verified deployment

2026-12-20: gateway build `ef5abdf` (32 KiB) verified on both ends.
Both SSH paths passed TLS 1.3 checks, the private fixture passed six
parallel byte-integrity checks, SSE cancellation and non-replay. Strict
directed HTTPS and HTTP redirect passed. The login page loaded 24
same-origin browser resources with status 200; anonymous model discovery
and WebSocket attempts returned 401. User login and live inference still
require directed business acceptance. WRQ concurrency was changed from
12 to 24 and acknowledged independently of the 115 revision. Use the
authenticated observer to confirm the current runtime values.

Before publication roll back only WRQ: stop its dedicated public listener,
then its edge, metrics, user links, origin, socket and renewal timer. If
previously published, verify withdrawal and wait for cache and stream drain
before stopping any of these components. Keep the two current entries live.
