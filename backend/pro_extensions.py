import asyncio
import io
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse

from auth import get_current_user
from database import BASH_DIR, FRONTEND_DIR, utc_now_iso
from report_gen import generate_executive_pdf

pro_router = APIRouter(tags=["Pro Extensions"])

_prev_cores: Dict[str, tuple[int, int]] = {}
_prev_ifaces: Dict[str, tuple[int, int, float]] = {}


def _read_per_core_raw() -> Dict[str, tuple[int, int]]:
    out: Dict[str, tuple[int, int]] = {}
    try:
        with open("/proc/stat", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("cpu") and len(line) > 3 and line[3].isdigit():
                    parts = line.split()
                    name = parts[0]
                    nums = [int(x) for x in parts[1:9]]
                    total = sum(nums)
                    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                    out[name] = (total, idle)
    except Exception:
        pass
    return out


def _get_per_core_cpu() -> List[Dict[str, Any]]:
    global _prev_cores
    if not _prev_cores:
        _prev_cores = _read_per_core_raw()
        time.sleep(0.12)
    cur = _read_per_core_raw()
    result: List[Dict[str, Any]] = []
    for name in sorted(cur.keys(), key=lambda x: int(x[3:])):
        t2, i2 = cur[name]
        t1, i1 = _prev_cores.get(name, (t2, i2))
        dt = t2 - t1
        di = i2 - i1
        pct = round(((dt - di) * 100.0 / dt), 1) if dt > 0 else 0.0
        result.append({"core": name.upper(), "percent": max(0.0, min(100.0, pct))})
    _prev_cores = cur
    return result


def _get_interfaces() -> List[Dict[str, Any]]:
    global _prev_ifaces
    now = time.time()
    ifaces: List[Dict[str, Any]] = []
    try:
        with open("/proc/net/dev", "r", encoding="utf-8") as f:
            lines = f.readlines()[2:]
        for line in lines:
            if ":" not in line:
                continue
            name, rest = line.split(":", 1)
            name = name.strip()
            if name == "lo":
                continue
            cols = rest.split()
            if len(cols) < 16:
                continue
            rx_bytes = int(cols[0])
            rx_pkts = int(cols[1])
            rx_errs = int(cols[2])
            tx_bytes = int(cols[8])
            tx_pkts = int(cols[9])
            tx_errs = int(cols[10])

            prev = _prev_ifaces.get(name)
            rx_kbps = 0.0
            tx_kbps = 0.0
            if prev:
                dt = max(0.2, now - prev[2])
                rx_kbps = round(max(0, rx_bytes - prev[0]) / 1024.0 / dt, 1)
                tx_kbps = round(max(0, tx_bytes - prev[1]) / 1024.0 / dt, 1)
            _prev_ifaces[name] = (rx_bytes, tx_bytes, now)

            operstate = "unknown"
            state_file = Path(f"/sys/class/net/{name}/operstate")
            if state_file.exists():
                operstate = state_file.read_text(encoding="utf-8").strip()

            ifaces.append(
                {
                    "name": name,
                    "state": operstate,
                    "rx_kbps": rx_kbps,
                    "tx_kbps": tx_kbps,
                    "rx_total_mb": round(rx_bytes / (1024 * 1024), 2),
                    "tx_total_mb": round(tx_bytes / (1024 * 1024), 2),
                    "rx_packets": rx_pkts,
                    "tx_packets": tx_pkts,
                    "errors": rx_errs + tx_errs,
                }
            )
    except Exception:
        pass
    return ifaces


def _get_temperature_c() -> Optional[float]:
    temps: List[float] = []
    thermal_root = Path("/sys/class/thermal")
    if thermal_root.exists():
        for tz in thermal_root.glob("thermal_zone*/temp"):
            try:
                raw = int(tz.read_text(encoding="utf-8").strip())
                c = raw / 1000.0 if raw > 200 else float(raw)
                if 5.0 <= c <= 125.0:
                    temps.append(c)
            except Exception:
                continue
    return round(max(temps), 1) if temps else None


def _get_tcp_states() -> Dict[str, int]:
    counts = {"ESTABLISHED": 0, "LISTEN": 0, "TIME_WAIT": 0, "OTHER": 0}
    try:
        out = subprocess.check_output(["ss", "-tan"], text=True, timeout=3, stderr=subprocess.DEVNULL)
        for line in out.splitlines()[1:]:
            parts = line.split()
            if not parts:
                continue
            st = parts[0].upper()
            if st == "ESTAB":
                counts["ESTABLISHED"] += 1
            elif st == "LISTEN":
                counts["LISTEN"] += 1
            elif st == "TIME-WAIT":
                counts["TIME_WAIT"] += 1
            else:
                counts["OTHER"] += 1
    except Exception:
        pass
    return counts


def _get_lan_ips() -> List[str]:
    ips: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        primary = s.getsockname()[0]
        s.close()
        if primary and not primary.startswith("127."):
            ips.append(primary)
    except Exception:
        pass
    try:
        raw = subprocess.check_output(["hostname", "-I"], text=True, timeout=2).strip()
        for tok in raw.split():
            if "." in tok and not tok.startswith("127.") and tok not in ips:
                ips.append(tok)
    except Exception:
        pass
    return ips or ["127.0.0.1"]


def _build_qr_svg(url: str) -> Optional[str]:
    try:
        import qrcode
        import qrcode.image.svg

        qr = qrcode.QRCode(border=2, box_size=6)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        buf = io.BytesIO()
        img.save(buf)
        return buf.getvalue().decode("utf-8")
    except Exception:
        return None


@pro_router.get("/classic")
def serve_classic_ui():
    classic_path = FRONTEND_DIR / "classic.html"
    if classic_path.exists():
        return FileResponse(str(classic_path))
    raise HTTPException(status_code=404, detail="Classic UI backup not found.")


@pro_router.get("/api/pro/deep-telemetry")
async def pro_deep_telemetry(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    cores = await asyncio.to_thread(_get_per_core_cpu)
    ifaces = await asyncio.to_thread(_get_interfaces)
    temp_c = await asyncio.to_thread(_get_temperature_c)
    tcp = await asyncio.to_thread(_get_tcp_states)

    active_viewers = 1
    main_mod = sys.modules.get("main") or sys.modules.get("backend.main")
    if main_mod and hasattr(main_mod, "ws_manager"):
        active_viewers = max(1, len(getattr(main_mod.ws_manager, "active", [])))

    return {
        "timestamp": utc_now_iso(),
        "cores": cores,
        "interfaces": ifaces,
        "temperature_c": temp_c,
        "tcp_states": tcp,
        "active_viewers": active_viewers,
    }


@pro_router.get("/api/pro/network-access")
def pro_network_access(request: Request, _user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    port = request.url.port or 8000
    ips = _get_lan_ips()
    primary_ip = ips[0]
    lan_url = f"http://{primary_ip}:{port}"
    all_urls = [f"http://{ip}:{port}" for ip in ips]
    qr_svg = _build_qr_svg(lan_url)
    return {
        "hostname": socket.gethostname(),
        "port": port,
        "primary_ip": primary_ip,
        "primary_url": lan_url,
        "all_urls": all_urls,
        "qr_svg": qr_svg,
    }


@pro_router.get("/api/pro/services")
async def pro_services(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    def _read_services() -> List[Dict[str, str]]:
        rows: List[Dict[str, str]] = []
        try:
            out = subprocess.check_output(
                ["systemctl", "list-units", "--type=service", "--state=running", "--no-pager", "--no-legend"],
                text=True,
                timeout=4,
                stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines()[:25]:
                parts = line.split(None, 4)
                if len(parts) >= 4:
                    rows.append(
                        {
                            "unit": parts[0],
                            "load": parts[1],
                            "active": parts[2],
                            "sub": parts[3],
                            "description": parts[4] if len(parts) > 4 else "",
                        }
                    )
        except Exception:
            pass
        return rows

    return {"services": await asyncio.to_thread(_read_services)}


@pro_router.get("/api/pro/speedtest/ping")
def pro_speedtest_ping(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"ok": True, "ts": time.time()}


@pro_router.get("/api/pro/speedtest/download")
def pro_speedtest_download(_user: Dict[str, Any] = Depends(get_current_user)):
    # 2 MB binary chunk for LAN/Wi-Fi download speed measurement
    payload = b"\x55" * (2 * 1024 * 1024)
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


@pro_router.post("/api/pro/speedtest/upload")
async def pro_speedtest_upload(request: Request, _user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    t0 = time.perf_counter()
    body = await request.body()
    elapsed = max(0.001, time.perf_counter() - t0)
    mbps = round((len(body) * 8.0) / (elapsed * 1_000_000.0), 2)
    return {"ok": True, "bytes": len(body), "elapsed_sec": round(elapsed, 4), "mbps": mbps}


@pro_router.get("/api/pro/report/pdf")
async def pro_generate_pdf(current_user: Dict[str, Any] = Depends(get_current_user)):
    def _build() -> Path:
        metrics = json.loads(subprocess.check_output(["bash", str(BASH_DIR / "system_metrics.sh")], text=True, timeout=10))
        procs = json.loads(subprocess.check_output(["bash", str(BASH_DIR / "process_manager.sh"), "list", "10"], text=True, timeout=10))
        audit = json.loads(subprocess.check_output(["bash", str(BASH_DIR / "security_audit.sh")], text=True, timeout=10))
        cpu_p = float(metrics.get("cpu", {}).get("percent", 0))
        mem_p = float(metrics.get("memory", {}).get("percent", 0))
        disk_p = float(metrics.get("disk", {}).get("root_percent", 0))
        score = max(0, min(100, int(100 - (cpu_p * 0.25 + mem_p * 0.25 + disk_p * 0.15))))
        diag = {
            "health_score": score,
            "status": "OPTIMAL" if score >= 80 else ("ELEVATED" if score >= 55 else "CRITICAL"),
            "recommendations": ["Generated from SysPulse OS PRO Control Center."],
        }
        return generate_executive_pdf(current_user["username"], metrics, diag, procs, audit)

    pdf_path = await asyncio.to_thread(_build)
    return FileResponse(str(pdf_path), media_type="application/pdf", filename=pdf_path.name)
