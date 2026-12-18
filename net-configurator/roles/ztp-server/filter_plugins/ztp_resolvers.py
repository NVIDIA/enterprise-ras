# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""The ZTP server's upstream resolvers, decided before any service is touched (ADR-0174).

`ztp_resolver_plan` turns the operator override (`ztp_upstream_dns`) or what the
server reports about itself into the list dnsmasq forwards to. It returns
{"upstreams", "comment", "error"}; the role stops on a non-empty error before it
stops, disables or reconfigures anything. Addresses are checked with Python's
`ipaddress`.
"""
import ipaddress
import json
import re

GOOGLE = ["8.8.8.8", "8.8.4.4"]
_SCOPE = re.compile(r"^(Global|Link \d+ \([^)]*\)):(.*)$")


def _ip(text):
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _sections(discovery):
    out, current = {}, None
    for line in (discovery or "").splitlines():
        if line.startswith("@@"):
            current = line[2:].strip()
            out.setdefault(current, [])
        elif current:
            out[current].append(line)
    return out


def _resolvectl_server(token):
    token = token.split("#", 1)[0]
    if token.startswith("[") and "]" in token:
        return token[1:token.index("]")]
    if token.count(":") == 1:
        return token.split(":", 1)[0]
    return token


def _scopes(lines):
    scopes = {}
    for line in lines:
        m = _SCOPE.match(line.strip())
        if m:
            scopes[m.group(1)] = m.group(2).split()
    return scopes


def _split_dns(sections):
    """Per-scope DNS servers that differ AND carry domains: resolvectl routing
    that a flat dnsmasq forwarder list would lose."""
    servers = {k: frozenset(_resolvectl_server(t) for t in v)
               for k, v in _scopes(sections.get("resolvectl dns", [])).items() if v}
    domains = {k: [d for d in v if d not in ("~.", ".")]
               for k, v in _scopes(sections.get("resolvectl domain", [])).items()}
    if len(set(servers.values())) < 2:
        return []
    return [f"{scope} {' '.join(sorted(servers[scope]))} for {' '.join(domains[scope])}"
            for scope in servers if domains.get(scope)]


def ztp_resolver_plan(discovery, physical=False, has_override=False, override=None,
                      override_file="inventory/group_vars/all/ztp_overrides.yml"):
    fix = (f"Set ztp_upstream_dns: [<resolver-ip>, ...] in {override_file} and re-run. "
           "Nothing on this server was changed.")
    if has_override:
        if not isinstance(override, (list, tuple)) or not override:
            bad = "it is not a non-empty list"
        else:
            bad = next((f"{i!r} is not an IP address" for i in override
                        if not isinstance(i, str) or _ip(i.strip()) is None), None)
        if bad:
            return {"upstreams": [], "comment": "", "error": (
                "ztp_upstream_dns must be a non-empty list of resolver IP addresses, e.g. "
                f"ztp_upstream_dns: [10.20.30.53]; got {json.dumps(override, default=str)} "
                f"({bad}). {fix}")}
        return {"upstreams": [i.strip() for i in override], "error": "",
                "comment": "# Operator-provided upstream resolvers (ztp_upstream_dns)"}
    if not physical:
        return {"upstreams": list(GOOGLE), "comment": "# Fallback to Google DNS", "error": ""}
    sections = _sections(discovery)
    upstreams, files = [], []
    for name, lines in sections.items():
        if not name.startswith("file "):
            continue
        files.append(name[5:])
        for line in lines:
            parts = line.split()
            if len(parts) < 2 or parts[0] != "nameserver":
                continue
            ip = _ip(parts[1])
            if ip is None:
                return {"upstreams": [], "comment": "", "error": (
                    f"{name[5:]} has nameserver {parts[1]!r}, which is not an IP address. {fix}")}
            if not ip.is_loopback and parts[1] not in upstreams:
                upstreams.append(parts[1])
    split = _split_dns(sections)
    if split:
        return {"upstreams": [], "comment": "", "error": (
            "This server uses split DNS (resolvectl): " + "; ".join(split) + ". The ZTP "
            "server's dnsmasq would forward every query to all of these servers and lose "
            f"that per-domain routing. {fix}")}
    if not upstreams:
        return {"upstreams": [], "comment": "", "error": (
            f"No upstream DNS resolver found on this server ({', '.join(files) or 'no resolv.conf'}) "
            f"and ztp_upstream_dns is not set. {fix}")}
    return {"upstreams": upstreams, "comment": "# Upstream resolvers kept from this server", "error": ""}


class FilterModule:
    def filters(self):
        return {"ztp_resolver_plan": ztp_resolver_plan}
