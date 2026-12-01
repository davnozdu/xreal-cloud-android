#!/usr/bin/env python3
"""Announce the server on the LAN: mDNS/Bonjour service _xreal-cloud._tcp
(phones and Macs find it with NsdManager / dns-sd) plus a UDP broadcast beacon on
27190 ("XREAL-CLOUD 1 <name> <video_port>") for clients without mDNS.
Needs host networking: multicast/broadcast does not leave a Docker bridge."""
import os, socket, time
from zeroconf import Zeroconf, ServiceInfo, IPVersion

NAME = os.environ.get("SERVER_NAME", socket.gethostname())
PORT = int(os.environ.get("VIDEO_PORT", "27191"))
BEACON = int(os.environ.get("BEACON_PORT", "27190"))

def lan_ips():
    out = []
    for line in os.popen("ip -4 -o addr show scope global").read().splitlines():
        parts = line.split()
        dev, ip = parts[1], parts[3].split("/")[0]
        if dev.startswith(("docker", "br-", "veth", "lxc", "lxd", "virbr", "tun", "wg", "qvs")) or ip.startswith("10.0.3."):
            continue
        out.append(ip)
    return out or ["0.0.0.0"]

ips = lan_ips()
info = ServiceInfo("_xreal-cloud._tcp.local.", f"{NAME}._xreal-cloud._tcp.local.",
                   addresses=[socket.inet_aton(i) for i in ips if i != "0.0.0.0"], port=PORT,
                   properties={"v": "1", "path": "/live", "input": "udp", "token": "1" if (os.environ.get("PASSWORD") or os.environ.get("TOKEN")) else "0"})
zc = Zeroconf(ip_version=IPVersion.V4Only)
try:
    zc.register_service(info, allow_name_change=True)
    print("[announce] mDNS", NAME, ips, PORT, flush=True)
except Exception as e:
    print("[announce] mDNS failed:", e, flush=True)

b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
b.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
msg = f"XREAL-CLOUD 1 {NAME} {PORT}".encode()
while True:
    try: b.sendto(msg, ("255.255.255.255", BEACON))
    except OSError: pass
    time.sleep(2)
