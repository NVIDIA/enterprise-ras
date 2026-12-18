#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A server's netplan bonds must agree with the switch ports it is cabled to (ERA-185).

The server templates group a host's data NICs into bonds by Wire Map row
order (`_DECLARED_BOND_NICS`: compute bond0 = every CPU NIC, storage/support
bond0 = NICs 0-1, bond1 = NICs 2-3). The switch side gives each cabled port
its own EVPN-MH bond whose local-id is `port*10+sub` on a converged tier and
the per-node id plus `bond_idx * 1_000_000` on a dedicated tier. One host
bond forms one Ethernet Segment only when its members sit on different
leaves and every leaf gives them the same local-id, and that local-id
belongs to no other host bond. Each mutated workbook below is a shipped one
with two cells swapped, or with dual-homed L2 storage authored onto it (the
shipped samples are L3-only, ADR-0047); today `validate-excel` accepts every
one.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
sys.path.insert(0, str(NC / "tests"))
from _valid_archs import load_valid_archs  # noqa: E402
import workbook_access  # noqa: E402
from validate_excel import ValidationResult, _add_intake_legacy_views  # noqa: E402

SITES = ("default", "largescale")
# ADR-0125: the one L2 storage example ships for 2-8-9-800 only.
SHIPPED = [(arch, site) for arch in load_valid_archs() for site in SITES] + [
    ("2-8-9-800", "l2-storage")]
SYSTEM_Z, PORT_A, PORT_Z = 13, 6, 15
TOGGLE = "storage_multihoming_enabled"


def _errors(xlsx):
    from validate_host_bonds import validate_host_bonds_match_wire_map
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    result = ValidationResult()
    result.origins = _add_intake_legacy_views(wb)
    validate_host_bonds_match_wire_map(wb, result)
    return [str(e) for e in result.errors]


def _swapped(tmp_path, arch, site, rows, cols):
    xlsx = tmp_path / f"{arch}.xlsx"
    shutil.copy(NC / "input" / arch / site / f"{arch}.xlsx", xlsx)
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Wiremap"]
    a, b = rows
    for col in cols:
        ws.cell(a, col).value, ws.cell(b, col).value = \
            ws.cell(b, col).value, ws.cell(a, col).value
    wb.save(xlsx)
    return xlsx


@pytest.mark.parametrize("arch,site", SHIPPED)
def test_shipped_workbooks_have_consistent_host_bonds(arch, site):
    assert _errors(NC / "input" / arch / site / f"{arch}.xlsx") == []


def test_leaves_giving_one_host_bond_different_ports_is_rejected(tmp_path):
    # su-01-node-01 and su-01-node-02 trade their csl-02 ports: each CPU bond
    # now lands on swp1s0 on one leaf and swp1s1 on the other.
    errors = _errors(_swapped(tmp_path, "2-8-9-800", "default", (4, 26), [PORT_Z]))
    text = "\n".join(errors)
    for node in ("su-01-node-01", "su-01-node-02"):
        assert f"{node} bond0: its leaves give it different EVPN-MH local-ids" in text
    assert "local-id 10 is used by more than one server bond" in text
    assert "local-id 11 is used by more than one server bond" in text


def test_both_members_of_a_host_bond_on_one_leaf_is_rejected(tmp_path):
    # support-01's second NIC moves to csl-01, support-02's first to csl-02.
    errors = _errors(_swapped(tmp_path, "2-8-9-800", "default", (184, 189),
                              [SYSTEM_Z, PORT_Z]))
    text = "\n".join(errors)
    assert "support-01 bond0: members are cabled to the same switch csl-01" in text
    assert "support-02 bond0: members are cabled to the same switch csl-02" in text


def test_nic_labels_disagreeing_with_row_order_on_a_dedicated_tier_is_rejected(tmp_path):
    # support-01's netplan bond0 is its first two data NICs (cl-01/cl-02
    # swp22s0). Trading cl-02's two labels moves cl-02 swp22s0 to SL3, so
    # cl-02 gives it bond_idx 1 while cl-01 gives its partner bond_idx 0.
    errors = _errors(_swapped(tmp_path, "2-4-5-800", "largescale", (1879, 1881), [PORT_A]))
    text = "\n".join(errors)
    assert "support-01 bond0: its leaves give it different EVPN-MH local-ids" in text
    assert "support-01 bond1: its leaves give it different EVPN-MH local-ids" in text


