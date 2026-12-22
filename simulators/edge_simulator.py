import argparse
import hashlib
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
import json
import os
import random
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import requests

RAW_BODY_KEY = "__relaygrid_raw_body__"

MALFORMED_VARIANTS = (
    "invalid_json",
    "missing_field",
    "wrong_type",
    "invalid_timestamp",
    "missing_tz",
    "bad_version",
    "out_of_range",
    "empty_payload",
    "unexpected_field",
    "oversized_payload",
)


@dataclass
class SimulatorConfig:
    api_url: str = "http://127.0.0.1:8000/api/v1/events"
    api_key: str = "relaygrid-edge-key-01"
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
    # Configurable failure injection rates (0.0 to 1.0)
    duplicate_rate: float = 0.0
    delay_rate: float = 0.0
    out_of_order_rate: float = 0.0
    malformed_rate: float = 0.0
    # Delay window settings
    delay_min_sec: int = 45
    delay_max_sec: int = 180
    # Concurrent delivery / retry burst settings
    concurrent_duplicates: int = 0
    workers: int = 1
    oversized_bytes: int = 70000
    client_id: Optional[str] = None


class PersistentLocalBuffer:
    """SQLite-backed offline buffer that preserves event_id and payload across network outages."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn, conn:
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
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn, conn:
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
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn, conn:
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
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("DELETE FROM buffered_events WHERE id = ?", (row_id,))
            conn.commit()

    def increment_retry(self, row_id: int) -> None:
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "UPDATE buffered_events SET retry_count = retry_count + 1 WHERE id = ?",
                (row_id,),
            )
            conn.commit()

    def count(self) -> int:
        with self._lock, closing(sqlite3.connect(self.db_path)) as conn, conn:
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
        self._client_id = config.client_id or f"sim-{uuid.uuid4().hex[:8]}"
        self.retry_at = 0.0

    def close(self):
        if self.session is not None:
            self.session.close()

    def _post(self, url, data):
        return self.post_fn(
            url, **({"data": data[RAW_BODY_KEY]} if RAW_BODY_KEY in data else {"json": data}),
            headers={"Content-Type": "application/json", "X-API-Key": self.config.api_key},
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

    def _has_custom_rates(self) -> bool:
        return any(
            r > 0.0
            for r in (
                self.config.duplicate_rate,
                self.config.delay_rate,
                self.config.out_of_order_rate,
                self.config.malformed_rate,
            )
        )

    def build_valid_event(
        self,
        device_id: str,
        sequence_number: Optional[int] = None,
        delay_seconds: int = 0,
        event_id: Optional[str] = None,
        client_id: Optional[str] = None,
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
                "client_id": client_id or self._client_id,
            },
        }

    def build_duplicate_event(
        self,
        original: Dict[str, Any],
        client_id: Optional[str] = None,
        mutate_payload: bool = False,
    ) -> Dict[str, Any]:
        """Clone an existing event preserving event_id to simulate retry/multi-client duplicate."""
        dup = json.loads(json.dumps(original))
        dup.setdefault("metadata", {})["client_id"] = client_id or f"{self._client_id}-retry"
        dup["metadata"]["simulated_duplicate"] = True
        if mutate_payload and isinstance(dup.get("payload"), dict):
            dup["payload"]["temperature_c"] = round(float(dup["payload"].get("temperature_c", 20.0)) + 15.0, 2)
        return dup

    def build_malformed_event(self, device_id: str, variant: Optional[str] = None) -> Dict[str, Any]:
        variant = variant or random.choice(MALFORMED_VARIANTS)
        if variant == "invalid_json":
            return {
                RAW_BODY_KEY: '{"event_id": "evt-broken", "device_id": "' + device_id + '", "payload": ',
                "event_id": f"malformed-json-{uuid.uuid4().hex[:8]}",
                "device_id": device_id,
                "_malformed_variant": "invalid_json",
            }

        base = self.build_valid_event(device_id)
        if variant == "bad_version":
            base["schema_version"] = "9.9"
        elif variant == "missing_tz":
            base["timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        elif variant == "invalid_timestamp":
            base["timestamp"] = "2026-99-99Tnot-a-time"
        elif variant == "missing_field":
            base.pop(random.choice(["device_id", "timestamp", "sequence_number", "payload"]), None)
        elif variant == "wrong_type":
            field = random.choice(["sequence_number", "temperature_c"])
            if field == "sequence_number":
                base["sequence_number"] = "not-an-integer"
            else:
                base["payload"]["temperature_c"] = "very-hot"
        elif variant == "out_of_range":
            base["payload"]["temperature_c"] = 500.0
        elif variant == "empty_payload":
            base["payload"] = {}
        elif variant == "unexpected_field":
            base["unexpected_field"] = "injected-field"
        elif variant == "oversized_payload":
            base["metadata"]["blob"] = "X" * max(66000, self.config.oversized_bytes)
        else:
            base["schema_version"] = "9.9"
        return base

    def generate_scenario_events(self) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        devices = self.device_ids()
        scenario = self.config.scenario.lower()
        delay_lo = max(1, min(self.config.delay_min_sec, self.config.delay_max_sec))
        delay_hi = max(delay_lo, self.config.delay_max_sec)

        # If caller explicitly provided failure injection percentages (or selected simultaneous),
        # apply independent probabilistic injection across all scenarios.
        if self._has_custom_rates() or scenario == "simultaneous":
            dup_rate = self.config.duplicate_rate if self._has_custom_rates() else 0.25
            delay_rate = self.config.delay_rate if self._has_custom_rates() else 0.25
            ooo_rate = self.config.out_of_order_rate if self._has_custom_rates() else 0.20
            mal_rate = self.config.malformed_rate if self._has_custom_rates() else 0.20

            for device_id in devices:
                for _ in range(self.config.events_per_device):
                    if random.random() < mal_rate:
                        events.append(self.build_malformed_event(device_id))
                        continue

                    delay = random.randint(delay_lo, delay_hi) if random.random() < delay_rate else 0
                    if random.random() < ooo_rate:
                        seq = self.sequences.get(device_id, 0) + 1
                        ahead = self.build_valid_event(device_id, sequence_number=seq + 2, delay_seconds=0)
                        behind = self.build_valid_event(device_id, sequence_number=seq, delay_seconds=delay)
                        events.append(ahead)
                        events.append(behind)
                        self.sent_history.append(ahead)
                        self.sent_history.append(behind)
                        primary = behind
                    else:
                        primary = self.build_valid_event(device_id, delay_seconds=delay)
                        events.append(primary)
                        self.sent_history.append(primary)

                    if random.random() < dup_rate:
                        source = random.choice(self.sent_history) if self.sent_history else primary
                        events.append(
                            self.build_duplicate_event(
                                source,
                                client_id=f"edge-client-{random.randint(2, 5)}",
                                mutate_payload=(random.random() < 0.35),
                            )
                        )
            return events

        for device_id in devices:
            for idx in range(self.config.events_per_device):
                if scenario == "normal":
                    events.append(self.build_valid_event(device_id))
                elif scenario == "duplicates":
                    evt = self.build_valid_event(device_id)
                    events.append(evt)
                    if idx % 3 == 0:
                        events.append(self.build_duplicate_event(evt, mutate_payload=(idx % 2 == 0)))
                elif scenario == "concurrent_duplicates":
                    evt = self.build_valid_event(device_id)
                    burst = max(2, self.config.concurrent_duplicates or 3)
                    events.append(evt)
                    for b in range(burst - 1):
                        events.append(
                            self.build_duplicate_event(
                                evt,
                                client_id=f"edge-concurrent-{b + 1}",
                                mutate_payload=(b == 0),
                            )
                        )
                elif scenario == "malformed":
                    if idx % 2 == 0:
                        variant = MALFORMED_VARIANTS[(idx // 2) % len(MALFORMED_VARIANTS)]
                        events.append(self.build_malformed_event(device_id, variant=variant))
                    else:
                        events.append(self.build_valid_event(device_id))
                elif scenario == "delayed":
                    delay = random.randint(delay_lo, delay_hi) if idx % 2 == 0 else 0
                    events.append(self.build_valid_event(device_id, delay_seconds=delay))
                elif scenario == "out_of_order":
                    seq = self.sequences.get(device_id, 0) + 1
                    # Send seq+2 before seq, leaving seq+1 as an open gap to detect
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
                        events.append(self.build_duplicate_event(random.choice(self.sent_history)))
                    elif roll < 0.25:
                        events.append(self.build_malformed_event(device_id))
                    elif roll < 0.40:
                        events.append(self.build_valid_event(device_id, delay_seconds=random.randint(delay_lo, delay_hi)))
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
                    try:
                        failure_class = resp.json().get("failure_class")
                    except (ValueError, AttributeError):
                        failure_class = None
                    return {"status": "rejected", "http_status": code, "event_id": event.get("event_id"),
                            "failure_class": failure_class}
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
        summary: Dict[str, Any] = {
            "total": len(events),
            "accepted": 0,
            "rejected": 0,
            "buffered": 0,
            "unauthorized": 0,
            "rejection_classes": {},
        }
        interval = 1.0 / self.config.rate_per_sec if self.config.rate_per_sec > 0 else 0.0
        workers = max(1, int(self.config.workers))
        if self.config.scenario.lower() == "concurrent_duplicates" and workers == 1:
            workers = max(2, min(8, self.config.concurrent_duplicates or 3))

        if workers > 1 and not simulate_outage:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(self.send_with_retry, event, False) for event in events]
                for fut in as_completed(futures):
                    res = fut.result()
                    summary[res["status"]] = summary.get(res["status"], 0) + 1
                    if res.get("failure_class"):
                        fc = res["failure_class"]
                        summary["rejection_classes"][fc] = summary["rejection_classes"].get(fc, 0) + 1
        else:
            for idx, event in enumerate(events):
                outage_now = simulate_outage and (idx % 2 == 0)
                res = self.send_with_retry(event, simulate_outage=outage_now)
                summary[res["status"]] = summary.get(res["status"], 0) + 1
                if res.get("failure_class"):
                    fc = res["failure_class"]
                    summary["rejection_classes"][fc] = summary["rejection_classes"].get(fc, 0) + 1
                if interval > 0:
                    self.sleep_fn(interval)

        summary["workers"] = workers
        summary["buffered_in_db"] = self.buffer.count()
        return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="RelayGrid Distributed Edge Simulator")
    parser.add_argument("--api-url", default=os.getenv("RELAYGRID_API_URL", "http://127.0.0.1:8000/api/v1/events"))
    parser.add_argument("--api-key", default=os.getenv("RELAYGRID_EDGE_API_KEY", "relaygrid-edge-key-01"))
    parser.add_argument("--device-id", default=os.getenv("RELAYGRID_DEVICE_ID"), help="Use one portal device")
    parser.add_argument("--check", action="store_true", help="Verify device credentials without sending events")
    parser.add_argument("--devices", type=int, default=3)
    parser.add_argument("--events-per-device", type=int, default=10)
    parser.add_argument("--rate", type=float, default=10.0)
    parser.add_argument(
        "--scenario",
        choices=[
            "normal",
            "duplicates",
            "concurrent_duplicates",
            "malformed",
            "delayed",
            "out_of_order",
            "mixed",
            "simultaneous",
            "network_outage",
        ],
        default="mixed",
    )
    parser.add_argument("--duplicate-rate", type=float, default=0.0, help="Duplicate injection fraction (0.0-1.0)")
    parser.add_argument("--delay-rate", type=float, default=0.0, help="Delayed delivery fraction (0.0-1.0)")
    parser.add_argument("--out-of-order-rate", type=float, default=0.0, help="Out-of-order delivery fraction (0.0-1.0)")
    parser.add_argument("--malformed-rate", type=float, default=0.0, help="Malformed payload fraction (0.0-1.0)")
    parser.add_argument("--delay-min-sec", type=int, default=45)
    parser.add_argument("--delay-max-sec", type=int, default=180)
    parser.add_argument("--concurrent-duplicates", type=int, default=0, help="Copies sent per event in concurrent_duplicates scenario")
    parser.add_argument("--workers", type=int, default=1, help="Concurrent sender threads simulating multiple edge clients")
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
        parser.error("--check requires --device-id or RELAYGRID_DEVICE_ID")
    if args.device_id and args.api_key == "relaygrid-edge-key-01":
        parser.error("Set RELAYGRID_EDGE_API_KEY to the registered device key")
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
        duplicate_rate=max(0.0, min(1.0, args.duplicate_rate)),
        delay_rate=max(0.0, min(1.0, args.delay_rate)),
        out_of_order_rate=max(0.0, min(1.0, args.out_of_order_rate)),
        malformed_rate=max(0.0, min(1.0, args.malformed_rate)),
        delay_min_sec=args.delay_min_sec,
        delay_max_sec=args.delay_max_sec,
        concurrent_duplicates=args.concurrent_duplicates,
        workers=args.workers,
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
