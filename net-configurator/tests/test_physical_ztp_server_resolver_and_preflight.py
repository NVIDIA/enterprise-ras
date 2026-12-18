# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Physical ZTP server: operator resolvers are kept, placeholders stop early (nc-v9 H7, ADR-0174).

(a) The `ztp-server` role replaced `/etc/resolv.conf` with 127.0.0.1 +
    8.8.8.8 / 8.8.4.4 and forwarded dnsmasq only to Google. On a physical
    server that dropped the operator's own resolvers. The resolver tasks of
    the REAL role run here with Ansible against a scratch root.
(b) Physical `switch-ztp-deploy` ran Steps 1-4 and then failed at Step 5 with
    "Could not resolve hostname change_me". The REAL target runs here in an
    isolated tool tree for a physical L2 and L3 site.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import isolated_tree  # noqa: E402
import workbook_access  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ARCH = "2-4-3-200"
ROLE = NC / "roles" / "ztp-server"
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook") or str(Path(sys.executable).parent / "ansible-playbook")
PATHS = ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf")
GOOGLE_RESOLV = ("# DNS configuration for ZTP server\n# Using local dnsmasq for resolution\n"
                 "nameserver 127.0.0.1\n# Fallback to Google DNS\n"
                 "nameserver 8.8.8.8\nnameserver 8.8.4.4\n")
PHYSICAL = [{"name": "eth1", "ip": "192.168.200.100", "network": "192.168.200.0/24",
             "purpose": "mgmt-subnet-1", "dnsmasq_listen": True}]
AIR = [{"name": "eth1", "ip": "172.20.0.5", "network": "172.20.0.0/24",
        "purpose": "air-mgmt", "dnsmasq_listen": True}] + PHYSICAL


# ── (a) resolver ─────────────────────────────────────────────────────────

RESOLVER_KEYS = ("resolv", "ztp_dns", "ztp_physical_server", "ztp_upstream_dns")
SERVICE_MODULES = ("systemd", "service", "command", "pause")


def _is_resolver_task(t):
    """A role task that reads or writes the resolver and touches no service."""
    text = yaml.safe_dump(t)
    if any(m in t for m in SERVICE_MODULES) or "systemctl" in text or "pkill" in text:
        return False
    return any(k in text for k in RESOLVER_KEYS)


def _resolver_tasks():
    return [t for t in yaml.safe_load((ROLE / "tasks" / "main.yml").read_text()) if _is_resolver_task(t)]


def _recorded(t, stubs):
    """Replace a non-resolver task with a call that only records it. A systemd
    or service task becomes the matching `systemctl` call on the stub."""
    mod = t.get("systemd") or t.get("service")
    if isinstance(mod, dict) and mod.get("name"):
        verb = {"stopped": "stop", "started": "start", "restarted": "restart",
                "reloaded": "reload"}.get(mod.get("state"))
        calls = [[verb, mod["name"]]] if verb else []
        if mod.get("enabled") is not None:
            calls.append(["enable" if mod["enabled"] in (True, "yes") else "disable", mod["name"]])
        if not calls:
            calls = [["daemon-reload"]]
        return [{"command": {"argv": [str(stubs / "systemctl")] + c}} for c in calls]
    name = str(t.get("name", "?")).replace("{", "(").replace("}", ")")
    return [{"command": {"argv": [str(stubs / "record"), name]}}]


SYSTEMCTL = """#!/bin/sh
echo "$*" >> "{log}"
case "$1" in
  stop|kill) echo inactive > "{state}/$2" ;;
  start|restart) echo active > "{state}/$2" ;;
  disable) echo disabled > "{state}/$2.enabled" ;;
  enable) echo enabled > "{state}/$2.enabled" ;;
esac
exit 0
"""
RESOLVECTL = """#!/bin/sh
[ -f "{d}/$1" ] || exit 1
cat "{d}/$1"
"""


