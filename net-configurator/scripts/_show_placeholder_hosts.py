#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Print each host_vars file `switch-ztp-deploy` would SSH to unconfigured.

A host in the `oob_server`, `jump` or `dhcp` group is unconfigured when its
`host_vars/<host>.yml` is missing, has no `ansible_host`, or still has the
generated `CHANGE_ME`. A missing `hosts` file prints the `hosts` path. Prints
nothing when every host is set. Used by the Makefile's physical-site preflight
(ADR-0174); on Air, `air-connect.py` fills these in instead.

Usage:
    python3 scripts/_show_placeholder_hosts.py output/2-4-3-200/default/inventory
"""
import sys
from pathlib import Path

import yaml

GROUPS = ("oob_server", "jump", "dhcp")


def _group_hosts(hosts_text):
    groups, current = {}, None
    for line in hosts_text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            groups.setdefault(current, [])
        elif line and current and not line.startswith(("#", ";")) and ":" not in current:
            groups[current].append(line.split()[0])
    return groups


def placeholder_hosts(inventory_dir):
    inv = Path(inventory_dir)
    hosts = inv / "hosts"
    if not hosts.is_file():
        return [str(hosts)]
    groups = _group_hosts(hosts.read_text())
    seen, out = set(), []
    for group in GROUPS:
        for host in groups.get(group, []):
            if host in seen:
                continue
            seen.add(host)
            hv = inv / "host_vars" / f"{host}.yml"
            data = yaml.safe_load(hv.read_text()) if hv.is_file() else None
            value = str((data or {}).get("ansible_host") or "").strip()
            if not value or value == "CHANGE_ME":
                out.append(str(hv))
    return out


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    for path in placeholder_hosts(sys.argv[1]):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
