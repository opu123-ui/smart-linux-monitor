#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-list}"

case "$ACTION" in
  list)
    LIMIT="${2:-25}"
    ps -eo pid,user:20,pcpu,pmem,stat,ni,comm --sort=-pcpu | awk -v lim="$LIMIT" '
      BEGIN { print "["; first=1 }
      NR>1 && NR<=lim+1 {
        gsub(/"/, "\\\"", $7);
        if (!first) printf ",\n";
        first=0;
        printf "  {\"pid\": %d, \"user\": \"%s\", \"cpu\": %.1f, \"mem\": %.1f, \"stat\": \"%s\", \"nice\": %s, \"name\": \"%s\"}", $1, $2, $3+0, $4+0, $5, ($6=="-"?0:$6), $7
      }
      END { print "\n]" }
    '
    ;;

  zombies)
    ps -eo pid,ppid,user:20,stat,comm | awk '
      BEGIN { print "["; first=1 }
      NR>1 && $4 ~ /^Z/ {
        gsub(/"/, "\\\"", $5);
        if (!first) printf ",\n";
        first=0;
        printf "  {\"pid\": %d, \"ppid\": %d, \"user\": \"%s\", \"stat\": \"%s\", \"name\": \"%s\"}", $1, $2, $3, $4, $5
      }
      END { print "\n]" }
    '
    ;;

  kill)
    PID="${2:-}"
    if ! [[ "$PID" =~ ^[0-9]+$ ]] || [ "$PID" -le 1 ]; then
      echo '{"ok": false, "message": "Invalid or protected PID."}'
      exit 0
    fi
    if kill -15 "$PID" 2>/dev/null; then
      echo "{\"ok\": true, \"message\": \"SIGTERM sent to PID ${PID}.\"}"
    else
      echo "{\"ok\": false, \"message\": \"Permission denied or PID ${PID} not found.\"}"
    fi
    ;;

  renice)
    PID="${2:-}"
    VAL="${3:-0}"
    if ! [[ "$PID" =~ ^[0-9]+$ ]] || ! [[ "$VAL" =~ ^-?[0-9]+$ ]]; then
      echo '{"ok": false, "message": "Invalid PID or nice value."}'
      exit 0
    fi
    if renice -n "$VAL" -p "$PID" >/dev/null 2>&1; then
      echo "{\"ok\": true, \"message\": \"Priority of PID ${PID} set to ${VAL}.\"}"
    else
      echo "{\"ok\": false, \"message\": \"Permission denied or PID ${PID} not found.\"}"
    fi
    ;;

  *)
    echo '{"ok": false, "message": "Unknown action."}'
    ;;
esac
