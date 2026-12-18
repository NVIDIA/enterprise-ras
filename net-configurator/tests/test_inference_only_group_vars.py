# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-192 / ADR-0150 decision 2: `inference_only_enabled` reaches `group_vars/all`
as a YAML boolean (ADR-0121 rule 5). With the row absent the key is not emitted,
so the 16 shipped sites keep byte-identical output (ADR-0121 rule 6 deferred)."""
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from excel_parser import generate_group_vars  # noqa: E402

VLANS = [{"id": 200, "name": "OOB", "subnet": "192.168.200.0/24", "vrf": "OOB", "vni": 4200},
         {"id": 300, "name": "CPU/In-Band", "subnet": "172.16.178.0/24", "vrf": "INBAND", "vni": 4300}]
VRFS = {"OOB": {"name": "OOB", "l3_vni": 5001}, "INBAND": {"name": "INBAND", "l3_vni": 5002}}


def _all_vars(tmp_path, **settings):
    out = tmp_path / "inventory"
    out.mkdir()
    generate_group_vars(settings={"architecture": "2-4-1-NA", **settings}, vlans=VLANS, vrfs=VRFS,
                        output_dir=out, arch="2-4-1-NA")
    return yaml.safe_load((out / "group_vars" / "all" / "main.yml").read_text())


@pytest.mark.parametrize("value,expected", (("Yes", True), ("yes", True), ("TRUE", True), ("1", True),
                                            ("No", False), ("false", False), ("0", False), ("", False)))
def test_row_present_is_emitted_as_a_boolean(tmp_path, value, expected):
    assert _all_vars(tmp_path, inference_only_enabled=value)["inference_only_enabled"] is expected


def test_row_absent_emits_nothing(tmp_path):
    assert "inference_only_enabled" not in _all_vars(tmp_path)


@pytest.mark.parametrize("declared", [0, 1])
def test_inference_inventory_has_no_ew_tiers(tmp_path, declared):
    # The first nc-v9 workbooks declared one tier for the absent fabric.
    assert _all_vars(tmp_path, inference_only_enabled="Yes", ew_tiers=declared)["ew_tiers"] == 0
