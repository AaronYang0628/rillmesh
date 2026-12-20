#!/bin/bash
set -euo pipefail
umask 077
ACME=/home/aaron/Ops/ops-private/services/token-secondary/acme
RUNTIME=/home/aaron/.local/state/token-secondary/acme
STATE=$RUNTIME/state
exec 9>"$STATE/renew.lock"
flock -n 9 || { echo 'Another certificate operation is in progress'; exit 2; }
EXPECTED_HOST=iZbp1cdwu1499u129i6plsZ
[[ "$(hostname)" == 72602-minipc ]] || { echo 'Refusing: execution host is not 72602-minipc' >&2; exit 2; }
[[ -s "$STATE/current-cert.pem" ]] || { echo 'No dedicated token-secondary certificate is recorded' >&2; exit 2; }
verify_alias() {
    [[ "$(hostname)" == 72602-minipc ]] || return 2
    cfg=$(ssh -G ecs-lc-99 2>/dev/null) || return 2
    target=$(awk '$1=="hostname" {print $2; exit}' <<<"$cfg")
    port=$(awk '$1=="port" {print $2; exit}' <<<"$cfg")
    user=$(awk '$1=="user" {print $2; exit}' <<<"$cfg")
    [[ "$target" == 115.29.224.174 && "$port" == 22 && "$user" == root ]]
}
verify_alias || { echo 'Refusing: ecs-lc-99 alias mismatch' >&2; exit 2; }
local_serial=$(openssl x509 -in "$STATE/current-cert.pem" -noout -serial | cut -d= -f2)
remote_state=$(ssh -o BatchMode=yes -o ConnectTimeout=20 ecs-lc-99 'set -eu; test "$(hostname)" = "iZbp1cdwu1499u129i6plsZ"; test "$(id -u)" = 0; if systemctl is-active --quiet token-secondary-edge; then printf active; else serial=$(openssl x509 -in /etc/token-secondary/public/fullchain.pem -noout -serial | cut -d= -f2); printf "inactive:%s" "$serial"; fi')
[[ "$remote_state" == "inactive:$local_serial" ]] || { echo 'Refusing: edge must be inactive and the dedicated local/115 certificate must match' >&2; exit 3; }
[[ -t 0 ]] || { echo 'Revocation requires an interactive terminal and explicit confirmation' >&2; exit 3; }
read -r -p 'Type REVOKE TOKEN SECONDARY to revoke its current production certificate: ' answer
[[ "$answer" == 'REVOKE TOKEN SECONDARY' ]] || { echo 'Revocation cancelled'; exit 1; }
export HTTP_PROXY=http://192.168.0.25:17890 HTTPS_PROXY=http://192.168.0.25:17890 http_proxy=http://192.168.0.25:17890 https_proxy=http://192.168.0.25:17890
marker_tmp=$STATE/.revoked.$$.tmp
: > "$marker_tmp"
chmod 0600 "$marker_tmp"
mv -f "$marker_tmp" "$STATE/revoked"
"$ACME/venv/bin/certbot" revoke --non-interactive --no-eff-email \
    --config-dir "$RUNTIME/config" --work-dir "$RUNTIME/work" --logs-dir "$RUNTIME/logs" \
    --cert-path "$STATE/current-cert.pem" --reason unspecified --no-delete-after-revoke
printf 'Revocation completed; the next ACME timer run will obtain a replacement certificate\n'
