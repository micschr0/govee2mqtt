"""Resolve the reviewed public dependency hosts to exact IPv4 allowlist entries."""

import ipaddress
from pathlib import Path
import socket
import sys


addresses = set()
for host in Path(sys.argv[1]).read_text().splitlines():
    for *_, endpoint in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM):
        ip = ipaddress.IPv4Address(endpoint[0])
        if not ip.is_global or ip.is_multicast:
            raise SystemExit(f"Nonpublic DNS address for {host}; refusing to provision")
        addresses.add(str(ip))
if not addresses:
    raise SystemExit("Empty dependency allowlist")
print(" ".join(sorted(addresses)))
