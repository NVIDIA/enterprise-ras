# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-240: the legacy L2 air-oob-switch bridge Node Instruction.

On Air, the bridge's first `nv config apply` hit boot networking (ifreload
exit 89) and NVUE rolled the bridge back. The NI must retry the complete
bridge transaction a bounded number of times, verify kernel bridge
membership and PVIDs against the intended ports, and fail without reporting
success when the retries run out or the verification fails.

Both emitters are exercised: the Air API injector in air-deploy.py and the
pasteable script from generate-node-instructions.py. The emitted script runs
under bash with `nv`, `bridge` and `sleep` stubbed on PATH; this is offline
evidence only, not an Air run.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))
import airlib.api as air_api  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


air_deploy = _load("air_deploy", "air-deploy.py")
node_instructions = _load("generate_node_instructions", "generate-node-instructions.py")

# 12 bridge ports, as on 2-4-3-200 SU2: eight on the untagged air-mgmt
# plane (PVID 1) and four on OOB VLAN 777.
INTENDED_PVIDS = {
    "swp1": 1, "swp2": 1, "swp3": 1, "swp4": 1, "swp5": 1, "swp6": 1,
    "swp7": 777, "swp8": 777,
    "swp9": 1, "swp10": 777, "swp11": 1, "swp12": 777,
}


def _link(a, ai, b, bi):
    return [{"node": a, "interface": ai}, {"node": b, "interface": bi}]


def _topology():
    peers = {
        "swp1": ("core-01", "eth0"), "swp2": ("core-02", "eth0"),
        "swp3": ("leaf-01", "eth0"), "swp4": ("leaf-02", "eth0"),
        "swp5": ("oob-01", "eth0"), "swp6": ("oob-02", "eth0"),
        "swp7": ("oob-01", "swp49"), "swp8": ("oob-02", "swp49"),
        "swp9": ("dhcp-oob", "eth1"), "swp10": ("dhcp-oob", "eth2"),
        "swp11": ("oob-server-01", "eth1"), "swp12": ("oob-server-01", "eth2"),
    }
    links = [_link("air-oob-switch", swp, node, iface)
             for swp, (node, iface) in peers.items()]
    nodes = {n: {} for n in {"air-oob-switch", *(p[0] for p in peers.values())}}
    return {
        "content": {"nodes": nodes, "links": links, "oob": False},
        "_oob_uplink_mode": "l2",
        "_air_oob": {"oob_subnets": ["10.0.0.0/24"],
                     "oob_switch_names": ["oob-01", "oob-02"]},
    }


def _air_deploy_ni(monkeypatch):
    """The shell script air-deploy.py sends to Air for air-oob-switch."""
    sent = []
    monkeypatch.setattr(air_api, "_find_node_id", lambda *a, **k: "node-id")
    monkeypatch.setattr(air_api, "_post_instruction",
                        lambda client, api, headers, node_id, v3, v1: sent.append(v3) or {})
    air_deploy._inject_air_oob_instructions(None, "https://air.nvidia.com", "tok", "sim", _topology())
    assert len(sent) == 1 and sent[0]["executor"] == "shell"
    return sent[0]["data"]


def _manual_ni(monkeypatch):
    """The pasteable air-oob-switch.sh from generate-node-instructions.py."""
    return node_instructions.generate_air_oob_switch(_topology())


BOUND = getattr(air_deploy, "AIR_OOB_BRIDGE_ATTEMPTS", 6)

GENERATORS = [pytest.param(_air_deploy_ni, id="air-deploy"),
              pytest.param(_manual_ni, id="generate-node-instructions")]

