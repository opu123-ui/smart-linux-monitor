import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "backend" / "syspulse.db"
BASH_DIR = BASE_DIR / "bash_core"
REPORTS_DIR = BASE_DIR / "reports"
LOGS_DIR = BASE_DIR / "logs"
FRONTEND_DIR = BASE_DIR / "frontend"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 150_000)
    return f"pbkdf2_sha256${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, salt_hex, dk_hex = stored_hash.split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 150_000)
        return secrets.compare_digest(actual, expected)
    except Exception:
        return False


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                username TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin', 'user')),
                is_verified INTEGER NOT NULL DEFAULT 1,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS otp_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                code TEXT NOT NULL,
                purpose TEXT NOT NULL,
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS login_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username_attempted TEXT NOT NULL,
                phone TEXT DEFAULT '',
                role TEXT DEFAULT 'unknown',
                status TEXT NOT NULL,
                reason TEXT DEFAULT '',
                ip_address TEXT DEFAULT '127.0.0.1',
                user_agent TEXT DEFAULT '',
                timestamp TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS metrics_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                cpu_pct REAL NOT NULL,
                mem_pct REAL NOT NULL,
                disk_pct REAL NOT NULL,
                net_rx_kbps REAL NOT NULL,
                net_tx_kbps REAL NOT NULL,
                load_1m REAL NOT NULL,
                health_score INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                severity TEXT NOT NULL,
                metric TEXT NOT NULL,
                value REAL NOT NULL,
                threshold REAL NOT NULL,
                message TEXT NOT NULL,
                resolved INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT DEFAULT '',
                subject TEXT NOT NULL,
                category TEXT DEFAULT 'General',
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                admin_reply TEXT DEFAULT '',
                email_dispatched INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                actor_username TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT DEFAULT '',
                details TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )

        now = utc_now_iso()
        # Seed default Admin
        if not conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone():
            conn.execute(
                """
                INSERT INTO users (full_name, username, phone, password_hash, role, is_verified, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'admin', 1, 1, ?, ?)
                """,
                ("System Administrator", "admin", "+8801700000000", hash_password("Admin@123"), now, now),
            )

        # Seed default Analyst/User
        if not conn.execute("SELECT id FROM users WHERE username = 'analyst'").fetchone():
            conn.execute(
                """
                INSERT INTO users (full_name, username, phone, password_hash, role, is_verified, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'user', 1, 1, ?, ?)
                """,
                ("NOC Analyst", "analyst", "+8801711111111", hash_password("User@123"), now, now),
            )

        # Seed default alert thresholds
        defaults = {
            "cpu_limit": "85.0",
            "mem_limit": "85.0",
            "disk_limit": "90.0",
            "support_receiver_email": "admin@syspulse.local",
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))


def log_audit(actor_username: str, actor_role: str, action: str, target: str = "", details: str = "") -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs (timestamp, actor_username, actor_role, action, target, details)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (utc_now_iso(), actor_username, actor_role, action, target, details),
        )
