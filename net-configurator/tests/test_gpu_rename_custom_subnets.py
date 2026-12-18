#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Renamed GPU leaves with custom aggregate plane subnets (ERA-214 + ERA-216).

In aggregate dual-plane mode a host GPU NIC takes its plane from its leaf's
Function (ERA-214), and the GPU leaf SVI/VRR comes from that plane's
``gpu_plane<N>`` Network Data row (ERA-216). With role-free switch names and
non-default plane subnets, every host GPU address must sit in its plane's
subnet and route via the VRR its plane's leaves answer on. Each fix alone
fails here: without ERA-214 the renamed hosts get no GPU addresses; without
ERA-216 the leaves keep the default VRR.

- ``test_renamed_leaves_with_custom_plane_subnets_agree_with_hosts``: SU1,
  /21 planes with non-.1 gateways, parsed inventory identical to an unrenamed
  control.
- ``test_renamed_fabric_*``: SU2, every fabric switch renamed, custom /20
  planes, checked in the RENDERED leaf configs.
"""
import ipaddress
import re
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
from excel_parser import _parse_intake_nodes  # noqa: E402
import isolated_tree  # noqa: E402

GENERATOR = NC.parent / "data-models" / "generate_arch_excel.py"
ARCH = "2-8-9-800"
# Non-.1 gateways, so neither the legacy 192.168.0.0/20 / 192.168.16.0/20 nor
# a "first host is the gateway" guess can pass.
CUSTOM_21 = {"gpu_plane0": ("10.40.0.0/21", "10.40.0.2"),
          "gpu_plane1": ("10.40.8.0/21", "10.40.8.254")}
# The leaf host_vars that carry the GPU plane and its SVI/VRR; name-derived
# keys (hostname, MAC) legitimately follow a rename.
GPU_LEAF_KEYS = {"plane", "vlan900_ip", "vlan900_vrr"}


def _workbook(src, dst, rename):
    wb = openpyxl.load_workbook(src)
    nd = wb["Network Data"]
    header = next(r for r in nd.iter_rows() if r[0].value == "Fabric Name")
    col = {c.value: c.column - 1 for c in header}
    for row in nd.iter_rows():
        if row[0].value in CUSTOM_21:
            row[col["IP Subnet"]].value, row[col["Gateway Addr"]].value = CUSTOM_21[row[0].value]
    renames = {}
    if rename:
        renames = {n["name"]: f"leaf-{i:03d}x" for i, n in enumerate(_parse_intake_nodes(wb))
                   if (n.get("category") or "").startswith(("gsl-plane", "gl-plane"))}
        for ws in wb:
            for r in ws.iter_rows():
                for cell in r:
                    if isinstance(cell.value, str) and cell.value in renames:
                        cell.value = renames[cell.value]
    wb.save(dst)
    return renames


def _parse(root, site, wb):
    check = subprocess.run([sys.executable, str(root / "scripts" / "validate_excel.py"), str(wb)],
                           capture_output=True, text=True)
    assert check.returncode == 0, f"{site} fails validation:\n{check.stdout}"
    isolated_tree.seed_site(root, ARCH, site, wb)
    run, inventory = isolated_tree.run_parser(root, ARCH, site)
    assert run.returncode == 0, run.stderr
    devices = yaml.safe_load((inventory / "group_vars" / "all" / "main.yml").read_text())["devices"]
    hosts = {n: d.get("gpu_interfaces") or [] for n, d in devices.items() if d.get("role") == "compute"}
    leaves = {p.stem: yaml.safe_load(p.read_text()) for p in (inventory / "host_vars").glob("*.yml")}
    leaves = {n: {k: v for k, v in hv.items() if k in GPU_LEAF_KEYS or k.startswith("gpu_")}
              for n, hv in leaves.items() if hv and "vlan900_vrr" in hv}
    return hosts, leaves


@pytest.mark.internal_only("data-models/generate_arch_excel.py", "data-models/models")
def test_renamed_leaves_with_custom_plane_subnets_agree_with_hosts(tmp_path):
    root = isolated_tree.parser_tree(tmp_path, with_data_models=True)
    base = tmp_path / "base.xlsx"
    subprocess.run([sys.executable, str(GENERATOR), "--arch", ARCH, "--su", "1",
                    "--gpu-vlan-mode", "single", "--output", str(base), "--no-context"],
                   check=True, capture_output=True, text=True)
    control, renamed = tmp_path / "control.xlsx", tmp_path / "renamed.xlsx"
    _workbook(base, control, rename=False)
    renames = _workbook(base, renamed, rename=True)
    assert len(renames) == 4

    c_hosts, c_leaves = _parse(root, "control", control)
    r_hosts, r_leaves = _parse(root, "renamed", renamed)

    assert r_hosts == c_hosts
    assert {renames[n]: hv for n, hv in c_leaves.items()} == r_leaves
    assert not any("-plane" in n for n in r_leaves)

    plane_net = {}
    for name, hv in r_leaves.items():
        svi, vrr = ipaddress.ip_interface(hv["vlan900_ip"]), ipaddress.ip_interface(hv["vlan900_vrr"])
        assert svi.network == vrr.network, name
        assert plane_net.setdefault(hv["plane"], (vrr.network, vrr.ip)) == (vrr.network, vrr.ip)
    assert plane_net == {1: (ipaddress.ip_network("10.40.0.0/21"), ipaddress.ip_address("10.40.0.2")),
                         2: (ipaddress.ip_network("10.40.8.0/21"), ipaddress.ip_address("10.40.8.254"))}

    switch_ips = {ipaddress.ip_interface(hv[k]).ip for hv in r_leaves.values()
                  for k in ("vlan900_ip", "vlan900_vrr")}
    host_ips = []
    for host, nics in r_hosts.items():
        assert len(nics) == 16, host
        for nic in nics:
            net, gw = plane_net[int(nic["plane"].removeprefix("plane"))]
            ip = ipaddress.ip_interface(nic["ip"])
            assert ip.network == net, (host, nic)
            assert ipaddress.ip_address(nic["gateway"]) == gw, (host, nic)
            host_ips.append(ip.ip)
    assert len(set(host_ips)) == len(host_ips) == 64
    assert not switch_ips & set(host_ips)


# --- SU2, every fabric switch renamed, custom /20 planes, rendered configs ---

SITE_20 = "era216-renamed"
CUSTOM_20 = {"gpu_plane0": ("192.168.32.0/20", "192.168.32.1"),
          "gpu_plane1": ("192.168.48.0/20", "192.168.48.1")}
PLANE = {"plane1": "gpu_plane0", "plane2": "gpu_plane1"}
FABRIC_ROLES = ("core", "csl", "cl", "gsl", "gl", "gs")


def _run(*args, cwd):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


def _edit_20(xlsx):
    """Custom plane subnets, then role-free names for every fabric switch."""
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Network Data"]
    header = [str(c.value or "").strip() for c in ws[1]]
    name, subnet, gateway = (header.index(h) + 1 for h in
                             ("Fabric Name", "IP Subnet", "Gateway Addr"))
    seen = set()
    for row in range(2, ws.max_row + 1):
        if ws.cell(row, name).value in CUSTOM_20:
            key = ws.cell(row, name).value
            ws.cell(row, subnet).value, ws.cell(row, gateway).value = CUSTOM_20[key]
            seen.add(key)
    assert seen == set(CUSTOM_20)
    renames = {n["name"]: f"fabric-{i:03d}x" for i, n in enumerate(_parse_intake_nodes(wb))
               if (n.get("category") or "").split("-")[0] in FABRIC_ROLES}
    assert any(old.startswith("gsl-plane") for old in renames)
    for sheet in wb:
        for r in sheet.iter_rows():
            for cell in r:
                if isinstance(cell.value, str) and cell.value in renames:
                    cell.value = renames[cell.value]
    wb.save(xlsx)
    return renames


@pytest.fixture(scope="module")
def rendered_20(tmp_path_factory):
    root = tmp_path_factory.mktemp("era216x214") / "nc"
    shutil.copytree(NC, root, symlinks=True, ignore=shutil.ignore_patterns(
        "input", "output", ".venv*", "__pycache__", "archive", ".pytest_cache"))
    xlsx = root / "input" / ARCH / SITE_20 / f"{ARCH}.xlsx"
    xlsx.parent.mkdir(parents=True)
    gen = _run(sys.executable, str(GENERATOR), "--arch", ARCH,
               "--su", "2", "--site", SITE_20, "--gpu-vlan-mode", "single",
               "--output", str(xlsx), "--overwrite", "--no-context", cwd=GENERATOR.parent)
    assert gen.returncode == 0, gen.stderr[-2500:] or gen.stdout[-2500:]
    renames = _edit_20(xlsx)
    val = _run(sys.executable, "scripts/validate_excel.py", str(xlsx), cwd=root)
    assert val.returncode == 0, f"workbook rejected:\n{val.stdout[-2500:]}{val.stderr[-2500:]}"
    parse = _run(sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                 "--site", SITE_20, "--skip-validate", cwd=root)
    assert parse.returncode == 0, parse.stderr[-2500:] or parse.stdout[-2500:]
    gen_cfg = _run("ansible-playbook", "playbooks/generate-cli-configs.yml",
                   "-i", f"output/{ARCH}/{SITE_20}/inventory/hosts",
                   "-e", f"config_output_dir=../output/{ARCH}/{SITE_20}/configs", cwd=root)
    assert gen_cfg.returncode == 0, gen_cfg.stderr[-2500:] or gen_cfg.stdout[-2500:]
    return root / "output" / ARCH / SITE_20, renames


def _group(out, group):
    hosts = (out / "inventory" / "hosts").read_text()
    body = re.search(rf"^\[{group}\]\n(.*?)(?:^\[|\Z)", hosts, re.M | re.S).group(1)
    return [line.split()[0] for line in body.splitlines() if line.strip()]


@pytest.mark.internal_only("data-models/generate_arch_excel.py", "data-models/models")
def test_renamed_fabric_keeps_custom_host_gateways(rendered_20):
    out, _ = rendered_20
    devices = yaml.safe_load(
        (out / "inventory" / "group_vars" / "all" / "main.yml").read_text())["devices"]
    nics = [n for d in devices.values() for n in (d.get("gpu_interfaces") or [])]
    assert len(nics) == 128, f"expected SU2's 16 hosts x 8 GPU NICs, got {len(nics)}"
    for nic in nics:
        subnet, gateway = CUSTOM_20[PLANE[nic["plane"]]]
        assert nic["gateway"] == gateway, nic
        assert ipaddress.ip_interface(nic["ip"]).network == ipaddress.ip_network(subnet), nic


@pytest.mark.internal_only("data-models/generate_arch_excel.py", "data-models/models")
@pytest.mark.parametrize("plane", sorted(PLANE))
def test_renamed_fabric_renders_the_host_gateway(rendered_20, plane):
    out, renames = rendered_20
    subnet, gateway = CUSTOM_20[PLANE[plane]]
    net = ipaddress.ip_network(subnet)
    leaves = _group(out, f"gsl_{plane}")
    assert len(leaves) == 2 and all(leaf in renames.values() for leaf in leaves), leaves
    svis = set()
    for leaf in leaves:
        txt = (out / "configs" / f"{leaf}-config.sh").read_text()
        vrr = re.findall(r"^nv set interface vlan\d+ ipv4 vrr address (\S+)$", txt, re.M)
        ip = re.findall(r"^nv set interface vlan\d+ ipv4 address (\S+)$", txt, re.M)
        assert vrr == [f"{gateway}/{net.prefixlen}"], f"{leaf} VRR {vrr}"
        assert len(ip) == 1, f"{leaf} SVI {ip}"
        iface = ipaddress.ip_interface(ip[0])
        assert iface.network == net and str(iface.ip) != gateway, f"{leaf} SVI {ip}"
        svis.add(ip[0])
    assert len(svis) == len(leaves), "duplicate leaf SVI"
