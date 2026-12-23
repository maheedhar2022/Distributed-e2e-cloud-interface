from app import create_app
from simulators.wifi_discovery import parse_arp_output


def _register_and_login(app, email="wifi@example.test", password="StrongPassword123"):
    client = app.test_client()
    resp = client.post(
        "/register",
        data={
            "name": "WiFi Owner",
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )
    assert resp.status_code == 302
    return client


def test_parse_arp_output_windows_and_linux():
    win_out = """
Interface: 192.168.1.5 --- 0xc
  Internet Address      Physical Address      Type
  192.168.1.1           aa-bb-cc-dd-ee-01     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
"""
    parsed_win = parse_arp_output(win_out)
    assert len(parsed_win) == 1
    assert parsed_win[0] == {"ip_address": "192.168.1.1", "mac_address": "aa:bb:cc:dd:ee:01"}

    linux_out = """
? (10.0.0.42) at 11:22:33:44:55:66 [ether] on wlan0
"""
    parsed_linux = parse_arp_output(linux_out)
    assert len(parsed_linux) == 1
    assert parsed_linux[0] == {"ip_address": "10.0.0.42", "mac_address": "11:22:33:44:55:66"}


def test_wifi_discovery_sync_approve_and_dismiss(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app)

    # Generate discovery token
    tok_resp = client.post("/api/v1/portal/discovery/token")
    assert tok_resp.status_code == 201
    token = tok_resp.get_json()["discovery_token"]

    # Bad token rejected
    bad = app.test_client().post(
        "/api/v1/portal/devices/discovered/sync",
        json={"devices": []},
        headers={"X-Discovery-Token": "wrong-token"},
    )
    assert bad.status_code == 401

    # Sync from unauthenticated agent using valid X-Discovery-Token
    agent_client = app.test_client()
    sync = agent_client.post(
        "/api/v1/portal/devices/discovered/sync",
        json={
            "devices": [
                {
                    "fingerprint": "mac-aabbccddee01",
                    "name": "Living Room ESP32",
                    "ip_address": "192.168.1.22",
                    "mac_address": "aa:bb:cc:dd:ee:01",
                    "method": "udp_beacon",
                    "device_type": "iot_sensor",
                }
            ]
        },
        headers={"X-Discovery-Token": token},
    )
    assert sync.status_code == 200
    assert sync.get_json()["synced"] == 1

    listed = client.get("/api/v1/portal/devices/discovered").get_json()["items"]
    assert len(listed) == 1
    assert listed[0]["name"] == "Living Room ESP32"

    # Approve -> converts into registered device with one-time API key
    approved = client.post("/api/v1/portal/devices/discovered/mac-aabbccddee01/approve")
    assert approved.status_code == 201
    assert approved.get_json()["device"]["device_name"] == "Living Room ESP32"
    assert approved.get_json()["device_api_key"]
    assert client.get("/api/v1/portal/devices/discovered").get_json()["items"] == []
