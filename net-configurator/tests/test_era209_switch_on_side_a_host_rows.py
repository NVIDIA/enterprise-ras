# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-209: a Wiremap host link authored with the switch on side A.

Endpoints are identified by Switch Data `Name` / Host Data `System Name`
membership, not by column (ADR-0148). Swapping the A and Z sides of every
host row of a profile must generate the same switch and host configuration,
with NIC labels or `ethN` on the host. Only links whose endpoints cannot be
told apart are rejected, each naming the row.
"""
import base64
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

NC = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = NC / "scripts"
for p in (str(SCRIPTS_DIR), str(Path(__file__).parent)):
    if p not in sys.path:
        sys.path.insert(0, p)

from intake_reader import column_map, header_row  # noqa: E402
from utils import classify_net_profile  # noqa: E402
import isolated_tree  # noqa: E402
import workbook_access as wa  # noqa: E402
from test_storage_l3_l2_split import _author_l2_storage_trunk_on_csl  # noqa: E402

ARCH = "2-8-9-800"
SRC = isolated_tree.shipped_workbook(ARCH)
_PAIRS = [(f"{k} (a)", f"{k} (z)")
          for k in ("system name", "port", "port side", "cable split")]

pytestmark = pytest.mark.skipif(not SRC.exists(),
                                reason=f"no committed default workbook for {ARCH}")


def _endpoint_names(wb):
    """(switch names, host names) from Switch Data `Name` / Host Data `System Name`."""
    found = []
    for sheet, key in (("Switch Data", "name"), ("Host Data", "system name")):
        ws = wb[sheet]
        col = column_map(ws)[key]
        found.append({str(ws.cell(r, col).value).strip()
                      for r in range(header_row(ws) + 1, ws.max_row + 1)
                      if ws.cell(r, col).value})
    return found


def _swap_host_rows(xlsx, profile_re):
    """Swap A and Z of every host-to-switch row whose profile fully matches
    ``profile_re``. Returns the swapped intake row numbers."""
    wb = openpyxl.load_workbook(xlsx)
    switches, hosts = _endpoint_names(wb)
    ws = wb["Wiremap"]
    cols = column_map(ws)
    rows = []
    for r in range(header_row(ws) + 1, ws.max_row + 1):
        prof = str(ws.cell(r, cols["network profile"]).value or "").strip()
        a = ws.cell(r, cols["system name (a)"]).value
        z = ws.cell(r, cols["system name (z)"]).value
        if (not re.fullmatch(profile_re, prof) or a not in hosts or z not in switches
                or classify_net_profile(prof) == "unknown"):
            continue
        for ka, kz in _PAIRS:
            ca, cz = ws.cell(r, cols[ka]), ws.cell(r, cols[kz])
            ca.value, cz.value = cz.value, ca.value
        rows.append(r)
    wb.save(xlsx)
    return rows


def _host_ports_to_eth(xlsx, prefix="eth"):
    """Name the storage hosts' L2 legs ``<prefix>N`` (``ethN`` or a NIC label)."""
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Wiremap"]
    cols = column_map(ws)
    for r in range(header_row(ws) + 1, ws.max_row + 1):
        if str(ws.cell(r, cols["network profile"]).value or "").strip() != "Storage":
            continue
        for name, port in (("system name (a)", "port (a)"), ("system name (z)", "port (z)")):
            if str(ws.cell(r, cols[name]).value or "").startswith("storage-"):
                cell = ws.cell(r, cols[port])
                cell.value = prefix + re.search(r"(\d+)$", str(cell.value)).group(1)
    wb.save(xlsx)


_TS = re.compile(rb"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?")
_B64 = re.compile(rb"[A-Za-z0-9+/]{200,}={0,2}")


def _norm(data):
    def decode(m):
        try:
            return b"<b64:" + _norm(base64.b64decode(m.group(0), validate=True)) + b">"
        except Exception:
            return m.group(0)
    return _TS.sub(b"<ts>", _B64.sub(decode, data))


def _render(tmp_path, name, *mutations):
    root = isolated_tree.context_tree(tmp_path / name)
    xlsx = isolated_tree.seed_site(root, ARCH)
    for mutate in mutations:
        mutate(xlsx)
    for cmd in (["scripts/excel_parser.py", "--arch", ARCH, "--site", "default"],
                ["scripts/topology_generator.py", "generate", "--arch", ARCH, "--site", "default"]):
        r = subprocess.run([sys.executable, *cmd], cwd=root, capture_output=True, text=True)
        assert r.returncode == 0, f"{name}: {cmd[0]} failed\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"
    out = root / "output" / ARCH / "default"
    return {str(p.relative_to(out)): _norm(p.read_bytes())
            for p in sorted(out.rglob("*")) if p.is_file()}


def _undirected_links(blob):
    """Topology JSON with each link's two endpoints in a fixed order. A link is
    undirected; rows that keep their authored orientation (``ext-*`` targets)
    list the endpoints A-first."""
    topo = json.loads(blob)
    topo["content"]["links"] = sorted(
        (sorted(link, key=lambda end: json.dumps(end, sort_keys=True))
         for link in topo["content"]["links"]),
        key=lambda link: json.dumps(link, sort_keys=True))
    return json.dumps(topo, sort_keys=True).encode()


def _assert_same(control, swapped):
    assert control.keys() == swapped.keys(), sorted(control.keys() ^ swapped.keys())
    for k in control:
        if k.startswith("topology/") and k.endswith("-topology.json"):
            control[k], swapped[k] = _undirected_links(control[k]), _undirected_links(swapped[k])
    differ = [k for k in control if control[k] != swapped[k]]
    assert not differ, f"{len(differ)} generated file(s) differ: {differ[:10]}"


