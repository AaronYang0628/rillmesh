#!/bin/bash
set -euo pipefail
umask 077
ACME=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
RUNTIME=/home/meshoperator/.local/state/token-secondary/acme
STATE=$RUNTIME/state
CURRENT_CERT=$STATE/current-cert.pem
EXPECTED_HOST=worker-2.example.invalid
DOMAIN=token.gateway.invalid
[[ "$(hostname)" == gateway-controller ]] || { echo 'Refusing: execution host is not gateway-controller' >&2; exit 2; }
mkdir -p "$STATE" "$RUNTIME/config" "$RUNTIME/work" "$RUNTIME/logs"
chmod 0700 "$RUNTIME" "$STATE" "$RUNTIME/config" "$RUNTIME/work" "$RUNTIME/logs"
exec 9>"$STATE/renew.lock"
flock -n 9 || { echo 'Another token-secondary ACME run is active'; exit 0; }
verify_alias() {
    [[ "$(hostname)" == gateway-controller ]] || { echo 'Refusing: execution host changed' >&2; return 2; }
    local cfg target port user
    cfg=$(ssh -G edge-node2-demo 2>/dev/null) || { echo 'Refusing: edge-node2-demo SSH configuration is unavailable' >&2; return 2; }
    target=$(awk '$1=="hostname" {print $2; exit}' <<<"$cfg")
    port=$(awk '$1=="port" {print $2; exit}' <<<"$cfg")
    user=$(awk '$1=="user" {print $2; exit}' <<<"$cfg")
    [[ "$target" == 198.51.100.12 && "$port" == 22 && "$user" == root ]] || { echo 'Refusing: edge-node2-demo no longer matches 198.51.100.12:22 as root' >&2; return 2; }
}
candidate_ssh() {
    verify_alias
    ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=20 -o ServerAliveCountMax=3 edge-node2-demo "$@"
}
candidate_put() {
    local source=$1 destination=$2
    verify_alias
    scp -q -o BatchMode=yes -o ConnectTimeout=20 "$source" "edge-node2-demo:$destination"
}
candidate_get() {
    local source=$1 destination=$2
    verify_alias
    scp -q -o BatchMode=yes -o ConnectTimeout=20 "edge-node2-demo:$source" "$destination"
}
remote_serial() {
    candidate_ssh 'bash -s' <<REMOTE
set -eu
[[ "\$(hostname)" == "$EXPECTED_HOST" ]]
[[ "\$(id -u)" == 0 ]]
p=/etc/token-secondary/public
if [[ -s "\$p/fullchain.pem" && -s "\$p/privkey.pem" ]]; then
    openssl x509 -in "\$p/fullchain.pem" -noout -serial | cut -d= -f2
elif [[ ! -e "\$p/fullchain.pem" && ! -e "\$p/privkey.pem" ]]; then
    printf 'MISSING\\n'
else
    exit 30
fi
REMOTE
}
is_renewal=0
if [[ -s "$CURRENT_CERT" ]]; then
    local_serial=$(openssl x509 -in "$CURRENT_CERT" -noout -serial | cut -d= -f2)
    remote_now=$(remote_serial)
    [[ "$local_serial" == "$remote_now" ]] || { echo 'Refusing: local ACME certificate and 115 installed certificate differ' >&2; exit 3; }
    if [[ ! -e "$STATE/revoked" ]] && openssl x509 -in "$CURRENT_CERT" -checkend 2592000 -noout >/dev/null 2>&1; then
        echo 'Current candidate certificate matches 115 and remains valid for more than 30 days; no issuance needed'
        exit 0
    fi
    is_renewal=1
else
    remote_now=$(remote_serial)
    [[ "$remote_now" == MISSING ]] || { echo 'Refusing: 115 already has a certificate but this dedicated ACME state has no matching certificate record' >&2; exit 3; }
