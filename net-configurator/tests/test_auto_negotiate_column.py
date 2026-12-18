# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-58: `link auto-negotiate` must be expressible in the Port Profiles sheet.

Production disables auto-negotiation on data sub-ports — 35-96 stanzas per
switch, ~28% of the entire residual on one capture, and on one GPU leaf
`link speed` + `link auto-negotiate` together account for 192 of 300 misses.
We had no Port Profiles column, no Settings field, and no template emitted it.

The defect is that it was UNREPRESENTABLE, not that it was unset. The OEM
reference configs carry NO `link auto-negotiate` at all, so defaulting a value
would diverge from the endorsed design; the shipped models therefore leave the
column blank and nothing is emitted. These tests pin both halves: silent by
default, and actually emitted when an operator fills the column in.
"""
import re
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402
import isolated_tree  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ARCHS = ["2-4-3-200", "2-4-5-800", "2-8-5-200",
         "2-8-9-400", "2-8-9-400-SP", "2-8-9-800"]


def _profile_header(xlsx):
    wb = openpyxl.load_workbook(xlsx)
    ws, _cols, first = workbook_access.section_table(
        wb, "Network Data", "Port Profiles")
    return first - 1, [ws.cell(first - 1, c).value for c in range(1, 12)]


@pytest.mark.parametrize("arch", ARCHS)
def test_workbook_exposes_the_auto_negotiate_column(arch):
    """The column must exist so the attribute can be expressed at all."""
    xlsx = NC / "input" / arch / "default" / f"{arch}.xlsx"
    if not xlsx.exists():
        pytest.skip(f"no default workbook for {arch}")
    _, header = _profile_header(xlsx)
    assert header and header[10] == "Auto-Negotiate", (
        f"{arch}: Port Profiles has no Auto-Negotiate column (header={header})")


@pytest.mark.parametrize("arch", ARCHS)
def test_column_is_appended_not_inserted(arch):
    """Columns 1-10 must keep their positions.

    excel_parser reads LACP Bypass / Speed / Breakout / Lanes at fixed indices
    7-10. Inserting a column instead of appending would shift them — the exact
    failure mode ERA-81 records for the Nodes sheet.
    """
    xlsx = NC / "input" / arch / "default" / f"{arch}.xlsx"
    if not xlsx.exists():
        pytest.skip(f"no default workbook for {arch}")
    _, header = _profile_header(xlsx)
    assert header[:10] == [
        "Profile", "Port Mode", "Native/Access VLAN", "Allowed VLANs",
        "Untagged VLAN", "VRF", "LACP Bypass", "Speed", "Breakout", "Lanes",
    ], f"{arch}: Port Profiles columns 1-10 moved: {header[:10]}"


@pytest.mark.parametrize("arch", ARCHS)
def test_shipped_workbooks_emit_no_auto_negotiate(arch):
    """Blank by default: the OEM reference carries no `link auto-negotiate`."""
    d = NC / "output" / arch / "default" / "configs"
    if not d.is_dir():
        pytest.skip(f"no generated configs for {arch}")
    offenders = [p.name for p in d.glob("*-config.sh")
                 if "auto-negotiate" in p.read_text()]
    assert not offenders, (
        f"{arch}: emitted auto-negotiate with a blank column: {offenders}")


# Every accepted workbook value and the NVUE value it must render as. NVUE
# 5.18.3 takes only `enabled`/`disabled`: on Air it rejected the emitted
# `link auto-negotiate off` with "'off' is not one of ['enabled',
# 'disabled']" and era-apply still exited 0 (ERA-202).
ACCEPTED = {"disabled": "disabled", "enabled": "enabled", "on": "enabled",
            "off": "disabled", "Off": "disabled", "ON": "enabled",
            " Disabled ": "disabled"}
NVUE_VALUES = {"enabled", "disabled"}


@pytest.mark.parametrize("value", ["off", "on"])
def test_setting_the_column_emits_the_stanza(tmp_path, value):
    """End to end: fill the column in and the config must carry it, as the
    NVUE value.

    Without this the column would be decorative — present in the sheet, read by
    nothing, which is precisely the state ERA-55 found the Speed column in.
    """
    arch = "2-4-3-200"
    src = NC / "input" / arch / "default" / f"{arch}.xlsx"
    if not src.exists():
        pytest.skip(f"no default workbook for {arch}")
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, arch)
    xlsx = dst / "input" / arch / "default" / f"{arch}.xlsx"

    wb = openpyxl.load_workbook(xlsx)
    ws, cols, r = workbook_access.port_profile_row(wb, "CPU/In-Band Network")
    ws.cell(r, cols["auto-negotiate"]).value = value
    wb.save(xlsx)

    r = subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", arch,
         "--site", "default", "--skip-validate"],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, f"parser failed:\n{r.stderr[-2000:]}"

    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{arch}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{arch}/default/configs"],
        cwd=dst, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"

    cfg = (dst / "output" / arch / "default" / "configs" / "core-01-config.sh").read_text()
    emitted = re.findall(r"link auto-negotiate (\S+)", cfg)
    assert emitted == [ACCEPTED[value]], (
        f"{value!r} must render once as {ACCEPTED[value]!r}, got {emitted}")
    m = re.search(r"nv set interface (\S+) link auto-negotiate ", cfg)
    assert m, "Auto-Negotiate was set in the sheet but no stanza was emitted"
    assert "s" in m.group(1), (
        f"auto-negotiate should name sub-ports, got {m.group(1)}")


# --- injection safety -------------------------------------------------------
# The Auto-Negotiate cell renders UNQUOTED into a root-executed switch config.
# SHELL_INJECTION_PRONE_KEYS guards the Settings sheet only, so Port Profiles
# cells need their own protection. Both layers are asserted: validate_excel
# refuses the workbook, and the parser refuses the value even when validation
# is skipped.

_INJECTION = "disabled; touch /tmp/era_pwned_autoneg"


def _workbook_with_autoneg(tmp_path, value):
    arch = "2-4-3-200"
    src = NC / "input" / arch / "default" / f"{arch}.xlsx"
    if not src.exists():
        pytest.skip(f"no default workbook for {arch}")
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, arch)
    xlsx = dst / "input" / arch / "default" / f"{arch}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    ws, cols, r = workbook_access.port_profile_row(wb, "CPU/In-Band Network")
    ws.cell(r, cols["auto-negotiate"]).value = value
    wb.save(xlsx)
    return dst, arch, xlsx


def test_validate_excel_rejects_shell_metacharacters_in_auto_negotiate(tmp_path):
    dst, arch, xlsx = _workbook_with_autoneg(tmp_path, _INJECTION)
    r = subprocess.run(
        [sys.executable, "scripts/validate_excel.py", str(xlsx)],
        cwd=dst, capture_output=True, text=True)
    out = r.stdout + r.stderr
    assert r.returncode != 0, "workbook with an injected Auto-Negotiate value validated cleanly"
    assert "command injection" in out, out[-800:]


def test_parser_refuses_non_whitelisted_auto_negotiate(tmp_path):
    """Defence in depth: --skip-validate must not be a way around it."""
    dst, arch, xlsx = _workbook_with_autoneg(tmp_path, _INJECTION)
    r = subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", arch,
         "--site", "default", "--skip-validate"],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0
    core = yaml.safe_load(
        (dst / "output" / arch / "default" / "inventory" / "group_vars" / "core.yml").read_text())
    got = (core.get("network_roles") or {}).get("cpu", {}).get("auto_negotiate")
    assert got is None, f"injected value survived parsing as {got!r}"


@pytest.mark.parametrize("value", sorted(ACCEPTED))
def test_legitimate_auto_negotiate_values_still_accepted(tmp_path, value):
    """The whitelist must not be so tight it breaks the feature, and every
    accepted value parses to the value NVUE accepts, never to `on`/`off`."""
    dst, arch, xlsx = _workbook_with_autoneg(tmp_path, value)
    subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", arch,
         "--site", "default", "--skip-validate"],
        cwd=dst, capture_output=True, text=True, check=True)
    core = yaml.safe_load(
        (dst / "output" / arch / "default" / "inventory" / "group_vars" / "core.yml").read_text())
    got = (core.get("network_roles") or {}).get("cpu", {}).get("auto_negotiate")
    assert got == ACCEPTED[value], f"{value!r} parsed to {got!r}"
    assert got in NVUE_VALUES


@pytest.mark.parametrize("value", sorted(ACCEPTED))
def test_validate_excel_accepts_every_accepted_value(tmp_path, value):
    dst, arch, xlsx = _workbook_with_autoneg(tmp_path, value)
    r = subprocess.run(
        [sys.executable, "scripts/validate_excel.py", str(xlsx)],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-1500:]


@pytest.mark.parametrize("value", ["auto", "yes", "no", "true", "0", "disable", "100G"])
def test_validate_excel_rejects_an_unmappable_auto_negotiate(tmp_path, value):
    """A value with no NVUE meaning is refused at validate time; before, it
    validated and the parser then dropped it with only a warning."""
    dst, arch, xlsx = _workbook_with_autoneg(tmp_path, value)
    r = subprocess.run(
        [sys.executable, "scripts/validate_excel.py", str(xlsx)],
        cwd=dst, capture_output=True, text=True)
    out = r.stdout + r.stderr
    assert r.returncode != 0, f"Auto-Negotiate {value!r} validated cleanly"
    assert f"Auto-Negotiate {value!r} of profile 'CPU/In-Band Network' is not recognized" in out, out[-1500:]
