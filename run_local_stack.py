import os
import signal
import subprocess
import sys
import time
from pathlib import Path
import requests

ROOT = Path(__file__).resolve().parent
VENV_PYTHON = str(ROOT / ".venv" / "Scripts" / "python.exe")
MOTO_EXE = str(ROOT / ".venv" / "Scripts" / "moto_server.exe")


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
    env["APEX_LOCAL_ACCOUNTS_DB"] = str(ROOT / ".local" / "accounts.sqlite3")
    env["AWS_ENDPOINT_URL"] = "http://127.0.0.1:5000"
    env["AWS_ACCESS_KEY_ID"] = "test"
    env["AWS_SECRET_ACCESS_KEY"] = "test"
    env["AWS_REGION"] = "us-east-1"

    procs = []
    running = True

    def _shutdown(signum=None, frame=None):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        print("1/5 Starting Moto Server on http://127.0.0.1:5000 ...", flush=True)
        moto_proc = subprocess.Popen(
            [MOTO_EXE, "-H", "127.0.0.1", "-p", "5000"],
            env=env,
            cwd=str(ROOT),
        )
        procs.append(moto_proc)
        wait_for_url("http://127.0.0.1:5000/moto-api/")

        print("2/5 Initializing SQS, DLQ, DynamoDB, S3, and SNS ...", flush=True)
        subprocess.run([VENV_PYTHON, str(ROOT / "infra" / "init_aws.py")], env=env, cwd=str(ROOT), check=True)

        print("3/5 Starting Flask/Waitress API on http://127.0.0.1:8000 ...", flush=True)
        api_proc = subprocess.Popen([VENV_PYTHON, str(ROOT / "run_api.py")], env=env, cwd=str(ROOT))
        procs.append(api_proc)

        print("4/5 Starting Async Reconciliation Worker ...", flush=True)
        worker_proc = subprocess.Popen([VENV_PYTHON, str(ROOT / "run_worker.py")], env=env, cwd=str(ROOT))
        procs.append(worker_proc)

        wait_for_url("http://127.0.0.1:8000/api/v1/health")

        print("5/5 Seeding initial edge telemetry batch (mixed scenario) ...", flush=True)
        subprocess.run(
            [
                VENV_PYTHON,
                str(ROOT / "simulators" / "edge_simulator.py"),
                "--devices",
                "3",
                "--events-per-device",
                "5",
                "--rate",
                "30",
                "--scenario",
                "mixed",
            ],
            env=env,
            cwd=str(ROOT),
            check=False,
        )

        print("\n===================================================", flush=True)
        print("APEX EventHub is LIVE!", flush=True)
        print("Dashboard URL : http://127.0.0.1:8000", flush=True)
        print("API Health    : http://127.0.0.1:8000/api/v1/health", flush=True)
        print("Moto Server   : http://127.0.0.1:5000/moto-api/", flush=True)
        print("===================================================\n", flush=True)

        while running:
            for p in procs:
                if p.poll() is not None:
                    print(f"Child process PID {p.pid} exited with code {p.returncode}. Stopping stack.", flush=True)
                    running = False
                    break
            time.sleep(1.0)
    finally:
        for p in reversed(procs):
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=5)
                except Exception:
                    p.kill()
        print("APEX EventHub stack stopped.", flush=True)


if __name__ == "__main__":
    main()
