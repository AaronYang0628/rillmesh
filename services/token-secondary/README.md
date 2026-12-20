# Token second entry — candidate validation only

Run from `72602-minipc` only. `sh check-alias` must succeed before a connection.
Use only `ecs-lc-99` with the pinned SSH host key. Check the separate handoff in
`runbooks/72602/token-secondary-readiness.md`. This directory contains no
private keys, production tokens, account data or certificate files.

## Ownership

| Scope | Component |
|---|---|
| Both hosts | `/opt/token-secondary/candidate/token-gateway`, built from `scripts/token-gateway/` in docs |
| minipc | `token-secondary-origin.service`, loopback mTLS `19841`, counters `19842`; fixed private ingress HTTPS IP with the exact public SNI |
| minipc user manager | `token-secondary-link@19841` and `token-secondary-link@19845` use independent SSH connections and keys. Both share the same Internet path and SSH daemon; they do not provide independent carrier redundancy. |
| candidate | Restricted SSH user `token-secondary`, root-managed authorization file under `/var/lib/token-secondary-login/.ssh`, no login shell. Each key is restricted to a single loopback return listener. |
| candidate | `token-secondary-edge.service`, HTTPS on loopback `19843`, counters `19844`. A new TCP dial can fall back to the second return. A failed or interrupted model upload is not replayed. |
| candidate | `token-secondary-verify.service`, `token-sni` and table `ip token_secondary_candidate` for a maximum two-hour validation session. Only the exact verifier IPv4 arriving via `eth0` is redirected; raw access to ports `19846/19847` is filtered. No rules are added to the existing firewall tables. |

The verification service routes only explicit `token.72602.space` SNI to the
candidate's loopback edge and explicit `token-test.72602.space` SNI to the
unchanged experiment. Other names fail closed. Existing unrelated traffic
continues to reach the original ports. HTTP requests to the production name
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
   private material. The verification IP and host-specific nft file are
   root-only files generated from the approved SSH source, not repository
   inputs. Verify that address still matches and the dedicated table is free.
   Only then run the time-limited validation listener.
4. Run `python3 -IB verify-ingress.py` from this directory. It enforces the
   public hostname, certificate and validation IP with no DNS overrides for
   other applications. It sends unauthenticated GETs, never API keys, inference
   requests, redirected OAuth traffic or session cookies. A login page check is
   not proof of an authenticated user session.
5. Confirm both authoritative DNS servers, the cloud snapshot and the
   authenticated control UI still show 47 as the sole active destination. The
   validation service is intentionally not a public release and is not enabled
   at boot. No DNS command is part of this handoff.

## Rollback before any release

From `72602-minipc`, check the alias, stop the candidate verification unit
first and verify its private nft table is absent. Stop only candidate-owned
services. The ACME lifecycle and locked control service are separate.

```bash
sh check-alias
ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes ecs-lc-99 \
  'systemctl stop token-secondary-verify.service token-secondary-edge.service'
ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes ecs-lc-99 \
  'nft list tables | grep -F token_secondary_candidate || true'
systemctl --user stop token-secondary-link@19841 token-secondary-link@19845
sudo systemctl stop token-secondary-origin.service
```

Only if the verification unit failed to clean up its own table, inspect its
identity and remove just `ip token_secondary_candidate`. Never flush the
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
- Neither authenticated OAuth completion nor billable inference was exercised
  on the candidate. No traffic proportion was changed. There is no production
  DNS writer installed: `control/` is an authenticated, write-locked preview.
  Production activation requires separate acceptance and explicit authorization.
