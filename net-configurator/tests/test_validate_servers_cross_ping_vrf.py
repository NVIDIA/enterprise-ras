# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-218: validate-servers' cross-ping expects what the role VRFs allow.

Runs the real build / run / parse tasks of ``validate-servers.yml`` under
ansible-playbook. ``ssh`` and the remote ``ping`` are stubs: a source in
DOWN_HOSTS refuses the login, and a ping gets a reply only when the source
and target addresses sit in the same VRF of the simulated fabric (or the
fabric leaks).
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import jinja2
import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
PLAYBOOK = NC / "playbooks" / "validate-servers.yml"
TASKS = ("Build cross-ping test list", "Run cross-ping tests", "Parse cross-ping results")
pytestmark = pytest.mark.skipif(not shutil.which("ansible-playbook"),
                                reason="ansible-playbook required")

STUB_SSHPASS = """#!/bin/bash
[ "$1" = "-e" ] && shift
exec "$@"
"""
STUB_SSH = """#!/bin/bash
host=""; for a in "$@"; do case "$a" in ubuntu@*) host="${a#ubuntu@}";; esac; done
case " $DOWN_HOSTS " in *" $host "*) echo "Permission denied" >&2; exit 255;; esac
case " $DROP_HOSTS " in *" $host "*) echo XPING_LOGIN_OK; echo "Connection closed by $host" >&2; exit 255;; esac
PATH="$STUB_REMOTE_BIN:$PATH" bash -c "${@: -1}"
"""
STUB_PING = """#!{py}
import os, sys
a = sys.argv[1:]
src = a[a.index("-I") + 1]
dst = next(x for x in a if x[0].isdigit() and x.count(".") == 3 and x != src)
err = os.environ.get("PING_ERR")
if err == "bind":
    print("ping: bind: Cannot assign requested address", file=sys.stderr)
    sys.exit(2)
if err == "missing":
    print("bash: line 1: ping: command not found", file=sys.stderr)
    sys.exit(127)
if err == "unparseable":
    sys.exit(1)
if err == "hang":
    import time
    time.sleep(4)
    sys.exit(1)
vrf = dict(p.split("=") for p in os.environ["FABRIC"].split(","))
of = lambda ip: next(v for k, v in vrf.items() if ip.startswith(k))
if os.environ.get("LEAK") or of(src) == of(dst):
    print(f"64 bytes from {{dst}}: icmp_seq=1 ttl=63 time=1 ms")
    print(f"--- {{dst}} ping statistics ---")
    print("1 packets transmitted, 1 received, 0% packet loss, time 0ms")
    sys.exit(0)
print(f"From {{src}} icmp_seq=1 Destination Host Unreachable")
print(f"--- {{dst}} ping statistics ---")
print("1 packets transmitted, 0 received, +1 errors, 100% packet loss, time 0ms")
sys.exit(1)
"""
INVENTORY = """[jump]
localhost ansible_connection=local ansible_python_interpreter={py}
[nodes]
su-01-node-01 ansible_host=10.9.0.1
su-01-node-02 ansible_host=10.9.0.2
[support]
support-01 ansible_host=10.9.0.11
support-02 ansible_host=10.9.0.12
[storage]
storage-01 ansible_host=10.9.0.21
storage-02 ansible_host=10.9.0.22
"""
DEVICES = {
    "su-01-node-01": {"role": "compute", "bond_ip": "172.16.178.11/24"},
    "su-01-node-02": {"role": "compute", "bond_ip": "172.16.178.12/24"},
    "support-01": {"role": "support", "bond_ip1": "172.16.179.11/24"},
    "support-02": {"role": "support", "bond_ip1": "172.16.179.12/24"},
    "storage-01": {"role": "storage", "bond_ip1": "172.16.180.11/24"},
    "storage-02": {"role": "storage", "bond_ip1": "172.16.180.12/24"},
}
SUPPORT_TO_COMPUTE = ("support-01", "su-01-node-01")


def _common(support_vrf):
    return {"cpu_vlan": 300, "support_vlan": 400, "storage_vlan": 500,
            "cpu_vrf": "INBAND", "support_vrf": support_vrf, "storage_vrf": "STORAGE"}


def _fabric(support_vrf):
    return f"172.16.178.=INBAND,172.16.179.={support_vrf},172.16.180.=STORAGE"


def _tasks():
    tasks = {t["name"]: dict(t) for t in yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"]
             if t.get("name") in TASKS}
    for t in tasks.values():
        t.pop("no_log", None)
    return [tasks[n] for n in TASKS]


