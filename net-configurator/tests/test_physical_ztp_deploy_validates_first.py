# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-254 (review F05): physical ZTP deploy validates first and stops on failure.

(a) `switch-ztp-deploy` configured the OOB server and LDAP before it validated
    the workbook, and a failed LDAP playbook was masked by the `echo` after it.
    The REAL recipe runs here in an isolated tool tree with a recording
    `ansible-playbook` and a recording `air-connect.py`.
(b) The `ztp-server` role ignored a missing switch config and ran
    `dnsmasq --test` only as a diagnostic after the new files were installed.
    The role's provisioning tasks run here with Ansible against a scratch root
    holding a "last working" set, with stub `systemctl` and `dnsmasq`.
    One case uses the real `dnsmasq` when it is installed.

No physical switch, ZTP server or Air simulation is involved.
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

sys.path.insert(0, str(Path(__file__).parent))
import isolated_tree  # noqa: E402
import workbook_access  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ARCH = "2-4-3-200"
ROLE = NC / "roles" / "ztp-server"
ANSIBLE_PLAYBOOK = shutil.which("ansible-playbook") or str(Path(sys.executable).parent / "ansible-playbook")


# ── (a) the Make recipe ─────────────────────────────────────────────────

RECORDER = """#!{py}
import os, sys
from pathlib import Path
book = next((Path(a).name for a in sys.argv[1:] if a.endswith('.yml')), '?')
with open({rec!r}, 'a') as f:
    f.write(book + '\\n')
with open({rec!r} + '.argv', 'a') as f:
    f.write(' '.join(sys.argv[1:]) + '\\n')
sys.exit(2 if book in os.environ.get('FAIL_PLAYBOOKS', '').split(',') else 0)
"""


def _site(tmp_path, air=False, duplicate_mgmt_ip=False):
    dst = isolated_tree.context_tree(tmp_path)
    xlsx = isolated_tree.seed_site(dst, ARCH)
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, "deploy_in_air", "Yes" if air else "No")
    wb.save(xlsx)
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                        "--site", "default", "--skip-validate"],
                       cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    inv = dst / "output" / ARCH / "default" / "inventory"
    if not air:  # the operator has set their own servers (ADR-0174)
        for hv in (inv / "host_vars").glob("*.yml"):
            hv.write_text(hv.read_text().replace("ansible_host: CHANGE_ME", "ansible_host: 192.0.2.10"))
    if duplicate_mgmt_ip:  # validate_excel rejects it; the parser accepts it
        wb = openpyxl.load_workbook(xlsx)
        ws, cols, first = workbook_access.sheet_table(wb, "Switch Data")
        rows = [r for r in range(first, ws.max_row + 1)
                if ws.cell(r, cols["name"]).value and ws.cell(r, cols["mgmt ip"]).value]
        ws.cell(rows[1], cols["mgmt ip"]).value = ws.cell(rows[0], cols["mgmt ip"]).value
        wb.save(xlsx)
    air_connect = dst / "scripts" / "air-connect.py"
    air_connect.unlink()
    air_connect.write_text(f"from pathlib import Path\nPath({str(tmp_path / 'air-connect.called')!r}).write_text('x')\n")
    return dst, inv


def _deploy(tmp_path, dst, *extra, fail=()):
    rec = tmp_path / "playbooks.rec"
    stub = tmp_path / "ansible-playbook-recorder"
    stub.write_text(RECORDER.format(py=sys.executable, rec=str(rec)))
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    env["PATH"] = f"{Path(sys.executable).parent}:{env['PATH']}"
    env["ERA_DEV_ALLOW_PLACEHOLDER_SECRETS"] = "1"  # disposable test tree
    env["FAIL_PLAYBOOKS"] = ",".join(fail)
    r = subprocess.run(["make", "switch-ztp-deploy", f"ARCH={ARCH}", "SITE=default",
                        "AUTO_CONFIRM=1", f"ANSIBLE_PLAYBOOK={stub}", *extra],
                       cwd=dst, env=env, capture_output=True, text=True, timeout=900)
    r.out = r.stdout + r.stderr
    r.playbooks = rec.read_text().split() if rec.exists() else []
    argv = Path(str(rec) + ".argv")
    r.argv = argv.read_text().splitlines() if argv.exists() else []
    r.air_connect = (tmp_path / "air-connect.called").exists()
    return r


@pytest.mark.parametrize("air", [False, True], ids=["physical", "air"])
def test_invalid_workbook_stops_before_any_remote_call(tmp_path, air):
    dst, _ = _site(tmp_path, air=air, duplicate_mgmt_ip=True)
    r = _deploy(tmp_path, dst)
    assert r.returncode != 0, r.out[-3000:]
    assert "Excel validation failed" in r.out, r.out[-3000:]
    assert r.playbooks == [], f"playbooks ran before validation: {r.playbooks}"
    assert not r.air_connect, "air-connect.py ran before validation"
    assert "STEP 1/6" not in r.out


def test_deploy_skip_validate_still_overrides_and_generation_precedes_the_servers(tmp_path):
    dst, _ = _site(tmp_path, duplicate_mgmt_ip=True)
    r = _deploy(tmp_path, dst, "DEPLOY_SKIP_VALIDATE=1")
    assert r.returncode == 0, r.out[-3000:]
    assert "Excel validation failed" not in r.out
    assert r.playbooks == ["generate-cli-configs.yml", "setup-oob-server.yml",
                           "setup-ztp-server.yml", "setup-status-page.yml"], r.playbooks
    assert "ZTP DEPLOYMENT COMPLETE" in r.out


def test_local_generation_failure_stops_before_any_remote_call(tmp_path):
    dst, inv = _site(tmp_path)
    main = inv / "group_vars" / "all" / "main.yml"
    # The parser refuses this carried-forward NIC name (see test_physical_ztp_nic_names).
    main.write_text(main.read_text().replace("name: eth1", "name: 'eth1; reboot'", 1))
    r = _deploy(tmp_path, dst, "DEPLOY_SKIP_VALIDATE=1")
    assert r.returncode != 0, r.out[-3000:]
    assert "not a valid Linux interface name" in r.out, r.out[-3000:]
    assert r.playbooks == [], f"playbooks ran before local generation finished: {r.playbooks}"


