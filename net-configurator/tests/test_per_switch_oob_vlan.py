# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Per-switch OOB VLAN: generator variables, and why validate-excel rejects it.

The Switch Data `OOB VLAN` column (ADR-0028) lets each OOB switch name its own
OOB VLAN, and the generator resolves `oob_access_vlan`, `oob_vni` and the SVI
address from it. `oob_nvue_cli.j2` still puts the bridge, the VNI binding and
the SVI on literal VLAN 200, so a switch on VLAN 201 renders access ports in
201 but `vlan 200 vni 4201` and `vlan200` on the 201 subnet. ERA-256
(ADR-0184): multi-VLAN OOB is not supported in this release and validate-excel
rejects the layout. The fixture runs the parser with `--skip-validate`, so the
generator-level tests below keep the per-switch resolution, the starting point
for v10, under test.
"""
import re
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402
import yaml
import isolated_tree  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ARCH = "2-8-9-800"


@pytest.fixture(scope="module")
def split_vlan_tree(tmp_path_factory):
    """A workbook where oob-switch-02 sits on VLAN 201 instead of 200."""
    src = NC / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    if not src.exists():
        pytest.skip(f"no default workbook for {ARCH}")
    dst = isolated_tree.context_tree(tmp_path_factory.mktemp("nc"))
    isolated_tree.seed_site(dst, ARCH)
    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"

    wb = openpyxl.load_workbook(xlsx)

    # 1. Declare a second OOB VLAN.
    workbook_access.add_vlan(
        wb, vlan=201, **{"fabric name": "OOB2", "use": "Out-of-Band Management 2",
                         "vni(d)": 4201, "vrf": "OOB",
                         "ip subnet": "192.168.201.0/24",
                         "gateway addr": "192.168.201.1",
                         "dhcp relay client": "OOB"})

    # 2. Put oob-switch-02 on it.
    assert workbook_access.set_node_oob_vlan(wb, "oob-switch-02", 201), \
        "no oob-switch-02 row to move"
    wb.save(xlsx)

    r = subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
         "--site", "default", "--skip-validate"],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, f"parser failed:\n{r.stderr[-2500:]}"
    return dst


def _host_vars(tree, name):
    return yaml.safe_load(
        (tree / "output" / ARCH / "default" / "inventory" / "host_vars" / f"{name}.yml").read_text())


def test_each_switch_resolves_its_own_access_vlan(split_vlan_tree):
    assert _host_vars(split_vlan_tree, "oob-switch-01")["oob_access_vlan"] == 200
    assert _host_vars(split_vlan_tree, "oob-switch-02")["oob_access_vlan"] == 201


def test_vni_follows_the_same_vlan(split_vlan_tree):
    """`oob_vni` must track the switch's own VLAN, not be looked up separately.

    Resolving them independently is how the two silently disagreed before.
    """
    assert _host_vars(split_vlan_tree, "oob-switch-01")["oob_vni"] == 4200
    assert _host_vars(split_vlan_tree, "oob-switch-02")["oob_vni"] == 4201


def test_access_ports_follow_the_switch_but_bridge_and_svi_stay_on_200(split_vlan_tree):
    """Access ports follow the per-switch VLAN; the template keeps 200 elsewhere.

    This inconsistency is why validate-excel rejects the layout (ADR-0184).
    """
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{ARCH}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{ARCH}/default/configs"],
        cwd=split_vlan_tree, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2500:]}"

    cfgdir = split_vlan_tree / "output" / ARCH / "default" / "configs"
    for switch, want in (("oob-switch-01", 200), ("oob-switch-02", 201)):
        txt = (cfgdir / f"{switch}-config.sh").read_text()
        got = {int(m) for m in re.findall(
            r"bridge domain br_default access (\d+)", txt)}
        assert got == {want}, (
            f"{switch}: access ports land on VLAN(s) {sorted(got)}, expected {want}")
        assert re.search(r"^nv set bridge domain br_default vlan 200 vni \d+$", txt, re.M)
        assert "nv set interface vlan200 vlan 200" in txt


def test_svi_address_and_access_vlan_agree_in_host_vars(split_vlan_tree):
    """In host_vars the SVI address and the access VLAN describe one network.

    The rendered SVI interface is still `vlan200` (see the test above).
    """
    hv = _host_vars(split_vlan_tree, "oob-switch-02")
    assert hv["oob_access_vlan"] == 201
    assert str(hv.get("vrr_ip", "")).startswith("192.168.201."), (
        f"SVI {hv.get('vrr_ip')} is not on the VLAN 201 subnet")


def test_validate_excel_rejects_the_split_layout(split_vlan_tree):
    """ERA-256 / ADR-0184: multi-VLAN OOB is not supported in this release."""
    xlsx = split_vlan_tree / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    r = subprocess.run([sys.executable, "scripts/validate_excel.py", str(xlsx)],
                       cwd=split_vlan_tree, capture_output=True, text=True)
    assert r.returncode != 0
    assert "multi-VLAN OOB is not supported in this release" in r.stdout
