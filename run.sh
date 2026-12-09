#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source venv/bin/activate

LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo "======================================================"
echo "  SysPulse OS — Smart Linux System Monitor"
echo "  Local URL : http://127.0.0.1:8000"
if [ -n "${LAN_IP:-}" ]; then
  echo "  LAN URL   : http://${LAN_IP}:8000"
fi
echo "  API Docs  : http://127.0.0.1:8000/docs"
echo "  Press Ctrl+C to stop the server."
echo "======================================================"

exec python3 -m uvicorn main:app --app-dir backend --host 0.0.0.0 --port 8000
