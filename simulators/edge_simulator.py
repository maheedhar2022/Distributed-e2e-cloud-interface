import argparse
import hashlib
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
import json
import os
import random
import sqlite3
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import requests


@dataclass
class SimulatorConfig:
    api_url: str = "http://127.0.0.1:8000/api/v1/events"
    api_key: str = "apex-edge-key-01"
    devices: int = 3
    events_per_device: int = 10
    rate_per_sec: float = 5.0
    scenario: str = "mixed"
    buffer_db_path: str = "simulators/buffers/edge_buffer.db"
    max_retries: int = 4
    base_backoff_sec: float = 0.25
    max_backoff_sec: float = 4.0
    request_timeout_sec: float = 5.0
    connect_timeout_sec: float = 3.0
    device_id: Optional[str] = None


class PersistentLocalBuffer:
    """SQLite-backed offline buffer that preserves event_id and payload across network outages."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS buffered_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def enqueue(self, event: Dict[str, Any]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO buffered_events (event_id, device_id, payload_json, retry_count, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (
                    str(event.get("event_id", f"malformed-{uuid.uuid4()}")),
                    str(event.get("device_id", "unknown")),
                    json.dumps(event),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()

    def fetch_pending(self, limit: int = 50) -> List[Dict[str, Any]]:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            rows = conn.execute(
                "SELECT id, event_id, payload_json, retry_count FROM buffered_events ORDER BY id ASC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "row_id": r[0],
                "event_id": r[1],
                "event": json.loads(r[2]),
                "retry_count": r[3],
            }
            for r in rows
        ]

    def remove(self, row_id: int) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("DELETE FROM buffered_events WHERE id = ?", (row_id,))
            conn.commit()

    def increment_retry(self, row_id: int) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "UPDATE buffered_events SET retry_count = retry_count + 1 WHERE id = ?",
                (row_id,),
            )
            conn.commit()

    def count(self) -> int:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            row = conn.execute("SELECT COUNT(*) FROM buffered_events").fetchone()
            return int(row[0]) if row else 0


class EdgeDeviceSimulator:
    """Simulates distributed IoT edge devices with realistic failure and chaos scenarios."""

    REGIONS = ["us-east", "eu-west", "ap-south", "us-west", "sa-east"]

    def __init__(
        self,
        config: SimulatorConfig,
        post_fn: Optional[Callable[..., requests.Response]] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.buffer = PersistentLocalBuffer(config.buffer_db_path)
        self.session = requests.Session() if post_fn is None else None
        self.post_fn = post_fn or self.session.post
        self.sleep_fn = sleep_fn
        self.sequences: Dict[str, int] = {}
        self.sent_history: List[Dict[str, Any]] = []
        self.retry_at = 0.0

    def close(self):
        if self.session is not None:
            self.session.close()

    def _post(self, url, data):
        return self.post_fn(
            url, json=data, headers={"Content-Type": "application/json", "X-API-Key": self.config.api_key},
            timeout=(self.config.connect_timeout_sec, self.config.request_timeout_sec),
            allow_redirects=False,
        )

    def check_connection(self):
        if not self.config.device_id:
            raise ValueError("A registered device ID is required")
        url = self.config.api_url.removesuffix("/events") + "/edge/check"
        started = time.monotonic()
        response = self._post(url, {"device_id": self.config.device_id})
        if response.status_code != 200:
            raise ValueError(f"Device connection refused (HTTP {response.status_code})")
        data = response.json()
        if not isinstance(data, dict) or data.get("status") != "connected" or data.get("device_id") != self.config.device_id:
            raise ValueError("Unexpected device check response")
        self.sequences[self.config.device_id] = int(data["last_sequence"])
        return {"device_id": self.config.device_id, "status": "connected",
                "last_sequence": self.sequences[self.config.device_id],
                "round_trip_ms": round((time.monotonic() - started) * 1000, 1)}

    def device_ids(self) -> List[str]:
        if self.config.device_id:
            return [self.config.device_id]
        return [
            f"edge-{self.REGIONS[i % len(self.REGIONS)]}-{i + 1:02d}"
            for i in range(self.config.devices)
        ]

    def build_valid_event(
        self,
        device_id: str,
        sequence_number: Optional[int] = None,
        delay_seconds: int = 0,
        event_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if sequence_number is None:
            sequence_number = self.sequences.get(device_id, 0) + 1
        self.sequences[device_id] = max(self.sequences.get(device_id, 0), sequence_number)

        ts = datetime.now(timezone.utc) - timedelta(seconds=delay_seconds)
        return {
            "schema_version": "1.0",
            "event_id": event_id or f"evt-{uuid.uuid4()}",
            "device_id": device_id,
            "event_type": "telemetry",
            "timestamp": ts.isoformat().replace("+00:00", "Z"),
            "sequence_number": sequence_number,
            "payload": {
                "temperature_c": round(random.uniform(18.0, 38.0), 2),
                "humidity_pct": round(random.uniform(30.0, 80.0), 2),
                "pressure_hpa": round(random.uniform(995.0, 1025.0), 2),
                "battery_pct": round(random.uniform(45.0, 100.0), 1),
                "status": "OK",
            },
            "metadata": {
                "region": device_id.split("-")[1] if "-" in device_id else "local",
                "firmware": "1.4.2",
                "simulated_delay_sec": delay_seconds,
            },
        }

    def build_malformed_event(self, device_id: str) -> Dict[str, Any]:
        variant = random.choice(["bad_version", "missing_tz", "out_of_range", "empty_payload"])
        base = self.build_valid_event(device_id)
        if variant == "bad_version":
            base["schema_version"] = "9.9"
        elif variant == "missing_tz":
            base["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        elif variant == "out_of_range":
            base["payload"]["temperature_c"] = 500.0
        else:
            base["payload"] = {}
        return base

    def generate_scenario_events(self) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        devices = self.device_ids()
        scenario = self.config.scenario.lower()

        for device_id in devices:
            for idx in range(self.config.events_per_device):
                if scenario == "normal":
                    events.append(self.build_valid_event(device_id))
                elif scenario == "duplicates":
                    evt = self.build_valid_event(device_id)
                    events.append(evt)
                    if idx % 3 == 0:
                        events.append(dict(evt))  # exact same event_id
                elif scenario == "malformed":
                    if idx % 2 == 0:
                        events.append(self.build_malformed_event(device_id))
                    else:
                        events.append(self.build_valid_event(device_id))
                elif scenario == "delayed":
                    delay = random.randint(45, 180) if idx % 2 == 0 else 0
                    events.append(self.build_valid_event(device_id, delay_seconds=delay))
                elif scenario == "out_of_order":
                    seq = self.sequences.get(device_id, 0) + 1
                    # Send seq+1 before seq, or skip a sequence
                    if idx % 4 == 1:
                        ahead = self.build_valid_event(device_id, sequence_number=seq + 2)
                        behind = self.build_valid_event(device_id, sequence_number=seq)
                        events.append(ahead)
                        events.append(behind)
                    else:
                        events.append(self.build_valid_event(device_id, sequence_number=seq))
                else:  # mixed / chaos
                    roll = random.random()
                    if roll < 0.15 and self.sent_history:
                        events.append(dict(random.choice(self.sent_history)))
                    elif roll < 0.25:
                        events.append(self.build_malformed_event(device_id))
                    elif roll < 0.40:
                        events.append(self.build_valid_event(device_id, delay_seconds=random.randint(45, 150)))
                    elif roll < 0.55:
                        seq = self.sequences.get(device_id, 0) + 1
                        events.append(self.build_valid_event(device_id, sequence_number=seq + 2))
                        events.append(self.build_valid_event(device_id, sequence_number=seq))
                    else:
                        evt = self.build_valid_event(device_id)
                        events.append(evt)
                        self.sent_history.append(evt)

        return events

    def send_with_retry(self, event: Dict[str, Any], simulate_outage: bool = False, *, replay: bool = False) -> Dict[str, Any]:
        """Transmit an event with exponential backoff + jitter; buffer locally on outage."""
        for attempt in range(self.config.max_retries + 1):
            if simulate_outage or time.monotonic() < self.retry_at:
                break
            retry_after = 0
            try:
                resp = self._post(self.config.api_url, event)
                code = resp.status_code
                if code == 202:
                    return {"status": "accepted", "http_status": code, "event_id": event.get("event_id")}
                if code in (400, 413, 422):
                    return {"status": "rejected", "http_status": code, "event_id": event.get("event_id")}
                if code in (401, 403):
                    return {"status": "unauthorized", "http_status": code, "event_id": event.get("event_id")}
                if code not in (408, 429) and code < 500:
                    break
                hint = resp.headers.get("Retry-After")
                if isinstance(hint, str):
                    try:
                        retry_after = int(hint) if hint.isdigit() else parsedate_to_datetime(hint).timestamp() - time.time()
                    except (ValueError, TypeError, OverflowError):
                        retry_after = 0
            except requests.RequestException:
                pass
            if retry_after > self.config.max_backoff_sec or attempt >= self.config.max_retries:
                if retry_after > 0:
                    self.retry_at = time.monotonic() + min(retry_after, 86400)
                break
            exp = self.config.base_backoff_sec * (2 ** attempt)
            delay = min(self.config.max_backoff_sec, exp + random.uniform(0, exp * 0.5))
            self.sleep_fn(max(delay, retry_after))

        # Persist to local offline buffer preserving exact event_id
        if not replay:
            self.buffer.enqueue(event)
        return {"status": "buffered", "http_status": None, "event_id": event.get("event_id")}

    def flush_buffer(self) -> Dict[str, int]:
        """Drain buffered events after connectivity is restored."""
        stats = {"flushed": 0, "rejected": 0, "remaining": 0}
        for item in self.buffer.fetch_pending(limit=200):
            result = self.send_with_retry(item["event"], replay=True)
            if result["status"] in ("accepted", "rejected"):
                self.buffer.remove(item["row_id"])
                if result["status"] == "accepted":
                    stats["flushed"] += 1
                else:
                    stats["rejected"] += 1
            else:
                self.buffer.increment_retry(item["row_id"])
                # Preserve delivery order and avoid retrying an entire disconnected batch.
                break
        stats["remaining"] = self.buffer.count()
        return stats

    def run(self, simulate_outage: bool = False) -> Dict[str, Any]:
        events = self.generate_scenario_events()
        summary = {"total": len(events), "accepted": 0, "rejected": 0, "buffered": 0, "unauthorized": 0}
        interval = 1.0 / self.config.rate_per_sec if self.config.rate_per_sec > 0 else 0.0

        for idx, event in enumerate(events):
            outage_now = simulate_outage and (idx % 2 == 0)
            res = self.send_with_retry(event, simulate_outage=outage_now)
            summary[res["status"]] = summary.get(res["status"], 0) + 1
            if interval > 0:
                self.sleep_fn(interval)

        summary["buffered_in_db"] = self.buffer.count()
        return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="APEX EventHub Distributed Edge Simulator")
    parser.add_argument("--api-url", default=os.getenv("APEX_API_URL", "http://127.0.0.1:8000/api/v1/events"))
    parser.add_argument("--api-key", default=os.getenv("APEX_EDGE_API_KEY", "apex-edge-key-01"))
    parser.add_argument("--device-id", default=os.getenv("APEX_DEVICE_ID"), help="Use one portal device")
    parser.add_argument("--check", action="store_true", help="Verify device credentials without sending events")
    parser.add_argument("--devices", type=int, default=3)
    parser.add_argument("--events-per-device", type=int, default=10)
    parser.add_argument("--rate", type=float, default=10.0)
    parser.add_argument(
        "--scenario",
        choices=["normal", "duplicates", "malformed", "delayed", "out_of_order", "mixed", "network_outage"],
        default="mixed",
    )
    parser.add_argument("--flush-only", action="store_true", help="Retry buffered events without generating new ones")
    parser.add_argument("--flush-buffer", action="store_true", help="Flush offline buffer before exiting")
    parser.add_argument("--buffer-db")
    args = parser.parse_args()

    endpoint = urlsplit(args.api_url)
    local = endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
    if not endpoint.hostname or endpoint.username or endpoint.query or endpoint.fragment or not endpoint.path.endswith("/events"):
        parser.error("Use the full ingestion URL ending in /api/v1/events")
    if endpoint.scheme != "https" and not (local and endpoint.scheme == "http"):
        parser.error("Remote devices require an HTTPS endpoint")
    if args.check and not args.device_id:
        parser.error("--check requires --device-id or APEX_DEVICE_ID")
    if args.device_id and args.api_key == "apex-edge-key-01":
        parser.error("Set APEX_EDGE_API_KEY to the registered device key")
    if not args.buffer_db:
        args.buffer_db = "simulators/buffers/edge_buffer.db"
        if args.device_id or not local:
            scope = hashlib.sha256(f"{args.api_url}|{args.device_id}".encode()).hexdigest()[:20]
            args.buffer_db = f"simulators/buffers/edge_{scope}.db"

    cfg = SimulatorConfig(
        device_id=args.device_id,
        api_url=args.api_url,
        api_key=args.api_key,
        devices=args.devices,
        events_per_device=args.events_per_device,
        rate_per_sec=args.rate,
        scenario=args.scenario if args.scenario != "network_outage" else "normal",
        buffer_db_path=args.buffer_db,
    )
    with closing(EdgeDeviceSimulator(cfg)) as sim:
        if args.device_id:
            try:
                check = sim.check_connection()
            except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
                parser.error(f"Device check failed: {exc}")
            if args.check:
                print(json.dumps(check, indent=2))
                return
        if args.flush_only:
            print(json.dumps(sim.flush_buffer(), indent=2))
            return
        result = sim.run(simulate_outage=(args.scenario == "network_outage"))
        if args.flush_buffer:
            result["flush"] = sim.flush_buffer()
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
