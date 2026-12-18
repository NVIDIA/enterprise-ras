# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Offline tests for scripts/evpn_mh_failover_eval.py (ERA-221 phase 3).

The ESI JSON shape is `nv show evpn multihoming esi -o json` as captured on Air
by the ERA-221 Air evidence (5.18.3 capture).
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "evpn_mh_failover_eval.py"
_spec = importlib.util.spec_from_file_location("evpn_mh_failover_eval", _SCRIPT)
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

ESI = "03:44:38:39:ff:00:aa:00:00:0a"

CFG_CORE = """nv set evpn multihoming state enabled
nv set interface bond2s0 bond member swp2s0
nv set interface bond2s0 evpn multihoming segment local-id 20
nv set interface bond2s0 description su-02-node-01
nv set interface bond1s0 bond member swp1s0
nv set interface bond1s0 evpn multihoming segment local-id 10
nv set interface bond1s0 description su-01-node-01
"""


def esi(df: bool | None, iface: str = "bond1s0") -> str:
    """ESI table for one switch: df=True DF, False non-DF, None segment absent."""
    if df is None:
        return "{}"
    flags = {"bridge-port": "on", "local": "on", "ready-for-bgp": "on"}
    if not df:
        flags["non-designated-forward"] = "on"
    return json.dumps({ESI: {"df-preference": 32767, "flags": flags, "local-interface": iface}})


def es(bypass: bool | None, iface: str = "bond1s0", esi_: str = ESI) -> str:
    """Zebra `show evpn es detail json`: bypass=None means the segment is absent."""
    if bypass is None:
        return "[]"
    flags = ["local", "df"] + (["bypass"] if bypass else []) + ["readyForBgp", "bridgePort", "operUp"]
    return json.dumps([{"esi": esi_, "accessPort": iface, "flags": flags, "dfPreference": 32767}])


def bond(active: str, down: str = "") -> str:
    out = ("Bonding Mode: fault-tolerance (active-backup)\nPrimary Slave: eth1 (primary_reselect always)\n"
           f"Currently Active Slave: {active}\nMII Status: up\n")
    for s in ("eth1", "eth2"):
        out += f"\nSlave Interface: {s}\nMII Status: {'down' if s == down else 'up'}\n"
    return out


def ping(n_ok: int, n: int = 10) -> str:
    return f"--- x ping statistics ---\n{n} packets transmitted, {n_ok} received, {100 * (n - n_ok) // n}% packet loss\n"


def stream(t0: float, missing: range = range(0), count: int = 600, interval: float = 0.2) -> str:
    lines = []
    for seq in range(1, count + 1):
        if seq not in missing:
            lines.append(f"[{t0 + seq * interval:.6f}] 64 bytes from 172.16.178.205: icmp_seq={seq} ttl=64 time=0.5 ms")
    got = count - len([s for s in missing if 1 <= s <= count])
    lines.append(f"--- 172.16.178.205 ping statistics ---\n{count} packets transmitted, {got} received")
    return "\n".join(lines) + "\n"


def good_record() -> dict:
    t0 = 1_800_000_000.0
    return {
        "segment": {"df": "core-02", "peer": "core-01", "bond": "bond1s0", "member": "swp1s0",
                    "local_id": 10, "server": "su-01-node-01", "target": "172.16.178.205"},
        "bounds": dict(ev.DEFAULT_BOUNDS),
        "baseline": {"core-02": esi(True), "core-01": esi(False), "bond": bond("eth1"), "ping": ping(10),
                     "es": {"core-02": es(False), "core-01": es(False)}},
        "down": {"elapsed_s": 6.0, "core-02": esi(None), "core-01": esi(True),
                 "bond": bond("eth1", down="eth2"), "ping": ping(10), "link": "DOWN"},
        "restored": {"elapsed_s": 14.0, "core-02": esi(True), "core-01": esi(False),
                     "bond": bond("eth1"), "ping": ping(10), "link": "UP", "es_count_ok": True},
        "events": {"down_at": t0 + 30.0, "up_at": t0 + 70.0},
        "stream": stream(t0, missing=range(151, 156)),
        "restore_rc": 0,
    }


def fails(rec: dict) -> list[str]:
    return [c for c in ev.evaluate(rec) if c.startswith("CHECK|") and "|FAIL|" in c]


# --- segment selection from generated configs --------------------------------

def test_pick_segment_takes_lowest_local_id():
    seg = ev.pick_segment(CFG_CORE)
    assert seg == {"bond": "bond1s0", "member": "swp1s0", "local_id": 10, "server": "su-01-node-01"}


