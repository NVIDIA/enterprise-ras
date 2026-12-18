# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-256: `validate-excel` rejects workbooks the generators render wrongly.

F03: the per-rail-per-plane GPU routing table is `VLAN + (physical plane - 1)
* 100`. Custom VLAN numbers can put two GPU NICs of one host in the same table
with different default gateways (rail 0 plane 0 on VLAN 1020 meets rail 0
plane 1 on VLAN 920 in table 1020), or land a NIC on a kernel table.

F04: `oob_nvue_cli.j2` binds the bridge, VNI and SVI to literal VLAN 200 while
the access ports follow `oob_access_vlan`, and the Air host renderer uses one
OOB prefix and gateway for every host. More than one OOB VLAN or subnet, or an
OOB VLAN other than 200, renders inconsistently, in L2 and L3, in Air and on
physical sites.
"""
import contextlib
import io
import re
import sys
from pathlib import Path

import openpyxl
import pytest

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
sys.path.insert(0, str(NC / "tests"))
import workbook_access  # noqa: E402
import excel_parser  # noqa: E402
import validate_excel  # noqa: E402

ARCH = "2-8-9-800"
MULTI_OOB = "multi-VLAN OOB is not supported in this release"


def _workbook():
    return openpyxl.load_workbook(NC / "input" / ARCH / "default" / f"{ARCH}.xlsx")


def _errors(tmp_path, wb):
    xlsx = tmp_path / f"{ARCH}.xlsx"
    wb.save(xlsx)
    with contextlib.redirect_stdout(io.StringIO()):
        result = validate_excel.validate_excel(str(xlsx))
    return [str(e) for e in result.errors]


# ----------------------------------------------------------------------- F03

def test_review_reproduction_is_rejected_naming_vlans_and_table(tmp_path):
    """Network Data C5 and C42 (rail 0 plane 0) moved from 900 to 1020."""
    wb = _workbook()
    wb["Network Data"]["C5"].value = 1020
    wb["Network Data"]["C42"].value = "1020"
    errors = [e for e in _errors(tmp_path, wb) if "routing table" in e]
    assert errors, "two GPU NICs share table 1020 but validation passed"
    msg = errors[0]
    assert "table 1020" in msg
    assert "VLAN 1020" in msg and "VLAN 920" in msg
    assert "eth3" in msg and "eth4" in msg


def _gnic(iface, ip, gateway, table):
    return {"iface": iface, "ip": ip, "gateway": gateway, "table": table}


VLANS = [
    {"id": 300, "name": "CPU/In-Band", "vrf": "INBAND", "subnet": "172.16.178.0/24"},
    {"id": 1020, "name": "gpu_rail0_plane0", "vrf": "GPU", "subnet": "192.168.0.0/24"},
    {"id": 920, "name": "gpu_rail0_plane1", "vrf": "GPU", "subnet": "192.168.20.0/24"},
    {"id": 254, "name": "gpu_rail1_plane0", "vrf": "GPU", "subnet": "192.168.1.0/24"},
]


def test_shared_table_is_reported_once_per_host():
    devices = {"gpu-01": {"gpu_interfaces": [
        _gnic("eth3", "192.168.0.50/24", "192.168.0.1", 1020),
        _gnic("eth4", "192.168.20.50/24", "192.168.20.1", 1020)]}}
    problems = excel_parser.gpu_routing_table_problems(devices, VLANS)
    assert len(problems) == 1
    assert "gpu-01" in problems[0] and "table 1020" in problems[0]


@pytest.mark.parametrize("table", [0, 253, 254, 255])
def test_reserved_kernel_tables_are_rejected(table):
    devices = {"gpu-01": {"gpu_interfaces": [
        _gnic("eth3", "192.168.1.50/24", "192.168.1.1", table)]}}
    problems = excel_parser.gpu_routing_table_problems(devices, VLANS)
    assert len(problems) == 1 and f"table {table}" in problems[0]


def test_bond0_table_is_taken_on_the_same_host():
    """bond0 routes through table `cpu_vlan` (interfaces.j2, air-deploy.py)."""
    devices = {"gpu-01": {"bond_ip": "172.16.178.201/24", "gpu_interfaces": [
        _gnic("eth3", "192.168.1.50/24", "192.168.1.1", 300)]}}
    problems = excel_parser.gpu_routing_table_problems(devices, VLANS, cpu_vlan=300)
    assert len(problems) == 1 and "table 300" in problems[0]


def test_distinct_tables_on_one_host_pass_and_hosts_are_independent():
    devices = {f"gpu-0{i}": {"gpu_interfaces": [
        _gnic("eth3", f"192.168.0.{50 + i}/24", "192.168.0.1", 1020),
        _gnic("eth4", f"192.168.20.{50 + i}/24", "192.168.20.1", 1120)]} for i in (1, 2)}
    assert excel_parser.gpu_routing_table_problems(devices, VLANS) == []


def test_validator_uses_the_generator_table_formula():
    """The plane offset the check sees is the one build_devices emits."""
    assert excel_parser.gpu_pbr_table(920, 2) == 1020
    assert excel_parser.gpu_pbr_table(900, 1) == 900
    assert excel_parser.gpu_pbr_table(900, 2, nic_index=3) == 1003


def test_single_plane_gpu_vlan_on_a_kernel_table_is_rejected(tmp_path):
    """interfaces.j2 renders single-plane NIC policy into table `gpu_vlan`."""
    wb = openpyxl.load_workbook(NC / "input" / "2-4-1-NA" / "default" / "2-4-1-NA.xlsx")
    assert not [e for e in _errors(tmp_path, wb) if "routing table" in e]
    problems = excel_parser.gpu_routing_table_problems({}, VLANS, single_plane_vlan=254)
    assert len(problems) == 1 and "table 254" in problems[0]


# ----------------------------------------------------------------------- F04

def _set_physical(wb):
    """Physical DHCP reservations need a unique MAC on every Switch/Host Data row."""
    i = 0
    for sheet in ("Switch Data", "Host Data"):
        ws, cols, first = workbook_access.sheet_table(wb, sheet)
        mac_col = next((c for k, c in cols.items() if "mac" in k), None)
        for row in range(first, ws.max_row + 1):
            if mac_col and ws.cell(row, 1).value:
                i += 1
                ws.cell(row, mac_col).value = f"48:b0:2d:aa:{i // 256:02x}:{i % 256:02x}"


def _second_oob_subnet(wb, vlan=201, subnet="192.168.201.0/24", gateway="192.168.201.1"):
    workbook_access.add_vlan(wb, vlan=vlan, **{
        "fabric name": "OOB2", "use": "Out-of-Band Management 2", "vni(d)": 4000 + vlan,
        "vrf": "OOB", "ip subnet": subnet, "gateway addr": gateway, "dhcp relay client": "OOB"})
    assert workbook_access.set_node_oob_vlan(wb, "oob-switch-02", vlan)


def _site(air, mode, split):
    wb = _workbook()
    workbook_access.set_setting(wb, "deploy_in_air", "Yes" if air else "No")
    workbook_access.set_setting(wb, "oob_uplink_mode", mode)
    if not air:
        _set_physical(wb)
    if split:
        _second_oob_subnet(wb)
    return wb


COMBOS = [(air, mode) for air in (True, False) for mode in ("L2", "L3")]
IDS = [f"{'air' if a else 'physical'}-{m}" for a, m in COMBOS]


@pytest.mark.parametrize("air,mode", COMBOS, ids=IDS)
def test_two_oob_subnets_are_rejected_in_every_mode(tmp_path, air, mode):
    errors = _errors(tmp_path, _site(air, mode, split=True))
    hits = [e for e in errors if MULTI_OOB in e]
    assert hits, f"two OOB subnets accepted ({errors})"
    assert "201" in hits[0] and "200" in hits[0]


@pytest.mark.parametrize("air,mode", COMBOS, ids=IDS)
def test_single_oob_subnet_control_passes_in_every_mode(tmp_path, air, mode):
    assert _errors(tmp_path, _site(air, mode, split=False)) == []


def test_second_oob_vlan_on_the_same_subnet_is_rejected(tmp_path):
    """One subnet, two VLAN ids: oob-switch-02's access ports would leave VLAN 200."""
    wb = _site(True, "L3", split=False)
    _second_oob_subnet(wb, subnet="192.168.200.0/24", gateway="192.168.200.1")
    assert any(MULTI_OOB in e for e in _errors(tmp_path, wb))


