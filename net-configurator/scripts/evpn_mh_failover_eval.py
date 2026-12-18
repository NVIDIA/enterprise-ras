#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""EVPN-MH controlled failover-and-recovery: segment planning and verdict.

Used by playbooks/validate-evpn-mh-failover.yml (make validate-mh-failover).
Pure functions over captured text so the verdict is testable offline.

Subcommands:
  plan <configs_dir>              JSON plan (two ES peers + one segment) or NONE
  df <bond> name=esi.json ...     the one switch that is DF for <bond>, or NONE
  es-count <expected> <esi.json>  OK if >= expected local Ethernet Segments
  precheck <bond> <member> <n> <bond.txt> <ping.txt> <lldp.txt> name=esi.json,es.json ...
                                  `OK df`, `OK bypass <switch>`, or why the baseline
                                  is unfit to disrupt
  active <bond.txt>               the server bond's active slave, or NONE
  bond-ready <bond.txt>           OK when bond0 and every slave are up with one active
  bond-recovered <baseline> <current>    OK after policy-correct active-backup restoration, otherwise WAIT
  evaluate <record.json>          functional CHECKs, timing METRICs and final RESULT

ESI input is `nv show evpn multihoming esi -o json`; a segment whose flags
carry `non-designated-forward` is non-DF on that switch. ES input is zebra's
`show evpn es detail json`, the only one of the two that reports LACP bypass.

A segment in LACP bypass on BOTH peers (same ESI) has no DF election: FRR
advertises no EAD-per-ES or Type-4 route for it and each peer stays DF. For
such a segment the check validates the server's active-backup failover
instead: the link carrying the bond's active slave goes down, the other slave
takes over with traffic flowing, and recovery matches the bond's failback
policy. DF checks are reported `N/A` (NOT APPLICABLE), never PASS. This is not
a test of LACP all-active operation.
"""
import json
import math
import re
import sys
from pathlib import Path

# Driver observation periods and spot-probe size. Elapsed time does not gate the verdict.
DEFAULT_BOUNDS = {
    "df_reelection_s": 30.0,   # link down -> surviving peer is DF
    "recovery_s": 120.0,       # link up -> original DF elected again
    "tail_s": 20.0,            # additional capture time after restoration
    "ping_count": 10,          # spot pings must be count/count
    "member_failover_s": 30.0,  # bypass ES: link down -> server's other slave active
}

NOT_APPLICABLE = "NOT APPLICABLE (LACP bypass)"

_SEG = re.compile(r"^nv set interface (\S+) evpn multihoming segment local-id (\d+)\s*$", re.M)
_MEMBER = re.compile(r"^nv set interface (\S+) bond member (\S+)\s*$", re.M)
_DESC = re.compile(r"^nv set interface (\S+) description (\S+)\s*$", re.M)
_REPLY = re.compile(
    r"^(?:\[(\d+(?:\.\d+)?)\][ \t]+)?\d+ bytes from (?:[^\s()]+ \()?([0-9.]+)\)?: "
    r"icmp_seq=(\d+) ttl=\d+\b", re.M,
)


def segments(cfg: str) -> list:
    """Single-member MH bonds with a description, lowest local-id first."""
    members = {}
    for bond, port in _MEMBER.findall(cfg):
        members.setdefault(bond, []).append(port)
    desc = dict(_DESC.findall(cfg))
    return [{"bond": bond, "member": members[bond][0], "local_id": lid, "server": desc[bond]}
            for lid, bond in sorted((int(lid), bond) for bond, lid in _SEG.findall(cfg))
            if len(members.get(bond, [])) == 1 and bond in desc]


def pick_segment(cfg: str):
    segs = segments(cfg)
    return segs[0] if segs else None


def plan(configs_dir: Path):
    """First (sorted) switch pair sharing a segment for the same server."""
    segs, counts = {}, {}
    for f in sorted(Path(configs_dir).glob("*-config.sh")):
        cfg = f.read_text()
        name = f.name[: -len("-config.sh")]
        counts[name] = len(_SEG.findall(cfg))
        if segments(cfg):
            segs[name] = segments(cfg)
    for a in sorted(segs):
        for b in sorted(segs):
            common = [x for x in segs[a] if b > a and x in segs[b]]
            if common:
                return {"switches": [a, b], **common[0], "es_expected": {a: counts[a], b: counts[b]},
                        "bounds": dict(DEFAULT_BOUNDS)}
    return None


def df_state(esi_json: str, bond: str) -> str:
    try:
        table = json.loads(esi_json)
    except (TypeError, ValueError):
        return "UNREADABLE"
    if not isinstance(table, dict):
        return "UNREADABLE"
    for entry in table.values():
        if isinstance(entry, dict) and entry.get("local-interface") == bond:
            flags = entry.get("flags") or {}
            if flags.get("local") != "on":
                return "ABSENT"
            return "NDF" if flags.get("non-designated-forward") == "on" else "DF"
    return "ABSENT"


def which_df(tables: dict, bond: str):
    dfs = [n for n, t in tables.items() if df_state(t, bond) == "DF"]
    return dfs[0] if len(dfs) == 1 else None


def nvue_esi(esi_json: str, bond: str):
    try:
        table = json.loads(esi_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(table, dict):
        return None
    return next((k for k, e in table.items() if isinstance(e, dict) and e.get("local-interface") == bond), None)


def es_detail(es_json: str, bond: str):
    """Zebra's local ES on <bond>: {"esi", "bypass"}, or "UNREADABLE" / "ABSENT"."""
    try:
        table = json.loads(es_json)
    except (TypeError, ValueError):
        return "UNREADABLE"
    if not isinstance(table, list):
        return "UNREADABLE"
    for e in table:
        if isinstance(e, dict) and e.get("accessPort") == bond:
            flags = e.get("flags")
            if not isinstance(flags, list) or "local" not in flags or not e.get("esi"):
                return "ABSENT"
            return {"esi": e["esi"], "bypass": "bypass" in flags}
    return "ABSENT"


