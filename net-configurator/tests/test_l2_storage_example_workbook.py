# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ADR-0125: the one shipped L2 storage example,
`input/2-8-9-800/l2-storage/2-8-9-800.xlsx`, with
`storage_multihoming_enabled = No`.

It is the shipped 2-8-9-800 default plus an L2 storage network and two storage
servers: storage-01 cabled to both csl switches, storage-02 to csl-01 only.
With MH off each authored leg is a plain access port, and csl-02's swp5s1 (the
port storage-02's second leg would have used) renders nothing.
"""
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import jinja2
import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import isolated_tree  # noqa: E402

ARCH = "2-8-9-800"
SITE = "l2-storage"
EXAMPLE = isolated_tree.shipped_workbook(ARCH, SITE)
DEFAULT = isolated_tree.shipped_workbook(ARCH)
STORAGE_HOSTS = ("storage-01", "storage-02")


def _rows(path):
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        out = {}
        for ws in wb.worksheets:
            rows = []
            for r in ws.iter_rows(values_only=True):
                r = list(r)
                while r and r[-1] is None:
                    r.pop()
                if r:
                    rows.append(tuple(r))
            out[ws.title] = rows
        return out
    finally:
        wb.close()


def _setting(rows, name):
    return next(r[1] for r in rows["Deployment"] if r and r[0] == name)


@pytest.fixture(scope="module")
def example_rows():
    if not EXAMPLE.exists():
        pytest.skip(f"no committed {ARCH}/{SITE} workbook")
    return _rows(EXAMPLE)


def test_toggle_is_an_explicit_no_on_the_deployment_sheet(example_rows):
    assert _setting(example_rows, "storage_multihoming_enabled") == "No"
    assert _setting(example_rows, "site_name") == SITE
    assert "Settings" not in example_rows


def test_derived_from_the_shipped_default_by_additions_only(example_rows):
    """Nothing of the default is changed or dropped; every added row is the
    toggle, the storage VLAN or profile, or a storage server's own row."""
    base = _rows(DEFAULT)
    assert list(example_rows) == list(base)
    for sheet, rows in base.items():
        if sheet == "Deployment":
            rows = [("site_name", SITE) if r and r[0] == "site_name" else r for r in rows]
        missing = Counter(rows) - Counter(example_rows[sheet])
        assert not missing, f"{sheet}: default rows changed or dropped: {list(missing)}"
        added = list((Counter(example_rows[sheet]) - Counter(rows)).elements())
        if sheet == "Deployment":
            assert added == [("storage_multihoming_enabled", "No")]
        elif sheet == "Network Data":
            assert sorted(r[0] for r in added) == ["Storage", "Storage"], added
        elif sheet in ("Host Data", "Wiremap"):
            assert added and all(set(r) & set(STORAGE_HOSTS) for r in added), added
        else:
            assert not added, f"{sheet}: unexpected rows {added}"


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    if not EXAMPLE.exists():
        pytest.skip(f"no committed {ARCH}/{SITE} workbook")
    root = isolated_tree.context_tree(tmp_path_factory.mktemp("l2"), with_data_models=True)
    isolated_tree.seed_site(root, ARCH, SITE, src=EXAMPLE)
    p, inv = isolated_tree.run_parser(root, ARCH, SITE)
    assert p.returncode == 0, (p.stdout + p.stderr)[-3000:]
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{ARCH}/{SITE}/inventory/hosts",
         "-e", f"config_output_dir=../output/{ARCH}/{SITE}/configs"],
        cwd=root, capture_output=True, text=True)
    assert gen.returncode == 0, gen.stderr[-2000:]
    cfgs = root / "output" / ARCH / SITE / "configs"
    return root, inv, {s: (cfgs / f"{s}-config.sh").read_text()
                       for s in ("csl-01", "csl-02", "oob-switch-01")}


def test_each_authored_leg_is_a_plain_access_port(generated):
    _, _, cfg = generated
    want = {"csl-01": {"swp5s0": "storage-01", "swp5s1": "storage-02"},
            "csl-02": {"swp5s0": "storage-01"}}
    for switch, legs in want.items():
        c = cfg[switch]
        for port, host in legs.items():
            assert f"nv set interface {port} description {host}" in c, (switch, port)
        assert re.search(rf"^nv set interface {','.join(legs)} bridge domain "
                         r"br_default access 500$", c, re.M), switch
        assert not re.search(r"^nv set interface bond5s", c, re.M), \
            f"{switch}: storage leg bonded with MH off"
        assert "nv set interface vlan500 vrf STORAGE" in c, switch


def test_unauthored_second_leg_renders_nothing(generated):
    _, _, cfg = generated
    assert not re.search(r"^nv set interface \S*swp5s1\b", cfg["csl-02"], re.M)


def test_storage_hosts_keep_their_address_on_bond0(generated):
    root, inv, _ = generated
    gv = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    assert gv["storage_multihoming_enabled"] is False
    tpl = (root / "roles" / "storage" / "templates" / "interfaces.j2").read_text()
    members = {}
    for host in STORAGE_HOSTS:
        net = yaml.safe_load(jinja2.Environment(trim_blocks=True).from_string(tpl)
                             .render(inventory_hostname=host, **gv))["network"]
        bond = net["bonds"]["bond0"]
        assert bond["addresses"][0].startswith("172.16.180."), host
        members[host] = len(bond["interfaces"])
    assert members == {"storage-01": 2, "storage-02": 1}


def test_storage_bmcs_land_on_management_access_ports(generated):
    _, _, cfg = generated
    access = re.search(r"^nv set interface swp(\d+)-(\d+) bridge domain "
                       r"br_default access 200$", cfg["oob-switch-01"], re.M)
    assert access, "oob-switch-01 has no management access range"
    lo, hi = map(int, access.groups())
    bmc = [r for r in _rows(EXAMPLE)["Wiremap"]
           if r[3] in STORAGE_HOSTS and r[5] == "Server BMC"]
    assert len(bmc) == len(STORAGE_HOSTS)
    for r in bmc:
        assert r[12] == "oob-switch-01" and lo <= int(r[14].removeprefix("swp")) <= hi, r
