#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Cross-check LLDP neighbours against the Wire Map (ADR-0152).

Two link sets, one comparison and report core:

  hosts     switch-to-host. Each server's `lldpctl` dump (the `lldp`
            section of `server_validate_probe.sh` output) against the Wire
            Map rows that give the server an interface
            (`utils.build_nic_destinations`, as generation uses).
  switches  switch-to-switch. Each switch's `nv show interface <port> lldp
            -o json` (the `lldp_nv` section of `switch_lldp_probe.sh`)
            against the Wire Map rows whose both ends are switches in the
            inventory. Each row is checked from both ends.

Per expected link the result is one of:
  OK            the neighbour is the row's device and port
  WRONG_SWITCH  a neighbour is seen, but not the row's device
  WRONG_PORT    the row's device is seen, on a different port
  MISSING       no LLDP neighbour on the interface
A device that cannot be checked is NOT_CHECKED.

Air L2 OOB (ERA-241): the generated OOB config shuts its spine bond and the
bond's members, so those links carry no LLDP. With an `l2` --air-topology,
a link whose end is such a member (read from the generated configs) needs
no neighbour, only that end's live admin state (`link_admin` probe section):
  SHUT           the generated config sets the member and its bond down and
                 the switch reports both administratively down
  SHUT_LIVE_UP   the switch reports the member or its bond up
  SHUT_NO_STATE  the switch reported no admin state for them
The far end of a SHUT link is SHUT too; any other link stays strict.

Remote ports are the LLDP PortID (`portidsubtype ifname`, the Cumulus and
deployed-server default). Rows with `Display in Air = No` are not checked.

Exit status: 0 every link OK; 1 any mismatch; 2 a device could not be
checked; 3 the checker itself failed.

Usage:
  lldp_wiremap_check.py --links hosts|switches \\
      --workbook input/<arch>/<site>/<arch>.xlsx --raw-dir <dir> \\
      --devices a,b,c [--peers x,y,z] [--air-topology T [--air-configs D]]
      [--report F]
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_SECTION_RE = re.compile(r'^(?:---RAW:(?P<probe>[^-]\S*?)---|=== (?P<raw>\S+) ===)$')
_NEIGHBOUR_RE = re.compile(r'^Interface:', re.M)
_INTERFACE_RE = re.compile(r'^Interface:\s+([^,\s]+),')
_FIELD_RE = re.compile(r'^\s+(SysName|PortID|PortDescr):\s*(.*?)\s*$')
_NV_MARK_RE = re.compile(r'^@@(PORT|ERR) (\S+)$', re.M)
_ETHN_RE = re.compile(r'^eth\d+$')
_LINK_STATE_RE = re.compile(r'^nv set interface (\S+) link state (up|down)\s*$')
_BOND_MEMBER_RE = re.compile(r'^nv set interface (\S+) bond member (\S+)\s*$')
_ADMIN_RE = re.compile(r'^(\S+)\s+(up|down)\s*$')


def lldp_section(text, name='lldp'):
    """The `lldp` section of probe stdout or of a raw per-server file.

    Probe stdout marks sections `---RAW:<name>---`; the raw file the playbook
    writes marks them `=== <name> ===`. None when there is no such section.
    """
    out, inside = [], False
    for line in text.splitlines():
        m = _SECTION_RE.match(line)
        if m:
            found = m.group('probe') or m.group('raw')
            if inside:
                break
            inside = found == name
            continue
        if inside:
            out.append(line)
    return '\n'.join(out) + '\n' if inside or out else None


def parse_lldpctl(text):
    """{local_iface: [{'switch', 'port'}, ...]} from `lldpctl` default output."""
    seen = {}
    current = None

    def _flush():
        if current is None:
            return
        iface, fields = current
        port_id = fields.get('PortID', '')
        subtype, _, value = port_id.partition(' ')
        port = value if subtype in ('ifname', 'local') and value else \
            fields.get('PortDescr') or value or port_id
        seen.setdefault(iface, []).append(
            {'switch': fields.get('SysName', ''), 'port': port.strip()})

    for line in text.splitlines():
        m = _INTERFACE_RE.match(line)
        if m:
            _flush()
            current = (m.group(1), {})
            continue
        if current is None:
            continue
        m = _FIELD_RE.match(line)
        if m and m.group(1) not in current[1]:
            current[1][m.group(1)] = m.group(2)
    _flush()
    return seen


def parse_nv_lldp(text):
    """({local_port: [{'switch', 'port'}, ...]}, [ports nv failed on]) from
    `switch_lldp_probe.sh` output: `@@PORT <p>` + JSON, or `@@ERR <p>`."""
    import json
    seen, errors = {}, []
    marks = list(_NV_MARK_RE.finditer(text))
    for k, m in enumerate(marks):
        kind, local = m.group(1), m.group(2)
        end = marks[k + 1].start() if k + 1 < len(marks) else len(text)
        if kind == 'ERR':
            errors.append(local)
            continue
        try:
            doc = json.loads(text[m.end():end])
        except ValueError:
            errors.append(local)
            continue
        if isinstance(doc, dict) and isinstance(doc.get('lldp'), dict):
            doc = doc['lldp']  # `nv show interface <p> -o json`
        neighbours = (doc or {}).get('neighbor') or {}
        for key, nb in neighbours.items():
            nb = nb or {}
            chassis, port = nb.get('chassis') or {}, nb.get('port') or {}
            # As parse_lldpctl: the PortID is the port name only when its
            # subtype is ifname/local (Cumulus default); else PortDescr.
            ptype = str(port.get('type') or 'ifname').lower()
            name = port.get('name') if ptype in ('ifname', 'local') else None
            seen.setdefault(local, []).append({
                'switch': chassis.get('system-name') or key,
                'port': str(name or port.get('description') or port.get('name') or '').strip()})
    return seen, errors


def _wiremap_row_refs(wb, origins):
    """{(system, switch, port): intake row} from the legacy Wire Map view."""
    from excel_parser import _wm_cell, build_wiremap_column_map
    ws = wb['Wire Map']
    cols = build_wiremap_column_map(ws, sheet_kind='wiremap')
    refs = {}
    for i, row in enumerate(ws.iter_rows(values_only=True), 1):
        if i == 1:
            continue
        a = (_wm_cell(row, cols, 'system_name'), _wm_cell(row, cols, 'nic_port'))
        b = (_wm_cell(row, cols, 'switch_name'), _wm_cell(row, cols, 'switch_port'))
        origin = origins.row('Wire Map', i)
        ref = origin if origin else ('Wire Map', i)
        refs.setdefault((a[0], b[0], b[1]), ref)
        refs.setdefault((b[0], a[0], a[1]), ref)
    return refs


def _wiremap(workbook):
    """(Wire Map rows as generation reads them, {(a, b, b_port): intake row})."""
    import openpyxl
    import intake_to_legacy
    from excel_parser import (_build_wiremap_row_list, _intake_air_block,
                              _parse_intake_nodes, build_nodes_function_map)

    wb = openpyxl.load_workbook(workbook, data_only=True)
    origins = intake_to_legacy.Origins()
    if intake_to_legacy.is_intake_workbook(wb):
        version_images, air_subnet = _intake_air_block(wb)
        intake_to_legacy.add_legacy_views(wb, version_images, air_subnet, origins)
    nodes = _parse_intake_nodes(wb)
    disabled = {n['name'] for n in nodes
                if n.get('status') == 'Disabled' and n.get('name')}
    rows = _build_wiremap_row_list(
        wb['Wire Map'], wb['Air_Only'] if 'Air_Only' in wb.sheetnames else None,
        nodes_function_map=build_nodes_function_map(nodes),
        disabled_names=disabled)
    refs = _wiremap_row_refs(wb, origins)
    wb.close()
    return rows, refs


def load_expected(workbook):
    """{server: [{'iface', 'switch', 'port', 'sheet', 'row'}, ...]} from the workbook.

    Interface names come from `utils.build_nic_destinations`, the same
    assignment topology and inventory generation use.
    """
    from utils import build_nic_destinations, is_switch
    rows, refs = _wiremap(workbook)
    servers = set()
    for r in rows:
        for name, role in ((r['system_name'], r['system_role']),
                           (r['switch_name'], r['switch_role'])):
            if name and not is_switch(role or ''):
                servers.add(name)
    expected = {}
    for name in sorted(servers):
        links = []
        for iface, dst in build_nic_destinations(rows, name).items():
            sheet, row = refs.get((name, dst['dst_switch'], dst['dst_port']),
                                  ('Air_Only', None))
            links.append({'iface': iface, 'switch': dst['dst_switch'],
                          'port': dst['dst_port'], 'sheet': sheet, 'row': row})
        if links:
            expected[name] = links
    return expected


def declared_switches(rows, peers=None):
    """Names the Wire Map declares as switches by role, plus the inventory `peers`.

    A switch may carry any valid custom hostname (e.g. `leaf-amber-01` for a
    gsl-plane1 leaf), so its name is never classified by pattern.
    """
    from utils import is_switch
    names = set(peers or ())
    for r in rows:
        for name, role in ((r['system_name'], r['system_role']),
                           (r['switch_name'], r['switch_role'])):
            if name and is_switch(role or ''):
                names.add(name)
    return names


def air_mgmt_links(topology, switches):
    """{switch: (peer, peer_port)} for the `eth0` of every node in `switches`
    in an Air topology.

    The topology generator re-homes switch `eth0` onto the Air management
    switch (`_inject_air_oob_switch`, L2 OOB) or the edge (`_l3_oob`), so on
    Air a switch's management port is not cabled as its Wire Map row says.
    """
    import json
    doc = json.loads(Path(topology).read_text())
    out = {}
    for link in (doc.get('content') or {}).get('links') or []:
        if not (isinstance(link, list) and len(link) == 2
                and all(isinstance(e, dict) for e in link)):
            continue
        for here, there in ((link[0], link[1]), (link[1], link[0])):
            if here.get('interface') == 'eth0' and here.get('node') in switches:
                out[here['node']] = (there['node'], there['interface'])
    return out


def _shut_bond_members(config_text):
    """{member: bond} for every bond member a generated NVUE config sets
    `link state down` together with its bond (last setting wins)."""
    from normalize_nvue import _expand_iface_token
    state, bonds = {}, {}
    for line in config_text.splitlines():
        m = _LINK_STATE_RE.match(line)
        if m:
            for iface in _expand_iface_token(m.group(1)):
                state[iface] = m.group(2)
            continue
        m = _BOND_MEMBER_RE.match(line)
        if m:
            for bond in _expand_iface_token(m.group(1)):
                bonds[bond] = _expand_iface_token(m.group(2))
    return {member: bond for bond, members in bonds.items() if state.get(bond) == 'down'
            for member in members if state.get(member) == 'down'}


def intentionally_shut(config_text):
    """The bond members a generated NVUE config shuts with their bond."""
    return set(_shut_bond_members(config_text))


def air_shut_links(air_topology, air_configs=None):
    """{switch: {member: bond}} the generated configs shut, for an Air
    topology of an L2 OOB site (ERA-241); {} otherwise.

    The configs are `<switch>-config.sh` in `air_configs`, by default the
    site's `configs/` beside the topology's `topology/` directory.
    """
    from utils import read_topology_oob_uplink_mode
    if not air_topology or read_topology_oob_uplink_mode(air_topology) != 'l2':
        return {}
    configs = Path(air_configs) if air_configs else Path(air_topology).parent.parent / 'configs'
    out = {}
    for cfg in sorted(configs.glob('*-config.sh')):
        shut = _shut_bond_members(cfg.read_text())
        if shut:
            out[cfg.name[:-len('-config.sh')]] = shut
    return out


def parse_link_admin(section):
    """{iface: 'up'|'down'} from the `link_admin` section of
    `switch_lldp_probe.sh` output."""
    out = {}
    for line in (section or '').splitlines():
        m = _ADMIN_RE.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def load_expected_isl(workbook, peers=None, air_topology=None, air_configs=None):
    """{switch: [{'iface', 'switch', 'port', 'sheet', 'row'}, ...]}: every Wire
    Map row whose both ends are switches (and in `peers`, when given), once
    from each end.

    With `air_topology`, a switch `eth0` row is expected where that topology
    cables it (Air management re-homing), and a link with an end the
    generated L2 OOB config shuts carries `shut` = (switch, member, bond)
    (`air_shut_links`); every other row is unchanged.
    """
    from utils import is_switch
    rows, refs = _wiremap(workbook)
    air = air_mgmt_links(air_topology, declared_switches(rows, peers)) if air_topology else {}
    shut = air_shut_links(air_topology, air_configs)
    rehomed = set()
    expected = {}
    for r in rows:
        a, a_port = r['system_name'], r['nic_port']
        b, b_port = r['switch_name'], r['switch_port']
        if not (r['display_in_air'] and a and b and a_port and b_port
                and is_switch(r['system_role'] or '') and is_switch(r['switch_role'] or '')):
            continue
        if peers is not None and not (a in peers and b in peers):
            continue
        sheet, row = refs.get((a, b, b_port), ('Air_Only', None))
        for here, port, there, there_port in ((a, a_port, b, b_port), (b, b_port, a, a_port)):
            if here in air and port == 'eth0':
                rehomed.add(here)
                continue
            if there in air and there_port == 'eth0':
                continue
            link = {'iface': port, 'switch': there, 'port': there_port,
                    'sheet': sheet, 'row': row}
            for sw, member in ((here, port), (there, there_port)):
                if member in shut.get(sw, {}):
                    link['shut'] = (sw, member, shut[sw][member])
                    break
            expected.setdefault(here, []).append(link)
    for sw in sorted(rehomed):
        peer, peer_port = air[sw]
        expected.setdefault(sw, []).append(
            {'iface': 'eth0', 'switch': peer, 'port': peer_port,
             'sheet': 'Air topology eth0', 'row': None})
    return expected


def _short_name(name):
    """`core-01` for `core-01`, `CORE-01.site.example` or `core-01.site.example.`.

    lldpd advertises the FQDN that resolving `uname -n` gives (resolver: /etc/hosts
    or DNS), else the bare hostname, and the repo sets single-label hostnames, so
    both sides are compared on the first label, case-insensitively.
    """
    return name.strip().rstrip('.').lower().split('.', 1)[0]


def _same_switch(seen, expected):
    return _short_name(seen) == _short_name(expected)


def _foreign_ifaces(expected_links, observed):
    """Why a host's rows can't be matched to its NICs, or None.

    The Wire Map names host NICs ethN, and the server netplan (roles/*/templates/
    interfaces.j2) uses those names as-is, with no match/set-name. A host whose
    kernel names them otherwise (e.g. enp65s0f0) would make every row MISSING
    although the cable may be right, so the host is reported NOT_CHECKED instead.
    """
    wanted = {l['iface'] for l in expected_links}
    if all(observed.get(i) for i in wanted):
        return None
    foreign = sorted(i for i in observed if i not in wanted and not _ETHN_RE.match(i))
    if not foreign:
        return None
    return (f"lldpctl reports neighbours on {', '.join(foreign)}, which the Wire Map does "
            f"not name (it expects {', '.join(sorted(wanted))}); this host's NICs are not "
            "named ethN, so rows can't be matched to NICs. Name them ethN "
            "(e.g. boot with net.ifnames=0) and rerun")


def _shut_status(link, admin):
    """SHUT / SHUT_LIVE_UP / SHUT_NO_STATE for a link the generated config
    shuts, from the shut switch's live admin state (`admin`: {switch:
    {iface: state}})."""
    sw, member, bond = link['shut']
    live = admin.get(sw) or {}
    states = (live.get(member), live.get(bond))
    if 'up' in states:
        return 'SHUT_LIVE_UP'
    return 'SHUT' if states == ('down', 'down') else 'SHUT_NO_STATE'


def compare(expected_links, neighbours, admin=None, me=None):
    """One finding per expected link: the row, what was expected, what was seen.

    `admin` ({switch: {iface: state}}) is the live admin state of the
    switches; `me` is the switch the links are seen from."""
    findings = []
    for link in expected_links:
        seen = neighbours.get(link['iface'], [])
        shut = _shut_status(link, admin or {}) if link.get('shut') else None
        if shut and (shut == 'SHUT' or link['shut'][0] == me):
            sw, member, bond = link['shut']
            findings.append({
                'status': shut, 'iface': link['iface'],
                'expected_switch': link['switch'], 'expected_port': link['port'],
                'seen': [f"{n['switch']}:{n['port']}" for n in seen],
                'shut': f"{sw} {member}/{bond} set down by the generated config, live admin "
                        + {'SHUT': 'down; LLDP not applicable',
                           'SHUT_LIVE_UP': 'up', 'SHUT_NO_STATE': 'not reported'}[shut],
                'sheet': link['sheet'], 'row': link['row'],
            })
            continue
        if not seen:
            status = 'MISSING'
        elif any(_same_switch(n['switch'], link['switch']) and n['port'] == link['port']
                 for n in seen):
            status = 'OK'
        elif any(_same_switch(n['switch'], link['switch']) for n in seen):
            status = 'WRONG_PORT'
        else:
            status = 'WRONG_SWITCH'
        findings.append({
            'status': status, 'iface': link['iface'],
            'expected_switch': link['switch'], 'expected_port': link['port'],
            'seen': [f"{n['switch']}:{n['port']}" for n in seen],
            'sheet': link['sheet'], 'row': link['row'],
        })
    return findings


def _where(f):
    return f"{f['sheet']} row {f['row']}" if f['row'] else f['sheet']


def _hosts_observed(section):
    if not _NEIGHBOUR_RE.search(section):
        got = next((l.strip() for l in section.splitlines() if l.strip()), 'empty')
        return None, (f'lldpctl returned no neighbours ({got}); '
                      'lldpd not running, not installed or not readable?')
    return parse_lldpctl(section), None


def _switches_observed(section):
    seen, errors = parse_nv_lldp(section)
    if errors:
        return None, f"nv show interface <port> lldp failed on {', '.join(errors)}"
    if not seen:
        return None, 'nv reported no LLDP neighbour on any up port; lldpd not running?'
    return seen, None


# Per link set: raw file prefix, probe section, how to read it, what is expected.
KINDS = {
    'hosts': {'title': 'switch-to-host', 'noun': 'servers', 'prefix': 'server-',
              'section': 'lldp', 'observed': _hosts_observed,
              'expected': lambda wb, peers, **_: load_expected(wb),
              'unmatched': _foreign_ifaces,
              'no_rows': 'no Wire Map row gives this server an interface'},
    'switches': {'title': 'switch-to-switch', 'noun': 'switches', 'prefix': 'switch-',
                 'section': 'lldp_nv', 'observed': _switches_observed,
                 'expected': load_expected_isl,
                 'unmatched': lambda expected_links, observed: None,
                 'no_rows': 'no switch-to-switch Wire Map row names this switch'},
}


def _live_admin(raw_dir, prefix, names):
    """{switch: {iface: state}} from each raw file's `link_admin` section."""
    out = {}
    for name in names:
        raw = Path(raw_dir) / f'{prefix}{name}.txt'
        if raw.is_file():
            out[name] = parse_link_admin(lldp_section(raw.read_text(), 'link_admin'))
    return out


def check(workbook, raw_dir, devices, links='hosts', peers=None, air_topology=None,
          air_configs=None):
    """(report text, exit status) for `devices` of link set `links`."""
    kind = KINDS[links]
    expected = kind['expected'](workbook, set(peers or devices), air_topology=air_topology,
                                air_configs=air_configs)
    admin = (_live_admin(raw_dir, kind['prefix'], set(peers or devices) | set(devices))
             if any(l.get('shut') for ls in expected.values() for l in ls) else {})
    lines, ok, bad, shut, unchecked = [], 0, 0, 0, []
    for name in devices:
        raw = Path(raw_dir) / f"{kind['prefix']}{name}.txt"
        if name not in expected:
            unchecked.append(f"{name}: {kind['no_rows']}")
            continue
        if not raw.is_file():
            unchecked.append(f'{name}: no raw probe output at {raw}')
            continue
        text = raw.read_text()
        if f'RESULT|{name}|UNREACHABLE|' in text:
            unchecked.append(f'{name}: unreachable from the jump')
            continue
        section = lldp_section(text, kind['section'])
        if section is None:
            unchecked.append(f"{name}: no {kind['section']} section in {raw}")
            continue
        observed, why = kind['observed'](section)
        if observed is None:
            unchecked.append(f'{name}: {why}')
            continue
        why = kind['unmatched'](expected[name], observed)
        if why:
            unchecked.append(f'{name}: {why}')
            continue
        for f in compare(expected[name], observed, admin, name):
            if f['status'] == 'OK':
                ok += 1
            elif f['status'] == 'SHUT':
                shut += 1
            else:
                bad += 1
            seen = f.get('shut') or 'seen ' + (', '.join(f['seen']) or 'no neighbour')
            lines.append(f"  {f['status']:<12} {name} {f['iface']}  "
                         f"expected {f['expected_switch']}:{f['expected_port']}  "
                         f"{seen}  ({_where(f)})")
    out = [f"LLDP neighbours vs Wire Map ({kind['title']})",
           f"  {len(devices)} {kind['noun']}, {ok} OK, {bad} mismatched, "
           f'{len(unchecked)} not checked' + (f', {shut} intentionally down' if shut else '')]
    out += lines
    out += [f'  NOT_CHECKED  {u}' for u in unchecked]
    rc = 2 if unchecked else (1 if bad else 0)
    out.append('  RESULT: ' + ('PASS' if rc == 0 else 'FAIL'))
    return '\n'.join(out) + '\n', rc


def _names(arg):
    return [s.strip() for s in (arg or '').split(',') if s.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--links', choices=sorted(KINDS), default='hosts')
    ap.add_argument('--workbook', required=True)
    ap.add_argument('--raw-dir', required=True)
    ap.add_argument('--devices', required=True,
                    help='comma-separated inventory names to check')
    ap.add_argument('--peers', help='switches: inventory switches a link may '
                    'end on (default: --devices)')
    ap.add_argument('--air-topology', default='',
                    help='switches on NVIDIA Air: the generated topology JSON; '
                    'switch eth0 is expected where it re-homes it (empty: physical)')
    ap.add_argument('--air-configs', default='',
                    help='switches on NVIDIA Air, L2 OOB: the generated configs '
                    '(default: configs/ beside the topology/ directory)')
    ap.add_argument('--report', help='also write the report here')
    args = ap.parse_args(argv)
    title = f"LLDP neighbours vs Wire Map ({KINDS[args.links]['title']})"
    if not Path(args.workbook).is_file():
        print(f'{title}\n  NOT_CHECKED  workbook not found: {args.workbook}\n'
              '  RESULT: FAIL')
        return 2
    try:
        text, rc = check(args.workbook, args.raw_dir, _names(args.devices),
                         args.links, _names(args.peers) or None,
                         args.air_topology or None, args.air_configs or None)
        # The play output lists only failing rows; the report keeps every row.
        print(''.join(l for l in text.splitlines(keepends=True)
                      if not l.startswith('  OK ')), end='')
        if args.report:
            Path(args.report).write_text(text)
    except Exception as e:  # a crash must not read as miscabling (rc 1)
        print(f'{title}\n  ERROR  {type(e).__name__}: {e}\n  RESULT: FAIL')
        return 3
    return rc


if __name__ == '__main__':
    sys.exit(main())