def test_ldap_failure_stops_every_later_stage(tmp_path):
    dst, _ = _site(tmp_path)
    r = _deploy(tmp_path, dst, "LDAP=1", fail=("era-servers.yml",))
    assert r.returncode != 0, "a failed LDAP playbook was masked\n" + r.out[-3000:]
    assert r.playbooks == ["generate-cli-configs.yml", "setup-oob-server.yml", "era-servers.yml"], r.playbooks
    assert "ZTP DEPLOYMENT COMPLETE" not in r.out


# ── (b) the ztp-server role ─────────────────────────────────────────────

def _set_ldap(dst, value):
    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, "ldap_enabled", value)
    wb.save(xlsx)


@pytest.mark.parametrize("before,now", [("No", "Yes"), ("Yes", "No")])
def test_ldap_follows_the_workbook_not_an_earlier_inventory(tmp_path, before, now):
    dst, _ = _site(tmp_path)
    _set_ldap(dst, before)
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
                        "--site", "default", "--skip-validate"],
                       cwd=dst, capture_output=True, text=True,
                       env=dict(os.environ, ERA_DEV_ALLOW_PLACEHOLDER_SECRETS="1"))
    assert r.returncode == 0, r.stderr[-2000:]
    _set_ldap(dst, now)
    r = _deploy(tmp_path, dst, "DEPLOY_SKIP_VALIDATE=1", fail=("era-servers.yml",))
    if now == "Yes":
        assert "era-servers.yml" in r.playbooks, "LDAP skipped on a stale inventory\n" + r.out[-3000:]
        assert r.returncode != 0
    else:
        assert "era-servers.yml" not in r.playbooks, r.out[-3000:]
        assert r.returncode == 0, r.out[-3000:]


def test_failed_ztp_server_step_stops_before_the_status_page_publishes(tmp_path):
    dst, _ = _site(tmp_path)
    r = _deploy(tmp_path, dst, fail=("setup-ztp-server.yml",))
    assert r.returncode != 0, r.out[-3000:]
    assert "setup-ztp-server.yml" in r.playbooks, r.playbooks
    assert "setup-status-page.yml" not in r.playbooks, \
        "the status page published configs after the ZTP server step failed"


def test_noztp_still_installs_the_status_page(tmp_path):
    dst, _ = _site(tmp_path, air=True)
    r = _deploy(tmp_path, dst, "NOZTP=1")
    assert r.returncode == 0, r.out[-3000:]
    assert "setup-status-page.yml" in r.playbooks and "setup-ztp-server.yml" not in r.playbooks
    status = next(a for a in r.argv if "setup-status-page.yml" in a)
    assert "status_page_configs_served_by_ztp" not in status, "NOZTP status page must publish its configs"
    assert "ZTP DEPLOYMENT COMPLETE" not in r.out, "no-ZTP claims completion on submission alone"
    assert "Not verified yet" in r.out and "make validate-config ARCH=" in r.out, r.out[-3000:]
    assert "make validate-ztp ARCH" not in r.out, r.out[-3000:]


def test_status_page_after_a_ztp_step_is_told_the_set_is_served(tmp_path):
    dst, _ = _site(tmp_path)
    r = _deploy(tmp_path, dst)
    assert r.returncode == 0, r.out[-3000:]
    status = next(a for a in r.argv if "setup-status-page.yml" in a)
    assert "status_page_configs_served_by_ztp=true" in status, status
    assert "ZTP DEPLOYMENT COMPLETE" in r.out


LIVE = "/etc/dnsmasq", "/var/www/ztp", "/var/lib/era-ztp", "/etc/nginx", "/opt/ztp", "/etc/resolv.conf"
SERVED = "/etc/dnsmasq", "/var/www/ztp/configs", "/var/lib/era-ztp"
PHYSICAL = [{"name": "eth1", "ip": "192.168.200.100", "network": "192.168.200.0/24",
             "purpose": "mgmt-subnet-1", "dnsmasq_listen": True}]
SWITCHES = {"sw1": ("48:b0:2d:aa:01:01", "192.168.200.11", "static"),
            "sw2": ("48:b0:2d:aa:01:02", "192.168.200.12", "dhcp")}
BAD_MAC = "48:b0:2d:aa:01:zz"
OLD_MAIN = "# last working main\nconf-dir=/etc/dnsmasq.d/,*.conf\n"
OLD_ZTP = "# last working ztp\ndhcp-host=48:b0:2d:aa:01:01,sw1,192.168.200.11,12h\n"
OPERATOR = "# operator snippet\n"
BFD_ON, BFD_OFF = "nv set router bfd offload enabled", "nv set router bfd offload disabled"

# Accepts what real dnsmasq accepts for these files and rejects what it
# rejects (bad hex MAC, one IP on two dhcp-host lines); see the real-binary case.
DNSMASQ = r"""#!{py}
import glob, os, re, sys
root = {root!r}
def real(p):
    return p if p.startswith(root) else root + p
with open({log!r}, 'a') as f:
    f.write(' '.join(sys.argv[1:]) + '\n')
conf = next((a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--conf-file=')), '/etc/dnsmasq.conf')
files, ips = [real(conf)], {{}}
for path in files:
    if not os.path.isfile(path):
        sys.exit(f'dnsmasq: cannot read {{path}}')
    for n, line in enumerate(open(path).read().splitlines(), 1):
        if line.startswith('conf-dir='):
            d, pat = line[9:].split(',', 1)
            files += sorted(glob.glob(os.path.join(real(d), pat)))
        if line.startswith('dhcp-host='):
            mac, _, ip = line[10:].split(',')[:3]
            if not re.fullmatch(r'[0-9a-fA-F]{{2}}(:[0-9a-fA-F]{{2}}){{5}}', mac):
                sys.exit(f'dnsmasq: bad hex constant at line {{n}} of {{path}}')
            if ip in ips:
                sys.exit(f'dnsmasq: duplicate dhcp-host IP address {{ip}} at line {{n}} of {{path}}')
            ips[ip] = path
print('dnsmasq: syntax check OK.')
"""


