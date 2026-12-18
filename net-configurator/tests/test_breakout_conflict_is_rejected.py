# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
A physical port has one breakout. Two Port Profiles that claim the same parent
with different breakouts are a workbook error, not a tie to break (ERA-198).

The validator used to resolve such a parent with the order the core template
happens to emit its breakout lines in (8x, then 2x, then 4x, last wins). That
order says nothing about the hardware, and the losing profile's breakout was
dropped without a word: rewiring the 2-4-3-200 ISL `core-01 swp27s1` row as
`Edge Uplink` (4x) on a parent whose other sub-port is `ISL` (2x) validated
clean. The check must name the port and every claiming profile with its
breakout, and fail.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
VALIDATOR = REPO / "scripts" / "validate_excel.py"
BOOK = REPO / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"
CONFLICT = "different breakouts"


def _relabel(tmp_path, port, profile):
    """Copy the shipped book and set the Network Profile of the row wiring `port`."""
    dst = tmp_path / BOOK.name
    shutil.copy2(BOOK, dst)
    wb = openpyxl.load_workbook(dst)
    ws, cols, first = workbook_access.sheet_table(wb, "Wiremap")
    hits = 0
    for r in range(first, ws.max_row + 1):
        ends = {(ws.cell(r, cols[f"system name ({s})"]).value,
                 ws.cell(r, cols[f"port ({s})"]).value) for s in "az"}
        if ("core-01", port) in ends:
            ws.cell(r, cols["network profile"]).value = profile
            hits += 1
    assert hits == 1, f"expected one core-01 {port} row, found {hits}"
    wb.save(dst)
    p = subprocess.run([sys.executable, str(VALIDATOR), str(dst)],
                       capture_output=True, text=True, cwd=str(REPO))
    return p.returncode, p.stdout + p.stderr


def test_parent_claimed_with_different_breakouts_is_an_error(tmp_path):
    rc, out = _relabel(tmp_path, "swp27s1", "Edge Uplink")
    lines = [line for line in out.splitlines() if CONFLICT in line]
    assert any("core-01 swp27:" in line for line in lines), out
    assert any("core-02 swp27:" in line for line in lines), \
        "both ends of the cable sit on a conflicting parent"
    line = next(line for line in lines if "core-01 swp27:" in line)
    assert "Edge Uplink (4x)" in line and "ISL (2x)" in line, line
    assert rc != 0, "a conflicting parent must fail validation, not warn"


def test_conflict_does_not_pick_a_winner(tmp_path):
    """swp64 wires s0-s3 as Edge Uplink (4x). Relabelling s3 as ISL (2x) used
    to report s2/s3 as impossible because 2x "won" the port. Neither profile is
    the right one, so the only finding is the conflict itself."""
    _rc, out = _relabel(tmp_path, "swp64s3", "ISL")
    port = [line for line in out.splitlines() if "core-01 swp64" in line]
    assert any(CONFLICT in line for line in port), out
    winners = [line for line in port if "renders as" in line]
    assert not winners, "\n".join(winners)


def test_profiles_with_the_same_breakout_may_share_a_parent(tmp_path):
    """GPU Network is 2x like ISL: two profiles, one breakout, nothing to report."""
    _rc, out = _relabel(tmp_path, "swp27s1", "GPU Network")
    assert CONFLICT not in out, out