def segment_mode(es_tables: dict, esi_tables: dict, bond: str):
    """("bypass" | "df", []) or (None, problems).

    Bypass needs explicit evidence from both peers for the same ESI; missing
    state, an ESI mismatch or bypass on one peer only is a problem, never DF.
    """
    if len(es_tables) != 2:
        return None, [f"ES state needs exactly two peers, got {sorted(es_tables)}"]
    d = {n: es_detail(t, bond) for n, t in sorted(es_tables.items())}
    bad = [f"{n}={v}" for n, v in d.items() if not isinstance(v, dict)]
    if bad:
        return None, [f"ES state missing for {bond}: " + " ".join(bad)]
    problems = []
    esis = {n: v["esi"] for n, v in d.items()}
    if len(set(esis.values())) != 1:
        problems.append(f"ESI mismatch for {bond}: " + " ".join(f"{n}={e}" for n, e in esis.items()))
    for n in sorted(esi_tables):
        nv = nvue_esi(esi_tables[n], bond)
        if nv is not None and nv != esis.get(n):
            problems.append(f"ESI mismatch on {n} for {bond}: nvue={nv} zebra={esis.get(n)}")
    by = {n: v["bypass"] for n, v in d.items()}
    if len(set(by.values())) != 1:
        problems.append(f"LACP bypass on one peer only for {bond}: " +
                        " ".join(f"{n}={'on' if v else 'off'}" for n, v in by.items()))
    if problems:
        return None, problems
    return ("bypass" if all(by.values()) else "df"), []


def lldp_neighbours(text: str) -> dict:
    """lldpctl: {local interface: (neighbour SysName, neighbour port)}."""
    out = {}
    for block in re.split(r"^(?=Interface:)", text or "", flags=re.M):
        iface = re.match(r"Interface:\s+([^,\s]+)", block)
        name = re.search(r"^\s*SysName:\s+(\S+)", block, re.M)
        port = re.search(r"^\s*PortID:\s+(?:\S+\s+)?(\S+)\s*$", block, re.M)
        if iface and name and port and iface.group(1) not in out:
            out[iface.group(1)] = (name.group(1), port.group(1))
    return out


