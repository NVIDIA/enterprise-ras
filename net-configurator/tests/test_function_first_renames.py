#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A device's role comes from its Function, never its hostname (issue #112).

Renaming every switch and server to a name that carries no role
(``dev000x``, ``dev001x``, ...) must validate and generate the same
inventory as the shipped names, apart from the hostnames themselves, the
name-hashed Air MACs and the EVPN-MH segment ids (which stay unique).
Before the fix, renamed pairs failed the ASN check, rack-OOB SVIs swapped,
GPU planes collapsed and core/csl pairs lost their ISL, edge and OOB uplink
interfaces.

Runs the real validator and parser as subprocesses on the shipped
workbooks, like ``make import``.
"""
import re
import shutil
import sys
from pathlib import Path

import openpyxl
import pytest

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
import excel_parser as ep  # noqa: E402
import intake_to_legacy as itl  # noqa: E402
import isolated_tree  # noqa: E402

ARCHS = ["2-4-3-200", "2-4-5-800", "2-8-9-400", "2-8-9-800"]
SAMPLE_245800 = NC / "input" / "2-4-5-800" / "default" / "2-4-5-800.xlsx"
SAMPLE_243200 = NC / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"


def _switch_data_row_indices(ws):
    cols = ep._intake_column_map(ws)
    name_col = cols["name"]
    first = ep._intake_header_row(ws) + 1
    return {
        str(ws.cell(row, name_col).value).strip(): row
        for row in range(first, ws.max_row + 1)
        if ws.cell(row, name_col).value
    }, cols


def _swap_switch_rows(path, name_a, name_b):
    wb = openpyxl.load_workbook(path)
    ws = wb["Switch Data"]
    rows, _ = _switch_data_row_indices(ws)
    row_a, row_b = rows[name_a], rows[name_b]
    for col in range(1, ws.max_column + 1):
        ws.cell(row_a, col).value, ws.cell(row_b, col).value = (
            ws.cell(row_b, col).value, ws.cell(row_a, col).value)
    wb.save(path)


def _set_oob_in(path, values):
    wb = openpyxl.load_workbook(path)
    ws = wb["Switch Data"]
    rows, cols = _switch_data_row_indices(ws)
    for name, value in values.items():
        ws.cell(rows[name], cols["oob in"]).value = value
    wb.save(path)


def _oob_svis(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    nodes = ep._parse_intake_nodes(wb)
    settings, _ = ep._parse_intake_settings(wb)
    version_images, air_subnet = ep._intake_air_block(wb)
    itl.add_legacy_views(wb, version_images, air_subnet)
    vlans = ep.parse_vlans(wb["VLANs & Profiles"])
    result = ep.get_oob_nodes_for_inventory(nodes, settings, vlans)
    return {node["name"]: node["svi_ip"] for node in result}


def _copied_sample(tmp_path, sample=SAMPLE_245800):
    tmp_path.mkdir(parents=True, exist_ok=True)
    dst = tmp_path / sample.name
    shutil.copy2(sample, dst)
    return dst


def _validate(path):
    from validate_excel import validate_excel

    return validate_excel(path)


def _rename_all(xlsx):
    """Rename every switch and non-Air host in place; return {old: new}."""
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    switches = ep._read_intake_node_rows(wb["Switch Data"], ep._INTAKE_SWITCH_FIELD_MAP)
    hosts = ep._read_intake_node_rows(wb["Host Data"], ep._INTAKE_HOST_FIELD_MAP)
    nodes = switches + [h for h in hosts if h.get("status") != "Air"]
    names = {n["name"]: f"dev{i:03d}x" for i, n in enumerate(nodes) if n.get("name")}
    wb = openpyxl.load_workbook(xlsx)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value in names:
                    cell.value = names[cell.value]
    wb.save(xlsx)
    return names


def _run_parser(root, arch, site):
    res, inv = isolated_tree.run_parser(root, arch, site)
    assert res.returncode == 0, (res.stdout + res.stderr)[-3000:]
    return inv


def _normalized(inv, back, site):
    rx = re.compile(r"\b(" + "|".join(map(re.escape, back)) + r")\b") if back else None
    out = {}
    for path in inv.rglob("*"):
        if not path.is_file():
            continue
        rel, text = path.relative_to(inv).as_posix(), path.read_text()
        if rx:
            rel = rx.sub(lambda m: back[m.group(1)], rel)
            text = rx.sub(lambda m: back[m.group(1)], text)
        out[rel] = [line for line in text.replace(site, "SITE").splitlines()
                    if "mac" not in line and "segment_id" not in line]
    return out


@pytest.fixture
def sites(request, tmp_path):
    """Two scratch sites of `request.param` in a private tree (ADR-0137)."""
    root = isolated_tree.parser_tree(tmp_path, with_data_models=True)
    return request.param, root, ("t112-orig", "t112-ren")


@pytest.mark.parametrize("sites", ARCHS, indirect=True)
def test_role_free_names_generate_the_same_inventory(sites):
    arch, root, (orig, ren) = sites
    isolated_tree.seed_site(root, arch, orig)
    names = _rename_all(isolated_tree.seed_site(root, arch, ren))

    a = _normalized(_run_parser(root, arch, orig), {}, orig)
    b_inv = _run_parser(root, arch, ren)
    b = _normalized(b_inv, {v: k for k, v in names.items()}, ren)

    assert sorted(a) == sorted(b)
    changed = [rel for rel in a if a[rel] != b[rel]]
    assert not changed, f"{arch}: renaming changed {changed[:5]}"
    for host_vars in b_inv.glob("host_vars/*.yml"):
        ids = re.findall(r"segment_id: (\d+)", host_vars.read_text())
        assert len(ids) == len(set(ids)), f"duplicate ESI in {host_vars.name}"


def test_shuffled_oob_switch_rows_move_svis_with_the_rows(tmp_path):
    """OOB SVIs follow Switch Data row order, never the name (ADR-0102)."""
    workbook = _copied_sample(tmp_path)
    expected = _oob_svis(workbook)
    _swap_switch_rows(workbook, "oob-switch-01", "oob-switch-02")

    actual = _oob_svis(workbook)

    assert actual["oob-switch-01"] == expected["oob-switch-02"]
    assert actual["oob-switch-02"] == expected["oob-switch-01"]


def test_shuffled_numbered_switches_keep_name_derived_indices(tmp_path):
    workbook = _copied_sample(tmp_path)
    wb = openpyxl.load_workbook(workbook, data_only=True)
    before = {n["name"]: n["index"] for n in ep._parse_intake_nodes(wb)
              if n.get("category") == "gl-plane1"}
    _swap_switch_rows(workbook, "gl-plane1-01", "gl-plane1-02")

    wb = openpyxl.load_workbook(workbook, data_only=True)
    after = {n["name"]: n["index"] for n in ep._parse_intake_nodes(wb)
             if n.get("category") == "gl-plane1"}

    assert after == before
    assert after["gl-plane1-01"] == 1
    assert after["gl-plane1-02"] == 2


def test_role_free_oob_rename_keeps_all_svis(tmp_path):
    workbook = _copied_sample(tmp_path)
    expected = _oob_svis(workbook)
    wb = openpyxl.load_workbook(workbook)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.value == "rack-oob-su-01-01":
                    cell.value = "roob-a"
    wb.save(workbook)

    actual = _oob_svis(workbook)

    expected["roob-a"] = expected.pop("rack-oob-su-01-01")
    assert actual == expected


def test_explicit_oob_in_overrides_allocation_and_is_skipped(tmp_path):
    workbook = _copied_sample(tmp_path)
    before = _oob_svis(workbook)
    first, second = list(before)[:2]
    claimed = before[second]
    _set_oob_in(workbook, {first: f"{claimed}/24"})

    actual = _oob_svis(workbook)

    assert actual[first] == claimed
    assert len(actual.values()) == len(set(actual.values()))
    assert actual[second] != claimed


def test_validator_rejects_duplicate_and_out_of_subnet_oob_in(tmp_path):
    duplicate = _copied_sample(tmp_path)
    svis = _oob_svis(duplicate)
    first, second = list(svis)[:2]
    _set_oob_in(duplicate, {first: svis[first], second: svis[first]})
    duplicate_result = _validate(duplicate)
    assert any("duplicate" in error.lower() or "collid" in error.lower()
               for error in duplicate_result.errors)
    assert any("'Switch Data'!" in error for error in duplicate_result.errors)

    outside = _copied_sample(tmp_path / "outside")
    _set_oob_in(outside, {first: "203.0.113.10"})
    outside_result = _validate(outside)
    assert any("outside the resolved OOB subnet" in error
               for error in outside_result.errors)
    assert any("'Switch Data'!" in error for error in outside_result.errors)

    invalid = _copied_sample(tmp_path / "invalid")
    _set_oob_in(invalid, {first: "not-an-ip"})
    invalid_result = _validate(invalid)
    assert any("not a valid IPv4 address" in error
               for error in invalid_result.errors)
    assert any("'Switch Data'!" in error for error in invalid_result.errors)


def test_validator_warns_when_core_row_has_oob_in(tmp_path):
    workbook = _copied_sample(tmp_path, SAMPLE_243200)
    wb = openpyxl.load_workbook(workbook, data_only=True)
    core = next(n["name"] for n in ep._parse_intake_nodes(wb)
                if n.get("category") == "core")
    _set_oob_in(workbook, {core: "192.0.2.10"})

    result = _validate(workbook)

    assert any("only used on oob-switch rows; ignored" in warning
               for warning in result.warnings)
    assert any("'Switch Data'!" in warning for warning in result.warnings)


def test_first_switch_of_kind_follows_function_for_renamed_pairs():
    got = ep._first_switch_of_kind(
        {"dc1-core-a": "core", "dc1-core-b": "core", "su-01-node-01": "gpu"},
        ("core", "csl", "cl"))
    assert got == {"core": {"dc1-core-a"}}


def test_first_switch_of_kind_keeps_the_01_member_for_shipped_names():
    got = ep._first_switch_of_kind({"csl-02": "csl", "csl-01": "csl"}, ("csl",))
    assert got == {"csl": {"csl-01"}}


def test_shipped_endpoint_names_keep_their_segment_ids():
    got = ep.assign_segment_esis(["su-01-node-06", "storage-02", "support-04"])
    assert got == {"su-01-node-06": 1006, "storage-02": 900002, "support-04": 800004}


def test_renamed_endpoints_get_unique_segment_ids_in_their_band():
    names = [f"host-{i}" for i in range(400)] + ["fs-a", "mgmt-a"]
    roles = {"fs-a": "storage", "mgmt-a": "support"}
    got = ep.assign_segment_esis(names, roles)
    assert len(set(got.values())) == len(names)
    assert got["host-0"] == 700001
    assert got["fs-a"] == 900001
    assert got["mgmt-a"] == 800001


def test_renamed_endpoint_does_not_take_a_shipped_id():
    got = ep.assign_segment_esis(["storage-01", "fs-b"], {"fs-b": "storage"})
    assert got == {"storage-01": 900001, "fs-b": 900002}


def test_second_endpoint_matching_a_shipped_id_gets_a_free_one():
    roles = {"storage-01-a": "storage", "storage-01-b": "storage"}
    got = ep.assign_segment_esis(["storage-01-a", "storage-01-b", "storage-02"], roles)
    assert got == {"storage-01-a": 900001, "storage-01-b": 900003, "storage-02": 900002}


def test_single_endpoint_segment_id_is_banded_not_hashed():
    assert ep.segment_esi_for_node("dc1-gpu-a") == 700001
    assert ep.segment_esi_for_node("fs-a", role="storage") == 900001
    assert ep.segment_esi_for_node("storage-02") == 900002
