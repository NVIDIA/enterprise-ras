#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shipped EVPN-MH segment local-ids are one-to-one with server bonds (ERA-179).

FRR rejects a duplicate ESI, and a server bond whose leaves disagree on its
local-id never forms an Ethernet Segment (issue #112, ADR-0104). The
allocator tests drive ``assign_segment_esis`` on synthetic names; this reads
what ships under ``output/<arch>/<site>/`` for every registered arch and
both sites.

An endpoint is one server-side bond: ``(node, bondN)``. Reading the
committed artifacts only:

- ``configs/<switch>-config.sh`` gives each switch bond's member port and
  ``local-id`` -- the values NVUE applies, on every arch, including the
  converged tiers whose ids come from the template's ``port*10+sub``.
- ``topology/<arch>-topology.json`` maps that switch port to the node NIC.
- ``inventory/group_vars/all/main.yml`` ``devices`` plus the ``hosts``
  groups give the node's netplan bonds, grouped as the
  ``roles/{nodes,storage,support}/templates/interfaces.j2`` templates do.

The mapping endpoint -> local-id must be a bijection: no id on two
endpoints, no endpoint with two ids across its leaves. A node with two
bonds deliberately holds two ids (``+ bond_idx * 1_000_000``), and one bond
deliberately repeats its id on each leaf, so counting distinct ids over all
switches would be wrong in both directions.

Shipped names all match ``_named_segment_esi``, so the shipped output never
reaches the allocator's role-band fallback that issue #112 was about. The
renamed-host tests regenerate ``2-4-5-800`` largescale in a temporary copy
of the tool with every GPU server renamed and apply the same check.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

import openpyxl
import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
from _valid_archs import load_valid_archs  # noqa: E402
import excel_parser as ep  # noqa: E402

SITES = ("default", "largescale")
COMBOS = [(arch, site) for arch in load_valid_archs() for site in SITES]
LOCAL_ID_RANGE = range(1, 16_777_215 + 1)

_LOCAL_ID = re.compile(
    r"^nv set interface (\S+) evpn multihoming segment local-id (\d+)$", re.M)
_MEMBER = re.compile(r"^nv set interface (\S+) bond member (\S+)$", re.M)
_DESCRIPTION = re.compile(r"^nv set interface (\S+) description (\S+)$", re.M)


class Segment(NamedTuple):
    switch: str
    bond: str
    local_id: int
    node: str
    host_bond: str


def _site_dir(arch, site):
    return NC / "output" / arch / site


def _inventory_groups(hosts_file):
    groups, current = defaultdict(set), None
    for line in hosts_file.read_text().splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
        elif line and not line.startswith(("#", ";")) and current:
            groups[current].add(line.split()[0])
    return groups


def _host_bonds(device, group):
    """{nic: netplan bond} as the server interfaces.j2 templates render it."""
    ifaces = device.get("interfaces") or {}
    if group == "nodes":
        return {nic: "bond0" for nic in ifaces.get("cpu") or [] if nic != "eth0"}
    data = [nic for nic in ifaces.get(group) or ifaces.get("cpu") or []
            if nic != "eth0"]
    bonds = {}
    if len(data) >= 2 and device.get("bond_ip1"):
        bonds.update(dict.fromkeys(data[:2], "bond0"))
        if len(data) >= 4 and device.get("bond_ip2"):
            bonds.update(dict.fromkeys(data[2:4], "bond1"))
    return bonds


def shipped_segments(site_dir):
    """Every EVPN-MH switch bond in a shipped site, tied to its server bond."""
    arch = site_dir.parent.name
    topology = json.loads(
        (site_dir / "topology" / f"{arch}-topology.json").read_text())
    peer = {}
    for link in topology["content"]["links"]:
        if len(link) == 2 and all(isinstance(end, dict) for end in link):
            a, b = link
            peer[(a["node"], a["interface"])] = (b["node"], b["interface"])
            peer[(b["node"], b["interface"])] = (a["node"], a["interface"])
    inventory = site_dir / "inventory"
    devices = yaml.safe_load(
        (inventory / "group_vars" / "all" / "main.yml").read_text())["devices"]
    groups = _inventory_groups(inventory / "hosts")
    server_group = {node: group for group in ("nodes", "storage", "support")
                    for node in groups.get(group, ())}

    segments, problems = [], []
    for config in sorted((site_dir / "configs").glob("*-config.sh")):
        switch = config.name[:-len("-config.sh")]
        text = config.read_text()
        members = defaultdict(list)
        for bond, port in _MEMBER.findall(text):
            members[bond].append(port)
        descriptions = dict(_DESCRIPTION.findall(text))
        for bond, local_id in _LOCAL_ID.findall(text):
            where = f"{switch} {bond}"
            if len(members[bond]) != 1:
                problems.append(f"{where}: members {members[bond]}")
                continue
            node, nic = peer.get((switch, members[bond][0]), (None, None))
            if node is None:
                problems.append(f"{where}: {members[bond][0]} not in topology")
                continue
            if descriptions.get(bond, node) != node:
                problems.append(
                    f"{where}: description {descriptions[bond]} but cabled to {node}")
            host_bond = _host_bonds(devices.get(node) or {},
                                    server_group.get(node)).get(nic)
            if host_bond is None:
                problems.append(f"{where}: {node} {nic} is in no netplan bond")
                continue
            segments.append(Segment(switch, bond, int(local_id), node, host_bond))
    return segments, problems


def violations(segments):
    """Every way ``segments`` breaks the endpoint <-> local-id bijection."""
    ids_by_endpoint, endpoints_by_id = defaultdict(set), defaultdict(set)
    bonds_by_switch_id = defaultdict(set)
    out = []
    for s in segments:
        endpoint = (s.node, s.host_bond)
        ids_by_endpoint[endpoint].add(s.local_id)
        endpoints_by_id[s.local_id].add(endpoint)
        bonds_by_switch_id[(s.switch, s.local_id)].add(s.bond)
        if s.local_id not in LOCAL_ID_RANGE:
            out.append(f"{s.switch} {s.bond}: local-id {s.local_id} "
                       f"outside {LOCAL_ID_RANGE.start}..{LOCAL_ID_RANGE.stop - 1}")
    for local_id, endpoints in sorted(endpoints_by_id.items()):
        if len(endpoints) > 1:
            out.append(f"local-id {local_id} on {sorted(endpoints)}")
    for endpoint, ids in sorted(ids_by_endpoint.items()):
        if len(ids) > 1:
            where = sorted((s.switch, s.bond, s.local_id) for s in segments
                           if (s.node, s.host_bond) == endpoint)
            out.append(f"{endpoint} carries {sorted(ids)}: {where}")
    for (switch, local_id), bonds in sorted(bonds_by_switch_id.items()):
        if len(bonds) > 1:
            out.append(f"{switch}: local-id {local_id} on {sorted(bonds)}")
    return out


def host_vars_overrides(site_dir):
    """{(switch, bond): (segment_id, bond_descriptions node)} from host_vars."""
    out = {}
    for path in sorted((site_dir / "inventory" / "host_vars").glob("*.yml")):
        host = yaml.safe_load(path.read_text()) or {}
        descriptions = host.get("bond_descriptions") or {}
        for role in (host.get("network_roles") or {}).values():
            for bond, override in (role.get("bond_overrides") or {}).items():
                if "segment_id" in override:
                    out[(path.stem, bond)] = (override["segment_id"],
                                              descriptions.get(bond))
    return out


def test_every_registered_arch_and_site_is_shipped():
    missing = [c for c in COMBOS if not (_site_dir(*c) / "configs").is_dir()]
    assert not missing
    assert ("2-4-5-800", "largescale") in COMBOS


@pytest.mark.parametrize("arch,site", COMBOS)
def test_shipped_segment_ids_are_one_to_one_with_server_bonds(arch, site):
    segments, problems = shipped_segments(_site_dir(arch, site))
    assert not problems, f"{arch}/{site}: cannot attribute {problems[:10]}"
    assert segments, f"{arch}/{site}: no EVPN-MH bonds found"
    bad = violations(segments)
    assert not bad, f"{arch}/{site}: {len(bad)} violations: {bad[:10]}"


@pytest.mark.parametrize("arch,site", COMBOS)
def test_host_vars_segment_ids_are_what_the_configs_apply(arch, site):
    """On the dedicated N/S tier the per-node ids live in host_vars
    ``network_roles[<role>].bond_overrides[<bond>].segment_id``; they must be
    the ids rendered, on a bond whose ``bond_descriptions`` names the node
    the topology cables it to."""
    site_dir = _site_dir(arch, site)
    segments, _ = shipped_segments(site_dir)
    rendered = {(s.switch, s.bond): (s.local_id, s.node) for s in segments}
    overrides = host_vars_overrides(site_dir)
    assert {k: v for k, v in rendered.items() if k in overrides} == overrides


# -- renamed GPU servers: the allocator's role-band fallback at real scale --

RENAMED_ARCH, RENAMED_SITE = "2-4-5-800", "largescale"
RENAMED_GPU_SERVERS = 144
_FALLBACK_BAND = range(700_001, 800_000)
_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".venv*", ".pytest_cache", "__pycache__", "archive", "input",
    "output")


