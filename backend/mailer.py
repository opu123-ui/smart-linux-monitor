import os
import smtplib
from email.message import EmailMessage
from typing import Any, Dict

from database import LOGS_DIR, get_db, utc_now_iso


def get_support_receiver_email() -> str:
    env_to = os.getenv("SUPPORT_RECEIVER_EMAIL", "").strip()
    if env_to:
        return env_to
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = 'support_receiver_email'").fetchone()
        if row and row["value"]:
            return str(row["value"])
    return "admin@syspulse.local"


def send_support_email(
    ticket_id: int,
    sender_username: str,
    sender_email: str,
    sender_phone: str,
    subject: str,
    category: str,
    message_body: str,
) -> Dict[str, Any]:
    """
    Sends support email via SMTP if SMTP_HOST / SMTP_USER / SMTP_PASS are configured.
    Always archives a formatted copy to logs/support_emails.log so offline demos work seamlessly.
    """
    receiver = get_support_receiver_email()
    now = utc_now_iso()

    email_text = (
        f"SysPulse OS Support Ticket #{ticket_id}\n"
        f"Timestamp : {now}\n"
        f"User      : @{sender_username} ({sender_phone or 'N/A'})\n"
        f"Reply-To  : {sender_email}\n"
        f"Category  : {category}\n"
        f"Subject   : {subject}\n"
        f"------------------------------------------------------------\n"
        f"{message_body}\n"
        f"============================================================\n"
    )

    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOGS_DIR / "support_emails.log", "a", encoding="utf-8") as f:
        f.write(email_text)

    smtp_host = os.getenv("SMTP_HOST", "").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER", "").strip()
    smtp_pass = os.getenv("SMTP_PASS", "").strip()
    smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@syspulse.local").strip()

    if not (smtp_host and smtp_user and smtp_pass):
        return {
            "dispatched": False,
            "mode": "inbox_and_log",
            "receiver": receiver,
            "detail": f"Ticket #{ticket_id} delivered to Admin Support Inbox & archived to mail log (configure SMTP_HOST/USER/PASS for external email).",
        }

    try:
        msg = EmailMessage()
        msg["Subject"] = f"[SysPulse Support #{ticket_id}] [{category}] {subject}"
        msg["From"] = smtp_from
        msg["To"] = receiver
        msg["Reply-To"] = sender_email
        msg.set_content(email_text)

        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)

        return {
            "dispatched": True,
            "mode": "smtp",
            "receiver": receiver,
            "detail": f"Support email dispatched to {receiver} and saved as Ticket #{ticket_id}.",
        }
    except Exception as exc:
        return {
            "dispatched": False,
            "mode": "fallback_log",
            "receiver": receiver,
            "detail": f"Saved as Ticket #{ticket_id} in Admin Inbox (SMTP delivery skipped: {exc}).",
        }
