#!/bin/sh
# Begin a maximum two-hour acceptance window. This never changes DNS.
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
sh "$here/verify-private.sh"
ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oUpdateHostKeys=no \
    -oConnectTimeout=8 -oForwardAgent=no -oClearAllForwardings=yes -oControlPath=none \
    edge-node2-demo 'sh -se' <<'REMOTE'
set -eu
cd /etc/token-secondary
if systemctl is-active --quiet token-secondary-direct.service; then
    echo 'Direct testing is already active; refusing overlapping validation rules.' >&2
    exit 1
fi
test "$(cat verification-source)" = "${SSH_CONNECTION%% *}"
test -s public/fullchain.pem
test -s public/privkey.pem
test "$(stat -Lc '%U' public/privkey.pem)" = root
case "$(stat -Lc '%a' public/privkey.pem)" in 600|400) ;; *) exit 1;; esac
openssl x509 -in public/fullchain.pem -checkend 604800 -noout >/dev/null
openssl x509 -in public/fullchain.pem -checkhost token.gateway.invalid -noout |
    grep -q 'does match certificate'
test "$(openssl x509 -in public/fullchain.pem -noout -pubkey)" = "$(openssl pkey -in public/privkey.pem -pubout)"
if nft list table ip token_secondary_candidate >/dev/null 2>&1; then exit 1; fi
if systemctl is-active --quiet token-secondary-verify.service; then exit 1; fi
nft -c -f verification.nft
trap 'systemctl stop token-secondary-verify.service token-secondary-edge.service' EXIT
systemctl start token-secondary-edge.service
curl -q --noproxy '*' -fsS --retry 5 --retry-connrefused --retry-delay 1 \
    --max-time 3 -o /dev/null http://127.0.0.1:19844/metrics
systemctl start token-secondary-verify.service
systemctl is-active --quiet token-secondary-verify.service
nft list table ip token_secondary_candidate >/dev/null
test "$(ss -H -lnt 'sport = :19843' | awk '{print $4}')" = '127.0.0.1:19843'
trap - EXIT
systemctl show token-secondary-verify.service -p ActiveState -p RuntimeMaxUSec
REMOTE
if ! python3 -IB "$here/verify-ingress.py" --receipt; then
    ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oUpdateHostKeys=no \
        -oConnectTimeout=8 -oForwardAgent=no -oClearAllForwardings=yes -oControlPath=none \
        edge-node2-demo 'systemctl stop token-secondary-verify.service token-secondary-edge.service'
    exit 1
fi