def test_nic_labels_merging_two_host_bonds_into_one_segment_is_rejected(tmp_path):
    # Relabelled so cl-01 sees only SL1 and cl-02 only SL3: every leaf ranks
    # its one slot as bond_idx 0, so bond0 and bond1 get one local-id.
    errors = _errors(_swapped(tmp_path, "2-4-5-800", "largescale", (1879, 1880), [PORT_A]))
    assert errors == [
        "[Wiremap] EVPN-MH local-id 800001 is used by more than one server bond "
        "(support-01 bond0, support-01 bond1); FRR treats them as one Ethernet "
        "Segment"]


def _l2_storage(tmp_path, legs, mh="Yes"):
    """2-8-9-800 (converged csl pair) plus storage-01 on an L2 `Storage`
    trunk, its two data NICs cabled to `legs`, OOB cabled like support-01,
    with storage EVPN-MH set to `mh` (ADR-0125; ignored before the toggle exists)."""
    xlsx = tmp_path / "2-8-9-800.xlsx"
    shutil.copy(NC / "input" / "2-8-9-800" / "default" / "2-8-9-800.xlsx", xlsx)
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, TOGGLE, mh)
    workbook_access.add_vlan(
        wb, vlan=501, **{"fabric name": "Storage", "use": "Storage Network",
                         "vni(d)": 289501, "vrf": "STORAGE",
                         "ip subnet": "192.168.212.0/24",
                         "gateway addr": "192.168.212.1",
                         "dhcp relay client": "No"})
    workbook_access.add_port_profile(
        wb, profile="Storage", speed="400G", breakout=2, lanes=4,
        **{"port mode": "Trunk", "native/access vlan": "300",
           "allowed vlans": "200,400,501", "lacp bypass": "Yes"})
    workbook_access.add_host(
        wb, function="storage", type="node", prefix=24, ztp="No",
        enabled="Yes", ip="192.168.200.40", gateway="192.168.200.1",
        **{"system name": "storage-01", "physical interface": "eth0",
           "oob vlan": 200})
    links = [(f"B3220 SL1 Port {n}", sw, port, "1", "Yes", "Storage")
             for n, (sw, port) in enumerate(legs, start=1)]
    links += [("OCP 3.0 NIC SL5 Port 1", "oob-switch-01", "swp36", "NA", "No", "OOB / IPMI"),
              ("OCP 3.0 NIC SL5 Port 2", "oob-switch-02", "swp36", "NA", "No", "OOB / IPMI"),
              ("Server BMC", "oob-switch-01", "swp38", "NA", "Yes", "OOB / IPMI")]
    for port, peer, peer_port, split, air, profile in links:
        workbook_access.add_wiremap_row(wb, **{
            "display in air": air,
            "system name (a)": "storage-01", "port (a)": port,
            "port side (a)": "NA", "cable split (a)": "NA",
            "system name (z)": peer, "port (z)": peer_port,
            "port side (z)": "NA", "cable split (z)": split,
            "network profile": profile})
    wb.save(xlsx)
    return xlsx


def test_l2_storage_on_the_same_port_of_both_leaves_is_accepted(tmp_path):
    assert _errors(_l2_storage(tmp_path, [("csl-01", "swp5s0"), ("csl-02", "swp5s0")])) == []


def test_l2_storage_on_different_ports_of_the_leaf_pair_is_rejected(tmp_path):
    errors = _errors(_l2_storage(tmp_path, [("csl-01", "swp5s0"), ("csl-02", "swp5s1")]))
    assert errors == [
        "[Wiremap] storage-01 bond0: its leaves give it different EVPN-MH "
        "local-ids (eth1 -> csl-01 swp5s0 (local-id 50), eth2 -> csl-02 swp5s1 "
        "(local-id 51)); cable it to the same port on each leaf (converged "
        "tier) or number its NIC labels so each bond's members are adjacent "
        "(dedicated tier)"]


def test_l2_storage_with_both_legs_on_one_leaf_is_rejected(tmp_path):
    errors = _errors(_l2_storage(tmp_path, [("csl-01", "swp5s0"), ("csl-01", "swp5s1")]))
    assert "storage-01 bond0: members are cabled to the same switch csl-01" in "\n".join(errors)


def _bad_vni(tmp_path):
    xlsx = tmp_path / "2-8-9-800.xlsx"
    shutil.copy(NC / "input" / "2-8-9-800" / "default" / "2-8-9-800.xlsx", xlsx)
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.add_vlan(wb, vlan=501, **{"fabric name": "Storage",
                                               "use": "Storage Network",
                                               "vni(d)": "abc"})
    wb.save(xlsx)
    return xlsx