def _provisioning_tasks(stubs, tasks_file="main.yml"):
    """The role's tasks that check, write or (re)start the provisioning set, in file order."""
    out = []
    for t in yaml.safe_load((ROLE / "tasks" / tasks_file).read_text()):
        text = yaml.safe_dump(t)
        mod = t.get("systemd") or t.get("service")
        if isinstance(mod, dict):
            if mod.get("name") == "dnsmasq":
                verb = {"stopped": "stop", "started": "start", "restarted": "restart"}[mod["state"]]
                out.append({"name": t["name"], "command": {"argv": [str(stubs / "systemctl"), verb, "dnsmasq"]},
                            **{k: t[k] for k in ("when", "register", "ignore_errors") if k in t}})
            continue
        if "stat" in t and "config_output_dir" in text:
            out.append(t)
            continue
        if "command" in t or "shell" in t:
            if "dnsmasq --test" in text or "era-ztp/previous" in text:
                out.append(t)
        elif "assert" in t or "fail" in t:
            if "config_output_dir" in text or "_generated_configs" in text or "dnsmasq" in text:
                out.append(t)
        elif any(p in text for p in SERVED) or "_air_configs.results" in text:
            for m in ("file", "template", "copy"):
                if isinstance(t.get(m), dict):
                    t[m].pop("owner", None)
                    t[m].pop("group", None)
            if "template" in t and not t["template"]["src"].startswith("/"):
                t["template"]["src"] = str(ROLE / "templates" / t["template"]["src"])
            out.append(t)
    return out


def _run_role(tmp_path, root, switches=SWITCHES, configs=("sw1", "sw2"), real_dnsmasq=False,
              fail_systemctl=None, unreadable=(), empty=(), replace_after_snapshot=False,
              inactive=(), fail_rm=(), fail_after=None, fail_once_started=(), fail_first_started=()):
    (root / "etc/dnsmasq.d").mkdir(parents=True, exist_ok=True)  # the dnsmasq package's
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    calls, dlog = tmp_path / "systemctl.calls", tmp_path / "dnsmasq.calls"
    trace = tmp_path / "systemctl.trace"  # each call with the first line ztp.conf held at that moment
    for f in (calls, dlog, trace):
        f.unlink(missing_ok=True)
    (stubs / "systemctl").write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n'
                                     f'echo "$* | $(head -n 1 "{root}/etc/dnsmasq.d/ztp.conf" 2>/dev/null)" >> "{trace}"\n'
                                     + "".join(f'[ "$*" = "{c}" ] && exit 1\n' for c in
                                               ((fail_systemctl,) if isinstance(fail_systemctl, str)
                                                else fail_systemctl or ()))
                                     + "".join(f'[ "$*" = "{c}" ] && grep -qx "start dnsmasq" "{calls}" && exit 1\n'
                                               for c in fail_once_started)
                                     + "".join(f'[ "$*" = "{c}" ] && [ "$(sed -n \'/^start dnsmasq$/,$p\' "{calls}" | grep -cx "{c}")" = 1 ] && exit 1\n'
                                               for c in fail_first_started)
                                     + "".join(f'[ "$*" = "is-active --quiet {s}" ] && exit 3\n'
                                               f'[ "$*" = "is-enabled --quiet {s}" ] && exit 1\n' for s in inactive)
                                     + 'exit 0\n')
    (stubs / "systemctl").chmod(0o755)
    (stubs / "rm").unlink(missing_ok=True)
    if fail_rm:  # e.g. a bind-mounted /etc/resolv.conf: EBUSY
        (stubs / "rm").write_text('#!/bin/sh\nfor a in "$@"; do case "$a" in '
                                  + " ".join(f'*{p}) echo "rm: cannot remove $a: Device or resource busy" >&2; exit 1;;'
                                             for p in fail_rm)
                                  + ' esac; done\nexec /bin/rm "$@"\n')
        (stubs / "rm").chmod(0o755)
    if real_dnsmasq:
        (stubs / "dnsmasq").unlink(missing_ok=True)
        (stubs / "dnsmasq").symlink_to(real_dnsmasq)
    else:
        (stubs / "dnsmasq").write_text(DNSMASQ.format(py=sys.executable, root=str(root), log=str(dlog)))
        (stubs / "dnsmasq").chmod(0o755)
    cfg = tmp_path / "configs"
    shutil.rmtree(cfg, ignore_errors=True)
    cfg.mkdir()
    for sw in configs:
        (cfg / f"{sw}-config.sh").write_text(f"# new {sw}\n{BFD_ON}\n")
    for sw in unreadable:
        _make_unreadable(cfg / f"{sw}-config.sh")
    for sw in empty:
        (cfg / f"{sw}-config.sh").write_text("")
    inv = tmp_path / "hosts"
    inv.write_text(f"[dhcp]\nlocalhost ansible_connection=local ansible_python_interpreter={sys.executable}\n"
                   "[switches]\n" + "".join(
                       f"{sw} hostname={sw} mac_address={mac} ansible_host={ip} ip_assignment_mode={mode}\n"
                       for sw, (mac, ip, mode) in switches.items()))
    # setup-ztp-server.yml runs the role in a block whose rescue restores the
    # previous set (ERA-254); the harness does the same.
    block = _provisioning_tasks(stubs)
    if replace_after_snapshot:  # what the role's later template/copy tasks replace
        i = next(n for n, t in enumerate(block) if t.get("register") == "_ztp_snapshot")
        block.insert(i + 1, {"name": "Replace the boot script, keys and nginx site", "shell": (
            "set -e; mkdir -p /var/www/ztp/scripts /etc/nginx/sites-available; "
            "echo new > /var/www/ztp/scripts/ztp.sh; echo new > /var/www/ztp/authorized_keys; "
            "echo new > /etc/nginx/sites-available/ztp; echo new > /var/www/ztp/index.html; "
            "echo new > /etc/resolv.conf")})
    if fail_after:  # a later task fails once the named one has run
        i = next(n for n, t in enumerate(block) if t["name"] == fail_after)
        block.insert(i + 1, {"name": "A later task fails", "fail": {"msg": "a later task failed"}})
    text = yaml.safe_dump([{"block": block,
                            "rescue": _provisioning_tasks(stubs, "restore-previous-set.yml")}])
    for p in LIVE:
        text = text.replace(p, f"{root}{p}")
    handlers = [{"name": "restart dnsmasq", "command": {"argv": [str(stubs / "systemctl"), "restart", "dnsmasq"]}}]
    play = tmp_path / "play.yml"
    play.write_text(yaml.safe_dump([{
        "hosts": "dhcp", "gather_facts": False,
        "vars": {"config_output_dir": "configs", "configure_dhcp": True,
                 "ztp_interfaces": PHYSICAL, "ztp_dns_upstreams": ["10.9.9.9"]},
        "tasks": yaml.safe_load(text), "handlers": handlers}], sort_keys=False))
    env = dict(os.environ, PATH=f"{stubs}:{os.environ['PATH']}", ANSIBLE_NOCOLOR="1",
               ANSIBLE_LOCAL_TEMP=str(tmp_path / "al"))
    r = subprocess.run([ANSIBLE_PLAYBOOK, "-i", str(inv), str(play)], capture_output=True,
                       text=True, timeout=300, cwd=str(tmp_path), env=env)
    r.systemctl = calls.read_text().splitlines() if calls.exists() else []
    r.dnsmasq = dlog.read_text().splitlines() if dlog.exists() else []
    r.trace = [tuple(line.split(" | ", 1)) for line in trace.read_text().splitlines()] if trace.exists() else []
    return r