def _run_role(tmp_path, ztp_interfaces, resolved=None, etc=None, upstream=None,
              resolvectl=None, full=False, inventory=None, host=None):
    """Run the role's resolver tasks against a scratch root. full=True runs the
    whole role task list in order: resolver tasks for real, every other task as
    a recorded call (systemd/service tasks as stub `systemctl` calls).
    resolvectl={"dns": text, "domain": text} is what `resolvectl` prints."""
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "run/systemd/resolve").mkdir(parents=True)
    etc_resolv = root / "etc/resolv.conf"
    if resolved is not None:  # systemd-resolved: stub symlink + upstream list
        (root / "run/systemd/resolve/resolv.conf").write_text(resolved)
        stub = root / "run/systemd/resolve/stub-resolv.conf"
        stub.write_text("nameserver 127.0.0.53\noptions edns0 trust-ad\n")
        etc_resolv.symlink_to(stub)
    elif etc is not None:
        etc_resolv.write_text(etc)
    stubs, state, rc_dir = tmp_path / "stubs", tmp_path / "state", tmp_path / "resolvectl"
    for d in (stubs, state, rc_dir):
        d.mkdir()
    for unit in ("dnsmasq", "systemd-resolved"):
        (state / unit).write_text("active\n")
    calls, record = tmp_path / "systemctl.calls", tmp_path / "tasks.calls"
    for name, body in (("systemctl", SYSTEMCTL.format(log=calls, state=state)),
                       ("resolvectl", RESOLVECTL.format(d=rc_dir)),
                       ("record", f'#!/bin/sh\necho "$*" >> "{record}"\n')):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    for sub, text in (resolvectl or {}).items():
        (rc_dir / sub).write_text(text)
    role_tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    tasks = []
    for t in role_tasks:
        if _is_resolver_task(t):
            tasks.append(t)
        elif full:
            tasks.extend(_recorded(t, stubs))
    text = yaml.safe_dump(tasks)
    for p in PATHS:
        text = text.replace(p, f"{root}{p}")
    tasks = yaml.safe_load(text) + [{"template": {
        "src": str(ROLE / "templates" / "dnsmasq.conf.j2"), "dest": str(tmp_path / "dnsmasq.conf")}}]
    play_vars = {} if inventory else {"ztp_interfaces": ztp_interfaces}
    if upstream is not None:
        play_vars["ztp_upstream_dns"] = upstream
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{"hosts": host or "localhost", "connection": "local",
                                     "gather_facts": False, "vars": play_vars, "tasks": tasks}]))
    env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}",
               ANSIBLE_FILTER_PLUGINS=str(ROLE / "filter_plugins"))
    cmd = [ANSIBLE_PLAYBOOK, "-i", str(inventory or "localhost,"), str(play)]
    if inventory:
        cmd += ["-e", f"ansible_connection=local ansible_python_interpreter={sys.executable} ansible_become=false"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd=str(NC), env=env)
    dns = tmp_path / "dnsmasq.conf"
    servers = [ln for ln in dns.read_text().splitlines() if ln.startswith("server=")] if dns.exists() else []
    resolv = etc_resolv.read_text() if etc_resolv.exists() else ""
    r.systemctl = calls.read_text().splitlines() if calls.exists() else []
    r.tasks = record.read_text().splitlines() if record.exists() else []
    r.state = {u: (state / u).read_text().strip() for u in ("dnsmasq", "systemd-resolved")}
    return r, resolv, servers


def _nameservers(resolv):
    return [ln.split()[1] for ln in resolv.splitlines() if ln.startswith("nameserver ")]


def test_physical_server_keeps_systemd_resolved_upstreams(tmp_path):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL,
                                   resolved="nameserver 10.20.30.53\nnameserver 10.20.30.54\nsearch corp.example\n")
    assert r.returncode == 0, r.stdout[-3000:]
    assert _nameservers(resolv) == ["127.0.0.1", "10.20.30.53", "10.20.30.54"], resolv
    assert servers == ["server=10.20.30.53", "server=10.20.30.54"]


def test_physical_server_keeps_a_plain_resolv_conf(tmp_path):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, etc="nameserver 127.0.0.53\nnameserver 10.9.9.9\n")
    assert r.returncode == 0, r.stdout[-3000:]
    assert _nameservers(resolv) == ["127.0.0.1", "10.9.9.9"], resolv
    assert servers == ["server=10.9.9.9"]