def bypass_target(lldp_text: str, bond_text: str, switches: list, member: str):
    """(switch carrying bond0's active slave, problems).

    Fails closed: the active and the standby slave must each map, by the
    server's LLDP neighbours, to <member> on a different one of the two peers.
    """
    bd = parse_bond(bond_text)
    active, slaves = bd["active"], sorted(bd["slaves"])
    if active is None or len(slaves) != 2 or active not in slaves:
        return None, [f"bond0 active slave unknown: active={active} slaves={slaves}"]
    standby = next(s for s in slaves if s != active)
    nb = lldp_neighbours(lldp_text)
    a, s = nb.get(active), nb.get(standby)
    if not a or not s or a[1] != member or s[1] != member or a[0] not in switches or \
            s[0] not in switches or a[0] == s[0]:
        return None, [f"targeted link is not the active member's: {active}->{a} {standby}->{s} "
                      f"(want {member} on {' and '.join(switches)})"]
    return a[0], []


def precheck(tables: dict, es_tables: dict, bond: str, member: str, bond_text: str, ping_text: str,
             lldp_text: str, n: int) -> dict:
    """{"mode", "target", "problems"}; no link is changed unless problems is empty."""
    mode, problems = segment_mode(es_tables, tables, bond)
    target = None
    states = {name: df_state(t, bond) for name, t in tables.items()}
    if mode == "df" and sorted(states.values()) != ["DF", "NDF"]:
        problems.append(f"no unique DF/NDF pair for {bond}: " +
                        " ".join(f"{k}={v}" for k, v in sorted(states.items())))
    if mode == "bypass":
        if len(states) != 2 or any(v not in ("DF", "NDF") for v in states.values()):
            problems.append(f"ESI table missing for {bond}: " +
                            " ".join(f"{k}={v}" for k, v in sorted(states.items())))
        if not bond_policy(bond_text)["active_backup"]:
            problems.append("server bond0 is not active-backup")
        target, why = bypass_target(lldp_text, bond_text, sorted(tables), member)
        problems += why
    bd = parse_bond(bond_text)
    if bd["mii"] != "up" or bd["active"] is None or len(bd["slaves"]) < 2 or \
            any(v != "up" for v in bd["slaves"].values()):
        problems.append(f"server bond0 not fully up: mii={bd['mii']} active={bd['active']} slaves={bd['slaves']}")
    sent, got = ping_received(ping_text)
    if sent < n or got != sent:
        problems.append(f"baseline ping {got}/{sent}")
    return {"mode": mode, "target": target, "problems": problems}


def es_count(esi_json: str) -> int:
    try:
        table = json.loads(esi_json)
    except (TypeError, ValueError):
        return -1
    return sum(1 for e in table.values()
               if isinstance(e, dict) and (e.get("flags") or {}).get("local") == "on")


def parse_bond(text: str) -> dict:
    active = re.search(r"Currently Active Slave: (\S+)", text or "")
    mii = re.search(r"^MII Status: (\S+)", text or "", re.M)
    slaves = dict(re.findall(r"Slave Interface: (\S+)\nMII Status: (\S+)", text or ""))
    return {"active": active.group(1) if active else None, "mii": mii.group(1) if mii else None,
            "slaves": slaves}


def bond_ready(text: str) -> bool:
    bd = parse_bond(text)
    return bd["mii"] == "up" and bd["active"] is not None and len(bd["slaves"]) >= 2 and \
        all(v == "up" for v in bd["slaves"].values())


_DUPLEX = {"half": 0, "full": 1}