def _make_unreadable(path):
    """A config that exists (so the up-front check passes) but cannot be read,
    even by root: /proc/self/mem is a regular file whose read fails."""
    if os.geteuid() == 0:
        path.unlink()
        path.symlink_to("/proc/self/mem")
    else:
        path.chmod(0)


def _last_working(root):
    (root / "etc/dnsmasq.d").mkdir(parents=True, exist_ok=True)
    (root / "var/www/ztp/configs").mkdir(parents=True, exist_ok=True)
    (root / "etc/dnsmasq.conf").write_text(OLD_MAIN)
    (root / "etc/dnsmasq.d/ztp.conf").write_text(OLD_ZTP)
    (root / "etc/dnsmasq.d/operator.conf").write_text(OPERATOR)
    for sw in SWITCHES:
        (root / f"var/www/ztp/configs/{sw}-config.sh").write_text(f"# last working {sw}\n")
    return _snapshot(root)


def _snapshot(root):
    return {str(p.relative_to(root)): p.read_text()
            for base in ("etc", "var/www") if (root / base).exists()
            for p in sorted((root / base).rglob("*")) if p.is_file()}


def test_missing_switch_config_fails_and_keeps_the_last_working_set(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    r = _run_role(tmp_path, root, configs=("sw1",))
    assert r.returncode != 0, "a switch with no generated config was ignored\n" + r.stdout[-3000:]
    assert "sw2-config.sh" in r.stdout, r.stdout[-3000:]
    assert _snapshot(root) == before
    assert r.systemctl == [], r.systemctl


def test_invalid_dnsmasq_candidate_fails_and_keeps_the_last_working_set(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    bad = {**SWITCHES, "sw2": (BAD_MAC,) + SWITCHES["sw2"][1:]}
    r = _run_role(tmp_path, root, switches=bad)
    assert r.returncode != 0, "an invalid dnsmasq candidate was installed\n" + r.stdout[-3000:]
    assert "bad hex constant" in r.stdout, r.stdout[-3000:]
    assert _snapshot(root) == before, "the last working provisioning set was replaced"
    assert r.systemctl == [], f"dnsmasq was stopped or restarted: {r.systemctl}"


def test_retry_after_a_failed_candidate_serves_the_new_set_and_nothing_stale(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    bad = {**SWITCHES, "sw2": (BAD_MAC,) + SWITCHES["sw2"][1:]}
    assert _run_role(tmp_path, root, switches=bad).returncode != 0
    r = _run_role(tmp_path, root)
    assert r.returncode == 0, r.stdout[-3000:]
    ztp = (root / "etc/dnsmasq.d/ztp.conf").read_text()
    assert "dhcp-host=48:b0:2d:aa:01:02,sw2,192.168.200.12,12h" in ztp
    assert "conf-dir=/etc/dnsmasq.d/,*.conf" in (root / "etc/dnsmasq.conf").read_text()
    assert (root / "etc/dnsmasq.d/operator.conf").read_text() == OPERATOR
    served = root / "var/www/ztp/configs"
    assert (served / "sw1-config.sh").read_text() == f"# new sw1\n{BFD_ON}\n"
    assert (served / "sw2-config.sh").read_text() == f"# new sw2\n{BFD_OFF}\n", "dhcp-mode (Air) BFD rewrite"
    everything = "".join(p.read_text() for p in root.rglob("*") if p.is_file() and "~" not in p.name)
    assert BAD_MAC not in everything, "a stale candidate survived the retry"
    # dnsmasq is started inside the rescued block; no deferred handler restart
    # runs after it, outside the rollback (Codex review of cfc4fbca, 2).
    assert r.systemctl[-1] == "start dnsmasq" and "restart dnsmasq" not in r.systemctl, r.systemctl
    assert r.dnsmasq, "the candidate set was not tested"


def test_first_run_with_no_previous_set_installs_the_candidate(tmp_path):
    root = tmp_path / "root"
    r = _run_role(tmp_path, root)
    assert r.returncode == 0, r.stdout[-3000:]
    assert "sw2,192.168.200.12" in (root / "etc/dnsmasq.d/ztp.conf").read_text()
    assert (root / "var/www/ztp/configs/sw1-config.sh").exists()


def test_site_without_switches_still_sets_up_dhcp(tmp_path):
    root = tmp_path / "root"
    r = _run_role(tmp_path, root, switches={}, configs=())
    assert r.returncode == 0, r.stdout[-3000:]
    assert (root / "etc/dnsmasq.conf").exists() and (root / "etc/dnsmasq.d/ztp.conf").exists()


REAL_DNSMASQ = shutil.which("dnsmasq") or ("/usr/sbin/dnsmasq" if os.access("/usr/sbin/dnsmasq", os.X_OK) else None)


@pytest.mark.skipif(not REAL_DNSMASQ, reason="dnsmasq is not installed")
def test_real_dnsmasq_accepts_the_candidate_and_rejects_a_bad_one(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    (root / "etc/dnsmasq.d/operator.conf").write_text("dhcp-option=42,192.168.200.1\n")
    before = _snapshot(root)
    bad = {**SWITCHES, "sw2": (BAD_MAC,) + SWITCHES["sw2"][1:]}
    (tmp_path / "bad").mkdir()
    r = _run_role(tmp_path / "bad", root, switches=bad, real_dnsmasq=REAL_DNSMASQ)
    assert r.returncode != 0 and "bad hex constant" in r.stdout, r.stdout[-3000:]
    assert _snapshot(root) == before
    (tmp_path / "good").mkdir()
    r = _run_role(tmp_path / "good", root, real_dnsmasq=REAL_DNSMASQ)
    assert r.returncode == 0, "real dnsmasq rejected the candidate set\n" + r.stdout[-3000:]
    assert "sw2,192.168.200.12" in (root / "etc/dnsmasq.d/ztp.conf").read_text()


def test_role_checks_the_candidate_before_it_touches_the_served_set():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())

    def writes_served_set(t):
        text = yaml.safe_dump(t)
        mod = t.get("systemd") or t.get("service")
        if isinstance(mod, dict):
            return mod.get("name") == "dnsmasq"
        return any(m in t for m in ("template", "copy", "replace", "ansible.builtin.replace")) and \
            any(p in text for p in ("/etc/dnsmasq.conf", "/etc/dnsmasq.d/", "/var/www/ztp/"))

    first_write = next(i for i, t in enumerate(tasks) if writes_served_set(t))
    config_check = [i for i, t in enumerate(tasks) if "assert" in t
                    and ("config_output_dir" in yaml.safe_dump(t) or "_generated_configs" in yaml.safe_dump(t))]
    dnsmasq_check = [i for i, t in enumerate(tasks) if ("shell" in t or "command" in t)
                     and "dnsmasq --test" in yaml.safe_dump(t) and t.get("failed_when") is not False]
    assert config_check and dnsmasq_check, "no fatal switch-config or dnsmasq candidate check"
    assert max(config_check + dnsmasq_check) < first_write, tasks[first_write]["name"]
    assert not any(t.get("ignore_errors") for t in tasks if "Copy CLI switch" in str(t.get("name")))


def _served(root):
    return {k: v for k, v in _snapshot(root).items() if "~" not in k}


def test_unreadable_switch_config_fails_before_the_served_set_changes(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    r = _run_role(tmp_path, root, unreadable=("sw2",))
    assert r.returncode != 0, "an unreadable config was served\n" + r.stdout[-3000:]
    assert _snapshot(root) == before, "the served set changed"
    assert not any(c.endswith(" dnsmasq") and not c.startswith("is-active") for c in r.systemctl), r.systemctl


def test_failure_after_the_snapshot_restores_the_previous_set_and_dnsmasq(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq")
    assert r.returncode != 0, r.stdout[-3000:]
    assert "previous provisioning set" in r.stdout, r.stdout[-3000:]
    assert _served(root) == {k: v for k, v in before.items() if "~" not in k}
    assert "enable dnsmasq" in r.systemctl, "the previous enabled state was not restored"
    assert r.systemctl[-1] == "restart dnsmasq", r.systemctl


def test_failure_on_a_first_run_leaves_no_partial_set(tmp_path):
    root = tmp_path / "root"
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq")
    assert r.returncode != 0, r.stdout[-3000:]
    assert not list((root / "var/www/ztp/configs").glob("*-config.sh"))
    assert not (root / "etc/dnsmasq.d/ztp.conf").exists()


def test_switch_removed_from_the_inventory_is_no_longer_served(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, switches={"sw1": SWITCHES["sw1"]}, configs=("sw1",))
    assert r.returncode == 0, r.stdout[-3000:]
    served = root / "var/www/ztp/configs"
    assert (served / "sw1-config.sh").read_text() == f"# new sw1\n{BFD_ON}\n"
    assert not (served / "sw2-config.sh").exists(), "a removed switch's config is still served"


def test_setup_ztp_server_restores_the_previous_set_when_the_role_fails():
    play = yaml.safe_load((NC / "playbooks" / "setup-ztp-server.yml").read_text())[0]
    assert "roles" not in play
    block = play["tasks"][0]
    assert block["block"][0]["ansible.builtin.include_role"]["name"] == "ztp-server"
    rescue = block["rescue"][0]["ansible.builtin.include_role"]
    assert (rescue["name"], rescue["tasks_from"]) == ("ztp-server", "restore-previous-set")


@pytest.mark.parametrize("failure", ["bad-candidate", "missing-config", "unreadable-config"])
def test_failed_rerun_keeps_the_previous_successful_run(tmp_path, failure):
    """Devin review of cfc4fbca (B1): a failed run must not restore the snapshot
    an earlier run took of the set before it."""
    root = tmp_path / "root"
    _last_working(root)
    (tmp_path / "ok").mkdir()
    assert _run_role(tmp_path / "ok", root).returncode == 0
    after_first = _served(root)
    (tmp_path / "bad").mkdir()
    kwargs = {"bad-candidate": {"switches": {**SWITCHES, "sw2": (BAD_MAC,) + SWITCHES["sw2"][1:]}},
              "missing-config": {"configs": ("sw1",)},
              "unreadable-config": {"unreadable": ("sw2",)}}[failure]
    r = _run_role(tmp_path / "bad", root, **kwargs)
    assert r.returncode != 0, r.stdout[-3000:]
    assert _served(root) == after_first, "a failed re-run put back an older provisioning set"
    assert "restart dnsmasq" not in r.systemctl, r.systemctl
    assert "left as they were" in r.stdout, r.stdout[-3000:]


def test_failed_dnsmasq_stop_is_rolled_back_not_ignored(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    stop = [t for t in yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
            if t.get("name", "").startswith("Stop dnsmasq after package install")]
    assert stop and all("failed_when" not in t for t in stop), "the stop that DHCP needs ignores failures"
    r = _run_role(tmp_path, root, fail_systemctl="stop dnsmasq")
    assert r.returncode != 0, "a failed dnsmasq stop was ignored\n" + r.stdout[-3000:]
    assert _served(root) == {k: v for k, v in before.items() if "~" not in k}


def test_hyphenated_ldap_setting_still_runs_ldap(tmp_path):
    """Step 4 reads the inventory Step 1 generated, so it accepts whatever
    spelling the parser accepts (`ldap-enabled`)."""
    dst, _ = _site(tmp_path)
    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Deployment"]
    row = next((r for r in range(1, ws.max_row + 1)
                if str(ws.cell(r, 1).value or "").strip().lower() == "ldap_enabled"), None)
    if row is None:
        row = workbook_access.set_setting(wb, "ldap-enabled", "Yes")
    ws.cell(row, 1).value = "ldap-enabled"
    ws.cell(row, 2).value = "Yes"
    wb.save(xlsx)
    r = _deploy(tmp_path, dst, "DEPLOY_SKIP_VALIDATE=1", fail=("era-servers.yml",))
    assert "era-servers.yml" in r.playbooks, "LDAP skipped for ldap-enabled=Yes\n" + r.out[-3000:]
    assert r.returncode != 0


# ── (c) the status page does not replace the set the ZTP step served ────

STATUS_PAGE = NC / "playbooks" / "setup-status-page.yml"
STATUS_PAGE_CONFIG_TASKS = [
    "Decide whether the ZTP server step already serves the switch configs here (ERA-254)",
    "Stage the switch configs for the status page (ERA-254)",
    "Copy generated switch configs into the staged set",
    "Refuse an empty switch config for the status page (ERA-254)",
    "Serve software BFD to Air (Cumulus VX) switches",
    "Publish the staged switch configs to web root (ERA-254)",
    "Find the switch configs on the status page",
    "Stop publishing configs of switches no longer in the inventory (ERA-254)",
]
OFFLOAD_ON = "nv set router bfd offload enabled\n"


def _status_page_configs(tmp_path, shared, served_by_ztp, missing=(), unreadable=(), empty=()):
    from test_air_bfd_offload import _play_tasks
    cfg = tmp_path / "configs"
    cfg.mkdir()
    for sw in ("sw1", "sw2"):
        if sw not in missing:
            (cfg / f"{sw}-config.sh").write_text(f"# new {sw}\n" + OFFLOAD_ON)
    for sw in unreadable:
        _make_unreadable(cfg / f"{sw}-config.sh")
    for sw in empty:
        (cfg / f"{sw}-config.sh").write_text("")
    www = tmp_path / "www" / "configs"
    www.mkdir(parents=True)
    for sw in ("sw1", "sw2", "gone"):
        (www / f"{sw}-config.sh").write_text(f"# served {sw}\n")
    inv = tmp_path / "hosts"
    inv.write_text("[local]\nlocalhost ansible_connection=local\n"
                   + ("[dhcp]\nlocalhost\n" if shared else "")
                   + "[switches]\nsw1 hostname=sw1 ip_assignment_mode=dhcp\n"
                   "sw2 hostname=sw2 ip_assignment_mode=static\n")
    pb = tmp_path / "play.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "localhost", "gather_facts": False,
        "vars": {"config_output_dir": str(cfg), "ansible_python_interpreter": sys.executable,
                 "status_page_configs_served_by_ztp": served_by_ztp},
        "tasks": _play_tasks(STATUS_PAGE, STATUS_PAGE_CONFIG_TASKS, tmp_path)}], sort_keys=False))
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    env.update(ANSIBLE_LOCAL_TEMP=str(tmp_path / "al"), ANSIBLE_NOCOLOR="1")
    proc = subprocess.run([ANSIBLE_PLAYBOOK, "-i", str(inv), str(pb)], cwd=str(tmp_path),
                          capture_output=True, text=True, env=env, timeout=300)
    proc.out = proc.stdout + proc.stderr
    return proc, {p.name: p.read_text() for p in sorted(www.iterdir())}


SERVED_BY_ZTP = {f"{sw}-config.sh": f"# served {sw}\n" for sw in ("sw1", "sw2", "gone")}


def test_status_page_on_the_ztp_host_keeps_the_set_the_ztp_step_served(tmp_path):
    proc, www = _status_page_configs(tmp_path, shared=True, served_by_ztp=True)
    assert proc.returncode == 0, proc.out[-3000:]
    assert www == SERVED_BY_ZTP


@pytest.mark.parametrize("failure", ["missing", "unreadable"])
def test_bad_controller_config_fails_the_status_page_and_keeps_the_served_set(tmp_path, failure):
    proc, www = _status_page_configs(tmp_path, shared=True, served_by_ztp=True,
                                     **{failure: ("sw2",)})
    assert proc.returncode != 0, "a %s controller config passed the status page\n%s" % (failure, proc.out[-3000:])
    assert www == SERVED_BY_ZTP


@pytest.mark.parametrize("shared", [True, False], ids=["noztp-l2-shared-host", "l3-utility"])
def test_status_page_without_a_ztp_step_publishes_the_complete_staged_set(tmp_path, shared):
    proc, www = _status_page_configs(tmp_path, shared=shared, served_by_ztp=False)
    assert proc.returncode == 0, proc.out[-3000:]
    assert www == {"sw1-config.sh": "# new sw1\nnv set router bfd offload disabled\n",
                   "sw2-config.sh": "# new sw2\n" + OFFLOAD_ON}


def test_status_page_without_a_ztp_step_publishes_nothing_when_a_config_is_missing(tmp_path):
    proc, www = _status_page_configs(tmp_path, shared=True, served_by_ztp=False, missing=("sw2",))
    assert proc.returncode != 0, proc.out[-3000:]
    assert www == SERVED_BY_ZTP


# ── (d) round 3: every provisioning asset is rolled back; empty configs ──

def test_failed_run_restores_boot_script_keys_and_nginx_site(tmp_path):
    root = tmp_path / "root"
    (root / "var/www/ztp/scripts").mkdir(parents=True)
    (root / "var/www/ztp/scripts/ztp.sh").write_text("old\n")
    (root / "var/www/ztp/authorized_keys").write_text("old keys\n")
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq", replace_after_snapshot=True)
    out = r.stdout + r.stderr
    assert r.returncode != 0, out[-3000:]
    assert (root / "var/www/ztp/scripts/ztp.sh").read_text() == "old\n", "new boot script left serving"
    assert (root / "var/www/ztp/authorized_keys").read_text() == "old keys\n"
    assert not (root / "etc/nginx/sites-available/ztp").exists(), "a file absent before the run was left"
    assert "restart nginx" in r.systemctl, r.systemctl


def test_nginx_restarts_inside_the_rollback_window():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())
    assert not any(t.get("notify") == "restart nginx" for t in tasks), "deferred nginx restart"
    names = [t["name"] for t in tasks]
    snap = names.index("Snapshot the served provisioning set for rollback (ERA-254)")
    assert snap < names.index("Restart nginx on the ZTP site (ERA-254)") < names.index("Enable and start dnsmasq")


def test_empty_switch_config_changes_nothing_on_the_ztp_server(tmp_path):
    root = tmp_path / "root"
    r = _run_role(tmp_path, root, empty=("sw2",))
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "Empty generated config" in out, out[-3000:]
    assert r.systemctl == [], r.systemctl
    assert not (root / "var/www/ztp/configs").exists() or not any((root / "var/www/ztp/configs").iterdir())


@pytest.mark.parametrize("served_by_ztp", [True, False], ids=["after-ztp", "no-ztp"])
def test_empty_controller_config_fails_the_status_page_and_keeps_the_served_set(tmp_path, served_by_ztp):
    proc, www = _status_page_configs(tmp_path, shared=True, served_by_ztp=served_by_ztp, empty=("sw2",))
    assert proc.returncode != 0, proc.out[-3000:]
    assert www == SERVED_BY_ZTP


# ── (e) round 4: service states, dashboard and resolver are rolled back ──

def test_failure_after_starting_dnsmasq_stops_it_when_it_was_not_running(tmp_path):
    """Codex round 4 #2: dnsmasq off before the run must be off after the rollback."""
    root = tmp_path / "root"
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq", replace_after_snapshot=True,
                  inactive=("dnsmasq",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    c = r.systemctl
    assert "disable dnsmasq" in c and "restart dnsmasq" not in c, c
    assert len(c) - 1 - c[::-1].index("stop dnsmasq") > c.index("start dnsmasq"), c


def test_failed_run_restores_the_dashboard_resolver_and_resolved(tmp_path):
    root = tmp_path / "root"
    (root / "var/www/ztp").mkdir(parents=True)
    (root / "var/www/ztp/index.html").write_text("old dashboard\n")
    (root / "etc").mkdir(parents=True, exist_ok=True)
    (root / "etc/resolv.conf").write_text("nameserver 10.1.1.1\n")
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq", replace_after_snapshot=True)
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert (root / "var/www/ztp/index.html").read_text() == "old dashboard\n"
    assert (root / "etc/resolv.conf").read_text() == "nameserver 10.1.1.1\n"
    assert "enable systemd-resolved" in r.systemctl and "start systemd-resolved" in r.systemctl, r.systemctl


def test_status_page_checks_its_configs_before_any_live_change():
    """Codex round 4 #5: the dashboard, credentials and nginx site are untouched
    when a staged config is missing, unreadable or empty."""
    names = [t["name"] for t in yaml.safe_load(STATUS_PAGE.read_text())[0]["tasks"]]
    refuse = names.index("Refuse an empty switch config for the status page (ERA-254)")
    for live in ("Deploy nginx ZTP site config", "Enable nginx ZTP site", "Remove default nginx site",
                 "Render status page",
                 "Remove the dashboard and status-page credentials when the status page is disabled (ADR-0091)",
                 "Set up basic auth (if status_page_enabled)"):
        assert refuse < names.index(live), live


def test_an_nginx_recovery_failure_still_restarts_dnsmasq(tmp_path):
    """Codex round 5 #3: each service is recovered on its own and the failures
    are reported together."""
    root = tmp_path / "root"
    r = _run_role(tmp_path, root, fail_systemctl=("start dnsmasq", "restart nginx"),
                  replace_after_snapshot=True)
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    calls = r.systemctl
    assert "restart nginx" in calls and "restart dnsmasq" in calls[calls.index("restart nginx"):], calls
    assert "service recovery failed: restart-nginx" in r.stdout, r.stdout[-3000:]


def test_interfaces_change_only_after_the_candidate_and_configs_pass():
    """Codex round 5 #2: a rejected dnsmasq candidate or config set never
    rewrites interface addresses or schedules a network handler."""
    names = [t["name"] for t in yaml.safe_load((ROLE / "tasks" / "main.yml").read_text())]
    last_check = max(names.index(n) for n in (
        "Test the dnsmasq candidate with the other /etc/dnsmasq.d snippets",
        "Copy CLI switch configurations into the staged set",
        "Serve software BFD to Air (Cumulus VX) switches"))
    for live in ("Configure IP addresses on ZTP interfaces", "Bring ZTP interfaces up",
                 "Create netplan configuration for persistent IPs (Ubuntu)",
                 "Create network interfaces configuration for persistent IPs (Debian)",
                 "Configure OOB VLAN 200 interface (eth2) for server access"):
        assert last_check < names.index(live), live


# ── (f) round 6: one file that cannot be restored does not stop the recovery ──

def test_an_unchanged_busy_resolver_does_not_stop_dhcp_recovery(tmp_path):
    """Codex round 6 #2: removing a bind-mounted, unchanged resolv.conf fails
    (EBUSY); it is left alone and dnsmasq still comes back."""
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True, exist_ok=True)
    (root / "etc/resolv.conf").write_text("nameserver 10.1.1.1\n")
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq", fail_rm=("/etc/resolv.conf",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    c = r.systemctl
    assert "restart dnsmasq" in c[c.index("start dnsmasq"):], c
    assert "file restoration failed" not in r.stdout, r.stdout[-3000:]


def test_a_file_that_cannot_be_restored_is_reported_and_recovery_continues(tmp_path):
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True, exist_ok=True)
    (root / "etc/resolv.conf").write_text("nameserver 10.1.1.1\n")
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq", replace_after_snapshot=True,
                  fail_rm=("/etc/resolv.conf",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    c = r.systemctl
    assert "restart nginx" in c and "restart dnsmasq" in c[c.index("start dnsmasq"):], c
    assert re.search(r"file restoration failed: \S*/etc/resolv.conf", r.stdout), r.stdout[-3000:]


def test_dnsmasq_is_not_restarted_on_files_that_were_not_restored(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_systemctl="start dnsmasq", fail_rm=("/etc/dnsmasq.conf",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    c = r.systemctl
    assert "restart dnsmasq" not in c[c.index("start dnsmasq"):], c
    assert "restart nginx" in c, c
    assert re.search(r"file restoration failed: \S*/etc/dnsmasq.conf", r.stdout), r.stdout[-3000:]
    assert "dnsmasq was left stopped" in r.stdout, r.stdout[-3000:]


# ── (g) candidate h: the rollback stops dnsmasq before it restores a file ──

CANDIDATE_ZTP, PREVIOUS_ZTP = "# dnsmasq ZTP configuration - Cumulus Linux", OLD_ZTP.splitlines()[0]
STARTED = "Enable and start dnsmasq"
SNAPSHOT = "Snapshot the served provisioning set for rollback (ERA-254)"


def _rescue_dnsmasq(r):
    """(call, first line of ztp.conf at that moment) for each dnsmasq stop/start
    the rescue made, i.e. after the candidate daemon was started."""
    calls = [c for c, _ in r.trace]
    assert "start dnsmasq" in calls, f"the candidate dnsmasq never started: {r.trace}"
    after = r.trace[calls.index("start dnsmasq") + 1:]
    return [(c, z) for c, z in after if c in ("stop dnsmasq", "start dnsmasq", "restart dnsmasq")]


def test_a_running_candidate_is_stopped_before_the_restore_and_restarted_after(tmp_path):
    """Greptile P1 on spectrum-era !48: dnsmasq active before, the candidate
    started, a later task fails: stop, then restore, then restart."""
    root = tmp_path / "root"
    before = _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED)
    assert r.returncode != 0 and "a later task failed" in r.stdout, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP), ("restart dnsmasq", PREVIOUS_ZTP)], r.trace
    assert _served(root) == {k: v for k, v in before.items() if "~" not in k}
    assert "was put back. nginx, systemd-resolved and the enabled states were put back. " \
        "dnsmasq was restarted on the previous set." in r.stdout, r.stdout[-3000:]