@pytest.mark.parametrize("ifaces", [PHYSICAL, AIR], ids=["physical", "air"])
def test_operator_provided_resolvers_win(tmp_path, ifaces):
    r, resolv, servers = _run_role(tmp_path, ifaces, etc="nameserver 10.9.9.9\n",
                                   upstream=["10.1.1.1"])
    assert r.returncode == 0, r.stdout[-3000:]
    assert _nameservers(resolv) == ["127.0.0.1", "10.1.1.1"], resolv
    assert servers == ["server=10.1.1.1"]


@pytest.mark.parametrize("upstream", ["10.20.30.53", {"dns": "10.1.1.1"}, [], ["10.1.1.1", "dns.corp.example"]],
                         ids=["bare-string", "mapping", "empty-list", "non-ip-item"])
def test_malformed_operator_resolvers_stop_before_resolv_conf_is_written(tmp_path, upstream):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, etc="nameserver 10.9.9.9\n", upstream=upstream)
    assert r.returncode != 0, resolv
    assert "ztp_upstream_dns must be a non-empty list" in r.stdout, r.stdout[-3000:]
    assert resolv == "nameserver 10.9.9.9\n"
    assert servers == []


def test_physical_server_without_a_resolver_stops_with_a_clear_message(tmp_path):
    r, resolv, _ = _run_role(tmp_path, PHYSICAL, etc="nameserver 127.0.0.53\n")
    assert r.returncode != 0, "a physical server without resolvers was given Google DNS\n" + resolv
    assert "ztp_upstream_dns" in r.stdout, r.stdout[-3000:]


def test_air_server_resolver_is_unchanged(tmp_path):
    r, resolv, servers = _run_role(tmp_path, AIR,
                                   resolved="nameserver 10.20.30.53\n")
    assert r.returncode == 0, r.stdout[-3000:]
    assert resolv == GOOGLE_RESOLV
    assert servers == ["server=8.8.8.8", "server=8.8.4.4"]


# ── (a2) the effective resolver list is validated before any service ──

OVERRIDE_FILE = "group_vars/all/ztp_overrides.yml"
RESOLVED_SPLIT = "nameserver 10.20.30.53\nnameserver 172.16.0.53\nsearch corp.example\n"
SPLIT_DNS = {"dns": "Global:\nLink 2 (eth0): 10.20.30.53\nLink 3 (wg0): 172.16.0.53\n",
             "domain": "Global:\nLink 2 (eth0): corp.example\nLink 3 (wg0): ~vpn.example\n"}


def _untouched(r):
    assert r.systemctl == [], f"services were touched before the play failed: {r.systemctl}"
    assert r.tasks == [], f"role tasks ran before the play failed: {r.tasks}"
    assert r.state == {"dnsmasq": "active", "systemd-resolved": "active"}


@pytest.mark.parametrize("upstream", [
    "10.20.30.53", {"dns": "10.1.1.1"}, [], ["10.1.1.1", "dns.corp.example"],
    ["2001:::53"], ["10.1.1.300"], ["10.1.1.1", 53], ["10.1.1.0/24"]],
    ids=["bare-string", "mapping", "empty-list", "hostname", "ipv6-triple-colon",
         "ipv4-octet-300", "integer-item", "cidr"])
def test_bad_resolver_list_fails_before_any_service_is_touched(tmp_path, upstream):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, etc="nameserver 10.9.9.9\n",
                                   upstream=upstream, full=True)
    assert r.returncode != 0, f"the play accepted {upstream!r}\n{resolv}"
    assert "ztp_upstream_dns must be a non-empty list" in r.stdout, r.stdout[-3000:]
    assert OVERRIDE_FILE in r.stdout, r.stdout[-3000:]
    _untouched(r)
    assert resolv == "nameserver 10.9.9.9\n"
    assert servers == []


def test_bad_discovered_resolver_fails_before_any_service_is_touched(tmp_path):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, etc="nameserver 10.9.9.300\n", full=True)
    assert r.returncode != 0, resolv
    assert "10.9.9.300" in r.stdout and OVERRIDE_FILE in r.stdout, r.stdout[-3000:]
    _untouched(r)
    assert resolv == "nameserver 10.9.9.300\n"


