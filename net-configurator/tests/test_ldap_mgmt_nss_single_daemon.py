# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""With LDAP in the mgmt VRF, only nslcd@mgmt serves NSS (ERA-219).

On a fresh switch a default-VRF `nslcd.service` took the NSS socket and could
not reach LDAP, so no LDAP user resolved. When the generated config sets
`nv set system aaa ldap vrf mgmt`, all three delivery paths (ZTP after its
apply, NOZTP Node Instructions, direct push) leave `nslcd.service` disabled
and stopped and `nslcd@mgmt` enabled and running, and that state survives a
reboot. Every other config is handled exactly as before. `systemctl` is a stub
that keeps per-unit enabled/active state; the tests assert that state.
"""
import importlib.util
import base64
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

NC = Path(__file__).resolve().parent.parent
ZTP = NC / "roles" / "ztp-server" / "templates" / "ztp.sh.j2"
PUSH = NC / "playbooks" / "push-switch-configs.yml"
MGMT = "nv set system aaa ldap vrf mgmt"
SWITCH_TEMPLATES = [NC / "roles" / r / "templates" / f"{r.replace('-switch', '')}_nvue_cli.j2"
                    for r in ("core", "gl", "spine", "oob-switch")]
ZTP_POST_APPLY = 'if [ "$ldap_mgmt_vrf" = 1 ]; then nslcd_mgmt_only; fi'
LEGACY_CALLS = ["enable nslcd", "restart nslcd"]
DEFAULT, MGMT_UNIT = "nslcd.service", "nslcd@mgmt.service"

CONFIGS = {
    "mgmt": f"nv set system aaa ldap server 172.20.0.78\n{MGMT}\nnv set system aaa ldap base-dn dc=x\n",
    "other-vrf": "nv set system aaa ldap server 172.20.0.78\nnv set system aaa ldap vrf default\n",
    "no-vrf": "nv set system aaa ldap server 172.20.0.78\n",
    "no-ldap": "nv set system hostname core-01\n",
}

# unit -> "e" enabled, "a" active, "m" masked
WANT = {DEFAULT: "", MGMT_UNIT: "ea"}
STATES = {
    "fresh (run 6: both enabled and active)": ({DEFAULT: "ea", MGMT_UNIT: "ea"},
                                              ["disable --now nslcd.service", "restart nslcd@mgmt.service"]),
    "default only, nslcd@mgmt disabled": ({DEFAULT: "ea", MGMT_UNIT: ""},
                                          ["disable --now nslcd.service", "enable nslcd@mgmt.service",
                                           "restart nslcd@mgmt.service"]),
    "default disabled, nslcd@mgmt enabled but stopped": ({DEFAULT: "", MGMT_UNIT: "e"},
                                                         ["restart nslcd@mgmt.service"]),
    "default active but disabled": ({DEFAULT: "a", MGMT_UNIT: "ea"},
                                    ["disable --now nslcd.service", "restart nslcd@mgmt.service"]),
    "already correct": (dict(WANT), []),
}
STUB = r'''#!/bin/bash
verb=$1; shift
now=0; units=()
for a; do case "$a" in --now) now=1;; -*) ;; *) u=$a; [[ $u == *.* ]] || u=$u.service; units+=("$u");; esac; done
case $verb in is-enabled|is-active) ;; *) echo "$verb $*" >> "$SYSTEMCTL_CALLS";; esac
S=$NSLCD_STATE_DIR
for u in "${units[@]}"; do
  case $verb in
    is-enabled) [ -e "$S/$u.e" ] && [ ! -e "$S/$u.m" ]; exit $?;;
    is-active) [ -e "$S/$u.a" ]; exit $?;;
    enable) [ -e "$S/$u.m" ] && exit 1; touch "$S/$u.e"; if [ $now = 1 ]; then touch "$S/$u.a"; fi;;
    disable) rm -f "$S/$u.e"; if [ $now = 1 ]; then rm -f "$S/$u.a"; fi;;
    start|restart) [ -e "$S/$u.m" ] && exit 1; touch "$S/$u.a";;
    stop) rm -f "$S/$u.a";;
    mask) touch "$S/$u.m"; rm -f "$S/$u.e";;
  esac
done
exit 0
'''


def _bash(tmp_path, script, state, apt_rc=0):
    bin_dir, sdir = tmp_path / "bin", tmp_path / "units"
    bin_dir.mkdir(exist_ok=True)
    sdir.mkdir(exist_ok=True)
    for u, flags in state.items():
        for f in flags:
            (sdir / f"{u}.{f}").touch()
    calls = tmp_path / "systemctl-calls"
    (bin_dir / "systemctl").write_text(STUB)
    (bin_dir / "apt-get").write_text('#!/bin/bash\nexit "${APT_RC:-0}"\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", NSLCD_STATE_DIR=str(sdir),
               SYSTEMCTL_CALLS=str(calls), APT_RC=str(apt_rc))
    p = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    return (calls.read_text().splitlines() if calls.exists() else []), p.stdout, sdir


def _units(sdir):
    return {u: "".join(f for f in "eam" if (sdir / f"{u}.{f}").exists()) for u in (DEFAULT, MGMT_UNIT)}


def _reboot(sdir):
    """A reboot starts exactly the enabled, unmasked units."""
    for u in (DEFAULT, MGMT_UNIT):
        a = sdir / f"{u}.a"
        a.unlink(missing_ok=True)
        if (sdir / f"{u}.e").exists() and not (sdir / f"{u}.m").exists():
            a.touch()
    return _units(sdir)


def _rendered_ztp():
    env = Environment(loader=FileSystemLoader(str(ZTP.parent)))
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    return env.get_template(ZTP.name).render(
        switch_password="pw", switch_user="cumulus",  # pragma: allowlist secret
        cumulus_target_release="", ztp_monitoring_config="")


def _function(out, name):
    m = re.search(rf"^function {name}\(\) ?\{{.*?^\}}$", out, re.M | re.S)
    assert m, f"{name} not found in rendered ztp.sh"
    return m.group(0)


def _ztp(tmp_path, config, state, apt_rc=0, between=""):
    """install_ldap_packages, the apply (`between` simulates what it does to the units), then the
    script's own post-apply line."""
    out = _rendered_ztp()
    cfg = tmp_path / "config.sh"
    cfg.write_text(CONFIGS[config])
    script = ('log() { echo "$*"; }\n'
              f"ztp_config_file={shlex.quote(str(cfg))}\n"
              f"{_function(out, 'nslcd_mgmt_only')}\n{_function(out, 'install_ldap_packages')}\n"
              f"install_ldap_packages\n{between}\n{ZTP_POST_APPLY}\n")
    return _bash(tmp_path, script, state, apt_rc)


