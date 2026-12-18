# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Offline run of the failover task in playbooks/validate-evpn-mh-failover.yml.

The shipped shell is rendered with a fake plan and run against a stub
`sshpass` that models one EVPN-MH segment: the DF loses the segment when its
member port goes down and the peer takes over (or not, with MH_MOVE=0). The
record it prints is then judged by scripts/evpn_mh_failover_eval.py.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import jinja2
import yaml

NC = Path(__file__).resolve().parent.parent
PLAYBOOK = NC / "playbooks" / "validate-evpn-mh-failover.yml"
EVAL = NC / "scripts" / "evpn_mh_failover_eval.py"
TASK = "Run the controlled failover and recovery (fan-out from jump)"
SWPW, SRVPW = "sw-p4ss-token", "srv-p4ss-token"

STUB = r'''#!{py}
import json, os, sys, time
st = os.environ["MH_STATE"]
state = json.load(open(st)) if os.path.exists(st) else {"link": "UP"}
args = sys.argv[1:]
dest, cmd = args[-2], args[-1]
host = dest.split("@", 1)[1]
open(os.environ["MH_LOG"], "a").write(" ".join(args) + "\n")
esi = "03:44:38:39:ff:00:aa:00:00:0a"
def table(df):
    if df is None:
        return {}
    flags = {"local": "on"}
    if not df:
        flags["non-designated-forward"] = "on"
    return {esi: {"flags": flags, "local-interface": "bond1s0"}}
df_ip, peer_ip = os.environ["MH_DF_IP"], os.environ["MH_PEER_IP"]
bypass = os.environ.get("MH_BYPASS", "0") == "1"
paired = os.environ.get("MH_VIRTUAL_LINK") == "1"
host_up = state.get("host_link", "UP") == "UP"
up = state["link"] == "UP"
if "show evpn es detail json" in cmd:
    sys.stdin.readline()
    by = bypass and not (host == peer_ip and os.environ.get("MH_BYPASS_ONE") == "1")
    flags = ["local", "df"] + (["bypass"] if by else []) + ["operUp"]
    print(json.dumps([{"esi": esi, "accessPort": "bond1s0", "flags": flags}]))
elif bypass and "nv show evpn multihoming esi" in cmd:
    print(json.dumps(table(True if (up or host != df_ip) else None)))
elif "lldpctl" in cmd:
    active_on = os.environ.get("MH_ACTIVE_ON", "core-02")
    if os.environ.get("MH_SWAP_LLDP") == "1":
        state["lldp_queries"] = state.get("lldp_queries", 0) + 1
        if state["lldp_queries"] > 1:
            active_on = "core-01" if active_on == "core-02" else "core-02"
    other = "core-01" if active_on == "core-02" else "core-02"
    for i, sw in (("eth1", active_on), ("eth2", other)):
        print("Interface:    %s, via: LLDP\n    SysName:      %s\n    PortID:       ifname swp1s0" % (i, sw))
elif bypass and "/proc/net/bonding" in cmd:
    failback = os.environ.get("MH_FAILBACK", "1") == "1"
    moved = os.environ.get("MH_MOVE", "1") == "1"
    if not (host_up if paired else up):
        active = "eth2" if moved else "eth1"
    else:
        active = "eth1" if (failback or not state.get("was_down")) else "eth2"
    if up and state.get("was_down") and os.environ.get("MH_DELAY_FAILBACK") == "1":
        state["restored_reads"] = state.get("restored_reads", 0) + 1
        if state["restored_reads"] <= 3:
            active = "eth2"
    prim = "Primary Slave: eth1 (primary_reselect always)" if failback else "Primary Slave: None"
    print("Bonding Mode: fault-tolerance (active-backup)\n%s\nCurrently Active Slave: %s\nMII Status: up\n\n"
          "Slave Interface: eth1\nMII Status: %s\n\nSlave Interface: eth2\nMII Status: up" % (prim, active, "up" if (host_up if paired else up) else "down"))
elif "nv show evpn multihoming esi" in cmd:
    up = state["link"] == "UP"
    if os.environ.get("MH_LATE_DF") == "1" and state.get("was_down"):
        key = f"query_{up}_{host}"
        state[key] = state.get(key, 0) + 1
        if state[key] == 1:
            up = not up
    moved = os.environ.get("MH_MOVE", "1") == "1"
    if host == df_ip and not up and os.environ.get("MH_DFQ_FAIL") == "1":
        sys.exit(255)
    if os.environ.get("MH_BASE_NODF") == "1" and up:
        out = table(False)
    elif host == df_ip:
        out = table(True if up else None)
    else:
        out = table(False if up else moved)
    print(json.dumps(out))
elif "/sys/class/net/" in cmd and "/flags" in cmd:
    active = host_up if dest.startswith("ubuntu@") else up
    print("0x1003" if active else "0x1002")
elif cmd.startswith("sudo -n ip link set dev eth1"):
    down = " down" in cmd
    if os.environ.get("MH_FAIL_ENDPOINT") == "host" and down:
        sys.exit(1)
    if os.environ.get("MH_RESTORE_FAILURES") and not down:
        state["host_restore_calls"] = state.get("host_restore_calls", 0) + 1
        if state["host_restore_calls"] <= int(os.environ["MH_RESTORE_FAILURES"]):
            json.dump(state, open(st, "w"))
            sys.exit(1)
    state["host_link"] = "DOWN" if down else "UP"
    if "date " in cmd:
        print(time.time())
elif "ip link set swp1s0" in cmd:
    pw = sys.stdin.readline().strip()
    if pw != os.environ["MH_SWPW"] or host != df_ip:
        sys.exit(1)
    if os.environ.get("MH_FAIL_ENDPOINT") == "switch" and cmd.endswith("down"):
        sys.exit(1)
    state["link"] = "DOWN" if cmd.endswith("down") else "UP"
    state["was_down"] = state.get("was_down") or cmd.endswith("down")
elif "ip -br link show" in cmd:
    print("swp1s0 %s" % state["link"])
elif "/proc/net/bonding" in cmd:
    print("Currently Active Slave: eth1\nMII Status: up\n\nSlave Interface: eth1\nMII Status: up\n\nSlave Interface: eth2\nMII Status: up")
elif cmd.startswith("ping -c"):
    print("10 packets transmitted, 10 received, 0% packet loss")
elif cmd.startswith("mktemp -d /tmp/"):
    print("/tmp/era-mhfo.ABC123")
elif "nohup" in cmd and "ping " in cmd:
    state["legacy_stream"] = " -w 900 " in cmd
    state["stream_t0"] = time.time() - 40 if state["legacy_stream"] else time.time()
elif "kill -INT" in cmd:
    state["stream_t1"] = time.time()
elif "date +%s.%N" in cmd:
    print("%.6f" % time.time())
elif cmd.startswith("cat /tmp/era-mhfo") and "stream.txt" in cmd:
    end = time.time() + 40 if state["legacy_stream"] else state["stream_t1"]
    t, seq = state["stream_t0"], 0
    while t + 0.02 < end:
        seq += 1; t += 0.02
        print("[%.6f] 64 bytes from 172.16.178.205: icmp_seq=%d ttl=64 time=0.5 ms" % (t, seq))
    print("%d packets transmitted, %d received" % (seq, seq))
json.dump(state, open(st, "w"))
'''


