# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""validate-config recognizes the Cumulus Linux 5.19.0 default IPv6 control-plane ACL.

5.19.0 adds `acl-ipv6-default-whitelist` ("Default IPv6 control plane ACL",
5.19 What's New) to every switch's running config. ERA never emits it, so
phase 1 on `e7622f3f` reported the same 17 lines as EXTRA on all 8 switches
(ERA-221, job 581777627). Only on a switch at 5.19.0 or later, and only those
exact lines, are recognized; on 5.18 and earlier the comparison is unchanged.
The version is the one the switch reports (`/etc/lsb-release`), else the
site's pinned `cumulus_target_version`.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment

NC = Path(__file__).resolve().parent.parent
PLAYBOOK = NC / "playbooks" / "validate-config.yml"
COMPARE = "Compare and format results for each switch"
FANOUT = "Pull running config from ALL switches in parallel (fan-out from jump)"
READ_VERSIONS = "Record the Cumulus version each switch reports"
RESHAPE = "Reshape parallel output into running_configs (preserves contract)"
PUBLISH = "Publish running_configs"

ACL = "nv set acl acl-ipv6-default-whitelist"
PORTS = {9000: 4222, 9010: 4223, 9020: 9100, 9030: 8001, 9040: 2623}
CL519_DEFAULT_IPV6_ACL = [
    line
    for rule, port in PORTS.items()
    for line in (f"{ACL} rule {rule} action deny",
                 f"{ACL} rule {rule} match ip protocol tcp",
                 f"{ACL} rule {rule} match ip tcp dest-port {port}")
] + [f"{ACL} type ipv6",
     "nv set system control-plane acl acl-ipv6-default-whitelist inbound"]
BASE = "nv set system hostname leaf01\nnv set router bfd state enabled\n"
SW = "leaf01"


def _task(name):
    for play in yaml.safe_load(PLAYBOOK.read_text()):
        for task in play.get("tasks", []):
            if task.get("name") == name:
                return dict(task)
    raise AssertionError(f"no task named {name!r}")


def _render(shell, switch_version, inventory_version, ip_mode):
    hostvars = {"ansible_host": "10.0.0.1", "ip_assignment_mode": ip_mode}
    if inventory_version is not None:
        hostvars["cumulus_target_version"] = inventory_version
    return Environment().from_string(shell).render(
        item={"item": SW, "stdout_lines": ["nv set system hostname leaf01"]},
        hostvars={SW: hostvars},
        switch_cl_versions={SW: switch_version},
        custom_unset_map={SW: []})


def _run(tmp_path, shell, generated, running):
    work = tmp_path / "w"
    work.mkdir(exist_ok=True)
    shutil.copy(NC / "scripts" / "normalize_nvue.py", work / "normalize_nvue.py")
    (work / f"gen_{SW}.txt").write_text(generated)
    (work / f"run_{SW}.txt").write_text(running)
    proc = subprocess.run(["bash", "-c", shell.replace("/tmp/", f"{work}/")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _compare(tmp_path, extras, switch_version, inventory_version=None, ip_mode="dhcp"):
    shell = _render(_task(COMPARE)["shell"], switch_version, inventory_version, ip_mode)
    out = _run(tmp_path, shell, BASE, BASE + "".join(f"{line}\n" for line in extras))
    return out.split("RESULT:")[1].split()[0], out


def test_fixture_is_the_phase1_extra_set():
    assert len(CL519_DEFAULT_IPV6_ACL) == len(set(CL519_DEFAULT_IPV6_ACL)) == 17


# ── 5.19.0 and later: the exact default is recognized ───────────────────

@pytest.mark.parametrize("ip_mode", ["dhcp", "static"])
@pytest.mark.parametrize("version", ["5.19.0", "5.19.1", "5.20.0", "6.0.0"])
def test_cl519_and_later_default_ipv6_acl_matches(tmp_path, version, ip_mode):
    result, out = _compare(tmp_path, CL519_DEFAULT_IPV6_ACL, version, ip_mode=ip_mode)
    assert result == "MATCH", out
    assert f"Cumulus version: {version} (switch)" in out


def test_inventory_pin_is_used_when_the_switch_reports_no_version(tmp_path):
    result, out = _compare(tmp_path, CL519_DEFAULT_IPV6_ACL, "", inventory_version="5.19.0")
    assert result == "MATCH", out
    assert "Cumulus version: 5.19.0 (inventory)" in out


@pytest.mark.parametrize("extra", [
    f"{ACL} rule 9050 action deny",
    f"{ACL} rule 9000 match ip tcp dest-port 22",
    f"{ACL} rule 9000 match ip tcp dest-port 42220",
    f"{ACL} rule 9000 match ip tcp dest-port 4223",
    f"{ACL} rule 9000 match ip protocol udp",
    f"{ACL} rule 9000 action permit",
    f"{ACL} rule 9000 match ip dest-ip ::/0",
    f"{ACL} type ipv4",
    "nv set acl acl-ipv6-custom type ipv6",
    "nv set acl acl-ipv6-default-whitelist2 type ipv6",
    "nv set system control-plane acl acl-ipv6-custom inbound",
    "nv set system control-plane acl acl-ipv6-default-whitelist outbound",
    "nv set system control-plane acl acl-ipv6-default-whitelist inbound x",
    "nv set interface swp1 acl acl-ipv6-default-whitelist inbound",
], ids=["new-rule", "other-port", "longer-port", "other-rules-port", "udp", "permit",
        "new-match", "ipv4-type", "other-acl", "suffixed-acl", "other-binding",
        "outbound", "suffixed-binding", "interface-binding"])
def test_anything_else_in_an_ipv6_acl_is_still_extra_on_519(tmp_path, extra):
    result, out = _compare(tmp_path, CL519_DEFAULT_IPV6_ACL + [extra], "5.19.0")
    assert result == "MISMATCH", out
    assert "Extra on switch:     1\n" in out
    assert f"  + {extra}\n" in out


# ── 5.18 and earlier: unchanged, the same 17 lines are EXTRA ────────────

@pytest.mark.parametrize("switch_version,inventory_version", [
    ("5.18.3", None), ("5.18.0", None), ("5.16.1", None), ("5.9.2", None),
    ("5.18.3", "5.19.0"),  # the switch's own version wins over the pin
    ("", "5.18.3"), ("", None),
], ids=["5.18.3", "5.18.0", "5.16.1", "5.9.2", "switch-over-pin", "pin-5.18", "unknown"])
def test_before_519_the_same_lines_are_still_extra(tmp_path, switch_version, inventory_version):
    result, out = _compare(tmp_path, CL519_DEFAULT_IPV6_ACL, switch_version, inventory_version)
    assert result == "MISMATCH", out
    assert "Extra on switch:     17\n" in out
    for line in CL519_DEFAULT_IPV6_ACL:
        assert f"  + {line}\n" in out


def _without_519_block(shell):
    stripped, n = re.subn(r"\n *# CL519-BEGIN.*?# CL519-END\n", "\n", shell, flags=re.S)
    assert n == 1
    return stripped


def _scrub_version(out):
    return re.sub(r"\nCumulus version: [^\n]*\n", "\n", out)


@pytest.mark.parametrize("switch_version,inventory_version",
                         [("5.18.3", None), ("5.16.1", "5.18.3"), ("", None)])
@pytest.mark.parametrize("config", ["csl-01", "oob-switch-01", "gsl-plane1-01"])
def test_before_519_compare_output_is_byte_identical_to_no_519_handling(
        tmp_path, config, switch_version, inventory_version):
    generated = (NC / "output" / "2-8-9-800" / "default" / "configs" / f"{config}-config.sh").read_text()
    running = generated + "".join(f"{line}\n" for line in CL519_DEFAULT_IPV6_ACL + [
        "nv set system config backup enable off",
        "nv set interface swp1 type swp",
        "nv set acl acl-ipv6-custom type ipv6",
    ])
    shell = _task(COMPARE)["shell"]
    for ip_mode in ("dhcp", "static"):
        got = _run(tmp_path, _render(shell, switch_version, inventory_version, ip_mode), generated, running)
        want = _run(tmp_path, _render(_without_519_block(shell), switch_version, inventory_version, ip_mode),
                    generated, running)
        assert _scrub_version(got) == _scrub_version(want)
        for line in CL519_DEFAULT_IPV6_ACL:
            assert f"  + {line}\n" in got


# ── the version the switch reports reaches the comparison ───────────────

STUB_TIMEOUT = "#!/bin/bash\nshift\nexec \"$@\"\n"
STUB_SSHPASS = "#!/bin/bash\n[ \"$1\" = \"-e\" ] && shift\nexec \"$@\"\n"
STUB_SSH = """#!/bin/bash
remote="${@: -1}"
case "$remote" in
  *lsb-release*) printf '%s\\n' "$STUB_VERSION" ;;
  *"nv config show"*) printf 'nv set system hostname %s\\nnv set router bfd state enabled\\n' "${@: -2:1}" ;;
  *) echo ok ;;
esac
"""


@pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="ansible-playbook required")
@pytest.mark.parametrize("reported,want", [
    ("5.19.0", "5.19.0"),
    ("5.18.3", "5.18.3"),
    ("", ""),
    ("5.19.0$(touch PWNED)", "5.19.0"),
], ids=["519", "518", "none", "hostile"])
def test_fanout_records_the_reported_version_and_keeps_running_config(tmp_path, reported, want):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("timeout", STUB_TIMEOUT), ("sshpass", STUB_SSHPASS), ("ssh", STUB_SSH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    result = tmp_path / "result.json"
    tasks = [_task(n) for n in (FANOUT, READ_VERSIONS, RESHAPE, PUBLISH)]
    tasks.append({"copy": {"dest": str(result), "content":
                           "{{ {'rc': running_configs, 'v': switch_cl_versions} | to_json }}"}})
    play = [{"hosts": "jump", "gather_facts": False, "tasks": tasks}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    (tmp_path / "hosts").write_text(
        f"[jump]\nlocalhost ansible_connection=local ansible_python_interpreter={sys.executable}\n"
        "[switches]\nsw1 ansible_host=10.0.0.1\nsw2 ansible_host=10.0.0.2\n")
    (tmp_path / "vars.json").write_text(json.dumps({"switch_password": "pw", "switch_list": ["sw1", "sw2"]}))  # pragma: allowlist secret
    env = {"PATH": f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(tmp_path),
           "STUB_VERSION": reported, "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-tmp")}
    r = subprocess.run(["ansible-playbook", "-i", str(tmp_path / "hosts"), str(tmp_path / "play.yml"),
                        "-e", f"@{tmp_path / 'vars.json'}"],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    assert not (tmp_path / "PWNED").exists()
    data = json.loads(result.read_text())
    assert data["v"] == {"sw1": want, "sw2": want}
    by_switch = {x["item"]: x for x in data["rc"]["results"]}
    assert sorted(by_switch) == ["sw1", "sw2"]
    for sw, ip in (("sw1", "10.0.0.1"), ("sw2", "10.0.0.2")):
        want_stdout = f"nv set system hostname cumulus@{ip}\nnv set router bfd state enabled\n"
        assert by_switch[sw]["stdout"] == want_stdout
        assert by_switch[sw]["stdout_lines"] == want_stdout.split("\n")
