#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A host GPU NIC's plane comes from its leaf's Function, not its hostname (ERA-214).

In aggregate dual-plane mode (``gpu_vlan_mode=single`` plus ``gpu_plane<N>``
rows) each GPU NIC takes its address from the plane of the switch it is
cabled to. That plane was read from a ``-planeN-`` token in the switch
hostname, so renaming the GPU leaves gave every host zero GPU addresses,
silently (ADR-0057, ADR-0104). A GPU connection whose plane cannot be
resolved is now an error naming the host, the NIC and the switch.
"""
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
from excel_parser import _parse_intake_nodes, build_devices  # noqa: E402
import isolated_tree  # noqa: E402

GENERATOR = NC.parent / "data-models" / "generate_arch_excel.py"
FABRIC_ROLES = ("core", "csl", "cl", "gsl", "gl", "gs")

# Every gpu_vlan_mode the generator accepts, on a dual-plane and a
# single-plane GPU arch (`per_rail` is refused on dual-plane archs).
MODES = [
    ("2-8-9-800", "single"),
    ("2-8-9-800", "per_rail_per_plane"),
    ("2-8-9-400", "single"),
    ("2-8-9-400", "per_rail"),
    ("2-8-9-400", "per_rail_per_plane"),
]


def _rename_fabric(src, dst):
    """Give every fabric switch a role-free name, in every sheet; Function cells are untouched."""
    wb = openpyxl.load_workbook(src)
    renames = {n["name"]: f"fabric-{i:03d}x"
               for i, n in enumerate(_parse_intake_nodes(wb))
               if (n.get("category") or "").split("-")[0] in FABRIC_ROLES}
    for ws in wb:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value in renames:
                    cell.value = renames[cell.value]
    wb.save(dst)
    return renames


def _gpu_config(inventory):
    """Every host's GPU interfaces and addresses, from the generated inventory."""
    devices = yaml.safe_load(
        (inventory / "group_vars" / "all" / "main.yml").read_text())["devices"]
    return {name: {k: v for k, v in dev.items() if k.startswith(("gpu_", "bond_ip"))}
            for name, dev in devices.items() if dev.get("role") == "compute"}


@pytest.mark.internal_only("data-models/generate_arch_excel.py", "data-models/models")
@pytest.mark.parametrize("arch,mode", MODES, ids=[f"{a}-{m}" for a, m in MODES])
def test_renaming_the_fabric_keeps_every_gpu_address(tmp_path, arch, mode):
    root = isolated_tree.parser_tree(tmp_path, with_data_models=True)
    control = tmp_path / "control.xlsx"
    subprocess.run(
        [sys.executable, str(GENERATOR), "--arch", arch, "--su", "2",
         "--gpu-vlan-mode", mode, "--output", str(control), "--no-context"],
        check=True, capture_output=True, text=True)
    renamed = tmp_path / "renamed.xlsx"
    assert _rename_fabric(control, renamed)

    config = {}
    for site, wb in (("control", control), ("renamed", renamed)):
        check = subprocess.run(
            [sys.executable, str(root / "scripts" / "validate_excel.py"), str(wb)],
            capture_output=True, text=True)
        assert check.returncode == 0, f"{site} workbook fails validation:\n{check.stdout}"
        isolated_tree.seed_site(root, arch, site, wb)
        run, inventory = isolated_tree.run_parser(root, arch, site)
        assert run.returncode == 0, run.stderr
        config[site] = _gpu_config(inventory)

    assert config["control"], "no compute hosts in the control inventory"
    assert all(dev.get("gpu_interfaces") or dev.get("gpu_ips")
               for dev in config["control"].values()), "control has a host with no GPU address"
    assert config["renamed"] == config["control"]


# ------------------------------------------------- build_devices() directly

AGGREGATE_VLANS = [
    {"id": 300, "name": "INBAND", "subnet": "172.16.178.0/24"},
    {"id": 900, "name": "gpu_plane1", "subnet": "192.168.0.0/20",
     "gateway": "192.168.0.1"},
    {"id": 920, "name": "gpu_plane2", "subnet": "192.168.16.0/20",
     "gateway": "192.168.16.1"},
]
HOST = {"name": "su-01-node-01", "role": "su-01-node-01",
        "mgmt_ip": "192.168.200.11", "status": "Active"}


def _leaf(name, function):
    return {"name": name, "role": function, "category": function,
            "mgmt_ip": "", "status": "Active"}


def _cable(nic, leaf):
    """A Wire Map row as _build_wiremap_row_list() hands it over: Switch Function in `switch_role`."""
    return {"display_in_air": "Yes", "system_role": "gpu",
            "system_name": HOST["name"], "nic_port": nic, "net_profile": "GPU Network",
            "switch_role": leaf["role"], "switch_name": leaf["name"], "switch_port": "swp1s0"}


def _gpu_interfaces(leaves, cabling, vlans=AGGREGATE_VLANS):
    by_name = {leaf["name"]: leaf for leaf in leaves}
    devices = build_devices([HOST, *leaves], vlans,
                            wiremap_rows=[_cable(n, by_name[s]) for n, s in cabling],
                            gpu_vlan_mode="single")
    return devices[HOST["name"]].get("gpu_interfaces")


def test_plane_comes_from_the_leaf_function():
    named = _gpu_interfaces(
        [_leaf("gsl-plane1-01", "gsl-plane1"), _leaf("gsl-plane2-01", "gsl-plane2")],
        [("eth3", "gsl-plane1-01"), ("eth4", "gsl-plane2-01")])
    role_free = _gpu_interfaces(
        [_leaf("leaf-a", "gsl-plane1"), _leaf("leaf-b", "gl-plane2")],
        [("eth3", "leaf-a"), ("eth4", "leaf-b")])
    assert [i["plane"] for i in named] == ["plane1", "plane2"]
    assert role_free == named


def test_function_overrides_a_misleading_hostname():
    ifaces = _gpu_interfaces([_leaf("gsl-plane2-01", "gsl-plane1")],
                             [("eth3", "gsl-plane2-01")])
    assert [(i["plane"], i["ip"]) for i in ifaces] == [("plane1", "192.168.0.50/20")]


def test_gpu_nic_on_a_switch_with_no_plane_is_an_error():
    with pytest.raises(ValueError, match=r"su-01-node-01.*eth4.*leaf-b"):
        _gpu_interfaces([_leaf("leaf-a", "gsl-plane1"), _leaf("leaf-b", "gsl")],
                        [("eth3", "leaf-a"), ("eth4", "leaf-b")])


def test_gpu_nic_on_a_plane_with_no_subnet_is_an_error():
    with pytest.raises(ValueError, match=r"su-01-node-01.*eth3.*plane2"):
        _gpu_interfaces([_leaf("leaf-b", "gsl-plane2")], [("eth3", "leaf-b")],
                        vlans=AGGREGATE_VLANS[:2])
