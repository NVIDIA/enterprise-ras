# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Physical reservations must match the host NIC. Air must match its topology."""
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

NC = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(NC / "scripts"), str(NC / "tests")]
import excel_parser as parser  # noqa: E402
import workbook_access  # noqa: E402
from emit_complete_workbook import emit  # noqa: E402
from test_physical_ztp_dhcp import ARCH, _render, _set_ztp_mac  # noqa: E402
from topology_generator import TopologyGenerator  # noqa: E402
from validate_excel import validate_excel  # noqa: E402

MAC = "02:AB:00:00:00:01"
SWITCH_MAC = "02:ab:00:00:00:02"


def _site(tmp_path, *, air=False, first=MAC, second=None, disable=False):
    path = tmp_path / f"{ARCH}.xlsx"
    wb = openpyxl.load_workbook(NC / "input" / ARCH / "default" / path.name)
    workbook_access.set_setting(wb, "deploy_in_air", "Yes" if air else "No")
    switch = next(n["name"] for n in workbook_access.node_rows(wb) if n["is_switch"] and n.get("mgmt_ip"))
    _set_ztp_mac(wb, switch, SWITCH_MAC)
    ws, cols, start = workbook_access.sheet_table(wb, "Host Data")
    for row in range(start, ws.max_row + 1):
        name = ws.cell(row, cols["system name"]).value
        if name == "su-01-node-01":
            ws.cell(row, cols["mac address"]).value = f" {first} " if first else None
        if name == "su-01-node-02":
            ws.cell(row, cols["mac address"]).value = second
        if disable and ws.cell(row, cols["ip"]).value:
            ws.cell(row, cols["enabled"]).value = "No"
    wb.save(path)
    return path


def _generate(path):
    inv = path.parent / "inventory"
    parser.process_excel_template(path, inv)
    return inv, yaml.safe_load((inv / "group_vars/all/main.yml").read_text())


@pytest.mark.parametrize("air", [False, True])
def test_host_reservations_match_management_interfaces(tmp_path, air):
    path = _site(tmp_path, air=air)
    assert not validate_excel(path).errors
    inv, main = _generate(path)
    conf, _ = _render(tmp_path, NC, inv)
    for name, ip in [("su-01-node-01", "192.168.200.15"), ("su-01-node-02", "192.168.200.16")]:
        device = main["devices"][name]
        assert device["eth0_ip"] == ip and device["bond_ip"]
        if air or name == "su-01-node-01":
            expected = parser.generate_mac(name, "eth0") if air else MAC.lower()
            assert device["mac"] == expected
            assert f"dhcp-host={expected},{name},{ip},12h" in conf.splitlines()
        else:
            assert "mac" not in device
            assert f",{name}," not in conf
    assert (SWITCH_MAC in conf) == (not air)


def test_blank_physical_macs_keep_inventory_without_reservations(tmp_path):
    _, main = _generate(_site(tmp_path, first=None))
    assert main["host_dhcp"] is False
    assert main["devices"]["su-01-node-01"]["eth0_ip"] == "192.168.200.15"
    assert all("mac" not in device for device in main["devices"].values())


def test_non_reserving_nodes_do_not_claim_host_mac():
    host = dict(name="worker", role="compute", mgmt_ip="192.0.2.10", mac_address=MAC)
    nodes = [host, dict(host, name="offline", status="Disabled"),
             dict(host, name="edge-01", role="edge"), dict(host, name="no-ip", mgmt_ip="")]
    devices = parser.build_devices(nodes, [], deploy_in_air=False)
    assert devices["worker"]["mac"] == MAC.lower()
    assert "mac" not in devices["no-ip"]


def test_no_physical_hosts_means_no_seed_reservations(tmp_path):
    _, main = _generate(_site(tmp_path, disable=True, second=MAC))
    assert main["devices"] == {}
    assert main["host_dhcp"] is False


@pytest.mark.parametrize("bad", [MAC.lower(), SWITCH_MAC.upper(), "00:00:00:00:00:00", "01:ab:00:00:00:03"])
def test_invalid_physical_host_mac_rejected_before_writing(tmp_path, bad):
    path = _site(tmp_path, second=bad)
    result = validate_excel(path)
    assert any("MAC" in error and "su-01-node-02" in error for error in result.errors)
    with pytest.raises(ValueError, match="MAC"):
        _generate(path)
    assert not (tmp_path / "inventory").exists()


def test_air_ignores_duplicate_hardware_macs(tmp_path):
    path = _site(tmp_path, air=True, second=MAC)
    assert not validate_excel(path).errors
    _, main = _generate(path)
    for name in ("su-01-node-01", "su-01-node-02"):
        assert main["devices"][name]["mac"] == parser.generate_mac(name, "eth0")


