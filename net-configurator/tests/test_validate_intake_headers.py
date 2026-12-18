# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A renamed or deleted required intake column the adapter reads is an error.

`intake_to_legacy` copies a column only when its header is found, so a
renamed `Loopback IP` used to blank every loopback (and drop the EVPN overlay
peers), a renamed `Port Disabled` brought disabled ports up, and so on --
all with a passing validation. A documented-optional column (`Port
Disabled`, ADR-0143) only warns when absent, so nc-v8 workbooks without it
still pass; a populated column that is recognizably a renamed `Port Disabled`
is an error.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402,F401  (puts scripts/ on sys.path)
import intake_reader  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
VALIDATE = REPO / "scripts" / "validate_excel.py"
BASE = REPO / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"

pytestmark = pytest.mark.skipif(not BASE.exists(), reason="2-4-3-200 default workbook not present")


def _validate_with_header(tmp_path, sheet, old, new):
    xlsx = tmp_path / BASE.name
    shutil.copy(BASE, xlsx)
    wb = openpyxl.load_workbook(xlsx)
    ws = wb[sheet]
    row = intake_reader.header_row(ws)
    for c in range(1, ws.max_column + 1):
        if ws.cell(row, c).value == old:
            ws.cell(row, c).value = new
            break
    else:
        raise AssertionError(f"{old!r} not in {sheet} header")
    wb.save(xlsx)
    proc = subprocess.run([sys.executable, str(VALIDATE), str(xlsx)],
                          capture_output=True, text=True, timeout=300)
    return proc.returncode, proc.stdout + proc.stderr


@pytest.mark.parametrize("sheet,old,new", [
    ("Switch Data", "Loopback IP", "Loopback"),
    ("Switch Data", "ZTP MAC Address", "ZTP MAC"),
    ("Switch Data", "Mgmt Gateway", "Mgmt GW"),
    ("Network Data", "Gateway Addr", "Gateway Address"),
    ("Host Data", "Mac Address", "MAC"),
])
def test_renamed_intake_column_is_error(tmp_path, sheet, old, new):
    rc, out = _validate_with_header(tmp_path, sheet, old, new)
    assert rc == 1, out[-2000:]
    assert f"{sheet}: required column '{old.lower()}' is missing" in out


def test_shipped_headers_accepted(tmp_path):
    rc, out = _validate_with_header(tmp_path, "Wiremap", "Cable SKU", "Cable SKU")
    assert rc == 0, out[-2000:]


def _validate_wiremap(tmp_path, edit):
    xlsx = tmp_path / BASE.name
    shutil.copy(BASE, xlsx)
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Wiremap"]
    edit(ws, intake_reader.header_row(ws), intake_reader.column_map(ws))
    wb.save(xlsx)
    proc = subprocess.run([sys.executable, str(VALIDATE), str(xlsx)],
                          capture_output=True, text=True, timeout=300)
    return proc.returncode, proc.stdout + proc.stderr


def _row(ws, cols, name, port):
    for r in range(intake_reader.header_row(ws) + 1, ws.max_row + 1):
        for side in ("a", "z"):
            if (ws.cell(r, cols[f"system name ({side})"]).value == name
                    and ws.cell(r, cols[f"port ({side})"]).value == port):
                return r
    raise AssertionError(f"no Wiremap row {name} {port}")


@pytest.mark.parametrize("new", ["Disabled", "Port Disable", "port_disabled?",
                                 "Port Disbaled", "Disable Port",
                                 "Disabled Port"])
def test_renamed_port_disabled_column_is_error(tmp_path, new):
    # The H6 reproduction: core-01 swp9s0 set to Yes, header renamed. Read
    # as an absent column, the port would be configured up.
    def edit(ws, hr, cols):
        c = cols["port disabled"]
        ws.cell(_row(ws, cols, "core-01", "swp9s0"), c).value = "Yes"
        ws.cell(hr, c).value = new
    rc, out = _validate_wiremap(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert f"Wiremap: column '{new}'" in out
    assert "looks like a renamed 'Port Disabled' column" in out
    assert ("If this column is the Port Disabled column, rename it to "
            "'Port Disabled'; otherwise rename this column." in out)


def test_workbook_without_port_disabled_column_accepted(tmp_path):
    def edit(ws, hr, cols):
        ws.delete_cols(cols["port disabled"])
    rc, out = _validate_wiremap(tmp_path, edit)
    assert rc == 0, out[-2000:]
    assert "Wiremap: optional column 'port disabled' is not in header row" in out


@pytest.mark.parametrize("header, value", [
    ("Cable Label", "C-0001"),
    ("Patched", "Yes"),
    ("Disabled Reason", "RMA pending"),
    ("Disabled Reason", "Yes"),
    ("Disable LLDP", "Yes"),
    ("Disable LLDP", "No"),
    ("Disabled", "RMA pending"),
])
def test_unrelated_custom_column_accepted(tmp_path, header, value):
    # No Port Disabled column, plus a populated custom one: still accepted.
    def edit(ws, hr, cols):
        c = cols["port disabled"]
        ws.cell(hr, c).value = header
        for r in range(hr + 1, ws.max_row + 1):
            ws.cell(r, c).value = None
        ws.cell(_row(ws, cols, "core-01", "swp9s0"), c).value = value
    rc, out = _validate_wiremap(tmp_path, edit)
    assert rc == 0, out[-2000:]
    assert "renamed 'Port Disabled'" not in out


def test_renamed_blank_port_disabled_column_warns(tmp_path):
    # Blank cells disable nothing, so a renamed empty column only warns.
    def edit(ws, hr, cols):
        ws.cell(hr, cols["port disabled"]).value = "Disabled"
    rc, out = _validate_wiremap(tmp_path, edit)
    assert rc == 0, out[-2000:]
    assert "Wiremap: optional column 'port disabled' is not in header row" in out
    assert "renamed 'Port Disabled'" not in out
