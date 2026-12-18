# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A failed `nv config save` or nslcd@mgmt step fails ZTP (nc-v9 H2, ADR-0173).

`ztp.sh` sets `trap error ERR` but not errtrace (`set -E`) or errexit, so the
trap never fires for a command inside a function. `nv config save` and every
`nslcd_mgmt_only` step run inside `load_configuration`; before ADR-0173 a
failure of any of them still logged success, exited 0 and rebooted.

Each test runs the WHOLE rendered script for the shipped 2-4-3-200 default
site, with its served oob-switch-01 config, against stub `nv`, `systemctl`,
`wget`, `logger`, `reboot`, `sleep`, `chown` and `ping`, and with every
absolute path the script touches moved under tmp_path. The LDAP case adds the
lines `make generate` emits for that switch when `ldap_enabled` is Yes (LDAP
in the mgmt VRF), which is what makes ztp.sh run `nslcd_mgmt_only`.
"""
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

sys.path.insert(0, str(Path(__file__).parent))
from _shadow_stub import write_shadow  # noqa: E402

NC = Path(__file__).resolve().parent.parent
TEMPLATE = NC / "roles" / "ztp-server" / "templates" / "ztp.sh.j2"
SITE = NC / "output" / "2-4-3-200" / "default"
HOST = "oob-switch-01"
PASSWORD = "Era!hardened-pw7"  # pragma: allowlist secret
DEFAULT, MGMT_UNIT = "nslcd.service", "nslcd@mgmt.service"
SUCCESS = "ZTP provisioning completed successfully"
FAILED = "provisioning FAILED"
ORDER = "nv set system aaa authentication order local\n"
LDAP_LINES = ("nv set system aaa authentication order local ldap\n"
              "nv set system aaa ldap vrf mgmt\n"
              "nv unset system aaa ldap bind-dn\n"
              "nv unset system aaa ldap secret\n"
              "nv set system aaa ldap base-dn dc=example,dc=com\n"
              "nv set system aaa ldap server 172.20.0.78\n")
REROOT = ("/var/log/autoprovision", "/var/lib/", "/etc/", "/home/cumulus",
          "/tmp/config-", "/usr/cumulus/")

NV = r'''#!/bin/bash
echo "nv $*" >> "$H/nv.calls"
case "$1 $2" in
  "config apply") exit "${NV_APPLY_RC:-0}";;
  "config save") exit "${NV_SAVE_RC:-0}";;
esac
exit 0
'''
# Unit state is a pair of marker files <unit>.enabled / <unit>.active.
SYSTEMCTL = r'''#!/bin/bash
verb=$1; shift
now=0; units=()
for a; do case "$a" in --now) now=1;; --*) ;; *) units+=("$a");; esac; done
case $verb in is-enabled|is-active) ;; *) echo "systemctl $verb $*" >> "$H/systemctl.calls";; esac
if [ "systemctl $verb $*" = "$SYSTEMCTL_FAIL" ]; then echo "stub: $verb failed" >&2; exit 1; fi
for u in "${units[@]}"; do
  case $verb in
    is-enabled) [ -e "$H/units/$u.enabled" ]; exit;;
    is-active) [ -e "$H/units/$u.active" ]; exit;;
    enable) touch "$H/units/$u.enabled";;
    disable) rm -f "$H/units/$u.enabled"; [ $now = 1 ] && rm -f "$H/units/$u.active";;
    start|restart) touch "$H/units/$u.active";;
  esac
done
exit 0
'''
WGET = r'''#!/bin/bash
out=; url=
while [ $# -gt 0 ]; do case "$1" in -qO|-O) out=$2; shift;; -q) ;; *) url=$1;; esac; shift; done
case "$url" in
  */configs/switch-password) printf '%s' "$SWITCH_PASSWORD" > "$out";;
  */configs/*-config.sh) cp "$H/served-config.sh" "$out";;
  */authorized_keys) echo "ssh-ed25519 AAAA era-test" > "$out";;
  *) exit 8;;
esac
'''
SIMPLE = {"logger": "exit 0", "reboot": 'touch "$H/rebooted"', "sleep": "exit 0",
          "chown": "exit 0", "ping": "exit 0",
          "apt-get": 'echo "apt-get $*" >> "$H/apt.calls"'}


def _render():
    gv = yaml.safe_load((SITE / "inventory" / "group_vars" / "all" / "main.yml").read_text())
    env = Environment(loader=FileSystemLoader(str(TEMPLATE.parent)))
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    keys = ("ztp_enable_topology", "ztp_enable_monitoring", "ztp_final_reboot",
            "cumulus_target_release", "ztp_monitoring_config", "switch_user")
    return env.get_template(TEMPLATE.name).render({k: gv[k] for k in keys if k in gv})


def _config(ldap):
    cfg = (SITE / "configs" / f"{HOST}-config.sh").read_text()
    assert cfg.count(ORDER) == 1
    return cfg.replace(ORDER, LDAP_LINES) if ldap else cfg


def _run(tmp_path, ldap=False, save_rc=0, fail="", units=(DEFAULT, MGMT_UNIT)):
    root, bin_dir, unit_dir = tmp_path / "root", tmp_path / "bin", tmp_path / "units"
    for d in ("var/log", "var/lib/dhcp", "etc/sudoers.d", "home", "tmp"):
        (root / d).mkdir(parents=True)
    for d in (bin_dir, unit_dir, tmp_path / "mktemp"):
        d.mkdir()
    for u in units:  # installed by the LDAP packages and enabled + running
        (unit_dir / f"{u}.enabled").touch()
        (unit_dir / f"{u}.active").touch()
    (root / "var/lib/dhcp/dhclient.eth0.leases").write_text(
        f'lease {{\n  option host-name "{HOST}";\n'
        '  option cumulus-provision-url "http://192.168.200.78/scripts/ztp.sh";\n'
        '  option default-url "http://192.168.200.78/onie-installer";\n}\n')
    (root / "etc/lsb-release").write_text("DISTRIB_RELEASE=5.15.0\n")
    write_shadow(root / "etc/shadow", PASSWORD)
    (tmp_path / "served-config.sh").write_text(_config(ldap))
    stubs = {"nv": NV, "systemctl": SYSTEMCTL, "wget": WGET,
             **{k: f"#!/bin/bash\n{v}\n" for k, v in SIMPLE.items()}}
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    text = _render()
    for p in REROOT:
        text = text.replace(p, f"{root}{p}")
    script = tmp_path / "ztp.sh"
    script.write_text(text)
    env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
    env.update(PATH=f"{bin_dir}:{os.environ['PATH']}", H=str(tmp_path),
               TMPDIR=str(tmp_path / "mktemp"), NV_SAVE_RC=str(save_rc),
               SYSTEMCTL_FAIL=fail, SWITCH_PASSWORD=PASSWORD)
    proc = subprocess.run(["bash", str(script)], env=env, capture_output=True,
                          text=True, cwd=str(tmp_path), timeout=120)
    read = lambda p: p.read_text() if p.exists() else ""  # noqa: E731
    return dict(
        rc=proc.returncode,
        log=read(root / "var/log/autoprovision"),
        nv=read(tmp_path / "nv.calls").splitlines(),
        systemctl=read(tmp_path / "systemctl.calls").splitlines(),
        rebooted=(tmp_path / "rebooted").exists(),
        state={u: {s for s in ("enabled", "active") if (unit_dir / f"{u}.{s}").exists()}
               for u in (DEFAULT, MGMT_UNIT)})


def _assert_failed(r, step):
    assert r["rc"] != 0, f"ztp.sh exited 0 after '{step}' failed\n" + r["log"][-3000:]
    assert SUCCESS not in r["log"], "ztp.sh logged success after a failed step"
    assert not r["rebooted"], "ztp.sh rebooted after a failed step"
    marker = next((ln for ln in r["log"].splitlines() if FAILED in ln), "")
    assert "ERROR" in marker and step in marker, \
        f"no ZTP failure marker naming '{step}'\n" + r["log"][-3000:]


# ── success paths are unchanged ──────────────────────────────────────────

def test_default_site_succeeds(tmp_path):
    r = _run(tmp_path)
    assert r["rc"] == 0, r["log"][-3000:]
    assert r["nv"][-2:] == ["nv config apply -y", "nv config save"]
    assert "Configuration applied and saved successfully" in r["log"]
    assert SUCCESS in r["log"] and FAILED not in r["log"]
    assert r["rebooted"]
    assert r["systemctl"] == []


def test_ldap_mgmt_site_succeeds(tmp_path):
    r = _run(tmp_path, ldap=True)
    assert r["rc"] == 0, r["log"][-3000:]
    assert "LDAP uses the mgmt VRF" in r["log"]
    assert SUCCESS in r["log"] and FAILED not in r["log"]
    assert r["rebooted"]
    assert r["systemctl"] == ["systemctl disable --now nslcd.service",
                              "systemctl restart nslcd@mgmt.service"]
    assert r["state"] == {DEFAULT: set(), MGMT_UNIT: {"enabled", "active"}}


# ── a failed save fails ──────────────────────────────────────────────────

@pytest.mark.parametrize("ldap", [False, True], ids=["default", "ldap-mgmt"])
def test_failed_nv_config_save_fails_ztp(tmp_path, ldap):
    r = _run(tmp_path, ldap=ldap, save_rc=1)
    _assert_failed(r, "nv config save")
    assert "Configuration applied and saved successfully" not in r["log"]
    assert r["systemctl"] == [], "nslcd@mgmt setup ran after a failed save"


# ── a failed required nslcd@mgmt step fails ──────────────────────────────

NSLCD_STEPS = {
    # failing step: the units installed before ZTP that make the step run
    "systemctl disable --now nslcd.service": (DEFAULT, MGMT_UNIT),
    "systemctl enable nslcd@mgmt.service": (DEFAULT,),
    "systemctl restart nslcd@mgmt.service": (DEFAULT, MGMT_UNIT),
}


@pytest.mark.parametrize("step", sorted(NSLCD_STEPS))
def test_failed_nslcd_mgmt_step_fails_ztp(tmp_path, step):
    r = _run(tmp_path, ldap=True, fail=step, units=NSLCD_STEPS[step])
    assert step in r["systemctl"], r["systemctl"]
    _assert_failed(r, step)
    assert "LDAP uses the mgmt VRF" not in r["log"], \
        "ztp.sh logged that nslcd@mgmt serves NSS although a step failed"