@pytest.mark.parametrize("profile_re", [
    r"CPU/In-Band Network",
    r"GPU Rail \d+ Plane \d+",
    r"Support",
    r"Storage Uplink",
    r"OOB / IPMI",
    r".*",
])
def test_reversed_host_rows_generate_identical_config(tmp_path, profile_re):
    rows = []
    swapped = _render(tmp_path, "swapped",
                      lambda x: rows.extend(_swap_host_rows(x, profile_re)))
    assert rows, f"fixture drift: no {profile_re!r} host rows in {SRC.name}"
    _assert_same(_render(tmp_path, "control"), swapped)


@pytest.mark.parametrize("variant", ["nic-label", "ethN"])
def test_reversed_l2_storage_rows_generate_identical_config(tmp_path, variant):
    """The !388 switch-on-side-A storage fixture, with NIC labels and with ethN."""
    prefix = "B3220 SL1 Port " if variant == "nic-label" else "eth"
    base = [_author_l2_storage_trunk_on_csl, lambda x: _host_ports_to_eth(x, prefix)]
    rows = []
    swapped = _render(tmp_path, "swapped", *base,
                      lambda x: rows.extend(_swap_host_rows(x, r"Storage")))
    assert len(rows) == 4
    _assert_same(_render(tmp_path, "control", *base), swapped)


def _validate(xlsx):
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / "validate_excel.py"), str(xlsx)],
                       cwd=NC, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def _link(a, pa, z, pz, prof="CPU/In-Band Network"):
    return {"display in air": "Yes", "system name (a)": a, "port (a)": pa,
            "port side (a)": "NA", "cable split (a)": "NA", "system name (z)": z,
            "port (z)": pz, "port side (z)": "NA", "cable split (z)": "NA",
            "network profile": prof}


@pytest.fixture
def workbook(tmp_path):
    dst = tmp_path / f"{ARCH}.xlsx"
    shutil.copy(SRC, dst)
    return dst


def _add(xlsx, *links):
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Wiremap"]
    first = ws.max_row + 1
    for link in links:
        wa.add_wiremap_row(wb, **link)
    wb.save(xlsx)
    return first


@pytest.mark.parametrize("links, expected", [
    ([_link("su-01-node-01", "eth9", "su-01-node-02", "eth9")],
     r"Row {row}: both endpoints are hosts in Host Data \(su-01-node-01, su-01-node-02\)"),
    ([_link("csl-01", "swp9", "csl-02", "swp9")],
     r"Row {row}: profile 'CPU/In-Band Network' connects a host, but both endpoints are switches"),
    ([_link("su-01-node-01", "swp1", "csl-01", "swp11")],
     r"Row {row}: host su-01-node-01's port is 'swp1', a switch-style name"),
    ([_link("csl-01", "swp11", "su-01-node-01", "swp1")],
     r"Row {row}: host su-01-node-01's port is 'swp1', a switch-style name"),
    ([_link("csl-01", "swp12", "su-01-node-01", "eth9"),
      _link("csl-01", "swp12", "su-01-node-02", "eth9")],
     r"Duplicate switch port: csl-01 swp12 used 2 times — row {row} \(su-01-node-01\); "
     r"row {row1} \(su-01-node-02\)"),
], ids=["both-hosts", "both-switches-host-profile", "swp-host-port",
        "swp-host-port-reversed", "duplicate-switch-port-switch-on-a"])
def test_ambiguous_link_is_rejected_naming_the_row(workbook, links, expected):
    row = _add(workbook, *links)
    rc, out = _validate(workbook)
    assert rc != 0, out[-1500:]
    pattern = expected.format(row=row, row1=row + 1)
    assert any("❌" in ln and re.search(pattern, ln) for ln in out.splitlines()), out[-2500:]


@pytest.mark.parametrize("links", [
    [_link("csl-01", "swp9", "csl-02", "swp9", prof="ISL")],
    [_link("su-01-node-01", None, "csl-01", "swp11")],
], ids=["switch-to-switch-isl", "blank-host-port"])
def test_valid_link_is_accepted(workbook, links):
    row = _add(workbook, *links)
    rc, out = _validate(workbook)
    assert not [ln for ln in out.splitlines() if "❌" in ln and re.search(rf"\b[Rr]ow {row}\b", ln)], out[-2500:]


def test_reversed_isl_rows_are_accepted(workbook):
    wb = openpyxl.load_workbook(workbook)
    ws = wb["Wiremap"]
    cols = column_map(ws)
    for r in range(header_row(ws) + 1, ws.max_row + 1):
        if str(ws.cell(r, cols["network profile"]).value or "").strip() in ("ISL", "N/S Leaf Peer", "OOB Uplink"):
            for ka, kz in _PAIRS:
                ca, cz = ws.cell(r, cols[ka]), ws.cell(r, cols[kz])
                ca.value, cz.value = cz.value, ca.value
    wb.save(workbook)
    rc, out = _validate(workbook)
    assert not re.search(r"both endpoints|switch-style", out), out[-2500:]


def test_unknown_endpoint_on_side_a_warns(workbook):
    row = _add(workbook, _link("storage-09", "eth1", "csl-01", "swp10"))
    rc, out = _validate(workbook)
    assert any("⚠️" in ln and f"Row {row}: System Name (A) 'storage-09' is not listed" in ln
               for ln in out.splitlines()), out[-2500:]
