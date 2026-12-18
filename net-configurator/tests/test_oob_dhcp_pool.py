# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""OOB DHCP pool placement and the validate-excel pool gate (ADR-0112).

Every server OOB port except its Air row (LOM/OCP ports, BlueField-3 BMC) is
`Display in Air = No` with no static address, so on hardware it leases from
the VLAN 200 dnsmasq pool. Before this change the pool was `.100-.200`
whenever both ends were hosts, even with static server IPs inside it, and
nothing compared its size with the number of clients.
"""
import ipaddress
import random
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent))
SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import infra_ip_allocation as a  # noqa: E402
import excel_parser  # noqa: E402
import validate_excel  # noqa: E402
import workbook_access  # noqa: E402
from test_infra_ip_allocation import _render_dnsmasq  # noqa: E402

OOB24 = "192.168.200.0/24"
OOB23 = "192.168.200.0/23"
OOB22 = "192.168.200.0/22"


def _hosts(first, last, base="192.168.200.0"):
    b = int(ipaddress.IPv4Address(base))
    return [str(ipaddress.IPv4Address(b + o)) for o in range(first, last + 1)]


def _inside(pool, addresses):
    lo, hi = (ipaddress.IPv4Address(x) for x in pool)
    return [x for x in addresses if lo <= ipaddress.IPv4Address(x) <= hi]


def test_oob_pool_keeps_100_200_when_free_and_big_enough():
    taken = ["192.168.200.1"] + _hosts(10, 70)
    assert a.dhcp_pool(OOB24, taken, avoid_taken=True, clients=48) == (
        "192.168.200.100", "192.168.200.200")


def test_oob_pool_never_contains_a_static_address():
    # SU32 2-8-9-800: statics run .10-.225 (skipping reservations).
    taken = ["192.168.200.1"] + _hosts(10, 225)
    pool = a.dhcp_pool(OOB24, taken, avoid_taken=True, clients=408)
    assert _inside(pool, taken) == []
    assert pool == ("192.168.200.226", "192.168.200.254")


def test_oob_pool_moves_when_clients_exceed_100_200():
    taken = ["192.168.200.1"] + _hosts(10, 60)
    pool = a.dhcp_pool(OOB24, taken, avoid_taken=True, clients=150)
    assert a.pool_size(pool) >= 150 and _inside(pool, taken) == []


def test_oob_pool_on_slash22_holds_408_clients():
    taken = ["192.168.200.1"] + _hosts(10, 225) + _hosts(1020, 1022)
    pool = a.dhcp_pool(OOB22, taken, avoid_taken=True, clients=408)
    assert a.pool_size(pool) >= 408 and _inside(pool, taken) == []


def test_physical_primary_preserves_leases_across_a_24_boundary():
    # All 90 clients fit below .201.255, but a lease at .202.50 must still renew.
    taken = _hosts(1, 405) + _hosts(613, 1022)
    ranges = a.dhcp_ranges(OOB22, taken, avoid_taken=True, clients=90, split=True)
    assert ranges == [("192.168.201.150", "192.168.202.100")]
    assert a.pool_size(ranges[0]) == 205


@pytest.mark.parametrize("clients, extras", [
    (54, []),
    (57, [("192.168.201.40", "192.168.201.41")]),
])
def test_physical_primary_keeps_longest_block_by_raw_length(clients, extras):
    # The 57-address block offers 55 leases. The shorter block offers all 56.
    taken = _hosts(1, 219) + _hosts(277, 295) + _hosts(352, 510)
    primary, *extra = a.dhcp_ranges(OOB23, taken, avoid_taken=True, clients=clients, split=True)
    assert primary == ("192.168.200.220", "192.168.201.20")
    assert a.pool_size(primary) == 55
    assert extra == extras


def test_split_range_skips_class_c_255_and_0_for_last_lease():
    # The second gap starts at .200.255, but the first eligible address is .201.1.
    taken = _hosts(1, 38) + _hosts(77, 254) + _hosts(267, 510)
    ranges = a.dhcp_ranges(OOB23, taken, avoid_taken=True, clients=39, split=True)
    assert ranges == [("192.168.200.39", "192.168.200.76"),
                      ("192.168.201.1", "192.168.201.1")]
    assert sum(map(a.pool_size, ranges)) == 39


def test_rendered_extras_exclude_explicit_dhcp_requests():
    # dnsmasq can grant an explicit option 50 request even for addresses it skips on its own.
    taken = _hosts(1, 38) + _hosts(77, 254) + _hosts(267, 510)
    primary, *extras = a.dhcp_ranges(OOB23, taken, avoid_taken=True, clients=39, split=True)
    conf = _render_dnsmasq([{
        "name": "eth1", "ip": "192.168.200.100", "network": OOB23, "purpose": "OOB",
        "dnsmasq_listen": True, "dhcp_range_start": primary[0], "dhcp_range_end": primary[1],
        "dhcp_extra_ranges": [{"start": lo, "end": hi} for lo, hi in extras],
    }])
    _, *rendered = [line.split(",")[1:3] for line in conf.splitlines() if line.startswith("dhcp-range=")]
    for extra in rendered:
        assert _inside(extra, ["192.168.200.255", "192.168.201.0"]) == []
    assert rendered == [["192.168.201.1", "192.168.201.1"]]


@pytest.mark.parametrize("shortfall, end", [(3, "192.168.201.1"), (4, "192.168.201.2")])
def test_extra_range_truncates_by_eligible_leases_across_a_24_boundary(shortfall, end):
    # After .253 and .254, the third and fourth leases are on the next /24.
    taken = _hosts(1, 38) + _hosts(77, 252) + _hosts(267, 510)
    primary, *extras = a.dhcp_ranges(OOB23, taken, avoid_taken=True, clients=38 + shortfall, split=True)
    assert primary == ("192.168.200.39", "192.168.200.76")
    assert extras == [("192.168.200.253", "192.168.200.254"), ("192.168.201.1", end)]
    assert sum(map(a.pool_size, extras)) == shortfall


@pytest.mark.parametrize("subnet", [OOB22, OOB23])
def test_extra_ranges_contain_only_eligible_addresses_up_to_shortfall(subnet):
    rng = random.Random(123)
    hosts = list(ipaddress.IPv4Network(subnet).hosts())
    for _ in range(100):
        taken = rng.sample(hosts, rng.randint(8, 64))
        clients = rng.randint(1, len(hosts) // 2)
        primary, *extras = a.dhcp_ranges(subnet, taken, avoid_taken=True, clients=clients, split=True)
        total = 0
        for extra in extras:
            lo, hi = (int(ipaddress.IPv4Address(x)) for x in extra)
            assert all(a._dnsmasq_eligible(address) for address in range(lo, hi + 1)), extra
            assert a.pool_size(extra) == hi - lo + 1
            total += hi - lo + 1
        assert total == max(0, clients - a.pool_size(primary))


def test_air_mgmt_pool_behaviour_is_unchanged():
    # air-mgmt statics are dhcp-host reservations; the historical range stays.
    assert a.dhcp_pool(OOB24, _hosts(100, 150)) == (
        "192.168.200.100", "192.168.200.200")


def test_full_oob_plane_keeps_historical_range_instead_of_raising():
    taken = _hosts(1, 254)
    assert a.dhcp_pool(OOB24, taken, avoid_taken=True, clients=10) == (
        "192.168.200.100", "192.168.200.200")


def _oob_workbook(project_root, mode, prefix, *, air):
    arch = "2-4-3-200"
    wb = openpyxl.load_workbook(project_root / "input" / arch / "default" / f"{arch}.xlsx")
    workbook_access.set_setting(wb, "deploy_in_air", "Yes" if air else "No")
    workbook_access.set_setting(wb, "oob_uplink_mode", mode)
    subnet = ipaddress.IPv4Network(f"192.168.200.0/{prefix}")
    workbook_access.set_vlan_subnet(wb, "OOB", str(subnet))
    for sheet, ip in (("Host Data", "ip"), ("Switch Data", "mgmt ip")):
        ws, cols, first = workbook_access.sheet_table(wb, sheet)
        for row in range(first, ws.max_row + 1):
            if str(ws.cell(row, cols[ip]).value).startswith("192.168.200."):
                ws.cell(row, cols["prefix"]).value = prefix
    return wb, subnet


@pytest.mark.parametrize("mode", ["L3", "L2"])
def test_explicit_oob_svis_reduce_physical_lease_capacity(project_root, tmp_path, mode):
    # The wiremap needs 84 leases. Moving the three switch SVIs off the
    # auto-assigned addresses leaves just 83 after infrastructure claims.
    wb, _ = _oob_workbook(project_root, mode, 25, air=False)
    ws, cols, first = workbook_access.sheet_table(wb, "Switch Data")
    switches = [r for r in range(first, ws.max_row + 1)
                if ws.cell(r, cols["function"]).value == "oob-switch"]
    assert len(switches) == 3
    for octet, row in enumerate(switches, 101):
        ws.cell(row, cols["oob in"]).value = f"192.168.200.{octet}"
    if mode == "L2":
        # L2 reserves fewer infrastructure addresses than L3.
        for octet in (4, 43, 44):
            workbook_access.add_host(
                wb, function="oob-server", type="node", prefix=25, enabled="Yes", ztp="No",
                ip=f"192.168.200.{octet}", gateway="192.168.200.1",
                **{"system name": f"oob-server-{octet}", "physical interface": "eth0", "oob vlan": 200})
    path = tmp_path / "2-4-3-200.xlsx"
    wb.save(path)
    errors = validate_excel.validate_excel(str(path)).errors
    assert len(errors) == 1, errors
    assert "holds 83 addresses but the Wiremap cables 84" in str(errors[0])


@pytest.mark.parametrize("mode,prefix", [("L3", 24), ("L3", 25), ("L2", 24)])
def test_saturated_air_oob_plane_only_needs_a_pool_in_l2(project_root, tmp_path, mode, prefix):
    wb, subnet = _oob_workbook(project_root, mode, prefix, air=True)
    arch = "2-4-3-200"
    # Fill the subnet around the shipped nodes (.10-.42), gateway, SVIs and
    # mode-specific infrastructure. L2 also seats two core SVIs on this VLAN.
    occupied = set(range(10, 43)) | {1, 2, 3, 4, 78, 252, 254}
    occupied.update({77, 79, 100} if mode == "L3" else {5, 6})
    for octet in range(1, subnet.num_addresses - 1):
        if octet not in occupied:
            workbook_access.add_host(
                wb, function="oob-server", type="node", prefix=prefix, enabled="Yes", ztp="No",
                ip=f"192.168.200.{octet}", gateway="192.168.200.1",
                **{"system name": f"oob-server-{octet}", "physical interface": "eth0", "oob vlan": 200})
    xlsx = tmp_path / f"{arch}.xlsx"
    wb.save(xlsx)
    errors = validate_excel.validate_excel(str(xlsx)).errors
    if mode == "L3":
        assert not errors, errors
    else:
        error, = errors
        assert "OOB DHCP pool" in str(error) and "static/reserved" in str(error)


def _row(display, switch_name, role="oob-switch"):
    return {"display_in_air": display, "switch_name": switch_name,
            "switch_role": role, "system_name": "gpu-su1-01", "system_role": "gpu"}


def test_client_count_is_display_no_rows_on_oob_switches():
    rows = [_row(False, "oob-switch-01"), _row(False, "oob-switch-02"),
            _row(True, "oob-switch-01"),                       # Air row: static
            _row(False, "gsl-plane1-su1-01", role="gsl-plane1")]  # data plane
    assert excel_parser.oob_dhcp_client_count(rows) == 2
    assert excel_parser.oob_dhcp_client_count(rows, settings={"deploy_in_air": "No"}) == 2


def test_air_default_excludes_hardware_only_lease_demand():
    rows = [_row(False, "oob-switch-01"), _row(True, "oob-switch-01")]
    assert excel_parser.oob_dhcp_client_count(rows, settings={}) == 0
    assert excel_parser.oob_dhcp_client_count(rows, settings={"deploy_in_air": "Yes"}) == 0


def _plan(pool, taken, subnet=OOB24):
    return {"oob": [{"subnet": subnet, "dhcp_pool": pool, "taken": taken}]}


def test_gate_errors_when_pool_overlaps_a_static():
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(
        _plan(("192.168.200.100", "192.168.200.200"), _hosts(10, 225)), 136, result)
    assert any("contains" in e and "static" in e for e in map(str, result.errors))


def test_gate_errors_when_pool_is_smaller_than_clients():
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(
        _plan(("192.168.200.226", "192.168.200.244"), _hosts(10, 225)), 408, result)
    assert any("holds 19 addresses" in str(e) for e in result.errors)


def test_gate_does_not_credit_class_c_255_and_0():
    plan = _plan(("192.168.200.253", "192.168.201.2"), [], OOB23)
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(plan, 6, result)
    assert any("holds 4 addresses" in str(e) for e in result.errors), result.errors


def test_gate_passes_a_free_pool_that_fits():
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(
        _plan(("192.168.201.0", "192.168.203.246"), _hosts(10, 225), OOB22), 408, result)
    assert result.errors == []


def test_gate_checks_static_collisions_even_without_dynamic_clients():
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(
        _plan(("192.168.200.100", "192.168.200.200"), _hosts(10, 225)), 0, result)
    assert any("static/reserved" in str(e) for e in result.errors)


def test_gate_checks_extra_ranges_for_static_collisions():
    plan = _plan(("192.168.200.39", "192.168.200.76"), ["192.168.200.100"])
    plan["oob"][0]["dhcp_extra_ranges"] = [("192.168.200.99", "192.168.200.101")]
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(plan, 39, result)
    assert any("static/reserved" in str(e) and "192.168.200.100" in str(e) for e in result.errors)


def test_fragmented_physical_pool_still_rejects_real_exhaustion():
    plan = _plan(("192.168.200.39", "192.168.200.76"), [])
    plan["oob"][0]["dhcp_extra_ranges"] = [("192.168.200.80", "192.168.200.81")]
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(plan, 41, result)
    assert any("40 addresses" in str(e) and "41" in str(e) for e in result.errors)


def test_overlap_cannot_inflate_capacity():
    plan = _plan(("192.168.200.39", "192.168.200.76"), [])
    plan["oob"][0]["dhcp_extra_ranges"] = [("192.168.200.76", "192.168.200.76")]
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(plan, 39, result)
    assert any("overlap" in str(e) for e in result.errors)


def test_multiple_gaps_keep_low_address_tie_break_and_stop_at_demand():
    net = "192.168.200.0/28"
    taken = _hosts(4, 5) + _hosts(9, 10) + _hosts(14, 14)
    first = ("192.168.200.1", "192.168.200.3")
    second = ("192.168.200.6", "192.168.200.8")
    assert a.dhcp_ranges(net, taken, clients=3, avoid_taken=True, split=True) == [first]
    assert a.dhcp_ranges(net, taken, clients=7, avoid_taken=True, split=True) == [
        first, second, ("192.168.200.11", "192.168.200.11")]
    assert a.dhcp_ranges(net, taken, clients=10, avoid_taken=True, split=True) == [
        first, second, ("192.168.200.11", "192.168.200.13")]
