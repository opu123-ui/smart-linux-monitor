import asyncio
import json
import os
import re
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Ensure local backend modules resolve regardless of CWD
BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from auth import (
    create_access_token,
    generate_and_store_otp,
    get_current_user,
    get_user_by_token,
    normalize_phone,
    record_login_history,
    require_admin,
    validate_password_strength,
    validate_username,
    verify_and_consume_otp,
)
from database import (
    BASH_DIR,
    FRONTEND_DIR,
    REPORTS_DIR,
    get_db,
    hash_password,
    init_db,
    log_audit,
    utc_now_iso,
    verify_password,
)
from mailer import send_support_email
from report_gen import generate_executive_pdf


# ---------------------------------------------------------------------------
# In-memory telemetry cache & WebSocket manager
# ---------------------------------------------------------------------------
class ConnectionManager:
    def __init__(self) -> None:
        self.active: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.active.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.active.discard(ws)

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        dead: List[WebSocket] = []
        for ws in list(self.active):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.active.discard(ws)


ws_manager = ConnectionManager()
latest_snapshot: Dict[str, Any] = {}
_last_alert_ts: Dict[str, float] = {}
_telemetry_task: Optional[asyncio.Task] = None


# ---------------------------------------------------------------------------
# Bash Core runner & Diagnostics engine
# ---------------------------------------------------------------------------
def run_bash_json(script_name: str, *args: str, timeout: int = 12) -> Any:
    script_path = BASH_DIR / script_name
    if not script_path.exists():
        raise HTTPException(status_code=500, detail=f"Core script missing: {script_name}")
    try:
        proc = subprocess.run(
            ["bash", str(script_path), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            raise ValueError(proc.stderr.strip() or "Empty output from script")
        return json.loads(raw)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail=f"Script {script_name} timed out.")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Bash core error ({script_name}): {exc}")


def get_settings_dict() -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = {r["key"]: r["value"] for r in rows}
    return {
        "cpu_limit": float(data.get("cpu_limit", 85.0)),
        "mem_limit": float(data.get("mem_limit", 85.0)),
        "disk_limit": float(data.get("disk_limit", 90.0)),
        "support_receiver_email": str(data.get("support_receiver_email", "admin@syspulse.local")),
    }


def compute_diagnostics(metrics: Dict[str, Any], limits: Dict[str, Any]) -> Dict[str, Any]:
    cpu_pct = float(metrics.get("cpu", {}).get("percent", 0.0))
    mem_pct = float(metrics.get("memory", {}).get("percent", 0.0))
    swap_pct = float(metrics.get("memory", {}).get("swap_pct", 0.0))
    disk_pct = float(metrics.get("disk", {}).get("root_percent", 0.0))
    load_1m = float(metrics.get("cpu", {}).get("load_1m", 0.0))
    cores = max(1, int(metrics.get("system", {}).get("cpu_cores", 1)))

    score = 100.0
    recs: List[str] = []

    if cpu_pct >= limits["cpu_limit"]:
        score -= 28
        recs.append(f"High CPU utilization ({cpu_pct:.1f}% >= {limits['cpu_limit']}%). Inspect top processes or lower priority with renice.")
    elif cpu_pct >= 65:
        score -= 12
        recs.append(f"Moderate CPU load ({cpu_pct:.1f}%). Monitor compute-heavy workloads.")

    if mem_pct >= limits["mem_limit"]:
        score -= 28
        recs.append(f"Memory pressure detected ({mem_pct:.1f}% >= {limits['mem_limit']}%). Clear PageCache or terminate idle memory hogs.")
    elif mem_pct >= 70:
        score -= 12
        recs.append(f"RAM usage elevated ({mem_pct:.1f}%). Consider clearing caches soon.")

    if disk_pct >= limits["disk_limit"]:
        score -= 25
        recs.append(f"Root filesystem critically full ({disk_pct:.1f}%). Run /tmp cleanup and inspect large files.")
    elif disk_pct >= 75:
        score -= 10
        recs.append(f"Disk space usage at {disk_pct:.1f}%. Review large files in home/log directories.")

    if swap_pct >= 50:
        score -= 10
        recs.append(f"Swap utilization at {swap_pct:.1f}%, indicating RAM spillover.")

    if load_1m > cores * 1.5:
        score -= 10
        recs.append(f"1-minute load average ({load_1m:.2f}) exceeds safe threshold for {cores} CPU core(s).")

    final_score = max(0, min(100, int(round(score))))
    if final_score >= 80:
        status_label = "OPTIMAL"
    elif final_score >= 55:
        status_label = "ELEVATED"
    else:
        status_label = "CRITICAL"

    if not recs:
        recs.append("All Linux subsystems are operating within healthy thresholds.")

    return {
        "health_score": final_score,
        "status": status_label,
        "recommendations": recs,
    }


def check_and_record_alerts(metrics: Dict[str, Any], limits: Dict[str, Any]) -> None:
    now_ts = time.time()
    now_iso = utc_now_iso()
    checks = [
        ("CPU", float(metrics["cpu"]["percent"]), float(limits["cpu_limit"])),
        ("RAM", float(metrics["memory"]["percent"]), float(limits["mem_limit"])),
        ("DISK", float(metrics["disk"]["root_percent"]), float(limits["disk_limit"])),
    ]
    new_alerts = []
    for metric_name, val, thresh in checks:
        if val >= thresh and (now_ts - _last_alert_ts.get(metric_name, 0.0)) >= 60.0:
            _last_alert_ts[metric_name] = now_ts
            sev = "CRITICAL" if val >= min(98.0, thresh + 8.0) else "WARNING"
            msg = f"{metric_name} utilization reached {val:.1f}% (threshold: {thresh:.1f}%)."
            new_alerts.append((now_iso, sev, metric_name, val, thresh, msg))

    if new_alerts:
        with get_db() as conn:
            conn.executemany(
                """
                INSERT INTO alerts (timestamp, severity, metric, value, threshold, message, resolved)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                new_alerts,
            )


def collect_and_persist_snapshot() -> Dict[str, Any]:
    metrics = run_bash_json("system_metrics.sh")
    limits = get_settings_dict()
    diagnostics = compute_diagnostics(metrics, limits)
    check_and_record_alerts(metrics, limits)

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO metrics_history (timestamp, cpu_pct, mem_pct, disk_pct, net_rx_kbps, net_tx_kbps, load_1m, health_score)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                metrics["timestamp"],
                float(metrics["cpu"]["percent"]),
                float(metrics["memory"]["percent"]),
                float(metrics["disk"]["root_percent"]),
                float(metrics["network"]["rx_kbps"]),
                float(metrics["network"]["tx_kbps"]),
                float(metrics["cpu"]["load_1m"]),
                int(diagnostics["health_score"]),
            ),
        )
        # Keep history compact (latest 600 samples)
        conn.execute(
            """
            DELETE FROM metrics_history
            WHERE id NOT IN (SELECT id FROM metrics_history ORDER BY id DESC LIMIT 600)
            """
        )
        unresolved_alerts = conn.execute("SELECT COUNT(*) AS cnt FROM alerts WHERE resolved = 0").fetchone()["cnt"]

    snapshot = {
        "metrics": metrics,
        "diagnostics": diagnostics,
        "thresholds": limits,
        "unresolved_alerts": int(unresolved_alerts),
    }
    return snapshot


async def telemetry_loop() -> None:
    global latest_snapshot
    while True:
        try:
            snap = await asyncio.to_thread(collect_and_persist_snapshot)
            latest_snapshot = snap
            if ws_manager.active:
                await ws_manager.broadcast({"type": "telemetry", "data": snap})
        except asyncio.CancelledError:
            break
        except Exception as exc:
            print(f"[telemetry_loop] warning: {exc}", file=sys.stderr)
        await asyncio.sleep(2.0)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _telemetry_task, latest_snapshot
    init_db()
    try:
        latest_snapshot = await asyncio.to_thread(collect_and_persist_snapshot)
    except Exception as exc:
        print(f"[startup] initial telemetry skipped: {exc}", file=sys.stderr)
    _telemetry_task = asyncio.create_task(telemetry_loop())
    try:
        yield
    finally:
        if _telemetry_task:
            _telemetry_task.cancel()
            try:
                await _telemetry_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="SysPulse OS — Smart Linux System Monitor",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Pydantic Request Schemas
# ---------------------------------------------------------------------------
class SendOtpReq(BaseModel):
    phone: str
    purpose: str = Field(default="register", pattern="^(register|reset)$")


class RegisterReq(BaseModel):
    full_name: str = Field(min_length=2, max_length=60)
    username: str
    phone: str
    password: str
    otp: str = Field(min_length=6, max_length=6)


class ResetPasswordReq(BaseModel):
    phone: str
    otp: str = Field(min_length=6, max_length=6)
    new_password: str


class LoginReq(BaseModel):
    identifier: str  # username or phone
    password: str


class UpdateProfileReq(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=60)
    username: Optional[str] = None
    phone: Optional[str] = None
    current_password: str


class ChangePasswordReq(BaseModel):
    current_password: str
    new_password: str


class ProcessKillReq(BaseModel):
    pid: int


class ProcessReniceReq(BaseModel):
    pid: int
    nice: int = Field(ge=-20, le=19)


class UpdateSettingsReq(BaseModel):
    cpu_limit: float = Field(ge=10, le=100)
    mem_limit: float = Field(ge=10, le=100)
    disk_limit: float = Field(ge=10, le=100)
    support_receiver_email: str = Field(min_length=5, max_length=120)


class CreateTicketReq(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    subject: str = Field(min_length=3, max_length=120)
    category: str = Field(default="Technical", max_length=40)
    message: str = Field(min_length=5, max_length=3000)


class UpdateTicketReq(BaseModel):
    status: str = Field(pattern="^(OPEN|IN_PROGRESS|RESOLVED)$")
    admin_reply: str = Field(default="", max_length=2000)


class AdminCreateUserReq(BaseModel):
    full_name: str = Field(min_length=2, max_length=60)
    username: str
    phone: str
    password: str
    role: str = Field(default="user", pattern="^(admin|user)$")


class AdminUpdateUserReq(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=60)
    username: Optional[str] = None
    phone: Optional[str] = None
    role: Optional[str] = Field(default=None, pattern="^(admin|user)$")
    is_active: Optional[bool] = None
    new_password: Optional[str] = None


# ---------------------------------------------------------------------------
# Health Check
# ---------------------------------------------------------------------------
# === SYSPULSE PRO EXTENSIONS ===
from pro_extensions import pro_router
app.include_router(pro_router)
# === END SYSPULSE PRO EXTENSIONS ===

@app.get("/api/health")
def api_health() -> Dict[str, Any]:
    return {"ok": True, "service": "SysPulse OS", "timestamp": utc_now_iso()}


# ---------------------------------------------------------------------------
# Authentication, Phone OTP & Self Account Management
# ---------------------------------------------------------------------------
@app.post("/api/auth/otp/send")
def send_otp(body: SendOtpReq) -> Dict[str, Any]:
    phone = normalize_phone(body.phone)
    with get_db() as conn:
        existing = conn.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone()
    if body.purpose == "register" and existing:
        raise HTTPException(status_code=409, detail="This phone number is already registered.")
    if body.purpose == "reset" and not existing:
        raise HTTPException(status_code=404, detail="No account found with this phone number.")
    return generate_and_store_otp(phone, body.purpose)


@app.post("/api/auth/register")
def register_user(body: RegisterReq, request: Request) -> Dict[str, Any]:
    phone = normalize_phone(body.phone)
    username = validate_username(body.username)
    validate_password_strength(body.password)

    if not verify_and_consume_otp(phone, body.otp, "register"):
        raise HTTPException(status_code=400, detail="Invalid or expired OTP code.")

    now = utc_now_iso()
    with get_db() as conn:
        if conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
            raise HTTPException(status_code=409, detail="Username is already taken.")
        if conn.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone():
            raise HTTPException(status_code=409, detail="Phone number is already registered.")
        cur = conn.execute(
            """
            INSERT INTO users (full_name, username, phone, password_hash, role, is_verified, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'user', 1, 1, ?, ?)
            """,
            (body.full_name.strip(), username, phone, hash_password(body.password), now, now),
        )
        row = conn.execute(
            "SELECT id, full_name, username, phone, role, is_verified, is_active, created_at, updated_at FROM users WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()

    user = dict(row)
    token = create_access_token(user)
    record_login_history(username, "SUCCESS", "OTP registration & auto-login", user=user, request=request)
    log_audit(username, "user", "REGISTER", f"user:{username}", f"Verified phone {phone}")
    return {"access_token": token, "token_type": "bearer", "user": user}


@app.post("/api/auth/reset-password")
def reset_password(body: ResetPasswordReq) -> Dict[str, Any]:
    phone = normalize_phone(body.phone)
    validate_password_strength(body.new_password)

    if not verify_and_consume_otp(phone, body.otp, "reset"):
        raise HTTPException(status_code=400, detail="Invalid or expired OTP code.")

    with get_db() as conn:
        row = conn.execute("SELECT id, username, role FROM users WHERE phone = ?", (phone,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Account not found.")
        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(body.new_password), utc_now_iso(), row["id"]),
        )

    log_audit(row["username"], row["role"], "PASSWORD_RESET", f"user:{row['username']}", "Reset via Phone OTP")
    return {"ok": True, "message": "Password updated successfully. You can now sign in."}


@app.post("/api/auth/login")
def login(body: LoginReq, request: Request) -> Dict[str, Any]:
    ident = body.identifier.strip()
    if not ident:
        raise HTTPException(status_code=400, detail="Enter your username or phone number.")

    lookup_phone = None
    try:
        lookup_phone = normalize_phone(ident)
    except HTTPException:
        lookup_phone = None

    with get_db() as conn:
        if lookup_phone:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? OR phone = ?",
                (ident.lower(), lookup_phone),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (ident.lower(),)).fetchone()

    if not row:
        record_login_history(ident, "FAILED", "Account not found", user=None, request=request)
        raise HTTPException(status_code=401, detail="Invalid username/phone or password.")

    user_full = dict(row)
    if not user_full["is_active"]:
        record_login_history(ident, "BLOCKED", "Account suspended", user=user_full, request=request)
        raise HTTPException(status_code=403, detail="Account is suspended. Contact an administrator.")

    if not verify_password(body.password, user_full["password_hash"]):
        record_login_history(ident, "FAILED", "Incorrect password", user=user_full, request=request)
        raise HTTPException(status_code=401, detail="Invalid username/phone or password.")

    safe_user = {k: v for k, v in user_full.items() if k != "password_hash"}
    token = create_access_token(safe_user)
    record_login_history(safe_user["username"], "SUCCESS", "Password verified", user=safe_user, request=request)
    return {"access_token": token, "token_type": "bearer", "user": safe_user}


@app.get("/api/auth/me")
def get_me(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"user": current_user}


@app.put("/api/auth/me/profile")
def update_my_profile(
    body: UpdateProfileReq,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_db() as conn:
        db_user = conn.execute("SELECT * FROM users WHERE id = ?", (current_user["id"],)).fetchone()
        if not db_user or not verify_password(body.current_password, db_user["password_hash"]):
            raise HTTPException(status_code=401, detail="Current password is incorrect.")

        new_full_name = body.full_name.strip() if body.full_name else db_user["full_name"]
        new_username = validate_username(body.username) if body.username else db_user["username"]
        new_phone = normalize_phone(body.phone) if body.phone else db_user["phone"]

        if new_username != db_user["username"]:
            if conn.execute("SELECT id FROM users WHERE username = ? AND id != ?", (new_username, current_user["id"])).fetchone():
                raise HTTPException(status_code=409, detail="Username is already taken.")
        if new_phone != db_user["phone"]:
            if conn.execute("SELECT id FROM users WHERE phone = ? AND id != ?", (new_phone, current_user["id"])).fetchone():
                raise HTTPException(status_code=409, detail="Phone number is already in use.")

        conn.execute(
            "UPDATE users SET full_name = ?, username = ?, phone = ?, updated_at = ? WHERE id = ?",
            (new_full_name, new_username, new_phone, utc_now_iso(), current_user["id"]),
        )
        updated = dict(
            conn.execute(
                "SELECT id, full_name, username, phone, role, is_verified, is_active, created_at, updated_at FROM users WHERE id = ?",
                (current_user["id"],),
            ).fetchone()
        )

    new_token = create_access_token(updated)
    log_audit(
        updated["username"],
        updated["role"],
        "UPDATE_SELF_PROFILE",
        f"user:{updated['id']}",
        f"Changed from @{current_user['username']} -> @{updated['username']}",
    )
    return {
        "ok": True,
        "message": "Profile & login ID updated successfully.",
        "access_token": new_token,
        "user": updated,
    }


@app.put("/api/auth/me/password")
def change_my_password(
    body: ChangePasswordReq,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    validate_password_strength(body.new_password)
    with get_db() as conn:
        db_user = conn.execute("SELECT password_hash FROM users WHERE id = ?", (current_user["id"],)).fetchone()
        if not db_user or not verify_password(body.current_password, db_user["password_hash"]):
            raise HTTPException(status_code=401, detail="Current password is incorrect.")
        conn.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(body.new_password), utc_now_iso(), current_user["id"]),
        )

    log_audit(current_user["username"], current_user["role"], "CHANGE_SELF_PASSWORD", f"user:{current_user['id']}", "Password changed")
    return {"ok": True, "message": "Password changed successfully."}


@app.get("/api/auth/login-history")
def my_login_history(
    limit: int = Query(default=40, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, username_attempted, phone, role, status, reason, ip_address, user_agent, timestamp
            FROM login_history
            WHERE user_id = ? OR username_attempted = ?
            ORDER BY id DESC LIMIT ?
            """,
            (current_user["id"], current_user["username"], limit),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# Live Telemetry & WebSocket
# ---------------------------------------------------------------------------
@app.get("/api/metrics/live")
async def get_live_metrics(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    global latest_snapshot
    if not latest_snapshot:
        latest_snapshot = await asyncio.to_thread(collect_and_persist_snapshot)
    return latest_snapshot


@app.get("/api/metrics/history")
def get_metrics_history(
    limit: int = Query(default=60, ge=5, le=300),
    _user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM metrics_history ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"items": [dict(r) for r in reversed(rows)]}


@app.websocket("/ws/metrics")
async def ws_metrics(websocket: WebSocket, token: str = Query(default="")):
    try:
        get_user_by_token(token)
    except HTTPException:
        await websocket.close(code=4401)
        return

    await ws_manager.connect(websocket)
    try:
        if latest_snapshot:
            await websocket.send_json({"type": "telemetry", "data": latest_snapshot})
        while True:
            # Keep connection alive; accept optional client pings
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_json({"type": "pong", "ts": utc_now_iso()})
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Process Manager
# ---------------------------------------------------------------------------
@app.get("/api/processes")
async def list_processes(
    limit: int = Query(default=25, ge=5, le=100),
    _user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    procs = await asyncio.to_thread(run_bash_json, "process_manager.sh", "list", str(limit))
    zombies = await asyncio.to_thread(run_bash_json, "process_manager.sh", "zombies")
    return {"processes": procs, "zombies": zombies}


@app.post("/api/processes/kill")
async def kill_process(
    body: ProcessKillReq,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    if body.pid == os.getpid() or body.pid <= 1:
        raise HTTPException(status_code=400, detail="Cannot terminate protected system or monitor server PID.")
    res = await asyncio.to_thread(run_bash_json, "process_manager.sh", "kill", str(body.pid))
    log_audit(admin["username"], "admin", "PROCESS_KILL", f"pid:{body.pid}", res.get("message", ""))
    return res


@app.post("/api/processes/renice")
async def renice_process(
    body: ProcessReniceReq,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    res = await asyncio.to_thread(run_bash_json, "process_manager.sh", "renice", str(body.pid), str(body.nice))
    log_audit(admin["username"], "admin", "PROCESS_RENICE", f"pid:{body.pid}", f"nice={body.nice} | {res.get('message', '')}")
    return res


# ---------------------------------------------------------------------------
# Resource Optimizer
# ---------------------------------------------------------------------------
@app.get("/api/optimizer/large-files")
async def scan_large_files(
    target: str = Query(default=""),
    _user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    scan_dir = target.strip() or str(Path.home())
    if not os.path.isdir(scan_dir):
        raise HTTPException(status_code=400, detail=f"Directory not found: {scan_dir}")
    res = await asyncio.to_thread(run_bash_json, "resource_optimizer.sh", "large_files", scan_dir)
    return {"target": scan_dir, **res}


@app.post("/api/optimizer/clear-cache")
async def clear_cache(admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    res = await asyncio.to_thread(run_bash_json, "resource_optimizer.sh", "clear_cache")
    log_audit(admin["username"], "admin", "CLEAR_CACHE", "memory", res.get("message", ""))
    return res


@app.post("/api/optimizer/clean-tmp")
async def clean_tmp(admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    res = await asyncio.to_thread(run_bash_json, "resource_optimizer.sh", "clean_tmp")
    log_audit(admin["username"], "admin", "CLEAN_TMP", "/tmp", res.get("message", ""))
    return res


# ---------------------------------------------------------------------------
# Security Audit, Alerts & Threshold Settings
# ---------------------------------------------------------------------------
@app.get("/api/security/audit")
async def security_audit(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return await asyncio.to_thread(run_bash_json, "security_audit.sh")


@app.get("/api/alerts")
def list_alerts(
    limit: int = Query(default=40, ge=1, le=200),
    _user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.post("/api/alerts/{alert_id}/resolve")
def resolve_alert(alert_id: int, admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute("UPDATE alerts SET resolved = 1 WHERE id = ?", (alert_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Alert not found.")
    log_audit(admin["username"], "admin", "RESOLVE_ALERT", f"alert:{alert_id}", "Marked resolved")
    return {"ok": True, "message": f"Alert #{alert_id} resolved."}


@app.get("/api/settings")
def get_settings(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return get_settings_dict()


@app.put("/api/settings")
def update_settings(
    body: UpdateSettingsReq,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    updates = {
        "cpu_limit": str(body.cpu_limit),
        "mem_limit": str(body.mem_limit),
        "disk_limit": str(body.disk_limit),
        "support_receiver_email": body.support_receiver_email.strip(),
    }
    with get_db() as conn:
        for k, v in updates.items():
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, v))
    log_audit(admin["username"], "admin", "UPDATE_SETTINGS", "thresholds", json.dumps(updates))
    return {"ok": True, "settings": get_settings_dict()}


# ---------------------------------------------------------------------------
# Executive PDF Reports
# ---------------------------------------------------------------------------
@app.post("/api/reports/generate")
async def create_pdf_report(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    metrics = await asyncio.to_thread(run_bash_json, "system_metrics.sh")
    procs = await asyncio.to_thread(run_bash_json, "process_manager.sh", "list", "12")
    audit = await asyncio.to_thread(run_bash_json, "security_audit.sh")
    limits = get_settings_dict()
    diagnostics = compute_diagnostics(metrics, limits)

    pdf_path = await asyncio.to_thread(
        generate_executive_pdf,
        f"{current_user['full_name']} (@{current_user['username']})",
        metrics,
        diagnostics,
        procs,
        audit,
    )
    log_audit(current_user["username"], current_user["role"], "GENERATE_PDF_REPORT", pdf_path.name, "Executive PDF exported")
    return {
        "ok": True,
        "filename": pdf_path.name,
        "size_kb": round(pdf_path.stat().st_size / 1024.0, 1),
        "download_url": f"/api/reports/download/{pdf_path.name}",
    }


@app.get("/api/reports")
def list_reports(_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(REPORTS_DIR.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    items = [
        {
            "filename": f.name,
            "size_kb": round(f.stat().st_size / 1024.0, 1),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(f.stat().st_mtime)),
            "download_url": f"/api/reports/download/{f.name}",
        }
        for f in files[:25]
    ]
    return {"items": items}


@app.get("/api/reports/download/{filename}")
def download_report(
    filename: str,
    request: Request,
    token: Optional[str] = Query(default=None),
):
    auth_header = request.headers.get("authorization", "")
    raw_token = token or (auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else "")
    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    get_user_by_token(raw_token)

    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.pdf", filename):
        raise HTTPException(status_code=400, detail="Invalid report filename.")
    pdf_path = (REPORTS_DIR / filename).resolve()
    if pdf_path.parent != REPORTS_DIR.resolve() or not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Report file not found.")

    return FileResponse(str(pdf_path), media_type="application/pdf", filename=filename)


# ---------------------------------------------------------------------------
# Support Box (Tickets + Emailer)
# ---------------------------------------------------------------------------
@app.post("/api/support/tickets")
def create_support_ticket(
    body: CreateTicketReq,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    now = utc_now_iso()
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO support_tickets (user_id, username, email, phone, subject, category, message, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?)
            """,
            (
                current_user["id"],
                current_user["username"],
                body.email.strip(),
                current_user.get("phone", ""),
                body.subject.strip(),
                body.category.strip(),
                body.message.strip(),
                now,
                now,
            ),
        )
        ticket_id = int(cur.lastrowid)

    mail_res = send_support_email(
        ticket_id=ticket_id,
        sender_username=current_user["username"],
        sender_email=body.email.strip(),
        sender_phone=current_user.get("phone", ""),
        subject=body.subject.strip(),
        category=body.category.strip(),
        message_body=body.message.strip(),
    )

    with get_db() as conn:
        conn.execute(
            "UPDATE support_tickets SET email_dispatched = ? WHERE id = ?",
            (1 if mail_res.get("dispatched") else 0, ticket_id),
        )
        ticket = dict(conn.execute("SELECT * FROM support_tickets WHERE id = ?", (ticket_id,)).fetchone())

    log_audit(current_user["username"], current_user["role"], "SUBMIT_SUPPORT_TICKET", f"ticket:{ticket_id}", body.subject.strip())
    return {"ok": True, "ticket": ticket, "mail": mail_res}


@app.get("/api/support/tickets")
def list_support_tickets(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with get_db() as conn:
        if current_user["role"] == "admin":
            rows = conn.execute("SELECT * FROM support_tickets ORDER BY id DESC LIMIT 100").fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM support_tickets WHERE user_id = ? ORDER BY id DESC LIMIT 50",
                (current_user["id"],),
            ).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.put("/api/support/tickets/{ticket_id}")
def update_support_ticket(
    ticket_id: int,
    body: UpdateTicketReq,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE support_tickets SET status = ?, admin_reply = ?, updated_at = ? WHERE id = ?",
            (body.status, body.admin_reply.strip(), utc_now_iso(), ticket_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        ticket = dict(conn.execute("SELECT * FROM support_tickets WHERE id = ?", (ticket_id,)).fetchone())

    log_audit(admin["username"], "admin", "REPLY_SUPPORT_TICKET", f"ticket:{ticket_id}", f"status={body.status}")
    return {"ok": True, "ticket": ticket}


# ---------------------------------------------------------------------------
# Admin Control Panel (Users, Global Login History, Audit Trail)
# ---------------------------------------------------------------------------
@app.get("/api/admin/users")
def admin_list_users(_admin: Dict[str, Any] = Depends(require_admin)) -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, full_name, username, phone, role, is_verified, is_active, created_at, updated_at FROM users ORDER BY id ASC"
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.post("/api/admin/users")
def admin_create_user(
    body: AdminCreateUserReq,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    username = validate_username(body.username)
    phone = normalize_phone(body.phone)
    validate_password_strength(body.password)
    now = utc_now_iso()

    with get_db() as conn:
        if conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
            raise HTTPException(status_code=409, detail="Username already exists.")
        if conn.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone():
            raise HTTPException(status_code=409, detail="Phone number already exists.")
        cur = conn.execute(
            """
            INSERT INTO users (full_name, username, phone, password_hash, role, is_verified, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)
            """,
            (body.full_name.strip(), username, phone, hash_password(body.password), body.role, now, now),
        )
        created = dict(
            conn.execute(
                "SELECT id, full_name, username, phone, role, is_verified, is_active, created_at, updated_at FROM users WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        )

    log_audit(admin["username"], "admin", "ADMIN_CREATE_USER", f"user:{username}", f"role={body.role}")
    return {"ok": True, "user": created}


@app.put("/api/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    body: AdminUpdateUserReq,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    with get_db() as conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")

        new_full_name = body.full_name.strip() if body.full_name else target["full_name"]
        new_username = validate_username(body.username) if body.username else target["username"]
        new_phone = normalize_phone(body.phone) if body.phone else target["phone"]
        new_role = body.role if body.role else target["role"]
        new_active = int(body.is_active) if body.is_active is not None else int(target["is_active"])

        # Protect last active admin
        if target["role"] == "admin" and (new_role != "admin" or new_active == 0):
            other_admins = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
                (user_id,),
            ).fetchone()["cnt"]
            if other_admins == 0:
                raise HTTPException(status_code=400, detail="Cannot demote or suspend the last active administrator.")

        if new_username != target["username"]:
            if conn.execute("SELECT id FROM users WHERE username = ? AND id != ?", (new_username, user_id)).fetchone():
                raise HTTPException(status_code=409, detail="Username already taken.")
        if new_phone != target["phone"]:
            if conn.execute("SELECT id FROM users WHERE phone = ? AND id != ?", (new_phone, user_id)).fetchone():
                raise HTTPException(status_code=409, detail="Phone number already in use.")

        new_hash = target["password_hash"]
        if body.new_password:
            validate_password_strength(body.new_password)
            new_hash = hash_password(body.new_password)

        conn.execute(
            """
            UPDATE users
            SET full_name = ?, username = ?, phone = ?, role = ?, is_active = ?, password_hash = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_full_name, new_username, new_phone, new_role, new_active, new_hash, utc_now_iso(), user_id),
        )
        updated = dict(
            conn.execute(
                "SELECT id, full_name, username, phone, role, is_verified, is_active, created_at, updated_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        )

    log_audit(admin["username"], "admin", "ADMIN_UPDATE_USER", f"user:{user_id}", f"@{new_username}, role={new_role}, active={new_active}")
    return {"ok": True, "user": updated}


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(
    user_id: int,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    if user_id == admin["id"]:
        raise HTTPException(status_code=400, detail="You cannot delete your own active admin account.")

    with get_db() as conn:
        target = conn.execute("SELECT id, username, role FROM users WHERE id = ?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")
        if target["role"] == "admin":
            other_admins = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
                (user_id,),
            ).fetchone()["cnt"]
            if other_admins == 0:
                raise HTTPException(status_code=400, detail="Cannot delete the last active administrator.")
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))

    log_audit(admin["username"], "admin", "ADMIN_DELETE_USER", f"user:{target['username']}", f"Deleted ID {user_id}")
    return {"ok": True, "message": f"User @{target['username']} deleted."}


@app.get("/api/admin/login-history")
def admin_login_history(
    limit: int = Query(default=100, ge=1, le=500),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, user_id, username_attempted, phone, role, status, reason, ip_address, user_agent, timestamp
            FROM login_history
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@app.get("/api/admin/audit-logs")
def admin_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    _admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# Frontend Static Serving
# ---------------------------------------------------------------------------
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index():
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse({"service": "SysPulse OS Backend Ready", "docs": "/docs"})
