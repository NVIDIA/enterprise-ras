# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
A Wire Map claim on a bare `swpN` is a claim on the whole physical port. It
counts toward the port's ownership exactly like a `swpNsM` sub-port claim
(ERA-215, ADR-0139).

The breakout-conflict check used to collect sub-port claims only, so a
whole-port claim was invisible to it: 2-8-9-800 with `Edge Uplink` made
Breakout 1 on `csl-01 swp64` and a `Storage Uplink` (Breakout 4) link moved
onto `csl-01 swp64s0` validated clean, and generation emitted both
`swp64 vrf EXIT` and `swp64s0 vrf STORAGE`. A port is either whole or broken
out, whichever row comes first and whether or not either row is disabled.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
VALIDATOR = REPO / "scripts" / "validate_excel.py"
BOOK = REPO / "input" / "2-8-9-800" / "default" / "2-8-9-800.xlsx"
CONFLICT = "different breakouts"
WHOLE_AND_SPLIT = "both as the whole port"


def _rows(ws, cols, first, **want):
    return [r for r in range(first, ws.max_row + 1)
            if all(ws.cell(r, cols[k]).value == v for k, v in want.items())]


def _make_whole(ws, cols, row):
    ws.cell(row, cols["port (z)"]).value = ws.cell(row, cols["port (z)"]).value[:-2]
    ws.cell(row, cols["port side (z)"]).value = "NA"
    ws.cell(row, cols["cable split (z)"]).value = "NA"


def _edge_uplink_whole_port(wb):
    """Edge Uplink becomes a 1x/8-lane 400G whole port on each csl's swp64.

    Validates clean on its own: the base the conflicts are added to.
    """
    pws, pcols, prow = workbook_access.port_profile_row(wb, "Edge Uplink")
    pws.cell(prow, pcols["speed"]).value = "400G"
    pws.cell(prow, pcols["breakout"]).value = 1
    pws.cell(prow, pcols["lanes"]).value = 8
    ws, cols, first = workbook_access.sheet_table(wb, "Wiremap")
    edge = _rows(ws, cols, first, **{"network profile": "Edge Uplink"})
    keep = [r for r in edge if ws.cell(r, cols["port (z)"]).value == "swp64s0"]
    assert len(keep) == 2, keep
    for r in keep:
        _make_whole(ws, cols, r)
    for r in reversed(sorted(set(edge) - set(keep))):
        ws.delete_rows(r)


def _whole_port_row(ws, cols, first):
    rows = _rows(ws, cols, first, **{"system name (z)": "csl-01", "port (z)": "swp64"})
    assert len(rows) == 1, rows
    return rows[0]


def _move_storage_onto_swp64s0(wb):
    ws, cols, first = workbook_access.sheet_table(wb, "Wiremap")
    rows = _rows(ws, cols, first, **{"system name (z)": "csl-01", "port (z)": "swp58s0",
                                     "network profile": "Storage Uplink"})
    assert len(rows) == 1, rows
    ws.cell(rows[0], cols["port (z)"]).value = "swp64s0"
    return rows[0]


def _swap_rows(ws, a, b):
    for c in range(1, ws.max_column + 1):
        ws.cell(a, c).value, ws.cell(b, c).value = ws.cell(b, c).value, ws.cell(a, c).value


def _validate(tmp_path, edit):
    dst = tmp_path / BOOK.name
    shutil.copy2(BOOK, dst)
    wb = openpyxl.load_workbook(dst)
    edit(wb)
    wb.save(dst)
    wb.close()
    p = subprocess.run([sys.executable, str(VALIDATOR), str(dst)],
                       capture_output=True, text=True, cwd=str(REPO))
    return p.returncode, p.stdout + p.stderr


def _port_lines(out, needle):
    return [line for line in out.splitlines() if "csl-01 swp64:" in line and needle in line]


DISABLED = {"none": (), "whole-port row": ("whole",), "sub-port row": ("sub",),
            "both rows": ("whole", "sub")}


@pytest.mark.parametrize("disabled", DISABLED, ids=list(DISABLED))
def test_whole_port_base_validates(tmp_path, disabled):
    """Over-firing guard: a 1x whole port with no sub-port claim is fine."""
    def edit(wb):
        _edge_uplink_whole_port(wb)
        ws, cols, first = workbook_access.sheet_table(wb, "Wiremap")
        if "whole" in DISABLED[disabled]:
            ws.cell(_whole_port_row(ws, cols, first), cols["port disabled"]).value = "Yes"
    rc, out = _validate(tmp_path, edit)
    assert rc == 0, out
    assert not _port_lines(out, CONFLICT) and not _port_lines(out, WHOLE_AND_SPLIT), out


@pytest.mark.parametrize("disabled", DISABLED, ids=list(DISABLED))
@pytest.mark.parametrize("order", ["whole-port row first", "sub-port row first"])
def test_1x_whole_port_and_4x_subport_on_one_parent_is_an_error(tmp_path, order, disabled):
    def edit(wb):
        _edge_uplink_whole_port(wb)
        sub = _move_storage_onto_swp64s0(wb)
        ws, cols, first = workbook_access.sheet_table(wb, "Wiremap")
        whole = _whole_port_row(ws, cols, first)
        assert whole < sub
        if order == "sub-port row first":
            _swap_rows(ws, whole, sub)
            whole, sub = sub, whole
        for side in DISABLED[disabled]:
            ws.cell(whole if side == "whole" else sub, cols["port disabled"]).value = "Yes"
    rc, out = _validate(tmp_path, edit)
    lines = _port_lines(out, CONFLICT)
    assert len(lines) == 1, out
    assert "Edge Uplink (1x)" in lines[0] and "Storage Uplink (4x)" in lines[0], lines[0]
    assert rc != 0, "a whole-port versus breakout conflict must fail validation"


@pytest.mark.parametrize("disabled", ["none", "whole-port row"])
def test_whole_port_and_subports_with_one_profile_is_an_error(tmp_path, disabled):
    """Shipped 2-8-9-800 wires csl-01 swp64s0-s3 as Edge Uplink (4x). Rewiring
    s0 as bare swp64 claims the whole port while s1-s3 still split it. The
    profiles agree on 4x, so only the whole-port claim makes it a conflict."""
    def edit(wb):
        ws, cols, first = workbook_access.sheet_table(wb, "Wiremap")
        rows = _rows(ws, cols, first, **{"system name (z)": "csl-01", "port (z)": "swp64s0"})
        assert len(rows) == 1, rows
        _make_whole(ws, cols, rows[0])
        if disabled == "whole-port row":
            ws.cell(rows[0], cols["port disabled"]).value = "Yes"
    rc, out = _validate(tmp_path, edit)
    lines = _port_lines(out, WHOLE_AND_SPLIT)
    assert len(lines) == 1, out
    assert "s1, s2, s3" in lines[0] and "Edge Uplink (4x)" in lines[0], lines[0]
    assert not _port_lines(out, CONFLICT), out
    assert rc != 0, "a port wired both whole and broken out must fail validation"
