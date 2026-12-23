# Candidate ACME lifecycle

The candidate uses a distinct Let's Encrypt account, leaf key and DNS-01
challenge. The leaf key remains on the candidate. Only the CSR and public
certificate chain cross the SSH boundary. The minipc Certbot venv is local
and ignored. Account keys, client logs, work directory and renewal state are
outside Git in `~/.local/state/token-secondary/acme/` (mode `0700`).

`token-secondary-acme.timer` runs the matching systemd oneshot. It compares
the candidate serial with the private local state and skips issuance when
more than 30 days remain. At renewal, the hook reads credential assignments
only inside the official SDK process; it is scoped to `_acme-challenge.token`
TXT, TTL 600. The cleanup checks ownership and the exact saved record before
deleting. Never add A records or change weights in this path.

The initial leaf for `token.72602.space` was installed on 2026-12-20 and
expires 2027-03-20 00:49:15 UTC. Its validation TXT was removed. The
post-install renewal check skipped issuing a replacement, as expected.
Check `systemctl show token-secondary-acme.service -p Result -p ExecMainStatus`
and `systemctl list-timers token-secondary-acme.timer`. Keep identity and
renewal files out of Git and never print private material.

If a certificate must be revoked, stop the validation and candidate edge
services after confirming they are drained. Disable the timer first if no
replacement is wanted. Run `bin/revoke-candidate.sh` interactively only after
explicit approval. The script validates the recorded serial and requires
confirmation. Do not revoke the separate Kubernetes ingress certificate.
