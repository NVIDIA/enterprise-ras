# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-247: on Cumulus Linux 5.19+, a VRF that leaks routes from other VRFs and
exports to EVPN must not re-export the leaked EVPN routes as type-5 routes.

CL 5.19 adds `route-export to-evpn skip-evpn-imported`; it does not exist on 5.18.
The line belongs exactly on the VRFs that both import from another VRF and export
to EVPN (EXIT, INBAND and OOB on core, CSL and CL), and only when the role's
`cumulus_target_version` is 5.19 or later.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
from excel_parser import process_excel_template  # noqa: E402

SKIP = "route-export to-evpn skip-evpn-imported enabled"
CONFIGS = sorted(p for p in REPO.glob("output/*/*/configs/*-config.sh")
                 if not p.name.startswith("cust-net-edge-"))


def _vrfs(text):
    """{vrf: set of its `router bgp address-family ipv4-unicast ...` settings}."""
    out = {}
    for m in re.finditer(r"^nv set vrf (\S+) router bgp address-family ipv4-unicast (.+)$",
                         text, re.M):
        out.setdefault(m.group(1), set()).add(m.group(2).strip())
    return out


def _leaks_to_evpn(settings):
    return ("route-export to-evpn state enabled" in settings
            and "route-import from-vrf state enabled" in settings)


@pytest.mark.parametrize("cfg", CONFIGS, ids=[str(p.relative_to(REPO / "output")) for p in CONFIGS])
def test_shipped_configs_skip_reexport_exactly_on_leaking_vrfs(cfg):
    # Every shipped workbook targets 5.19.0 (README), so the gate is open everywhere.
    for vrf, settings in _vrfs(cfg.read_text()).items():
        assert (SKIP in settings) == _leaks_to_evpn(settings), (cfg.name, vrf, sorted(settings))


def test_shipped_configs_set_it_on_core_csl_and_cl():
    roles = {p.name.split("-")[0] for p in CONFIGS if SKIP in p.read_text()}
    assert roles == {"core", "csl", "cl"}, roles


def _render(tmp_path, core_version):
    if not shutil.which("ansible-playbook"):
        pytest.skip("ansible-playbook required")
    arch, site = "2-4-3-200", f"era247-{core_version}"
    wb_path = tmp_path / f"{arch}.xlsx"
    shutil.copy(REPO / "input" / arch / "default" / f"{arch}.xlsx", wb_path)
    wb = openpyxl.load_workbook(wb_path)
    hit = [row for row in wb["Deployment"].iter_rows(min_row=1) if row[0].value == "core"]
    assert len(hit) == 1
    hit[0][1].value = core_version
    wb.save(wb_path)
    inv = tmp_path / "output" / arch / site / "inventory"
    cfg = tmp_path / "output" / arch / site / "configs"
    process_excel_template(wb_path, inv, site=site)
    cfg.mkdir(parents=True)
    res = subprocess.run(
        ["ansible-playbook", str(REPO / "playbooks" / "generate-cli-configs.yml"),
         "-i", str(inv / "hosts"), "-e", f"config_output_dir={cfg}"],
        capture_output=True, text=True, cwd=REPO, timeout=900,
        env={**os.environ, "ANSIBLE_LOCALHOST_WARNING": "false"})
    assert res.returncode == 0, res.stdout[-4000:] + res.stderr[-2000:]
    return {p.name: _vrfs(p.read_text()) for p in cfg.glob("core-*-config.sh")}


def test_core_on_5_19_skips_reexport_on_exit_inband_and_oob(tmp_path):
    cores = _render(tmp_path, "5.19.0")
    assert cores
    for name, vrfs in cores.items():
        assert {v for v, s in vrfs.items() if SKIP in s} == {"EXIT", "INBAND", "OOB"}, name


def test_core_on_5_18_does_not_get_the_5_19_command(tmp_path):
    cores = _render(tmp_path, "5.18.3")
    assert cores
    for name, vrfs in cores.items():
        # The leaking VRFs still render; only the 5.19 command is withheld.
        assert {v for v, s in vrfs.items() if _leaks_to_evpn(s)} == {"EXIT", "INBAND", "OOB"}, name
        assert not any(SKIP in s for s in vrfs.values()), name
