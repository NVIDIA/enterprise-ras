#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-212: 2-2-3-400 (ERA-00017-001 v02) is a registered, scaled, core arch."""

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import arch_scaling  # noqa: E402
import validate_excel  # noqa: E402
from _valid_archs import load_valid_archs  # noqa: E402

NAME = "2-2-3-400"


def test_in_canonical_registry():
    assert NAME in load_valid_archs()


def test_scaling_tables_cover_su_1_to_8():
    assert arch_scaling.max_supported_su(NAME) == 8
    assert arch_scaling.supported_su_counts(NAME) == list(range(1, 9))
    assert [arch_scaling.expected_oob_switches(NAME, su)[0] for su in range(1, 9)] == [2, 2, 2, 3, 3, 3, 4, 4]


def test_core_role_is_valid():
    assert NAME in validate_excel.ARCH_RESTRICTED_FUNCTIONS["core"]
    assert NAME in validate_excel.ROLE_ENFORCEMENT