def test_no_resolver_fails_before_any_service_is_touched(tmp_path):
    r, resolv, _ = _run_role(tmp_path, PHYSICAL, etc="nameserver 127.0.0.53\n", full=True)
    assert r.returncode != 0, resolv
    assert OVERRIDE_FILE in r.stdout, r.stdout[-3000:]
    _untouched(r)


def test_valid_resolver_list_runs_the_whole_role(tmp_path):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, etc="nameserver 10.9.9.9\n",
                                   upstream=["10.1.1.1", "2001:db8::53"], full=True)
    assert r.returncode == 0, r.stdout[-3000:]
    assert _nameservers(resolv) == ["127.0.0.1", "10.1.1.1", "2001:db8::53"], resolv
    assert servers == ["server=10.1.1.1", "server=2001:db8::53"]
    assert r.systemctl[0] == "stop dnsmasq", r.systemctl
    assert "stop systemd-resolved" in r.systemctl and r.systemctl[-1].endswith("dnsmasq")
    assert r.state["dnsmasq"] == "active"


# ── (a3) split DNS fails closed; plain resolved hosts are kept ───────────

def test_split_dns_host_fails_closed_before_any_service_is_touched(tmp_path):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, resolved=RESOLVED_SPLIT,
                                   resolvectl=SPLIT_DNS, full=True)
    assert r.returncode != 0, "split DNS was flattened into one forwarder list\n" + "\n".join(servers)
    out = r.stdout
    assert "split DNS" in out and "~vpn.example" in out and "172.16.0.53" in out, out[-3000:]
    assert OVERRIDE_FILE in out, out[-3000:]
    _untouched(r)
    assert _nameservers(resolv) == ["127.0.0.53"]
    assert servers == []


@pytest.mark.parametrize("resolvectl", [
    {"dns": "Global:\nLink 2 (eth0): 10.20.30.53 10.20.30.54\n",
     "domain": "Global:\nLink 2 (eth0): corp.example\n"},
    {"dns": "Global: 10.20.30.53 10.20.30.54\nLink 2 (eth0): 10.20.30.53 10.20.30.54\n",
     "domain": "Global: ~.\nLink 2 (eth0): corp.example ~.\n"},
    {"dns": "Global:\nLink 2 (eth0): 10.20.30.53\nLink 3 (eth1): 10.20.30.54\n",
     "domain": "Global:\nLink 2 (eth0):\nLink 3 (eth1):\n"},
], ids=["one-link-search-domain", "global-and-link-same-servers", "two-links-no-domains"])
def test_plain_resolved_host_keeps_its_resolvers(tmp_path, resolvectl):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, resolvectl=resolvectl, full=True,
                                   resolved="nameserver 10.20.30.53\nnameserver 10.20.30.54\nsearch corp.example\n")
    assert r.returncode == 0, r.stdout[-3000:]
    assert _nameservers(resolv) == ["127.0.0.1", "10.20.30.53", "10.20.30.54"], resolv
    assert servers == ["server=10.20.30.53", "server=10.20.30.54"]


def test_split_dns_host_with_an_override_uses_the_override(tmp_path):
    r, resolv, servers = _run_role(tmp_path, PHYSICAL, resolved=RESOLVED_SPLIT,
                                   resolvectl=SPLIT_DNS, upstream=["10.1.1.1"], full=True)
    assert r.returncode == 0, r.stdout[-3000:]
    assert servers == ["server=10.1.1.1"]


def test_air_whole_role_is_unchanged(tmp_path):
    r, resolv, servers = _run_role(tmp_path, AIR, resolved=RESOLVED_SPLIT,
                                   resolvectl=SPLIT_DNS, full=True)
    assert r.returncode == 0, r.stdout[-3000:]
    assert resolv == GOOGLE_RESOLV
    assert servers == ["server=8.8.8.8", "server=8.8.4.4"]


# ── (a4) the operator override file survives regeneration and wins ──────

def test_docs_name_the_operator_override_file():
    doc = (NC / "docs" / "ZTP_MODES.md").read_text()
    assert f"inventory/{OVERRIDE_FILE}" in doc