def bond_policy(text: str) -> dict:
    """active-backup failback policy from /proc/net/bonding/bond0."""
    mode = re.search(r"^Bonding Mode: (.*)$", text or "", re.M)
    prim = re.search(r"^Primary Slave: (\S+)(?: \(primary_reselect (\S+)\))?", text or "", re.M)
    fom = re.search(r"\(fail_over_mac (\S+)\)", mode.group(1)) if mode else None
    links = {}
    for name, body in re.findall(r"^Slave Interface: (\S+)\n((?:(?!Slave Interface:).*\n?)*)", text or "", re.M):
        sp = re.search(r"^Speed: (\d+)", body, re.M)
        dx = re.search(r"^Duplex: (\S+)", body, re.M)
        links[name] = (int(sp.group(1)) if sp else -1, _DUPLEX.get(dx.group(1).lower(), 255) if dx else 255)
    primary = prim.group(1) if prim and prim.group(1) != "None" else None
    return {"active_backup": bool(mode and "active-backup" in mode.group(1)), "primary": primary,
            "reselect": (prim.group(2) or "always") if primary else None,
            "fail_over_mac": fom.group(1) if fom else "none", "links": links}


def expected_after_recovery(policy: dict, takeover: str):
    """The slave the kernel keeps active once the failed slave is back.

    Only primary / primary_reselect choose the active slave; fail_over_mac
    changes MAC handling, not the selection. No primary: no failback.
    """
    p, r = policy["primary"], policy["reselect"]
    if p is None or p == takeover or r == "failure":
        return takeover
    if r == "always":
        return p
    if r == "better":
        ps, cs = policy["links"].get(p, (-1, 255)), policy["links"].get(takeover, (-1, 255))
        return p if ps[0] > cs[0] or (ps[0] == cs[0] and ps[1] > cs[1]) else takeover
    return None


def bond_recovery(baseline: str, current: str):
    """Share one active-backup recovery condition between polling and the final snapshot."""
    before, now = parse_bond(baseline), parse_bond(current)
    members = set(before["slaves"])
    policy = bond_policy(baseline)
    takeover = members - {before["active"]}
    expected = None
    if len(members) == 2 and before["active"] in members and policy["active_backup"]:
        expected = expected_after_recovery(policy, takeover.pop())
    ready = (expected is not None and now["active"] == expected and set(now["slaves"]) == members
             and now["mii"] == "up" and all(state == "up" for state in now["slaves"].values()))
    detail = (f"policy primary={policy['primary']} primary_reselect={policy['reselect']} "
              f"fail_over_mac={policy['fail_over_mac']}: expect active {expected}, got {now['active']} "
              f"mii={now['mii']} slaves={now['slaves']}")
    return ready, detail