def test_pick_segment_none_without_multihoming():
    assert ev.pick_segment("nv set interface swp1 link state up\n") is None


def test_pick_segment_skips_multi_member_bonds_needing_a_single_port():
    cfg = CFG_CORE.replace("nv set interface bond1s0 bond member swp1s0\n",
                           "nv set interface bond1s0 bond member swp1s0\nnv set interface bond1s0 bond member swp1s1\n")
    assert ev.pick_segment(cfg)["bond"] == "bond2s0"


# --- DF classification --------------------------------------------------------

@pytest.mark.parametrize("table,expect", [(esi(True), "DF"), (esi(False), "NDF"), (esi(None), "ABSENT"),
                                          ("not json", "UNREADABLE")])
def test_df_state(table, expect):
    assert ev.df_state(table, "bond1s0") == expect


def test_df_state_ignores_other_bonds():
    assert ev.df_state(esi(True, iface="bond2s0"), "bond1s0") == "ABSENT"


def test_which_df_requires_exactly_one():
    assert ev.which_df({"core-01": esi(False), "core-02": esi(True)}, "bond1s0") == "core-02"
    assert ev.which_df({"core-01": esi(True), "core-02": esi(True)}, "bond1s0") is None
    assert ev.which_df({"core-01": esi(False), "core-02": esi(False)}, "bond1s0") is None


# --- parsers ------------------------------------------------------------------

def test_bond_parse():
    b = ev.parse_bond(bond("eth2", down="eth1"))
    assert b == {"active": "eth2", "mii": "up", "slaves": {"eth1": "down", "eth2": "up"}}


def test_ping_received():
    assert ev.ping_received(ping(10)) == (10, 10)
    assert ev.ping_received("garbage") == (0, 0)


def test_only_successful_target_replies_count():
    packets = ("[1.0] 64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=0.1 ms\n"
               "[2.0] From 10.0.0.2 icmp_seq=2 Destination Host Unreachable\n"
               "[3.0] 64 bytes from 10.0.0.3: icmp_seq=3 ttl=64 time=0.1 ms\n")
    assert ev.parse_stream(packets, "10.0.0.1") == [(1.0, 1)]


# --- end-to-end verdict ------------------------------------------------------

def test_good_record_passes_every_check():
    out = ev.evaluate(good_record())
    assert fails(good_record()) == []
    assert any(c.startswith("RESULT|PASS") for c in out)


def test_fail_when_df_does_not_move_to_the_peer():
    rec = good_record()
    rec["down"]["core-01"] = esi(False)
    assert any("|df_reelection|" in c for c in fails(rec))


def test_slow_observed_df_reelection_is_only_a_metric():
    rec = good_record()
    rec["down"]["elapsed_s"] = 36.0
    assert not fails(rec)
    assert "METRIC|df_reelection_s|36.000" in ev.evaluate(rec)


def test_fail_when_original_df_is_not_restored():
    rec = good_record()
    rec["restored"]["core-02"] = esi(False)
    rec["restored"]["core-01"] = esi(True)
    assert any("|df_restored|" in c for c in fails(rec))


def test_slow_observed_df_recovery_is_only_a_metric():
    rec = good_record()
    rec["restored"]["elapsed_s"] = 175.0
    rec["stream"] = stream(1_800_000_000.0, count=1600)
    assert not fails(rec)
    assert "METRIC|df_recovery_s|175.000" in ev.evaluate(rec)


def test_fail_when_server_loses_traffic_during_failover():
    rec = good_record()
    rec["down"]["ping"] = ping(7)
    assert any("|ping_during|" in c for c in fails(rec))


def test_long_measured_echo_gap_is_only_a_metric():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0, missing=range(151, 181))
    assert not fails(rec)
    assert "METRIC|failover_max_reply_gap_s|6.200" in ev.evaluate(rec)


def test_terminal_loss_is_reported_and_observed_post_restore_forwarding_still_counts():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0, missing=range(560, 601))
    assert not fails(rec)
    assert "METRIC|stream_packets_lost|41" in ev.evaluate(rec)


def test_fail_when_bond_does_not_return_to_baseline_active_slave():
    rec = good_record()
    rec["restored"]["bond"] = bond("eth2")
    assert any("|bond_restored|" in c for c in fails(rec))