def test_override_file_survives_regeneration_and_is_what_the_role_uses(tmp_path):
    dst, inv = _physical_site(tmp_path, "L2")
    override = inv / OVERRIDE_FILE
    override.write_text("---\nztp_upstream_dns:\n  - 10.1.1.1\n")
    main = inv / "group_vars" / "all" / "main.yml"
    main.write_text(main.read_text() + "ztp_upstream_dns:\n  - 10.9.9.9\n")
    # switch-ztp-deploy Step 3 (and make generate) regenerate the inventory.
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                        "--site", "default", "--skip-validate"],
                       cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "ztp_upstream_dns" not in main.read_text(), "main.yml kept a hand edit; this test is stale"
    assert override.read_text() == "---\nztp_upstream_dns:\n  - 10.1.1.1\n"
    # Even when main.yml also defines it, the override file wins.
    main.write_text(main.read_text() + "ztp_upstream_dns:\n  - 10.9.9.9\n")
    run = tmp_path / "run"
    run.mkdir()
    r, resolv, servers = _run_role(run, None, etc="nameserver 10.9.9.8\n",
                                   inventory=inv / "hosts", host="dhcp-oob")
    assert r.returncode == 0, r.stdout[-3000:]
    assert _nameservers(resolv) == ["127.0.0.1", "10.1.1.1"], resolv
    assert servers == ["server=10.1.1.1"]


# ── (b) placeholder preflight ────────────────────────────────────────────

def _physical_site(tmp_path, oob_mode):
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, ARCH)
    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, "deploy_in_air", "No")
    workbook_access.set_setting(wb, "oob_uplink_mode", oob_mode)
    wb.save(xlsx)
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                        "--site", "default", "--skip-validate"],
                       cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    return dst, dst / "output" / ARCH / "default" / "inventory"


def _make_deploy(dst):
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    env["PATH"] = f"{Path(sys.executable).parent}:{env['PATH']}"
    return subprocess.run(["make", "switch-ztp-deploy", f"ARCH={ARCH}", "SITE=default",
                           "AUTO_CONFIRM=1"], cwd=dst, env=env, capture_output=True,
                          text=True, timeout=600)


EXPECTED = {"L2": ["dhcp-oob"], "L3": ["external-dhcp", "utility"]}


@pytest.mark.parametrize("oob_mode", sorted(EXPECTED))
def test_physical_deploy_stops_before_step_1_on_a_placeholder_host(tmp_path, oob_mode):
    dst, inv = _physical_site(tmp_path, oob_mode)
    r = _make_deploy(dst)
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "STEP 1/6" not in out, "the deploy started before reporting the placeholder\n" + out[-3000:]
    assert "Could not resolve hostname" not in out
    for host in EXPECTED[oob_mode]:
        assert f"host_vars/{host}.yml" in out, out[-3000:]


@pytest.mark.parametrize("oob_mode", sorted(EXPECTED))
def test_placeholder_helper_lists_only_unset_hosts(tmp_path, oob_mode):
    dst, inv = _physical_site(tmp_path, oob_mode)
    helper = [sys.executable, str(NC / "scripts" / "_show_placeholder_hosts.py"), str(inv)]
    listed = subprocess.run(helper, capture_output=True, text=True, check=True).stdout.split()
    assert sorted(Path(p).stem for p in listed) == EXPECTED[oob_mode]
    for p in listed:
        hv = Path(p)
        hv.write_text(hv.read_text().replace("CHANGE_ME", "10.0.0.5"))
    assert subprocess.run(helper, capture_output=True, text=True, check=True).stdout == ""
    (inv / "hosts").unlink()
    assert subprocess.run(helper, capture_output=True, text=True, check=True).stdout.strip() == str(inv / "hosts")


def test_placeholder_helper_lists_empty_and_missing_ansible_host(tmp_path):
    dst, inv = _physical_site(tmp_path, "L3")
    helper = [sys.executable, str(NC / "scripts" / "_show_placeholder_hosts.py"), str(inv)]
    hv = inv / "host_vars"
    (hv / "external-dhcp.yml").write_text("---\nansible_host: ''\nansible_user: ubuntu\n")
    (hv / "utility.yml").write_text("---\nansible_user: ubuntu\n")
    listed = subprocess.run(helper, capture_output=True, text=True, check=True).stdout.split()
    assert sorted(Path(p).stem for p in listed) == ["external-dhcp", "utility"]
