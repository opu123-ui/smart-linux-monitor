#!/usr/bin/env bash
set -e
cd ~/smart-linux-monitor
pkill -f "uvicorn backend.main:app" 2>/dev/null || true
pkill -f "uvicorn main:app" 2>/dev/null || true
source venv/bin/activate

LAN_IP=$(hostname -I | awk '{print $1}')
echo "========================================================="
echo "  SysPulse OS PRO Server Starting..."
echo "  This PC (Local)   : http://127.0.0.1:8000"
echo "  Mobile / Other PC : http://${LAN_IP}:8000"
echo "  Classic UI Backup : http://${LAN_IP}:8000/classic"
echo "========================================================="

exec uvicorn backend.main:app --host 0.0.0.0 --port 8000