def test_fail_when_link_left_down_or_es_count_short():
    rec = good_record()
    rec["restored"]["link"] = "DOWN"
    rec["restored"]["es_count_ok"] = False
    names = " ".join(fails(rec))
    assert "|link_restored|" in names and "|es_restored|" in names


def test_fail_when_baseline_has_no_single_df():
    rec = good_record()
    rec["baseline"]["core-01"] = esi(True)
    assert any("|baseline_df|" in c for c in fails(rec))


def test_missing_phase_is_a_fail_not_a_crash():
    rec = good_record()
    del rec["restored"]
    assert fails(rec)


def test_plan_pairs_es_peers_on_the_same_segment(tmp_path):
    for name in ("core-01", "core-02"):
        (tmp_path / f"{name}-config.sh").write_text(CFG_CORE)
    (tmp_path / "oob-switch-01-config.sh").write_text("nv set interface swp1 link state up\n")
    p = ev.plan(tmp_path)
    assert p["switches"] == ["core-01", "core-02"] and p["bond"] == "bond1s0" and p["member"] == "swp1s0"
    assert p["es_expected"] == {"core-01": 2, "core-02": 2}


def test_plan_none_without_a_shared_segment(tmp_path):
    (tmp_path / "core-01-config.sh").write_text(CFG_CORE)
    (tmp_path / "core-02-config.sh").write_text(CFG_CORE.replace("su-01-node-01", "su-09-node-09"))
    assert ev.plan(tmp_path)["bond"] == "bond2s0"
    (tmp_path / "core-02-config.sh").write_text("nv set interface swp1 link state up\n")
    assert ev.plan(tmp_path) is None


def test_es_count_counts_local_segments():
    assert ev.es_count(esi(True)) == 1 and ev.es_count(esi(None)) == 0 and ev.es_count("x") == -1


def test_cli_exit_codes(tmp_path):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(good_record()))
    bad_rec = good_record()
    bad_rec["down"]["core-01"] = esi(False)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(bad_rec))
    run = lambda p: subprocess.run([sys.executable, str(_SCRIPT), "evaluate", str(p)], capture_output=True, text=True)
    assert run(good).returncode == 0
    assert run(bad).returncode == 1


def test_cli_df_subcommand(tmp_path):
    a, b = tmp_path / "core-01.json", tmp_path / "core-02.json"
    a.write_text(esi(False))
    b.write_text(esi(True))
    p = subprocess.run([sys.executable, str(_SCRIPT), "df", "bond1s0", f"core-01={a}", f"core-02={b}"],
                       capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.strip() == "core-02"


# --- review hardening: missing evidence must fail, never pass ----------------

def test_fail_when_original_df_cannot_be_queried_during_failover():
    rec = good_record()
    rec["down"]["core-02"] = ""
    hit = [c for c in fails(rec) if "|df_reelection|" in c]
    assert hit and "UNREADABLE" in hit[0]


@pytest.mark.parametrize("text", ["", "not json", "[]"])
def test_unreadable_esi_is_not_absent(text):
    assert ev.df_state(text, "bond1s0") == "UNREADABLE"


def test_fail_when_capture_stopped_before_recovery():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0, count=325)
    assert any("|stream_coverage|" in c for c in fails(rec))


def test_fail_when_stream_starts_after_the_down_event():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0 + 40, count=500)
    assert any("|stream_coverage|" in c for c in fails(rec))


def test_fail_when_stream_is_empty():
    rec = good_record()
    rec["stream"] = ""
    assert any("|stream_coverage|" in c for c in fails(rec))


def test_fail_when_restored_bond_lost_its_backup_member():
    rec = good_record()
    rec["restored"]["bond"] = ("Currently Active Slave: eth1\nMII Status: up\n\n"
                               "Slave Interface: eth1\nMII Status: up\n")
    assert any("|bond_restored|" in c for c in fails(rec))


def _pre(tables, b, p, es_tables=None, lldp=""):
    es_tables = {"core-01": es(False), "core-02": es(False)} if es_tables is None else es_tables
    return ev.precheck(tables, es_tables, "bond1s0", "swp1s0", b, p, lldp, 10)


def test_precheck_accepts_a_healthy_baseline():
    rec = good_record()
    tables = {"core-02": rec["baseline"]["core-02"], "core-01": rec["baseline"]["core-01"]}
    assert _pre(tables, bond("eth1"), ping(10)) == {"mode": "df", "target": None, "problems": []}


