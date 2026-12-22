import csv
import socket
import uuid
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent.parent
VENV_PYTHON = str(ROOT / ".venv" / "Scripts" / "python.exe")
MOTO_EXE = str(ROOT / ".venv" / "Scripts" / "moto_server.exe")
LOCUST_EXE = str(ROOT / ".venv" / "Scripts" / "locust.exe")
RESULTS_DIR = ROOT / "benchmarks" / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)


def wait_for_url(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(url, timeout=2.0)
            if r.status_code < 500:
                return
        except requests.RequestException:
            pass
        time.sleep(0.4)
    raise RuntimeError(f"Timed out waiting for {url}")


API = "http://127.0.0.1:8000/api/v1"


def admin_get(path, settings):
    response = requests.get(API + path, headers={"X-Admin-API-Key": settings.admin_api_key}, timeout=10)
    response.raise_for_status()
    return response.json()


def probe(settings, start_worker=None):
    """Measure producer submit to first observed persisted reconciliation."""
    event_id = "probe-" + uuid.uuid4().hex
    event = {
        "schema_version": "1.0", "event_id": event_id, "device_id": event_id,
        "sequence_number": 1, "timestamp": datetime.now(timezone.utc).isoformat(),
        "payload": {"temperature_c": 26},
    }
    begin = time.monotonic()
    response = requests.post(API + "/events", json=event,
                             headers={"X-API-Key": settings.edge_api_keys[0]}, timeout=10)
    if response.status_code != 202:
        raise RuntimeError(f"Probe rejected: {response.status_code}")
    accepted = time.monotonic()
    if start_worker:
        time.sleep(2)
        if not admin_get("/queues", settings)["main_queue"]["visible"]:
            raise RuntimeError("Probe was not queued during worker outage")
        restart = time.monotonic()
        start_worker()
    while time.monotonic() - begin < 60:
        rows = admin_get("/reconciliations", settings)["items"]
        row = next((r for r in rows if r["event_id"] == event_id), None)
        if row:
            observed = time.monotonic()
            if row["outcome"] != "PROCESSED":
                raise RuntimeError(f"Unexpected probe outcome: {row['outcome']}")
            return {
                "event_id": event_id, "outcome": row["outcome"],
                "http_ack_ms": round((accepted - begin) * 1000, 2),
                "observed_end_to_end_ms": round((observed - begin) * 1000, 2),
                "worker_start_to_result_ms": round((observed - restart) * 1000, 2) if start_worker else None,
            }
        time.sleep(0.1)
    raise TimeoutError("Probe was accepted but no reconciliation appeared")


def wait_for_drain(settings):
    deadline = time.monotonic() + 180
    empty = 0
    while time.monotonic() < deadline:
        queues = admin_get("/queues", settings)
        if queues["dlq"]["visible"]:
            raise RuntimeError("Unexpected dead-letter messages in benchmark")
        busy = any(queues["main_queue"][k] for k in ("visible", "in_flight", "delayed"))
        empty = 0 if busy else empty + 1
        if empty == 2:
            return
        time.sleep(0.5)
    raise TimeoutError("Incomplete benchmark: SQS did not drain")


def main() -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["APP_ENV"] = "local"
    env["AWS_ENDPOINT_URL"] = "http://127.0.0.1:5000"
    env["AWS_ACCESS_KEY_ID"] = "test"
    env["AWS_SECRET_ACCESS_KEY"] = "test"
    env["AWS_REGION"] = "us-east-1"

    # Never mix benchmark traffic with an existing local stack.
    for port in (5000, 8000):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Stop the local stack first: port {port} is in use")
    sys.path.insert(0, str(ROOT))
    env["API_PORT"] = "8000"
    env["RELAYGRID_API_URL"] = API + "/events"
    for key in ("APP_ENV", "AWS_ENDPOINT_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_REGION", "API_PORT"):
        os.environ[key] = env[key]
    from app.config import Settings
    settings = Settings()
    env["RELAYGRID_EDGE_API_KEY"] = settings.edge_api_keys[0]
    procs = []
    try:
        print("1. Starting Moto Server on 127.0.0.1:5000...")
        moto_proc = subprocess.Popen([MOTO_EXE, "-H", "127.0.0.1", "-p", "5000"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(moto_proc)
        wait_for_url("http://127.0.0.1:5000/moto-api/")

        print("2. Initializing local AWS infrastructure...")
        subprocess.run([VENV_PYTHON, str(ROOT / "infra" / "init_aws.py")], env=env, check=True)

        print("3. Starting Flask/Waitress API & Reconciliation Worker...")
        api_proc = subprocess.Popen([VENV_PYTHON, str(ROOT / "run_api.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(api_proc)

        def start_worker():
            procs.append(subprocess.Popen([VENV_PYTHON, str(ROOT / "run_worker.py")], env=env))

        wait_for_url("http://127.0.0.1:8000/api/v1/health")

        health = requests.get("http://127.0.0.1:8000/api/v1/health", timeout=5).json()
        dash_resp = requests.get("http://127.0.0.1:8000/", timeout=5)
        assert dash_resp.status_code == 200 and "RelayGrid" in dash_resp.text
        print(f"   Health: {health['status']} | Dashboard HTML: HTTP {dash_resp.status_code}")

        outage = probe(settings, start_worker)
        baseline = probe(settings)

        print("4. Running Edge Device Simulator (simultaneous duplicate + delayed + malformed + OOO)...")
        sim_out = subprocess.check_output(
            [
                VENV_PYTHON,
                str(ROOT / "simulators" / "edge_simulator.py"),
                "--devices", "3",
                "--events-per-device", "10",
                "--rate", "50",
                "--scenario", "simultaneous",
                "--duplicate-rate", "0.25",
                "--delay-rate", "0.25",
                "--out-of-order-rate", "0.2",
                "--malformed-rate", "0.2",
            ],
            env=env,
            text=True,
        )
        sim_summary = json.loads(sim_out)
        print(f"   Simultaneous simulator result: {sim_summary}")

        print("4b. Running concurrent duplicate burst (2 devices x 3 events x 4 concurrent copies)...")
        cdup_out = subprocess.check_output(
            [
                VENV_PYTHON,
                str(ROOT / "simulators" / "edge_simulator.py"),
                "--devices", "2",
                "--events-per-device", "3",
                "--rate", "0",
                "--scenario", "concurrent_duplicates",
                "--concurrent-duplicates", "4",
                "--workers", "4",
            ],
            env=env,
            text=True,
        )
        cdup_summary = json.loads(cdup_out)
        print(f"   Concurrent duplicate result: {cdup_summary}")

        print("5. Running Locust benchmark (10 users, spawn rate 5/s, 10s duration)...")
        csv_prefix = str(RESULTS_DIR / "locust_run")
        subprocess.run(
            [
                LOCUST_EXE,
                "-f",
                str(ROOT / "benchmarks" / "locustfile.py"),
                "--headless",
                "-u",
                "10",
                "-r",
                "5",
                "-t",
                "10s",
                "--host",
                "http://127.0.0.1:8000",
                "--csv",
                csv_prefix,
                "--only-summary",
            ],
            env=env,
            check=True,
        )

        print("6. Waiting for worker to drain SQS queue...")
        wait_for_drain(settings)
        final_stats = admin_get("/stats", settings)

        # Parse Locust CSV stats
        locust_stats = []
        stats_csv = Path(f"{csv_prefix}_stats.csv")
        if stats_csv.exists():
            with stats_csv.open("r", encoding="utf-8") as f:
                locust_stats = list(csv.DictReader(f))

        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "environment": f"Local Windows Python {sys.version.split()[0]} + Moto Server",
            "worker_unavailable_probe": outage,
            "online_probe": baseline,
            "workload": {"locust_users": 10, "spawn_rate": 5, "duration_sec": 10},
            "simulator_simultaneous_run": sim_summary,
            "simulator_concurrent_duplicates_run": cdup_summary,
            "system_stats_after_drain": final_stats,
            "locust_http_stats": locust_stats,
        }

        summary_json = RESULTS_DIR / "benchmark_summary.json"
        summary_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"7. Saved benchmark JSON to {summary_json}")

        # Also export to S3 benchmarks/
        from app.services.aws_clients import AWSClientBundle
        from app.services.s3_service import S3ArchiveService

        s3 = S3ArchiveService(AWSClientBundle(settings), settings)
        s3_uri = s3.export_benchmark_report("locust_local_run", report)
        print(f"   Exported benchmark report to {s3_uri}")

    finally:
        for p in procs:
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                p.kill()


if __name__ == "__main__":
    main()