def _run(tmp_path, support_vrf, fabric_support_vrf=None, leak=False, down=(), drop=(), ping_err=""):
    bin_dir, remote_bin = tmp_path / "bin", tmp_path / "rbin"
    bin_dir.mkdir()
    remote_bin.mkdir()
    for d, name, body in ((bin_dir, "sshpass", STUB_SSHPASS), (bin_dir, "ssh", STUB_SSH),
                          (remote_bin, "ping", STUB_PING.format(py=sys.executable))):
        (d / name).write_text(body)
        (d / name).chmod(0o755)
    out = tmp_path / "out.json"
    dump = {"name": "dump", "copy": {"dest": str(out), "content":
            "{{ {'tests': cross_pings | from_json, 'parsed': xping_parsed | default([])} | to_json }}"}}
    play = [{"hosts": "localhost", "gather_facts": False, "tasks": _tasks() + [dump]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False, allow_unicode=True))
    (tmp_path / "hosts").write_text(INVENTORY.format(py=sys.executable))
    (tmp_path / "vars.json").write_text(json.dumps({
        "server_ansible_password": "pw", "devices": DEVICES, "common": _common(support_vrf),
        "xping_timeout_s": 2}))
    env = {"PATH": f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin",
           "HOME": str(tmp_path), "STUB_REMOTE_BIN": str(remote_bin),
           "FABRIC": _fabric(fabric_support_vrf or support_vrf), "LEAK": "1" if leak else "",
           "DOWN_HOSTS": " ".join(down), "DROP_HOSTS": " ".join(drop), "PING_ERR": ping_err,
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "at")}
    r = subprocess.run(["ansible-playbook", "-i", str(tmp_path / "hosts"), str(tmp_path / "play.yml"),
                        "-e", f"@{tmp_path / 'vars.json'}"],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    got = json.loads(out.read_text())
    return ({(t["from"], t["to"]): t.get("expect") for t in got["tests"]},
            {(p["from"], p["to"]): p["status"] for p in got["parsed"]})


def test_separate_support_vrf_expects_support_to_compute_isolated(tmp_path):
    expect, status = _run(tmp_path, "STORAGE")
    assert expect[SUPPORT_TO_COMPUTE] == "FAIL"
    assert status[SUPPORT_TO_COMPUTE] == "PASS"
    assert {k: v for k, v in expect.items() if k != SUPPORT_TO_COMPUTE} == {
        ("su-01-node-01", "su-01-node-02"): "PASS", ("storage-01", "storage-02"): "PASS",
        ("support-01", "support-02"): "PASS"}
    assert set(status.values()) == {"PASS"}


def test_separate_support_vrf_reports_a_reply_across_vrfs_as_a_leak(tmp_path):
    _, status = _run(tmp_path, "STORAGE", leak=True)
    assert status[SUPPORT_TO_COMPUTE] == "FAIL"
    assert status[("support-01", "support-02")] == "PASS"


def test_shared_support_vrf_expects_support_to_reach_compute(tmp_path):
    expect, status = _run(tmp_path, "INBAND")
    assert set(expect.values()) == {"PASS"}
    assert set(status.values()) == {"PASS"}


def test_shared_support_vrf_fails_when_support_cannot_reach_compute(tmp_path):
    _, status = _run(tmp_path, "INBAND", fabric_support_vrf="STORAGE")
    assert status[SUPPORT_TO_COMPUTE] == "FAIL"


@pytest.mark.parametrize("support_vrf", ["STORAGE", "INBAND"])
def test_unreachable_source_is_unreachable_never_isolation(tmp_path, support_vrf):
    _, status = _run(tmp_path, support_vrf, down=("10.9.0.11",))
    assert status[SUPPORT_TO_COMPUTE] == "UNREACHABLE"
    assert status[("support-01", "support-02")] == "UNREACHABLE"
    assert status[("su-01-node-01", "su-01-node-02")] == "PASS"


def test_an_unreachable_cross_ping_fails_validate_servers():
    gate = next(t for t in yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"]
                if t.get("name", "").startswith("Fail if any server unreachable"))
    parsed = [{"status": "PASS"}, {"status": "UNREACHABLE"}, {"status": "ERROR"}]
    failing = jinja2.Environment().from_string(gate["vars"]["xping_fail"]).render(xping_parsed=parsed)
    assert "UNREACHABLE" in failing
    assert "ERROR" in failing
    assert "PASS" not in failing


@pytest.mark.parametrize("support_vrf", ["STORAGE", "INBAND"])
def test_ssh_failure_after_login_is_an_error_never_isolation(tmp_path, support_vrf):
    _, status = _run(tmp_path, support_vrf, drop=("10.9.0.11",))
    assert status[SUPPORT_TO_COMPUTE] == "ERROR"
    assert status[("support-01", "support-02")] == "ERROR"
    assert status[("su-01-node-01", "su-01-node-02")] == "PASS"


@pytest.mark.parametrize("ping_err", ["bind", "missing", "unparseable", "hang"])
def test_a_probe_that_did_not_run_cleanly_is_an_error_never_isolation(tmp_path, ping_err):
    """Only a completed ping that reported loss is isolation (ERA-218 review)."""
    _, status = _run(tmp_path, "STORAGE", ping_err=ping_err)
    assert set(status.values()) == {"ERROR"}, status