@pytest.mark.parametrize("change, word", [
    (lambda t, b, p: ({**t, "core-01": esi(True)}, b, p), "DF"),
    (lambda t, b, p: ({**t, "core-02": ""}, b, p), "DF"),
    (lambda t, b, p: (t, b.replace("MII Status: up", "MII Status: down", 1), p), "bond0"),
    (lambda t, b, p: (t, b, ping(7)), "ping"),
])
def test_precheck_rejects_an_unhealthy_baseline(change, word):
    rec = good_record()
    tables = {"core-02": rec["baseline"]["core-02"], "core-01": rec["baseline"]["core-01"]}
    t, b, p = change(tables, bond("eth1"), ping(10))
    problems = _pre(t, b, p)["problems"]
    assert problems and any(word in x for x in problems)


def test_aborted_record_fails_and_says_no_link_was_changed():
    rec = good_record()
    aborted = {"segment": rec["segment"], "bounds": rec["bounds"], "baseline": rec["baseline"],
               "aborted": "no unique DF for bond1s0"}
    out = ev.evaluate(aborted)
    assert any(c.startswith("CHECK|precheck|FAIL|") for c in out)
    assert out[-1].startswith("RESULT|FAIL|") and "no link changed" in out[-1]


# --- LACP bypass segments (ERA-221 phase 3, job 583420984) --------------------
# Both peers keep the ES in LACP bypass (active-backup server bond), so there is
# no DF election; the check validates the server bond's failover instead.

_FIX = Path(__file__).resolve().parent / "fixtures" / "evpn_mh_bypass_job583420984.txt"


def _fixture() -> dict:
    text = "\n".join(l for l in _FIX.read_text().splitlines() if not l.startswith("#"))
    parts = text.split("=== ")[1:]
    return {p.split(" ===\n", 1)[0]: p.split(" ===\n", 1)[1].rstrip("\n") for p in parts}


FX = _fixture()
NV = {c: FX[f"{c} nv show evpn multihoming esi -o json"] for c in ("core-01", "core-02")}
ZES = {c: FX[f"{c} vtysh show evpn es detail json"] for c in ("core-01", "core-02")}
BOND0 = FX["su-01-node-01 cat /proc/net/bonding/bond0"]
LLDP = FX["su-01-node-01 lldpctl"]


def bond_after(active: str, down: str = "", primary: str | None = "eth1", reselect: str = "always") -> str:
    """BOND0's shape (eth2 listed first, as on Air) with a chosen state and policy."""
    pl = f"Primary Slave: {primary} (primary_reselect {reselect})" if primary else "Primary Slave: None"
    out = f"Bonding Mode: fault-tolerance (active-backup)\n{pl}\nCurrently Active Slave: {active}\nMII Status: up\n"
    for s in ("eth2", "eth1"):
        out += f"\nSlave Interface: {s}\nMII Status: {'down' if s == down else 'up'}\nSpeed: Unknown\nDuplex: Unknown\n"
    return out


def bypass_record(primary: str | None = "eth1", reselect: str = "always") -> dict:
    t0 = 1_800_000_000.0
    base_bond = BOND0 if primary == "eth1" and reselect == "always" else bond_after("eth1", primary=primary,
                                                                                      reselect=reselect)
    after = "eth1" if primary == "eth1" and reselect == "always" else "eth2"
    return {
        "segment": {"mode": "bypass", "df": "", "down_on": "core-01", "peer": "core-02", "bond": "bond1s0",
                    "member": "swp1s0", "local_id": 10, "server": "su-01-node-01", "target": "172.16.178.202"},
        "bounds": dict(ev.DEFAULT_BOUNDS),
        "baseline": {"core-01": NV["core-01"], "core-02": NV["core-02"], "bond": base_bond, "ping": ping(10),
                     "es": dict(ZES), "lldp": LLDP},
        "down": {"elapsed_s": 1.2, "core-01": esi(None), "core-02": NV["core-02"],
                 "bond": bond_after("eth2", down="eth1", primary=primary, reselect=reselect), "ping": ping(10),
                 "link": "DOWN"},
        "restored": {"elapsed_s": 3.0, "core-01": NV["core-01"], "core-02": NV["core-02"],
                     "bond": bond_after(after, primary=primary, reselect=reselect), "ping": ping(10), "link": "UP",
                     "es_count_ok": True},
        "events": {"down_at": t0 + 30.0, "up_at": t0 + 70.0},
        "stream": stream(t0, missing=range(151, 156)).replace("178.205", "178.202"),
        "restore_rc": 0,
    }


