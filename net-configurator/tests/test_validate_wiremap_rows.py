# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Wiremap rows that generate would silently drop are validation errors.

Each defect below used to pass validate-excel while generate dropped the
cable from the switch config:
  - a merged cell below the header (only the top row keeps its value);
  - a bare-number switch port (`49` instead of `swp49`);
  - a blank Network Profile on a switch row.

Real external peers (`cust-net-edge-NN`, `ext-*`) are cabled rows too.

Rows that generate already handles stay accepted: host ports, uncabled
(NA / SPARE peer) rows, Unused/Disabled-profile rows, merges whose only read
cell is the top-left one, and merges on rows without cable data.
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


def _find_row(ws, cols, a, z):
    for r in range(intake_reader.header_row(ws) + 1, ws.max_row + 1):
        if (str(ws.cell(r, cols["system name (a)"]).value or "").startswith(a)
                and str(ws.cell(r, cols["system name (z)"]).value or "").startswith(z)):
            return r
    raise AssertionError(f"no Wiremap row {a} -> {z}")


def _validate(tmp_path, edit):
    xlsx = tmp_path / BASE.name
    shutil.copy(BASE, xlsx)
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Wiremap"]
    edit(ws, intake_reader.column_map(ws))
    wb.save(xlsx)
    proc = subprocess.run([sys.executable, str(VALIDATE), str(xlsx)],
                          capture_output=True, text=True, timeout=300)
    return proc.returncode, proc.stdout + proc.stderr


def test_merged_cell_is_error(tmp_path):
    def edit(ws, cols):
        r = _find_row(ws, cols, "cust-net-edge-01", "core-01")
        c = cols["system name (z)"]
        ws.merge_cells(start_row=r, start_column=c, end_row=r + 3, end_column=c)
    rc, out = _validate(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert "is merged" in out and "Unmerge it and repeat the value" in out


def test_bare_number_switch_port_is_error(tmp_path):
    def edit(ws, cols):
        ws.cell(_find_row(ws, cols, "oob-switch-01", "core-01"), cols["port (a)"]).value = 49
    rc, out = _validate(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert "Port (A) '49' on switch oob-switch-01 is a bare number; write it as 'swp49'" in out


def test_blank_profile_on_switch_row_is_error(tmp_path):
    def edit(ws, cols):
        ws.cell(_find_row(ws, cols, "core-01", "core-02"), cols["network profile"]).value = None
    rc, out = _validate(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert "Network Profile is blank on core-01" in out


@pytest.mark.parametrize("a, z, vals, expect", [
    ("cust-net-edge-01", "core-01", {"network profile": None},
     "Network Profile is blank on cust-net-edge-01 swp1 -> core-01 swp64s0"),
    ("ext-storage-01", "core-01", {"network profile": None},
     "Network Profile is blank on ext-storage-01 eth1 -> core-01 swp62s0"),
    ("cust-net-edge-01", "core-01", {"port (z)": 64},
     "Port (Z) '64' on switch core-01 is a bare number; write it as 'swp64'"),
])
def test_external_uplink_rows_are_checked(tmp_path, a, z, vals, expect):
    def edit(ws, cols):
        _set(ws, cols, _find_row(ws, cols, a, z), vals)
    rc, out = _validate(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert expect in out


def test_single_row_merge_over_read_columns_is_error(tmp_path):
    def edit(ws, cols):
        r = _find_row(ws, cols, "core-01", "core-02")
        ws.merge_cells(start_row=r, start_column=cols["system name (z)"],
                       end_row=r, end_column=cols["port (z)"])
    rc, out = _validate(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert "is merged across columns" in out and "'Port (Z)'" in out


@pytest.mark.parametrize("profile", ["Unused", "Disabled"])
def test_bare_switch_port_shown_in_air_is_error(tmp_path, profile):
    # The Air link builder takes a switch port verbatim on any enabled
    # Display in Air row, whatever the profile.
    def edit(ws, cols):
        _set(ws, cols, _find_row(ws, cols, "oob-switch-01", "core-01"),
             {"port (a)": 49, "network profile": profile,
              "display in air": "Yes", "port disabled": "No"})
    rc, out = _validate(tmp_path, edit)
    assert rc == 1, out[-2000:]
    assert "Port (A) '49' on switch oob-switch-01 is a bare number" in out


def test_bare_number_host_port_still_accepted(tmp_path):
    def edit(ws, cols):
        ws.cell(_find_row(ws, cols, "su-01-node-01", "oob-switch-01"), cols["port (a)"]).value = 1
    rc, out = _validate(tmp_path, edit)
    assert rc == 0, out[-2000:]


def _set(ws, cols, r, vals):
    for key, v in vals.items():
        ws.cell(r, cols[key]).value = v


@pytest.mark.parametrize("edit_name, a, z, vals", [
    ("unused profile, bare switch port, not in Air", "oob-switch-01", "core-01",
     {"port (a)": 49, "network profile": "Unused", "display in air": "No"}),
    ("disabled profile, bare switch port, not in Air", "oob-switch-01", "core-01",
     {"port (a)": 49, "network profile": "Disabled", "display in air": "No"}),
    ("NA peer, blank profile", "core-01", "core-02",
     {"system name (z)": "NA", "port (z)": "NA", "network profile": None}),
    ("SPARE peer, blank profile", "core-01", "core-02",
     {"system name (z)": "SPARE", "port (z)": "SPARE", "network profile": None}),
    ("A-only NA peer, bare switch port", "oob-switch-01", "core-01",
     {"port (a)": 49, "system name (z)": "NA", "port (z)": "NA", "port disabled": None}),
])
def test_uncabled_or_skipped_rows_still_accepted(tmp_path, edit_name, a, z, vals):
    def edit(ws, cols):
        _set(ws, cols, _find_row(ws, cols, a, z), vals)
    rc, out = _validate(tmp_path, edit)
    assert rc == 0, f"{edit_name}: {out[-2000:]}"


def test_single_row_and_unread_column_merges_still_accepted(tmp_path):
    def edit(ws, cols):
        r = intake_reader.header_row(ws) + 1
        c = cols["cable length (m)"]
        ws.merge_cells(start_row=r, start_column=c, end_row=r, end_column=c + 1)
        ws.merge_cells(start_row=r + 1, start_column=c, end_row=r + 4, end_column=c)
        p = cols["network profile"]
        ws.merge_cells(start_row=r + 5, start_column=p, end_row=r + 5, end_column=p + 1)
        last = ws.max_row + 2
        ws.merge_cells(start_row=last, start_column=1, end_row=last, end_column=5)
    rc, out = _validate(tmp_path, edit)
    assert rc == 0, out[-2000:]
