import json
import os
from pathlib import Path
import shutil
import subprocess
from threading import Thread
from unittest.mock import patch

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.auth.accounts import new_user


def test_missing_key_skips_database(aws_env):
    app = create_app(aws_env["settings"])
    with patch.object(app.extensions["relaygrid"]["repo"], "get_device_for_edge_auth") as lookup:
        for path in ["/api/v1/events", "/api/v1/edge/check"]:
            assert app.test_client().post(path, json={"device_id": "sensor"}).status_code == 401
        lookup.assert_not_called()


@pytest.mark.skipif(not shutil.which("javac"), reason="Requires JDK 17+")
def test_java_producer(aws_env, tmp_path):
    source = Path(__file__).resolve().parents[1] / "simulators" / "RelayEdge.java"
    subprocess.run(["javac", "--release", "17", "-d", str(tmp_path), str(source)], check=True)
    app = create_app(aws_env["settings"])
    client = app.test_client()
    user = new_user("Edge", "edge@example.test", "StrongPassword123")
    app.extensions["relaygrid"]["repo"].create_user(user)
    client.post("/login", data={"email": user["email"], "password": "StrongPassword123"})
    registration = client.post("/api/v1/portal/devices", json={"name": "Java sensor"}).json
    key = registration["device_api_key"]
    device = registration["device"]["device_id"]
    sqs = aws_env["clients"].sqs
    queue = aws_env["queues"]["main_queue_url"]
    with make_server("127.0.0.1", 0, app) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/api/v1/events"

        def run(arg, endpoint=url, credential=key):
            env = dict(os.environ, RELAYGRID_DEVICE_ID=device, RELAYGRID_EDGE_API_KEY=credential,
                       RELAYGRID_API_URL=endpoint)
            result = subprocess.run(["java", "-cp", str(tmp_path), "RelayEdge", arg],
                                    env=env, capture_output=True, text=True, timeout=20)
            assert credential not in result.stdout + result.stderr
            return result

        try:
            assert "HTTPS" in run("5", "http://example.invalid/api/v1/events").stderr
            assert run("NaN").returncode != 0
            assert "401" in run("5", credential="x" * 43).stderr
            assert run("--check").returncode == 0
            assert not sqs.receive_message(QueueUrl=queue).get("Messages")
            sent = run("4.2")
            assert sent.returncode == 0, sent.stderr
            event = json.loads(sqs.receive_message(QueueUrl=queue)["Messages"][0]["Body"])
            assert event["event_id"] in sent.stdout
            assert event["device_id"] == device
            assert event["sequence_number"] == 1
            assert event["payload"]["temperature_c"] == 4.2
            assert key not in json.dumps(event)
        finally:
            server.shutdown()
            thread.join()