STUB_NV = """#!/bin/bash
echo "$*" >> "$STUB/nv.log"
fails=$(cat "$STUB/set_fails" 2>/dev/null)
if [ "$1" = set ] && [ "${fails:-0}" -gt 0 ]; then
  echo $((fails - 1)) > "$STUB/set_fails"
  exit 1
fi
if [ "$1 $2" = "config apply" ]; then
  rc=$(head -n1 "$STUB/apply_rcs" 2>/dev/null)
  sed -i 1d "$STUB/apply_rcs" 2>/dev/null
  exit "${rc:-${STUB_APPLY_DEFAULT:-0}}"
fi
exit 0
"""
STUB_BRIDGE = """#!/bin/bash
# While $STUB/bad_verifies > 0, serve the bad kernel state; each vlan read
# (the second read of one verification) uses up one bad verification.
bad=$(cat "$STUB/bad_verifies" 2>/dev/null)
case "$*" in
  *link*) if [ "${bad:-0}" -gt 0 ]; then cat "$STUB/links_bad.json"; else cat "$STUB/links.json"; fi ;;
  *vlan*) if [ "${bad:-0}" -gt 0 ]; then cat "$STUB/vlans_bad.json"; echo $((bad - 1)) > "$STUB/bad_verifies"
          else cat "$STUB/vlans.json"; fi ;;
  *) exit 1 ;;
esac
"""
STUB_SLEEP = '#!/bin/bash\necho "$*" >> "$STUB/sleep.log"\n'


def _kernel_state(pvids, missing=(), no_master=()):
    """`bridge -j link show` / `bridge -j vlan show` for the given ports.

    A `no_master` port keeps its PVID but has no bridge master."""
    links = [{"ifname": p} if p in no_master else {"ifname": p, "master": "br_default"}
             for p in pvids if p not in missing]
    links.append({"ifname": "eth0"})
    vlans = [{"ifname": p, "vlans": [{"vlan": v, "flags": ["PVID", "Egress Untagged"]}]}
             for p, v in pvids.items() if p not in missing]
    vlans.append({"ifname": "br_default", "vlans": [{"vlan": 1}, {"vlan": 777}]})
    return links, vlans