def test_sole_oob_vlan_other_than_200_is_rejected(tmp_path):
    """Access ports render in 250 while the bridge, VNI and SVI stay on 200."""
    wb = _workbook()
    wb["Network Data"]["C2"].value = 250
    wb["Network Data"]["C35"].value = "250"
    for name in ("oob-switch-01", "oob-switch-02", "oob-switch-03", "oob-switch-04"):
        workbook_access.set_node_oob_vlan(wb, name, 250)
    hits = [e for e in _errors(tmp_path, wb) if MULTI_OOB in e]
    assert hits and "250" in hits[0]


def test_access_vlan_helper_is_the_generator_rule():
    vlans = [{"id": 200, "name": "OOB", "vrf": "OOB"}, {"id": 201, "name": "OOB2", "vrf": "OOB"}]
    assert excel_parser.oob_access_vlan({"oob_vlan": "201"}, vlans) == 201
    assert excel_parser.oob_access_vlan({"oob_vlan": ""}, vlans) == 200
    assert excel_parser.oob_access_vlan({"oob_vlan": ""}, []) == 200


def test_template_vlan_constant_matches_the_oob_switch_template():
    """The check compares against the VLAN the template hard-codes; keep them equal."""
    tpl = (NC / "roles" / "oob-switch" / "templates" / "oob_nvue_cli.j2").read_text()
    vid = excel_parser.OOB_TEMPLATE_VLAN
    assert f"nv set bridge domain br_default vlan {vid}" in tpl
    assert f"nv set interface vlan{vid} vlan {vid}" in tpl
    assert f"oob_access_vlan | default({vid})" in tpl
    assert set(re.findall(r"vlan(?: |)(\d+)\b", tpl)) == {str(vid)}