def test_a_running_candidate_stays_stopped_when_a_dnsmasq_file_is_not_restored(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, fail_rm=("/etc/dnsmasq.d/ztp.conf",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP)], r.trace
    assert re.search(r"file restoration failed: \S*/etc/dnsmasq.d/ztp.conf", r.stdout), r.stdout[-3000:]
    assert "dnsmasq was left stopped" in r.stdout, r.stdout[-3000:]
    assert "only partly put back" in r.stdout and "set (switch configs" not in r.stdout, r.stdout[-3000:]


def test_no_snapshot_stops_nothing(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, configs=("sw1",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert not any("dnsmasq" in c for c in r.systemctl), r.systemctl
    assert "left as they were" in r.stdout, r.stdout[-3000:]
    # the boundary: once the snapshot is complete, the first rescue step is the stop
    snap = tmp_path / "snap"
    snap.mkdir()
    _last_working(snap / "root")
    r = _run_role(snap, snap / "root", fail_after=SNAPSHOT)
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    after = r.systemctl[r.systemctl.index("is-enabled --quiet systemd-resolved") + 1:]
    assert [c for c in after if "dnsmasq" in c] == ["stop dnsmasq", "enable dnsmasq", "restart dnsmasq"], r.systemctl


def test_dnsmasq_inactive_before_is_stopped_before_the_restore_and_stays_stopped(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, inactive=("dnsmasq",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP)], r.trace
    assert "disable dnsmasq" in r.systemctl[r.systemctl.index("start dnsmasq"):], r.systemctl
    assert "dnsmasq was left stopped, as it was before the run." in r.stdout, r.stdout[-3000:]


def test_a_failed_stop_is_reported_and_never_called_a_clean_rollback(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, fail_once_started=("stop dnsmasq",),
                  fail_rm=("/etc/dnsmasq.d/ztp.conf",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    # retried after the restore (ztp.conf is still the candidate's), since no restart follows; both fail
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP), ("stop dnsmasq", CANDIDATE_ZTP)], r.trace
    assert "Stopping dnsmasq failed, so it may still be serving the rejected settings" in r.stdout, r.stdout[-3000:]
    assert "left stopped" not in r.stdout and "were put back" not in r.stdout, r.stdout[-3000:]
    assert "set (switch configs" not in r.stdout, r.stdout[-3000:]


def test_a_failed_stop_on_a_restored_set_still_restarts_dnsmasq_on_it(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, fail_once_started=("stop dnsmasq",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP), ("restart dnsmasq", PREVIOUS_ZTP)], r.trace
    assert _served(root) == {k: v for k, v in before.items() if "~" not in k}
    assert "Stopping dnsmasq before the restore failed; it was restarted on the previous set afterwards" in r.stdout, \
        r.stdout[-3000:]


def test_a_failed_stop_of_a_dnsmasq_inactive_before_is_not_called_a_service_recovery(tmp_path):
    """Codex at 222757e5: inactive before, the stop fails and the set is
    restored: disabling does not stop it, so no service-state claim."""
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, inactive=("dnsmasq",), fail_once_started=("stop dnsmasq",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP), ("stop dnsmasq", PREVIOUS_ZTP)], r.trace
    assert "Stopping dnsmasq failed, so it may still be serving the rejected settings" in r.stdout, r.stdout[-3000:]
    assert "states were put back" not in r.stdout and "left stopped" not in r.stdout, r.stdout[-3000:]


def test_a_stop_that_fails_before_the_restore_is_retried_after_it(tmp_path):
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, inactive=("dnsmasq",), fail_first_started=("stop dnsmasq",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP), ("stop dnsmasq", PREVIOUS_ZTP)], r.trace
    assert "Stopping dnsmasq before the restore failed; it was stopped after the restore. " \
        "dnsmasq was left stopped, as it was before the run." in r.stdout, r.stdout[-3000:]
    assert "may still be serving" not in r.stdout, r.stdout[-3000:]


