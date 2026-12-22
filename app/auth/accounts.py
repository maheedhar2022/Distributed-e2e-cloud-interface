import hashlib
import re
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Dict

from werkzeug.security import check_password_hash, generate_password_hash


EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def normalize_email(value: str) -> str:
    return value.strip().lower()


def validate_email(value: str) -> str:
    email = normalize_email(value)
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        raise ValueError("Enter a valid email address.")
    return email


def validate_password(value: str) -> str:
    if len(value) < 12 or len(value) > 256:
        raise ValueError("Use a password between 12 and 256 characters.")
    if not any(char.islower() for char in value) or not any(char.isupper() for char in value) or not any(char.isdigit() for char in value):
        raise ValueError("Password must include uppercase, lowercase, and a number.")
    return value


def password_hash(value: str) -> str:
    return generate_password_hash(value, method="scrypt:32768:8:1")


def verify_password(stored: str, supplied: str) -> bool:
    try:
        return check_password_hash(stored, supplied)
    except (TypeError, ValueError):
        return False


def public_user(user: Dict[str, Any]) -> Dict[str, Any]:
    return {key: user.get(key) for key in ("user_id", "name", "email", "role", "status", "created_at")}


def new_user(name: str, email: str, password: str, role: str = "user") -> Dict[str, Any]:
    clean_name = " ".join(name.strip().split())
    if not 2 <= len(clean_name) <= 80:
        raise ValueError("Name must be between 2 and 80 characters.")
    return {
        "email": validate_email(email),
        "user_id": f"usr-{secrets.token_urlsafe(18)}",
        "name": clean_name,
        "password_hash": password_hash(validate_password(password)),
        "role": role,
        "status": "active",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def send_reset_email(settings: Any, recipient: str, reset_url: str) -> bool:
    if not (settings.smtp_host and settings.smtp_sender):
        return False
    message = EmailMessage()
    message["Subject"] = "Reset your APEX EventHub password"
    message["From"] = settings.smtp_sender
    message["To"] = recipient
    message.set_content(
        "Use this one-time link to reset your APEX EventHub password. "
        "It expires in 30 minutes. If you did not request this, ignore this email.\n\n"
        + reset_url
    )
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        smtp.starttls()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password or "")
        smtp.send_message(message)
    return True


def reset_expiry() -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