def _render(bounds, air=False):
    task = next(t for t in yaml.safe_load(PLAYBOOK.read_text())[0]["tasks"] if t.get("name") == TASK)
    assert task.get("no_log") is True and "password" not in task["shell"]
    assert task["args"]["stdin"] == "{{ switch_password }}\n{{ server_ansible_password }}"
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.filters["to_json"] = json.dumps
    env.filters["bool"] = bool
    mh = {"switches": ["core-01", "core-02"], "bond": "bond1s0", "member": "swp1s0", "local_id": 10,
          "server": "su-01-node-01", "es_expected": {"core-01": 1, "core-02": 1}, "bounds": bounds}
    hostvars = {"core-01": {"ansible_host": "10.0.0.1"}, "core-02": {"ansible_host": "10.0.0.2"}}
    return env.from_string(task["shell"]).render(mh=mh, mh_air_paired=air, hostvars=hostvars, mh_server_ip="10.1.0.1",
                                                 mh_target="172.16.178.205")


def _run(tmp_path, move="1", air=False, **extra):
    bounds = {"df_reelection_s": 2, "recovery_s": 2, "outage_gap_s": 3.0, "tail_s": 2, "ping_count": 10,
              "member_failover_s": 2}
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "sshpass").write_text(STUB.replace("{py}", sys.executable))
    # Let a late DF election occur just after the polling deadline on both phases.
    (bin_dir / "sleep").write_text(
        "#!/bin/sh\nif [ \"$1\" = 2 ] && [ \"$MH_LATE_DF\" = 1 ]; then exec /bin/sleep 4; fi\n"
    )
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "MH_STATE": str(tmp_path / "state.json"),
           "MH_LOG": str(tmp_path / "argv.log"), "MH_DF_IP": "10.0.0.2", "MH_PEER_IP": "10.0.0.1",
           "MH_SWPW": SWPW, "MH_MOVE": move, **extra}
    script = tmp_path / "task.sh"
    script.write_text(_render(bounds, air).replace("/tmp/evpn_mh_failover_eval.py", str(EVAL)))
    p = subprocess.run(["bash", str(script)], input=f"{SWPW}\n{SRVPW}\n", capture_output=True, text=True,
                       env=env, timeout=120)
    rec_path = tmp_path / "record.json"
    rec_path.write_text(p.stdout)
    verdict = subprocess.run([sys.executable, str(EVAL), "evaluate", str(rec_path)], capture_output=True, text=True)
    state = json.loads((tmp_path / "state.json").read_text())
    return verdict, state, (tmp_path / "argv.log").read_text()


