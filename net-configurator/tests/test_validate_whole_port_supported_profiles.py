# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-197: a Breakout == 1 profile must match a supported whole-port profile.

`breakout == 1` used to skip the Port Profiles geometry gate on every switch, so
a whole-port profile with any Lanes/Speed validated. Supported: fabric ports
400G or 800G with 8 lanes, SN2201 uplinks 100G with 4 lanes (ADR-0133). The
error lists only those. A whole-port GPU Network profile is refused in every
reference form.
"""
import re
import sys
from pathlib import Path

import openpyxl
import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from validate_excel import (GPU_WHOLE_PORT_UNSUPPORTED_LINE,  # noqa: E402
                            WHOLE_PORT_SUPPORTED_LINE, ValidationResult,
                            validate_excel,
                            validate_whole_port_profile_modes)

SUPPORTED = ("* Supported whole-port profiles: fabric ports - 400G or 800G with "
             "8 lanes; SN2201 uplinks - 100G with 4 lanes.")

SHIPPED = Path(__file__).parent.parent / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"
PROFILE_HEADER = ["Profile", "Port Mode", "Native/Access VLAN", "Allowed VLANs",
                  "Untagged VLAN", "VRF", "LACP Bypass", "Speed", "Breakout", "Lanes"]
WM_HEADER = ["Display in Air", "System Name (A)", "Port (A)", "Port Side (A)",
             "System Name (B)", "Port (B)", "Port Side (B)", "Cable Split",
             "Network Profile"]


def _legacy_wb(speed, breakout, lanes, wires):
    wb = openpyxl.Workbook()
    vp = wb.active
    vp.title = "VLANs & Profiles"
    vp.append(["Port Profiles"])
    vp.append(PROFILE_HEADER)
    vp.append(["Uplink", "L3", None, None, None, "default", "No", speed, breakout, lanes])
    vp.append([None])
    wm = wb.create_sheet("Wire Map")
    wm.append(WM_HEADER)
    for a_name, a_port, b_name, b_port in wires:
        wm.append(["Yes", a_name, a_port, "NA", b_name, b_port, "NA", "NA", "Uplink"])
    return wb


def _run(speed, breakout, lanes, wires):
    result = ValidationResult()
    validate_whole_port_profile_modes(_legacy_wb(speed, breakout, lanes, wires), {}, result)
    return result


CORE = [("ext-storage-01", "eth1", "core-01", "swp62")]
OOB_UPLINK = [("ext-storage-01", "eth1", "oob-switch-01", "swp49")]


@pytest.mark.parametrize("speed,lanes,wires", [
    ("100G", 4, CORE),
    ("400G", 4, CORE),
    ("200G", 8, CORE),
    ("800G", 4, CORE),
    ("800G", 8, OOB_UPLINK),
])
def test_unsupported_whole_port_profile_is_error(speed, lanes, wires):
    result = _run(speed, 1, lanes, wires)
    assert len(result.errors) == 1, result.errors
    assert "Breakout 1" in result.errors[0] and SUPPORTED in result.errors[0]


def test_sn5600_400g_8_lane_whole_port_is_accepted():
    """8 x 50G lanes on an unsplit port is a documented SN5600/SN5610 mode and
    the generator now names the whole port swpN, so it must validate."""
    assert _run("400G", 1, 8, CORE).errors == []


def test_error_lists_only_the_supported_profiles_on_one_asterisked_line():
    assert WHOLE_PORT_SUPPORTED_LINE == SUPPORTED
    for speed, lanes, wires in [("200G", 8, CORE), ("400G", 4, CORE),
                                ("800G", 8, OOB_UPLINK)]:
        msg = _run(speed, 1, lanes, wires).errors[0]
        assert msg.splitlines()[-1].strip() == SUPPORTED
        assert sum(line.lstrip().startswith("*") for line in msg.splitlines()) == 1
        lowered = msg.lower()
        for banned in ("tool", "supports only", "nc-v10", "era-195", "establish",
                       "not supported", "unsupported", "cannot", "200g",
                       "lane(s)", "limitation"):
            assert banned not in lowered, (banned, msg)


@pytest.mark.parametrize("speed,lanes,wires", [
    ("800G", 8, CORE),
    ("400G", 8, CORE),        # 8 x 50G lanes, unsplit
    ("100G", 4, OOB_UPLINK),
    (None, None, CORE),       # blank Lanes/Speed: nothing authored to contradict
    ("800g", 8, CORE),        # parser ignores lowercase Speed; not compared
    ("100g", 8, CORE),        # likewise: no speed is rendered, so no contradiction
])
def test_whole_port_matching_serving_switch_table_is_ok(speed, lanes, wires):
    result = _run(speed, 1, lanes, wires)
    assert result.ok, result.errors


def test_error_names_the_serving_model_and_its_row():
    msg = _run("100G", 1, 4, CORE).errors[0]
    assert "Port Profiles row 3 ('Uplink')" in msg and "cabled to SN5600" in msg \
        and "core-01 swp62" in msg


def test_unrendered_edge_device_is_not_a_serving_switch():
    result = _run("100G", 1, 4, [("core-01", "swp62", "cust-net-edge-01", "swp1")])
    assert len(result.errors) == 1 and "SN5600" in result.errors[0]
    assert _run("100G", 1, 4, [("ext-storage-01", "eth1", "cust-net-edge-01", "swp1")]).ok


def test_each_switch_end_is_checked_against_its_own_model():
    """core <-> SN2201 uplink at 1x/4-lane/100G: right for the SN2201, not the SN5600."""
    errors = _run("100G", 1, 4, [("core-01", "swp63", "oob-switch-01", "swp49")]).errors
    assert len(errors) == 1 and "cabled to SN5600" in errors[0], errors


def test_sn2201_copper_port_has_no_breakout_table():
    assert _run("800G", 1, 8, [("ext-storage-01", "eth1", "oob-switch-01", "swp1")]).ok


def test_broken_out_profiles_are_left_to_the_geometry_gate():
    assert _run("100G", 4, 4, CORE).ok


def _whole_port_storage_uplink(tmp_path, speed, lanes):
    """Shipped 2-4-3-200 with Storage Uplink re-authored as a whole-port profile.

    Its six core sub-ports (swp62s0-s2 on each core) become whole ports
    swp62/swp58/swp61, all free on both cores (swp60 is not: swp59's 8x breakout
    disables it), so nothing else changes.
    """
    wb = openpyxl.load_workbook(SHIPPED)
    nd = wb["Network Data"]
    for r in range(1, nd.max_row + 1):
        if nd.cell(r, 1).value == "Storage Uplink":
            nd.cell(r, 8).value, nd.cell(r, 9).value, nd.cell(r, 10).value = speed, 1, lanes
    wm = wb["Wiremap"]
    col = {str(c.value).strip(): c.column for c in wm[2] if c.value}
    whole = {"swp62s0": "swp62", "swp62s1": "swp58", "swp62s2": "swp61"}
    rewired = 0
    for r in range(3, wm.max_row + 1):
        if wm.cell(r, col["Network Profile"]).value == "Storage Uplink":
            wm.cell(r, col["Port (Z)"]).value = whole[wm.cell(r, col["Port (Z)"]).value]
            wm.cell(r, col["Port Side (Z)"]).value = "NA"
            wm.cell(r, col["Cable Split (Z)"]).value = "NA"
            rewired += 1
    assert rewired == 6
    path = tmp_path / "2-4-3-200.xlsx"
    wb.save(path)
    return path


@pytest.mark.parametrize("speed,lanes", [("100G", 4), ("400G", 4)])
def test_workbook_with_unsupported_whole_port_profile_is_rejected(
        tmp_path, speed, lanes):
    result = validate_excel(_whole_port_storage_uplink(tmp_path, speed, lanes))
    assert [e for e in result.errors
            if "('Storage Uplink'): Breakout 1 profile cabled to SN5600" in e
            and e.endswith(SUPPORTED)], result.errors
    assert len(result.errors) == 1, result.errors


@pytest.mark.parametrize("speed", ["800G", "400G"])
def test_workbook_with_sn5600_whole_port_mode_on_core_validates(tmp_path, speed):
    result = validate_excel(_whole_port_storage_uplink(tmp_path, speed, 8))
    assert result.ok, result.errors


def test_parser_names_a_whole_port_swpN_not_a_subport():
    """excel_parser's twin of the template's expand_subports (EXIT neighbors)."""
    from excel_parser import _expand_subport_names
    assert _expand_subport_names({"ports": [62, 5], "breakout": 1,
                                  "port_overrides": {5: {"breakout": 2}}}) \
        == ["swp62", "swp5s0", "swp5s1"]


def _isl_parse(core01_ports, breakout, lanes):
    """parse_core_port_config on core-01 <-> core-02 ISL rows (legacy sheets)."""
    from excel_parser import parse_core_port_config
    wb = openpyxl.Workbook()
    wm = wb.active
    wm.title = "Wire Map"
    wm.append(["Display in Air", "System Role", "System Name", "NIC/Port",
               "Speed", "Description", "Network Profile", "Disabled by Neighbor",
               "Speed2", "Description2", "Switch Role", "Switch Name", "Switch Port"])
    for port in core01_ports:
        wm.append(["Yes", "core-01", "core-01", port, None, None, "ISL", None,
                   None, None, "core-02", "core-02", port])
    vp = wb.create_sheet("VLANs & Profiles")
    vp.append(["Port Profiles"])
    vp.append(PROFILE_HEADER)
    vp.append(["ISL", "L3", None, None, None, "default", "No", "800G" if breakout == 1
               else "400G", breakout, lanes])
    return parse_core_port_config(wm, vp, vlans=[])


def test_whole_port_isl_is_parsed_not_dropped():
    """A whole-port ISL authored swpN used to vanish from isl_interfaces with no
    error, so the config had no ISL speed, description or internal_isl neighbor."""
    isl = _isl_parse(["swp27", "swp37"], 1, 8).get("isl_interfaces")
    assert isl is not None
    assert (isl["ports"], isl["breakout"], isl["port_overrides"]) == ([27, 37], 1, {})


def test_split_isl_still_parses_its_subports():
    isl = _isl_parse(["swp27s0", "swp27s1"], 2, 4)["isl_interfaces"]
    assert (isl["ports"], isl["breakout"], isl["port_overrides"]) == ([27], 2, {})


# GPU references. excel_parser renders every "GPU Rail N" / "GPU Rail N Plane P"
# port with the GPU Network profile's Breakout/Lanes/Speed, so all three forms
# are checked as GPU Network, and no whole-port GPU Network is accepted: no
# architecture's GPU NIC uses one (ADR-0133).
GPU_FORMS = [("2-4-3-200", "GPU Network", 40),
             ("2-4-3-200", "GPU Rail 1", 40),
             ("2-4-5-800", "GPU Rail 1 Plane 1", 144)]
GPU_IDS = [form for _, form, _ in GPU_FORMS]
GPU_UNSUPPORTED = ("* A whole-port (Breakout 1) GPU Network profile is not supported "
                   "by the current ERA design. Use the Breakout, Lanes and Speed of "
                   "the architecture's GPU NIC (for example 400G, Breakout 2, Lanes 4).")


def _gpu_rail_workbook(tmp_path, arch, form, speed, breakout, lanes, whole=True):
    """A shipped intake workbook with GPU Network set to (speed, breakout, lanes).

    ``form`` "GPU Network" renames every per-rail GPU cable's Network Profile to
    GPU Network. With ``whole`` every per-rail GPU cable is moved to a whole
    port: sub-port s0 keeps its parent, s1 takes a spare port with no used
    neighbour.
    """
    wb = openpyxl.load_workbook(SHIPPED.parents[2] / arch / "default" / f"{arch}.xlsx")
    nd = wb["Network Data"]
    for r in range(1, nd.max_row + 1):
        if nd.cell(r, 1).value == "GPU Network":
            nd.cell(r, 8).value, nd.cell(r, 9).value, nd.cell(r, 10).value = speed, breakout, lanes
    wm = wb["Wiremap"]
    col = {str(c.value).strip(): c.column for c in wm[2] if c.value}
    rows = [r for r in range(3, wm.max_row + 1)
            if str(wm.cell(r, col["Network Profile"]).value).startswith("GPU Rail ")]
    if form == "GPU Network":
        for r in rows:
            wm.cell(r, col["Network Profile"]).value = form
    assert form in {wm.cell(r, col["Network Profile"]).value for r in rows}
    if whole:
        used = {}
        for r in range(3, wm.max_row + 1):
            for name, port in (("System Name (A)", "Port (A)"), ("System Name (Z)", "Port (Z)")):
                m = re.match(r"^swp(\d+)", str(wm.cell(r, col[port]).value or ""))
                if m:
                    used.setdefault(wm.cell(r, col[name]).value, set()).add(int(m.group(1)))
        spare = {sw: [p for p in range(1, 65) if not {p - 1, p, p + 1} & u]
                 for sw, u in used.items()}
        for r in rows:
            m = re.match(r"^swp(\d+)s([01])$", wm.cell(r, col["Port (Z)"]).value)
            port = m.group(1) if m.group(2) == "0" \
                else spare[wm.cell(r, col["System Name (Z)"]).value].pop(0)
            wm.cell(r, col["Port (Z)"]).value = f"swp{port}"
            wm.cell(r, col["Port Side (Z)"]).value = "NA"
            wm.cell(r, col["Cable Split (Z)"]).value = "NA"
    path = tmp_path / f"{arch}.xlsx"
    wb.save(path)
    return path


@pytest.mark.parametrize("speed,lanes", [("800G", 8), ("400G", 8), ("200G", 8),
                                         ("100G", 4), ("400G", 4), ("800G", 4)])
@pytest.mark.parametrize("arch,form,ports", GPU_FORMS, ids=GPU_IDS)
def test_whole_port_gpu_profile_is_rejected(tmp_path, arch, form, ports, speed, lanes):
    """Including 800G/400G on 8 lanes, which stay supported for other profiles."""
    result = validate_excel(_gpu_rail_workbook(tmp_path, arch, form, speed, 1, lanes))
    assert len(result.errors) == 1, result.errors
    assert (f"('GPU Network'): Breakout 1 profile cabled to SN5600 ({ports} port(s)"
            in result.errors[0]) and result.errors[0].endswith(GPU_UNSUPPORTED), result.errors
    assert SUPPORTED not in result.errors[0]


def test_gpu_rejection_does_not_claim_hardware_impossibility():
    assert GPU_WHOLE_PORT_UNSUPPORTED_LINE == GPU_UNSUPPORTED
    text = GPU_WHOLE_PORT_UNSUPPORTED_LINE.lower()
    assert "current era design" in text
    assert not any(w in text for w in ("impossible", "cannot", "hardware", "limitation"))


@pytest.mark.parametrize("speed,breakout,lanes", [("400G", 2, 4), ("200G", 4, 2)])
@pytest.mark.parametrize("arch,form,ports", GPU_FORMS, ids=GPU_IDS)
def test_split_gpu_profile_validates(tmp_path, arch, form, ports, speed, breakout, lanes):
    result = validate_excel(
        _gpu_rail_workbook(tmp_path, arch, form, speed, breakout, lanes, whole=False))
    assert result.ok, result.errors


@pytest.mark.parametrize("arch,form,ports", GPU_FORMS, ids=GPU_IDS)
def test_whole_port_gpu_network_on_rail_subports_is_rejected(tmp_path, arch, form, ports):
    """The sub-port-fit check resolves rails the same way: s1 of a 1x port does
    not exist, whatever the rail's own Port Profiles row says."""
    result = validate_excel(_gpu_rail_workbook(tmp_path, arch, form, "800G", 1, 8, whole=False))
    fit = [e for e in result.errors if "Claimed by: GPU Network (1x)" in e]
    assert len(fit) == ports // 2, result.errors
    assert [e for e in result.errors if e not in fit] == [
        e for e in result.errors if e.endswith(GPU_UNSUPPORTED)], result.errors
    assert len(result.errors) == ports // 2 + 1, result.errors


@pytest.mark.parametrize("form", ["GPU Rail 1", "GPU Rail 1 Plane 1", "gpu_rail_1"])
def test_rail_reference_resolves_to_gpu_network_profile(form):
    from validate_excel import _effective_port_profile
    assert _effective_port_profile(form, {"GPU Network", form}) == "GPU Network"
    assert _effective_port_profile(form, set()) == "GPU Network"
    assert _effective_port_profile(form, {form}) == form
    assert _effective_port_profile("Storage Uplink", {"GPU Network"}) == "Storage Uplink"
