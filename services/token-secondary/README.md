# Token second entry — manual weighted DNS

As of 2026-12-20 the operator completed an actual browser login, then
published the weighted default A records from the AliDNS console. API
readback: `47.110.67.161` ID `2084532536059148288` weight 90 and
`115.29.224.174` ID `2134504684118425600` weight 10, both enabled, TTL 600.
Both authorities returned the secondary independently. The operator later
adjusted the weights to 80:20 from Uptime, then registered the independent
third entry in AliDNS. For the verified three-record set and current rollback
procedure use `control/rollout-adapter-README.md`. Check current identities, weights
and health before any new change. There is no automatic schedule.
For rollback verify 47 is healthy and enabled, use the panel's rollback
or set 47 to 100 and pause 115 and 120 in the console. Check the API,
both authorities and public resolvers. Leave the two compressed entries
running to drain DNS caches and ongoing streams. Never disable the
weighted policy with multiple records enabled.

Run from `72602-minipc` only. `sh check-alias` must succeed before a connection.
Use only `ecs-lc-99` with the pinned SSH host key. Check the separate handoff in
`runbooks/72602/token-secondary-readiness.md`. This directory contains no
private keys, production tokens, account data or certificate files.

## Ownership

| Scope | Component |
|---|---|
| Both hosts | `/opt/token-secondary/candidate/token-gateway`, built from `scripts/token-gateway/` in RillMesh |
| minipc | `token-secondary-origin.service`, loopback mTLS `19841`, counters `19842`; fixed private ingress HTTPS IP with the exact public SNI |
| minipc user manager | `token-secondary-link@19841` and `token-secondary-link@19845` use independent SSH connections and keys. Both share the same Internet path and SSH daemon; they do not provide independent carrier redundancy. |
| candidate | Restricted SSH user `token-secondary`, root-managed authorization file under `/var/lib/token-secondary-login/.ssh`, no login shell. Each key is restricted to a single loopback return listener. |
| candidate | `token-secondary-edge.service`, HTTPS on loopback `19843`, counters `19844`. A new TCP dial can fall back to the second return. A failed or interrupted model upload is not replayed. |
| candidate | `token-secondary-direct.service` runs `token-direct -direct-test` without a timeout. Its private `ip token_secondary_direct` table redirects local eth0 ports 443/80 to 19848/19849 only after both listeners signal ready. Direct connections to the internal ports are dropped. |

The direct-test service routes only explicit `token.72602.space` SNI to the
candidate's loopback edge and explicit `token-test.72602.space` SNI to the
unchanged experiment. Other names fail closed. HTTP requests to the production name
receive a 308 redirect; the experiment's HTTP handler retains its own ACME
path. Never use the experiment to accept any production credential or data.

## Configuration and identity

Host-local root directory `/etc/token-secondary` has mode `0700`. The
origin's `origin.conf` specifies `ORIGIN_BIND` on loopback and `INGRESS_ADDR`
from the checked `basic-components/ingress-nginx-controller` ClusterIP and
HTTPS port. The edge's `edge.conf` selects `ORIGIN_ADDR` and `BACKUP_ADDR`,
both loopback. Never use public service DNS to resolve the upstream.

The private link CA belongs to minipc only (`issuer/`). Leaf private keys are
created on the signing request's own host; transfer only CSRs and public
certificates. Use separate `serverAuth` (`relay-origin.internal`) and
`clientAuth` (`relay-edge.internal`) leafs in `link/`. The edge's public
certificate is an independent identity in `public/`. All units read private
material through systemd `LoadCredential`. Rotate internal leafs before their
one-year lifetime ends. A compromised link identity requires stopping both
ends, replacing trust on both ends and verifying mTLS again before use.
Revoke SSH access by disabling the two private link units, removing their
dedicated authorizations and closing their existing forwarding sessions.

## Acceptance

1. Build the exact checked revision, verify SHA-256 on each host and validate
   the service files with `systemd-analyze verify`. Verify loopback listeners,
   the absence of public dial targets and the existing ingress certificate.
2. With public ingress disabled, exercise `TestPrivateLink` with the real
   dedicated link identities and the private `.invalid` fixture. Temporarily
   replace only the stopped candidate origin with the bounded test receiver.
   Both endpoints are restricted to loopback. Stop the fixture, remove its test
   binary and restore the normal origin only after all assertions succeed.
3. Check the certificate chain, SAN, expiry and key match without printing
   private material. The old `token-secondary-verify.service` was stopped
   when the user accepted the limited test. Do not run `start-validation.sh`
   while direct testing is active. The new service and both gateway units
   are enabled at boot; `20-direct.conf` is installed in the candidate edge
   and origin unit drop-in directories. Both user link instances are enabled.
4. Run `python3 -IB verify-ingress.py --direct --receipt` from this directory.
   It enforces the public hostname and candidate leaf with no DNS overrides for
   other applications. It sends unauthenticated GETs, never API keys, inference
   requests, redirected OAuth traffic or session cookies. A login page check is
   not proof of an authenticated user session.
