import ipaddress
import logging
import smtplib
import socket
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

DEFAULT_ALERT_PREFERENCES: Dict[str, Any] = {
    "email_enabled": False,
    "email_address": "",
    "webhook_enabled": False,
    "webhook_url": "",
    "triggers": {
        "event_rejected": True,
        "reconciliation_warning": True,
        "event_completed": False,
    },
}


def normalize_alert_preferences(user: Dict[str, Any]) -> Dict[str, Any]:
    stored = user.get("alert_preferences") or {}
    stored_triggers = stored.get("triggers") or {}
    return {
        "email_enabled": bool(stored.get("email_enabled", False)),
        "email_address": str(stored.get("email_address") or user.get("email") or ""),
        "webhook_enabled": bool(stored.get("webhook_enabled", False)),
        "webhook_url": str(stored.get("webhook_url") or ""),
        "triggers": {
            "event_rejected": bool(stored_triggers.get("event_rejected", True)),
            "reconciliation_warning": bool(stored_triggers.get("reconciliation_warning", True)),
            "event_completed": bool(stored_triggers.get("event_completed", False)),
        },
    }


def is_safe_webhook_url(url: str, is_local: bool = False) -> tuple[bool, str]:
    """Validate webhook URL and block SSRF targets (metadata, link-local, loopback in cloud mode)."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False, "Invalid webhook URL."
    allowed_schemes = ("http", "https") if is_local else ("https",)
    if parsed.scheme not in allowed_schemes or not parsed.hostname:
        return False, f"Webhook URL must use {'http or https' if is_local else 'https'}."
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") and not is_local:
        return False, "Webhook URL cannot point to localhost."
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or (not is_local and (ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_multicast)):
            return False, "Webhook URL resolves to a blocked IP address."
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                ip = ipaddress.ip_address(info[4][0])
                if ip.is_link_local or (not is_local and (ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_multicast)):
                    return False, "Webhook URL resolves to a blocked IP address."
        except socket.gaierror:
            return False, "Webhook URL could not be resolved."
    return True, ""


def send_email_alert(settings: Any, recipient: str, subject: str, body_text: str) -> Dict[str, Any]:
    if not (settings.smtp_host and settings.smtp_sender):
        return {"status": "not_configured", "message": "SMTP is not configured on this server."}
    msg = EmailMessage()
    msg["Subject"] = f"[APEX EventHub] {subject[:120]}"
    msg["From"] = settings.smtp_sender
    msg["To"] = recipient
    msg.set_content(body_text)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password or "")
            smtp.send_message(msg)
        return {"status": "sent", "recipient": recipient}
    except Exception as exc:
        logger.warning("Email alert delivery failed: %s", exc)
        return {"status": "error", "message": "Email delivery failed."}


def send_webhook_alert(webhook_url: str, payload: Dict[str, Any], is_local: bool = False) -> Dict[str, Any]:
    safe, reason = is_safe_webhook_url(webhook_url, is_local=is_local)
    if not safe:
        return {"status": "blocked", "message": reason}
    try:
        resp = requests.post(webhook_url, json=payload, timeout=5, allow_redirects=False)
        if 200 <= resp.status_code < 300:
            return {"status": "sent", "http_status": resp.status_code}
        return {"status": "error", "http_status": resp.status_code, "message": f"Webhook returned HTTP {resp.status_code}."}
    except requests.RequestException as exc:
        logger.warning("Webhook alert delivery failed: %s", exc)
        return {"status": "error", "message": "Webhook request failed."}


def dispatch_user_alert(
    repo: Any,
    settings: Any,
    user_id: str,
    category: str,
    subject: str,
    message: str,
    event_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Always record an in-app notification, then deliver to enabled email/webhook channels."""
    notification_id = repo.record_notification(user_id, category, message, event_id=event_id)
    results: Dict[str, Any] = {"in_app": {"status": "sent", "notification_id": notification_id}}

    user = repo.get_user_by_id(user_id)
    if not user:
        return results
    prefs = normalize_alert_preferences(user)
    if not prefs["triggers"].get(category, False):
        return results

    timestamp = datetime.now(timezone.utc).isoformat()
    if prefs["email_enabled"] and prefs["email_address"]:
        body = f"{message}\n\nCategory: {category}\nEvent ID: {event_id or 'N/A'}\nTime (UTC): {timestamp}\n"
        results["email"] = send_email_alert(settings, prefs["email_address"], subject, body)

    if prefs["webhook_enabled"] and prefs["webhook_url"]:
        webhook_payload = {
            "source": "APEX EventHub",
            "category": category,
            "subject": subject,
            "message": message,
            "event_id": event_id,
            "timestamp": timestamp,
        }
        results["webhook"] = send_webhook_alert(
            prefs["webhook_url"], webhook_payload, is_local=settings.is_local
        )

    return results
