#!/bin/bash
set -euo pipefail
umask 077
[[ "$(hostname)" == "worker-2.example.invalid" ]]
[[ "$(id -u)" == 0 ]]
parent=/etc/token-secondary
public=$parent/public
[[ "$(stat -c '%u:%g:%a' "$parent")" == '0:0:700' ]]
install -d -o root -g root -m 0700 "$public"
[[ "$(stat -c '%u:%g:%a' "$public")" == '0:0:700' ]]
if [[ -e "$public/fullchain.pem" || -e "$public/privkey.pem" ]]; then
    [[ -s "$public/fullchain.pem" && -s "$public/privkey.pem" ]]
fi
rm -f "$public/.privkey.next" "$public/.request.next" "$public/.token-secondary-acme-cert.upload" "$public/.token-secondary-acme-chain.upload" "$public/.fullchain.next"
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$public/.privkey.next.tmp"
chmod 0600 "$public/.privkey.next.tmp"
mv -f "$public/.privkey.next.tmp" "$public/.privkey.next"
openssl req -new -sha256 -key "$public/.privkey.next" -subj '/CN=token.gateway.invalid' -addext 'subjectAltName=DNS:token.gateway.invalid' -out "$public/.request.next.tmp"
chmod 0600 "$public/.request.next.tmp"
mv -f "$public/.request.next.tmp" "$public/.request.next"
openssl req -in "$public/.request.next" -verify -noout >/dev/null 2>&1
printf 'CSR_READY\n'