def test_a_failed_restart_is_not_called_a_service_recovery(tmp_path):
    root = tmp_path / "root"
    before = _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, fail_once_started=("restart dnsmasq",))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP), ("restart dnsmasq", PREVIOUS_ZTP)], r.trace
    assert _served(root) == {k: v for k, v in before.items() if "~" not in k}
    assert "Restarting dnsmasq on the previous set failed." in r.stdout, r.stdout[-3000:]
    assert "states were put back" not in r.stdout and "may still be serving" not in r.stdout, r.stdout[-3000:]


@pytest.mark.parametrize("served", ["/var/www/ztp/scripts/ztp.sh", "/var/www/ztp/authorized_keys"])
def test_dnsmasq_stays_stopped_when_a_file_switches_fetch_is_not_restored(tmp_path, served):
    """Codex at 8274a930: DHCP must not resume pointing switches at the
    rejected boot script or keys."""
    root = tmp_path / "root"
    _last_working(root)
    r = _run_role(tmp_path, root, fail_after=STARTED, replace_after_snapshot=True, fail_rm=(served,))
    assert r.returncode != 0, (r.stdout + r.stderr)[-3000:]
    assert _rescue_dnsmasq(r) == [("stop dnsmasq", CANDIDATE_ZTP)], r.trace
    assert re.search(r"file restoration failed: \S*" + re.escape(served), r.stdout), r.stdout[-3000:]
    assert "dnsmasq was left stopped because the files it points switches to are not all the previous set" \
        in r.stdout, r.stdout[-3000:]
