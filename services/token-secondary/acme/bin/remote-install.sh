#!/bin/bash
set -euo pipefail
umask 077
renewal=${1:-0}
[[ "$renewal" == 0 || "$renewal" == 1 ]]
[[ "$(hostname)" == "worker-2.example.invalid" ]]
[[ "$(id -u)" == 0 ]]
parent=/etc/token-secondary
public=$parent/public
[[ "$(stat -c '%u:%g:%a' "$parent")" == '0:0:700' ]]
[[ "$(stat -c '%u:%g:%a' "$public")" == '0:0:700' ]]
key=$public/.privkey.next
request=$public/.request.next
cert_upload=$public/.token-secondary-acme-cert.upload
chain_upload=$public/.token-secondary-acme-chain.upload
fullchain_next=$public/.fullchain.next
[[ -s "$key" && -s "$request" && -s "$cert_upload" && -s "$chain_upload" ]]
openssl x509 -in "$cert_upload" -checkhost token.gateway.invalid -noout >/dev/null 2>&1
openssl x509 -in "$cert_upload" -checkend 0 -noout >/dev/null 2>&1
openssl verify -purpose sslserver -verify_hostname token.gateway.invalid -CAfile /etc/ssl/certs/ca-certificates.crt -untrusted "$chain_upload" "$cert_upload" >/dev/null
key_hash=$(openssl pkey -in "$key" -pubout -outform DER 2>/dev/null | sha256sum | awk '{print $1}')
request_hash=$(openssl req -in "$request" -pubkey -noout 2>/dev/null | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')
cert_hash=$(openssl x509 -in "$cert_upload" -pubkey -noout 2>/dev/null | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')
[[ -n "$key_hash" && "$key_hash" == "$request_hash" && "$key_hash" == "$cert_hash" ]]
cat "$cert_upload" "$chain_upload" > "$fullchain_next"
chmod 0600 "$fullchain_next"
backup=$(mktemp -d "$public/.token-secondary-acme-rollback.XXXXXX")
chmod 0700 "$backup"
had_pair=0
if [[ -e "$public/fullchain.pem" || -e "$public/privkey.pem" ]]; then
    [[ -s "$public/fullchain.pem" && -s "$public/privkey.pem" ]]
    install -o root -g root -m 0600 "$public/fullchain.pem" "$backup/fullchain.pem"
    install -o root -g root -m 0600 "$public/privkey.pem" "$backup/privkey.pem"
    had_pair=1
fi
installed=0
was_active=0
committed=0
rollback() {
    rc=$?
    if [[ "$committed" != 1 ]]; then
        if [[ "$installed" == 1 ]]; then
            if [[ "$had_pair" == 1 ]]; then
                install -o root -g root -m 0600 "$backup/fullchain.pem" "$public/.fullchain.restore"
                install -o root -g root -m 0600 "$backup/privkey.pem" "$public/.privkey.restore"
                mv -f "$public/.fullchain.restore" "$public/fullchain.pem"
                mv -f "$public/.privkey.restore" "$public/privkey.pem"
            else
                rm -f "$public/fullchain.pem" "$public/privkey.pem"
            fi
            if [[ "$was_active" == 1 ]]; then
                systemctl restart token-secondary-edge >/dev/null 2>&1 || true
            fi
        fi
    fi
    rm -f "$cert_upload" "$chain_upload" "$fullchain_next" "$public/.privkey.next" "$public/.request.next" "$public/.privkey.next.tmp" "$public/.request.next.tmp"
    [[ ! -d "$backup" ]] || rm -rf "$backup"
    exit "$rc"
}
trap rollback EXIT
mv -f "$fullchain_next" "$public/fullchain.pem.next"
mv -f "$public/fullchain.pem.next" "$public/fullchain.pem"
installed=1
mv -f "$key" "$public/privkey.pem.next"
mv -f "$public/privkey.pem.next" "$public/privkey.pem"
chmod 0600 "$public/fullchain.pem" "$public/privkey.pem"
[[ "$(stat -c '%u:%g:%a' "$public/fullchain.pem")" == '0:0:600' ]]
[[ "$(stat -c '%u:%g:%a' "$public/privkey.pem")" == '0:0:600' ]]
if [[ "$renewal" == 1 ]] && systemctl is-active --quiet token-secondary-edge; then
    was_active=1
    systemctl restart token-secondary-edge
    systemctl is-active --quiet token-secondary-edge
    printf 'candidate certificate installed; active edge restarted after renewal\n'
else
    printf 'candidate certificate installed; token-secondary-edge was left untouched\n'
fi
if [[ "$had_pair" == 1 ]]; then
    previous_new=$public/.previous.next
    previous_old=$public/.previous.old
    rm -rf "$previous_new"
    install -d -o root -g root -m 0700 "$previous_new"
    install -o root -g root -m 0600 "$backup/fullchain.pem" "$previous_new/fullchain.pem"
    install -o root -g root -m 0600 "$backup/privkey.pem" "$previous_new/privkey.pem"
    rm -rf "$previous_old"
    if [[ -d "$public/.previous" ]]; then mv "$public/.previous" "$previous_old"; fi
    if ! mv "$previous_new" "$public/.previous"; then
        [[ ! -d "$previous_old" ]] || mv "$previous_old" "$public/.previous"
        exit 1
    fi
    rm -rf "$previous_old"
fi
committed=1
trap - EXIT
rm -f "$cert_upload" "$chain_upload" "$public/.request.next" "$public/.privkey.next.tmp" "$public/.request.next.tmp"
rm -rf "$backup"
