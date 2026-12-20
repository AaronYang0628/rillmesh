#!/bin/sh
# Executed unprivileged over a single SSH connection. No files on the edge.
set -eu
export LC_ALL=C
test "$(id -u)" != 0
while :; do
    awk '/^cpu / {printf "ticks %.0f\nidle %.0f\n",$2+$3+$4+$5+$6+$7+$8+$9,$5+$6}
         /^cpu[0-9]+ / {cores++} END {print "cores",cores}' /proc/stat
    awk 'BEGIN {FS="[: ]+"}
         /^(MemTotal|MemAvailable|SwapTotal|SwapFree):/ {printf "%s %.0f\n",$1,$2*1024}' /proc/meminfo
    awk '{print "load1",$1;print "load5",$2;print "load15",$3}' /proc/loadavg
    awk '/^some / {split($2,p,"="); print "pressure",p[2]}' /proc/pressure/memory
    awk '{print "uptime",$1}' /proc/uptime
    for direction in rx tx; do
        read -r bytes < "/sys/class/net/eth0/statistics/${direction}_bytes"
        printf '%s %s\n' "$direction" "$bytes"
    done
    # Count established connections to the private edge TLS listener only.
    awk '$2 ~ /:4D83$/ && $4=="01" {n++} END {print "tcp",n+0}' /proc/net/tcp
    for role in edge direct; do
        dir="/sys/fs/cgroup/system.slice/token-secondary-$role.service"
        printf '%sId %s\n' "$role" "$(stat -Lc %i "$dir")"
        for field in current peak max; do
            read -r n < "$dir/memory.$field"
            printf '%s_%s %s\n' "$role" "$field" "$n"
        done
        awk -v role="$role" '/^oom_kill / {print role "_killed",$2}' "$dir/memory.events"
    done
    curl -q -fsS --noproxy '*' --max-time 3 http://127.0.0.1:19844/metrics |
        awk '/^relay_((requests|failures|encoded|plain_bytes|wire_bytes|rejected)_total|inflight|peak_hour|limit|started_ms) [0-9]+$/ {print $1,$2}'
    echo END
    sleep 10
done
