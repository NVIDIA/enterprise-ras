# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-216: aggregate GPU plane SVI/VRR addresses come from Network Data.

In aggregate mode (`gpu_vlan_mode=single`) each physical GPU plane is one
`gpu_plane{N}` row. Hosts and the plane group_vars already took that row's
subnet and gateway, but every GPU leaf's host_vars set `vlan900_ip` and
`vlan900_vrr` from fixed 192.168.0.0/20 / 192.168.16.0/20 addresses. Host
vars outrank group vars, so a workbook with custom plane subnets gave hosts
one gateway and the leaves' anycast VRR another.
"""
import ipaddress
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from excel_parser import generate_host_vars  # noqa: E402

BASE_VLANS = [
    {"id": 200, "name": "oob", "subnet": "192.168.200.0/24", "vni": 4200, "vrf": "OOB"},
    {"id": 300, "name": "INBAND", "subnet": "172.16.178.0/24", "vni": 4300, "vrf": "INBAND"},
]


def _aggregate(origin, plane_rows):
    """`gpu_plane{N}` rows at `origin` from (subnet, gateway) per physical plane."""
    return [
        {"id": 900 + 20 * i, "name": f"gpu_plane{origin + i}", "subnet": subnet,
         "gateway": gateway, "vni": 4900 + 20 * i, "vrf": "GPU"}
        for i, (subnet, gateway) in enumerate(plane_rows)
    ]


def _switch(name, category, index):
    return {"name": name, "role": name, "category": category, "index": index,
            "mgmt_ip": "", "status": "Active"}


def _leaves(prefix, per_plane):
    return [_switch(f"{prefix}-plane{p}-{i:02d}", f"{prefix}-plane{p}", i)
            for p in (1, 2) for i in range(1, per_plane + 1)]


def _host_vars(tmp_path, nodes, vlans, gpu_vlan_mode="single"):
    settings = {"gpu_vlan_mode": gpu_vlan_mode, "architecture": "2-8-9-800"}
    generate_host_vars(nodes, vlans, tmp_path, "2-8-9-800", settings)
    return {p.stem: yaml.safe_load(p.read_text()) or {}
            for p in (tmp_path / "host_vars").glob("*.yml")}


CUSTOM = [("192.168.32.0/20", "192.168.32.1"), ("192.168.48.0/20", "192.168.48.1")]


@pytest.mark.parametrize("origin", [0, 1])
@pytest.mark.parametrize("prefix", ["gsl", "gl"])
def test_custom_plane_subnets_reach_every_gpu_leaf(tmp_path, origin, prefix):
    """The F4 reproduction: both planes, both index origins, both leaf roles."""
    hosts = _host_vars(tmp_path, _leaves(prefix, 2), BASE_VLANS + _aggregate(origin, CUSTOM))
    got = {h: (hosts[h]["vlan900_ip"], hosts[h]["vlan900_vrr"])
           for h in sorted(hosts) if "-plane" in h}
    assert got == {
        f"{prefix}-plane1-01": ("192.168.32.2/20", "192.168.32.1/20"),
        f"{prefix}-plane1-02": ("192.168.32.3/20", "192.168.32.1/20"),
        f"{prefix}-plane2-01": ("192.168.48.2/20", "192.168.48.1/20"),
        f"{prefix}-plane2-02": ("192.168.48.3/20", "192.168.48.1/20"),
    }


def test_non_default_prefix_and_gateway_are_honoured(tmp_path):
    """A /21 with a non-.1 gateway: the VRR is the declared gateway, the SVIs
    are distinct in-subnet addresses that never take the gateway's address."""
    rows = [("10.40.0.0/21", "10.40.0.2"), ("10.40.8.0/21", "10.40.8.254")]
    hosts = _host_vars(tmp_path, _leaves("gsl", 2), BASE_VLANS + _aggregate(0, rows))
    assert hosts["gsl-plane1-01"]["vlan900_vrr"] == "10.40.0.2/21"
    assert hosts["gsl-plane1-01"]["vlan900_ip"] == "10.40.0.1/21"
    assert hosts["gsl-plane1-02"]["vlan900_ip"] == "10.40.0.3/21"
    assert hosts["gsl-plane2-01"]["vlan900_vrr"] == "10.40.8.254/21"
    assert hosts["gsl-plane2-01"]["vlan900_ip"] == "10.40.8.1/21"
    assert hosts["gsl-plane2-02"]["vlan900_ip"] == "10.40.8.2/21"
    for (subnet, _gw), plane in zip(rows, (1, 2)):
        net = ipaddress.ip_network(subnet)
        for i in (1, 2):
            ip = ipaddress.ip_interface(hosts[f"gsl-plane{plane}-0{i}"]["vlan900_ip"])
            assert ip.network == net


def test_missing_gateway_falls_back_to_the_first_host(tmp_path):
    rows = [("192.168.64.0/20", None), ("192.168.80.0/20", "")]
    hosts = _host_vars(tmp_path, _leaves("gsl", 1), BASE_VLANS + _aggregate(0, rows))
    assert hosts["gsl-plane1-01"]["vlan900_vrr"] == "192.168.64.1/20"
    assert hosts["gsl-plane1-01"]["vlan900_ip"] == "192.168.64.2/20"
    assert hosts["gsl-plane2-01"]["vlan900_vrr"] == "192.168.80.1/20"
    assert hosts["gsl-plane2-01"]["vlan900_ip"] == "192.168.80.2/20"


def test_default_aggregate_subnets_keep_their_addresses(tmp_path):
    """The shipped aggregate allocation renders exactly as before."""
    rows = [("192.168.0.0/20", "192.168.0.1"), ("192.168.16.0/20", "192.168.16.1")]
    hosts = _host_vars(tmp_path, _leaves("gl", 9), BASE_VLANS + _aggregate(0, rows))
    for plane, third in ((1, 0), (2, 16)):
        for i in range(1, 10):
            hv = hosts[f"gl-plane{plane}-{i:02d}"]
            assert hv["vlan900_ip"] == f"192.168.{third}.{1 + i}/20"
            assert hv["vlan900_vrr"] == f"192.168.{third}.1/20"


@pytest.mark.parametrize("mode", ["per_rail_per_plane", "per_rail"])
def test_per_rail_modes_keep_the_legacy_fallback_values(tmp_path, mode):
    """Per-rail sheets have no `gpu_plane{N}` row; their SVIs come from the
    rail rows, and the unused legacy keys stay as shipped."""
    rails = [{"id": 900 + r + 20 * p, "name": f"gpu_rail{r}_plane{p}",
              "subnet": f"10.9.{r + 20 * p}.0/24", "gateway": f"10.9.{r + 20 * p}.1",
              "vni": 4900 + r + 20 * p, "vrf": "GPU"}
             for p in (0, 1) for r in (0, 1)]
    if mode == "per_rail":
        rails = [dict(v, name=f"gpu_rail{i}") for i, v in enumerate(rails[:2])]
    hosts = _host_vars(tmp_path, _leaves("gsl", 2), BASE_VLANS + rails, mode)
    assert hosts["gsl-plane1-02"]["vlan900_ip"] == "192.168.0.3/20"
    assert hosts["gsl-plane1-02"]["vlan900_vrr"] == "192.168.0.1/20"
    assert hosts["gsl-plane2-01"]["vlan900_ip"] == "192.168.16.2/20"
    assert hosts["gsl-plane2-01"]["vlan900_vrr"] == "192.168.16.1/20"