def _rename_gpu_servers(xlsx):
    """Rename every GPU server to ``server-N`` in workbook order; {old: new}.

    ``server-N`` matches no ``_named_segment_esi`` pattern. Under the
    pre-#112 ``% 90000`` hash, ``server-53`` and ``server-102`` both map to
    local-id 752270.
    """
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    hosts = ep._read_intake_node_rows(
        wb["Host Data"], ep._INTAKE_HOST_FIELD_MAP)
    gpus = [h["name"] for h in hosts
            if h.get("role") == "gpu" and h.get("status") != "Air"]
    names = {old: f"server-{i}" for i, old in enumerate(gpus, 1)}
    wb = openpyxl.load_workbook(xlsx)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value in names:
                    cell.value = names[cell.value]
    wb.save(xlsx)
    return names


@pytest.fixture(scope="module")
def renamed_site(tmp_path_factory):
    """Generate the renamed site as ``make generate`` does, in a copy of the
    tool, so nothing under this tree's ``input/`` or ``output/`` changes."""
    if not shutil.which("ansible-playbook"):
        pytest.skip("ansible-playbook required")
    root = tmp_path_factory.mktemp("era179") / "net-configurator"
    shutil.copytree(NC, root, ignore=_COPY_IGNORE)
    xlsx = root / "input" / RENAMED_ARCH / RENAMED_SITE / f"{RENAMED_ARCH}.xlsx"
    xlsx.parent.mkdir(parents=True)
    shutil.copy(NC / "input" / RENAMED_ARCH / RENAMED_SITE / xlsx.name, xlsx)
    names = _rename_gpu_servers(xlsx)
    site_dir = root / "output" / RENAMED_ARCH / RENAMED_SITE
    env = {**os.environ, "ANSIBLE_LOCALHOST_WARNING": "false"}
    for cmd in (
        [sys.executable, "scripts/excel_parser.py",
         "--arch", RENAMED_ARCH, "--site", RENAMED_SITE],
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", str(site_dir / "inventory" / "hosts"),
         "-e", f"config_output_dir={site_dir / 'configs'}"],
        [sys.executable, "scripts/topology_generator.py", "generate",
         "--arch", RENAMED_ARCH, "--site", RENAMED_SITE],
    ):
        res = subprocess.run(cmd, cwd=root, env=env, capture_output=True,
                             text=True, timeout=900)
        assert res.returncode == 0, (res.stdout + res.stderr)[-4000:]
    return names, site_dir