def test_failover_passes_when_peer_takes_over_and_df_returns(tmp_path):
    verdict, state, argv = _run(tmp_path)
    assert verdict.returncode == 0, verdict.stdout
    assert "CHECK|df_reelection|PASS|core-01=DF core-02=ABSENT" in verdict.stdout
    assert "CHECK|df_restored|PASS|core-02=DF core-01=NDF" in verdict.stdout
    assert state["link"] == "UP"
    assert SWPW not in argv and SRVPW not in argv


def test_failover_fails_and_still_restores_link_when_df_does_not_move(tmp_path):
    verdict, state, _ = _run(tmp_path, move="0")
    assert verdict.returncode == 1
    assert "CHECK|df_reelection|FAIL" in verdict.stdout
    assert state["link"] == "UP"


def test_failover_aborts_before_any_link_change_when_baseline_has_no_df(tmp_path):
    verdict, state, argv = _run(tmp_path, MH_BASE_NODF="1")
    assert verdict.returncode == 1
    assert "CHECK|precheck|FAIL" in verdict.stdout
    assert "ip link set swp1s0 down" not in argv and "nohup ping" not in argv
    assert state["link"] == "UP"


def test_failover_fails_when_original_df_cannot_be_queried(tmp_path):
    verdict, state, _ = _run(tmp_path, MH_DFQ_FAIL="1")
    assert verdict.returncode == 1
    assert "CHECK|df_reelection|FAIL" in verdict.stdout and "UNREADABLE" in verdict.stdout
    assert state["link"] == "UP"


# --- LACP bypass segments: DF checks N/A, active-backup failover verified ------

def test_bypass_failover_downs_the_active_members_link_and_passes(tmp_path):
    verdict, state, argv = _run(tmp_path, MH_BYPASS="1")
    assert verdict.returncode == 0, verdict.stdout
    assert "CHECK|df_reelection|N/A|NOT APPLICABLE (LACP bypass)" in verdict.stdout
    assert "CHECK|member_failover|PASS|bond0 active eth1 -> eth2" in verdict.stdout
    assert "CHECK|bond_recovery|PASS" in verdict.stdout and "expect active eth1, got eth1" in verdict.stdout
    assert "cumulus@10.0.0.2 sudo -S -p '' ip link set swp1s0 down" in argv
    assert "cumulus@10.0.0.1 sudo -S -p '' ip link set swp1s0 down" not in argv
    assert state["link"] == "UP" and SWPW not in argv and SRVPW not in argv


def test_bypass_without_failback_policy_passes_on_the_other_member(tmp_path):
    verdict, _, _ = _run(tmp_path, MH_BYPASS="1", MH_FAILBACK="0")
    assert verdict.returncode == 0, verdict.stdout
    assert "expect active eth2, got eth2" in verdict.stdout


def test_bypass_fails_when_the_active_slave_does_not_change(tmp_path):
    verdict, state, _ = _run(tmp_path, MH_BYPASS="1", MH_MOVE="0")
    assert verdict.returncode == 1 and "CHECK|member_failover|FAIL" in verdict.stdout
    assert state["link"] == "UP"


def test_bypass_on_one_peer_only_aborts_before_any_link_change(tmp_path):
    verdict, state, argv = _run(tmp_path, MH_BYPASS="1", MH_BYPASS_ONE="1")
    assert verdict.returncode == 1 and "CHECK|precheck|FAIL" in verdict.stdout
    assert "one peer only" in verdict.stdout
    assert "ip link set swp1s0 down" not in argv and state["link"] == "UP"


def test_bypass_aborts_when_the_active_member_is_not_on_a_downable_link(tmp_path):
    # LLDP puts the active slave on core-01 (10.0.0.1); the stub refuses a link change there,
    # so the shell must target core-01 and the check must still restore the link.
    verdict, state, argv = _run(tmp_path, MH_BYPASS="1", MH_ACTIVE_ON="core-01")
    assert "cumulus@10.0.0.1 sudo -S -p '' ip link set swp1s0 down" in argv
    assert verdict.returncode == 1 and state["link"] == "UP"

