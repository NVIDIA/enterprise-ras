# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Wiremap `Port Disabled` column (ADR-0143).

`Port Disabled = Yes` disables every populated endpoint of its row: A only,
Z only or both. An endpoint is populated when both its System Name and its
Port are filled. The column says nothing about purpose; the row's Network
Profile is read elsewhere, unchanged.

The intake `Wiremap` sheet is read directly, because the legacy view drops
rows whose A side is blank and a Z-only row is a valid disable.
"""
from intake_reader import column_map, header_row
from utils import canonical_swp_port

COLUMN = "port disabled"

# A Network Profile that today's parser treats as "disable this port"
# (excel_parser: 'disabled' or 'neighbor' in the profile). It keeps that effect
# in nc-v9 and validate-excel warns (W2). `Unused` is not a disable marker: the
# row stays unconfigured, as it is today.
LEGACY_PROFILE_SUBSTRINGS = ("disabled", "neighbor")


def parse_value(raw):
    """-> True for Yes, False for No/blank, None for anything else."""
    text = "" if raw is None else str(raw).strip().lower()
    if text in ("", "no"):
        return False
    if text == "yes":
        return True
    return None


def has_legacy_marker(profile):
    text = str(profile or "").lower()
    return any(marker in text for marker in LEGACY_PROFILE_SUBSTRINGS)


def _text(ws, r, col):
    if not col:
        return ""
    value = ws.cell(r, col).value
    return "" if value is None else str(value).strip()


def wiremap_entries(wb, every_row=False):
    """Every Wiremap row that has a Port Disabled value (with `every_row`,
    every row that names any endpoint, blank Port Disabled included).

    -> [{'row', 'raw', 'value', 'profile', 'display_in_air',
         'endpoints': [(side, name, port)], 'partial': [(side, name, port)]}]
    `endpoints` holds the populated ends; `partial` the ends with only one
    of name and port. A workbook without the column yields nothing.
    """
    if "Wiremap" in wb.sheetnames:
        ws = wb["Wiremap"]
        cols = column_map(ws)
        start = header_row(ws) + 1
        sides = (("A", "system name (a)", "port (a)"),
                 ("Z", "system name (z)", "port (z)"))
    elif "Wire Map" in wb.sheetnames:
        ws = wb["Wire Map"]
        cols = column_map(ws)
        start = header_row(ws) + 1
        sides = (("A", "system name (a)", "port (a)"),
                 ("Z", "system name (b)", "port (b)"))
    else:
        return []
    pd_col = cols.get(COLUMN)
    if not pd_col and not every_row:
        return []
    out = []
    for r in range(start, ws.max_row + 1):
        raw = ws.cell(r, pd_col).value if pd_col else None
        blank = raw is None or str(raw).strip() == ""
        if blank and not every_row:
            continue
        endpoints, partial = [], []
        for side, name_key, port_key in sides:
            name = _text(ws, r, cols.get(name_key))
            port = canonical_swp_port(_text(ws, r, cols.get(port_key)))
            if name and port:
                endpoints.append((side, name, port))
            elif name or port:
                partial.append((side, name, port))
        if blank and not endpoints and not partial:
            continue
        out.append({
            "row": r,
            "raw": raw,
            "value": parse_value(raw),
            "profile": _text(ws, r, cols.get("network profile")),
            "display_in_air": _text(ws, r, cols.get("display in air")).lower() == "yes",
            "endpoints": endpoints,
            "partial": partial,
        })
    return out


def disabled_ports_by_name(wb):
    """-> {system name: [port, ...]} for every populated endpoint of a Yes row,
    in Wiremap order, each port once."""
    result = {}
    for entry in wiremap_entries(wb):
        if entry["value"] is not True:
            continue
        for _side, name, port in entry["endpoints"]:
            ports = result.setdefault(name, [])
            if port not in ports:
                ports.append(port)
    return result
