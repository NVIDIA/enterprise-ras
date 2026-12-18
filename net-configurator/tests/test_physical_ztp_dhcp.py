# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""H5 / GitLab #93: physical (`Deploy in Air = No`) ZTP is supported in nc-v8.

Before this, a physical site was generated as if it were an Air sim, and its
ZTP server could not provision a real switch:

* dnsmasq rendered every static-IP switch as ``dhcp-host=<mac>,<host>,ignore``,
  so the server refused the very DISCOVER that starts ZTP;
* the inventory carried the Air infra nodes (``oob-server-01``,
  ``external-conn``) and an ``eth1`` air-mgmt (172.20.0.0/24) ZTP interface
  that does not exist off Air;
* in L3 OOB mode the ZTP server had no interface on the OOB subnet the
  switches actually DHCP on.

Each case generates a throwaway copy of the tool tree from a shipped workbook,
then renders the real dnsmasq templates with Ansible against the generated
inventory.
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

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402
import isolated_tree  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ARCH = "2-4-3-200"
AIR_ONLY_INFRA = {"oob-server-01", "external-conn"}
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook") or str(Path(sys.executable).parent / "ansible-playbook")


def _set_ztp_mac(wb, name, mac):
    ws, cols, first = workbook_access.sheet_table(wb, "Switch Data")
    for r in range(first, ws.max_row + 1):
        if str(ws.cell(r, cols["name"]).value or "").strip() == name:
            ws.cell(r, cols["ztp mac address"]).value = mac
            return
    raise AssertionError(f"no Switch Data row for {name}")


def _groups(hosts_text):
    groups, current = {}, None
    for line in hosts_text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            groups[current] = []
        elif line and current and not line.startswith("#") and ":" not in current:
            groups[current].append(line.split()[0])
    return groups


def _site(tmp_path, deploy_in_air, oob_mode):
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, ARCH)
    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, "deploy_in_air", "Yes" if deploy_in_air else "No")
    workbook_access.set_setting(wb, "oob_uplink_mode", oob_mode)
    switches = {}
    for i, row in enumerate(r for r in workbook_access.node_rows(wb)
                            if r["is_switch"] and r.get("mgmt_ip")):
        mac = f"48:b0:2d:aa:01:{i + 1:02x}"
        _set_ztp_mac(wb, str(row["name"]), mac)
        switches[str(row["name"])] = (mac, str(row["mgmt_ip"]))
    wb.save(xlsx)
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                        "--site", "default", "--skip-validate"],
                       cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    inv = dst / "output" / ARCH / "default" / "inventory"
    return dst, inv, switches


