import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

SUPPORTED_METRICS: Dict[str, str] = {
    "temperature_c": "Temperature (°C)",
    "humidity_pct": "Humidity (%)",
    "pressure_hpa": "Pressure (hPa)",
    "battery_pct": "Battery (%)",
    "delay_seconds": "Event Delay (s)",
}

SUPPORTED_OPERATORS: Dict[str, str] = {
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "eq": "==",
}

SUPPORTED_SEVERITIES = ("INFO", "WARNING", "CRITICAL")
MAX_RULES_PER_USER = 25


def validate_rule_input(raw: Dict[str, Any], existing_rule_id: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    name = " ".join(str(raw.get("name", "")).strip().split())
    if not 2 <= len(name) <= 80:
        return None, "Rule name must be between 2 and 80 characters."

    metric = str(raw.get("metric", "")).strip()
    if metric not in SUPPORTED_METRICS:
        return None, f"metric must be one of: {', '.join(SUPPORTED_METRICS.keys())}."

    operator = str(raw.get("operator", "")).strip()
    if operator not in SUPPORTED_OPERATORS:
        return None, f"operator must be one of: {', '.join(SUPPORTED_OPERATORS.keys())}."

    try:
        threshold = float(raw.get("threshold"))
    except (TypeError, ValueError):
        return None, "threshold must be a valid number."

    severity = str(raw.get("severity", "WARNING")).strip().upper()
    if severity not in SUPPORTED_SEVERITIES:
        return None, f"severity must be one of: {', '.join(SUPPORTED_SEVERITIES)}."

    device_id = str(raw.get("device_id", "*")).strip() or "*"
    try:
        cooldown_seconds = int(raw.get("cooldown_seconds", 300))
    except (TypeError, ValueError):
        return None, "cooldown_seconds must be an integer."
    cooldown_seconds = max(0, min(86400, cooldown_seconds))

    now_iso = datetime.now(timezone.utc).isoformat()
    rule: Dict[str, Any] = {
        "rule_id": existing_rule_id or f"rule-{secrets.token_hex(6)}",
        "name": name,
        "device_id": device_id,
        "metric": metric,
        "operator": operator,
        "threshold": threshold,
        "severity": severity,
        "cooldown_seconds": cooldown_seconds,
        "enabled": bool(raw.get("enabled", True)),
        "trigger_count": int(raw.get("trigger_count", 0)),
        "last_triggered_at": raw.get("last_triggered_at"),
        "last_triggered_by_device": dict(raw.get("last_triggered_by_device") or {}),
        "created_at": raw.get("created_at") or now_iso,
        "updated_at": now_iso,
    }
    return rule, None


def _compare(actual: float, operator: str, threshold: float) -> bool:
    if operator == "gt":
        return actual > threshold
    if operator == "gte":
        return actual >= threshold
    if operator == "lt":
        return actual < threshold
    if operator == "lte":
        return actual <= threshold
    if operator == "eq":
        return actual == threshold
    return False


def _in_cooldown(rule: Dict[str, Any], device_id: str, now: datetime) -> bool:
    cooldown = int(rule.get("cooldown_seconds", 0))
    if cooldown <= 0:
        return False
    last_map = rule.get("last_triggered_by_device") or {}
    last_iso = last_map.get(device_id)
    if not last_iso:
        return False
    try:
        last_dt = datetime.fromisoformat(last_iso)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        return (now - last_dt).total_seconds() < cooldown
    except ValueError:
        return False


def evaluate_rules(
    rules: List[Dict[str, Any]],
    payload: Dict[str, Any],
    device_id: str,
    delay_seconds: float,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Return list of triggered rule descriptors, honoring device scope and cooldown."""
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    triggered: List[Dict[str, Any]] = []

    for rule in rules:
        if not rule.get("enabled", True):
            continue
        scope = rule.get("device_id", "*")
        if scope != "*" and scope != device_id:
            continue

        metric = rule.get("metric", "")
        if metric == "delay_seconds":
            raw_val = delay_seconds
        else:
            raw_val = payload.get(metric)
        if raw_val is None:
            continue
        try:
            actual = float(raw_val)
            threshold = float(rule.get("threshold"))
        except (TypeError, ValueError):
            continue

        op = rule.get("operator", "")
        if not _compare(actual, op, threshold):
            continue
        if _in_cooldown(rule, device_id, now):
            continue

        # Update cooldown & counter in place so caller can persist back to DynamoDB
        rule["trigger_count"] = int(rule.get("trigger_count", 0)) + 1
        rule["last_triggered_at"] = now_iso
        last_map = dict(rule.get("last_triggered_by_device") or {})
        last_map[device_id] = now_iso
        rule["last_triggered_by_device"] = last_map

        symbol = SUPPORTED_OPERATORS.get(op, op)
        label = SUPPORTED_METRICS.get(metric, metric)
        severity = rule.get("severity", "WARNING")
        triggered.append({
            "rule_id": rule["rule_id"],
            "name": rule["name"],
            "severity": severity,
            "metric": metric,
            "operator": op,
            "threshold": threshold,
            "actual_value": round(actual, 2),
            "device_id": device_id,
            "subject": f"[{severity}] {rule['name']} on {device_id}",
            "message": f"[{severity}] Rule '{rule['name']}' triggered on {device_id}: {label} is {round(actual, 2)} ({symbol} {threshold}).",
        })

    return triggered