fi
tmp=$(mktemp -d "$STATE/.issue.XXXXXX")
chmod 0700 "$tmp"
remote_stage=0
installed=0
cleanup() {
    rc=$?
    if [[ "$remote_stage" == 1 && "$installed" == 0 ]]; then
        candidate_ssh 'bash -s' < "$ACME/bin/remote-clean-stage.sh" >/dev/null 2>&1 || true
    fi
    rm -rf "$tmp"
    exit "$rc"
}
trap cleanup EXIT
candidate_ssh 'bash -s' < "$ACME/bin/remote-new-csr.sh" >/dev/null
remote_stage=1
candidate_get /etc/token-secondary/public/.request.next "$tmp/request.csr"
chmod 0600 "$tmp/request.csr"
export HTTP_PROXY=http://10.224.0.10:17890 HTTPS_PROXY=http://10.224.0.10:17890 http_proxy=http://10.224.0.10:17890 https_proxy=http://10.224.0.10:17890
"$ACME/venv/bin/certbot" certonly \
    --non-interactive --agree-tos --register-unsafely-without-email --no-eff-email \
    --manual --preferred-challenges dns \
    --manual-auth-hook "$ACME/bin/alidns-hook.sh auth" \
    --manual-cleanup-hook "$ACME/bin/alidns-hook.sh cleanup" \
    --config-dir "$RUNTIME/config" --work-dir "$RUNTIME/work" --logs-dir "$RUNTIME/logs" \
    --csr "$tmp/request.csr" \
    --cert-path "$tmp/cert.pem" --chain-path "$tmp/chain.pem" --fullchain-path "$tmp/fullchain.pem"
[[ -s "$tmp/cert.pem" && -s "$tmp/chain.pem" && -s "$tmp/fullchain.pem" ]]
openssl x509 -in "$tmp/cert.pem" -checkhost "$DOMAIN" -noout >/dev/null
openssl x509 -in "$tmp/cert.pem" -checkend 0 -noout >/dev/null
openssl verify -purpose sslserver -verify_hostname "$DOMAIN" -CAfile /etc/ssl/certs/ca-certificates.crt -untrusted "$tmp/chain.pem" "$tmp/cert.pem"
csr_hash=$(openssl req -in "$tmp/request.csr" -pubkey -noout 2>/dev/null | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')
cert_hash=$(openssl x509 -in "$tmp/cert.pem" -pubkey -noout 2>/dev/null | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')
[[ -n "$csr_hash" && "$csr_hash" == "$cert_hash" ]]
"$ACME/venv/bin/python" - "$tmp/cert.pem" <<'PY'
import sys
from cryptography import x509
from cryptography.x509.oid import ExtensionOID
with open(sys.argv[1], 'rb') as stream:
    cert = x509.load_pem_x509_certificate(stream.read())
names = sorted(cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value.get_values_for_type(x509.DNSName))
if names != ['token.gateway.invalid']:
    raise SystemExit('certificate SAN set is outside the authorized single-name scope')
print('SAN verified: token.gateway.invalid only')
print('notBefore:', cert.not_valid_before_utc.isoformat())
print('notAfter:', cert.not_valid_after_utc.isoformat())
print('issuer:', cert.issuer.rfc4514_string())
PY
cp "$tmp/cert.pem" "$tmp/.token-secondary-acme-cert.upload"
cp "$tmp/chain.pem" "$tmp/.token-secondary-acme-chain.upload"
chmod 0600 "$tmp/.token-secondary-acme-cert.upload" "$tmp/.token-secondary-acme-chain.upload"
candidate_put "$tmp/.token-secondary-acme-cert.upload" /etc/token-secondary/public/.token-secondary-acme-cert.upload
candidate_put "$tmp/.token-secondary-acme-chain.upload" /etc/token-secondary/public/.token-secondary-acme-chain.upload
candidate_ssh 'bash -s -- '"$is_renewal" < "$ACME/bin/remote-install.sh"
installed=1
install -m 0600 "$tmp/cert.pem" "$STATE/.current-cert.pem.next"
install -m 0600 "$tmp/chain.pem" "$STATE/.current-chain.pem.next"
install -m 0600 "$tmp/fullchain.pem" "$STATE/.current-fullchain.pem.next"
mv -f "$STATE/.current-chain.pem.next" "$STATE/current-chain.pem"
mv -f "$STATE/.current-fullchain.pem.next" "$STATE/current-fullchain.pem"
mv -f "$STATE/.current-cert.pem.next" "$CURRENT_CERT"
rm -f "$STATE/revoked"
printf 'Candidate certificate installed and verified\n'
trap - EXIT
rm -rf "$tmp"
