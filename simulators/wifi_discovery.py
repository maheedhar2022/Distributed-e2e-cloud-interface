import argparse
import concurrent.futures
import ipaddress
import json
import os
import platform
import re
import socket
import struct
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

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


# Common Wi-Fi OUI prefixes (first 3 bytes, lowercase colon-separated)
MAC_VENDORS: Dict[str, str] = {
    "00:1a:2b": "Cisco",
    "00:1e:58": "D-Link",
    "00:24:b2": "Netgear",
    "00:50:f2": "Microsoft",
    "18:fe:34": "Espressif ESP",
    "24:0a:c4": "Espressif ESP",
    "24:6f:28": "Espressif ESP",
    "30:ae:a4": "Espressif ESP",
    "3c:71:bf": "Espressif ESP",
    "40:f5:20": "Espressif ESP",
    "58:bf:25": "Espressif ESP",
    "7c:9e:bd": "Espressif ESP",
    "84:cc:a8": "Espressif ESP",
    "8c:aa:b5": "Espressif ESP",
    "94:b9:7e": "Espressif ESP",
    "a4:cf:12": "Espressif ESP",
    "ac:67:b2": "Espressif ESP",
    "b4:e6:2d": "Espressif ESP",
    "c4:4f:33": "Espressif ESP",
    "cc:50:e3": "Espressif ESP",
    "d8:a0:1d": "Espressif ESP",
    "dc:4f:22": "Espressif ESP",
    "ec:fa:bc": "Espressif ESP",
    "b8:27:eb": "Raspberry Pi",
    "dc:a6:32": "Raspberry Pi",
    "e4:5f:01": "Raspberry Pi",
    "28:cd:c1": "Raspberry Pi",
    "d8:3a:dd": "Raspberry Pi",
    "00:0c:29": "VMware",
    "08:00:27": "VirtualBox",
    "00:15:5d": "Hyper-V",
    "50:c7:bf": "TP-Link",
    "60:32:b1": "TP-Link",
    "c0:25:e9": "TP-Link",
    "d8:0d:17": "TP-Link",
    "e4:c3:2a": "TP-Link",
    "f4:f2:6d": "TP-Link",
    "98:da:c4": "TP-Link",
    "3c:84:6a": "TP-Link",
    "14:cc:20": "TP-Link",
    "a4:2b:b0": "TP-Link",
    "00:17:88": "Philips Hue",
    "18:b4:30": "Google Nest",
    "f4:f5:d8": "Google",
    "54:60:09": "Google",
    "a4:77:33": "Google",
    "44:07:0b": "Google",
    "38:f7:3d": "Amazon",
    "68:37:e9": "Amazon",
    "74:c2:46": "Amazon",
    "f0:f0:a4": "Amazon",
    "fc:65:de": "Amazon",
    "00:1c:b3": "Apple",
    "3c:22:fb": "Apple",
    "a4:83:e7": "Apple",
    "ac:bc:32": "Apple",
    "f0:18:98": "Apple",
    "14:7d:da": "Apple",
    "88:66:5a": "Apple",
    "28:6c:07": "Xiaomi",
    "34:ce:00": "Xiaomi",
    "64:09:80": "Xiaomi",
    "78:11:dc": "Xiaomi",
    "00:26:37": "Samsung",
    "34:23:ba": "Samsung",
    "50:01:bb": "Samsung",
    "78:47:1d": "Samsung",
    "a0:82:1f": "Samsung",
    "bc:14:ef": "Samsung",
    "c4:73:1e": "Samsung",
    "d0:22:be": "Samsung",
    "00:1f:3c": "Intel",
    "3c:a9:f4": "Intel",
    "a0:36:9f": "Intel",
    "d4:3d:7e": "Intel",
    "e8:b1:fc": "Intel",
    "00:e0:4c": "Realtek",
    "54:04:a6": "ASUS",
    "ac:9e:17": "ASUS",
    "d8:50:e6": "ASUS",
    "10:c3:7b": "ASUS",
    "04:d4:c4": "ASUS",
}


def is_randomized_mac(mac: str) -> bool:
    """Return True if the MAC uses the locally-administered bit (private phone/laptop MAC)."""
    clean = mac.replace("-", ":").lower()
    parts = clean.split(":")
    if len(parts) < 1 or len(parts[0]) < 2:
        return False
    return parts[0][1] in ("2", "6", "a", "e")


def lookup_mac_vendor(mac: str) -> Optional[str]:
    clean = mac.replace("-", ":").lower()
    prefix = ":".join(clean.split(":")[:3])
    return MAC_VENDORS.get(prefix)


def _clean_hostname(name: str) -> str:
    cleaned = name.strip().rstrip(".")
    for suffix in (".local", ".lan", ".home", ".home.arpa"):
        if cleaned.lower().endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
    return cleaned.strip()


