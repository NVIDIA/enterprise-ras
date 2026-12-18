# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Renaming a switch must not move another switch's addresses (ERA-171, #112).

Symptom 2 on the ticket: on 2-4-5-800 SU1, renaming ``rack-oob-su-01-01`` to
``roob-a`` (Function still ``oob-switch``) silently swapped the vlan200 SVI
(``.4`` <-> ``.5``) and the air-mgmt eth0 (``.205`` <-> ``.206``) of the two
rack OOB switches. ``get_oob_nodes_for_inventory`` sorted the OOB switches by
hostname, and both the SVI walk and the air-mgmt eth0 walk consume that
order. The order now follows the Switch Data rows, so a rename changes
nothing but the name.

Symptom 1 (ASN groups reconstructed from name prefixes) is fixed by grouping
on Function (ADR-0104); the renamed core pair below covers it.
"""
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
import excel_parser as ep  # noqa: E402
import isolated_tree  # noqa: E402

SAMPLE_245800 = NC / "input" / "2-4-5-800" / "default" / "2-4-5-800.xlsx"
SAMPLE_243200 = NC / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"

# The shipped 2-4-5-800 SU1 addresses (ticket repro table, default names).
EXPECTED_245800_SVI = {
    "oob-switch-01": "192.168.200.2",
    "oob-switch-02": "192.168.200.3",
    "rack-oob-su-01-01": "192.168.200.4",
    "rack-oob-su-01-02": "192.168.200.5",
}
EXPECTED_245800_ETH0 = {
    "rack-oob-su-01-01": "172.20.0.205",
    "rack-oob-su-01-02": "172.20.0.206",
}


def _renamed_copy(src, dst_dir, renames):
    """Copy ``src`` and replace every cell equal to an old name (all sheets)."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    wb = openpyxl.load_workbook(src)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value in renames:
                    cell.value = renames[cell.value]
    wb.save(dst)
    return dst


def _parsed(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    nodes = ep._parse_intake_nodes(wb)
    settings, _ = ep._parse_intake_settings(wb)
    version_images, air_subnet = ep._intake_air_block(wb)
    ep.intake_to_legacy.add_legacy_views(wb, version_images, air_subnet)
    vlans = ep.parse_vlans(wb["VLANs & Profiles"])
    return nodes, settings, vlans


def _oob_svis(path):
    nodes, settings, vlans = _parsed(path)
    return {n["name"]: n["svi_ip"]
            for n in ep.get_oob_nodes_for_inventory(nodes, settings, vlans)}


def _back(mapping, renames):
    inverse = {new: old for old, new in renames.items()}
    return {inverse.get(k, k): v for k, v in mapping.items()}


RACK_OOB_RENAMES = [
    {"rack-oob-su-01-01": "roob-a"},
    {"rack-oob-su-01-01": "zz-oob", "rack-oob-su-01-02": "aa-oob"},
    {"oob-switch-01": "site9-mgmt-b", "oob-switch-02": "site9-mgmt-a"},
]


def test_shipped_names_keep_their_svis():
    assert _oob_svis(SAMPLE_245800) == EXPECTED_245800_SVI


@pytest.mark.parametrize("renames", RACK_OOB_RENAMES,
                         ids=lambda r: ",".join(f"{a}->{b}" for a, b in r.items()))
def test_rename_does_not_move_oob_svis(tmp_path, renames):
    renamed = _renamed_copy(SAMPLE_245800, tmp_path, renames)
    assert _back(_oob_svis(renamed), renames) == EXPECTED_245800_SVI


def test_svis_follow_switch_data_row_order_not_names():
    vlans = [{"id": 200, "name": "oob", "subnet": "192.168.200.0/24",
              "gateway": "192.168.200.1", "vrf": "OOB"}]
    nodes = [{"name": name, "category": "oob-switch", "status": "Active",
              "oob_vlan": "200", "mgmt_ip": f"10.0.0.{i}"}
             for i, name in enumerate(["zulu", "alpha", "mike"], start=11)]
    out = ep.get_oob_nodes_for_inventory(nodes, {}, vlans)
    assert [n["name"] for n in out] == ["zulu", "alpha", "mike"]
    assert {n["name"]: n["svi_ip"] for n in out} == {
        "zulu": "192.168.200.2", "alpha": "192.168.200.3", "mike": "192.168.200.4"}


@pytest.fixture
def two_sites(tmp_path):
    """Two scratch sites in a private tree (ADR-0137)."""
    return isolated_tree.parser_tree(tmp_path, with_data_models=True), ("t171-orig", "t171-ren")


def _run_parser(root, site):
    res, inv = isolated_tree.run_parser(root, "2-4-5-800", site)
    assert res.returncode == 0, (res.stdout + res.stderr)[-3000:]
    return inv / "host_vars"


def test_rename_roob_a_keeps_generated_host_vars(two_sites):
    """The ticket's exact case, through the real parser: renaming
    rack-oob-su-01-01 -> roob-a leaves both rack OOB switches' svi_ip and
    ansible_host (air-mgmt eth0) where the shipped names put them."""
    root, (orig, ren) = two_sites
    renames = {"rack-oob-su-01-01": "roob-a"}
    _renamed_copy(SAMPLE_245800, root / "input" / "2-4-5-800" / orig, {})
    _renamed_copy(SAMPLE_245800, root / "input" / "2-4-5-800" / ren, renames)
    hv_orig, hv_ren = _run_parser(root, orig), _run_parser(root, ren)

    def facts(hv, name):
        data = yaml.safe_load((hv / f"{name}.yml").read_text())
        return data["svi_ip"], data["ansible_host"]

    for old in EXPECTED_245800_ETH0:
        new = renames.get(old, old)
        assert facts(hv_ren, new) == facts(hv_orig, old), old
        assert facts(hv_orig, old) == (f"{EXPECTED_245800_SVI[old]}/24",
                                       EXPECTED_245800_ETH0[old])


def test_renamed_core_pair_keeps_shared_asn_valid(tmp_path):
    """2-4-3-200: core-01/02 -> dc1-core-a/b keeps Function=core and the shared
    ASN, so validation must still pass."""
    from validate_excel import validate_excel

    renamed = _renamed_copy(SAMPLE_243200, tmp_path,
                            {"core-01": "dc1-core-a", "core-02": "dc1-core-b"})
    result = validate_excel(renamed)
    assert not [e for e in result.errors if "BGP ASN" in str(e)], result.errors


def test_validator_names_the_switch_that_holds_the_svi(tmp_path):
    """validate-excel's collision gate labels each generated OOB SVI with the
    switch the generator gives it. After roob-a's rename, .4 still belongs to
    roob-a (first rack OOB row), so a host on .4 must be reported against it."""
    from validate_excel import validate_excel

    renamed = _renamed_copy(SAMPLE_245800, tmp_path, {"rack-oob-su-01-01": "roob-a"})
    wb = openpyxl.load_workbook(renamed)
    ws = wb["Host Data"]
    cols = ep._intake_column_map(ws)
    ip_col = cols["ip"]
    row = next(r for r in range(ep._intake_header_row(ws) + 1, ws.max_row + 1)
               if ws.cell(row=r, column=ip_col).value)
    ws.cell(row=row, column=ip_col).value = "192.168.200.4"
    wb.save(renamed)

    hits = [e for e in validate_excel(renamed).errors if "192.168.200.4" in e]
    assert hits, "host on a generated SVI address was not flagged"
    assert any("roob-a SVI (generated)" in e for e in hits), hits
    assert not any("rack-oob-su-01-02 SVI (generated)" in e for e in hits), hits