def test_fixture_is_job_583420984_dual_df_in_bypass():
    assert ev.df_state(NV["core-01"], "bond1s0") == "DF" and ev.df_state(NV["core-02"], "bond1s0") == "DF"
    assert ev.es_detail(ZES["core-01"], "bond1s0") == {"esi": ESI, "bypass": True}


def test_bypass_on_both_peers_same_esi_is_bypass_mode():
    assert ev.segment_mode(ZES, NV, "bond1s0") == ("bypass", [])


def test_no_bypass_on_either_peer_keeps_df_mode():
    assert ev.segment_mode({"core-01": es(False), "core-02": es(False)}, NV, "bond1s0") == ("df", [])


@pytest.mark.parametrize("tables, word", [
    ({"core-01": ZES["core-01"], "core-02": es(False)}, "one peer only"),
    ({"core-01": ZES["core-01"], "core-02": es(True, esi_="03:44:38:39:ff:00:aa:00:00:0b")}, "ESI mismatch"),
    ({"core-01": ZES["core-01"], "core-02": ""}, "missing"),
    ({"core-01": ZES["core-01"], "core-02": "[]"}, "missing"),
    ({"core-01": ZES["core-01"], "core-02": es(True, iface="bond1s1")}, "missing"),
    ({"core-01": ZES["core-01"]}, "two peers"),
])
def test_inconsistent_peer_es_state_is_never_a_mode(tables, word):
    mode, problems = ev.segment_mode(tables, NV, "bond1s0")
    assert mode is None and any(word in p for p in problems)


def test_nvue_and_zebra_esi_must_agree():
    nv = {**NV, "core-02": json.dumps({"03:44:38:39:ff:00:aa:00:00:0b": {"flags": {"local": "on"},
                                                                         "local-interface": "bond1s0"}})}
    mode, problems = ev.segment_mode(ZES, nv, "bond1s0")
    assert mode is None and any("ESI mismatch on core-02" in p for p in problems)


def test_lldp_maps_server_slaves_to_core_ports():
    nb = ev.lldp_neighbours(LLDP)
    assert nb["eth1"] == ("core-01", "swp1s0") and nb["eth2"] == ("core-02", "swp1s0")


def test_bypass_target_is_the_switch_carrying_the_active_slave():
    assert ev.bypass_target(LLDP, BOND0, ["core-01", "core-02"], "swp1s0") == ("core-01", [])
    assert ev.bypass_target(LLDP, BOND0.replace("Active Slave: eth1", "Active Slave: eth2"),
                            ["core-01", "core-02"], "swp1s0") == ("core-02", [])


@pytest.mark.parametrize("lldp", ["", LLDP.replace("SysName:      core-01", "SysName:      core-09"),
                                  LLDP.replace("ifname swp1s0", "ifname swp2s0", 1),
                                  LLDP.replace("SysName:      core-02", "SysName:      core-01", 1)])
def test_bypass_target_fails_closed_when_the_active_link_is_not_mapped(lldp):
    target, problems = ev.bypass_target(lldp, BOND0, ["core-01", "core-02"], "swp1s0")
    assert target is None and any("not the active member" in p for p in problems)


def test_precheck_job_583420984_baseline_is_bypass_on_core_01():
    assert _pre(NV, BOND0, ping(10), ZES, LLDP) == {"mode": "bypass", "target": "core-01", "problems": []}


@pytest.mark.parametrize("change, word", [
    (dict(es_tables={"core-01": ZES["core-01"], "core-02": es(False)}), "one peer only"),
    (dict(es_tables={"core-01": ZES["core-01"], "core-02": ""}), "missing"),
    (dict(lldp=""), "not the active member"),
    (dict(p=ping(7)), "ping"),
    (dict(b=BOND0.replace("active-backup", "IEEE 802.3ad")), "not active-backup"),
])
def test_precheck_rejects_an_unfit_bypass_baseline(change, word):
    kw = {**dict(b=BOND0, p=ping(10), es_tables=ZES, lldp=LLDP), **change}
    r = _pre(NV, kw["b"], kw["p"], kw["es_tables"], kw["lldp"])
    assert r["problems"] and any(word in x for x in r["problems"])


def test_bypass_record_passes_and_reports_df_checks_not_applicable():
    out = ev.evaluate(bypass_record())
    assert not fails(bypass_record()), out
    for name in ("baseline_df", "df_reelection", "df_restored"):
        assert f"CHECK|{name}|N/A|NOT APPLICABLE (LACP bypass)" in out
        assert not any(c.startswith(f"CHECK|{name}|PASS") for c in out)
    assert any(c.startswith("CHECK|member_failover|PASS|bond0 active eth1 -> eth2") for c in out)
    assert out[-1].startswith("RESULT|PASS|") and "NOT APPLICABLE (LACP bypass)" in out[-1]


