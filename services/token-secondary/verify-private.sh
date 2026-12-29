#!/bin/sh
# Read-only checks. No HTTP request is sent through the link.
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
sh "$here/check-alias"
systemctl is-active --quiet token-secondary-origin.service
for port in 19841 19845; do
    systemctl --user is-active --quiet "token-secondary-link@$port.service"
done
binary=/opt/token-secondary/candidate/token-gateway
checksum=$(sha256sum "$binary" | cut -d' ' -f1)
ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oUpdateHostKeys=no \
    -oConnectTimeout=8 -oForwardAgent=no -oClearAllForwardings=yes -oControlPath=none \
    edge-node2-demo "sh -se -- $checksum" <<'REMOTE'
set -eu
printf '%s  %s\n' "$1" /opt/token-secondary/candidate/token-gateway | sha256sum -c --status
cd /etc/token-secondary/link
openssl x509 -in edge.pem -checkend 2592000 -noout >/dev/null
for port in 19841 19845; do
    test "$(ss -H -lnt "sport = :$port" | awk '{print $4}')" = "127.0.0.1:$port"
    result=$(timeout 8 openssl s_client -brief -tls1_3 -connect "127.0.0.1:$port" \
        -CAfile ca.pem -cert edge.pem -key edge.key -servername relay-origin.internal \
        -verify_hostname relay-origin.internal -verify_return_error </dev/null 2>&1)
    printf '%s\n' "$result" | grep -q 'Verification: OK'
    printf 'private link %s: TLS 1.3 verified\n' "$port"
done
REMOTE
sudo -n openssl x509 -in /etc/token-secondary/link/origin.pem -checkend 2592000 -noout >/dev/null
printf 'Both candidate binaries match and internal identities have >30 days remaining.\n'