def _air_deploy():
    spec = importlib.util.spec_from_file_location("air_deploy_era219", NC / "scripts" / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _apply_script(ad, config):
    cmds = ad.build_switch_ni_commands("core-01", CONFIGS[config], "172.20.0.140", "pw")
    line = next(c for c in cmds if "> /opt/era/apply.sh" in c and "base64 -d" in c)
    return base64.b64decode(re.search(r"echo '([^']+)'", line).group(1)).decode()


def _push_task():
    plays = yaml.safe_load(PUSH.read_text())
    play = next(p for p in plays if p["name"] == "Confirm apply (new SSH session)")
    names = [t["name"] for t in play["tasks"]]
    i = names.index("Serve NSS from nslcd@mgmt only when LDAP uses the mgmt VRF")
    assert i > names.index("Apply to confirm"), "must run after the confirmed apply"
    return play["tasks"][i]


def _systemctl_lines(text):
    """Each service command, without a trailing `|| <failure handler>`."""
    return [ln.split(" || ")[0].strip() for ln in text.splitlines()
            if ln.strip().startswith("systemctl ")]


PATHS = {
    "ztp": lambda tmp, st: _ztp(tmp, "mgmt", st),
    "noztp": lambda tmp, st: _bash(tmp, _air_deploy().NSLCD_MGMT_ONLY_SH, st),
    "push": lambda tmp, st: _bash(tmp, _push_task()["shell"], st),
}


# ── the trigger line is what all four switch templates emit ─────────────────

@pytest.mark.parametrize("tpl", SWITCH_TEMPLATES, ids=lambda p: p.parent.parent.name)
def test_switch_templates_emit_the_exact_trigger_line(tpl):
    assert MGMT in tpl.read_text().splitlines()


# ── all three paths: end state, persistence across reboot, idempotence ─────

@pytest.mark.parametrize("path", sorted(PATHS))
@pytest.mark.parametrize("start", sorted(STATES))
def test_mgmt_vrf_leaves_only_nslcd_mgmt_enabled_and_running(tmp_path, path, start):
    state, calls = STATES[start]
    got, _, sdir = PATHS[path](tmp_path, state)
    assert got == calls
    assert _units(sdir) == WANT, "nslcd.service disabled and stopped, nslcd@mgmt enabled and running"
    assert _reboot(sdir) == WANT, "the state survives a reboot"


@pytest.mark.parametrize("path", sorted(PATHS))
def test_mgmt_vrf_second_run_changes_nothing(tmp_path, path):
    first, _, _ = PATHS[path](tmp_path, STATES["fresh (run 6: both enabled and active)"][0])
    both, _, sdir = PATHS[path](tmp_path, {})  # same unit state, calls appended
    assert both[len(first):] == [] and _units(sdir) == WANT


# ── ZTP script ──────────────────────────────────────────────────────────────

def test_ztp_runs_the_mgmt_only_step_after_the_apply():
    out = _rendered_ztp()
    assert out.count(ZTP_POST_APPLY) == 1
    assert out.index("nv config apply -y") < out.index("Configuration applied and saved successfully") \
        < out.index(ZTP_POST_APPLY)
    assert "systemctl" not in _function(out, "install_ldap_packages").split("if [ \"$ldap_mgmt_vrf\" != 1 ]")[0]


def test_ztp_reasserts_the_state_if_the_apply_reenables_nslcd_service(tmp_path):
    calls, _, sdir = _ztp(tmp_path, "mgmt", dict(WANT), between="systemctl enable --now nslcd.service")
    assert calls == ["enable --now nslcd.service", "disable --now nslcd.service", "restart nslcd@mgmt.service"]
    assert _units(sdir) == WANT and _reboot(sdir) == WANT


def test_ztp_mgmt_vrf_still_runs_if_package_install_fails(tmp_path):
    calls, _, sdir = _ztp(tmp_path, "mgmt", STATES["fresh (run 6: both enabled and active)"][0], apt_rc=100)
    assert calls == STATES["fresh (run 6: both enabled and active)"][1] and _units(sdir) == WANT


@pytest.mark.parametrize("config", ["other-vrf", "no-vrf"])
@pytest.mark.parametrize("state", [{DEFAULT: "ea", MGMT_UNIT: "ea"}, {}], ids=["on", "off"])
def test_ztp_other_ldap_vrf_keeps_todays_behaviour(tmp_path, config, state):
    assert _ztp(tmp_path, config, state)[0] == LEGACY_CALLS


def test_ztp_without_ldap_touches_no_service(tmp_path):
    assert _ztp(tmp_path, "no-ldap", {DEFAULT: "ea"})[0] == []


# ── NOZTP Node Instructions ─────────────────────────────────────────────────

def test_noztp_mgmt_vrf_apply_script_runs_the_step_after_the_apply():
    ad = _air_deploy()
    script = _apply_script(ad, "mgmt")
    assert script.count(ad.NSLCD_MGMT_ONLY_SH) == 1
    # after a successful apply, before the password step
    assert script.index("all attempts failed") < script.index(ad.NSLCD_MGMT_ONLY_SH) \
        < script.index("pw_state=unverified")


@pytest.mark.parametrize("config", ["other-vrf", "no-vrf", "no-ldap"])
def test_noztp_other_configs_do_not_touch_nslcd(config):
    assert "nslcd" not in _apply_script(_air_deploy(), config)


# ── direct push ─────────────────────────────────────────────────────────────

def test_push_task_runs_only_for_the_mgmt_line():
    task = _push_task()
    assert task["become"] is True
    assert f"'{MGMT}'" in task["when"] and ".splitlines()" in task["when"]
    assert "-config.sh" in task["when"]
    assert task["shell"].splitlines()[0] == "set -e", "a failing systemctl fails the task"


@pytest.mark.parametrize("start", sorted(STATES))
def test_push_task_reports_changed_only_when_it_changed_something(tmp_path, start):
    state, calls = STATES[start]
    _, out, _ = _bash(tmp_path, _push_task()["shell"], state)
    assert ("nslcd-mgmt-only-changed" in out) is bool(calls)


def test_three_paths_run_the_same_service_commands():
    ztp = _systemctl_lines(_function(_rendered_ztp(), "nslcd_mgmt_only"))
    ni = _systemctl_lines(_air_deploy().NSLCD_MGMT_ONLY_SH)
    push = _systemctl_lines(_push_task()["shell"])
    assert ztp == ni == push == [
        "systemctl disable --now nslcd.service", "systemctl enable nslcd@mgmt.service",
        "systemctl restart nslcd@mgmt.service"]