def test_bypass_no_failback_with_no_primary_policy_passes():
    rec = bypass_record(primary=None)
    assert ev.expected_after_recovery(ev.bond_policy(rec["baseline"]["bond"]), "eth2") == "eth2"
    assert not fails(rec), ev.evaluate(rec)


@pytest.mark.parametrize("reselect, want", [("always", "eth1"), ("failure", "eth2"), ("better", "eth2")])
def test_failback_follows_primary_reselect(reselect, want):
    pol = ev.bond_policy(bond_after("eth1", reselect=reselect))
    assert pol["primary"] == "eth1" and pol["reselect"] == reselect and pol["fail_over_mac"] == "none"
    assert ev.expected_after_recovery(pol, "eth2") == want


def test_fail_over_mac_is_read_but_does_not_choose_the_slave():
    text = BOND0.replace("(active-backup)", "(active-backup) (fail_over_mac active)")
    pol = ev.bond_policy(text)
    assert pol["fail_over_mac"] == "active" and ev.expected_after_recovery(pol, "eth2") == "eth1"


def test_bypass_fails_on_ping_loss_during_failover():
    rec = bypass_record()
    rec["down"]["ping"] = ping(6)
    assert any("|ping_during|" in c for c in fails(rec))


def test_bypass_fails_on_broken_forwarding_in_the_stream():
    rec = bypass_record()
    # All probes through the fault-state interval are unanswered.
    rec["stream"] = stream(1_800_000_000.0, missing=range(150, 352)).replace("178.205", "178.202")
    assert any("|stream_forwarding|" in c for c in fails(rec))


def test_bypass_fails_when_the_active_slave_does_not_change():
    rec = bypass_record()
    rec["down"]["bond"] = bond_after("eth1", down="eth2")
    assert any("|member_failover|" in c for c in fails(rec))


def test_bypass_fails_when_the_standby_link_was_dropped_instead():
    rec = bypass_record()
    rec["segment"]["down_on"], rec["segment"]["peer"] = "core-02", "core-01"
    assert any("|target_active|" in c for c in fails(rec))


@pytest.mark.parametrize("es_tables", [{"core-01": ZES["core-01"], "core-02": es(False)},
                                       {"core-01": ZES["core-01"], "core-02": es(True, esi_="00:11")},
                                       {"core-01": ZES["core-01"], "core-02": ""}])
def test_bypass_fails_on_inconsistent_peer_state(es_tables):
    rec = bypass_record()
    rec["baseline"]["es"] = es_tables
    assert any("|es_bypass|" in c for c in fails(rec))


@pytest.mark.parametrize("restored", [bond_after("eth1", down="eth2"), bond_after("eth2"),
                                      bond_after("eth1").replace("MII Status: up", "MII Status: down", 1)])
def test_bypass_fails_recovery_without_the_expected_bond_state(restored):
    rec = bypass_record()
    rec["restored"]["bond"] = restored
    assert any("|bond_recovery|" in c for c in fails(rec))


def test_bypass_fails_when_failback_is_missing_under_primary_reselect_always():
    rec = bypass_record()
    rec["restored"]["bond"] = bond_after("eth2")
    assert any("|bond_recovery|" in c and "expect active eth1" in c for c in fails(rec))


def test_cli_precheck_prints_the_mode(tmp_path):
    f = {}
    for name, text in {"nv1": NV["core-01"], "nv2": NV["core-02"], "es1": ZES["core-01"], "es2": ZES["core-02"],
                       "bond": BOND0, "ping": ping(10), "lldp": LLDP}.items():
        f[name] = tmp_path / name
        f[name].write_text(text)
    args = [sys.executable, str(_SCRIPT), "precheck", "bond1s0", "swp1s0", "10", str(f["bond"]), str(f["ping"]),
            str(f["lldp"]), f"core-01={f['nv1']},{f['es1']}", f"core-02={f['nv2']},{f['es2']}"]
    assert subprocess.run(args, capture_output=True, text=True).stdout.strip() == "OK bypass core-01"
    f["es2"].write_text("")
    out = subprocess.run(args, capture_output=True, text=True).stdout
    assert "ES state missing" in out and not out.startswith("OK")


