#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-clear_cache}"

case "$ACTION" in
  clear_cache)
    before=$(free -m | awk '/^Mem:/ {print $7}')
    sync 2>/dev/null || true
    if [ -w /proc/sys/vm/drop_caches ]; then
      echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || true
      after=$(free -m | awk '/^Mem:/ {print $7}')
      freed=$((after - before))
      [ "$freed" -lt 0 ] && freed=0
      echo "{\"ok\": true, \"freed_mb\": ${freed}, \"message\": \"PageCache & dentries cleared. Freed ~${freed} MB.\"}"
    else
      echo "{\"ok\": true, \"freed_mb\": 0, \"message\": \"Filesystem buffers synced (run as root for kernel drop_caches).\"}"
    fi
    ;;

  clean_tmp)
    count=$(find /tmp -maxdepth 2 -type f -user "$(whoami)" -mmin +5 2>/dev/null | wc -l | tr -d ' ')
    find /tmp -maxdepth 2 -type f -user "$(whoami)" -mmin +5 -delete 2>/dev/null || true
    echo "{\"ok\": true, \"removed_files\": ${count}, \"message\": \"Cleaned ${count} temporary file(s) from /tmp.\"}"
    ;;

  large_files)
    TARGET="${2:-$HOME}"
    find "$TARGET" -maxdepth 4 -type f -printf "%s\t%p\n" 2>/dev/null | sort -rn | head -n 15 | awk -F'\t' '
      BEGIN { print "{\"files\": ["; first=1 }
      {
        size_mb = $1 / 1048576.0;
        path = $2;
        gsub(/\\/, "\\\\", path);
        gsub(/"/, "\\\"", path);
        if (!first) printf ",\n";
        first=0;
        printf "  {\"size_mb\": %.2f, \"size\": \"%.2f MB\", \"path\": \"%s\"}", size_mb, size_mb, path
      }
      END { print "\n]}" }
    '
    ;;

  *)
    echo '{"ok": false, "message": "Unknown optimizer action."}'
    ;;
esac