def test_physical_l3_25_single_subnet_validates(tmp_path):
    """A /25 single-OOB-VLAN physical site still validates (split ranges: below)."""
    wb = _site(False, "L3", split=False)
    workbook_access.set_vlan_subnet(wb, "OOB", "192.168.200.0/25")
    for sheet, ip in (("Host Data", "ip"), ("Switch Data", "mgmt ip")):
        ws, cols, first = workbook_access.sheet_table(wb, sheet)
        for row in range(first, ws.max_row + 1):
            if str(ws.cell(row, cols[ip]).value).startswith("192.168.200."):
                ws.cell(row, cols["prefix"]).value = 25
    errors = _errors(tmp_path, wb)
    assert not [e for e in errors if MULTI_OOB in e or "routing table" in e], errors


@pytest.mark.parametrize("oob_mode", ["L3", "L2"])
def test_physical_25_split_ranges_pass_the_new_check(oob_mode):
    """The /25 fragmented physical plan (test_physical_ztp_dhcp.py) keeps its two ranges."""
    settings = {"deploy_in_air": "No", "oob_uplink_mode": oob_mode}
    vlans = [{"name": "OOB", "id": 200, "vni": 285200, "vrf": "OOB",
              "subnet": "192.168.200.0/25", "gateway": "192.168.200.1"}]
    nodes = [{"role": "OOB Switch", "name": "oob-switch-01", "function": "oob-switch",
              "category": "oob-switch", "status": "Active", "ip": "192.168.200.10",
              "mgmt_ip": "192.168.200.10", "oob_vlan": "200"}]
    if oob_mode == "L2":
        nodes[0].update(ip="192.168.200.77", mgmt_ip="192.168.200.77", oob_svi="192.168.200.100")
    nodes.extend({"name": f"gpu-{i}", "role": "GPU", "function": "gpu", "category": "gpu",
                  "status": "Active", "ip": f"192.168.200.{i}",
                  "mgmt_ip": f"192.168.200.{i}"} for i in range(26, 39))
    result = validate_excel.ValidationResult()
    validate_excel.validate_cross_sheet_data(settings, nodes, vlans, result)
    assert not [e for e in result.errors if MULTI_OOB in str(e)]
    rows = [{"system_name": n["name"], "nic_port": port, "display_in_air": False,
             "switch_name": "oob-switch-01"} for n in nodes[1:] for port in ("lom1", "lom2", "dpu")]
    clients = excel_parser.oob_dhcp_client_count(rows, settings=settings)
    plan = excel_parser.plan_infra_addresses(settings, vlans, nodes, oob_dhcp_clients=clients)
    plane, = plan["oob"]
    assert plane.get("dhcp_extra_ranges"), plane


# --------------------------------------------- common.<key> name collisions

def test_cpu_network_renamed_away_from_cpu_is_rejected(tmp_path):
    """Without a `cpu` key Air renders bond0 in table 300 with no gateway, and
    the bond0-table collision check had nothing to compare against."""
    wb = _workbook()
    ws = wb["Network Data"]
    row = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "CPU/In-Band")
    ws.cell(row, 1).value = "In-Band"
    errors = _errors(tmp_path, wb)
    assert any("no network row is the CPU fabric" in e for e in errors), errors


def test_second_network_named_oob_outside_vrf_oob_is_rejected(tmp_path):
    """`OOB/Backup` in VRF INBAND passed the VRF-based OOB count but replaced
    common.oob_network/_gateway, so Air hosts got the wrong OOB routes."""
    wb = _workbook()
    workbook_access.add_vlan(wb, vlan=201, **{
        "fabric name": "OOB/Backup", "use": "Backup", "vni(d)": 4201, "vrf": "INBAND",
        "ip subnet": "192.168.201.0/25", "gateway addr": "192.168.201.1"})
    errors = _errors(tmp_path, wb)
    assert any("all map to common.oob_network" in e for e in errors), errors
    assert any("is not in VRF OOB" in e for e in errors), errors