def test_one_restoration_gap_counts_once():
    rec = good_record()
    rec["events"]["up_at"] = rec["events"]["down_at"] + 14.0
    rec["stream"] = stream(1_800_000_000.0, missing=range(226, 244))
    assert not fails(rec)
    out = ev.evaluate(rec)
    assert "METRIC|failover_max_reply_gap_s|0.200" in out
    assert "METRIC|recovery_max_reply_gap_s|3.800" in out


@pytest.mark.parametrize("phase, name", [("down", "member_failover_s"), ("restored", "bond_recovery_s")])
def test_slow_observed_bypass_transition_is_reported(phase, name):
    rec = bypass_record()
    rec[phase]["transition_observed"] = True
    rec[phase]["elapsed_s"] = 220.0
    assert not fails(rec)
    assert f"METRIC|{name}|220.000" in ev.evaluate(rec)


@pytest.mark.parametrize("elapsed", [None, 1e9])
def test_missing_measurement_is_reported_without_a_fictitious_time(elapsed):
    rec = good_record()
    rec["down"]["elapsed_s"] = elapsed
    assert not fails(rec)
    assert "METRIC|df_reelection_s|unmeasured" in ev.evaluate(rec)


@pytest.mark.parametrize("phase,check", [("down", "df_reelection"), ("restored", "df_restored")])
def test_late_df_snapshot_proves_transition_after_poll_expired(phase, check):
    rec = good_record()
    rec[phase]["transition_observed"] = False
    rec[phase]["elapsed_s"] = 1e9
    metric = "df_reelection_s" if phase == "down" else "df_recovery_s"
    assert not fails(rec)
    assert f"METRIC|{metric}|unmeasured" in ev.evaluate(rec)
    rec[phase]["core-01"] = esi(False if phase == "down" else True)
    assert any(f"|{check}|" in c for c in fails(rec))


def test_ping_footer_and_echo_lines_must_agree():
    rec = good_record()
    rec["stream"] = rec["stream"].replace("595 received", "596 received")
    assert any("|stream_accounting|" in c for c in fails(rec))


def test_no_manufactured_gap_when_capture_ends_before_up():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0, count=300)
    assert any("|stream_coverage|" in c for c in fails(rec))
    assert "METRIC|recovery_max_reply_gap_s|unmeasured" in ev.evaluate(rec)


def test_rejected_out_of_order_events():
    rec = good_record()
    rec["events"]["up_at"] = rec["events"]["down_at"] - 5
    assert any("|stream_coverage|" in c for c in fails(rec))


def paired_record():
    rec = bypass_record()
    rec["segment"]["fault"] = "paired administrative down"
    phases = {"baseline": "UP", "down": "DOWN", "restored": "UP", "guard": "UP"}
    rec["diagnostic"] = {
        "fault": "paired administrative down",
        "host_member": "eth1",
        "down_rc": 0,
        "up_rc": 0,
        "admin_states": {phase: {"host": state, "switch": state} for phase, state in phases.items()},
    }
    return rec


def test_paired_endpoint_evidence_is_required_and_checked():
    rec = paired_record()
    assert not fails(rec)
    rec["diagnostic"]["admin_states"]["guard"]["host"] = "DOWN"
    assert any("|paired_endpoints|" in c for c in fails(rec))
    del rec["diagnostic"]
    assert any("|paired_endpoints|" in c for c in fails(rec))


@pytest.mark.parametrize("key,value", [("host_member", "eth2"), ("down_rc", 1), ("up_rc", 1)])
def test_wrong_paired_endpoint_or_failed_action_fails(key, value):
    rec = paired_record()
    rec["diagnostic"][key] = value
    assert any("|paired_endpoints|" in c for c in fails(rec))


def test_new_stream_lifecycle_must_span_both_actions():
    rec = good_record()
    rec["events"].update(stream_start=rec["events"]["down_at"]+1, stream_end=rec["events"]["up_at"]+5)
    assert any("|stream_coverage|" in c for c in fails(rec))


def test_abort_after_disruption_does_not_claim_no_link_was_changed():
    out = ev.evaluate({"aborted": "paired down action incomplete", "restore_rc": 1})
    assert any("|cleanup|FAIL|" in line for line in out)
    assert not any("no link changed" in line for line in out)


@pytest.mark.parametrize("value", ["corrupt", []])
def test_malformed_required_phase_is_a_record_failure(value):
    rec = good_record()
    rec["events"] = value
    assert any("|record|FAIL|" in line for line in fails(rec))


