import csv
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


def main() -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["APP_ENV"] = "local"
    env["AWS_ENDPOINT_URL"] = "http://127.0.0.1:5000"
    env["AWS_ACCESS_KEY_ID"] = "test"
    env["AWS_SECRET_ACCESS_KEY"] = "test"
    env["AWS_REGION"] = "us-east-1"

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
        worker_proc = subprocess.Popen([VENV_PYTHON, str(ROOT / "run_worker.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.extend([api_proc, worker_proc])
        wait_for_url("http://127.0.0.1:8000/api/v1/health")

        health = requests.get("http://127.0.0.1:8000/api/v1/health", timeout=5).json()
        dash_resp = requests.get("http://127.0.0.1:8000/", timeout=5)
        assert dash_resp.status_code == 200 and "APEX EventHub" in dash_resp.text
        print(f"   Health: {health['status']} | Dashboard HTML: HTTP {dash_resp.status_code}")

        print("4. Running Edge Device Simulator (mixed scenario: 3 devices x 10 events)...")
        sim_out = subprocess.check_output(
            [VENV_PYTHON, str(ROOT / "simulators" / "edge_simulator.py"), "--devices", "3", "--events-per-device", "10", "--rate", "50", "--scenario", "mixed"],
            env=env,
            text=True,
        )
        sim_summary = json.loads(sim_out)
        print(f"   Simulator result: {sim_summary}")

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
        for _ in range(30):
            stats = requests.get("http://127.0.0.1:8000/api/v1/stats", timeout=5).json()
            if stats["summary"]["queue_backlog"] == 0:
                break
            time.sleep(0.5)

        final_stats = requests.get("http://127.0.0.1:8000/api/v1/stats", timeout=5).json()

        # Parse Locust CSV stats
        locust_stats = []
        stats_csv = Path(f"{csv_prefix}_stats.csv")
        if stats_csv.exists():
            with stats_csv.open("r", encoding="utf-8") as f:
                locust_stats = list(csv.DictReader(f))

        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "environment": "Local Windows Python 3.11.5 + Moto Server (in-memory emulator)",
            "workload": {"locust_users": 10, "spawn_rate": 5, "duration_sec": 10},
            "simulator_mixed_run": sim_summary,
            "system_stats_after_drain": final_stats,
            "locust_http_stats": locust_stats,
        }

        summary_json = RESULTS_DIR / "benchmark_summary.json"
        summary_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"7. Saved benchmark JSON to {summary_json}")

        # Also export to S3 benchmarks/
        sys.path.insert(0, str(ROOT))
        from app.config import Settings
        from app.services.aws_clients import AWSClientBundle
        from app.services.s3_service import S3ArchiveService

        s3 = S3ArchiveService(AWSClientBundle(Settings(app_env="local", aws_endpoint_url="http://127.0.0.1:5000")), Settings())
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
