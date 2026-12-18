# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-192 / ADR-0150 decisions 2, 3 and 5: validate-excel gates `inference_only_enabled`.

- the value is Yes/No (ADR-0121 rule 3); missing or blank = No (rule 4);
- `Yes` only on an ERA-00017 `NA` arch, and an `NA` arch must say `Yes`;
- `Yes` with any E/W switch, GPU NIC Wire Map row or GPU VLAN is an error.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import validate_excel as ve  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
VALIDATOR = REPO / "scripts" / "validate_excel.py"
BOOK = REPO / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"
NA_ARCHS = ("2-2-1-NA", "2-4-1-NA", "2-8-1-NA")
KEY = "inference_only_enabled"

CLEAN_NODES = [{"function": "core", "name": "core-01"}, {"function": "oob-switch", "name": "oob-switch-01"},
               {"function": "gpu-server", "name": "gpu-01"}]
CLEAN_VLANS = [{"id": 200, "name": "OOB", "vrf": "OOB"}, {"id": 300, "name": "CPU/In-Band", "vrf": "INBAND"}]


def _wiremap(*profiles):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Wire Map"
    ws.append(["System Name", "NIC Port", "Network Profile", "Switch Name", "Switch Port"])
    for i, profile in enumerate(profiles):
        ws.append(["gpu-01", f"eth{i}", profile, "core-01", f"swp{i + 1}"])
    return wb


def _errors(settings, nodes=CLEAN_NODES, vlans=CLEAN_VLANS, wb=None):
    result = ve.ValidationResult()
    ve.validate_inference_only(wb or _wiremap("CPU/In-Band Network", "OOB / IPMI"), settings, nodes, vlans, result)
    return [str(e) for e in result.errors]


@pytest.mark.parametrize("arch", NA_ARCHS)
@pytest.mark.parametrize("value", ("Yes", "yes", "TRUE", "1"))
def test_na_arch_with_yes_and_no_ew_is_clean(arch, value):
    assert _errors({"architecture": arch, KEY: value}) == []


@pytest.mark.parametrize("arch", ("2-4-3-200", "2-8-9-800", "2-8-9-400-SP"))
@pytest.mark.parametrize("value", (None, "", "No", "false"))
def test_numeric_b_arch_with_the_feature_off_is_clean(arch, value):
    settings = {"architecture": arch} if value is None else {"architecture": arch, KEY: value}
    assert _errors(settings) == []


@pytest.mark.parametrize("arch", ("2-4-3-200", "2-8-9-800", "2-8-9-400-SP"))
def test_yes_on_a_numeric_b_arch_is_an_error(arch):
    errs = _errors({"architecture": arch, KEY: "Yes"})
    assert any(KEY in e and arch in e and "NA" in e for e in errs), errs


@pytest.mark.parametrize("arch", NA_ARCHS)
@pytest.mark.parametrize("value", (None, "", "No", "0"))
def test_na_arch_without_yes_is_an_error(arch, value):
    settings = {"architecture": arch} if value is None else {"architecture": arch, KEY: value}
    errs = _errors(settings)
    assert any(KEY in e and arch in e for e in errs), errs


@pytest.mark.parametrize("value", ("maybe", "Y", "on", "2"))
def test_a_non_yes_no_value_is_an_error(value):
    errs = _errors({"architecture": "2-4-1-NA", KEY: value})
    assert any(KEY in e and repr(value) in e for e in errs), errs


@pytest.mark.parametrize("function,name", (("gsl", "gsl-01"), ("gl", "gl-01"), ("gs", "gs-01"),
                                           ("gsl_plane1", "gsl-p1-01"),
                                           # canonical roles (excel_parser.CANONICAL_ROLES)
                                           ("gl-plane1", "gl-plane1-01"), ("gl-plane2", "gl-plane2-01"),
                                           ("gs-plane1", "gs-plane1-01"), ("gs-plane2", "gs-plane2-01"),
                                           ("gsl-plane1", "gsl-plane1-01"), ("gsl-plane2", "gsl-plane2-01"),
                                           # blank Function: hostname fallback (canonical_category)
                                           ("", "gl-plane1-01"), ("", "gs-plane2-01"), ("", "gsl-01")))