def test_broken_capture_does_not_understate_failover_gap():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0, count=156)
    out = ev.evaluate(rec)
    assert "METRIC|failover_max_reply_gap_s|unmeasured" in out


def test_gap_spanning_both_changes_has_no_unique_phase():
    rec = good_record()
    rec["stream"] = stream(1_800_000_000.0, missing=range(150, 360))
    out = ev.evaluate(rec)
    assert any("|stream_forwarding|FAIL|" in line for line in out)
    assert "METRIC|spanning_both_events_max_reply_gap_s|42.200" in out


def test_malformed_endpoint_evidence_fails_without_crashing():
    rec = paired_record()
    rec["diagnostic"]["admin_states"] = ["UP", "DOWN"]
    assert any("|paired_endpoints|" in line for line in fails(rec))

@pytest.mark.parametrize("phase,metric,failed", [
    ("down", "member_failover_s", "member_failover"),
    ("restored", "bond_recovery_s", "bond_recovery"),
])
def test_late_bypass_snapshot_proves_transition_after_poll_expired(phase, metric, failed):
    rec = bypass_record()
    rec[phase].update(transition_observed=False, elapsed_s=12345)
    assert not fails(rec)
    assert f"METRIC|{metric}|unmeasured" in ev.evaluate(rec)
    rec[phase]["bond"] = bond_after("eth1", down="eth2") if phase == "down" else bond_after("eth2")
    assert any(f"|{failed}|" in c for c in fails(rec))


@pytest.mark.parametrize("missing", ["events", "down_at", "up_at", "echo_clock"])
def test_missing_clock_does_not_override_fully_proven_function(missing):
    rec = good_record()
    if missing == "events":
        del rec["events"]
    elif missing == "echo_clock":
        rec["stream"] = "\n".join(line.partition("] ")[2] if line.startswith("[") else line
                                  for line in rec["stream"].splitlines())
    else:
        del rec["events"][missing]
    out = ev.evaluate(rec)
    assert not fails(rec)
    assert "METRIC|failover_max_reply_gap_s|unmeasured" in out
    assert any("|stream_coverage|N/A|" in line for line in out)
    rec["restored"]["ping"] = ping(0)
    assert any("|ping_after|FAIL|" in c for c in fails(rec))


def test_single_missing_stream_stop_timestamp_has_no_latency_gate():
    rec = good_record()
    rec["events"]["stream_start"] = rec["events"]["down_at"] - 35.0
    assert not fails(rec)


def test_loss_of_all_echo_evidence_fails_even_if_clocks_are_missing():
    rec = good_record()
    rec["events"] = {}
    rec["stream"] = ping(0, 100)
    assert any("|stream_accounting|FAIL|" in c for c in fails(rec))


@pytest.mark.parametrize("bounds", [{"recovery_s": "corrupt", "df_reelection_s": None}, "legacy", None])
def test_unusable_old_timing_bounds_do_not_change_functional_outcome(bounds):
    rec = good_record()
    rec["bounds"] = bounds
    assert not fails(rec)


def test_malformed_required_spot_probe_count_is_a_record_failure():
    rec = good_record()
    rec["bounds"]["ping_count"] = "invalid"
    assert any("|record|FAIL|" in c for c in fails(rec))


@pytest.mark.parametrize("baseline,current,verdict", [
    (BOND0, bond_after("eth2"), "WAIT"),
    (BOND0, bond_after("eth1"), "OK"),
    (BOND0, bond_after("eth1", down="eth2"), "WAIT"),
    (BOND0, bond_after("eth1").replace("Slave Interface: eth2", "Slave Interface: eth3"), "WAIT"),
    (bond_after("eth1", primary=None), bond_after("eth2", primary=None), "OK"),
    (bond_after("eth1", primary=None), bond_after("eth1", primary=None), "WAIT"),
    (bond_after("eth1", reselect="failure"), bond_after("eth2", reselect="failure"), "OK"),
    ("", bond_after("eth1"), "WAIT"),
    (BOND0, "", "WAIT"),
])
def test_bond_recovered_cli_polls_policy_correct_health(tmp_path, baseline, current, verdict):
    before, now = tmp_path / "baseline", tmp_path / "current"
    before.write_text(baseline)
    now.write_text(current)
    proc = subprocess.run([sys.executable, str(_SCRIPT), "bond-recovered", str(before), str(now)],
                          capture_output=True, text=True)
    assert proc.returncode == 0
    assert proc.stdout.strip() == verdict