def test_an_unparseable_network_data_cell_is_reported_not_raised(tmp_path):
    errors = _errors(_bad_vni(tmp_path))
    assert len(errors) == 1
    assert "server bonds could not be checked against the" in errors[0]

# End to end: the same check reached through the real validator, both the
# `validate_excel()` entry point and the CLI that `make validate-excel` runs.

def _validator_errors(xlsx):
    from validate_excel import validate_excel
    return [str(e) for e in validate_excel(str(xlsx)).errors]


def _shipped_copy(tmp_path, arch, site):
    xlsx = tmp_path / f"{arch}.xlsx"
    shutil.copy(NC / "input" / arch / site / f"{arch}.xlsx", xlsx)
    return xlsx


@pytest.mark.parametrize("arch,site", SHIPPED)
def test_validator_accepts_every_shipped_workbook(tmp_path, arch, site):
    assert _validator_errors(_shipped_copy(tmp_path, arch, site)) == []


def test_validator_accepts_l2_storage_on_the_same_port_of_both_leaves(tmp_path):
    assert _validator_errors(
        _l2_storage(tmp_path, [("csl-01", "swp5s0"), ("csl-02", "swp5s0")])) == []


def test_validator_rejects_l2_storage_on_different_ports_of_the_leaf_pair(tmp_path):
    errors = _validator_errors(
        _l2_storage(tmp_path, [("csl-01", "swp5s0"), ("csl-02", "swp5s1")]))
    assert errors == [
        "[Wiremap] storage-01 bond0: its leaves give it different EVPN-MH "
        "local-ids (eth1 -> csl-01 swp5s0 (local-id 50), eth2 -> csl-02 swp5s1 "
        "(local-id 51)); cable it to the same port on each leaf (converged "
        "tier) or number its NIC labels so each bond's members are adjacent "
        "(dedicated tier)"]


def test_validator_rejects_a_host_bond_on_one_leaf(tmp_path):
    errors = _validator_errors(_swapped(tmp_path, "2-8-9-800", "default", (184, 189),
                                        [SYSTEM_Z, PORT_Z]))
    assert "support-01 bond0: members are cabled to the same switch csl-01" in "\n".join(errors)


def test_validator_rejects_two_host_bonds_sharing_a_local_id(tmp_path):
    errors = _validator_errors(_swapped(tmp_path, "2-4-5-800", "largescale", (1879, 1880),
                                        [PORT_A]))
    assert "EVPN-MH local-id 800001 is used by more than one server bond" in "\n".join(errors)


def test_validate_excel_cli_exits_nonzero_and_shows_the_error(tmp_path):
    xlsx = _l2_storage(tmp_path, [("csl-01", "swp5s0"), ("csl-02", "swp5s1")])
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    run = subprocess.run([sys.executable, "scripts/validate_excel.py", str(xlsx)],
                         cwd=NC, env=env, stdin=subprocess.DEVNULL,
                         capture_output=True, text=True, timeout=600)
    assert run.returncode == 1, run.stdout[-2000:]
    assert "storage-01 bond0: its leaves give it different EVPN-MH local-ids" in run.stdout


# A validator never aborts. A bad Port Profiles row is reported once, by
# `validate_port_profiles`, and a parser exit inside the bond check becomes one
# error, so `validate-excel` still prints every other error it collected.

_PARSER_EXIT = "Port Profiles: profile 'CPU/In-Band Network' stops the parser"


def _cli(xlsx, prelude=""):
    script = xlsx.parent / "run_validator.py"
    script.write_text(
        "import runpy, sys\n"
        "sys.path.insert(0, 'scripts')\n"
        f"{prelude}"
        f"sys.argv = ['scripts/validate_excel.py', {str(xlsx)!r}]\n"
        "runpy.run_path('scripts/validate_excel.py', run_name='__main__')\n")
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    return subprocess.run([sys.executable, str(script)], cwd=NC, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=600)


def _bad_breakout(tmp_path):
    xlsx = _shipped_copy(tmp_path, "2-8-9-800", "default")
    wb = openpyxl.load_workbook(xlsx)
    ws, cols, row = workbook_access.port_profile_row(wb, "CPU/In-Band Network")
    ws.cell(row, cols["breakout"]).value = "bogus"
    wb.save(xlsx)
    return xlsx