def test_every_renamed_gpu_server_takes_the_fallback_band(renamed_site):
    names, site_dir = renamed_site
    assert len(names) == RENAMED_GPU_SERVERS
    segments, problems = shipped_segments(site_dir)
    assert not problems, f"cannot attribute {problems[:10]}"
    assert not {s.node for s in segments} & names.keys()
    ids = {s.node: s.local_id for s in segments if s.node in names.values()}
    assert ids.keys() == set(names.values())
    outside = {n: i for n, i in ids.items() if i not in _FALLBACK_BAND}
    assert not outside


def test_renamed_gpu_servers_keep_segment_ids_one_to_one(renamed_site):
    _, site_dir = renamed_site
    segments, problems = shipped_segments(site_dir)
    assert not problems, f"cannot attribute {problems[:10]}"
    bad = violations(segments)
    assert not bad, f"{len(bad)} violations: {bad[:10]}"
    rendered = {(s.switch, s.bond): (s.local_id, s.node) for s in segments}
    overrides = host_vars_overrides(site_dir)
    assert {k: v for k, v in rendered.items() if k in overrides} == overrides


def _seg(switch, bond, local_id, node, host_bond="bond0"):
    return Segment(switch, bond, local_id, node, host_bond)


def test_one_bond_repeating_its_id_on_both_leaves_is_valid():
    assert violations([
        _seg("cl-01", "bond1s0", 1001, "su-01-node-01"),
        _seg("cl-02", "bond1s0", 1001, "su-01-node-01"),
        _seg("cl-01", "bond2s0", 800001, "support-01"),
        _seg("cl-02", "bond2s0", 800001, "support-01"),
        _seg("cl-01", "bond2s1", 1800001, "support-01", "bond1"),
        _seg("cl-02", "bond2s1", 1800001, "support-01", "bond1"),
    ]) == []


def test_two_endpoints_sharing_an_id_is_rejected():
    bad = violations([
        _seg("cl-01", "bond1s0", 700001, "dev001x"),
        _seg("cl-03", "bond1s0", 700001, "dev002x"),
    ])
    assert any("local-id 700001 on" in v for v in bad)


def test_two_bonds_of_one_node_sharing_an_id_is_rejected():
    bad = violations([
        _seg("cl-01", "bond2s0", 800001, "support-01", "bond0"),
        _seg("cl-01", "bond2s1", 800001, "support-01", "bond1"),
    ])
    assert any("local-id 800001 on" in v for v in bad)
    assert any("cl-01: local-id 800001 on" in v for v in bad)


def test_leaves_disagreeing_on_one_bonds_id_is_rejected():
    bad = violations([
        _seg("cl-01", "bond1s0", 1001, "su-01-node-01"),
        _seg("cl-02", "bond1s0", 1002, "su-01-node-01"),
    ])
    assert any("carries [1001, 1002]" in v for v in bad)


@pytest.mark.parametrize("local_id", [0, 16_777_216])
def test_local_id_outside_the_nvue_range_is_rejected(local_id):
    assert any("outside 1..16777215" in v
               for v in violations([_seg("cl-01", "bond1s0", local_id, "n")]))