def ping_received(text: str):
    m = re.search(r"(\d+) packets transmitted, (\d+) received", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def parse_stream(text: str, target: str):
    """Positive IPv4 Echo Replies from this test's destination, on the host clock."""
    return [(float(ts) if ts else None, int(seq)) for ts, ip, seq in _REPLY.findall(text or "") if ip == target]


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _metric(out, name, value):
    if value is None:
        text = "unmeasured"
    elif isinstance(value, float):
        text = f"{value:.3f}"
    else:
        text = str(value)
    out.append(f"METRIC|{name}|{text}")


def _transition_metric(out, phase, name):
    elapsed = _number(phase.get("elapsed_s"))
    # Older collectors encoded "not seen during polling" as 1e9 seconds.
    observed = phase.get("transition_observed", True) is True
    _metric(out, name, elapsed if observed and elapsed != 1e9 else None)


def evaluate(rec: dict) -> list:
    out = []

    def check(name, ok, detail):
        out.append(f"CHECK|{name}|{'PASS' if ok else 'FAIL'}|{detail}")

    if "aborted" in rec:
        check("precheck", False, str(rec["aborted"]))
        if "restore_rc" in rec:
            check("cleanup", rec["restore_rc"] == 0, f"restore guard rc={rec['restore_rc']}")
            out.append("RESULT|FAIL|controlled failover aborted")
        else:
            out.append("RESULT|FAIL|baseline unfit for failover; no link changed")
        return out
    invalid = [p for p in ("segment", "baseline", "down", "restored")
               if not isinstance(rec.get(p), dict)]
    if rec.get("events") is not None and not isinstance(rec["events"], dict):
        invalid.append("events")
    if not isinstance(rec.get("stream"), str):
        invalid.append("stream")
    if invalid:
        check("record", False, "missing or invalid record field(s): " + ", ".join(invalid))
        out.append("RESULT|FAIL|incomplete record")
        return out
    seg = rec["segment"]
    required = ["bond", "member", "peer", "target", "down_on" if seg.get("mode") == "bypass" else "df"]
    if not all(isinstance(seg.get(key), str) and seg[key] for key in required):
        check("record", False, "missing or invalid target segment")
        return out + ["RESULT|FAIL|incomplete record"]
    bounds = rec.get("bounds")
    n = bounds.get("ping_count", DEFAULT_BOUNDS["ping_count"]) if isinstance(bounds, dict) else DEFAULT_BOUNDS["ping_count"]
    if type(n) is not int or n < 1:
        check("record", False, "invalid spot ping count")
        return out + ["RESULT|FAIL|incomplete record"]

    def full(text):
        sent, got = ping_received(text)
        return sent >= n and got == sent, f"{got}/{sent}"

    if seg.get("mode") == "bypass":
        return _evaluate_bypass(rec, out, check, full)
    df, peer, bond = seg["df"], seg["peer"], seg["bond"]
    base, down, rest = rec["baseline"], rec["down"], rec["restored"]

    bdf = which_df({df: base.get(df), peer: base.get(peer)}, bond)
    check("baseline_df", bdf == df and df_state(base.get(peer), bond) == "NDF",
          f"{bond}: {df}={df_state(base.get(df), bond)} {peer}={df_state(base.get(peer), bond)}")
    ok, d = full(base.get("ping"))
    check("baseline_ping", ok, f"{seg.get('server')} -> {seg.get('target')} {d}")

    check("link_down", down.get("link") == "DOWN", f"{df} {seg['member']} {down.get('link')}")
    _transition_metric(out, down, "df_reelection_s")
    moved = df_state(down.get(peer), bond) == "DF" and df_state(down.get(df), bond) in ("ABSENT", "NDF")
    check("df_reelection", moved,
          f"{peer}={df_state(down.get(peer), bond)} {df}={df_state(down.get(df), bond)}")
    bd = parse_bond(down.get("bond"))
    check("bond_during", bd["mii"] == "up" and bd["active"] is not None, f"bond0 mii={bd['mii']} active={bd['active']}")
    ok, d = full(down.get("ping"))
    check("ping_during", ok, d)

    check("link_restored", rest.get("link") == "UP", f"{df} {seg['member']} {rest.get('link')}")
    _transition_metric(out, rest, "df_recovery_s")
    back = df_state(rest.get(df), bond) == "DF" and df_state(rest.get(peer), bond) == "NDF"
    check("df_restored", back,
          f"{df}={df_state(rest.get(df), bond)} {peer}={df_state(rest.get(peer), bond)}")
    check("es_restored", rest.get("es_count_ok") is True, f"es_count_ok={rest.get('es_count_ok')}")
    b0, br = parse_bond(base.get("bond")), parse_bond(rest.get("bond"))
    check("bond_restored", br["active"] == b0["active"] and br["slaves"] and
          set(br["slaves"]) == set(b0["slaves"]) and all(v == "up" for v in br["slaves"].values()),
          f"active {b0['active']} -> {br['active']} slaves={br['slaves']}")
    ok, d = full(rest.get("ping"))
    check("ping_after", ok, d)

    _stream_checks(rec, out, check)
    bad = sum(1 for c in out if "|FAIL|" in c)
    out.append(f"RESULT|{'PASS' if bad == 0 else 'FAIL'}|{bad} failed check(s)")
    return out


def _stream_checks(rec, out, check):
    events = rec.get("events") or {}
    down, up = (_number(events.get(k)) for k in ("down_at", "up_at"))
    echoes = parse_stream(rec["stream"], rec["segment"].get("target"))
    sent, received = ping_received(rec["stream"])
    sequences = {seq for _, seq in echoes}
    consistent = 0 < received <= sent and len(sequences) == received
    check("stream_accounting", consistent and all(1 <= seq <= sent for seq in sequences),
          f"{sent} sent, {received} received, {len(sequences)} distinct positive echo replies from target")
    _metric(out, "stream_packets_sent", sent if sent else None)
    _metric(out, "stream_echoes_received", len(sequences))
    _metric(out, "stream_packets_lost", sent - received if sent and len(sequences) == received else None)

    replies = sorted((ts, seq) for ts, seq in echoes if ts is not None)
    start, end = (_number(events.get(k)) for k in ("stream_start", "stream_end"))
    first = replies[0][0] if replies else None
    last = replies[-1][0] if replies else None
    # A contradictory timestamp or a known truncation is bad evidence. If a
    # clock is simply absent, forwarding still has independent per-phase probes.
    wrong_order = ((down is not None and up is not None and down >= up)
                   or (start is not None and end is not None and start > end)
                   or (start is not None and down is not None and start >= down)
                   or (end is not None and up is not None and end <= up)
                   or (start is not None and first is not None and start > first)
                   or (end is not None and last is not None and end < last))
    timed = down is not None and up is not None and bool(replies) and len(replies) == len(echoes)
    covered = timed and not wrong_order and first < down and last > up
    if not echoes or timed or wrong_order:
        check("stream_coverage", covered, f"echo span {first}..{last}, down {down}, restore {up}")
    else:
        out.append("CHECK|stream_coverage|N/A|unmeasured: missing clock observations")
    if timed and not wrong_order:
        check("stream_forwarding", any(down < t < up for t, _ in replies),
              "require traffic on the alternate path while the target link is down")
    else:
        out.append("CHECK|stream_forwarding|N/A|use the recorded fault-state and post-restore ping checks")

    # Assign a measured inter-reply interval exactly once. A gap straddling
    # restoration belongs to recovery; one spanning both actions is ambiguous.
    gaps = {"failover": None, "recovery": None, "spanning_both_events": None}
    if covered:
        for (left, _), (right, _) in zip(replies, replies[1:]):
            if right < down:
                continue
            if left <= down and right >= up:
                phase = "spanning_both_events"
            elif right <= up:
                phase = "failover"
            else:
                phase = "recovery"
            gaps[phase] = max(gaps[phase] or 0, right - left)
    for phase, gap in gaps.items():
        _metric(out, phase + "_max_reply_gap_s", gap)
    check("cleanup", rec.get("restore_rc") == 0, f"link-up guard rc={rec.get('restore_rc')}")


def _paired_endpoints(rec, active, check):
    action = "paired administrative down"
    diag = rec.get("diagnostic") or {}
    if not isinstance(diag, dict):
        check("paired_endpoints", False, "invalid diagnostic record")
        return
    if rec["segment"].get("fault") != action and diag.get("fault") != action:
        return
    states = diag.get("admin_states") or {}
    expected = {"baseline": "UP", "down": "DOWN", "restored": "UP", "guard": "UP"}
    verified = isinstance(states, dict) and all(isinstance(states.get(phase), dict) and
                   all(states[phase].get(endpoint) == want for endpoint in ("host", "switch"))
                   for phase, want in expected.items())
    check("paired_endpoints", verified and diag.get("fault") == action
          and active is not None and diag.get("host_member") == active
          and diag.get("down_rc") == 0 and diag.get("up_rc") == 0,
          f"host member {diag.get('host_member')}, endpoint evidence {states}")


def _evaluate_bypass(rec, out, check, full):
    """LACP-bypass segment: active-backup failover of the server bond; DF checks N/A."""
    def na(name):
        out.append(f"CHECK|{name}|N/A|{NOT_APPLICABLE}")

    seg = rec["segment"]
    target, peer, bond, member = seg.get("down_on"), seg.get("peer"), seg["bond"], seg["member"]
    base, down, rest = rec["baseline"], rec["down"], rec["restored"]
    switches = sorted(x for x in (target, peer) if x)
    es = base.get("es") or {}
    mode, why = segment_mode(es, {s: base.get(s) for s in switches}, bond)
    esi = {s: es_detail(es.get(s), bond) for s in switches}
    check("es_bypass", mode == "bypass" and len(switches) == 2,
          f"{bond}: " + (" ".join(f"{s}=bypass:{esi[s]['esi']}" for s in switches) if mode == "bypass"
                         else "; ".join(why) or f"mode={mode}"))
    na("baseline_df")
    ok, d = full(base.get("ping"))
    check("baseline_ping", ok, f"{seg.get('server')} -> {seg.get('target')} {d}")
    got, why = bypass_target(base.get("lldp"), base.get("bond"), switches, member)
    b0 = parse_bond(base.get("bond"))
    check("target_active", got is not None and got == target,
          f"bond0 active {b0['active']} on {got}; link taken down on {target} {member}" + ("; " + "; ".join(why) if why else ""))

    check("link_down", down.get("link") == "DOWN", f"{target} {member} {down.get('link')}")
    na("df_reelection")
    standby = next((x for x in b0["slaves"] if x != b0["active"]), None)
    _paired_endpoints(rec, b0["active"], check)
    bd = parse_bond(down.get("bond"))
    _transition_metric(out, down, "member_failover_s")
    check("member_failover", b0["active"] is not None and standby is not None and bd["active"] == standby
          and bd["mii"] == "up",
          f"bond0 active {b0['active']} -> {bd['active']} (want {standby}) mii={bd['mii']}")
    ok, d = full(down.get("ping"))
    check("ping_during", ok, d)

    check("link_restored", rest.get("link") == "UP", f"{target} {member} {rest.get('link')}")
    na("df_restored")
    check("es_restored", rest.get("es_count_ok") is True, f"es_count_ok={rest.get('es_count_ok')}")
    _transition_metric(out, rest, "bond_recovery_s")
    ready, detail = bond_recovery(base.get("bond"), rest.get("bond"))
    check("bond_recovery", ready, detail)
    ok, d = full(rest.get("ping"))
    check("ping_after", ok, d)
    _stream_checks(rec, out, check)

    bad = sum(1 for c in out if "|FAIL|" in c)
    out.append(f"RESULT|{'PASS' if bad == 0 else 'FAIL'}|{bad} failed check(s); DF election {NOT_APPLICABLE}")
    return out


def main(argv):
    if len(argv) >= 2 and argv[0] == "plan":
        p = plan(Path(argv[1]))
        print(json.dumps(p) if p else "NONE")
        return 0
    if len(argv) >= 3 and argv[0] == "df":
        tables = {}
        for arg in argv[2:]:
            name, _, path = arg.partition("=")
            tables[name] = Path(path).read_text() if Path(path).is_file() else ""
        print(which_df(tables, argv[1]) or "NONE")
        return 0
    if len(argv) == 3 and argv[0] == "es-count":
        got = es_count(Path(argv[2]).read_text())
        print(("OK" if got >= int(argv[1]) else "SHORT") + f" {got}/{argv[1]}")
        return 0
    read = lambda f: Path(f).read_text() if Path(f).is_file() else ""  # noqa: E731
    if len(argv) >= 8 and argv[0] == "precheck":
        tables, es_tables = {}, {}
        for arg in argv[7:]:
            name, _, paths = arg.partition("=")
            esi_path, _, es_path = paths.partition(",")
            tables[name], es_tables[name] = read(esi_path), read(es_path)
        r = precheck(tables, es_tables, argv[1], argv[2], read(argv[4]), read(argv[5]), read(argv[6]), int(argv[3]))
        if r["problems"]:
            print("; ".join(r["problems"]))
        else:
            print("OK df" if r["mode"] == "df" else f"OK bypass {r['target']}")
        return 0
    if len(argv) == 2 and argv[0] == "active":
        print(parse_bond(read(argv[1]))["active"] or "NONE")
        return 0
    if len(argv) == 2 and argv[0] == "bond-ready":
        print("OK" if bond_ready(read(argv[1])) else "WAIT")
        return 0
    if len(argv) == 3 and argv[0] == "bond-recovered":
        ready, _ = bond_recovery(read(argv[1]), read(argv[2]))
        print("OK" if ready else "WAIT")
        return 0
    if len(argv) == 2 and argv[0] == "evaluate":
        lines = evaluate(json.loads(Path(argv[1]).read_text()))
        print("\n".join(lines))
        return 1 if any("|FAIL|" in line for line in lines) else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
