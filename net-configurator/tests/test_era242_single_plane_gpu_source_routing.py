# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
ERA-242 / ADR-0176 -- single-plane aggregate Air GPU hosts get one
`from <NIC-IP>/32` rule and one default route in its own table per
addressed GPU NIC.

Before: one subnet-wide rule on the first NIC only, pointing at table
`gpu_vlan` whose sole default leaves eth3. With `arp_filter=1` (ADR-0026)
the eth4 address could not answer ARP and its replies left eth3.

The fixture is the 2-4-3-200 SU2 single-plane aggregate site the Air
diagnosis used (8 hosts, eth3/eth4, 192.168.110.0/24, gateway .1, VLAN 900).
The egress and forwarding tests run the rendered netplan through an offline
model of Linux policy routing and the `arp_filter`/`arp_ignore` checks; they
are not runtime proof (no namespace, Air, physical NIC or RDMA).
"""
import hashlib
import importlib.util
import ipaddress
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load_air_deploy():
    spec = importlib.util.spec_from_file_location("air_deploy", SCRIPTS / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


air_deploy = _load_air_deploy()

COMMON = {
    "cpu_network": "172.16.178.0/24", "cpu_gateway": "172.16.178.1", "cpu_vlan": 300,
    "gpu_network": "192.168.110.0/24", "gpu_gateway": "192.168.110.1", "gpu_vlan": 900,
}
GPU_GATEWAY = COMMON["gpu_gateway"]
SWITCH_SVI = "192.168.110.2"  # the leaf's own SVI address; source of its ARP requests
IFACES = {"cpu": ["eth1", "eth2"], "gpu": ["eth3", "eth4"], "oob": ["eth0"]}


def _host(i):
    return {
        "role": "compute",
        "eth0_ip": f"192.168.200.{14 + i}",
        "interfaces": IFACES,
        "bond_ip": f"172.16.178.{201 + i}/24",
        "gpu_ips": [f"192.168.110.{50 + 2 * i}/24", f"192.168.110.{51 + 2 * i}/24"],
    }


HOSTS = {f"su-0{1 + i // 4}-node-0{1 + i % 4}": _host(i) for i in range(8)}
NODE, DEV = "su-01-node-01", HOSTS["su-01-node-01"]


def _netplan(name, dev, common=COMMON):
    return yaml.safe_load(air_deploy._render_server_netplan(name, dev, common))


# --------------------------------------------------------------------------
# Render: one /32 rule + one default per addressed NIC, distinct tables
# --------------------------------------------------------------------------

def test_each_addressed_gpu_nic_has_its_own_rule_table_and_route():
    eths = _netplan(NODE, DEV)["network"]["ethernets"]
    tables = []
    for iface, cidr in zip(IFACES["gpu"], DEV["gpu_ips"]):
        nic = eths[iface]
        assert nic["addresses"] == [cidr]
        ip = cidr.split("/")[0]
        assert len(nic["routing-policy"]) == 1 and len(nic["routes"]) == 1, iface
        table = nic["routing-policy"][0]["table"]
        assert nic["routing-policy"] == [{"from": f"{ip}/32", "table": table}], iface
        assert nic["routes"] == [{"to": "0.0.0.0/0", "via": GPU_GATEWAY, "table": table}], iface
        tables.append(table)
    # eth3 keeps the gpu_vlan table it always used; eth4 takes the next one.
    assert tables == [900, 901]


def test_only_addressed_gpu_nics_get_policy():
    dev = dict(DEV, interfaces={**IFACES, "gpu": ["eth3", "eth4", "eth5"]})
    eths = _netplan(NODE, dev)["network"]["ethernets"]
    assert eths["eth5"] == {"dhcp4": False, "optional": True}
    rules = [r for i in ("eth3", "eth4", "eth5") for r in eths[i].get("routing-policy", [])]
    assert len(rules) == len(DEV["gpu_ips"])


def test_gpu_tables_never_collide_with_the_cpu_table_or_kernel_tables():
    common = dict(COMMON, gpu_vlan=252, cpu_vlan=253 + 3)
    dev = dict(DEV, interfaces={**IFACES, "gpu": [f"eth{n}" for n in range(3, 9)]},
               gpu_ips=[f"192.168.110.{50 + n}/24" for n in range(6)])
    cfg = _netplan(NODE, dev, common)["network"]
    gpu_tables = [cfg["ethernets"][f"eth{n}"]["routing-policy"][0]["table"] for n in range(3, 9)]
    cpu_table = cfg["bonds"]["bond0"]["routing-policy"][0]["table"]
    assert cpu_table == 256
    assert gpu_tables == [252, 257, 258, 259, 260, 261]
    assert len(set(gpu_tables)) == len(gpu_tables)


# --------------------------------------------------------------------------
# Offline Linux policy-routing model
# --------------------------------------------------------------------------

class _HostModel:
    """Linux lookup over a rendered netplan: the local table (own addresses
    leave by `lo`), rules in netplan order, then main. A route whose device mismatches a bound `oif` is not
    a result and lookup continues with the next rule, as in fib lookup."""

    def __init__(self, cfg):
        net = cfg["network"]
        links = dict(net.get("ethernets", {}))
        links.update(net.get("bonds", {}))
        self.addrs, self.rules, self.tables = {}, [], {"main": []}
        for dev, spec in links.items():
            for cidr in spec.get("addresses", []):
                iface = ipaddress.ip_interface(cidr)
                self.addrs[str(iface.ip)] = dev
                self.tables["main"].append((iface.network, dev, None))
            for rule in spec.get("routing-policy", []):
                self.rules.append((ipaddress.ip_network(rule["from"]), rule["table"]))
            for rt in spec.get("routes", []):
                self.tables.setdefault(rt.get("table", "main"), []).append(
                    (ipaddress.ip_network(rt["to"]), dev, rt.get("via")))

    def route(self, src, dst, oif=None):
        src, dst = ipaddress.ip_address(src), ipaddress.ip_address(dst)
        if oif is None and str(dst) in self.addrs:
            return ("lo", None)
        order = [t for net, t in self.rules if src in net] + ["main"]
        for table in order:
            hits = [r for r in self.tables.get(table, [])
                    if dst in r[0] and (oif is None or r[1] == oif)]
            if hits:
                return max(hits, key=lambda r: r[0].prefixlen)[1:]
        return None

    def egress(self, src, dst, oif=None):
        hit = self.route(src, dst, oif)
        return hit[0] if hit else None

    def answers_arp(self, dev, target, requester):
        # arp_ignore=1: only the NIC that owns `target`; arp_filter=1: only
        # when the route back to the requester (from target) leaves `dev`.
        return self.addrs.get(target) == dev and self.egress(target, requester) == dev


def _models():
    return {n: _HostModel(_netplan(n, d)) for n, d in HOSTS.items()}


def _endpoints():
    return [(n, iface, cidr.split("/")[0])
            for n, d in HOSTS.items() for iface, cidr in zip(IFACES["gpu"], d["gpu_ips"])]


# --------------------------------------------------------------------------
# Egress selection
# --------------------------------------------------------------------------

@pytest.mark.parametrize("dst", ["192.168.110.64", "10.0.0.9", GPU_GATEWAY])
def test_eth4_sourced_traffic_selects_eth4(dst):
    host = _models()[NODE]
    eth4_ip = DEV["gpu_ips"][1].split("/")[0]
    assert host.route(eth4_ip, dst) == ("eth4", GPU_GATEWAY)


def test_every_gpu_source_selects_its_own_nic():
    """Ordinary (unbound) lookups from each of the 16 GPU addresses to the
    14 on other hosts. Before the fix every eth4 source left eth3."""
    models = _models()
    lookups = [(a, b) for a in _endpoints() for b in _endpoints() if a[0] != b[0]]
    assert len(lookups) == 224
    wrong = [(a, b) for a, b in lookups if models[a[0]].egress(a[2], b[2]) != a[1]]
    assert not wrong, f"{len(wrong)}/224 lookups leave the wrong NIC"


def test_same_host_gpu_addresses_are_delivered_locally():
    models = _models()
    for a in _endpoints():
        for b in _endpoints():
            if a[0] == b[0] and a != b:
                assert models[a[0]].egress(a[2], b[2]) == "lo"

# --------------------------------------------------------------------------
# Forwarding: device-bound NIC-to-NIC probes across the 8-host site
# --------------------------------------------------------------------------

def _probe(models, a, a_if, a_ip, b, b_if, b_ip):
    """A ping -I a_if b_ip. Through the GPU gateway the leaf ARPs for both
    ends from its SVI; each end must answer on, and reply out of, its NIC."""
    return (models[a].egress(a_ip, b_ip, oif=a_if) == a_if
            and models[b].answers_arp(b_if, b_ip, SWITCH_SVI)
            and models[b].egress(b_ip, a_ip) == b_if
            and models[a].answers_arp(a_if, a_ip, SWITCH_SVI))


def test_bound_peer_probes_forward_between_every_gpu_nic_pair():
    models = _models()
    probes = [(a, b) for a in _endpoints() for b in _endpoints() if a[0] != b[0]]
    assert len(probes) == 224
    failed = [(a, b) for a, b in probes if not _probe(models, *a, *b)]
    assert not failed, f"{len(failed)}/224 bound probes fail, e.g. {failed[:2]}"


def test_every_gpu_nic_reaches_its_gateway():
    """Control: bound gateway probes passed 16/16 in Air before and after the
    fix (the gateway learns the host from its own ARP request), so this only
    checks that each bound source still leaves its NIC."""
    models = _models()
    for name, iface, ip in _endpoints():
        assert models[name].egress(ip, GPU_GATEWAY, oif=iface) == iface, (name, iface)

# --------------------------------------------------------------------------
# Invariants: ARP sysctls and dual-plane / per-rail bytes
# --------------------------------------------------------------------------

def test_arp_sysctls_unchanged():
    cmds = air_deploy.build_server_ni_commands(NODE, DEV, COMMON)
    assert [c for c in cmds if c.startswith("sysctl -w net.ipv4.conf.all.arp")] == [
        "sysctl -w net.ipv4.conf.all.arp_ignore=1",
        "sysctl -w net.ipv4.conf.all.arp_announce=2",
        "sysctl -w net.ipv4.conf.all.arp_filter=1",
    ]
    assert ("cat > /etc/sysctl.d/90-arp-flux.conf <<'EOF'\n"
            "net.ipv4.conf.all.arp_ignore=1\nnet.ipv4.conf.all.arp_announce=2\n"
            "net.ipv4.conf.all.arp_filter=1\nEOF") in cmds


def _gnic(iface, ip, gw, table, plane):
    return {"iface": iface, "plane": plane, "ip": ip, "gateway": gw, "table": table}


DUAL_PLANE_DEV = {
    "role": "compute", "eth0_ip": "192.168.200.14", "bond_ip": "172.16.178.201/24",
    "interfaces": {"cpu": ["eth1", "eth2"], "gpu": ["eth3", "eth4", "eth5", "eth6"]},
    "gpu_ips": ["192.168.0.5/24", "192.168.0.6/24", "192.168.16.5/24", "192.168.16.6/24"],
    "gpu_interfaces": [
        _gnic("eth3", "192.168.0.5/24", "192.168.0.1", 900, "plane1"),
        _gnic("eth4", "192.168.0.6/24", "192.168.0.1", 901, "plane1"),
        _gnic("eth5", "192.168.16.5/24", "192.168.16.1", 1000, "plane2"),
        _gnic("eth6", "192.168.16.6/24", "192.168.16.1", 1001, "plane2"),
    ],
}
PER_RAIL_DEV = dict(DUAL_PLANE_DEV, gpu_interfaces=[
    _gnic("eth3", "192.168.0.5/24", "192.168.0.1", 900, "rail1"),
    _gnic("eth4", "192.168.1.5/24", "192.168.1.1", 901, "rail2"),
])

# sha256 of the netplan and of the full Node-Instruction command list at
# ca52184b, before ERA-242. These branches must stay byte-identical.
FROZEN = {
    "dual_plane": ("4050cf6187f0dff8b3be2945a96e64d9b6fbcec67a149bb7fb3fe6f7a779df4c", "c30ff98be4f5cc370f2a7ba92bfaa158091d8f12faf48fdb4730d2923da33b28"),  # pragma: allowlist secret
    "per_rail": ("555cd56611eaa55555a34171a285ada50b4a206056b9d4beaee2a2b4b635e645", "055be251883248872d89d15dcc88d30eedd0e7f3d01bee1d63ae1a330ec7a8b2"),  # pragma: allowlist secret
}


def _digests(dev):
    netplan = air_deploy._render_server_netplan(NODE, dev, COMMON)
    cmds = "\n".join(air_deploy.build_server_ni_commands(NODE, dev, COMMON))
    return (hashlib.sha256(netplan.encode()).hexdigest(),
            hashlib.sha256(cmds.encode()).hexdigest())


@pytest.mark.parametrize("name,dev", [("dual_plane", DUAL_PLANE_DEV), ("per_rail", PER_RAIL_DEV)])
def test_structured_gpu_rendering_is_byte_identical(name, dev):
    assert _digests(dev) == FROZEN[name]
