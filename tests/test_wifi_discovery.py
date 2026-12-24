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


def test_friendly_name_and_vendor_detection():
    from simulators.wifi_discovery import is_randomized_mac, lookup_mac_vendor, resolve_device_name

    assert lookup_mac_vendor("24:6f:28:11:22:33") == "Espressif ESP"
    assert lookup_mac_vendor("b8:27:eb:aa:bb:cc") == "Raspberry Pi"
    assert lookup_mac_vendor("50:c7:bf:00:11:22") == "TP-Link"
    assert is_randomized_mac("da:11:22:33:44:55") is True
    assert is_randomized_mac("24:6f:28:11:22:33") is False

    name, method = resolve_device_name("192.0.2.1", "50:c7:bf:00:11:22")
    assert "TP-Link" in name or "Router" in name
    assert method in ("lan_rdns", "lan_mdns", "lan_netbios", "lan_arp")


def test_network_change_replaces_pending_devices_only(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app)
    url = "/api/v1/portal/devices/discovered"
    token = client.post("/api/v1/portal/discovery/token").get_json()["discovery_token"]
    agent = app.test_client()

    def sync(devices):
        return agent.post(url + "/sync", json={"devices": devices}, headers={"X-Discovery-Token": token})

    assert sync([{"fingerprint": "home"}, {"fingerprint": "saved"}]).status_code == 200
    saved = client.post(url + "/saved/approve").get_json()["device"]["device_id"]
    assert sync([{"fingerprint": "college"}]).get_json()["total_discovered"] == 1
    assert client.post(url + "/home/approve").status_code == 404
    assert sync([{}]).status_code == 400
    assert [d["fingerprint"] for d in client.get(url).get_json()["items"]] == ["college"]
    assert sync([]).get_json()["total_discovered"] == 0
    assert client.get(url).get_json()["items"] == []
    assert saved in [d["device_id"] for d in client.get("/api/v1/portal/devices").get_json()["items"]]


def test_pending_devices_expire_by_server_time(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app)
    url = "/api/v1/portal/devices/discovered"
    assert client.post(url + "/sync", json={"devices": [
        {"fingerprint": "old", "last_seen": "2099-01-01T00:00:00Z"}
    ]}).status_code == 200
    repo = app.extensions["relaygrid"]["repo"]
    email = "wifi@example.test"
    stamp = repo.get_user(email)["discovery_synced_at"]
    repo.update_user(email, discovery_synced_at="2000-01-01T00:00:00+00:00")
    assert not repo.remove_discovery(email, "old", stamp)
    response = client.get(url).get_json()
    assert response["expired"] is True
    assert response["items"] == []
    assert client.post(url + "/old/approve").status_code == 404
    assert client.delete(url + "/old").status_code == 404
    assert client.post(url + "/sync", json={"devices": [{"fingerprint": "new"}]}).status_code == 200
    assert client.delete(url + "/new").status_code == 200
    assert client.get(url).get_json()["items"] == []


def test_scan_agent_presence_and_matching_completion(aws_env):
    app = create_app(aws_env["settings"])
    client = _register_and_login(app)
    agent = app.test_client()
    url = "/api/v1/portal/devices/discovered"
    token = client.post("/api/v1/portal/discovery/token").get_json()["discovery_token"]
    headers = {"X-Discovery-Token": token}
    assert client.get(url).get_json()["agent_online"] is False
    assert agent.get(url + "/scan-request", headers={"X-Discovery-Token": "wrong"}).status_code == 401
    assert client.get(url).get_json()["agent_online"] is False
    assert agent.get(url + "/scan-request", headers=headers).get_json()["status"] == "idle"
    assert client.get(url).get_json()["agent_online"] is True
    request = client.post(url + "/request-scan").get_json()
    assert request["status"] == "pending"
    state = client.get(url).get_json()
    assert state["scan_request_id"] == request["request_id"]
    assert state["scan_requested_at"]
    assert agent.get(url + "/scan-request", headers=headers).get_json()["request_id"] == request["request_id"]
    assert agent.post(url + "/sync", headers=headers, json={"devices": [], "request_id": "other"}).status_code == 200
    assert client.get(url).get_json()["scan_status"] == "pending"
    assert agent.post(url + "/sync", headers=headers, json={"devices": [], "request_id": request["request_id"]}).status_code == 200
    assert client.get(url).get_json()["scan_status"] == "completed"
    repo = app.extensions["relaygrid"]["repo"]
    repo.update_user("wifi@example.test", discovery_agent_seen_at="2000-01-01T00:00:00+00:00")
    assert client.get(url).get_json()["agent_online"] is False