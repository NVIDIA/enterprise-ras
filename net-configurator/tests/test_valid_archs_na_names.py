#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ADR-0150: the registry accepts ERA-00017 `B = NA` arch names.

ERA-00017-001 v02 Table 2 (p. 4) names 2-4-1-NA, 2-2-1-NA and 2-8-1-NA:
"1 NIC (1 North/South, NA East/West)". Numeric-B names and `-SP` keep
working; anything else stays a hard error.
"""

import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _valid_archs import load_valid_archs  # noqa: E402


def _registry(tmp_path, *archs):
    p = tmp_path / "valid_archs.yml"
    p.write_text("archs:\n" + "".join(f"  - {a}\n" for a in archs))
    return p


@pytest.mark.parametrize("arch", ["2-4-1-NA", "2-2-1-NA", "2-8-1-NA"])
def test_registry_accepts_era00017_na_name(tmp_path, arch):
    assert load_valid_archs(_registry(tmp_path, "2-4-3-200", arch)) == ("2-4-3-200", arch)


@pytest.mark.parametrize("arch", ["2-4-3-200", "2-8-9-400-SP"])
def test_registry_still_accepts_numeric_b(tmp_path, arch):
    assert load_valid_archs(_registry(tmp_path, arch)) == (arch,)


@pytest.mark.parametrize("arch", [
    "2-4-1-na", "2-4-1-N/A", "2-4-1-NAX", "2-4-1-NA-SP", "2-4-1-", "2-4-NA", "NA-4-1-200",
])
def test_registry_rejects_other_b_values(tmp_path, arch):
    with pytest.raises(RuntimeError, match="malformed arch entry"):
        load_valid_archs(_registry(tmp_path, arch))