def resolve_netbios_name(ip_str: str, timeout: float = 0.6) -> Optional[str]:
    """Query UDP/137 NetBIOS NBSTAT to discover Windows/NAS/printer hostnames."""
    # Transaction ID + standard flags + 1 question for '*' (CKAAA...AAA) NBSTAT
    query = (
        b"\x13\x37\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
        b"\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00"
        b"\x00\x21\x00\x01"
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(query, (ip_str, 137))
        data, _ = sock.recvfrom(2048)
        if len(data) < 57:
            return None
        num_names = data[56]
        offset = 57
        for _ in range(num_names):
            if offset + 18 > len(data):
                break
            raw_name = data[offset : offset + 15].decode("ascii", errors="ignore").strip()
            suffix = data[offset + 15]
            flags = struct.unpack("!H", data[offset + 16 : offset + 18])[0]
            is_group = bool(flags & 0x8000)
            offset += 18
            # Unique workstation/server name (0x00 or 0x20)
            if raw_name and not is_group and suffix in (0x00, 0x20):
                return raw_name
    except OSError:
        return None
    finally:
        sock.close()
    return None


def _decode_dns_name(data: bytes, offset: int) -> Tuple[str, int]:
    labels: List[str] = []
    jumped = False
    orig_offset = offset
    seen = set()
    while offset < len(data):
        if offset in seen:
            break
        seen.add(offset)
        length = data[offset]
        if length == 0:
            offset += 1
            break
        if (length & 0xC0) == 0xC0:
            if offset + 1 >= len(data):
                break
            ptr = ((length & 0x3F) << 8) | data[offset + 1]
            if not jumped:
                orig_offset = offset + 2
                jumped = True
            offset = ptr
        else:
            offset += 1
            labels.append(data[offset : offset + length].decode("utf-8", errors="ignore"))
            offset += length
    return ".".join(labels), (orig_offset if jumped else offset)


def resolve_mdns_hostname(ip_str: str, timeout: float = 0.7) -> Optional[str]:
    """Send a unicast mDNS PTR query for <reversed-ip>.in-addr.arpa to discover .local names."""
    rev = ".".join(reversed(ip_str.split("."))) + ".in-addr.arpa"
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in rev.split(".")) + b"\x00"
    header = b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
    packet = header + qname + b"\x00\x0c\x00\x01"  # PTR IN
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (ip_str, 5353))
        data, _ = sock.recvfrom(2048)
        if len(data) < 12:
            return None
        ancount = struct.unpack("!H", data[6:8])[0]
        if ancount < 1:
            return None
        # Skip question section
        offset = 12
        _, offset = _decode_dns_name(data, offset)
        offset += 4
        for _ in range(ancount):
            if offset + 10 > len(data):
                break
            _, offset = _decode_dns_name(data, offset)
            rtype, _, _, rdlen = struct.unpack("!HHIH", data[offset : offset + 10])
            offset += 10
            if rtype == 12:  # PTR
                target, _ = _decode_dns_name(data, offset)
                cleaned = _clean_hostname(target)
                if cleaned:
                    return cleaned
            offset += rdlen
    except OSError:
        return None
    finally:
        sock.close()
    return None


def resolve_device_name(ip_str: str, mac: str, is_gateway: bool = False) -> Tuple[str, str]:
    """Return (friendly_name, discovery_method) using rDNS -> mDNS -> NetBIOS -> vendor fallback."""
    # 1. Reverse DNS
    try:
        host = _clean_hostname(socket.gethostbyaddr(ip_str)[0])
        if host and host != ip_str:
            return host[:80], "lan_rdns"
    except OSError:
        pass

    # 2. mDNS (.local / Apple / Chromecast / ESP32 / RPi)
    mdns_name = resolve_mdns_hostname(ip_str)
    if mdns_name:
        return mdns_name[:80], "lan_mdns"

    # 3. NetBIOS (Windows PCs / NAS / printers)
    nb_name = resolve_netbios_name(ip_str)
    if nb_name:
        return nb_name[:80], "lan_netbios"

    # 4. Friendly vendor / gateway / private MAC label
    last_octet = ip_str.split(".")[-1]
    vendor = lookup_mac_vendor(mac)
    if is_gateway or last_octet == "1":
        return f"{vendor + ' ' if vendor else ''}Wi-Fi Router ({ip_str})"[:80], "lan_arp"
    if vendor:
        return f"{vendor} Device ({ip_str})"[:80], "lan_arp"
    if is_randomized_mac(mac):
        return f"Private Mobile/PC ({ip_str})"[:80], "lan_arp"
    return f"Wi-Fi Device ({ip_str})"[:80], "lan_arp"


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

    def _build(entry: Dict[str, str]) -> Dict[str, Any]:
        ip_str = entry["ip_address"]
        mac = entry["mac_address"]
        name, method = resolve_device_name(ip_str, mac)
        return {
            "fingerprint": f"mac-{mac.replace(':', '')}",
            "name": name,
            "ip_address": ip_str,
            "mac_address": mac,
            "method": method,
            "device_type": "wifi_router" if ip_str.endswith(".1") else "wifi_lan_host",
            "last_seen": now_iso,
        }

    if not entries:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(entries))) as executor:
        return list(executor.map(_build, entries))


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


def poll_scan_request(api_base: str, token: str) -> Dict[str, Any]:
    response = requests.get(
        api_base.rstrip("/") + "/api/v1/portal/devices/discovered/scan-request",
        headers={"X-Discovery-Token": token}, timeout=10,
    )
    response.raise_for_status()
    return response.json()


def sync_to_portal(api_base: str, token: str, devices: List[Dict[str, Any]], request_id: Optional[str] = None) -> Dict[str, Any]:
    url = api_base.rstrip("/") + "/api/v1/portal/devices/discovered/sync"
    resp = requests.post(
        url,
        json={"devices": devices, **({"request_id": request_id} if request_id else {})},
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
    parser.add_argument("--watch", type=int, default=0, help="Poll the portal for scan requests every N seconds (0 = scan once)")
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
        request_id = None
        if args.watch > 0:
            request = poll_scan_request(args.api_url, args.token)
            if request.get("status") != "pending":
                time.sleep(max(2, args.watch))
                continue
            request_id = request.get("request_id")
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
            res = sync_to_portal(args.api_url, args.token, discovered, request_id=request_id)
            print(json.dumps(res, indent=2))

        if args.watch <= 0:
            break


if __name__ == "__main__":
    main()
