"""Resolve the reviewed public dependency hosts to exact IPv4 allowlist entries."""

import ipaddress
import json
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
# The runner and guest resolvers can select different GitHub registry endpoints.
packages = [ipaddress.ip_network(cidr) for cidr in json.loads(sys.stdin.read())["packages"]]
for network in packages:
    if network.version != 4:
        continue
    if not network.is_global or network.is_multicast or network.prefixlen < 24:
        raise SystemExit("Unexpected public GitHub Packages IPv4 range")
    addresses.add(str(network))
print(" ".join(sorted(addresses)))
