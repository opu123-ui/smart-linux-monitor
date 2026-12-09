#!/usr/bin/env bash
set -euo pipefail

# CPU usage via /proc/stat (0.2s sample)
read -r _ u1 n1 s1 i1 w1 ir1 sr1 st1 _ < /proc/stat
t1=$((u1 + n1 + s1 + i1 + w1 + ir1 + sr1 + st1))
id1=$((i1 + w1))

# Network RX/TX bytes before sleep
read -r rx1 tx1 < <(awk 'NR>2 && $1 !~ /lo:/ {rx+=$2; tx+=$10} END {printf "%.0f %.0f\n", rx+0, tx+0}' /proc/net/dev)

sleep 0.2

read -r _ u2 n2 s2 i2 w2 ir2 sr2 st2 _ < /proc/stat
t2=$((u2 + n2 + s2 + i2 + w2 + ir2 + sr2 + st2))
id2=$((i2 + w2))

read -r rx2 tx2 < <(awk 'NR>2 && $1 !~ /lo:/ {rx+=$2; tx+=$10} END {printf "%.0f %.0f\n", rx+0, tx+0}' /proc/net/dev)

dt=$((t2 - t1))
did=$((id2 - id1))
if [ "$dt" -gt 0 ]; then
  cpu_pct=$(awk -v dt="$dt" -v did="$did" 'BEGIN {printf "%.1f", (dt - did) * 100.0 / dt}')
else
  cpu_pct="0.0"
fi

rx_kbps=$(awk -v a="$rx1" -v b="$rx2" 'BEGIN {d=b-a; if(d<0) d=0; printf "%.1f", (d/1024.0)/0.2}')
tx_kbps=$(awk -v a="$tx1" -v b="$tx2" 'BEGIN {d=b-a; if(d<0) d=0; printf "%.1f", (d/1024.0)/0.2}')

# Load average & cores
read -r l1 l5 l15 _ < /proc/loadavg
cores=$(nproc 2>/dev/null || echo 1)

# Memory & Swap (MB)
read -r mem_total mem_used mem_avail mem_pct < <(free -m | awk '/^Mem:/ {
  pct = ($2 > 0) ? ($3 * 100.0 / $2) : 0;
  printf "%d %d %d %.1f\n", $2, $3, $7, pct
}')
read -r swap_total swap_used swap_pct < <(free -m | awk '/^Swap:/ {
  pct = ($2 > 0) ? ($3 * 100.0 / $2) : 0;
  printf "%d %d %.1f\n", $2, $3, pct
}')

# Root disk (GB)
read -r disk_total disk_used disk_avail disk_pct < <(df -BG / | awk 'NR==2 {
  gsub(/G/,"",$2); gsub(/G/,"",$3); gsub(/G/,"",$4); gsub(/%/,"",$5);
  printf "%.1f %.1f %.1f %.1f\n", $2+0, $3+0, $4+0, $5+0
}')

# Uptime & System Info
uptime_sec=$(awk '{printf "%d", $1}' /proc/uptime)
days=$((uptime_sec / 86400))
hours=$(( (uptime_sec % 86400) / 3600 ))
mins=$(( (uptime_sec % 3600) / 60 ))
if [ "$days" -gt 0 ]; then
  uptime_str="${days}d ${hours}h ${mins}m"
else
  uptime_str="${hours}h ${mins}m"
fi

hostname_val=$(hostname | tr -d '"')
kernel_val=$(uname -r | tr -d '"')
arch_val=$(uname -m | tr -d '"')
os_val=$(grep -m1 '^PRETTY_NAME=' /etc/os-release 2>/dev/null | cut -d= -f2- | tr -d '"' || uname -s)
ts_val=$(date -u +"%Y-%m-%dT%H:%M:%SZ")

cat << JSON
{
  "timestamp": "${ts_val}",
  "system": {
    "hostname": "${hostname_val}",
    "os": "${os_val}",
    "kernel": "${kernel_val}",
    "arch": "${arch_val}",
    "cpu_cores": ${cores},
    "uptime": "${uptime_str}",
    "uptime_sec": ${uptime_sec}
  },
  "cpu": {
    "percent": ${cpu_pct},
    "load_1m": ${l1},
    "load_5m": ${l5},
    "load_15m": ${l15}
  },
  "memory": {
    "total_mb": ${mem_total},
    "used_mb": ${mem_used},
    "available_mb": ${mem_avail},
    "percent": ${mem_pct},
    "swap_total_mb": ${swap_total},
    "swap_used_mb": ${swap_used},
    "swap_pct": ${swap_pct}
  },
  "disk": {
    "root_total_gb": ${disk_total},
    "root_used_gb": ${disk_used},
    "root_avail_gb": ${disk_avail},
    "root_percent": ${disk_pct}
  },
  "network": {
    "rx_kbps": ${rx_kbps},
    "tx_kbps": ${tx_kbps}
  }
}
JSON
