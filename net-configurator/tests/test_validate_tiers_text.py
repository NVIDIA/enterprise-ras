# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Text in a Deployment tier cell is a validation error, not a traceback.

`validate_settings` already reports a non-integer `ns_tiers`/`ew_tiers`, but
the tier-consistency check then ran `int()` on the same text and crashed the
validator before any finding was printed.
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
VALIDATE = REPO / "scripts" / "validate_excel.py"
BASE = REPO / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"

pytestmark = pytest.mark.skipif(not BASE.exists(), reason="2-4-3-200 default workbook not present")


def _validate_with(tmp_path, key, value):
    xlsx = tmp_path / BASE.name
    shutil.copy(BASE, xlsx)
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, key, value)
    wb.save(xlsx)
    return subprocess.run([sys.executable, str(VALIDATE), str(xlsx)],
                          capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("key", ["ns_tiers", "ew_tiers"])
def test_text_tier_is_reported_not_crashed(tmp_path, key):
    proc = _validate_with(tmp_path, key, "two")
    out = proc.stdout + proc.stderr
    assert "Traceback" not in out, out[-2000:]
    assert proc.returncode == 1
    assert f"'{key}' must be a positive integer, got 'two'" in out


def test_text_formatted_number_still_accepted(tmp_path):
    proc = _validate_with(tmp_path, "ns_tiers", "1")
    assert proc.returncode == 0, proc.stdout[-2000:]