def _duplicate_mgmt_ip(tmp_path):
    xlsx = _shipped_copy(tmp_path, "2-8-9-800", "default")
    wb = openpyxl.load_workbook(xlsx)
    ip = next(n["mgmt_ip"] for n in workbook_access.node_rows(wb) if n["name"] == "csl-01")
    assert workbook_access.set_node_mgmt_ip(wb, "csl-02", ip)
    wb.save(xlsx)
    return xlsx


def test_a_bad_port_profile_is_reported_once_not_again_by_the_bond_check(tmp_path):
    errors = _validator_errors(_bad_breakout(tmp_path))
    assert any("Port Profiles row" in e and "Breakout value 'bogus'" in e
               for e in errors), errors
    assert not any("server bonds could not be checked" in e for e in errors), errors


def test_validate_excel_cli_reports_a_bad_port_profile_and_exits_normally(tmp_path):
    run = _cli(_bad_breakout(tmp_path))
    assert run.returncode == 1, run.stderr[-2000:]
    assert "Breakout value 'bogus'" in run.stdout
    assert "server bonds could not be checked" not in run.stdout
    assert "Traceback" not in run.stderr


def _parser_exits(*_args, **_kwargs):
    raise SystemExit(_PARSER_EXIT)


def test_a_parser_exit_is_reported_with_every_other_error(tmp_path, monkeypatch):
    import validate_host_bonds
    monkeypatch.setattr(validate_host_bonds, "parse_core_port_config", _parser_exits)
    errors = _validator_errors(_duplicate_mgmt_ip(tmp_path))
    assert ("[Wiremap] server bonds could not be checked against the Wiremap: "
            f"{_PARSER_EXIT}") in errors, errors
    assert len(errors) > 1, errors


def test_validate_excel_cli_survives_a_parser_exit_and_prints_every_error(tmp_path):
    clean = _cli(_duplicate_mgmt_ip(tmp_path))
    assert clean.returncode == 1
    others = [ln for ln in clean.stdout.splitlines() if ln.startswith("  ❌  ")]
    assert others
    run = _cli(_duplicate_mgmt_ip(tmp_path), prelude=(
        "import validate_host_bonds\n"
        "def _exit(*a, **k):\n"
        f"    raise SystemExit({_PARSER_EXIT!r})\n"
        "validate_host_bonds.parse_core_port_config = _exit\n"))
    assert run.returncode == 1, run.stderr[-2000:]
    assert "Traceback" not in run.stderr
    assert f"server bonds could not be checked against the Wiremap: {_PARSER_EXIT}" in run.stdout
    for line in others:
        assert line in run.stdout
    assert f"ERRORS ({len(others) + 1})" in run.stdout


# ERA-210's trunk-VLAN error, which is not in the `Port Profiles row N` form.
_TRUNK_ERROR = ("profile 'CPU/In-Band Network' lists Allowed VLANs '300' but has "
                "no Native/Access VLAN and no Untagged VLAN. Enter the trunk's "
                "untagged VLAN in Native/Access VLAN, or in Untagged VLAN.")


def test_a_port_profile_error_in_any_wording_skips_the_bond_check(tmp_path, monkeypatch):
    import validate_excel
    import validate_host_bonds
    real = validate_excel.validate_port_profiles

    def with_trunk_error(ws, result):
        real(ws, result)
        result.error("VLANs & Profiles",
                     f"{result.at('VLANs & Profiles', 33, 3)}: {_TRUNK_ERROR}")
    monkeypatch.setattr(validate_excel, "validate_port_profiles", with_trunk_error)
    monkeypatch.setattr(validate_host_bonds, "parse_core_port_config", _parser_exits)
    errors = _validator_errors(_shipped_copy(tmp_path, "2-8-9-800", "default"))
    assert len(errors) == 1 and _TRUNK_ERROR in errors[0], errors


def test_a_bad_network_data_cell_is_reported_once_not_again_by_the_bond_check(tmp_path):
    errors = _validator_errors(_bad_vni(tmp_path))
    assert any(e.startswith("[Network Data]") and "VNI 'abc'" in e for e in errors), errors
    assert not any("server bonds could not be checked" in e for e in errors), errors