5. Check that the two authorities each answer with one allowed address,
   and the cloud snapshot and authenticated control UI show the authorized
   weights. A single response or an HTTP counter cannot verify the weights.

## Compression threshold

The 32 KiB build (`3896140` in docs) accepts up to 10 MiB on the same
three JSON POST routes. Both loopback `/metrics` endpoints report
`relay_threshold_bytes 32768` (origin `19842`, edge `19844`). Only completed
encodings count toward `relay_encoded_total`; the threshold is the byte
length of the entire unencoded JSON body, not a model token count.

Before a binary change verify both mTLS returns and check `relay_inflight`
on both hosts for a drained window. When lowering the minimum, deploy the
origin **first** so the previous edge remains compatible. Verify its new
minimum before updating the edge. Roll back with the checked
`token-gateway.before-32k` copies in the opposite order: drain and restore
the edge first, then the origin. Never pair a 32 KiB edge with a 128 KiB
decoder. Recheck `verify-private.sh`, `verify-ingress.py --direct`, limits,
and counters after activation. Process counters begin again at restart.

## Concurrent requests

The initial canary setting was 16 (adjustable 8–24). The edge reports the effective
limit back to the origin over its existing mTLS tunnel every two seconds.
Use `115 · 压缩` in Uptime to change it and verify both reported values;
roll back by applying the previous limit. A 409 means stale state or no
recent acknowledgement. No process restart is needed. The history retains
events for an hour, totals reset per process. No new network port is opened.

On minipc install `token-secondary-limit.socket` in `/etc/systemd/system`
and `30-limit.conf` in `/etc/systemd/system/token-secondary-origin.service.d`.
Before starting, provision `/etc/token-secondary/operator.sha256` as root,
mode 0600, containing only the lowercase SHA-256 hex of the exact verified
Kuma administrator username (UTF-8, no newline in hash input). Re-pin on
administrator rename. This is an allowlist, not an authentication token.
The socket publishes this identifier under `/run/token-secondary-control/`
and grants only UID 65532 access to `limit.sock`. The origin receives the
socket from systemd, keeps the revision in its private StateDirectory
`/var/lib/token-secondary-limit/limit.json` and audits numeric changes in
the service journal. Check `systemd-analyze verify`, `daemon-reload`, replace
the paired binaries while the route is drained, start origin then edge and
check the control readback, `verify-private.sh` and `verify-ingress.py --direct`.
The installed `token-gateway.before-queue` supports hot limits but no
burst queue; `token-gateway.before-limit` also requires reverting `30-limit.conf`,
the socket, the secondary sampler and panel. Preserve the persisted state.

## Service teardown only after verified DNS rollback and drain

From `72602-minipc`, check the alias, disable the direct listener first and
verify its private nft table is absent. Stop only candidate-owned
services. The ACME lifecycle and locked control service are separate.

```bash
sh check-alias
ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes ecs-lc-99 \
  'systemctl disable --now token-secondary-direct.service token-secondary-edge.service'
ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes ecs-lc-99 \
  'nft list tables | grep -F token_secondary_direct || true'
systemctl --user disable --now token-secondary-link@19841 token-secondary-link@19845
sudo systemctl disable --now token-secondary-origin.service
```

Only if the direct unit failed to clean up its own table, inspect its
identity and remove just `ip token_secondary_direct`. Never flush the
ruleset. If production traffic has subsequently been authorized, first
confirm a healthy primary and verified DNS rollback and allow cached and
existing connections to drain before stopping the candidate.

## 2026-12-20 acceptance evidence

- Both amd64 gateway binaries matched. Both private returns verified TLS 1.3
  and distinct client/server identities. `TestPrivateLink` used the isolated
  `.invalid` receiver to verify six concurrent compressed requests and their
  checksums, first SSE event delivery and cancellation, and a deliberately
  lost backend response with exactly one delivery. Local tests also covered
  host rejection, OAuth callback forwarding, WebSocket upgrade and recovery.
- Run `sh verify-private.sh` for link-only checks. `sh start-validation.sh`
  is an explicitly authorized operation; it starts the edge and validation
  unit, checks the source restriction and writes only a timestamp and fixed
  success classification to `/run/uptime-traffic/validation.json`.
- The 09:54 CST source-limited verification checked the public CA chain,
  hostname, pinned candidate leaf, HTTP 308 redirect, `/health`, HTML root
  with Helper marker, login page, public settings, Helper health and the
  expected unauthenticated `/v1/models` rejection. All checks also succeeded
  with the primary return stopped; both links verified again after restoration.
  The verification rule expires after two hours. The public experiment retained
  its independent TLS identity and synthetic mode.
- The operator subsequently confirmed a successful streaming inference through
  the candidate and a Windows HTTPS check after direct testing was authorized.
  Both SNI routes passed verification before and after stopping the temporary
  listener. The operator later confirmed a complete third-party sign-in
  through 115. With the 16-request cap and bounded GET/HEAD queue, all 32
  concurrent HTTP/2 health requests and 24 same-host login page resources
  returned 200. See `control/rollout-adapter-README.md` for the separately
  authorized Uptime writer, verified 80:20 transition and manual rollback.
