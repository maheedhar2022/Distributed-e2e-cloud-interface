import argparse
import concurrent.futures
import ipaddress
import json
import os
import platform
import re
import socket
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

DEFAULT_BEACON_PORT = 45454
BEACON_MAGIC = "APEX_EVENTHUB_BEACON"


def get_local_ipv4() -> str:
    """Determine the primary LAN IPv4 address used for outbound traffic."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())
    finally:
        sock.close()


def parse_arp_output(output: str) -> List[Dict[str, str]]:
    """Parse Windows `arp -a` or Linux/macOS `arp -n` / `ip neigh` output into IP/MAC pairs."""
    devices: List[Dict[str, str]] = []
    seen = set()
    # Matches IPv4 followed by MAC (xx-xx-xx-xx-xx-xx or xx:xx:xx:xx:xx:xx)
    pattern = re.compile(
        r"(\d{1,3}(?:\.\d{1,3}){3}).*?([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})"
    )
    for line in output.splitlines():
        match = pattern.search(line)
        if not match:
            continue
        ip_str, mac_raw = match.group(1), match.group(2)
        mac = mac_raw.replace("-", ":").lower()
        # Skip broadcast / multicast / invalid MACs
        if mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00") or ip_str.endswith(".255"):
            continue
        try:
            ip_obj = ipaddress.ip_address(ip_str)
            if ip_obj.is_multicast or ip_obj.is_loopback:
                continue
        except ValueError:
            continue
        if mac not in seen:
            seen.add(mac)
            devices.append({"ip_address": ip_str, "mac_address": mac})
    return devices


def _ping_host(ip_str: str) -> None:
    is_win = platform.system().lower().startswith("win")
    cmd = ["ping", "-n", "1", "-w", "250", ip_str] if is_win else ["ping", "-c", "1", "-W", "1", ip_str]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ping_sweep_subnet(local_ip: str, max_workers: int = 32) -> None:
    """Best-effort ICMP sweep of the /24 subnet to populate the OS ARP cache."""
    network = ipaddress.ip_network(f"{local_ip}/24", strict=False)
    targets = [str(host) for host in network.hosts() if str(host) != local_ip]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        list(executor.map(_ping_host, targets))


def discover_arp_devices(do_sweep: bool = False) -> List[Dict[str, Any]]:
    local_ip = get_local_ipv4()
    if do_sweep:
        ping_sweep_subnet(local_ip)
    try:
        cmd = ["arp", "-a"] if platform.system().lower().startswith("win") else ["arp", "-n"]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        entries = parse_arp_output(proc.stdout or "")
    except Exception:
        entries = []

    now_iso = datetime.now(timezone.utc).isoformat()
    results: List[Dict[str, Any]] = []
    for entry in entries:
        ip_str = entry["ip_address"]
        mac = entry["mac_address"]
        try:
            hostname = socket.gethostbyaddr(ip_str)[0]
        except OSError:
            hostname = f"lan-device-{ip_str.split('.')[-1]}"
        results.append({
            "fingerprint": f"mac-{mac.replace(':', '')}",
            "name": hostname[:80],
            "ip_address": ip_str,
            "mac_address": mac,
            "method": "lan_arp",
            "device_type": "wifi_lan_host",
            "last_seen": now_iso,
        })
    return results


def listen_udp_beacons(port: int = DEFAULT_BEACON_PORT, timeout_sec: float = 3.0) -> List[Dict[str, Any]]:
    """Listen for UDP broadcast beacons from IoT devices / simulators on the same Wi-Fi."""
    found: Dict[str, Dict[str, Any]] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("", port))
        sock.settimeout(0.5)
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            try:
                msg = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if msg.get("magic") != BEACON_MAGIC:
                continue
            fp = str(msg.get("device_id") or f"udp-{addr[0]}").strip()
            found[fp] = {
                "fingerprint": fp[:64],
                "name": str(msg.get("name") or fp)[:80],
                "ip_address": addr[0],
                "mac_address": str(msg.get("mac_address") or ""),
                "method": "udp_beacon",
                "device_type": str(msg.get("device_type") or "iot_sensor")[:40],
                "last_seen": datetime.now(timezone.utc).isoformat(),
            }
    except OSError:
        pass
    finally:
        sock.close()
    return list(found.values())


def send_udp_beacon(name: str, device_id: str, port: int = DEFAULT_BEACON_PORT, device_type: str = "iot_sensor") -> None:
    """Broadcast a single discovery beacon on the local Wi-Fi subnet."""
    payload = {
        "magic": BEACON_MAGIC,
        "device_id": device_id,
        "name": name,
        "device_type": device_type,
        "ip_address": get_local_ipv4(),
    }
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        sock.sendto(json.dumps(payload).encode("utf-8"), ("255.255.255.255", port))
    finally:
        sock.close()


def sync_to_portal(api_base: str, token: str, devices: List[Dict[str, Any]]) -> Dict[str, Any]:
    url = api_base.rstrip("/") + "/api/v1/portal/devices/discovered/sync"
    resp = requests.post(
        url,
        json={"devices": devices},
        headers={"X-Discovery-Token": token, "Content-Type": "application/json"},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()


def main() -> None:
    parser = argparse.ArgumentParser(description="APEX EventHub Local Wi-Fi Device Discovery Agent")
    parser.add_argument("--api-url", default=os.getenv("APEX_PORTAL_URL", "http://13.201.16.150"))
    parser.add_argument("--token", default=os.getenv("APEX_DISCOVERY_TOKEN", ""))
    parser.add_argument("--scan-subnet", action="store_true", help="Perform a fast /24 ping sweep before reading ARP")
    parser.add_argument("--beacon-port", type=int, default=DEFAULT_BEACON_PORT)
    parser.add_argument("--beacon-timeout", type=float, default=3.0)
    parser.add_argument("--watch", type=int, default=0, help="Repeat discovery every N seconds (0 = single run)")
    parser.add_argument("--dry-run", action="store_true", help="Print discovered devices without syncing to portal")
    parser.add_argument("--broadcast-test", metavar="NAME", help="Broadcast a test IoT beacon on the Wi-Fi and exit")
    args = parser.parse_args()

    if args.broadcast_test:
        dev_id = f"wifi-{re.sub(r'[^a-z0-9]+', '-', args.broadcast_test.lower()).strip('-')}"
        send_udp_beacon(args.broadcast_test, dev_id, port=args.beacon_port)
        print(f"Broadcasted beacon for '{args.broadcast_test}' ({dev_id}) on UDP port {args.beacon_port}")
        return

    if not args.dry_run and not args.token:
        parser.error("--token (or APEX_DISCOVERY_TOKEN) is required unless --dry-run is set.")

    while True:
        beacons = listen_udp_beacons(port=args.beacon_port, timeout_sec=args.beacon_timeout)
        arp_devices = discover_arp_devices(do_sweep=args.scan_subnet)
        merged: Dict[str, Dict[str, Any]] = {d["fingerprint"]: d for d in arp_devices}
        for b in beacons:
            merged[b["fingerprint"]] = b  # prefer richer UDP beacon metadata
        discovered = list(merged.values())

        print(f"Found {len(discovered)} nearby Wi-Fi device(s) ({len(beacons)} UDP beacon, {len(arp_devices)} LAN ARP)")
        if args.dry_run:
            print(json.dumps(discovered, indent=2))
        else:
            res = sync_to_portal(args.api_url, args.token, discovered)
            print(json.dumps(res, indent=2))

        if args.watch <= 0:
            break
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