def test_yes_with_an_ew_switch_is_an_error(function, name):
    errs = _errors({"architecture": "2-4-1-NA", KEY: "Yes"},
                   nodes=CLEAN_NODES + [{"function": function, "name": name}])
    assert any(KEY in e and name in e for e in errs), errs


@pytest.mark.parametrize("profile", ("GPU Rail 0", "GPU Network", "gpu_rail1_plane2", "Custom GPU Network"))
def test_yes_with_a_gpu_wiremap_row_is_an_error(profile):
    errs = _errors({"architecture": "2-4-1-NA", KEY: "Yes"}, wb=_wiremap("CPU/In-Band Network", profile))
    assert any(KEY in e and profile in e for e in errs), errs


@pytest.mark.parametrize("vlan", ({"id": 900, "name": "gpu_rail0", "vrf": "GPU"},
                                  {"id": 950, "name": "gpu", "vrf": "INBAND"},
                                  {"id": 960, "name": "compute", "vrf": "GPU"},
                                  {"id": 970, "name": "Custom GPU VLAN", "vrf": "INBAND"}))
def test_yes_with_a_gpu_vlan_is_an_error(vlan):
    errs = _errors({"architecture": "2-4-1-NA", KEY: "Yes"}, vlans=CLEAN_VLANS + [vlan])
    assert any(KEY in e and str(vlan["id"]) in e for e in errs), errs


def test_the_na_archs_may_carry_a_core_and_the_key_is_known():
    assert set(NA_ARCHS) <= ve.ARCH_RESTRICTED_FUNCTIONS["core"]
    assert KEY in ve.OPTIONAL_SETTINGS_KEYS


def _with_deployment_row(tmp_path, value):
    dst = tmp_path / BOOK.name
    shutil.copy2(BOOK, dst)
    wb = openpyxl.load_workbook(dst)
    wb["Deployment"].append([KEY, value])
    wb.save(dst)
    p = subprocess.run([sys.executable, str(VALIDATOR), str(dst)],
                       capture_output=True, text=True, cwd=str(REPO))
    return p.returncode, p.stdout + p.stderr


def test_shipped_2_4_3_200_with_yes_fails_validation(tmp_path):
    rc, out = _with_deployment_row(tmp_path, "Yes")
    assert rc != 0, out
    assert f"{KEY}=Yes" in out and "2-4-3-200" in out, out


def test_gpu_rows_are_classified_by_the_parsers_own_rule():
    """One rule: a profile is GPU traffic exactly when the parser routes it to the GPU role."""
    import excel_parser
    assert ve._classify_node_profile is excel_parser._classify_node_profile
    for profile in ("Custom GPU Network", "CPU/In-Band Network", "Storage Network", "OOB / IPMI"):
        errs = _errors({"architecture": "2-4-1-NA", KEY: "Yes"}, wb=_wiremap(profile))
        assert any(profile in e for e in errs) == (excel_parser._classify_node_profile(profile) == "gpu"), (profile, errs)


@pytest.mark.parametrize("function,name", (("cl", "cl-01"), ("cs", "cs-01"), ("csl", "csl-01"),
                                           ("", "core-02"), ("", "csl-01"), ("oob-switch", "oob-switch-02")))
def test_yes_with_only_n_s_switches_has_no_ew_error(function, name):
    errs = _errors({"architecture": "2-4-1-NA", KEY: "Yes"},
                   nodes=CLEAN_NODES + [{"function": function, "name": name}])
    assert not any("E/W switch" in e for e in errs), errs


@pytest.mark.parametrize("arch,allowed", [("2-2-1-NA", True), ("2-4-3-200", False)])
def test_zero_ew_tiers_only_for_absent_fabric(arch, allowed):
    ws = openpyxl.Workbook().active
    ws.append(["architecture", arch])
    ws.append(["ew_tiers", 0])
    result = ve.ValidationResult()
    ve.validate_settings(ws, result)
    assert any("ew_tiers" in error for error in result.errors) == (not allowed)
