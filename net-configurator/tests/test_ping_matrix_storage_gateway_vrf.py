# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""validate-ping-matrix classifies the CPU/support gateway probes by VRF.

Air run for !395 (2026-11-11): on a workbook with L2 storage in its own
STORAGE VRF, storage-01 probed the INBAND CPU and support gateways as
same-VRF reachability checks, so the isolation the fabric enforces showed up
as two "unexpected" failures. From a storage host in a different VRF those
probes are isolation checks (CROSS-VRF, a PASS is a leak); they are kept, not
dropped, and the storage-gateway and host-to-host probes are unchanged.
"""
import re
import shlex
from pathlib import Path

import yaml
from jinja2 import Environment

REPO = Path(__file__).resolve().parent.parent
PLAYBOOK = REPO / "playbooks" / "validate-ping-matrix.yml"
FIRE_TASK = "Push and fire ping scripts (parallel)"

INBAND = {"cpu_vlan": 100, "cpu_vrf": "INBAND", "cpu_gateway": "172.16.178.1",
          "support_vlan": 300, "support_vrf": "INBAND",
          "support_gateway": "172.16.179.1"}
DEVICES = {
    "gpu-01": {"role": "compute", "bond_ip": "172.16.178.201/24"},
    "storage-01": {"role": "storage", "bond_ip1": "172.16.180.101/24"},
    "support-01": {"role": "support", "bond_ip1": "172.16.179.11/24"},
}


def _script(item, common):
    env = Environment(extensions=["jinja2.ext.do"])
    env.filters["regex_replace"] = lambda v, p, r: re.sub(p, r, str(v))
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    tasks = {t["name"]: t for t in yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"]}
    mod = tasks[FIRE_TASK]["ansible.builtin.shell"]
    hosts = sorted(DEVICES)
    return env.from_string(mod["cmd"] + mod["stdin"]).render(
        item=item, server_groups=hosts, devices=DEVICES, common=common,
        hostvars={h: {"ansible_host": f"192.168.200.{i + 10}"}
                  for i, h in enumerate(hosts)})


def _gw_probes(script):
    """{gateway label: (probe fn, tag)} for every gateway probe emitted."""
    return {m[2]: (m[0], m[3]) for m in re.findall(
        r"^\s*(_px?) (\S+) \S+ && echo \"PASS\|[^|]*\|(\w+-gw)\|[^|]*\|([\w-]+)\"",
        script, re.M)}


def test_storage_host_in_its_own_vrf_expects_inband_gateways_isolated():
    common = dict(INBAND, storage_vlan=500, storage_vrf="STORAGE",
                  storage_gateway="172.16.180.1")
    assert _gw_probes(_script("storage-01", common)) == {
        "cpu-gw": ("_px", "CROSS-VRF"),
        "support-gw": ("_px", "CROSS-VRF"),
        "storage-gw": ("_p", "STORAGE-gw"),
    }


def test_inband_sources_still_expect_their_gateways():
    common = dict(INBAND, storage_vlan=500, storage_vrf="STORAGE",
                  storage_gateway="172.16.180.1")
    for item in ("gpu-01", "support-01"):
        assert _gw_probes(_script(item, common)) == {
            "cpu-gw": ("_p", "INBAND-gw"),
            "support-gw": ("_p", "INBAND-gw"),
        }, item


def test_storage_merged_into_inband_still_expects_the_gateways():
    common = dict(INBAND, storage_vlan=500, storage_vrf="INBAND",
                  storage_gateway="172.16.180.1")
    assert _gw_probes(_script("storage-01", common)) == {
        "cpu-gw": ("_p", "INBAND-gw"),
        "support-gw": ("_p", "INBAND-gw"),
        "storage-gw": ("_p", "STORAGE-gw"),
    }
