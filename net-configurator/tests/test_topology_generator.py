# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Tests for the ERA topology generator.

Tests parse_wiremap_excel(), parse_swp_port(), TopologyGenerator, MAC generation
consistency, duplicate endpoint detection, and output JSON structure using
in-memory openpyxl workbooks written to tmp_path.
"""
import json
import re
import sys
from pathlib import Path

import openpyxl
import pytest

# Add scripts/ to path so we can import the modules
SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

sys.path.insert(0, str(Path(__file__).parent))
from _shadow_stub import write_hasher, write_history, write_shadow  # noqa: E402
from utils import generate_mac, reset_mac_registry
from topology_generator import (
    parse_swp_port,
    parse_wiremap_excel,
    parse_air_only_sheet,
    parse_version_image_map,
    parse_switch_versions,
    TopologyGenerator,
    WiremapRow,
    SWITCH_MODELS,
    SERVER_OS,
    NODE_DEFAULTS,
)


@pytest.fixture(autouse=True)
def _reset_mac_reg():
    """Reset MAC registry between tests to avoid cross-test collision errors."""
    reset_mac_registry()
    yield
    reset_mac_registry()


# ---------------------------------------------------------------------------
# Helper: build minimal Excel files on disk (TopologyGenerator needs file paths)
# ---------------------------------------------------------------------------

def _build_wiremap_workbook(rows=None, settings=None, air_only_rows=None,
                            image_map_rows=None):
    """Create an openpyxl Workbook with Wire Map (and optionally Air_Only/Settings)."""
    wb = openpyxl.Workbook()
    if image_map_rows is None:
        image_map_rows = [("5.18.0", "cumulus-vx-5.18.0")]

    # Remove default sheet
    wb.remove(wb.active)

    # Settings sheet
    ws_settings = wb.create_sheet("Settings")
    settings = list(settings or [])
    if not any(str(key).strip().lower() == "switch function"
               for key, _ in settings):
        settings.extend([
            ("VERSIONS", None),
            ("Switch Function", "Cumulus Version"),
            ("core", "5.18.0"),
            ("oob-switch", "5.18.0"),
        ])
    for key, value in settings:
        ws_settings.append([key, value])

    # Wire Map sheet with 13 columns
    ws = wb.create_sheet("Wire Map")
    header = [
        "Display in Air", "System Role", "System Name", "NIC/Port",
        "Speed", "Description", "Network Profile",
        "Disabled by Neighbor", "Speed2", "Description2",
        "Switch Role", "Switch Name", "Switch Port",
    ]
    ws.append(header)
    if rows:
        for row in rows:
            padded = list(row) + [None] * (13 - len(row))
            ws.append(padded[:13])

    # Air_Only sheet (optional, new format)
    if air_only_rows is not None or image_map_rows is not None:
        ws_air = wb.create_sheet("Air_Only")
        air_header = [
            "Display in Air", "System Role", "System Name", "NIC/Port",
            "Network Profile", "Switch Role", "Switch Name", "Switch Port",
        ]
        ws_air.append(air_header)
        for row in air_only_rows or []:
            padded = list(row) + [None] * (8 - len(row))
            ws_air.append(padded[:8])
        if image_map_rows is not None:
            ws_air.append([None] * 8)
            ws_air.append(["Friendly Version", "Air Image"])
            for row in image_map_rows:
                padded = list(row) + [None] * (8 - len(row))
                ws_air.append(padded[:8])

    return wb


def _write_workbook(wb, tmp_path, arch="2-8-5-200"):
    """Write a workbook to the expected path for TopologyGenerator."""
    input_dir = tmp_path / "input" / arch / "default"
    input_dir.mkdir(parents=True, exist_ok=True)
    excel_path = input_dir / f"{arch}.xlsx"
    wb.save(str(excel_path))
    return excel_path


# ---------------------------------------------------------------------------
# parse_swp_port
# ---------------------------------------------------------------------------

class TestParseSwpPort:
    """Tests for parse_swp_port() which extracts port numbers."""

    def test_simple_port(self):
        assert parse_swp_port("swp49") == (49, None)

    def test_subport(self):
        assert parse_swp_port("swp49s3") == (49, 3)

    def test_bare_number(self):
        assert parse_swp_port("50") == (50, None)

    def test_invalid_string(self):
        assert parse_swp_port("eth0") is None

    def test_empty_string(self):
        assert parse_swp_port("") is None

    def test_port_with_prefix_noise(self):
        """Strings that don't match the pattern return None."""
        assert parse_swp_port("bond1s0") is None

    def test_zero_port(self):
        assert parse_swp_port("swp0") == (0, None)


# ---------------------------------------------------------------------------
# parse_wiremap_excel (file-based)
# ---------------------------------------------------------------------------

