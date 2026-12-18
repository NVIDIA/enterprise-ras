# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""validate-ping-matrix resolves every host's VRF from its declared role.

ERA-218: the VRF selectors distinguished storage from everything else, so a
support host always took `cpu_vrf`. With the Support VLAN in another VRF its
own gateway was probed as CROSS-VRF (a healthy PASS read as a leak) and the
CPU gateway as same-VRF; host-to-host pairs had the same omission, and the
readiness probe waited on the CPU gateway whatever the source's VRF. Compute
uses `cpu_vrf`, support `support_vrf`, storage `storage_vrf`.
"""
import re
import shlex
from pathlib import Path

import yaml
from jinja2 import Environment

REPO = Path(__file__).resolve().parent.parent
PLAYBOOK = REPO / "playbooks" / "validate-ping-matrix.yml"
FIRE_TASK = "Push and fire ping scripts (parallel)"

GATEWAYS = {"cpu_vlan": 300, "cpu_gateway": "172.16.178.1",
            "support_vlan": 400, "support_gateway": "172.16.179.1",
            "storage_vlan": 500, "storage_gateway": "172.16.180.1"}
DEVICES = {
    "gpu-01": {"role": "compute", "bond_ip": "172.16.178.201/24"},
    "storage-01": {"role": "storage", "bond_ip1": "172.16.180.101/24"},
    "support-01": {"role": "support", "bond_ip1": "172.16.179.11/24"},
}
SAME, CROSS = "INBAND", "CROSS-VRF"


def _common(cpu, support, storage):
    return dict(GATEWAYS, cpu_vrf=cpu, support_vrf=support, storage_vrf=storage)


def _script(item, common, devices=DEVICES):
    env = Environment(extensions=["jinja2.ext.do"])
    env.filters["regex_replace"] = lambda v, p, r: re.sub(p, r, str(v))
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    tasks = {t["name"]: t for t in yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"]}
    mod = tasks[FIRE_TASK]["ansible.builtin.shell"]
    hosts = sorted(devices)
    return env.from_string(mod["cmd"] + mod["stdin"]).render(
        item=item, server_groups=hosts, devices=devices, common=common,
        hostvars={h: {"ansible_host": f"192.168.200.{i + 10}"}
                  for i, h in enumerate(hosts)})


def _probes(script):
    """{target label: (probe fn, tag)} for every probe the script emits."""
    return {m[1]: (m[0], m[2]) for m in re.findall(
        r'^\s*(_px?) \S+ \S+ && echo "PASS\|[^|]*\|([\w-]+)\|[^|]*\|([\w-]+)"',
        script, re.M)}


def _waits_on(script):
    return re.findall(r"^_wait_gateway (\S+) (\S+)", script, re.M)


def _probe(tag):
    return ("_px", tag) if tag == CROSS else ("_p", tag)


def test_support_in_the_storage_vrf_expects_its_own_gateway_not_the_cpu_one():
    probes = _probes(_script("support-01", _common("INBAND", "STORAGE", "STORAGE")))
    assert probes["support-gw"] == _probe("INBAND-gw")
    assert probes["cpu-gw"] == _probe(CROSS)


def test_support_in_the_storage_vrf_classifies_host_pairs_by_role():
    common = _common("INBAND", "STORAGE", "STORAGE")
    support = _probes(_script("support-01", common))
    assert support["gpu-01"] == _probe(CROSS)
    assert support["storage-01"] == _probe(SAME)
    assert _probes(_script("gpu-01", common))["support-01"] == _probe(CROSS)
    storage = _probes(_script("storage-01", common))
    assert storage["support-01"] == _probe(SAME)
    assert storage["support-gw"] == _probe("INBAND-gw")
    assert storage["cpu-gw"] == _probe(CROSS)


def test_support_in_a_vrf_of_its_own_is_isolated_from_every_other_role():
    common = _common("INBAND", "SUPPORT", "INBAND")
    support = _probes(_script("support-01", common))
    assert support["gpu-01"] == _probe(CROSS)
    assert support["storage-01"] == _probe(CROSS)
    assert support["cpu-gw"] == _probe(CROSS)
    assert support["support-gw"] == _probe("INBAND-gw")
    for src in ("gpu-01", "storage-01"):
        probes = _probes(_script(src, common))
        assert probes["support-01"] == _probe(CROSS), src
        assert probes["support-gw"] == _probe(CROSS), src
        assert probes["cpu-gw"] == _probe("INBAND-gw"), src


def test_support_sharing_the_cpu_vrf_keeps_same_vrf_expectations():
    common = _common("INBAND", "INBAND", "STORAGE")
    support = _probes(_script("support-01", common))
    assert support["gpu-01"] == _probe(SAME)
    assert support["storage-01"] == _probe(CROSS)
    assert support["cpu-gw"] == _probe("INBAND-gw")
    assert support["support-gw"] == _probe("INBAND-gw")
    assert _probes(_script("gpu-01", common))["support-01"] == _probe(SAME)
    assert _probes(_script("storage-01", common))["support-01"] == _probe(CROSS)


def test_readiness_probe_waits_on_the_gateway_of_the_sources_own_role():
    for vrfs in (("INBAND", "STORAGE", "STORAGE"), ("INBAND", "INBAND", "STORAGE"),
                 ("INBAND", "INBAND", "INBAND")):
        common = _common(*vrfs)
        assert _waits_on(_script("gpu-01", common)) == [
            ("172.16.178.1", "172.16.178.201")], vrfs
        assert _waits_on(_script("support-01", common)) == [
            ("172.16.179.1", "172.16.179.11")], vrfs
        assert _waits_on(_script("storage-01", common)) == [
            ("172.16.180.1", "172.16.180.101")], vrfs


def test_k8s_role_and_unroled_support_names_take_the_support_vrf():
    devices = dict(DEVICES, **{"k8s-01": {"role": "k8s", "bond_ip1": "172.16.179.12/24"},
                               "bcm-01": {"bond_ip1": "172.16.179.13/24"}})
    common = _common("INBAND", "STORAGE", "STORAGE")
    compute = _probes(_script("gpu-01", common, devices))
    assert compute["k8s-01"] == _probe(CROSS)
    assert compute["bcm-01"] == _probe(CROSS)
    support = _probes(_script("support-01", common, devices))
    assert support["k8s-01"] == _probe(SAME)
    assert support["bcm-01"] == _probe(SAME)
    unroled = _probes(_script("bcm-01", common, devices))
    assert unroled["gpu-01"] == _probe(CROSS)
    assert unroled["support-gw"] == _probe("INBAND-gw")
