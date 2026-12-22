import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from locust import HttpUser, between, task


class EdgeDeviceUser(HttpUser):
    """Locust load user simulating distributed IoT edge devices."""

    wait_time = between(0.05, 0.2)
    headers = {
        "Content-Type": "application/json",
        "X-API-Key": os.getenv("RELAYGRID_EDGE_API_KEY", "relaygrid-edge-key-01"),
    }

    def on_start(self):
        self.device_id = f"locust-edge-{uuid.uuid4().hex[:6]}"
        self.seq = 0
        self.last_event = None

    @task(7)
    def send_valid_telemetry(self):
        self.seq += 1
        evt = {
            "schema_version": "1.0",
            "event_id": f"evt-{uuid.uuid4()}",
            "device_id": self.device_id,
            "event_type": "telemetry",
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "sequence_number": self.seq,
            "payload": {
                "temperature_c": round(random.uniform(20.0, 35.0), 2),
                "humidity_pct": round(random.uniform(35.0, 75.0), 2),
                "battery_pct": 92.0,
                "status": "OK",
            },
        }
        self.last_event = evt
        self.client.post("/api/v1/events", json=evt, headers=self.headers, name="/api/v1/events [valid]")

    @task(2)
    def send_duplicate_event(self):
        if self.last_event:
            self.client.post(
                "/api/v1/events",
                json=self.last_event,
                headers=self.headers,
                name="/api/v1/events [duplicate]",
            )

    @task(1)
    def send_delayed_event(self):
        self.seq += 1
        ts = (datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat().replace("+00:00", "Z")
        evt = {
            "schema_version": "1.0",
            "event_id": f"evt-{uuid.uuid4()}",
            "device_id": self.device_id,
            "event_type": "telemetry",
            "timestamp": ts,
            "sequence_number": self.seq,
            "payload": {"temperature_c": 26.0, "status": "DELAYED_TEST"},
        }
        self.client.post("/api/v1/events", json=evt, headers=self.headers, name="/api/v1/events [delayed]")
