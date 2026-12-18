#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Server netplan bonds versus the switch ports they are cabled to (ERA-185).

A server's bonds come from its Wire Map NIC order (`_DECLARED_BOND_NICS`,
mirroring `roles/{nodes,storage,support}/templates/interfaces.j2`). On the
switch side every cabled N/S leaf port is its own EVPN-MH bond, and
`core_nvue_cli.j2` gives it local-id `port*10+sub` unless the dedicated-tier
`bond_overrides` carry a per-node id. All bonds share one `mh_mac`, so a
local-id is a fabric-wide Ethernet Segment. A host bond is one segment only
when its members are on different leaves, every leaf gives them the same
local-id, and no other host bond holds that id.
"""
import re
from collections import defaultdict

from excel_parser import (
    _DECLARED_BOND_NICS, _bond_data_nics, _build_wiremap_row_list,
    _classify_node_profile, _normalize_oob_uplink_mode, _parse_intake_nodes,
    build_nodes_function_map, build_per_switch_server_roles, classify_host_role,
    parse_core_port_config, parse_nodes, parse_settings, parse_vlans,
)
from utils import build_interface_map, build_nic_destinations

try:
    from excel_parser import storage_multihoming_enabled
except ImportError:
    def storage_multihoming_enabled(_settings):
        """Before ADR-0125's toggle exists, storage always multihomes."""
        return True

MH_LEAF_CATEGORIES = {'core', 'csl', 'cl'}
_SWITCH_PORT = re.compile(r'^swp(\d+)(?:s(\d+))?$')
CATEGORY = "Wire Map"
# The sheet the bond check parses (VLANs, VRFs, Port Profiles) under its legacy
# and intake names. An error already reported against it means the bond check
# would only add a derivative error, so it is skipped.
_PROFILE_SHEETS = {'VLANs & Profiles', 'Network Data'}


def _host_bonds(role, nics):
    if role == 'compute':
        return {'bond0': nics}
    return {'bond0': nics[0:2], 'bond1': nics[2:4]}


def _exit_text(exc):
    if isinstance(exc.code, str):
        return exc.code
    return f"the parser stopped (exit status {exc.code})"


def host_bond_findings(wb):
    """Every way a host bond disagrees with its leaf ports, as messages.

    `wb` carries the legacy views (`_add_intake_legacy_views`).
    """
    if 'Wire Map' not in wb.sheetnames or 'VLANs & Profiles' not in wb.sheetnames:
        return []
    if 'Switch Data' in wb.sheetnames:
        nodes = _parse_intake_nodes(wb)
    elif 'Nodes' in wb.sheetnames:
        nodes = parse_nodes(wb['Nodes'])
    else:
        return []
    fmap = build_nodes_function_map(nodes)
    settings = parse_settings(wb['Settings']) if 'Settings' in wb.sheetnames else {}
    vlans = parse_vlans(wb['VLANs & Profiles'])
    disabled = {n['name'] for n in nodes
                if n.get('status') == 'Disabled' and n.get('name')}
    ws_wm = wb['Wire Map']
    ws_air = wb['Air_Only'] if 'Air_Only' in wb.sheetnames else None
    rows = _build_wiremap_row_list(ws_wm, ws_air, nodes_function_map=fmap,
                                   disabled_names=disabled)
    try:
        port_config = parse_core_port_config(
            ws_wm, wb['VLANs & Profiles'], nodes_function_map=fmap, vlans=vlans,
            oob_uplink_mode=_normalize_oob_uplink_mode(settings)) or {}
    except SystemExit as exc:
        raise ValueError(_exit_text(exc)) from None
    shared_roles = port_config.get('network_roles') or {}
    storage = shared_roles.get('storage')
    if storage and not storage_multihoming_enabled(settings):
        # ADR-0125: with storage MH off each storage leg renders as a plain
        # bridge port, no bond and no ESI, so it is no Ethernet Segment.
        storage['multihoming'] = False
    per_switch_roles = build_per_switch_server_roles(
        ws_wm, shared_roles, nodes_function_map=fmap,
        dedicated_ns_tier=int(settings.get('ns_tiers') or 1) > 1)

    findings = []
    owners = defaultdict(set)
    for node in nodes:
        name = node.get('name')
        role = classify_host_role(node.get('role') or name)
        if not name or name in disabled or role not in _DECLARED_BOND_NICS:
            continue
        nics = _bond_data_nics({'role': role,
                                'interfaces': build_interface_map(rows, name)})
        destinations = build_nic_destinations(rows, name)
        for bond, members in _host_bonds(role, nics).items():
            legs = []
            for nic in members:
                dest = destinations.get(nic) or {}
                switch = dest.get('dst_switch')
                port = _SWITCH_PORT.match(dest.get('dst_port') or '')
                if fmap.get(switch) not in MH_LEAF_CATEGORIES or not port:
                    continue
                base, sub = int(port.group(1)), int(port.group(2) or 0)
                roles = per_switch_roles.get(switch) or shared_roles
                leaf_role = roles.get(_classify_node_profile(dest.get('profile'))) or {}
                if leaf_role.get('multihoming') is False:
                    continue
                overrides = leaf_role.get('bond_overrides') or {}
                local_id = overrides.get(f'bond{base}s{sub}', {}).get(
                    'segment_id', base * 10 + sub)
                legs.append((switch, dest['dst_port'], nic, local_id))
            if not legs:
                continue
            where = f"{name} {bond}"
            cabling = ', '.join(f"{nic} -> {sw} {port} (local-id {lid})"
                                for sw, port, nic, lid in legs)
            switches = [sw for sw, _p, _n, _l in legs]
            for sw in sorted({s for s in switches if switches.count(s) > 1}):
                findings.append(
                    f"{where}: members are cabled to the same switch {sw} "
                    f"({cabling}); an EVPN-MH bond needs one member per leaf")
            if len({lid for _s, _p, _n, lid in legs}) > 1:
                findings.append(
                    f"{where}: its leaves give it different EVPN-MH local-ids "
                    f"({cabling}); cable it to the same port on each leaf "
                    f"(converged tier) or number its NIC labels so each bond's "
                    f"members are adjacent (dedicated tier)")
            for _s, _p, _n, lid in legs:
                owners[lid].add(where)
    for lid, holders in sorted(owners.items()):
        if len(holders) > 1:
            findings.append(
                f"EVPN-MH local-id {lid} is used by more than one server bond "
                f"({', '.join(sorted(holders))}); FRR treats them as one "
                f"Ethernet Segment")
    return findings


def validate_host_bonds_match_wire_map(wb, result):
    """Report each host-bond/Wire Map disagreement as a validation error."""
    if _PROFILE_SHEETS.intersection(result.error_sheets):
        return
    try:
        findings = host_bond_findings(wb)
    except ValueError as exc:
        result.error(CATEGORY, f"server bonds could not be checked against the "
                               f"Wire Map: {exc}")
        return
    for msg in findings:
        result.error(CATEGORY, msg)