def test_air_bypass_injects_and_restores_both_ends(tmp_path):
    verdict, state, argv = _run(tmp_path, air=True, MH_BYPASS="1", MH_VIRTUAL_LINK="1")
    assert verdict.returncode == 0, verdict.stdout
    record = json.loads((tmp_path / "record.json").read_text())
    assert record["segment"]["fault"] == "paired administrative down"
    assert record["diagnostic"]["host_member"] == "eth1"
    assert record["diagnostic"]["admin_states"] == {
        "baseline": {"host": "UP", "switch": "UP"},
        "down": {"host": "DOWN", "switch": "DOWN"},
        "restored": {"host": "UP", "switch": "UP"},
        "guard": {"host": "UP", "switch": "UP"},
    }
    assert state["host_link"] == state["link"] == "UP"
    assert record["down"]["transition_observed"] and record["restored"]["transition_observed"]
    assert record["events"]["stream_start"] <= record["events"]["down_at"]
    assert record["events"]["stream_end"] >= record["events"]["up_at"]
    assert "sudo -n ip link set dev eth1 down" in argv
    assert "sudo -n ip link set dev eth2 down" not in argv
    assert "timeout" in argv and " -w 900 " not in argv


@pytest.mark.parametrize("failed", ["host", "switch"])
def test_air_partial_fault_restores_both_ends_and_fails(tmp_path, failed):
    verdict, state, _ = _run(tmp_path, air=True, MH_BYPASS="1", MH_VIRTUAL_LINK="1", MH_FAIL_ENDPOINT=failed)
    assert verdict.returncode != 0
    row = json.loads((tmp_path / "record.json").read_text())
    assert row["restore_rc"] == 0
    assert row["diagnostic"]["down_rc"] != 0
    assert row["diagnostic"]["admin_states"]["guard"] == {"host": "UP", "switch": "UP"}
    assert state["link"] == state["host_link"] == "UP"


@pytest.mark.parametrize("air,bypass", [(True, False), (False, True)])
def test_unpaired_paths_never_drive_host_member(tmp_path, air, bypass):
    verdict, _, argv = _run(tmp_path, air=air, MH_BYPASS=str(int(bypass)))
    assert verdict.returncode == 0, verdict.stdout
    assert "sudo -n ip link set dev eth" not in argv
    assert "diagnostic" not in json.loads((tmp_path / "record.json").read_text())


def test_unobserved_transition_is_recorded_without_synthetic_elapsed_time(tmp_path):
    verdict, _, _ = _run(tmp_path, move="0", MH_BYPASS="1")
    row = json.loads((tmp_path / "record.json").read_text())
    assert verdict.returncode != 0
    assert row["down"]["transition_observed"] is False and row["down"]["elapsed_s"] is None

def test_bypass_waits_for_policy_failback_after_both_links_recover(tmp_path):
    verdict, state, _ = _run(tmp_path, air=True, MH_BYPASS="1", MH_VIRTUAL_LINK="1", MH_DELAY_FAILBACK="1")
    assert verdict.returncode == 0, verdict.stdout
    record = json.loads((tmp_path / "record.json").read_text())
    assert record["restored"]["transition_observed"] and state["restored_reads"] > 3

@pytest.mark.parametrize("air", [False, True])
def test_bypass_rechecks_lldp_before_disruption(tmp_path, air):
    verdict, state, argv = _run(tmp_path, air=air, MH_BYPASS="1", MH_SWAP_LLDP="1")
    assert verdict.returncode != 0 and "LLDP mapping changed before disruption" in verdict.stdout
    assert "ip link set swp1s0 down" not in argv and state["link"] == "UP"


def test_df_refreshes_both_peers_after_each_polling_deadline(tmp_path):
    verdict, _, _ = _run(tmp_path, MH_LATE_DF="1")
    assert verdict.returncode == 0, verdict.stdout
    record = json.loads((tmp_path / "record.json").read_text())
    for phase in ("down", "restored"):
        assert record[phase]["transition_observed"] is False
        assert record[phase]["elapsed_s"] is None


def test_final_guard_can_restore_host_after_prior_guard_failures(tmp_path):
    verdict, state, _ = _run(tmp_path, air=True, MH_BYPASS="1", MH_VIRTUAL_LINK="1", MH_RESTORE_FAILURES="3")
    assert verdict.returncode != 0  # The first requested restoration failed.
    assert state["host_link"] == state["link"] == "UP"
    record = json.loads((tmp_path / "record.json").read_text())
    assert record["restore_rc"] == 0
    assert record["diagnostic"]["admin_states"]["guard"] == {"switch": "UP", "host": "UP"}