def test_cpu_network_renamed_with_a_gpu_collision_is_still_rejected(tmp_path):
    """Without a CPU network the generator allocates no GPU addresses, so the
    table check alone saw nothing (Codex review of cfc4fbca, 9)."""
    wb = _workbook()
    wb["Network Data"]["C5"].value = 1020
    wb["Network Data"]["C42"].value = "1020"
    wb["Network Data"]["A3"].value = "NorthSouth"
    errors = _errors(tmp_path, wb)
    assert any("no network row is the CPU fabric" in e for e in errors), errors


def test_vrf_oob_network_under_another_name_is_rejected(tmp_path):
    wb = _workbook()
    wb["Network Data"]["A2"].value = "Management"
    errors = _errors(tmp_path, wb)
    assert any("must be named 'OOB' or 'OOB/...'" in e for e in errors), errors



# ------------------------------------------- Codex 7 (round 3): GPU routing coverage

def _set_gpu_vlan_mode(wb, mode):
    ws = wb["Deployment"]
    assert ws["A24"].value == "gpu_vlan_mode"
    ws["B24"].value = mode


def test_single_mode_with_per_rail_rows_is_rejected(tmp_path):
    wb = _workbook()
    _set_gpu_vlan_mode(wb, "single")
    errors = _errors(tmp_path, wb)
    assert any("source-routing policy" in e for e in errors), errors
    assert any("gpu_vlan_mode = 'single'" in e for e in errors), errors


def test_shipped_gpu_mode_has_routing_coverage(tmp_path):
    assert not [e for e in _errors(tmp_path, _workbook()) if "source-routing" in e]


GPU_ROW = {"id": 900, "name": "GPU", "subnet": "10.9.0.0/24", "gateway": "10.9.0.1"}


@pytest.mark.parametrize("air, vlans, ips, flagged", [
    (True, [], ["10.9.0.11/24", "10.9.0.12/24"], True),
    (True, [GPU_ROW], ["10.9.0.11/24", "10.9.0.12/24"], False),
    (True, [dict(GPU_ROW, gateway=None)], ["10.9.0.11/24"], False),
    (False, [GPU_ROW], ["10.9.0.11/24", "10.9.0.12/24", "10.9.0.13/24", "10.9.0.14/24"], True),
    (False, [GPU_ROW], ["10.9.0.11/24"], False),
], ids=["air-no-gpu-row", "air-gpu-row", "air-blank-gateway-falls-back", "physical-4-nics", "physical-1-nic"])
def test_every_addressed_single_plane_gpu_nic_needs_a_policy(air, vlans, ips, flagged):
    devices = {"su-01-node-01": {"role": "compute", "gpu_ips": ips,
                                 "interfaces": {"gpu": [f"eth{3 + i}" for i in range(len(ips))]}}}
    problems = validate_excel.gpu_routing_coverage_problems(devices, vlans, deploy_in_air=air)
    assert bool(problems) is flagged, problems


@pytest.mark.parametrize("wired, flagged", [([], False), (["eth3"], False), (["eth3", "eth4"], True)],
                         ids=["zero-wired-nics", "one-wired-nic", "two-wired-nics"])
def test_physical_coverage_counts_wired_gpu_nics_not_reserved_addresses(wired, flagged):
    """Codex round 5 #4: the allocator reserves two addresses for one wired GPU
    NIC; only NICs the template addresses need a policy. Codex round 6 #1:
    with no wired GPU NIC the template addresses none."""
    devices = {"su-01-node-01": {"role": "compute", "gpu_ips": ["10.9.0.11/24", "10.9.0.12/24"],
                                 "interfaces": {"gpu": wired}}}
    problems = validate_excel.gpu_routing_coverage_problems(devices, [GPU_ROW], deploy_in_air=False)
    assert bool(problems) is flagged, problems


ALL_WIRED = ["eth3", "eth4", "eth5", "eth6"]


