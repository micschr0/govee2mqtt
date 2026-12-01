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
# Public anycast A records returned for snapshot.debian.org by both public DNS
# providers. The runner's regional resolver may return different Fastly nodes.
addresses.update(f"151.101.{site}.132" for site in (2, 66, 130, 194))
# The runner and guest resolvers can select different GitHub endpoints.
github = json.loads(sys.stdin.read())
for service, minimum_prefix in (("packages", 24), ("git", 20)):
    for cidr in github[service]:
        network = ipaddress.ip_network(cidr)
        if network.version != 4:
            continue
        if not network.is_global or network.is_multicast or network.prefixlen < minimum_prefix:
            raise SystemExit(f"Unexpected public GitHub {service} IPv4 range")
        addresses.add(str(network))
print(" ".join(sorted(addresses)))