class TestParseWiremapExcel:
    """Tests for parse_wiremap_excel() which reads Wire Map from an xlsx file."""

    def test_empty_wiremap(self, tmp_path):
        """Wire Map with only header returns empty list."""
        wb = _build_wiremap_workbook()
        path = _write_workbook(wb, tmp_path)
        result = parse_wiremap_excel(path)
        assert result == []

    def test_valid_rows(self, tmp_path):
        """Data rows are parsed into WiremapRow objects."""
        wb = _build_wiremap_workbook(rows=[
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ])
        path = _write_workbook(wb, tmp_path)

        result = parse_wiremap_excel(path)
        assert len(result) == 1
        assert isinstance(result[0], WiremapRow)
        assert result[0].system_role == "su-01-node-01"
        assert result[0].switch_port == "swp1s0"
        assert result[0].display_in_air is True

    def test_missing_wiremap_sheet_raises(self, tmp_path):
        """Workbook without Wire Map sheet raises ValueError."""
        wb = openpyxl.Workbook()
        wb.active.title = "Not Wire Map"
        path = tmp_path / "test.xlsx"
        wb.save(str(path))

        with pytest.raises(ValueError, match="Wire Map"):
            parse_wiremap_excel(path)

    def test_skip_empty_system_role(self, tmp_path):
        """Rows with empty System Role are skipped."""
        wb = _build_wiremap_workbook(rows=[
            ["Yes", "", "", "NIC1", None, None, "CPU", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ])
        path = _write_workbook(wb, tmp_path)

        result = parse_wiremap_excel(path)
        assert result == []


# ---------------------------------------------------------------------------
# parse_air_only_sheet
# ---------------------------------------------------------------------------

class TestParseAirOnlySheet:
    """Tests for parse_air_only_sheet() which reads the Air_Only sheet."""

    def test_no_air_only_sheet(self):
        """Workbook without Air_Only returns empty list."""
        wb = openpyxl.Workbook()
        result = parse_air_only_sheet(wb)
        assert result == []

    def test_valid_air_only_rows(self):
        """Air_Only rows are correctly parsed."""
        wb = openpyxl.Workbook()
        ws = wb.create_sheet("Air_Only")
        ws.append(["Display in Air", "System Role", "System Name", "NIC/Port",
                    "Network Profile", "Switch Role", "Switch Name", "Switch Port"])
        ws.append(["Yes", "dhcp-oob", "dhcp-oob", "eth1",
                    "Air - Management", "oob-switch-01", "oob-switch-01", "swp44"])

        result = parse_air_only_sheet(wb)
        assert len(result) == 1
        assert result[0].system_role == "dhcp-oob"
        assert result[0].switch_port == "swp44"
        assert result[0].display_in_air is True


# ---------------------------------------------------------------------------
# parse_version_image_map
# ---------------------------------------------------------------------------

class TestParseVersionImageMap:
    """Tests for parse_version_image_map() from Air_Only sheet."""

    def test_no_air_only_sheet(self):
        """Workbook without Air_Only returns empty dict."""
        wb = openpyxl.Workbook()
        result = parse_version_image_map(wb)
        assert result == {}

    def test_valid_version_map(self):
        """Version table is correctly parsed."""
        wb = openpyxl.Workbook()
        ws = wb.create_sheet("Air_Only")
        # Some data rows first (8+ columns, will be skipped by the version parser
        # because col1 won't be 'Friendly Version')
        ws.append(["Display in Air", "System Role", "System Name", "NIC/Port",
                    "Network Profile", "Switch Role", "Switch Name", "Switch Port"])
        ws.append(["Yes", "dhcp-oob", "dhcp-oob", "eth1",
                    "Air - Management", "oob-switch-01", "oob-switch-01", "swp44"])
        # Version table
        ws.append(["Friendly Version", "Air Image Name"])
        ws.append(["5.16.1", "cumulus-linux-vx-amd64-5.16.1.0008.qcow2"])
        ws.append(["5.15.1", "cumulus-linux-vx-amd64-5.15.1.qcow2"])

        result = parse_version_image_map(wb)
        assert result["5.16.1"] == "cumulus-linux-vx-amd64-5.16.1.0008.qcow2"
        assert result["5.15.1"] == "cumulus-linux-vx-amd64-5.15.1.qcow2"


# ---------------------------------------------------------------------------
# parse_switch_versions
# ---------------------------------------------------------------------------

class TestParseSwitchVersions:
    """Tests for parse_switch_versions() from Settings sheet."""

    def test_no_settings_sheet(self):
        """Workbook without Settings returns empty dict."""
        wb = openpyxl.Workbook()
        wb.active.title = "Other"
        result = parse_switch_versions(wb)
        assert result == {}

    def test_valid_versions(self):
        wb = openpyxl.Workbook()
        ws = wb.create_sheet("Settings")
        ws.append(["Switch Function", "Cumulus Version"])
        ws.append(["core", "5.16.1"])
        ws.append(["oob", "5.15.1"])

        result = parse_switch_versions(wb)
        assert result == {"core": "5.16.1", "oob": "5.15.1"}


# ---------------------------------------------------------------------------
# TopologyGenerator — integration with tmp_path Excel files
# ---------------------------------------------------------------------------

class TestTopologyGenerator:
    """Tests for the TopologyGenerator class."""

    def _make_minimal_topology(self, tmp_path, wiremap_rows, settings=None,
                               air_only_rows=None, image_map_rows=None,
                               arch="2-8-5-200"):
        """Helper: write workbook and instantiate TopologyGenerator."""
        wb = _build_wiremap_workbook(
            rows=wiremap_rows,
            settings=settings,
            air_only_rows=air_only_rows,
            image_map_rows=image_map_rows,
        )
        path = _write_workbook(wb, tmp_path, arch=arch)
        return TopologyGenerator(path, arch)

    def test_empty_topology(self, tmp_path):
        """Empty wiremap produces topology with no nodes or links."""
        gen = self._make_minimal_topology(tmp_path, [])
        topo = gen.generate()

        assert "content" in topo
        assert "nodes" in topo["content"]
        assert "links" in topo["content"]
        assert topo["content"]["oob"] is False

    def test_basic_node_creation(self, tmp_path):
        """Nodes from wiremap are created in the topology."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        nodes = topo["content"]["nodes"]
        assert "su-01-node-01" in nodes
        assert "core-01" in nodes

    def test_node_os_assignment(self, tmp_path):
        """Switches get Cumulus OS, servers get Ubuntu OS."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        nodes = topo["content"]["nodes"]
        assert nodes["core-01"]["os"] == "cumulus-vx-5.18.0"
        assert nodes["su-01-node-01"]["os"] == SERVER_OS

    def test_switches_only_drops_servers_keeps_ports(self, tmp_path):
        """switches_only: server VMs are removed, but each server-facing switch
        port survives as an `unconnected` stub so the switch config still
        references an existing interface (Air rolls back the apply otherwise)."""
        rows = [
            # a server on core-01:swp1s0
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        wb = _build_wiremap_workbook(rows=rows)
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        gen = TopologyGenerator(path, "2-8-5-200", "default", switches_only=True)
        topo = gen.generate()

        nodes = topo["content"]["nodes"]
        # server VM dropped, switch kept
        assert "su-01-node-01" not in nodes
        assert "core-01" in nodes
        # server-facing port preserved as an unconnected stub
        links = topo["content"]["links"]
        port_present = any(
            isinstance(l, list)
            and any(isinstance(e, dict) and e.get("node") == "core-01"
                    and e.get("interface") == "swp1s0" for e in l)
            for l in links
        )
        assert port_present, "core-01:swp1s0 must remain so the switch config applies"
        # no link should reference the dropped server
        assert not any(
            isinstance(l, list)
            and any(isinstance(e, dict) and e.get("node") == "su-01-node-01" for e in l)
            for l in links
        )

    def test_switches_only_default_off(self, tmp_path):
        """Without switches_only, servers are retained (regression guard)."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()
        assert "su-01-node-01" in topo["content"]["nodes"]

    def test_link_creation(self, tmp_path):
        """Links are created from wiremap connections."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        links = topo["content"]["links"]
        # Should have at least one connected link plus unconnected stubs
        connected_links = [l for l in links if isinstance(l[1], dict)]
        assert len(connected_links) >= 1

        # Check the connected link endpoints
        link = connected_links[0]
        node_names = {link[0]["node"], link[1]["node"]}
        assert node_names == {"su-01-node-01", "core-01"}

    def test_display_in_air_no_skipped(self, tmp_path):
        """Rows with Display in Air = No do not create their specific nodes.

        Note: air-oob-switch and infra nodes (dhcp-oob, oob-server-01) may still
        be injected by _inject_air_oob_switch(), but wiremap-derived nodes should
        not appear.
        """
        rows = [
            ["No", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        nodes = topo["content"]["nodes"]
        # The wiremap nodes should NOT be present
        assert "su-01-node-01" not in nodes
        assert "core-01" not in nodes

    def test_duplicate_endpoints_deduped(self, tmp_path):
        """Duplicate (node, interface) pairs keep only the first occurrence."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
            # Same switch port, different system — this should be deduped
            ["Yes", "su-01-node-02", "su-01-node-02", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        # core-01:swp1s0 should only appear in one connected link
        connected_links = [l for l in topo["content"]["links"] if isinstance(l[1], dict)]
        core_swp1s0_count = sum(
            1 for link in connected_links
            for ep in [link[0], link[1]]
            if ep["node"] == "core-01" and ep["interface"] == "swp1s0"
        )
        assert core_swp1s0_count == 1

    def test_outbound_link(self, tmp_path):
        """Rows with switch_role 'outbound' create outbound links."""
        rows = [
            ["Yes", "dhcp-oob", "dhcp-oob", "eth0", None, None,
             "outbound", None, None, None,
             "outbound", "", ""],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        outbound_links = [l for l in topo["content"]["links"]
                          if isinstance(l[1], str) and l[1] == "outbound"]
        assert len(outbound_links) >= 1
        assert outbound_links[0][0]["node"] == "dhcp-oob"

    def test_mac_in_links(self, tmp_path):
        """Link endpoints include deterministic MAC addresses."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        connected_links = [l for l in topo["content"]["links"] if isinstance(l[1], dict)]
        assert len(connected_links) >= 1
        for ep in [connected_links[0][0], connected_links[0][1]]:
            assert "mac" in ep
            assert re.match(r'^48:b0:2d:[0-9a-f]{2}:[0-9a-f]{2}:[0-9a-f]{2}$', ep["mac"])

    def test_topology_json_structure(self, tmp_path):
        """Generated topology has all required top-level keys."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        # Top-level structure
        assert topo["format"] == "JSON"
        assert "title" in topo
        assert "content" in topo
        assert topo["ztp"] is None

        # Content structure
        content = topo["content"]
        assert "nodes" in content
        assert "links" in content
        assert content["oob"] is False

    def test_node_structure(self, tmp_path):
        """Each node has all required fields."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        node = topo["content"]["nodes"]["core-01"]
        required_fields = ["cpu", "memory", "storage", "positioning", "os",
                           "features", "pxehost", "secureboot", "oob",
                           "emulation_type", "network_pci"]
        for field in required_fields:
            assert field in node, f"Missing field: {field}"
        assert isinstance(node["positioning"], dict)
        assert "x" in node["positioning"]
        assert "y" in node["positioning"]

    def test_unconnected_stubs_generated(self, tmp_path):
        """Switches get unconnected stubs for ports without connections."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        unconnected_links = [l for l in topo["content"]["links"]
                             if isinstance(l[1], str) and l[1] == "unconnected"]
        # core-01 is SN5610 with 64 ports — most should be unconnected
        assert len(unconnected_links) > 0

    def test_write_to_file(self, tmp_path):
        """TopologyGenerator.write() creates a valid JSON file."""
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)

        output_path = tmp_path / "output" / "topology.json"
        gen.write(output_path)

        assert output_path.exists()
        with open(output_path) as f:
            data = json.load(f)
        assert data["format"] == "JSON"

    def test_invalid_hostname_skipped(self, tmp_path):
        """Rows with invalid hostnames (spaces) are not included."""
        rows = [
            ["Yes", "SPARE ISL", "SPARE ISL", "swp60", None, None,
             "ISL", None, None, None,
             "core-02", "core-02", "swp60"],
        ]
        gen = self._make_minimal_topology(tmp_path, rows)
        topo = gen.generate()

        nodes = topo["content"]["nodes"]
        assert "SPARE ISL" not in nodes


# ---------------------------------------------------------------------------
# L3 OOB injection (oob_uplink_mode = l3)
# ---------------------------------------------------------------------------

class TestL3OobInjection:
    """Tests for _inject_l3_oob_nodes — the L3-OOB Air topology path.

    Design doc: ADR-0067
    """

    def _l3_wiremap(self):
        """Minimal Wire Map with the anchor nodes the L3 path needs."""
        return [
            # A compute node connecting to core-01 (gives us a core node)
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
            # A server eth0 landing on oob-switch-01 (gives us the oob node)
            ["Yes", "su-01-node-01", "su-01-node-01", "eth0", None, None,
             "OOB Management", None, None, None,
             "oob-switch-01", "oob-switch-01", "swp1"],
            # cust-net-edge-01 and -02 link to cores (BGP EXIT VRF uplinks)
            ["Yes", "cust-net-edge-01", "cust-net-edge-01", "swp61", None, None,
             "ESL Uplink", None, None, None,
             "core-01", "core-01", "swp64s0"],
            ["Yes", "cust-net-edge-02", "cust-net-edge-02", "swp61", None, None,
             "ESL Uplink", None, None, None,
             "core-02", "core-02", "swp64s0"],
        ]

    def test_l3_mode_injects_three_ubuntu_nodes(self, tmp_path):
        """L3 mode produces external-conn, external-dhcp, utility."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        nodes = topo["content"]["nodes"]
        assert "external-conn" in nodes
        assert "external-dhcp" in nodes
        assert "utility" in nodes

    def test_l3_mode_does_not_inject_l2_infra(self, tmp_path):
        """L3 mode skips air-oob-switch / dhcp-oob / oob-server-01."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        nodes = topo["content"]["nodes"]
        assert "air-oob-switch" not in nodes
        assert "dhcp-oob" not in nodes
        assert "oob-server-01" not in nodes

    def test_l3_mode_external_conn_wired_to_edge(self, tmp_path):
        """external-conn:eth1 lands on a cust-net-edge-01 port (dynamically allocated after switch eth0s)."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        links = topo["content"]["links"]
        found = False
        for link in links:
            if not (isinstance(link[0], dict) and isinstance(link[1], dict)):
                continue
            endpoints = {(e["node"], e["interface"]) for e in link}
            ext_match = any(n == "external-conn" and i == "eth1" for n, i in endpoints)
            edge_match = any(n == "cust-net-edge-01" for n, _ in endpoints)
            if ext_match and edge_match:
                found = True
                break
        assert found, "external-conn:eth1 should link to cust-net-edge-01"

    def test_l3_mode_external_dhcp_wired_to_edge(self, tmp_path):
        """external-dhcp:eth1 lands on a cust-net-edge-01 port (dynamically allocated after switch eth0s)."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        links = topo["content"]["links"]
        found = False
        for link in links:
            if not (isinstance(link[0], dict) and isinstance(link[1], dict)):
                continue
            endpoints = {(e["node"], e["interface"]) for e in link}
            ext_match = any(n == "external-dhcp" and i == "eth1" for n, i in endpoints)
            edge_match = any(n == "cust-net-edge-01" for n, _ in endpoints)
            if ext_match and edge_match:
                found = True
                break
        assert found, "external-dhcp:eth1 should link to cust-net-edge-01"

    def test_l3_mode_switch_eth0s_on_edge_no_port_collision(self, tmp_path):
        """Every cluster-switch eth0 lands on SOME edge, with no duplicate ports.

        Deliberately not pinned to cust-net-edge-01: the hub is charged its
        infra reserve during balancing, so eth0s prefer the spokes and a small
        fabric may put none on the hub at all. What must hold is that every
        switch is on the spanned air-mgmt L2 and no edge port is double-booked.
        """
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        links = topo["content"]["links"]
        ports_by_edge = {}
        sw_names_any_edge = set()
        for link in links:
            if not (isinstance(link[0], dict) and isinstance(link[1], dict)):
                continue
            for sw_ep, edge_ep in ((link[0], link[1]), (link[1], link[0])):
                if not str(edge_ep.get("node", "")).startswith("cust-net-edge"):
                    continue
                ports_by_edge.setdefault(edge_ep["node"], []).append(
                    edge_ep["interface"]
                )
                if sw_ep.get("interface") == "eth0":
                    sw_names_any_edge.add(sw_ep["node"])
        assert {"core-01", "oob-switch-01"} <= sw_names_any_edge, (
            f"cluster switch eth0s missing from every edge: {sw_names_any_edge}"
        )
        # No duplicate ports on ANY edge -- Air rejects the whole topology.
        for edge, ports in sorted(ports_by_edge.items()):
            assert len(ports) == len(set(ports)), \
                f"duplicate ports on {edge}: {ports}"

    def test_l3_mode_utility_eth1_on_oob_switch_01(self, tmp_path):
        """utility:eth1 lands on oob-switch-01 (eth0 is reserved for outbound)."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        links = topo["content"]["links"]
        found = False
        for link in links:
            if not (isinstance(link[0], dict) and isinstance(link[1], dict)):
                continue
            endpoints = {(e["node"], e["interface"]) for e in link}
            for (n, i) in endpoints:
                if n == "utility" and i == "eth1":
                    other = next(((nn, ii) for nn, ii in endpoints if nn != "utility"), None)
                    if other and other[0] == "oob-switch-01":
                        found = True
                        break
        assert found, "utility:eth1 should link to oob-switch-01"

    def test_l3_mode_utility_eth0_outbound(self, tmp_path):
        """utility:eth0 → outbound (so Air can expose SSH/HTTP services)."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        links = topo["content"]["links"]
        outbound_nodes = set()
        for link in links:
            if isinstance(link[0], dict) and link[1] == "outbound":
                if link[0].get("interface") == "eth0":
                    outbound_nodes.add(link[0]["node"])
        assert "utility" in outbound_nodes

    def test_l3_mode_ubuntu_nodes_have_outbound_eth0(self, tmp_path):
        """external-conn and external-dhcp each have eth0 → outbound."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        links = topo["content"]["links"]
        outbound_nodes = set()
        for link in links:
            if isinstance(link[0], dict) and link[1] == "outbound":
                if link[0].get("interface") == "eth0":
                    outbound_nodes.add(link[0]["node"])
        assert "external-conn" in outbound_nodes
        assert "external-dhcp" in outbound_nodes

    def test_l3_mode_metadata_emitted(self, tmp_path):
        """Topology JSON includes _oob_uplink_mode and _l3_oob metadata."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        assert topo["_oob_uplink_mode"] == "l3"
        meta = topo["_l3_oob"]
        assert meta["jump_host"] == "utility"
        assert meta["nat_host"] == "external-conn"
        assert meta["dhcp_relay_server"] == "external-dhcp"
        assert meta["edge_switch"] == "cust-net-edge-01"

    def test_default_mode_is_l2(self, tmp_path):
        """No oob_uplink_mode setting → L2 mode (existing behavior)."""
        wb = _build_wiremap_workbook(rows=self._l3_wiremap(), settings=None)
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        assert topo["_oob_uplink_mode"] == "l2"
        assert "air-oob-switch" in topo["content"]["nodes"]
        assert "external-conn" not in topo["content"]["nodes"]

    def test_l2_mode_explicit(self, tmp_path):
        """Explicit oob_uplink_mode=l2 → L2 mode (unchanged behavior)."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "l2")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        assert topo["_oob_uplink_mode"] == "l2"
        assert "air-oob-switch" in topo["content"]["nodes"]
        assert "external-conn" not in topo["content"]["nodes"]

    def test_case_and_whitespace_normalised_like_parser(self, tmp_path):
        """' L3 ' is L3 for the topology exactly as it is for the parser."""
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", " L3 ")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        assert topo["_oob_uplink_mode"] == "l3"
        assert "external-conn" in topo["content"]["nodes"]

    def test_unknown_mode_falls_back_to_l2_with_warning(self, tmp_path, capsys):
        """GitLab #71: a typo must not leak into `_oob_uplink_mode`.

        The parser already rejected unknown values and fell back to l2; the
        generator recorded the raw string, so the inventory was L2 while the
        topology was neither. Both now share utils.normalize_oob_uplink_mode.
        """
        wb = _build_wiremap_workbook(
            rows=self._l3_wiremap(),
            settings=[("oob_uplink_mode", "LAYER3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        assert topo["_oob_uplink_mode"] == "l2"
        assert "air-oob-switch" in topo["content"]["nodes"]
        assert "external-conn" not in topo["content"]["nodes"]
        assert "LAYER3" in capsys.readouterr().out

    def test_l3_mode_auto_creates_edge_when_missing(self, tmp_path):
        """L3 mode with no cust-net-edge-01 in wiremap → auto-creates it."""
        # Wiremap with cores and oob-switch but NO cust-net-edge
        rows = [
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
            ["Yes", "su-01-node-01", "su-01-node-01", "eth0", None, None,
             "OOB Management", None, None, None,
             "oob-switch-01", "oob-switch-01", "swp1"],
        ]
        wb = _build_wiremap_workbook(
            rows=rows,
            settings=[("oob_uplink_mode", "l3")],
        )
        path = _write_workbook(wb, tmp_path, arch="2-8-5-200")
        topo = TopologyGenerator(path, "2-8-5-200").generate()

        nodes = topo["content"]["nodes"]
        # cust-net-edge-01 auto-created, L3 trio injected
        assert "cust-net-edge-01" in nodes
        assert "external-conn" in nodes
        assert "external-dhcp" in nodes
        assert "utility" in nodes


# ---------------------------------------------------------------------------
# MAC consistency between topology_generator and excel_parser
# ---------------------------------------------------------------------------

class TestMacConsistency:
    """Verify MACs are deterministic and consistent across generators."""

    def test_mac_format(self):
        """All MACs start with 48:b0:2d: prefix."""
        mac = generate_mac("core-01", "swp1")
        assert mac.startswith("48:b0:2d:")

    def test_mac_deterministic(self):
        """Same inputs produce same MAC."""
        mac1 = generate_mac("core-01", "swp1")
        reset_mac_registry()
        mac2 = generate_mac("core-01", "swp1")
        assert mac1 == mac2

    def test_mac_unique_per_interface(self):
        """Different interfaces produce different MACs."""
        mac1 = generate_mac("core-01", "swp1")
        mac2 = generate_mac("core-01", "swp2")
        assert mac1 != mac2

    def test_mac_unique_per_node(self):
        """Different nodes produce different MACs."""
        mac1 = generate_mac("core-01", "eth0")
        mac2 = generate_mac("core-02", "eth0")
        assert mac1 != mac2


# ---------------------------------------------------------------------------
# NODE_DEFAULTS and SWITCH_MODELS constants
# ---------------------------------------------------------------------------

class TestConstants:
    """Verify topology generator constants are well-formed."""

    def test_switch_models_have_required_keys(self):
        for role, model in SWITCH_MODELS.items():
            assert "model" in model
            assert "ports" in model
            assert isinstance(model["ports"], int)
            assert model["ports"] > 0

    def test_node_defaults_have_required_keys(self):
        for role, defaults in NODE_DEFAULTS.items():
            assert "cpu" in defaults
            assert "memory" in defaults
            assert "storage" in defaults
            assert defaults["cpu"] > 0
            assert defaults["memory"] > 0

    def test_core_switch_is_sn5610(self):
        assert SWITCH_MODELS["core"]["model"] == "SN5610"
        assert SWITCH_MODELS["core"]["ports"] == 64

    def test_oob_switch_is_sn2201(self):
        assert SWITCH_MODELS["oob"]["model"] == "SN2201"
        assert SWITCH_MODELS["oob"]["ports"] == 48


# ---------------------------------------------------------------------------
# WiremapRow.enabled flag — agent-found C1/C3 regression coverage
# ---------------------------------------------------------------------------

class TestWiremapRowEnabled:
    """Tests for the `enabled` flag that retains disabled-node rows.

    The flag was added (after the Enabled=No filter regression) so that:
      - _build_nodes / _build_connected_links skip disabled rows (no phantom VM)
      - _analyze_breakouts and _build_unconnected_stubs see them
        (so the switch's subports still emit as stubs)
      - TopologyValidator honors the flag too (no false "Missing node")
    """

    def _wiremap_with_disabled_nodes(self):
        """Build a wiremap where su-01-node-01 is implicitly enabled (no Nodes
        entry, so not in disabled_names — survives) and another row that we'll
        mark disabled-equivalent by NOT including it in Nodes sheet at all.
        Disabled nodes are detected via parse_nodes — we simulate disabled by
        not adding entries here; the parser uses status="Disabled"."""
        # 2 cores + 4 OOB switches + some compute, mixed Enabled status
        rows = [
            # Active compute → topology should emit
            ["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp1s0"],
            # Disabled compute → MUST keep the switch port info (for breakout)
            # but skip the node itself in build_nodes
            ["Yes", "su-02-node-01", "su-02-node-01", "NIC1_P1", None, None,
             "CPU/In-Band Network", None, None, None,
             "core-01", "core-01", "swp2s0"],
        ]
        return rows

    def test_enabled_default_true(self):
        """WiremapRow.enabled defaults to True for fresh row construction."""
        r = WiremapRow(
            display_in_air=True, system_role="core", system_name="core-01",
            nic_port="swp1s0", net_profile="", switch_role="core",
            switch_name="core-01", switch_port="swp1s0",
        )
        assert r.enabled is True

    def test_enabled_can_be_false(self):
        """Constructing with enabled=False is allowed and tracked."""
        r = WiremapRow(
            display_in_air=True, system_role="compute", system_name="su-02-node-01",
            nic_port="NIC1_P1", net_profile="", switch_role="core",
            switch_name="core-01", switch_port="swp2s0", enabled=False,
        )
        assert r.enabled is False

    def test_parse_wiremap_marks_disabled_rows(self, tmp_path):
        """When the Nodes tab has Enabled=No, the parser still emits the row
        but with enabled=False (keeps switch_port for breakout analysis)."""
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        # Settings
        wb.create_sheet("Settings")
        # Nodes: su-02-node-01 is Enabled=No
        ws_nodes = wb.create_sheet("Nodes")
        ws_nodes.append(["Function", "Name", "MAC", "Mgmt IP", "Prefix", "Gateway", "ZTP", "Enabled"])
        ws_nodes.append(["gpu", "su-01-node-01", "", "192.168.200.10", "24", "192.168.200.1", "Yes", "Yes"])
        ws_nodes.append(["gpu", "su-02-node-01", "", "192.168.200.20", "24", "192.168.200.1", "Yes", "No"])
        # Wire Map: both nodes have rows
        ws_wm = wb.create_sheet("Wire Map")
        ws_wm.append([
            "Display in Air", "System Role", "System Name", "NIC/Port",
            "Speed", "Description", "Network Profile",
            "Disabled by Neighbor", "Speed2", "Description2",
            "Switch Role", "Switch Name", "Switch Port",
        ])
        ws_wm.append(["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
                      "CPU/In-Band Network", None, None, None,
                      "core-01", "core-01", "swp1s0"])
        ws_wm.append(["Yes", "su-02-node-01", "su-02-node-01", "NIC1_P1", None, None,
                      "CPU/In-Band Network", None, None, None,
                      "core-01", "core-01", "swp2s0"])

        path = _write_workbook(wb, tmp_path, arch="2-4-3-200")
        rows = parse_wiremap_excel(path)

        # Find rows by system_name
        r1 = next(r for r in rows if r.system_name == "su-01-node-01")
        r2 = next(r for r in rows if r.system_name == "su-02-node-01")

        # Both rows are retained (not filtered out)
        assert r1.enabled is True
        assert r2.enabled is False
        # Switch ports are retained for both (so breakout analysis sees them)
        assert r1.switch_port == "swp1s0"
        assert r2.switch_port == "swp2s0"

    def test_topology_skips_disabled_node_but_keeps_switch_subport(self, tmp_path):
        """End-to-end: disabled node doesn't appear in nodes, but the switch
        subport it would have connected to still emits (as an unconnected stub)."""
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        ws_settings = wb.create_sheet("Settings")
        ws_settings.append(["VERSIONS", None])
        ws_settings.append(["Switch Function", "Cumulus Version"])
        ws_settings.append(["core", "5.18.0"])
        ws_settings.append(["oob-switch", "5.18.0"])
        ws_air = wb.create_sheet("Air_Only")
        ws_air.append([
            "Display in Air", "System Role", "System Name", "NIC/Port",
            "Network Profile", "Switch Role", "Switch Name", "Switch Port",
        ])
        ws_air.append([None] * 8)
        ws_air.append(["Friendly Version", "Air Image"])
        ws_air.append(["5.18.0", "cumulus-vx-5.18.0"])
        ws_nodes = wb.create_sheet("Nodes")
        ws_nodes.append(["Function", "Name", "MAC", "Mgmt IP", "Prefix", "Gateway", "ZTP", "Enabled"])
        ws_nodes.append(["gpu", "su-01-node-01", "", "192.168.200.10", "24", "192.168.200.1", "Yes", "Yes"])
        ws_nodes.append(["gpu", "su-02-node-01", "", "192.168.200.20", "24", "192.168.200.1", "Yes", "No"])
        ws_wm = wb.create_sheet("Wire Map")
        ws_wm.append([
            "Display in Air", "System Role", "System Name", "NIC/Port",
            "Speed", "Description", "Network Profile",
            "Disabled by Neighbor", "Speed2", "Description2",
            "Switch Role", "Switch Name", "Switch Port",
        ])
        ws_wm.append(["Yes", "su-01-node-01", "su-01-node-01", "NIC1_P1", None, None,
                      "CPU/In-Band Network", None, None, None,
                      "core-01", "core-01", "swp1s0"])
        ws_wm.append(["Yes", "su-02-node-01", "su-02-node-01", "NIC1_P1", None, None,
                      "CPU/In-Band Network", None, None, None,
                      "core-01", "core-01", "swp2s0"])

        path = _write_workbook(wb, tmp_path, arch="2-4-3-200")
        topo = TopologyGenerator(path, "2-4-3-200").generate()
        nodes = topo["content"]["nodes"]
        # Active node is present
        assert "su-01-node-01" in nodes
        # Disabled node is NOT present (no phantom VM)
        assert "su-02-node-01" not in nodes
        # But swp2s0 still appears on core-01 (as an unconnected stub) so
        # the switch config can reference it without ifreload errors.
        core_ports = {ep["interface"]
                      for link in topo["content"]["links"]
                      if isinstance(link[0], dict) and link[0].get("node") == "core-01"
                      for ep in link if isinstance(ep, dict) and ep.get("node") == "core-01"}
        assert "swp2s0" in core_ports


# ---------------------------------------------------------------------------
# Mode-aware default behavior — parser + topology
# ---------------------------------------------------------------------------

class TestOobUplinkModeNormalization:
    """The parser's _normalize_oob_uplink_mode should handle typos cleanly.

    It is a thin wrapper over utils.normalize_oob_uplink_mode, which the
    topology generator and every `_oob_uplink_mode` reader also use.
    """

    def test_normalize_empty_defaults_to_l2(self):
        # Imported lazily to avoid circular issues
        import sys
        from pathlib import Path
        SCRIPTS = Path(__file__).parent.parent / "scripts"
        sys.path.insert(0, str(SCRIPTS))
        from excel_parser import _normalize_oob_uplink_mode

        assert _normalize_oob_uplink_mode({}) == "l2"
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": ""}) == "l2"
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": None}) == "l2"

    def test_normalize_known_modes(self):
        from excel_parser import _normalize_oob_uplink_mode
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": "l2"}) == "l2"
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": "l3"}) == "l3"
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": "L3"}) == "l3"
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": " l3 "}) == "l3"

    def test_normalize_typos_fall_back_to_l2(self, capsys):
        from excel_parser import _normalize_oob_uplink_mode
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": "LAYER3"}) == "l2"
        assert _normalize_oob_uplink_mode({"oob_uplink_mode": "l2/l3"}) == "l2"
        # Warning should be emitted (operator typo signal)
        captured = capsys.readouterr()
        assert "not in" in captured.out

    def test_parser_wrapper_delegates_to_utils(self):
        from excel_parser import _normalize_oob_uplink_mode
        from utils import normalize_oob_uplink_mode
        for raw in (None, "", "l2", "L3", " l3 ", "LAYER3", 3):
            assert _normalize_oob_uplink_mode({"oob_uplink_mode": raw}) == \
                normalize_oob_uplink_mode(raw, warn=False)

    def test_topology_reader_normalises_and_defaults(self):
        from utils import topology_oob_uplink_mode
        assert topology_oob_uplink_mode({}) == "l2"
        assert topology_oob_uplink_mode(None) == "l2"
        assert topology_oob_uplink_mode({"_oob_uplink_mode": "l3"}) == "l3"
        assert topology_oob_uplink_mode({"_oob_uplink_mode": " L3 "}) == "l3"
        assert topology_oob_uplink_mode({"_oob_uplink_mode": "LAYER3"}) == "l2"
        assert topology_oob_uplink_mode({"_oob_uplink_mode": ""}) == "l2"

    def test_topology_file_reader_tolerates_missing_and_garbage(self, tmp_path):
        from utils import read_topology_oob_uplink_mode
        assert read_topology_oob_uplink_mode(tmp_path / "absent.json") == "l2"
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        assert read_topology_oob_uplink_mode(bad) == "l2"
        good = tmp_path / "good.json"
        good.write_text(json.dumps({"_oob_uplink_mode": "L3"}))
        assert read_topology_oob_uplink_mode(good) == "l3"
        assert read_topology_oob_uplink_mode(str(good)) == "l3"


class TestParseCidr:
    """Helper used to safely parse CIDR-style subnet strings."""

    def test_valid_cidr(self):
        import sys
        from pathlib import Path
        SCRIPTS = Path(__file__).parent.parent / "scripts"
        sys.path.insert(0, str(SCRIPTS))
        from excel_parser import _parse_cidr
        assert _parse_cidr("192.168.200.0/24") == ("192.168.200.0", 24)
        assert _parse_cidr("10.0.0.0/8") == ("10.0.0.0", 8)

    def test_strips_whitespace(self):
        from excel_parser import _parse_cidr
        assert _parse_cidr(" 192.168.200.0/24 ") == ("192.168.200.0", 24)

    def test_missing_slash_returns_none(self):
        from excel_parser import _parse_cidr
        assert _parse_cidr("192.168.200.0") is None
        assert _parse_cidr("garbage") is None

    def test_bad_prefix_returns_none(self):
        from excel_parser import _parse_cidr
        assert _parse_cidr("192.168.0.0/notnum") is None
        assert _parse_cidr("192.168.0.0/-1") is None
        assert _parse_cidr("192.168.0.0/33") is None

    def test_empty_or_none_returns_none(self):
        from excel_parser import _parse_cidr
        assert _parse_cidr("") is None
        assert _parse_cidr(None) is None


class TestResolveInfraNodes:
    """air-deploy.py's mode-aware resolver returns the right infra-node names."""

    def _resolver(self):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "air_deploy_mod",
            Path(__file__).parent.parent / "scripts" / "air-deploy.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod._resolve_infra_nodes

    def test_resolves_l2(self):
        resolve = self._resolver()
        result = resolve({"_oob_uplink_mode": "l2"})
        assert result["mode"] == "l2"
        assert result["jump_host"] == "dhcp-oob"
        assert result["nat_host"] == "dhcp-oob"
        assert result["dhcp_server"] == "dhcp-oob"
        assert result["status_page_host"] == "dhcp-oob"
        assert "oob-server-01" in result["ssh_service_nodes"]
        assert "dhcp-oob" in result["ssh_service_nodes"]
        assert result["air_bridge"] == "air-oob-switch"

    def test_resolves_l3(self):
        resolve = self._resolver()
        result = resolve({"_oob_uplink_mode": "l3"})
        assert result["mode"] == "l3"
        assert result["jump_host"] == "utility"
        assert result["nat_host"] == "external-conn"
        assert result["dhcp_server"] == "external-dhcp"
        assert result["status_page_host"] == "utility"
        assert result["air_bridge"] is None
        assert set(result["ssh_service_nodes"]) == {"utility", "external-conn", "external-dhcp"}

    def test_defaults_to_l2_on_missing_key(self):
        """Older topology JSONs (pre-mode-flag) don't have _oob_uplink_mode."""
        resolve = self._resolver()
        result = resolve({})  # no _oob_uplink_mode key
        assert result["mode"] == "l2"


def _run_apply_with_shadow(tmp_path, script, password, current, history=(),
                           chpasswd_rc=0, chpasswd_writes=True, nv_stub=None,
                           xtrace=False):
    """Run a generated apply.sh against a stand-in /etc/shadow (ADR-0078 D7d).

    `current` is the password shadow verifies before the run. The chpasswd
    stub models the measured VX 5.18.3 behaviour: it refuses a password that
    is the current one or in `history` ("already been used"), otherwise
    writes it to shadow (unless `chpasswd_writes` is False, i.e. the password
    stops verifying). Returns (proc, chpasswd input or None, systemctl calls).
    """
    import os
    import subprocess

    era_dir = tmp_path / "opt-era"
    era_dir.mkdir()
    for f in ("oob-switch-01", "cust-net-edge-02"):
        (era_dir / f"{f}-config.sh").write_text("# stub nvue config\n")
    shadow = tmp_path / "shadow"
    used = tmp_path / "history"
    hasher = tmp_path / "hash.py"
    write_shadow(shadow, current)
    write_history(used, history)
    write_hasher(hasher)
    script = script.replace("/opt/era", str(era_dir)).replace("/etc/shadow", str(shadow))
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    marker = tmp_path / "chpasswd.in"
    calls = tmp_path / "systemctl.calls"
    write = (f"printf 'cumulus:%s:20000:0:180:15:::\\n' \"$h\" > {shadow}\n"
             if chpasswd_writes else "")
    (stub_dir / "chpasswd").write_text(
        "#!/bin/bash\n"
        f"IFS= read -r line; printf '%s' \"$line\" > {marker}\n"
        f"[ {chpasswd_rc} -eq 0 ] || exit {chpasswd_rc}\n"
        f"h=$(printf '%s' \"${{line#cumulus:}}\" | python3 {hasher})\n"
        f"if grep -qF \":$h:\" {shadow} {used}; then\n"
        "  echo 'chpasswd: The password has already been used.' >&2; exit 1\n"
        "fi\n" + write)
    (stub_dir / "nv").write_text(nv_stub or (
        "#!/bin/bash\n"
        'if [ "$1" = "config" ] && [ "$2" = "show" ]; then\n'
        '  echo "nv set system hostname oob-switch-01"\n'
        "fi\n"
        "exit 0\n"))
    (stub_dir / "systemctl").write_text(f'#!/bin/bash\necho "$*" >> {calls}\n')
    (stub_dir / "ip").write_text("#!/bin/bash\nexit 0\n")
    # Keep the 6x20s retry backoff from making a failing test take 2 minutes.
    (stub_dir / "sleep").write_text("#!/bin/bash\nexit 0\n")
    for f in stub_dir.iterdir():
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{stub_dir}:{os.environ['PATH']}")
    proc = subprocess.run(["bash", "-x"] if xtrace else ["bash"], input=script,
                          capture_output=True, text=True, env=env, timeout=60)
    return (proc,
            marker.read_text() if marker.exists() else None,
            calls.read_text().splitlines() if calls.exists() else [])


class TestSwitchNIPasswordNotLeaked:
    """Regression for the chpasswd xtrace leak in build_switch_ni_commands.

    The first-boot apply.sh runs under `set -ex`, and the systemd unit pipes
    StandardError to the journal. Before the fix, `set -x` echoed the
    `echo cumulus:<password> | chpasswd` line verbatim to stderr, leaking the
    plaintext switch password into the journal. The fix brackets the chpasswd
    line with `set +x` / `set -x`.

    These tests prove three things at once, so a future edit can't silently
    regress any of them:
      1. the password is STILL set (chpasswd receives `cumulus:<pw>`),
      2. the plaintext password no longer appears in the xtrace stream, and
      3. errexit (`set -e`) is still in force.
    """

    # A password with shell-hostile chars: must survive shlex.quote AND must
    # not leak. Exercises the real-world apostrophe/space/bang/at edge cases.
    PASSWORD = "S3cr3t P@ss'w0rd!"

    def _builder(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "air_deploy_mod_ni",
            Path(__file__).parent.parent / "scripts" / "air-deploy.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.build_switch_ni_commands

    def _decode_apply_script(self, commands):
        """Pull the base64-encoded apply.sh out of the NI command list."""
        import base64
        line = next(
            c for c in commands
            if "> /opt/era/apply.sh" in c and "base64 -d" in c
        )
        b64 = re.search(r"echo '([^']+)'", line).group(1)
        return base64.b64decode(b64).decode()

    def test_apply_script_brackets_chpasswd_with_xtrace_off(self):
        """Static structural check: the chpasswd line sits between `set +x`
        and `set -x` (password never reaches xtrace). The script opens with
        `set -x` for first-boot debugging; errexit is applied per-attempt
        INSIDE the nvued-retry subshell, not at the top level — a top-level
        `set -e` would abort the 6-attempt retry loop on the first transient
        nvued error (see the era-apply retry design). Total failure is still
        caught by the explicit `if [ "$ok" != 1 ]; then exit 1`."""
        build = self._builder()
        cmds = build("oob-switch-01", "# nvue config\n", "172.20.0.5", self.PASSWORD)
        script = self._decode_apply_script(cmds)

        assert script.startswith("#!/bin/bash\nset -x\n"), \
            "apply.sh must open with xtrace (set -x)"
        # errexit lives inside the per-attempt retry subshell, not at the top.
        assert re.search(r"\(\s*\n\s*set -e\b", script), \
            "each apply attempt must run under errexit (set -e) inside the retry subshell"

        lines = script.splitlines()
        chpasswd_idx = next(i for i, l in enumerate(lines) if "chpasswd" in l)
        assert lines[chpasswd_idx - 1] == "set +x", \
            f"chpasswd must be immediately preceded by `set +x`; got {lines[chpasswd_idx - 1]!r}"
        assert lines[chpasswd_idx + 1] == "set -x", \
            f"xtrace must be re-enabled immediately after chpasswd; got {lines[chpasswd_idx + 1]!r}"

    def test_apply_script_is_valid_bash(self):
        """`bash -n` parse check — the set +x/set -x wrap can't break syntax."""
        import subprocess
        build = self._builder()
        cmds = build("oob-switch-01", "# nvue config\n", "172.20.0.5", self.PASSWORD)
        script = self._decode_apply_script(cmds)
        proc = subprocess.run(
            ["bash", "-n"], input=script, capture_output=True, text=True
        )
        assert proc.returncode == 0, f"apply.sh failed bash -n: {proc.stderr}"

    def test_password_set_but_not_traced_when_run(self, tmp_path):
        """Behavioral end-to-end: run apply.sh under `bash -x` with chpasswd /
        nv / systemctl / ip stubbed. Assert the password reaches chpasswd but
        never appears in the xtrace stderr."""
        import shutil

        if shutil.which("bash") is None:
            pytest.skip("bash unavailable")

        build = self._builder()
        cmds = build("oob-switch-01", "# nvue config\n", "172.20.0.5", self.PASSWORD)
        script = self._decode_apply_script(cmds)
        # `nv` behaves like a switch on which the apply SUCCEEDED: a bare
        # `exit 0` stub reproduces the cust-net-edge-02 bug and is rejected by
        # the applied-config read-back (TestSwitchNIApplyVerifiesAppliedState).
        proc, pair, _ = _run_apply_with_shadow(
            tmp_path, script, self.PASSWORD, current=self.OLD_PASSWORD, xtrace=True)

        assert proc.returncode == 0, (
            f"apply.sh exited {proc.returncode}\nSTDERR:\n{proc.stderr}"
        )
        # 1. Password was actually set.
        assert pair == f"cumulus:{self.PASSWORD}", \
            "chpasswd did not receive the expected cumulus:<password> pair"
        # 2. Password did NOT leak into the xtrace stream (the journal target).
        assert self.PASSWORD not in proc.stderr, (
            "plaintext password leaked into xtrace stderr — the set +x/-x "
            "wrap around chpasswd or the verifier has regressed"
        )

    OLD_PASSWORD = "Old!hardened-pw9"  # pragma: allowlist secret

    def _script(self):
        cmds = self._builder()("oob-switch-01", "# nvue config\n", "172.20.0.5", self.PASSWORD)
        return self._decode_apply_script(cmds)

    def test_refused_password_fails_the_unit_and_keeps_it_enabled(self, tmp_path):
        """ERA-201: the config enables password hardening, so chpasswd can
        refuse the password. apply.sh must exit non-zero and must not disable
        era-apply.service, instead of reporting a switch on the factory
        password as provisioned."""
        proc, _, calls = _run_apply_with_shadow(
            tmp_path, self._script(), self.PASSWORD, current=self.OLD_PASSWORD,
            chpasswd_rc=1)
        assert proc.returncode != 0, proc.stderr
        assert "chpasswd refused" in proc.stderr
        assert calls == [], calls

    def test_same_password_rerun_skips_chpasswd_and_disables_the_unit(self, tmp_path):
        """ADR-0078 D7d. Measured on VX 5.18.3: chpasswd refuses the reused
        password after the config applied, and the unit stayed enabled and
        failed. The password already verifies, so it is not set again."""
        proc, pair, calls = _run_apply_with_shadow(
            tmp_path, self._script(), self.PASSWORD, current=self.PASSWORD, xtrace=True)
        assert proc.returncode == 0, proc.stderr
        assert pair is None, "chpasswd ran for a password that already verifies"
        assert "already verifies" in proc.stderr
        assert "disable era-apply.service" in calls
        assert self.PASSWORD not in proc.stdout + proc.stderr

    def test_fresh_password_rotation_runs_chpasswd_and_disables_the_unit(self, tmp_path):
        proc, pair, calls = _run_apply_with_shadow(
            tmp_path, self._script(), self.PASSWORD, current=self.OLD_PASSWORD, xtrace=True)
        assert proc.returncode == 0, proc.stderr
        assert pair == f"cumulus:{self.PASSWORD}"
        assert "disable era-apply.service" in calls
        assert self.PASSWORD not in proc.stdout + proc.stderr

    def test_wrong_password_is_still_refused_and_keeps_the_unit_enabled(self, tmp_path):
        """A password that does not verify and that history refuses (an older
        one from secrets.yml) still fails the unit, left enabled."""
        proc, pair, calls = _run_apply_with_shadow(
            tmp_path, self._script(), self.PASSWORD, current=self.OLD_PASSWORD,
            history=[self.PASSWORD], xtrace=True)
        assert proc.returncode != 0, proc.stderr
        assert pair == f"cumulus:{self.PASSWORD}"
        assert "chpasswd refused" in proc.stderr
        assert calls == [], calls
        assert self.PASSWORD not in proc.stdout + proc.stderr

    def test_post_apply_detection_fires_when_the_password_stops_verifying(self, tmp_path):
        """chpasswd exits 0 but the password does not verify afterwards. This
        is detection only: the unit fails, left enabled; access is not restored."""
        proc, _, calls = _run_apply_with_shadow(
            tmp_path, self._script(), self.PASSWORD, current=self.OLD_PASSWORD,
            chpasswd_writes=False, xtrace=True)
        assert proc.returncode != 0, proc.stderr
        assert "does not verify after provisioning" in proc.stderr
        assert calls == [], calls
        assert self.PASSWORD not in proc.stdout + proc.stderr


class TestOobSubnetsDerivedFromVlans:
    """`_air_oob.oob_subnets` comes from the OOB VLAN rows + the
    Nodes `OOB VLAN` mapping — not from a `Settings.mgmt_subnets` CSV (which
    is no longer supported). Exercises the new `TopologyGenerator._oob_subnets()`
    directly, matching the shipped multi-OOB-VLAN golden.

    `_oob_subnets()` only touches `self.excel_path`, so we build the
    instance via __new__ instead of __init__ — a full __init__ requires a
    Wire Map sheet that is irrelevant to this derivation.
    """

    def _make_generator(self, excel_path):
        gen = TopologyGenerator.__new__(TopologyGenerator)
        gen.excel_path = excel_path
        return gen

    def test_two_oob_vlans_yield_two_distinct_subnets(self, tmp_path):
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        ws_vlans = wb.create_sheet("VLANs & Profiles")
        ws_vlans.append(["VLANs"])  # row 1: section label
        ws_vlans.append(["VLAN ID", "Name", "Purpose", "Subnet", "Gateway", "VRF"])  # row 2
        ws_vlans.append([10, "oob-10", "OOB Management", "10.10.10.0/24", "10.10.10.1", "OOB"])
        ws_vlans.append([11, "oob-11", "OOB Management", "10.10.11.0/24", "10.10.11.1", "OOB"])

        ws_nodes = wb.create_sheet("Nodes")
        ws_nodes.append([
            "Function", "Name", "MAC Address for ZTP", "Mgmt IP Address",
            "Prefix", "Gateway", "Enabled", "OOB VLAN",
        ])
        ws_nodes.append(["oob-switch", "oob-switch-01", "", "192.168.200.11", 24, "192.168.200.1", "Yes", 10])
        ws_nodes.append(["oob-switch", "oob-switch-02", "", "192.168.200.12", 24, "192.168.200.1", "Yes", 11])

        excel_path = tmp_path / "oob_two_subnet.xlsx"
        wb.save(excel_path)

        gen = self._make_generator(excel_path)
        assert sorted(gen._oob_subnets()) == ["10.10.10.0/24", "10.10.11.0/24"]

    def test_no_oob_vlans_yields_empty_list(self, tmp_path):
        wb = openpyxl.Workbook()
        wb.remove(wb.active)

        ws_vlans = wb.create_sheet("VLANs & Profiles")
        ws_vlans.append(["VLANs"])
        ws_vlans.append(["VLAN ID", "Name", "Purpose", "Subnet", "Gateway", "VRF"])
        ws_vlans.append([100, "compute", "Compute", "10.100.0.0/24", "10.100.0.1", "default"])

        ws_nodes = wb.create_sheet("Nodes")
        ws_nodes.append([
            "Function", "Name", "MAC Address for ZTP", "Mgmt IP Address",
            "Prefix", "Gateway", "Enabled", "OOB VLAN",
        ])

        excel_path = tmp_path / "oob_no_subnet.xlsx"
        wb.save(excel_path)

        gen = self._make_generator(excel_path)
        assert gen._oob_subnets() == []


class TestSwitchNIApplyVerifiesAppliedState:
    """`nv config apply` can FAIL and still exit 0 — the retry loop must not
    key on exit status alone.

    Observed 2026-08-10 on `cust-net-edge-02`, 2-4-5-800 e2e cell. Two logs,
    one timeline:

        20:28:48.584  nv config apply --assume-yes            (nv-cli.log)
        20:28:48.650  apply.sh: Error: The server encountered
                      an internal error ...                   (syslog)
        20:28:48.742  nv config save                          (nv-cli.log)

    `nv config save` ran 92ms AFTER the error, inside a `set -e` subshell.
    That is only possible if `nv config apply --assume-yes` printed the error
    and exited 0. Consequences, all silent:

      * the retry loop broke on attempt 1 with ok=1 — there is exactly ONE
        apply in the whole log, so it never retried;
      * `systemctl disable era-apply.service` retired the unit;
      * era-apply.service reported status=0/SUCCESS;
      * the switch was left with no config and hostname `cumulus`.

    The retry loop was written for precisely this nvued error — its comment
    names `cust-net-edge-01` and the same message — and was defeated because
    it detects failure by exit code and this failure sets none.

    Same class of bug as ERA-84/ADR-0052: a success signal that had already
    discarded the evidence. The fix applies that ADR's rule here — verify the
    APPLIED STATE, not the exit status.
    """

    HOSTNAME = "cust-net-edge-02"
    CONFIG = (
        "#!/bin/bash\n"
        "nv set system hostname cust-net-edge-02\n"
        "nv set interface lo ipv4 address 10.255.255.2/32\n"
    )

    def _builder(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "air_deploy_mod_verify",
            Path(__file__).parent.parent / "scripts" / "air-deploy.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.build_switch_ni_commands

    def _apply_script(self):
        import base64
        cmds = self._builder()(self.HOSTNAME, self.CONFIG, None, "pw")
        line = next(c for c in cmds
                    if "> /opt/era/apply.sh" in c and "base64 -d" in c)
        b64 = re.search(r"echo '([^']+)'", line).group(1)
        return base64.b64decode(b64).decode()

    def test_apply_is_verified_against_the_applied_config(self):
        script = self._apply_script()
        assert "nv config show -o commands" in script, (
            "apply.sh must read back the applied config — an exit code of 0 "
            "from `nv config apply` does not mean the config applied"
        )

    def test_verification_looks_for_this_switchs_hostname(self):
        script = self._apply_script()
        assert f"nv set system hostname {self.HOSTNAME}" in script, (
            "the read-back must assert THIS switch's identity; a generic "
            "non-empty check would pass on a rolled-back default config"
        )

    def test_verification_runs_before_save_so_a_failure_retries(self):
        """Order is the whole fix: verify inside the errexit subshell, before
        `nv config save` and before the loop can set ok=1."""
        script = self._apply_script()
        apply_at = script.index("nv config apply --assume-yes")
        verify_at = script.index("nv config show -o commands")
        save_at = script.index("nv config save")

        assert apply_at < verify_at < save_at, (
            "verification must sit between apply and save: after save the "
            "bad config is persisted, and after ok=1 the unit self-disables"
        )

    def test_verification_failure_is_fatal_to_the_attempt(self):
        """The read-back must be a bare command under `set -e`, not softened
        with `|| true` — the retry loop only re-runs on a non-zero attempt."""
        script = self._apply_script()
        verify_line = next(
            ln for ln in script.splitlines()
            if "nv config show -o commands" in ln
        )
        assert "|| true" not in verify_line, (
            "a softened read-back cannot fail the attempt, which restores the "
            "exact bug: a failed apply that reports success"
        )

    def test_the_retry_loop_is_still_in_place(self):
        """Guard against a future edit removing the loop the fix depends on."""
        script = self._apply_script()
        assert "for attempt in" in script
        assert "ok=1" in script
        assert "nv config detach" in script


class TestSwitchNIApplySilentFailureIsCaught:
    """End-to-end reproduction of the cust-net-edge-02 silent failure.

    Runs the real generated apply.sh under bash with an `nv` stub that behaves
    exactly as nvued did on 2026-08-10: every command exits 0, but nothing is
    ever applied (`nv config show` returns an empty config).

    Before the applied-config read-back this script exited 0, ran chpasswd,
    and disabled era-apply.service — leaving a configless switch reporting
    SUCCESS. It must now fail the attempt, exhaust the retries, and leave the
    unit enabled so the next boot re-attempts.
    """

    HOSTNAME = "cust-net-edge-02"

    def _builder(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "air_deploy_mod_silent",
            Path(__file__).parent.parent / "scripts" / "air-deploy.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.build_switch_ni_commands

    def _run(self, tmp_path, nv_stub_body):
        import base64
        import shutil
        if shutil.which("bash") is None:
            pytest.skip("bash unavailable")

        cmds = self._builder()(self.HOSTNAME, "# nvue config\n", None, "pw")
        line = next(c for c in cmds
                    if "> /opt/era/apply.sh" in c and "base64 -d" in c)
        script = base64.b64decode(
            re.search(r"echo '([^']+)'", line).group(1)).decode()

        # The password already verifies, so chpasswd is skipped (ADR-0078 D7d).
        proc, _, _ = _run_apply_with_shadow(tmp_path, script, "pw", current="pw",  # pragma: allowlist secret
                                            nv_stub=nv_stub_body)
        return proc

    # nvued as observed: exits 0 for everything, applies nothing.
    SILENT_FAILURE_STUB = "#!/bin/bash\nexit 0\n"

    HEALTHY_STUB = (
        "#!/bin/bash\n"
        'if [ "$1" = "config" ] && [ "$2" = "show" ]; then\n'
        '  echo "nv set system hostname cust-net-edge-02"\n'
        "fi\n"
        "exit 0\n"
    )

    def test_apply_exiting_zero_without_applying_is_a_failure(self, tmp_path):
        proc = self._run(tmp_path, self.SILENT_FAILURE_STUB)
        assert proc.returncode != 0, (
            "apply.sh reported SUCCESS when nv applied nothing — this is the "
            "exact cust-net-edge-02 regression"
        )

    def test_silent_failure_leaves_the_unit_enabled_for_next_boot(self, tmp_path):
        proc = self._run(tmp_path, self.SILENT_FAILURE_STUB)
        assert "all attempts failed" in proc.stderr
        # The disable must be unreachable: a self-disabled unit strands the
        # switch permanently, which is what happened on cust-net-edge-02.
        assert "systemctl disable era-apply.service" not in proc.stdout

    def test_silent_failure_actually_retries(self, tmp_path):
        """The whole point: the retry loop must now fire, not break on #1."""
        proc = self._run(tmp_path, self.SILENT_FAILURE_STUB)
        assert proc.stderr.count("attempt") >= 6, (
            "expected all 6 attempts to run; the real incident logged exactly "
            "ONE apply because the loop broke immediately"
        )

    def test_a_genuinely_applied_config_still_succeeds(self, tmp_path):
        """Guard the other direction — the check must not fail a good switch."""
        proc = self._run(tmp_path, self.HEALTHY_STUB)
        assert proc.returncode == 0, (
            f"healthy apply rejected\nSTDERR:\n{proc.stderr}"
        )