@pytest.mark.parametrize("wired", [0, 1, 2, len(ALL_WIRED)], ids=["zero", "one", "two", "all"])
@pytest.mark.parametrize("air", [False, True], ids=["physical", "air"])
@pytest.mark.parametrize("mode", ["single", "per-nic"])
@pytest.mark.parametrize("gpu_row", [True, False], ids=["gpu-row", "no-gpu-row"])
def test_gpu_coverage_matrix_matches_candidate_f_except_unrouted_physical_nics(gpu_row, mode, air, wired):
    """Codex round 6 #1, coordinator: candidate f (nc-v9.0.0f) had no coverage
    check and accepted every cell. Candidate g rejects only single-plane hosts
    with addressed GPU NICs that would get no policy: on physical sites two or
    more (one policy for several NICs), in Air any without a common GPU row
    (ADR-0184). Codex round 8 B1: zero addressed NICs is accepted in Air too."""
    reserved = [f"10.9.0.{11 + i}/24" for i in range(len(ALL_WIRED))]
    dev = {"role": "compute", "interfaces": {"gpu": ALL_WIRED[:wired]}}
    if mode == "single":  # build_devices: flat gpu_ips from the allocator
        dev["gpu_ips"] = reserved
    else:  # per-rail or per-plane: one gpu_interfaces record per wired NIC, no gpu_ips
        dev["gpu_interfaces"] = [{"name": n, "ip": reserved[i], "table": 901 + i}
                                 for i, n in enumerate(ALL_WIRED[:wired])]
    problems = validate_excel.gpu_routing_coverage_problems(
        {"su-01-node-01": dev}, [GPU_ROW] if gpu_row else [], deploy_in_air=air)
    unrouted = (wired >= 1 and not gpu_row) if air else wired >= 2
    assert bool(problems) is (mode == "single" and unrouted), problems


def _single_plane(vlan, gateway, air=True):
    """The 2-4-3-200 reference site as one single-plane GPU network."""
    wb = openpyxl.load_workbook(NC / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx")
    _set_gpu_vlan_mode(wb, "single")
    ws = wb["Network Data"]
    assert ws["A5"].value == "gpu_rail0" and ws["A6"].value == "gpu_rail1"
    ws["A5"], ws["B5"], ws["C5"], ws["D5"], ws["G5"] = (
        "GPU", "GPU East-West Network", vlan, 4000 + vlan, gateway)
    for col in "ABCDEFGHI":
        ws[f"{col}6"].value = None
    for cell in ("C20", "C28", "C29"):  # the GPU access profiles
        ws[cell].value = str(vlan)
    workbook_access.set_setting(wb, "deploy_in_air", "Yes" if air else "No")
    if not air:
        _set_physical(wb)
    return wb


@pytest.mark.parametrize("vlan, gateway", [(900, "192.168.0.1"), (254, "192.168.0.1"), (900, None)],
                         ids=["control", "vlan-254", "blank-gateway"])
def test_single_plane_air_layouts_candidate_f_accepted_still_validate(tmp_path, vlan, gateway):
    """Codex round 7 B1/B2: Air numbers single-plane tables from the GPU VLAN,
    skipping kernel tables, and the generator falls back to the subnet's .1
    for a blank gateway, so both render correct policies, as in candidate f."""
    assert _errors(tmp_path, _single_plane(vlan, gateway)) == []


def test_single_plane_physical_vlan_254_is_still_rejected(tmp_path):
    """The physical netplan renders the single-plane policy into table gpu_vlan."""
    errors = _errors(tmp_path, _single_plane(254, "192.168.0.1", air=False))
    assert any("single-plane GPU VLAN 254" in e for e in errors), errors


def test_air_single_plane_with_no_wired_gpu_nic_validates(tmp_path):
    """Codex round 8 B1: GPU addresses reserved for hosts with no wired GPU NIC
    and no common GPU row; Air renders no GPU policy and none is needed, as in
    candidate f."""
    wb = _single_plane(900, "192.168.0.1")
    wb["Network Data"]["A5"].value = "GPU East-West"
    ws = wb["Wiremap"]
    rows = [r for r in range(3, ws.max_row + 1)
            if str(ws.cell(r, 19).value or "").startswith("GPU Rail")]
    assert len(rows) == 40
    for r in reversed(rows):
        ws.delete_rows(r)
    assert _errors(tmp_path, wb) == []


def test_physical_single_plane_vlan_254_with_no_wired_gpu_nic_validates(tmp_path):
    """Codex round 9 B2: with no wired GPU NIC no host renders table 254, so
    the physical single-plane workbook validates, as in candidate f."""
    wb = _single_plane(254, "192.168.0.1", air=False)
    ws = wb["Wiremap"]
    rows = [r for r in range(3, ws.max_row + 1)
            if str(ws.cell(r, 19).value or "").startswith("GPU Rail")]
    assert len(rows) == 40
    for r in reversed(rows):
        ws.delete_rows(r)
    assert _errors(tmp_path, wb) == []
