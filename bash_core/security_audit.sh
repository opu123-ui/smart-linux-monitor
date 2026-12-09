#!/usr/bin/env bash
set -euo pipefail

# Firewall status
fw_status="Inactive / Not Installed"
if command -v ufw >/dev/null 2>&1; then
  fw_raw=$(ufw status 2>/dev/null | head -n 1 || true)
  if [ -n "$fw_raw" ]; then
    fw_status=$(echo "$fw_raw" | tr -d '"\r\n' | sed 's/\\/\\\\/g')
  else
    fw_status="UFW Installed (needs root to inspect)"
  fi
fi

# Active users
users_json=$(who 2>/dev/null | awk '
  BEGIN { printf "["; first=1 }
  {
    line=$0; gsub(/\\/, "\\\\", line); gsub(/"/, "\\\"", line);
    if (!first) printf ", ";
    first=0;
    printf "\"%s\"", line
  }
  END { printf "]" }
')

# Open listening ports
ports_json=$(ss -tuln 2>/dev/null | awk '
  BEGIN { printf "["; first=1 }
  NR>1 && NR<=21 {
    proto=$1; addr=$5;
    gsub(/\\/, "\\\\", proto); gsub(/"/, "\\\"", proto);
    gsub(/\\/, "\\\\", addr); gsub(/"/, "\\\"", addr);
    if (!first) printf ", ";
    first=0;
    printf "{\"proto\": \"%s\", \"address\": \"%s\"}", proto, addr
  }
  END { printf "]" }
')

# Failed SSH/Auth logins (fixed: grep -c exits 1 on 0 matches)
failed_count=0
if [ -r /var/log/auth.log ]; then
  raw_count=$(grep -c "Failed password" /var/log/auth.log 2>/dev/null || true)
  raw_count=$(echo "$raw_count" | tr -dc '0-9')
  failed_count="${raw_count:-0}"
fi

cat << JSON
{
  "firewall_status": "${fw_status}",
  "active_users": ${users_json},
  "open_ports": ${ports_json},
  "failed_login_count": ${failed_count}
}
JSON
