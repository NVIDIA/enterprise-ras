# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ADR-0122: pytest shows warnings and fails on leaked files/sockets."""
import configparser
from pathlib import Path

PYTEST_INI = Path(__file__).resolve().parents[1] / "pytest.ini"


def _pytest_section():
    cfg = configparser.ConfigParser()
    cfg.read(PYTEST_INI)
    return cfg["pytest"]


def test_warnings_are_not_suppressed():
    assert "--disable-warnings" not in _pytest_section()["addopts"].split()


def test_resource_leaks_fail_the_test():
    filters = _pytest_section()["filterwarnings"].split()
    assert "error::ResourceWarning" in filters
    assert "error::pytest.PytestUnraisableExceptionWarning" in filters
