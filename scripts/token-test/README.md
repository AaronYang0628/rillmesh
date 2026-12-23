# Isolated request transport test

`token-test.72602.space` measures client upload, compression, backhaul and
response streaming. The default routes produce synthetic data. The optional
GLM test uses a fixed independent provider endpoint and cannot select a
production Ingress, Sub2API instance, or database.

## Client

The transport test uses the dedicated test
credential in `~/.local/state/token-test/client.key` on `72602-minipc`
(owner-only) with model `bench-auto`: synthetic echo, no inference, no billing.
Client authentication terminates at the ECS. Use only the dedicated test key.
The gateway no longer reads `/etc/token-test/upstream` or
`/etc/token-test/upstream-key`; those files do not enable an upstream.

| Base URL | Transport body |
|---|---|
| `https://token-test.72602.space/v1` | Zstd, flushed every 64 KiB |
| `https://token-test.72602.space/raw/v1` | Identity, for comparison |

The model names listed by `GET /v1/models` are labels. Supported POST paths
under either base are `chat/completions`, `responses` and `messages`.
Use the same uncompressed JSON for both requests (limit: 16 MiB). Compare
the time to the first SSE event. Four subsequent synthetic chunks are emitted
100 ms apart. `X-Bench-Bytes` and `X-Bench-Wire-Bytes` report the original and
encoded body sizes, excluding HTTP, TCP, TLS and tunnel overhead. Compare
`X-Bench-Sha256` with the SHA-256 of the exact uploaded bytes.

## Temporary GLM inference test

When `token-test-bigmodel.service` is active, use Chat Completions with model
`glm-5.4` and the same **transport-test** client credential:

| Base URL | Transport body |
|---|---|
| `https://token-test.72602.space/glm/v1` | Zstd |
| `https://token-test.72602.space/raw/glm/v1` | Identity |

`GET /glm/v1/models` checks the private relay without invoking a model.
`POST /glm/v1/chat/completions` sends the exact decoded JSON bytes to
`https://open.bigmodel.cn/api/paas/v4/chat/completions`. Set `stream: true`
to receive the provider's SSE events. `X-Token-Test: bigmodel-test`
distinguishes the GLM route. Time to first output includes model processing,
so compare multiple equivalent requests before interpreting latency.

The relay runs as a transient `systemd-run` service, with `RuntimeMaxSec`
bounded to the authorized test window and the dedicated provider key passed
through `LoadCredential=bigmodel-key:…`. It is never enabled at boot.
Delete the temporary credential source after startup. The decoder uses
only an owner-only Unix socket and retains its isolated network namespace.
Stop `token-test-bigmodel.service` to disable only model calls. When the
service ends, GLM routes return 503 and the synthetic routes stay available.

## Operation

Run `go test ./...` and `go vet ./...` from this directory. Build the same
binary for each Linux host with `CGO_ENABLED=0 go build -trimpath -o
/tmp/opencode/token-test-bin .`. The installed path is `/opt/token-test/token-test`.
Only replace a test binary after recording the original and verifying the new
checksum. The host units in this directory are installed in `/etc/systemd/system`
except `token-test-return.service`, which belongs to the `aaron` user manager.

- `ecs-lc-99`: `token-test-edge` uses automatic Let's Encrypt issuance and
  renewal (TCP 80/443), reads only the SHA-256 of the dedicated token via
  `LoadCredential`, and has a loopback listener for private testing.
- `72602-minipc`: `token-test-origin` has only loopback and `wgtt0` in the
  `token-test` network namespace. Its only peer route is `10.78.0.1/32`.
  The Unix socket is accessible only to the owning user.
- `token-test-link` on both hosts uses `/etc/token-test/role` (`edge` or
  `origin`) and `/etc/token-test/peer.pub`. Independent private keys stay
  on their respective hosts, in `/etc/token-test/wg.key` on the edge and
  `/etc/wireguard/token-test/wg.key` on the origin. The edge uses the
  WireGuard CLI installed under `/opt/token-test`. UDP 51821 must allow
  the current home egress IP on the test account.
- `token-test-return` validates the test alias before connecting. It makes
  only loopback forwards: `127.0.0.1:19731` on the edge to the decoder socket
  and `127.0.0.1:19732` on minipc to the private edge listener. The edge
  prefers WireGuard for new requests and never retries an unfinished POST.

`GET /healthz` reports the transport (`wireguard`, `ssh` or `offline`) for
the default synthetic route. If the home IP changes, check the test security
group and handshake age. Do not modify the production IP updater. To turn off
the experiment, stop `token-test-bigmodel` if active. Disable and stop
`token-test-edge` on the test ECS, then the
user unit `token-test-return` and the system unit `token-test-origin` on
minipc, then `token-test-link` on each machine. Leave the private test
credentials and ACME state protected until the experiment is retired.
