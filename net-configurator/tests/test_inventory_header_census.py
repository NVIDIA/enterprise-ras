# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-246: the inventory header's switch census must match the inventory body.

`generate_hosts_file` counted CL from `categories['core']`, but `categorize_nodes`
puts CL switches in `categories['cl']`, the list the body writes. Every largescale
inventory with CL rows therefore under-reported its switches: 2-8-9-800 read
"# 68 switches" over a body of 76 (reported by Thomas against nc-v8.0.0).
"""
import re
from pathlib import Path

import pytest

import isolated_tree

TOOL_ROOT = Path(__file__).resolve().parent.parent
SHIPPED_HOSTS = sorted(TOOL_ROOT.glob("output/*/*/inventory/hosts"))


def _groups(text):
    """{group: [lines]} for every `[group]` section of an INI inventory."""
    groups, cur = {}, None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            cur = groups.setdefault(s[1:-1], [])
        elif cur is not None and s and not s.startswith(("#", ";")):
            cur.append(s.split()[0])
    return groups


def _switch_hosts(text):
    """Distinct hosts reachable from `[switches:children]`, through nested `:children`."""
    groups = _groups(text)
    hosts, stack, seen = set(), ["switches"], set()
    while stack:
        g = stack.pop()
        if g in seen:
            continue
        seen.add(g)
        if f"{g}:children" in groups:
            stack.extend(groups[f"{g}:children"])
        hosts.update(groups.get(g, []))
    return hosts


def _header(text):
    return next(l for l in text.splitlines() if re.match(r"# (\d+ switches|no switches)", l))


@pytest.mark.parametrize("hosts", SHIPPED_HOSTS,
                         ids=[str(p.relative_to(TOOL_ROOT / "output").parent.parent)
                              for p in SHIPPED_HOSTS])
def test_shipped_inventory_header_counts_every_switch(hosts):
    text = hosts.read_text()
    header = _header(text)
    m = re.match(r"# (\d+) switches", header)
    claimed = int(m.group(1)) if m else 0
    actual = len(_switch_hosts(text))
    assert claimed == actual, f"{header!r} but the inventory holds {actual} switches"


def test_2_8_9_800_largescale_header_names_its_cl_switches(tmp_path):
    """Thomas's measured census: 8 CL, 4 CS, 32 GL, 16 GS, 16 OOB = 76."""
    arch = "2-8-9-800"
    root = isolated_tree.parser_tree(tmp_path)
    isolated_tree.seed_site(root, arch, "largescale",
                            src=isolated_tree.shipped_workbook(arch, "largescale"))
    p, inv = isolated_tree.run_parser(root, arch, "largescale", "--skip-validate")
    assert p.returncode == 0, p.stdout + p.stderr
    text = (inv / "hosts").read_text()

    assert _header(text) == "# 76 switches: 8 CL, 4 CS, 32 GL, 16 GS, 16 OOB"
    assert len(_groups(text)["cl"]) == 8
    assert len(_switch_hosts(text)) == 76
