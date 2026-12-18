# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A Port Disabled OOB access port is left out of the access `link state up` range.

Test 7 (2-8-9-800, test07a-storage-dual and test07b-storage-single) disables
oob-switch-02 swp48. The OOB template set `swp1-48 link state up` and then
`swp48 link state down`, so validate-config counted the overridden
`swp48 link state up` as missing from a switch that correctly runs swp48 down.
"""
import re
import shlex
import sys
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import excel_parser  # noqa: E402
from excel_parser import access_ports_excluding  # noqa: E402

TPL = ROOT / "roles/oob-switch/templates/oob_nvue_cli.j2"


def _render(**extra):
    env = Environment(loader=FileSystemLoader(str(TPL.parent)), undefined=StrictUndefined,
                      trim_blocks=True, keep_trailing_newline=True)
    env.filters["quote"] = lambda v: shlex.quote(str(v))
    base = {
        "hostname": "oob-switch-02",
        "ansible_date_time": {"iso8601": "2026-01-01T00:00:00Z"},
        "spine_bond_members": ["swp49", "swp51"],
        "access_ports": "swp1-48",
        "svi_ip": "192.168.200.3/24",
        "ntp_servers": ["0.pool.ntp.org"],
        "ldap": {"enabled": False},
        "timezone": "Etc/UTC",
        "default_gateway": "192.168.200.1",
    }
    base.update(extra)
    return env.get_template(TPL.name).render(**base)


@pytest.mark.parametrize("access, down, expected", [
    ("swp1-48", ["swp48"], "swp1-47"),
    ("swp1-48", ["swp1"], "swp2-48"),
    ("swp1-48", ["swp10", "swp20"], "swp1-9,swp11-19,swp21-48"),
    ("swp1-10,swp12", ["swp12"], "swp1-10"),
    ("swp1-48", ["swp49"], "swp1-48"),
    ("swp1-48", ["swp48s0"], "swp1-48"),
    ("swp1-48", [], "swp1-48"),
])
def test_access_ports_excluding(access, down, expected):
    assert access_ports_excluding(access, down) == expected


def test_disabled_access_port_is_not_brought_up_then_down():
    out = _render(access_ports_up="swp1-47", interfaces_down="swp48")
    assert "nv set interface swp1-47 link state up" in out
    assert "nv set interface swp1-48 link state up" not in out
    assert "nv set interface swp48 link state down" in out
    # bridge membership and speed still cover the whole access range
    assert "nv set interface swp1-48 bridge domain br_default access 200" in out
    assert "nv set interface swp1-48 link speed 1G" in out


def test_no_disabled_port_renders_exactly_as_before():
    assert "nv set interface swp1-48 link state up" in _render()


def test_parser_sets_access_ports_up_only_when_it_differs():
    hv = {"access_ports": "swp1-48"}
    excel_parser._apply_oob_access_up(hv, ["swp48"])
    assert hv["access_ports_up"] == "swp1-47"
    hv = {"access_ports": "swp1-48"}
    excel_parser._apply_oob_access_up(hv, ["swp49"])
    assert "access_ports_up" not in hv
    hv = {"access_ports": "swp1-2"}
    excel_parser._apply_oob_access_up(hv, ["swp1", "swp2"])
    assert hv["access_ports_up"] == ""


def _up_ports(out):
    """Every swpN that some `nv set interface <list> link state up` brings up."""
    ports = set()
    for line in out.splitlines():
        m = re.fullmatch(r"nv set interface (\S+) link state up", line)
        if not m:
            continue
        for tok in m.group(1).split(","):
            r = re.fullmatch(r"swp(\d+)(?:-(\d+))?", tok)
            if r:
                lo = int(r.group(1))
                ports.update(f"swp{n}" for n in range(lo, int(r.group(2) or lo) + 1))
    return ports


@pytest.mark.parametrize("access, down", [
    ("swp1-48", ["swp48"]),
    ("swp1-48", ["swp1", "swp30", "swp48"]),
    ("swp1-2", ["swp1", "swp2"]),
])
def test_no_disabled_port_is_ever_brought_up(access, down):
    hv = {"access_ports": access}
    excel_parser._apply_oob_access_up(hv, down)
    extra = {"access_ports": access, "interfaces_down": ",".join(down)}
    if "access_ports_up" in hv:
        extra["access_ports_up"] = hv["access_ports_up"]
    out = _render(**extra)
    # The final state must match the switch: no disabled port appears in any up
    # line (an up line overridden by the later down is what failed the canary).
    assert not (_up_ports(out) & set(down)), _up_ports(out) & set(down)
    assert f"nv set interface {','.join(down)} link state down" in out


def test_every_access_port_disabled_emits_no_access_up_line():
    out = _render(access_ports="swp1-2", access_ports_up="", interfaces_down="swp1,swp2")
    assert "swp1-2 link state up" not in out
    assert not (_up_ports(out) & {"swp1", "swp2"})
    assert "nv set interface swp1,swp2 link state down" in out
    assert "nv set interface swp1-2 bridge domain br_default access 200" in out