# ADR-0125: with `storage_multihoming_enabled` No a storage leg is a
# plain bridge port, no bond and no ESI, so it is no EVPN-MH segment to check.
# On a tree without the toggle the parser always multihomes storage; there the
# fixture stands in the toggle's Yes/No reading so the same tests run. With
# the toggle in the parser they run against the real `storage_multihoming_enabled`.
@pytest.fixture
def storage_mh(monkeypatch):
    import excel_parser
    import validate_host_bonds
    if not hasattr(excel_parser, TOGGLE):
        monkeypatch.setattr(
            validate_host_bonds, TOGGLE,
            lambda settings: str((settings or {}).get(TOGGLE) or "").strip().lower()
            in ("yes", "true", "1"))


def _row(wb, a, a_port, z, z_port, profile, split="1", air="Yes"):
    workbook_access.add_wiremap_row(wb, **{
        "display in air": air,
        "system name (a)": a, "port (a)": a_port,
        "port side (a)": "NA", "cable split (a)": "NA",
        "system name (z)": z, "port (z)": z_port,
        "port side (z)": "NA", "cable split (z)": split,
        "network profile": profile})


def _port_reuse(tmp_path, mh):
    """ADR-0125's port-reuse case on 2-4-3-200: storage-01 on core-01 swp41s0 only, and
    core-02 swp41s0 (its second leg when MH is on) given to storage-02 as its
    only leg, both on an L2 Access `Storage` profile."""
    xlsx = tmp_path / "2-4-3-200.xlsx"
    shutil.copy(NC / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx", xlsx)
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, TOGGLE, mh)
    workbook_access.add_vlan(
        wb, vlan=500, **{"fabric name": "Storage", "use": "Storage Network",
                         "vni(d)": 4500, "vrf": "STORAGE",
                         "ip subnet": "172.16.180.0/24",
                         "gateway addr": "172.16.180.1",
                         "dhcp relay client": "No"})
    workbook_access.add_port_profile(
        wb, profile="Storage", speed="200G", breakout=4, lanes=2,
        **{"port mode": "Access", "native/access vlan": "500",
           "lacp bypass": "Yes"})
    for idx, (name, core) in enumerate((("storage-01", "core-01"),
                                        ("storage-02", "core-02")), start=1):
        workbook_access.add_host(
            wb, function="storage", type="node", prefix=24, ztp="No",
            enabled="Yes", ip=f"192.168.200.{60 + idx}", gateway="192.168.200.1",
            **{"system name": name, "physical interface": "eth0"})
        _row(wb, name, "B3220 SL1 Port 1", core, "swp41s0", "Storage")
        _row(wb, name, "OCP 3.0 NIC SL5 Port 1", "oob-switch-01",
             f"swp{45 + idx}", "OOB / IPMI", split="NA", air="No")
        _row(wb, name, "OCP 3.0 NIC SL5 Port 2", "oob-switch-02",
             f"swp{45 + idx}", "OOB / IPMI", split="NA", air="No")
        # 2-4-3-200 leaves swp46-48 free on each OOB switch, inside the
        # rendered access range swp1-48 (case C's swp50 is not).
        _row(wb, name, "Server BMC", f"oob-switch-0{idx}", "swp48",
             "OOB / IPMI", split="NA")
    wb.save(xlsx)
    return xlsx


def test_validator_accepts_one_leg_storage_bonds_reusing_a_port_with_storage_mh_off(
        tmp_path, storage_mh):
    assert _validator_errors(_port_reuse(tmp_path, "No")) == []


def test_validator_rejects_one_leg_storage_bonds_sharing_a_local_id_with_storage_mh_on(
        tmp_path, storage_mh):
    assert _validator_errors(_port_reuse(tmp_path, "Yes")) == [
        "[Wiremap] EVPN-MH local-id 410 is used by more than one server bond "
        "(storage-01 bond0, storage-02 bond0); FRR treats them as one "
        "Ethernet Segment"]


def test_storage_mh_off_does_not_check_l2_storage_legs(tmp_path, storage_mh):
    assert _validator_errors(_l2_storage(
        tmp_path, [("csl-01", "swp5s0"), ("csl-02", "swp5s1")], mh="No")) == []


def test_storage_mh_off_still_checks_every_other_server_bond(tmp_path, storage_mh):
    xlsx = _swapped(tmp_path, "2-8-9-800", "default", (4, 26), [PORT_Z])
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, TOGGLE, "No")
    wb.save(xlsx)
    text = "\n".join(_validator_errors(xlsx))
    for node in ("su-01-node-01", "su-01-node-02"):
        assert f"{node} bond0: its leaves give it different EVPN-MH local-ids" in text