def _render(tmp_path, dst, inv):
    out = tmp_path / "rendered"
    out.mkdir()
    tpl = dst / "roles" / "ztp-server" / "templates"
    play = tmp_path / "render.yml"
    play.write_text(yaml.safe_dump([{
        "hosts": "localhost", "gather_facts": False, "connection": "local",
        "tasks": [{"template": {"src": str(tpl / name), "dest": str(out / name[:-3])}}
                  for name in ("dnsmasq-ztp.conf.j2", "dnsmasq.conf.j2")],
    }]))
    r = subprocess.run([ANSIBLE_PLAYBOOK, "-i", str(inv / "hosts"), str(play)],
                       cwd=dst, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    return (out / "dnsmasq-ztp.conf").read_text(), (out / "dnsmasq.conf").read_text()


@pytest.mark.parametrize("oob_mode", ["L3", "L2"])
def test_physical_site_reserves_each_switch_on_a_listening_ztp_subnet(tmp_path, oob_mode):
    dst, inv, switches = _site(tmp_path, deploy_in_air=False, oob_mode=oob_mode)
    main = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    ifaces = main["ztp_interfaces"]
    assert ifaces, "a physical site needs at least one ZTP interface"
    air = ipaddress.ip_network(main["air_mgmt_subnet"])
    for i in ifaces:
        net = ipaddress.ip_network(i["network"])
        assert i["purpose"] != "air-mgmt" and not net.overlaps(air), i
        assert ipaddress.ip_address(i["ip"]) in net, i
        pool = (ipaddress.ip_address(i["dhcp_range_start"]), ipaddress.ip_address(i["dhcp_range_end"]))
        assert not pool[0] <= ipaddress.ip_address(i["ip"]) <= pool[1], \
            f"the ZTP server's own address {i['ip']} is inside its DHCP pool {pool}"
    assert main["air_mgmt_subnet"] not in main["ztp_allow_subnets"]
    assert main["ztp_server_ip"] == ifaces[0]["ip"], \
        "setup-ztp-server and the IP report must name the address DHCP option 239 serves"

    ztp_conf, base_conf = _render(tmp_path, dst, inv)
    assert ",ignore" not in ztp_conf
    listening = {m.group(1): m.group(2) for m in re.finditer(
        r"^dhcp-range=interface:(\S+?),(\S+?),", base_conf, re.M)}
    assert set(listening) == {i["name"] for i in ifaces}
    for i in ifaces:
        assert f"dhcp-option=interface:{i['name']},239,http://{i['ip']}/scripts/ztp.sh" in base_conf
    nets = [ipaddress.ip_network(i["network"]) for i in ifaces]
    for name, (mac, ip) in switches.items():
        hostname = yaml.safe_load((inv / "host_vars" / f"{name}.yml").read_text()).get("hostname", name)
        assert f"dhcp-host={mac},{hostname},{ip},12h" in ztp_conf, name
        assert any(ipaddress.ip_address(ip) in n for n in nets), \
            f"{name} {ip} is outside every ZTP subnet; its reservation could never be offered"


@pytest.mark.parametrize("oob_mode,kept", [("L3", {"external-dhcp", "utility"}), ("L2", {"dhcp-oob"})])
def test_physical_site_has_no_air_only_infra_nodes(tmp_path, oob_mode, kept):
    _, inv, _ = _site(tmp_path, deploy_in_air=False, oob_mode=oob_mode)
    groups = _groups((inv / "hosts").read_text())
    infra = set(groups.get("dhcp", [])) | set(groups.get("oob_server", [])) | set(groups.get("jump", []))
    assert infra == kept
    assert not groups.get("oob_server")
    for name in AIR_ONLY_INFRA:
        assert not (inv / "host_vars" / f"{name}.yml").exists(), name


def test_switching_a_site_to_physical_sweeps_its_air_only_host_vars(tmp_path):
    dst, inv, _ = _site(tmp_path, deploy_in_air=True, oob_mode="L2")
    assert (inv / "host_vars" / "oob-server-01.yml").exists()
    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, "deploy_in_air", "No")
    wb.save(xlsx)
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                        "--site", "default", "--skip-validate"],
                       cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert not (inv / "host_vars" / "oob-server-01.yml").exists()


@pytest.mark.parametrize("oob_mode", ["L3", "L2"])
def test_air_site_keeps_its_air_mgmt_ztp_interface(tmp_path, oob_mode):
    _, inv, _ = _site(tmp_path, deploy_in_air=True, oob_mode=oob_mode)
    main = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    assert main["ztp_interfaces"][0]["purpose"] == "air-mgmt"
    assert main["air_mgmt_subnet"] in main["ztp_allow_subnets"]


def _fragmented_site(oob_mode):
    """13 hosts with three physical OOB clients each and a 38-address largest gap."""
    settings = {"deploy_in_air": "No", "oob_uplink_mode": oob_mode}
    vlans = [{"name": "OOB", "id": 200, "vni": 285200, "vrf": "OOB",
              "subnet": "192.168.200.0/25", "gateway": "192.168.200.1"}]
    nodes = [{"role": "OOB Switch", "name": "oob-switch-01", "category": "oob-switch",
              "status": "Active", "mgmt_ip": "192.168.200.10", "oob_vlan": "200"}]
    if oob_mode == "L2":
        # L2 has no L3 infrastructure reservations at .77 and .100.
        nodes[0].update(mgmt_ip="192.168.200.77", oob_svi="192.168.200.100")
    nodes.extend({"name": f"gpu-{i}", "role": "GPU", "category": "gpu", "status": "Active",
                  "mgmt_ip": f"192.168.200.{i}"} for i in range(26, 39))
    return settings, vlans, nodes


