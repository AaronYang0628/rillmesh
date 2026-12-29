#!/bin/bash
set -euo pipefail
[[ "$(hostname)" == "worker-2.example.invalid" ]]
[[ "$(id -u)" == 0 ]]
public=/etc/token-secondary/public
[[ -d "$public" ]] || exit 0
rm -f "$public/.privkey.next" "$public/.request.next" "$public/.privkey.next.tmp" "$public/.request.next.tmp" "$public/.token-secondary-acme-cert.upload" "$public/.token-secondary-acme-chain.upload" "$public/.fullchain.next" "$public/fullchain.pem.next" "$public/privkey.pem.next" "$public/.fullchain.restore" "$public/.privkey.restore"
