#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""The declared N/S loopback map is the one the shipped output uses.

ERA-110 / ADR-0118 (Option B): `docs/LOOPBACKS.md` and the
`loopback_allocation.py` docstring used to declare `.101 - .150` as one
OOB-switch band and `.151 - .166` as the "OOB VRF loopback". Every shipped
OOB switch actually sits at `.100 + n` with its OOB-VRF loopback at
`.120 + n`; `.150 + n` is the N/S leaf OOB VRF, indexed by leaf number. The
map now describes what is generated, and these tests keep it that way by
reading the committed `output/` tree — no generate run.
"""
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import loopback_allocation  # noqa: E402
from loopback_allocation import VRF_LOOPBACK_BLOCKS  # noqa: E402

DOC = ROOT / "docs" / "LOOPBACKS.md"
OUTPUT = ROOT / "output"
SITES = sorted(p for p in OUTPUT.glob("*/*") if (p / "inventory" / "host_vars").is_dir())

# (first, last, offset) of every formula row in the N/S table, in order.
DECLARED = [
    (11, 60, 10),     # N/S leaf (core / csl / cl) loopback
    (61, 70, 60),     # N/S spine (cs) loopback
    (71, 100, 70),    # N/S spine OOB-VRF (workbook column only)
    (101, 120, 100),  # OOB switch loopback
    (121, 150, 120),  # OOB switch OOB-VRF loopback
    (151, 166, 150),  # N/S leaf OOB VRF
    (167, 182, 166),  # N/S leaf INBAND VRF
    (183, 198, 182),  # N/S leaf EXIT VRF
    (199, 214, 198),  # N/S leaf STORAGE VRF
    (215, 230, 214),  # N/S leaf GPU VRF
]
LEAF, SPINE, OOB_SW, OOB_SW_VRF = 10, 60, 100, 120
# `.100 + n` reaches oob-switch-01's OOB-VRF (.121) at n = 21.
OOB_SWITCH_CAPACITY = OOB_SW_VRF - OOB_SW

ROW = re.compile(r"^\| `\.(\d+) - \.(\d+)` \| (.*?) \|")
FORMULA = re.compile(r"`\.(\d+) \+ n`")


def _ns_table():
    text = DOC.read_text()
    section = text.split("**N/S fabric**", 1)[1].split("**E/W plane fabric**", 1)[0]
    rows = []
    for line in section.splitlines():
        m = ROW.match(line)
        if m:
            f = FORMULA.search(m.group(3))
            rows.append((int(m.group(1)), int(m.group(2)), int(f.group(1)) if f else None))
    return rows


def _octet(ip):
    return int(str(ip).split("/")[0].rsplit(".", 1)[1])


def _prefix(ip):
    return str(ip).split("/")[0].rsplit(".", 1)[0]


def _index(host):
    return int(host.rsplit("-", 1)[1])


def _host_vars(site):
    for f in sorted((site / "inventory" / "host_vars").glob("*.yml")):
        yield f.stem, yaml.safe_load(f.read_text()) or {}


def test_doc_table_declares_the_generated_rows():
    rows = _ns_table()
    assert [r for r in rows if r[2] is not None] == DECLARED
    assert rows[-1] == (231, 254, None), "the last row must be the spare range"


def test_doc_vrf_rows_match_vrf_loopback_blocks():
    """Every `VRF_LOOPBACK_BLOCKS` base is a declared `.base + n` row."""
    offsets = {r[2] for r in _ns_table()}
    assert set(VRF_LOOPBACK_BLOCKS.values()) <= offsets


def test_docstring_map_declares_the_generated_bands():
    bands = re.findall(r"^\s+\.(\d+)\s+-\s+\.(\d+)\s", loopback_allocation.__doc__, re.M)
    assert [(int(a), int(b)) for a, b in bands] == [
        (1, 10), (11, 60), (61, 70), (71, 100), (101, 120), (121, 150),
        (151, 230), (231, 254),
    ]


def test_sites_found():
    assert len(SITES) >= 16, [s.relative_to(OUTPUT) for s in SITES]


@pytest.mark.parametrize("site", SITES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_shipped_ns_and_oob_loopbacks_follow_declared_map(site):
    offsets = {r[2] for r in _ns_table()}
    assert {LEAF, SPINE, OOB_SW, OOB_SW_VRF} <= offsets
    oob = []
    for host, hv in _host_vars(site):
        role = host.rsplit("-", 1)[0]
        if role in ("core", "csl", "cl"):
            n = _index(host)
            assert _octet(hv["lo_ip"]) == LEAF + n, host
            for vrf, ip in (hv.get("vrf_loopbacks") or {}).items():
                if _prefix(ip) == _prefix(hv["lo_ip"]):
                    assert _octet(ip) == VRF_LOOPBACK_BLOCKS[vrf] + n, (host, vrf, ip)
        elif role == "cs":
            assert _octet(hv["lo_ip"]) == SPINE + _index(host), host
        elif "oob_vrf_loopback" in hv:
            oob.append((host, _octet(hv["lo_ip"]), _octet(hv["oob_vrf_loopback"])))
    assert oob, "every shipped site has OOB switches"
    for host, lo, vrf in oob:
        assert vrf == lo - OOB_SW + OOB_SW_VRF, (host, lo, vrf)
    assert sorted(lo for _, lo, _ in oob) == list(range(OOB_SW + 1, OOB_SW + 1 + len(oob)))


def test_doc_states_the_largest_shipped_oob_switch_count():
    """ADR-0118 (b): the margin quoted in the doc is measured, not remembered."""
    counts = {
        f"{s.parent.name}/{s.name}": sum("oob_vrf_loopback" in hv for _, hv in _host_vars(s))
        for s in SITES
    }
    largest = max(counts.values())
    m = re.search(r"largest shipped fabric[^.]*? has (\d+) OOB switches", DOC.read_text())
    assert m, "docs/LOOPBACKS.md must state the largest shipped OOB-switch count"
    assert int(m.group(1)) == largest, counts
    assert largest < OOB_SWITCH_CAPACITY


def test_doc_states_the_spare_oob_switch_margin():
    """ADR-0118 (b): capacity minus the largest shipped count, as written in the doc."""
    text = DOC.read_text()
    cap = re.search(r"OOB-switch capacity is (\d+)", text)
    assert cap and int(cap.group(1)) == OOB_SWITCH_CAPACITY
    largest = max(
        sum("oob_vrf_loopback" in hv for _, hv in _host_vars(s)) for s in SITES
    )
    spare = re.search(r"has \d+ OOB switches, so (\w+) more fit", text)
    assert spare, "docs/LOOPBACKS.md must state how many more OOB switches fit"
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
    stated = words.get(spare.group(1).lower()) or int(spare.group(1))
    assert stated == OOB_SWITCH_CAPACITY - largest, (stated, largest)


EXAMPLE_ROW = re.compile(r"^\| ((?:core|gsl-plane\d)-\d+) \|(.*)\|\s*$")
EXAMPLE_BASE_ASN = 4260394788


def _example_table():
    """{switch: {column: cell}} for the example `Loopbacks & ASNs` sheet in the doc."""
    text = DOC.read_text().split("## Computed defaults", 1)[0]
    header = ["Default", "OOB", "INBAND", "EXIT", "GPU", "STORAGE", "ASN"]
    assert "| Switch | " + " | ".join(header) + " |" in text
    rows = {}
    for line in text.splitlines():
        m = EXAMPLE_ROW.match(line)
        if m:
            cells = [c.strip() for c in m.group(2).split("|")]
            rows[m.group(1)] = dict(zip(header, cells))
    return rows


def _computed_example(tmp_path, switches):
    """Run the parser with every Loopbacks cell blank and read back host_vars."""
    from excel_parser import generate_host_vars

    def node(name):
        category = name.rsplit("-", 1)[0]
        return {"name": name, "role": name, "category": category,
                "index": _index(name), "mgmt_ip": "", "status": "Active"}

    vlans = [{"id": vid, "name": vrf.lower(), "subnet": f"192.168.{vid - 800}.0/24",
              "gateway": f"192.168.{vid - 800}.1", "vni": vid + 4000, "vrf": vrf}
             for vid, vrf in ((900, "OOB"), (901, "INBAND"), (902, "STORAGE"), (910, "GPU"))]
    generate_host_vars([node(s) for s in switches], vlans, tmp_path, "2-8-9-800",
                       {"architecture": "2-8-9-800", "bgp_asn": EXAMPLE_BASE_ASN})
    return {p.stem: yaml.safe_load(p.read_text()) or {}
            for p in (tmp_path / "host_vars").glob("*.yml")}


def test_example_loopbacks_sheet_is_what_blank_cells_compute(tmp_path):
    """The doc says its example values are what the parser computes for blank cells."""
    import asn_allocation

    example = _example_table()
    assert any(s.startswith("core-") for s in example)
    assert any(s.startswith("gsl-") for s in example)
    computed = _computed_example(tmp_path, sorted(example))
    for switch, cells in example.items():
        hv = computed[switch]
        vrfs = hv.get("vrf_loopbacks") or {}
        expected = {
            "Default": hv.get("lo_ip"),
            "OOB": vrfs.get("OOB"),
            "INBAND": vrfs.get("INBAND"),
            "EXIT": vrfs.get("EXIT"),
            "GPU": vrfs.get("GPU") or hv.get("vrf_gpu_loopback"),
            "STORAGE": vrfs.get("STORAGE"),
            # A converged core carries no per-host ASN; the tier shares the base.
            "ASN": hv.get("asn") or hv.get("bgp_asn")
                   or asn_allocation.converged_core_asn(EXAMPLE_BASE_ASN),
        }
        stated = {col: (v or None) for col, v in cells.items()}
        got = {col: (str(v) if v is not None else None) for col, v in expected.items()}
        assert stated == got, switch