@pytest.mark.parametrize("oob_mode,ztp_ip", [("L3", "192.168.200.100"), ("L2", "192.168.200.78")])
def test_physical_fragmented_pool_survives_inventory_and_render(tmp_path, oob_mode, ztp_ip):
    import excel_parser
    import validate_excel

    settings, vlans, nodes = _fragmented_site(oob_mode)
    rows = [{"system_name": node["name"], "nic_port": port, "display_in_air": False,
             "switch_name": "oob-switch-01"} for node in nodes[1:] for port in ("lom1", "lom2", "dpu")]
    clients = excel_parser.oob_dhcp_client_count(rows, settings=settings)
    assert clients == 39
    plan = excel_parser.plan_infra_addresses(settings, vlans, nodes, oob_dhcp_clients=clients)
    result = validate_excel.ValidationResult()
    validate_excel._check_oob_dhcp_pools(plan, clients, result)
    assert not result.errors, result.errors

    inv = tmp_path / "inventory"
    inv.mkdir()
    (inv / "hosts").write_text("localhost ansible_connection=local\n")
    excel_parser.generate_group_vars(settings, vlans, {}, inv, ARCH, nodes=nodes, wiremap_rows=rows)
    main = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    iface, = main["ztp_interfaces"]
    assert iface["ip"] == ztp_ip
    _, conf = _render(tmp_path, NC, inv)
    ranges = re.findall(r"^dhcp-range=interface:eth1,([\d.]+),([\d.]+),12h$", conf, re.M)
    assert ranges == [("192.168.200.39", "192.168.200.76"), ("192.168.200.101", "192.168.200.101")]
    assert conf.count("dhcp-option=interface:eth1,239,") == 1
    assert conf.count("dhcp-option=interface:eth1,3,") == 1


@pytest.mark.parametrize("mode", ["L2", "L3"])
def test_air_ignores_hidden_cables_but_keeps_management_addresses(tmp_path, mode):
    """The largest free block in this /25 cannot hold 84 physical-only ports."""
    import excel_parser
    import validate_excel

    wb = openpyxl.load_workbook(NC / "input" / ARCH / "default" / f"{ARCH}.xlsx")
    workbook_access.set_setting(wb, "deploy_in_air", "Yes")
    workbook_access.set_setting(wb, "oob_uplink_mode", mode)
    workbook_access.set_vlan_subnet(wb, "OOB", "192.168.200.0/25")
    for sheet, ip in (("Host Data", "ip"), ("Switch Data", "mgmt ip")):
        ws, cols, first = workbook_access.sheet_table(wb, sheet)
        for row in range(first, ws.max_row + 1):
            if str(ws.cell(row, cols[ip]).value).startswith("192.168.200."):
                ws.cell(row, cols["prefix"]).value = 25
    xlsx = tmp_path / f"{ARCH}.xlsx"
    wb.save(xlsx)
    result = validate_excel.validate_excel(str(xlsx))
    assert not result.errors, result.errors

    inv = tmp_path / "inventory"
    excel_parser.process_excel_template(xlsx, inv)
    main = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    air, *oob = main["ztp_interfaces"]
    assert air["network"] == main["air_mgmt_subnet"]
    assert all("dhcp_extra_ranges" not in iface for iface in main["ztp_interfaces"])
    if mode == "L2":
        iface, = oob
        assert iface["network"] == "192.168.200.0/25"
        lo, hi = (ipaddress.ip_address(iface[key]) for key in ("dhcp_range_start", "dhcp_range_end"))
        assert not any(lo <= ipaddress.ip_address(d["eth0_ip"]) <= hi for d in main["devices"].values())
    else:
        assert not oob

    # A real management address collision still blocks the same Air workbook.
    hosts = [row for row in workbook_access.node_rows(wb)
             if not row["is_switch"] and str(row.get("mgmt_ip")).startswith("192.168.200.")]
    assert workbook_access.set_node_mgmt_ip(wb, hosts[1]["name"], hosts[0]["mgmt_ip"])
    collision = tmp_path / "duplicate.xlsx"
    wb.save(collision)
    errors = validate_excel.validate_excel(str(collision)).errors
    assert any(hosts[0]["mgmt_ip"] in str(err) for err in errors), errors
