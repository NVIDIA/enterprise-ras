# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-249: CSL and CL switches take their Cumulus version from the workbook's `csl` row, not from `core`.

csl.yml and cl.yml were built as copies of core.yml and kept core's `cumulus_target_version`, so the ERA-247
gate (`cumulus_target_version is version('5.19', '>=')`) rendered the 5.19-only `skip-evpn-imported` line from
the core version: core 5.19 with leaf 5.18 emitted it, core 5.18 with leaf 5.19 dropped it. Every shipped
workbook pins one version for every function, which hid this.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
from excel_parser import process_excel_template  # noqa: E402

SKIP = "route-export to-evpn skip-evpn-imported enabled"


def _site(tmp_path, arch, src_site, core, csl, tag):
    wb_path = tmp_path / f"{arch}-{tag}.xlsx"
    shutil.copy(REPO / "input" / arch / src_site / f"{arch}.xlsx", wb_path)
    wb = openpyxl.load_workbook(wb_path)
    seen = {}
    for row in wb["Deployment"].iter_rows(min_row=1):
        key = str(row[0].value or "").strip().lower()
        if key in ("core", "csl"):
            row[1].value = core if key == "core" else csl
            seen[key] = True
    assert seen == {"core": True, "csl": True}
    wb.save(wb_path)
    site = f"era249-{tag}"
    inv = tmp_path / "output" / arch / site / "inventory"
    process_excel_template(wb_path, inv, site=site)
    return inv


def _group_version(inv, group):
    return yaml.safe_load((inv / "group_vars" / f"{group}.yml").read_text()).get("cumulus_target_version")


def _render(tmp_path, inv, host):
    if not shutil.which("ansible-playbook"):
        pytest.skip("ansible-playbook required")
    cfg = inv.parent / "configs"
    cfg.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        ["ansible-playbook", str(REPO / "playbooks" / "generate-cli-configs.yml"),
         "-i", str(inv / "hosts"), "-e", f"config_output_dir={cfg}", "--limit", host],
        capture_output=True, text=True, cwd=REPO, timeout=900,
        env={**os.environ, "ANSIBLE_LOCALHOST_WARNING": "false"})
    assert res.returncode == 0, res.stdout[-4000:] + res.stderr[-2000:]
    text = (cfg / f"{host}-config.sh").read_text()
    return {m.group(1) for m in re.finditer(rf"^nv set vrf (\S+) router bgp address-family ipv4-unicast {SKIP}$", text, re.M)}


# (arch, workbook site, leaf group, a leaf host that leaks routes)
LEAVES = [("2-4-5-800", "default", "csl", "csl-01"), ("2-4-5-800", "largescale", "cl", "cl-01")]


@pytest.mark.parametrize("arch,src,group,host", LEAVES, ids=[f"{g}" for _, _, g, _ in LEAVES])
def test_leaf_group_vars_carry_the_csl_row_version_not_core(tmp_path, arch, src, group, host):
    inv = _site(tmp_path, arch, src, core="5.19.0", csl="5.18.3", tag=f"{group}-gv")
    assert _group_version(inv, "core") in (None, "5.19.0")
    assert _group_version(inv, group) == "5.18.3"


@pytest.mark.parametrize("arch,src,group,host", LEAVES, ids=[f"{g}" for _, _, g, _ in LEAVES])
def test_core_5_19_leaf_5_18_does_not_render_the_5_19_command_on_the_leaf(tmp_path, arch, src, group, host):
    inv = _site(tmp_path, arch, src, core="5.19.0", csl="5.18.3", tag=f"{group}-c19-l18")
    assert _render(tmp_path, inv, host) == set()


@pytest.mark.parametrize("arch,src,group,host", LEAVES, ids=[f"{g}" for _, _, g, _ in LEAVES])
def test_core_5_18_leaf_5_19_renders_the_5_19_command_on_the_leaf(tmp_path, arch, src, group, host):
    inv = _site(tmp_path, arch, src, core="5.18.3", csl="5.19.0", tag=f"{group}-c18-l19")
    vrfs = _render(tmp_path, inv, host)
    # 2-4-5-800 leaves leak EXIT and OOB (no INBAND leak there; see ERA-247).
    assert vrfs == {"EXIT", "OOB"}, vrfs