def _run(ni, tmp_path, apply_rcs=(), apply_default=0, pvids=None, missing=(), bad_verifies=0,
         no_master=(), set_fails=0):
    stub = tmp_path / "stub"
    bindir = tmp_path / "bin"
    stub.mkdir()
    bindir.mkdir()
    for name, body in (("nv", STUB_NV), ("bridge", STUB_BRIDGE), ("sleep", STUB_SLEEP)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    (stub / "apply_rcs").write_text("".join(f"{rc}\n" for rc in apply_rcs))
    links, vlans = _kernel_state(pvids or INTENDED_PVIDS, missing, no_master)
    (stub / "links.json").write_text(json.dumps(links))
    (stub / "vlans.json").write_text(json.dumps(vlans))
    links_bad, vlans_bad = _kernel_state(INTENDED_PVIDS, missing=("swp12",))
    (stub / "links_bad.json").write_text(json.dumps(links_bad))
    (stub / "vlans_bad.json").write_text(json.dumps(vlans_bad))
    (stub / "bad_verifies").write_text(f"{bad_verifies}\n")
    (stub / "set_fails").write_text(f"{set_fails}\n")
    script = tmp_path / "ni.sh"
    script.write_text(ni)
    env = {**os.environ, "STUB": str(stub), "STUB_APPLY_DEFAULT": str(apply_default),
           "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                          env=env, timeout=60)
    nv_log = (stub / "nv.log").read_text().splitlines() if (stub / "nv.log").exists() else []
    sleeps = (stub / "sleep.log").read_text().split() if (stub / "sleep.log").exists() else []
    return proc, nv_log, sleeps


def _attempts(nv_log):
    """Split the nv call log into one list per apply attempt."""
    attempts, current = [], []
    for line in nv_log:
        current.append(line)
        if line.startswith("config apply"):
            attempts.append([c for c in current if c.startswith("set ")])
            current = []
    return attempts


def _logged_exit_codes(proc):
    return [int(rc) for rc in re.findall(r"attempt \d+/\d+: NVUE bridge transaction exited (\d+)", proc.stderr)]


def _reports_success(proc):
    return "air-oob-bridge: OK" in proc.stdout + proc.stderr


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_intended_bridge_applies_once_and_reports_success(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert len(_attempts(nv_log)) == 1
    assert _reports_success(proc)


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_exit_89_then_success_retries_the_whole_transaction(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path, apply_rcs=(89, 0))
    assert proc.returncode == 0, proc.stderr
    attempts = _attempts(nv_log)
    assert len(attempts) == 2
    assert _logged_exit_codes(proc) == [89, 0]
    # The retry restages every bridge command, not just the apply.
    assert attempts[1] == attempts[0]
    assert any("br_default access 777" in c for c in attempts[1])
    assert any(c.startswith("set bridge domain br_default type vlan-aware") for c in attempts[1])
    assert _reports_success(proc)


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_exit_89_until_the_bound_fails_without_success(make_ni, monkeypatch, tmp_path):
    proc, nv_log, sleeps = _run(make_ni(monkeypatch), tmp_path, apply_default=89)
    assert proc.returncode != 0
    assert air_deploy.AIR_OOB_BRIDGE_ATTEMPTS == 6
    assert len(_attempts(nv_log)) == BOUND
    assert _logged_exit_codes(proc) == [89] * BOUND
    assert sleeps == [str(air_deploy.AIR_OOB_BRIDGE_RETRY_DELAY_S)] * (BOUND - 1)
    assert nv_log.count("config detach") == BOUND - 1
    assert not _reports_success(proc)
    assert "FAILED" in proc.stderr


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_missing_bridge_member_fails_verification(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path, missing=("swp12",))
    assert proc.returncode != 0
    assert len(_attempts(nv_log)) == BOUND
    assert _logged_exit_codes(proc) == [0] * BOUND
    assert not _reports_success(proc)
    assert "swp12" in proc.stderr


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_port_with_right_pvid_but_no_bridge_master_fails_verification(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path, no_master=("swp3",))
    assert proc.returncode != 0
    assert len(_attempts(nv_log)) == BOUND
    assert not _reports_success(proc)
    assert "swp3 is not a member of br_default" in proc.stderr


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_failed_staging_command_skips_the_apply_and_retries(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path, set_fails=1)
    assert proc.returncode == 0, proc.stderr
    assert _logged_exit_codes(proc) == [1, 0]
    # Attempt 1 stops at the failed `nv set`: one apply in total, after one detach.
    assert nv_log.count("config apply -y") == 1
    assert nv_log.index("config detach") < nv_log.index("config apply -y")
    assert _reports_success(proc)


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_wrong_pvid_fails_verification(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path, pvids={**INTENDED_PVIDS, "swp10": 1})
    assert proc.returncode != 0
    assert len(_attempts(nv_log)) == BOUND
    assert _logged_exit_codes(proc) == [0] * BOUND
    assert not _reports_success(proc)
    assert "swp10" in proc.stderr


@pytest.mark.parametrize("make_ni", GENERATORS)
def test_applied_but_unverified_then_verified_retries_and_succeeds(make_ni, monkeypatch, tmp_path):
    proc, nv_log, _ = _run(make_ni(monkeypatch), tmp_path, bad_verifies=1)
    assert proc.returncode == 0, proc.stderr
    assert len(_attempts(nv_log)) == 2
    assert _logged_exit_codes(proc) == [0, 0]
    assert "attempt 1/6: applied, but the kernel bridge does not match" in proc.stderr
    assert _reports_success(proc)


def test_both_generators_emit_the_same_bridge_transaction(monkeypatch):
    def body(ni):
        return [line for line in ni.splitlines() if line.strip() and not line.startswith("#")]
    assert body(_air_deploy_ni(monkeypatch)) == body(_manual_ni(monkeypatch))
