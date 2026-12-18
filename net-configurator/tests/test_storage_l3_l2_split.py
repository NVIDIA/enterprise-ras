# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-44: a storage SERVER access port (L2, bond into VLAN 500) must not be
dropped just because an L3 "Storage Uplink" (VRF=STORAGE) profile is defined.
The discriminator is the profile MODE (L3+VRF=STORAGE = uplink), never the
profile name or the peer's role.

Observed in the field: storage servers on the L2 "Storage" profile lost their bonds +
VLAN 500 membership when a separate L3 Storage Uplink profile existed.
"""
import re
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from excel_parser import _classify_core_profile  # noqa: E402
import isolated_tree  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ARCH = "2-4-3-200"


class TestClassifyByMode:
    def test_l2_storage_uplink_named_profile_is_server(self):
        # A profile literally named "Storage Uplink" but NOT L3 is an L2 storage
        # SERVER access port (2-4-3-200 / 2-8-5-200 author their servers this way).
        assert _classify_core_profile("Storage Uplink", ["storage"], set()) == 'storage'

    def test_l3_storage_uplink_is_uplink(self):
        assert _classify_core_profile(
            "Storage Uplink", ["storage"], {"Storage Uplink"}) == 'storage_uplink'

    def test_storage_server_profile_stays_server_even_with_l3_uplink_defined(self):
        # The observed case: servers on "Storage" (L2), an L3 "Storage Uplink" also
        # exists — the server must still classify as 'storage'.
        assert _classify_core_profile("Storage", ["storage"], {"Storage Uplink"}) == 'storage'

    def test_storage_server_peer_is_server(self):
        # 'storage' in sw (the server's own role), no L3 profile -> server.
        assert _classify_core_profile("Storage", ["storage-01"], set()) == 'storage'


def _author_l2_storage(xlsx):
    """Add customer-authored L2 storage to an L3-only workbook.

    ADR-0047 made the shipped samples L3-only: they carry no `Storage` port
    profile, no VLAN 500 and no storage-server Wire Map rows. **L2 storage
    remains fully supported** — it is simply not what we ship — so this test
    builds the L2 scenario explicitly instead of mutating a shipped workbook
    that no longer contains one. That also makes it a direct test of the
    supported-but-not-shipped path, which is the thing at risk of rotting.

    Everything is located by name. An earlier revision hardcoded `vp["B26"]`
    to reach the Storage Uplink profile; row indices shift whenever a profile
    is added, and a mis-aimed write silently rewrites a different profile.
    """
    wb = openpyxl.load_workbook(xlsx)

    # 1. VLAN 500.
    workbook_access.add_vlan(
        wb, vlan=500, **{"fabric name": "Storage", "use": "Storage Network",
                         "vni(d)": 4500, "vrf": "STORAGE",
                         "ip subnet": "172.16.180.0/24",
                         "gateway addr": "172.16.180.1",
                         "dhcp relay client": "No"})

    # 2. The L2 `Storage` port profile. Access on VLAN 500, untagged: storage
    #    servers bond untagged (bond1), so the switch port is an access port in
    #    the storage VLAN. The shipped workbooks used to carry a
    #    Trunk/400,500/untagged-300 Storage row, but nothing ever referenced it
    #    (storage servers were never cabled), so that shape was never exercised
    #    -- it renders `vlan 400,500` and the server's untagged frames land
    #    outside VLAN 500.
    workbook_access.add_port_profile(
        wb, profile="Storage", speed="200G", breakout=4, lanes=2,
        **{"port mode": "Access", "native/access vlan": "500",
           "lacp bypass": "Yes"})

    # 3. Storage servers, dual-homed to the core pair on the L2 profile.
    for idx in (1, 2):
        name = f"storage-{idx:02d}"
        workbook_access.add_host(
            wb, function="storage", type="node", prefix=24, ztp="No",
            enabled="Yes", ip=f"192.168.200.{60 + idx}",
            gateway="192.168.200.1",
            **{"system name": name, "physical interface": "eth0"})
        for link, core in enumerate(("core-01", "core-02"), start=1):
            workbook_access.add_wiremap_row(wb, **{
                "display in air": "Yes",
                "system name (a)": name, "port (a)": f"B3220 SL1 P{link}",
                "port side (a)": "NA",
                "system name (z)": core, "port (z)": f"swp{40 + idx}s{link - 1}",
                "port side (z)": "NA", "cable split (z)": "1.0",
                "network profile": "Storage"})
    wb.save(xlsx)


def test_storage_servers_bond_alongside_l3_uplink(tmp_path):
    """End-to-end: storage servers on the L2 "Storage" profile + a separate L3
    "Storage Uplink" (VRF=STORAGE) profile -> storage servers still get their
    VLAN-500 bonds, and the L3 VRF STORAGE uplink is still emitted.

    The shipped workbook supplies the L3 half (ADR-0047); `_author_l2_storage`
    supplies the L2 half a customer would write. Both must survive together —
    that coexistence is the ERA-44 regression this guards.
    """
    src = NC / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    if not src.exists():
        pytest.skip(f"no committed default workbook for {ARCH}")
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, ARCH)

    xlsx = dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"
    _author_l2_storage(xlsx)

    r = subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", ARCH,
         "--site", "default", "--skip-validate"],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, f"parser failed:\n{r.stderr[-2000:]}"

    # render one core config via the same ansible path make generate uses
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{ARCH}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{ARCH}/default/configs"],
        cwd=dst, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"

    cfg = (dst / "output" / ARCH / "default" / "configs" / "core-01-config.sh").read_text()
    assert "description storage-01" in cfg, "storage server bond dropped"
    assert "bridge domain br_default access 500" in cfg, "storage VLAN 500 membership dropped"
    assert "vlan500 vrf STORAGE" in cfg, "storage VLAN 500 SVI not bound to VRF STORAGE"
    assert re.search(r"^nv set interface swp\S+ vrf STORAGE$", cfg, re.M), \
        "L3 STORAGE uplink ports not in VRF STORAGE"


L2_STORAGE_ARCH = "2-8-9-800"


def _author_l2_storage_trunk_on_csl(xlsx, switch_on_side_a=False, extra_profile=None):
    """Add an L2 storage trunk to the shipped 2-8-9-800 workbook: VLAN 501,
    VNI 289501, 192.168.212.0/24 in VRF STORAGE, storage bonds on
    swp5s0/swp5s1 trunking 200,400,501 with native 300. By default the SERVER
    is side A of every Wiremap row (the node-loop path). `switch_on_side_a`
    swaps only the Storage rows, the cabling ERA-202 found rendered as
    `access 300`. `extra_profile` adds Port Profile columns to `Storage`.
    Storage hosts get OOB cabling like the shipped support hosts, without
    which validate_excel rejects them. Returns the Wiremap rows of the
    Storage links.

    The fixture now matches the published supported shape: the host side
    of each Storage link is `eth1`/`eth2`. Every switch-on-side-A storage
    row in the 2-8-5-200 workbooks of public-v6.0.4, v6.0.0 and v5.0.0
    (20 `Storage Uplink` rows, e.g. row 43
    `core-01 swp49s6 -> storage-01 eth1`) uses `ethN` there, no
    shipped or published workbook has a NIC label, and the host interface
    code (`utils.py` Pass B `eth(\\d+)`, `topology_generator.py`) handles only
    `ethN`. A NIC label such as `B3220 SL1 Port 1` was never a working
    supported input: with the switch on side A it left the host with no
    storage bond and `make generate` stopped at Step 5.
    """
    wb = openpyxl.load_workbook(xlsx)
    # The dual-homed (bond + ESI) shape this checks is storage MH on (ADR-0125).
    workbook_access.set_setting(wb, "storage_multihoming_enabled", "Yes")
    workbook_access.add_vlan(
        wb, vlan=501, **{"fabric name": "Storage", "use": "Storage Network",
                         "vni(d)": 289501, "vrf": "STORAGE",
                         "ip subnet": "192.168.212.0/24",
                         "gateway addr": "192.168.212.1",
                         "dhcp relay client": "No"})
    workbook_access.add_port_profile(
        wb, profile="Storage", speed="400G", breakout=2, lanes=4,
        **{"port mode": "Trunk", "native/access vlan": "300",
           "allowed vlans": "200,400,501", "lacp bypass": "Yes",
           **(extra_profile or {})})
    storage_rows = []
    for idx in (1, 2):
        name = f"storage-{idx:02d}"
        workbook_access.add_host(
            wb, function="storage", type="node", prefix=24, ztp="No",
            enabled="Yes", ip=f"192.168.200.{39 + idx}",
            gateway="192.168.200.1",
            **{"system name": name, "physical interface": "eth0",
               "oob vlan": 200})
        links = [(f"eth{n}", csl, f"swp5s{idx - 1}", "1", "Yes",
                  "Storage")
                 for n, csl in enumerate(("csl-01", "csl-02"), start=1)]
        links += [("OCP 3.0 NIC SL5 Port 1", "oob-switch-01", f"swp{35 + idx}",
                   "NA", "No", "OOB / IPMI"),
                  ("OCP 3.0 NIC SL5 Port 2", "oob-switch-02", f"swp{35 + idx}",
                   "NA", "No", "OOB / IPMI"),
                  ("Server BMC", "oob-switch-01", f"swp{37 + idx}",
                   "NA", "Yes", "OOB / IPMI")]
        for port, peer, peer_port, split, air, profile in links:
            a = (name, port, "NA")
            z = (peer, peer_port, split)
            if switch_on_side_a and profile == "Storage":
                a, z = z, a
            r = workbook_access.add_wiremap_row(wb, **{
                "display in air": air,
                "system name (a)": a[0], "port (a)": a[1],
                "port side (a)": "NA", "cable split (a)": a[2],
                "system name (z)": z[0], "port (z)": z[1],
                "port side (z)": "NA", "cable split (z)": z[2],
                "network profile": profile})
            if profile == "Storage":
                storage_rows.append(r)
    wb.save(xlsx)
    return storage_rows


@pytest.mark.parametrize("switch_on_side_a", [False, True],
                         ids=["server-on-side-a", "switch-on-side-a"])
def test_storage_trunk_on_csl_renders_l2_storage_shape(tmp_path, switch_on_side_a):
    """L2 storage is supported but not shipped (ADR-0047 scope note). Render
    an L2 storage trunk on the CSL pair from a workbook alone, through the
    validator (no --skip-validate), and check every storage line of it.

    Wiremap side order is free (ADR-0141): with the switch on side A
    (ERA-202) the trunk must render the same, not as `access 300`.
    """
    src = NC / "input" / L2_STORAGE_ARCH / "default" / f"{L2_STORAGE_ARCH}.xlsx"
    if not src.exists():
        pytest.skip(f"no committed default workbook for {L2_STORAGE_ARCH}")
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, L2_STORAGE_ARCH)
    rows = _author_l2_storage_trunk_on_csl(
        dst / "input" / L2_STORAGE_ARCH / "default" / f"{L2_STORAGE_ARCH}.xlsx",
        switch_on_side_a=switch_on_side_a)
    assert len(rows) == 4, rows

    r = subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", L2_STORAGE_ARCH,
         "--site", "default"],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, f"validate/parse failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"

    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{L2_STORAGE_ARCH}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{L2_STORAGE_ARCH}/default/configs"],
        cwd=dst, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"

    configs = dst / "output" / L2_STORAGE_ARCH / "default" / "configs"
    for switch, svi_addr in (("csl-01", "192.168.212.2/24"),
                             ("csl-02", "192.168.212.3/24")):
        cfg = (configs / f"{switch}-config.sh").read_text().splitlines()
        expected = {
            "nv set bridge domain br_default vlan 501 vni 289501":
                "storage VLAN 501 not mapped to VNI 289501",
            "nv set interface bond5s0,bond5s1 bridge domain br_default vlan 200,400,501":
                "storage bonds not trunking 200,400,501",
            "nv set interface bond5s0,bond5s1 bridge domain br_default untagged 300":
                "storage bonds lost native/untagged 300",
            "nv set interface vlan501 type svi": "vlan501 is not an SVI",
            "nv set interface vlan501 ipv4 vrr state enabled": "vlan501 VRR not enabled",
            f"nv set interface vlan501 ipv4 address {svi_addr}":
                "vlan501 SVI address missing",
            "nv set interface vlan501 ipv4 vrr address 192.168.212.1/24":
                "vlan501 VRR gateway missing",
            "nv set interface vlan501 vrf STORAGE": "vlan501 SVI not in VRF STORAGE",
        }
        missing = [msg for line, msg in expected.items() if line not in cfg]
        assert not missing, (switch, missing)
        assert "nv set interface bond5s0,bond5s1 bridge domain br_default access 300" not in cfg, \
            f"{switch}: storage trunk rendered as access 300"


def _parse_l2_storage(root, switch_on_side_a, extra_profile):
    """Validate and parse the fixture; return the tree it was parsed in."""
    dst = isolated_tree.context_tree(root)
    isolated_tree.seed_site(dst, L2_STORAGE_ARCH)
    _author_l2_storage_trunk_on_csl(
        dst / "input" / L2_STORAGE_ARCH / "default" / f"{L2_STORAGE_ARCH}.xlsx",
        switch_on_side_a=switch_on_side_a, extra_profile=extra_profile)
    r = subprocess.run(
        [sys.executable, "scripts/excel_parser.py", "--arch", L2_STORAGE_ARCH,
         "--site", "default"],
        cwd=dst, capture_output=True, text=True)
    assert r.returncode == 0, f"validate/parse failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"
    return dst


def _render_l2_storage(root, switch_on_side_a, extra_profile):
    """Render the fixture; return (configs dir, inventory dir)."""
    dst = _parse_l2_storage(root, switch_on_side_a, extra_profile)
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{L2_STORAGE_ARCH}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{L2_STORAGE_ARCH}/default/configs"],
        cwd=dst, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"
    out = dst / "output" / L2_STORAGE_ARCH / "default"
    return out / "configs", out / "inventory"


def _rendered_files(configs, inventory):
    """Every rendered switch config and every host_vars file, by name, as
    lines (only the configs' `# Generated:` timestamp line is dropped), and
    `group_vars/all/main.yml` as data: a storage host's `interfaces` keys
    come out in Wiremap order, which the host side does not depend on."""
    files = {cfg.name: [l for l in cfg.read_text().splitlines()
                        if not l.startswith("# Generated:")]
             for cfg in sorted(configs.glob("*-config.sh"))}
    for f in sorted((inventory / "host_vars").glob("*.yml")):
        files[f"host_vars/{f.name}"] = f.read_text().splitlines()
    main = inventory / "group_vars" / "all" / "main.yml"
    files["group_vars/all/main.yml"] = yaml.safe_load(main.read_text())
    return files


def test_storage_switch_config_is_the_same_whichever_wiremap_side(tmp_path):
    """ADR-0141: swapping the Wiremap sides of the L2 storage rows leaves
    every switch config and every host_vars file byte-identical and
    `group_vars/all/main.yml` equal as data, for every Port Profile field the node loop reads (here
    Auto-Negotiate as well as the VLANs), and the storage hosts keep their
    storage bond `[eth1, eth2]`. The accepted workbook value `off` renders as
    `disabled`: NVUE 5.18.3 rejects `off` (ERA-202 Air, 9a79b5b1)."""
    extra = {"auto-negotiate": "off"}
    server_a = _rendered_files(*_render_l2_storage(tmp_path / "server", False, extra))
    _, switch_inv = rendered = _render_l2_storage(tmp_path / "switch", True, extra)
    switch_a = _rendered_files(*rendered)
    for name in ("csl-01-config.sh", "csl-02-config.sh"):
        for side, files in (("server", server_a), ("switch", switch_a)):
            got = [l for l in files[name] if "link auto-negotiate" in l]
            assert got == ["nv set interface swp5s0,swp5s1 link auto-negotiate disabled"], \
                (side, name, got)
    assert sorted(switch_a) == sorted(server_a)
    diffs = {name: (sorted(set(server_a[name]) ^ set(switch_a[name]))
                    if isinstance(server_a[name], list) else "differs")
             for name in server_a if switch_a[name] != server_a[name]}
    assert not diffs, diffs
    devices = yaml.safe_load(
        (switch_inv / "group_vars" / "all" / "main.yml").read_text())["devices"]
    for host in ("storage-01", "storage-02"):
        assert devices[host]["interfaces"].get("storage") == ["eth1", "eth2"], \
            (host, devices[host]["interfaces"])


# Every accepted workbook Auto-Negotiate value and the NVUE value it must
# reach the storage role as. NVUE takes only `enabled`/`disabled`.
_AUTONEG_NVUE = {"off": "disabled", "on": "enabled", "disabled": "disabled",
                 "enabled": "enabled", "OFF": "disabled", "On": "enabled"}


def _storage_autoneg(dst):
    """The `auto_negotiate` of every storage role in the parsed inventory."""
    found = {}
    inv = dst / "output" / L2_STORAGE_ARCH / "default" / "inventory"
    for f in sorted(inv.rglob("*.yml")):
        data = yaml.safe_load(f.read_text()) or {}
        storage = (data.get("network_roles") or {}).get("storage") \
            if isinstance(data, dict) else None
        if storage and "auto_negotiate" in storage:
            found[str(f.relative_to(inv))] = storage["auto_negotiate"]
    return found


@pytest.mark.parametrize("switch_on_side_a", [False, True],
                         ids=["server-on-side-A", "switch-on-side-A"])
@pytest.mark.parametrize("value", sorted(_AUTONEG_NVUE))
def test_accepted_auto_negotiate_reaches_storage_as_the_nvue_value(
        tmp_path, value, switch_on_side_a):
    """ERA-202: an accepted Auto-Negotiate value must never reach the switch
    as a value NVUE rejects, in either orientation. `off` reached it verbatim
    at 9a79b5b1 and NVUE refused the line on Air."""
    dst = _parse_l2_storage(tmp_path, switch_on_side_a, {"auto-negotiate": value})
    found = _storage_autoneg(dst)
    assert found, "no storage role carries the fixture's Auto-Negotiate"
    assert set(found.values()) == {_AUTONEG_NVUE[value]}, found
