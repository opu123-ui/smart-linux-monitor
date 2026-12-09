import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from database import BASE_DIR, LOGS_DIR, get_db, utc_now_iso

SECRET_FILE = BASE_DIR / "backend" / ".jwt_secret"
TOKEN_TTL_SECONDS = 60 * 60 * 12  # 12 hours
security_scheme = HTTPBearer(auto_error=False)


def _get_jwt_secret() -> bytes:
    if SECRET_FILE.exists():
        raw = SECRET_FILE.read_text(encoding="utf-8").strip()
        if raw:
            return raw.encode("utf-8")
    secret = secrets.token_hex(32)
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    SECRET_FILE.write_text(secret, encoding="utf-8")
    return secret.encode("utf-8")


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(user: Dict[str, Any]) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": str(user["id"]),
        "username": user["username"],
        "role": user["role"],
        "phone": user["phone"],
        "iat": now,
        "exp": now + TOKEN_TTL_SECONDS,
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(_get_jwt_secret(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> Dict[str, Any]:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Malformed token")
        h_b64, p_b64, s_b64 = parts
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected_sig = hmac.new(_get_jwt_secret(), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(s_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise ValueError("Invalid signature")
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            raise ValueError("Token expired")
        return payload
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired session token ({exc}).",
        )


def normalize_phone(raw_phone: str) -> str:
    cleaned = re.sub(r"[\s\-\(\)]", "", raw_phone.strip())
    if re.fullmatch(r"01[3-9]\d{8}", cleaned):
        cleaned = "+88" + cleaned
    elif re.fullmatch(r"8801[3-9]\d{8}", cleaned):
        cleaned = "+" + cleaned
    if not re.fullmatch(r"\+?\d{10,15}", cleaned):
        raise HTTPException(status_code=400, detail="Enter a valid phone number (e.g. 017XXXXXXXX or +88017XXXXXXXX).")
    if not cleaned.startswith("+"):
        cleaned = "+" + cleaned
    return cleaned


def validate_username(username: str) -> str:
    u = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,24}", u):
        raise HTTPException(
            status_code=400,
            detail="Username must be 3-24 characters (lowercase letters, numbers, _, ., -).",
        )
    return u


def validate_password_strength(password: str) -> None:
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters long.")


def generate_and_store_otp(phone: str, purpose: str) -> Dict[str, Any]:
    code = f"{secrets.randbelow(900000) + 100000}"
    expires_at = time.time() + 300  # 5 minutes
    now = utc_now_iso()

    with get_db() as conn:
        conn.execute("UPDATE otp_codes SET used = 1 WHERE phone = ? AND purpose = ? AND used = 0", (phone, purpose))
        conn.execute(
            """
            INSERT INTO otp_codes (phone, code, purpose, expires_at, used, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (phone, code, purpose, expires_at, now),
        )

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOGS_DIR / "otp_sms.log", "a", encoding="utf-8") as f:
        f.write(f"[{now}] TO={phone} PURPOSE={purpose} OTP={code}\n")

    return {
        "phone": phone,
        "expires_in_sec": 300,
        "demo_otp": code,
        "message": f"6-digit OTP sent to {phone}.",
    }


def verify_and_consume_otp(phone: str, code: str, purpose: str) -> bool:
    now_ts = time.time()
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT id, code, expires_at FROM otp_codes
            WHERE phone = ? AND purpose = ? AND used = 0
            ORDER BY id DESC LIMIT 1
            """,
            (phone, purpose),
        ).fetchone()
        if not row:
            return False
        if float(row["expires_at"]) < now_ts:
            return False
        if not secrets.compare_digest(str(row["code"]), code.strip()):
            return False
        conn.execute("UPDATE otp_codes SET used = 1 WHERE id = ?", (row["id"],))
        return True


def record_login_history(
    username_attempted: str,
    status_str: str,
    reason: str = "",
    user: Optional[Dict[str, Any]] = None,
    request: Optional[Request] = None,
) -> None:
    ip_addr = "127.0.0.1"
    ua = "Unknown"
    if request is not None:
        if request.client and request.client.host:
            ip_addr = request.client.host
        ua = (request.headers.get("user-agent") or "Unknown")[:180]

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO login_history (user_id, username_attempted, phone, role, status, reason, ip_address, user_agent, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"] if user else None,
                username_attempted,
                user["phone"] if user else "",
                user["role"] if user else "unknown",
                status_str,
                reason,
                ip_addr,
                ua,
                utc_now_iso(),
            ),
        )


def get_user_by_token(token: str) -> Dict[str, Any]:
    payload = decode_access_token(token)
    user_id = int(payload["sub"])
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, full_name, username, phone, role, is_verified, is_active, created_at, updated_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="User account no longer exists.")
    user = dict(row)
    if not user["is_active"]:
        raise HTTPException(status_code=403, detail="Your account has been suspended by an administrator.")
    return user


def get_current_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(security_scheme)) -> Dict[str, Any]:
    if not creds or not creds.credentials:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return get_user_by_token(creds.credentials)


def require_admin(current_user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Administrator privileges required.")
    return current_user