# Management, bond0 member eth1, bond0 member eth2. Only the control has eth0 first.
HOST_MACS = {
    "su-01-node-01": ("02:00:00:00:00:11", None, None),
    "su-01-node-02": (None, "02:00:00:00:00:22", None),
    "su-01-node-03": ("02:00:00:00:00:33", "02:00:00:00:00:44", "02:00:00:00:00:45"),
    "su-01-node-04": ("02:00:00:00:00:55", "02:00:00:00:00:66", None),
}


@pytest.fixture(scope="module", params=[False, True], ids=["physical", "air"])
def mac_roundtrip(request, tmp_path_factory):
    air = request.param
    root = tmp_path_factory.mktemp("mac-roundtrip")
    source = root / "before" / f"{ARCH}.xlsx"
    completed = root / "after" / source.name
    source.parent.mkdir()
    completed.parent.mkdir()

    # Start with the reference site's resolved interfaces and addresses.
    seed = _site(root, air=air, first=None)
    inv, _ = _generate(seed)
    TopologyGenerator(seed, ARCH).write(root / "topology" / f"{ARCH}-topology.json")
    wb = openpyxl.load_workbook(emit(seed, inv))
    ws, cols, start = workbook_access.sheet_table(wb, "Host Data")
    for name, macs in HOST_MACS.items():
        rows = {ws.cell(r, cols["nicosname"]).value: r for r in range(start, ws.max_row + 1)
                if ws.cell(r, cols["system name"]).value == name}
        for nic, mac in zip(("eth0", "eth1", "eth2"), macs):
            ws.cell(rows[nic], cols["mac address"]).value = mac
        if name == "su-01-node-03":
            ws.cell(rows["eth0"], cols["logical interface"]).value = None
            ws.cell(rows["eth2"], cols["ip"]).value = None  # still has its own MAC
            # Only the physical port identifies this member in the topology.
            ws.cell(rows["eth2"], cols["nicosname"]).value = "enp65s0f0"
        if name != "su-01-node-04":
            for mgmt, member in zip(ws[rows["eth0"]], ws[rows["eth1"]]):
                mgmt.value, member.value = member.value, mgmt.value
            if name == "su-01-node-01":
                # The leading bond0 member is disabled. eth0 stays enabled.
                ws.cell(rows["eth0"], cols["enabled"]).value = "No"
    wb.save(source)

    reservations = []
    for path in (source, completed):
        assert not validate_excel(path).errors
        inv, _ = _generate(path)
        conf, _ = _render(path.parent, NC, inv)
        reservations.append([line for line in conf.splitlines() if line.startswith("dhcp-host=")])
        if path == source:
            TopologyGenerator(source, ARCH).write(source.parent / "topology" / f"{ARCH}-topology.json")
            emit(source, inv, completed)
    return air, reservations, openpyxl.load_workbook(completed)


@pytest.mark.parametrize("name, ip", [
    ("su-01-node-01", "192.168.200.15"),
    ("su-01-node-02", "192.168.200.16"),
    ("su-01-node-03", "192.168.200.17"),
    ("su-01-node-04", "192.168.200.18"),
])
def test_complete_workbook_preserves_host_reservations(mac_roundtrip, name, ip):
    air, reservations, _ = mac_roundtrip
    mac = parser.generate_mac(name, "eth0") if air else HOST_MACS[name][0]
    expected = [f"dhcp-host={mac},{name},{ip},12h"] if mac else []
    for lines in reservations:
        assert [line for line in lines if f",{name}," in line] == expected


def test_complete_workbook_preserves_interface_macs(mac_roundtrip):
    _, (before, after), wb = mac_roundtrip
    ws, cols, start = workbook_access.sheet_table(wb, "Host Data")
    for name, macs in HOST_MACS.items():
        actual = {ws.cell(r, cols["nicosname"]).value: ws.cell(r, cols["mac address"]).value
                  for r in range(start, ws.max_row + 1) if ws.cell(r, cols["system name"]).value == name}
        assert actual == dict(zip(("eth0", "eth1", "eth2", "eth3", "eth4"), (*macs, None, None)))
    assert before == after


def test_complete_workbook_takes_host_columns_from_management_row(mac_roundtrip):
    _, _, wb = mac_roundtrip
    ws, cols, start = workbook_access.sheet_table(wb, "Host Data")
    enabled = {ws.cell(r, cols["nicosname"]).value: ws.cell(r, cols["enabled"]).value
               for r in range(start, ws.max_row + 1)
               if ws.cell(r, cols["system name"]).value == "su-01-node-01"}
    assert enabled and set(enabled.values()) == {"Yes"}
