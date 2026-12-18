# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-172 / ERA-122 (ADR-0125): the global `storage_multihoming_enabled`
Deployment toggle.

Missing, blank and `Yes` keep today's EVPN-MH output byte for byte. `No`
configures only the storage links actually authored in the Wiremap, with no
ESI/MH, and a port that would have been the second leg stays free for any
other assignment.

DISCRIMINATING tests fail on main and pass after; PRESERVATION tests pass on
both. The MH-on golden under `fixtures/era172_mh_on/` was rendered before the
toggle existed.
"""
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import jinja2
import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import isolated_tree  # noqa: E402
import workbook_access  # noqa: E402

ARCH = "2-4-3-200"  # ns_tiers 1: L2 storage lands on the converged core pair
SITE = "default"
TOGGLE = "storage_multihoming_enabled"
CORES = ("core-01", "core-02")
GOLDEN = Path(__file__).parent / "fixtures" / "era172_mh_on"
# REUSE-IgnoreStart
_YAML_HEADER = ("---\n# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA "
                "CORPORATION & AFFILIATES. All rights reserved.\n"
                "# SPDX-License-Identifier: MIT\n")
# REUSE-IgnoreEnd
BOTH_LEGS = (("core-01", "swp41s0"), ("core-02", "swp41s0"))
ONE_LEG = (("core-01", "swp41s0"),)


def _site(tmp_path):
    if not isolated_tree.shipped_workbook(ARCH).exists():
        pytest.skip(f"no committed default workbook for {ARCH}")
    root = isolated_tree.context_tree(tmp_path, with_data_models=True)
    return root, isolated_tree.seed_site(root, ARCH)


def _row(wb, a, a_port, z, z_port, profile, split="1", air="Yes"):
    workbook_access.add_wiremap_row(wb, **{
        "display in air": air,
        "system name (a)": a, "port (a)": a_port,
        "port side (a)": "NA", "cable split (a)": "NA",
        "system name (z)": z, "port (z)": z_port,
        "port side (z)": "NA", "cable split (z)": split,
        "network profile": profile})


def _author(xlsx, *, toggle=None, legs=BOTH_LEGS, reuse=None, function="storage"):
    """storage-01 on the L2 `Storage` profile (Access, VLAN 500), cabled on
    `legs`; OOB cabling like the shipped support hosts, on free OOB ports.

    `reuse` gives core-02 swp41s0 (storage-01's second leg when MH is on) to
    another purpose: "l3_uplink" (an L3 `Storage Uplink` to ext-storage-02)
    or "storage" (storage-02's only leg). `function` is storage-01's Host
    Data Function; the Wire Map profile, not the Function, selects the role.
    """
    wb = openpyxl.load_workbook(xlsx)
    if toggle is not None:
        workbook_access.set_setting(wb, TOGGLE, toggle)
    workbook_access.add_vlan(
        wb, vlan=500, **{"fabric name": "Storage", "use": "Storage Network",
                         "vni(d)": 4500, "vrf": "STORAGE",
                         "ip subnet": "172.16.180.0/24",
                         "gateway addr": "172.16.180.1",
                         "dhcp relay client": "No"})
    workbook_access.add_port_profile(
        wb, profile="Storage", speed="200G", breakout=4, lanes=2,
        **{"port mode": "Access", "native/access vlan": "500",
           "lacp bypass": "Yes"})
    hosts = [("storage-01" if function == "storage" else f"{function}-99", legs)]
    if reuse == "storage":
        hosts.append(("storage-02", (("core-02", "swp41s0"),)))
    for idx, (name, links) in enumerate(hosts, start=1):
        workbook_access.add_host(
            wb, function=function if idx == 1 else "storage", type="node", prefix=24, ztp="No",
            enabled="Yes", ip=f"192.168.200.{60 + idx}",
            gateway="192.168.200.1",
            **{"system name": name, "physical interface": "eth0"})
        for n, (core, port) in enumerate(links, start=1):
            _row(wb, name, f"B3220 SL1 Port {n}", core, port, "Storage")
        _row(wb, name, "OCP 3.0 NIC SL5 Port 1", "oob-switch-01",
             f"swp{45 + idx}", "OOB / IPMI", split="NA", air="No")
        _row(wb, name, "OCP 3.0 NIC SL5 Port 2", "oob-switch-02",
             f"swp{45 + idx}", "OOB / IPMI", split="NA", air="No")
        # The shipped support hosts' Air-visible BMCs alternate across the
        # OOB pair; swp48 is free on both SN2201s (copper `oob_access`
        # swp1-swp48, data-models/models/switches/sn2201.yaml).
        _row(wb, name, "Server BMC", f"oob-switch-0{idx}", "swp48",
             "OOB / IPMI", split="NA")
    if reuse == "l3_uplink":
        _row(wb, "ext-storage-02", "eth4", "core-02", "swp41s0", "Storage Uplink")
    wb.save(xlsx)


def _parse(root, *extra):
    p, inv = isolated_tree.run_parser(root, ARCH, SITE, *extra)
    return p, p.stdout + p.stderr, inv


def _generate(root):
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{ARCH}/{SITE}/inventory/hosts",
         "-e", f"config_output_dir=../output/{ARCH}/{SITE}/configs"],
        cwd=root, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"
    cfgs = root / "output" / ARCH / SITE / "configs"
    return {c: (cfgs / f"{c}-config.sh").read_text() for c in CORES}


def _netplan(root, inv, host):
    """Render the storage host netplan exactly as era-servers.yml does."""
    gv = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    hv_file = inv / "host_vars" / f"{host}.yml"
    if hv_file.exists():
        gv.update(yaml.safe_load(hv_file.read_text()) or {})
    tpl = root / "roles" / "storage" / "templates" / "interfaces.j2"
    out = jinja2.Environment(trim_blocks=True).from_string(tpl.read_text()).render(inventory_hostname=host, **gv)
    return yaml.safe_load(out)


def _build(tmp_path, **kw):
    root, xlsx = _site(tmp_path)
    _author(xlsx, **kw)
    p, out, inv = _parse(root)
    assert p.returncode == 0, f"validator/parser rejected it:\n{out[-3000:]}"
    return root, inv, out, _generate(root)


def _lines(cfg, pattern):
    return re.findall(rf"^nv set interface \S*{pattern}\S* .*$", cfg, re.M)


def _mask(text):
    return re.sub(r"^# Generated: .*$", "# Generated: <masked>", text, flags=re.M)


# ------------------------------------------- DISCRIMINATING: the toggle key

def test_toggle_rejects_a_non_boolean_value(tmp_path):
    root, xlsx = _site(tmp_path)
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.set_setting(wb, TOGGLE, "Maybe")
    wb.save(xlsx)
    p, out, _ = _parse(root)
    assert p.returncode != 0, f"validator accepted it:\n{out[-2000:]}"
    errors = [ln for ln in out.splitlines() if "\u274c" in ln and TOGGLE in ln]
    assert errors, f"rejected, but no error names {TOGGLE}:\n{out[-3000:]}"


@pytest.mark.parametrize("cell, want", [(None, None), ("", None),
                                        ("No", False), ("Yes", True)])
def test_toggle_reaches_group_vars(tmp_path, cell, want):
    """An explicit value is a real boolean; missing and blank emit nothing,
    so a workbook without the row generates exactly what it did before."""
    root, xlsx = _site(tmp_path)
    if cell is not None:
        wb = openpyxl.load_workbook(xlsx)
        workbook_access.set_setting(wb, TOGGLE, cell)
        wb.save(xlsx)
    p, out, inv = _parse(root, "--skip-validate")
    assert p.returncode == 0, out[-2000:]
    gv = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    assert gv.get(TOGGLE, None) is want, f"{TOGGLE}={gv.get(TOGGLE)!r}, want {want}"
    if want is None:
        assert TOGGLE not in gv and TOGGLE not in (gv.get("common") or {})


@pytest.mark.parametrize("cell, want", [
    (None, True), ("", True), ("   ", True),
    (0, False), (0.0, False), ("0", False), (False, False), ("No", False),
    (1, True), (1.0, True), ("1", True), (True, True), ("Yes", True)])
def test_toggle_decoding_treats_numbers_and_bools_like_their_text(cell, want):
    """Only None or whitespace is missing (legacy MH); a numeric or boolean
    cell means what its text does, so a numeric 0 turns MH off."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import excel_parser
    assert excel_parser.storage_multihoming_enabled({TOGGLE: cell}) is want


_SENTINEL = 987654.25


def _numeric_toggle(tmp_path, raw, **kw):
    """Author the site, then store the toggle as the raw numeric cell `raw`
    (`0.0`, `0E0`, ...): openpyxl would write 0.0 back as the integer 0."""
    root, xlsx = _site(tmp_path)
    _author(xlsx, toggle=_SENTINEL, **kw)
    tmp = xlsx.with_name("raw.xlsx")
    hits = 0
    with zipfile.ZipFile(xlsx) as zi, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for item in zi.infolist():
            data = zi.read(item.filename)
            if item.filename.startswith("xl/worksheets/"):
                new = data.replace(f"<v>{_SENTINEL}</v>".encode(), f"<v>{raw}</v>".encode())
                hits += new != data
                data = new
            zo.writestr(item, data)
    assert hits == 1
    tmp.replace(xlsx)
    return root


@pytest.mark.parametrize("raw, want", [("0", False), ("0.0", False),
                                       ("0E0", False), ("1.0", True)])
def test_numeric_toggle_cell_passes_validation_and_reaches_group_vars(tmp_path, raw, want):
    """The validator and the parser agree: numeric 0 or 0.0 is No, 1.0 is Yes."""
    root = _numeric_toggle(tmp_path, raw)
    p, out, inv = _parse(root)
    assert p.returncode == 0, f"validator/parser rejected {raw}:\n{out[-3000:]}"
    gv = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    assert gv[TOGGLE] is want


def test_toggle_rejects_another_number(tmp_path):
    root = _numeric_toggle(tmp_path, "2")
    p, out, _ = _parse(root)
    assert p.returncode != 0, f"validator accepted 2:\n{out[-2000:]}"
    errors = [ln for ln in out.splitlines() if "\u274c" in ln and TOGGLE in ln]
    assert errors, f"rejected, but no error names {TOGGLE}:\n{out[-3000:]}"


@pytest.mark.parametrize("raw", ["0", "0.0", "0E0"])
def test_numeric_zero_cell_renders_plain_ports_without_esi(tmp_path, raw):
    """An integer or float zero in the Deployment cell is No end to end."""
    root = _numeric_toggle(tmp_path, raw, legs=ONE_LEG)
    p, out, inv = _parse(root)
    assert p.returncode == 0, f"validator/parser rejected {raw}:\n{out[-3000:]}"
    cfg = _generate(root)
    gv = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    assert gv[TOGGLE] is False
    assert re.search(r"^nv set interface swp41s0 bridge domain br_default "
                     r"access 500$", cfg["core-01"], re.M)
    for core in CORES:
        assert "bond41s0" not in cfg[core], f"{core}: storage leg bonded"
    assert not _lines(cfg["core-02"], "swp41s0")


# ------------------------------- DISCRIMINATING: MH off, one authored leg

def test_mh_off_one_leg_renders_a_plain_storage_port(tmp_path):
    _, _, _, cfg = _build(tmp_path, toggle="No", legs=ONE_LEG)
    c1 = cfg["core-01"]
    assert re.search(r"^nv set interface swp41s0 bridge domain br_default "
                     r"access 500$", c1, re.M), "authored leg not in VLAN 500"
    assert "bond41s0" not in c1, "MH-off storage leg still rendered as a bond"
    for core in CORES:
        assert not re.search(r"^nv set interface \S*bond41s0\S* evpn "
                             r"multihoming", cfg[core], re.M), \
            f"{core}: storage ESI/MH lines with MH off"


def test_mh_off_storage_profile_selects_the_leg_not_host_function(tmp_path):
    """A `Storage`-profile leg on a support host is still storage. (A cpu
    host's Storage-profile leg renders nothing with MH on or off; that
    predates ADR-0125 and is out of scope here.)"""
    function = "support"
    _, _, _, cfg = _build(tmp_path, toggle="No", legs=ONE_LEG, function=function)
    assert re.search(r"^nv set interface swp41s0 bridge domain br_default "
                     r"access 500$", cfg["core-01"], re.M), \
        f"Storage-profile leg on a {function} host lost its storage VLAN"
    assert not _lines(cfg["core-02"], "swp41s0")


def test_mh_off_one_leg_host_gets_its_storage_address(tmp_path):
    root, inv, _, _ = _build(tmp_path, toggle="No", legs=ONE_LEG)
    net = _netplan(root, inv, "storage-01")["network"]
    bond = (net.get("bonds") or {}).get("bond0")
    assert bond, f"single-leg storage host has no storage interface: {net}"
    assert len(bond["interfaces"]) == 1
    assert bond["addresses"] and bond["addresses"][0].startswith("172.16.180.")


def test_mh_off_one_leg_host_gets_its_storage_address_on_air(tmp_path):
    """air-deploy.py builds the same one-member bond0 as interfaces.j2."""
    import importlib.util
    root, inv, _, _ = _build(tmp_path, toggle="No", legs=ONE_LEG)
    spec = importlib.util.spec_from_file_location(
        "air_deploy", root / "scripts" / "air-deploy.py")
    air_deploy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(air_deploy)
    gv = yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())
    net = yaml.safe_load(air_deploy._render_server_netplan(
        "storage-01", gv["devices"]["storage-01"], gv["common"]))["network"]
    bond = (net.get("bonds") or {}).get("bond0")
    assert bond, f"Air: single-leg storage host has no storage interface: {net}"
    assert len(bond["interfaces"]) == 1
    assert bond["addresses"] and bond["addresses"][0].startswith("172.16.180.")


def test_mh_off_no_phantom_second_leg(tmp_path):
    """Validator, switch and topology carry nothing for the unauthored leg."""
    root, _, out, cfg = _build(tmp_path, toggle="No", legs=ONE_LEG)
    assert not [ln for ln in out.splitlines() if "\u274c" in ln], out[-3000:]
    phantom = [ln for ln in out.splitlines() if "storage-01" in ln
               and ("\u26a0" in ln or "\u274c" in ln)]
    assert phantom == [], "\n".join(phantom)
    dark = _lines(cfg["core-02"], "(?:bond|swp)41s0")
    assert dark == [], "core-02 configures storage-01's unauthored leg:\n" \
        + "\n".join(dark)


@pytest.mark.parametrize("reuse", ["l3_uplink", "storage"])
def test_mh_off_second_leg_port_is_reusable(tmp_path, reuse):
    """core-02 swp41s0 carries another assignment: not blocked, not
    overwritten, rendered for its new purpose only."""
    root, inv, _, cfg = _build(tmp_path, toggle="No", legs=ONE_LEG, reuse=reuse)
    c2 = cfg["core-02"]
    assert "bond41s0" not in c2, "core-02 still bonds swp41s0 for storage-01"
    if reuse == "l3_uplink":
        assert re.search(r"^nv set interface \S*swp41s0\S* vrf STORAGE$", c2, re.M)
        assert not _lines(c2, "swp41s0 bridge domain")
    else:
        assert re.search(r"^nv set interface swp41s0 bridge domain br_default "
                         r"access 500$", c2, re.M)
        net = _netplan(root, inv, "storage-02")["network"]
        assert net["bonds"]["bond0"]["addresses"][0].startswith("172.16.180.")
    # storage-01's authored leg is untouched by the reuse.
    assert re.search(r"^nv set interface swp41s0 bridge domain br_default "
                     r"access 500$", cfg["core-01"], re.M)


def _expand_swp(spec):
    ports = set()
    for part in spec.split(","):
        lo, _, hi = part.partition("-")
        lo = int(lo.removeprefix("swp"))
        ports.update(range(lo, int(hi.removeprefix("swp") or lo) + 1))
    return ports


def test_fixture_management_ports_are_oob_access_ports(tmp_path):
    """Every Air-visible BMC row the fixture authors lands on a port its OOB
    switch renders as a management access port (Air 2026-11-11: storage-02 on
    oob-switch-01 swp50, an uplink-band port, stayed admin down)."""
    root, _inv, _, _cfg = _build(tmp_path, toggle="No", legs=ONE_LEG, reuse="storage")
    cfgs = root / "output" / ARCH / SITE / "configs"
    wb = openpyxl.load_workbook(root / "input" / ARCH / SITE / f"{ARCH}.xlsx",
                                read_only=True)
    try:
        rows = list(wb["Wiremap"].iter_rows(values_only=True))
    finally:
        wb.close()
    hdr = rows[1]
    a, pa = hdr.index("System Name (A)"), hdr.index("Port (A)")
    z, pz = hdr.index("System Name (Z)"), hdr.index("Port (Z)")
    bmcs = {r[a]: (r[z], r[pz]) for r in rows[2:]
            if r[a] in ("storage-01", "storage-02") and r[pa] == "Server BMC"}
    assert set(bmcs) == {"storage-01", "storage-02"}
    for host, (oob, port) in bmcs.items():
        cfg = (cfgs / f"{oob}-config.sh").read_text()
        access = set()
        for spec in re.findall(r"^nv set interface (\S+) bridge domain "
                               r"br_default access 200$", cfg, re.M):
            access |= _expand_swp(spec)
        assert int(port.removeprefix("swp")) in access, (
            f"{host} BMC on {oob} {port} is not a management access port")


# ------------------------------------------------------------ PRESERVATION

def test_mh_on_output_is_byte_identical_to_baseline(tmp_path):
    root, inv, _, cfg = _build(tmp_path, toggle="Yes")
    net = _YAML_HEADER + yaml.safe_dump(_netplan(root, inv, "storage-01"),
                                        sort_keys=True)
    got = {**{f"{c}-config.sh": _mask(cfg[c]) for c in CORES},
           "storage-01-netplan.yaml": net}
    if os.environ.get("ERA172_WRITE_GOLDEN"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name, text in got.items():
            (GOLDEN / name).write_text(text)
    for name, text in got.items():
        assert text == (GOLDEN / name).read_text(), f"{name} differs from baseline"


@pytest.mark.parametrize("toggle", [None, ""], ids=["missing", "blank"])
def test_missing_or_blank_toggle_is_legacy_mh_byte_for_byte(tmp_path, toggle):
    """No row, or an empty cell, renders the same switch and host bytes as
    the pre-toggle golden: EVPN-MH bonds with an ESI per server."""
    root, inv, _, cfg = _build(tmp_path, toggle=toggle)
    net = _YAML_HEADER + yaml.safe_dump(_netplan(root, inv, "storage-01"),
                                        sort_keys=True)
    got = {**{f"{c}-config.sh": _mask(cfg[c]) for c in CORES},
           "storage-01-netplan.yaml": net}
    for name, text in got.items():
        assert text == (GOLDEN / name).read_text(), f"{name} differs from legacy"


def test_l2_storage_operates_with_mh_off(tmp_path):
    """Both legs authored, toggle No: every authored port is in the storage
    VLAN, the SVI and VNI stand, and the host carries its storage address on
    a two-NIC bond."""
    root, inv, _, cfg = _build(tmp_path, toggle="No")
    for core in CORES:
        c = cfg[core]
        assert re.search(r"^nv set interface (\S+,)?swp41s0(,\S+)? "
                         r"bridge domain br_default access 500$", c, re.M), core
        assert "bond41s0" not in c, f"{core}: storage leg bonded with MH off"
        assert "nv set bridge domain br_default vlan 500 vni 4500" in c, core
        assert "nv set interface vlan500 vrf STORAGE" in c, core
    bond = _netplan(root, inv, "storage-01")["network"]["bonds"]["bond0"]
    assert len(bond["interfaces"]) == 2
    assert bond["addresses"][0].startswith("172.16.180.")


def test_mh_off_narrowing_keeps_a_per_port_breakout():
    """A fully-active port keeps its per-port breakout override (review)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import excel_parser
    roles = {"storage": {"ports": [41, 42], "breakout": 4,
                         "port_overrides": {41: {"breakout": 2}, 42: {"breakout": 1}}}}
    out = excel_parser.build_single_homed_storage_roles(
        roles, {"core-01": {(41, 0), (41, 1), (42, 0)}}, {"core-01": "core"})
    assert out["core-01"]["storage"]["port_overrides"] == {
        41: {"breakout": 2}, 42: {"breakout": 1}}
