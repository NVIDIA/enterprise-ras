# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-210: no VLAN list ever reaches an access command.

A port profile that carries `Allowed VLANs` is a trunk, and a trunk has exactly
one untagged VLAN: `Untagged VLAN` when set, otherwise `Native/Access VLAN`.
Every Trunk profile in every shipped and tagged workbook has one, and so does
every trunk port in the reference and production captures (evidence:
internal-docs/validation-evidence/2026-11-10-era-210-trunk-untagged-vlan.md).

Two Storage Trunk inputs passed validate-excel and then rendered invalid NVUE:

- Native blank, Allowed `200,400,501`: `access 200,400,501` (or no VLAN line);
- Native the text `'300.0'`: a parser ValueError, or `access 300.0`.

Both are now refused by validate-excel with the profile, the cell and the fix,
and refused again by the parser when validation is bypassed
(`GENERATE_SKIP_VALIDATE=1`), in both Wiremap orientations.
"""
import re
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
import isolated_tree  # noqa: E402
import workbook_access  # noqa: E402

NC = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = NC / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _valid_archs import VALID_ARCHS  # noqa: E402

SITES = ("default", "largescale")
ARCH = "2-8-9-800"
ALLOWED = "200,400,501"
_ACCESS_RE = re.compile(r"\bbridge domain (\S+) access\b(.*)$")
_VLAN_ID_RE = re.compile(r"[1-9]\d{0,3}")


def _access_violations(lines):
    """-> lines whose `access` argument is not exactly one VLAN id 1-4094."""
    bad = []
    for line in lines:
        m = _ACCESS_RE.search(line)
        if not m:
            continue
        arg = m.group(2).strip()
        if not (_VLAN_ID_RE.fullmatch(arg) and int(arg) <= 4094):
            bad.append(line)
    return bad


def _config_dirs():
    return [(arch, site, NC / "output" / arch / site / "configs")
            for arch in VALID_ARCHS for site in SITES]


# --- The invariant over every shipped arch ---------------------------------

def test_every_shipped_access_command_names_exactly_one_vlan():
    """Every `bridge domain <d> access <x>` in every committed config of every
    shipped arch and site names one VLAN id. Not vacuous: every cell must have
    configs and the scan must see access lines."""
    seen, bad, missing = 0, [], []
    for arch, site, cfg_dir in _config_dirs():
        configs = sorted(cfg_dir.glob("*.sh"))
        if not configs:
            missing.append(f"{arch}/{site}")
            continue
        for cfg in configs:
            lines = cfg.read_text().splitlines()
            seen += sum(1 for line in lines if _ACCESS_RE.search(line))
            bad += [f"{arch}/{site}/{cfg.name}: {line}"
                    for line in _access_violations(lines)]
    assert not missing, f"shipped cells with no committed configs: {missing}"
    assert seen > 0, "no access commands scanned; the invariant is vacuous"
    assert not bad, "access commands that do not name exactly one VLAN:\n" + "\n".join(bad)


def _vlan_roles(node, path=""):
    """Yield (path, role) for every dict that carries a `vlan` key."""
    if isinstance(node, dict):
        if "vlan" in node:
            yield path, node
        for k, v in node.items():
            yield from _vlan_roles(v, f"{path}.{k}" if path else str(k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _vlan_roles(v, f"{path}[{i}]")


def _trunk_roles_without_untagged(data):
    """-> (path, vlan) for each role whose `vlan` is a list or range but which
    has no integer `vlan_untagged`, and the number of roles scanned."""
    bad, scanned = [], 0
    for path, role in _vlan_roles(data.get("network_roles") or {}, "network_roles"):
        scanned += 1
        vlan = str(role.get("vlan"))
        if ("," in vlan or "-" in vlan) and not isinstance(role.get("vlan_untagged"), int):
            bad.append((path, vlan))
    return bad, scanned


def test_every_shipped_vlan_list_role_has_an_untagged_vlan():
    """In every committed inventory, a role whose `vlan` is a list or range is
    a trunk and must carry an integer `vlan_untagged`: the template renders a
    `vlan` without one as `access <vlan>`."""
    bad, scanned = [], 0
    for arch in VALID_ARCHS:
        for site in SITES:
            inv = NC / "output" / arch / site / "inventory"
            for yml in sorted(inv.glob("*_vars/*.yml")):
                found, n = _trunk_roles_without_untagged(yaml.safe_load(yml.read_text()) or {})
                scanned += n
                bad += [f"{arch}/{site}/{yml.relative_to(inv)} {p}: vlan={v!r}" for p, v in found]
    assert scanned > 0, "no network_roles VLANs scanned; the invariant is vacuous"
    assert not bad, "trunk roles with no untagged VLAN:\n" + "\n".join(bad)


def test_the_scans_flag_exactly_the_era_210_shapes():
    """The two scans above would have caught both ERA-210 renders."""
    lines = [
        "nv set interface bond5s0,bond5s1 bridge domain br_default access 200,400,501",
        "nv set interface bond5s0,bond5s1 bridge domain br_default access 300.0",
        "nv set interface bond5s0,bond5s1 bridge domain br_default access 300-310",
        "nv set interface swp1 bridge domain br_default access 4095",
        "nv set interface swp2 bridge domain br_default access 300",
        "nv set interface bond5s0,bond5s1 bridge domain br_default vlan 200,400,501",
    ]
    assert _access_violations(lines) == lines[:4]
    roles = {"network_roles": {
        "storage": {"vlan": "200,400,501"},
        "support": {"vlan": "200,400", "vlan_untagged": 200},
        "oob": {"vlan": 200},
    }}
    assert _trunk_roles_without_untagged(roles) == ([("network_roles.storage", "200,400,501")], 3)


# --- The two ERA-210 inputs, both Wiremap orientations ----------------------

def _author_storage_trunk(xlsx, native, untagged=None, switch_on_side_a=False,
                          allowed=ALLOWED):
    """The ERA-202 L2 Storage trunk on the 2-8-9-800 csl pair (bond5s0/bond5s1,
    VLAN 501 / VNI 289501 in VRF STORAGE), with the given Native and Untagged.
    Returns the Network Data cell reference of the profile's Native cell.

    With the switch on Wiremap side A the host is on side B, and its port is
    named `eth1`/`eth2`, as in every published switch-on-side-A storage row
    (ERA-209 / !394). A NIC label such as `B3220 SL1 Port 1` on side B never
    produced working host config."""
    wb = openpyxl.load_workbook(xlsx)
    workbook_access.add_vlan(
        wb, vlan=501, **{"fabric name": "Storage", "use": "Storage Network",
                         "vni(d)": 289501, "vrf": "STORAGE",
                         "ip subnet": "192.168.212.0/24",
                         "gateway addr": "192.168.212.1",
                         "dhcp relay client": "No"})
    row = workbook_access.add_port_profile(
        wb, profile="Storage", speed="400G", breakout=2, lanes=4,
        **{"port mode": "Trunk", "native/access vlan": native,
           "allowed vlans": allowed, "untagged vlan": untagged,
           "lacp bypass": "Yes"})
    _ws, cols, _first = workbook_access.section_table(wb, "Network Data", "Port Profiles")
    native_ref = (f"'Network Data'!"
                  f"{openpyxl.utils.get_column_letter(cols['native/access vlan'])}{row}")
    for idx in (1, 2):
        name = f"storage-{idx:02d}"
        workbook_access.add_host(
            wb, function="storage", type="node", prefix=24, ztp="No",
            enabled="Yes", ip=f"192.168.200.{39 + idx}",
            gateway="192.168.200.1",
            **{"system name": name, "physical interface": "eth0",
               "oob vlan": 200})
        links = [(f"B3220 SL1 Port {n}", csl, f"swp5s{idx - 1}", "1", "Yes",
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
                a = (name, f"eth{port[-1]}", "NA")
                a, z = z, a
            workbook_access.add_wiremap_row(wb, **{
                "display in air": air,
                "system name (a)": a[0], "port (a)": a[1],
                "port side (a)": "NA", "cable split (a)": a[2],
                "system name (z)": z[0], "port (z)": z[1],
                "port side (z)": "NA", "cable split (z)": z[2],
                "network profile": profile})
    wb.save(xlsx)
    return native_ref


@pytest.fixture
def scratch(tmp_path):
    """Private tool root with the shipped workbook seeded (ADR-0137)."""
    if not isolated_tree.shipped_workbook(ARCH).exists():
        pytest.skip(f"no committed default workbook for {ARCH}")
    dst = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(dst, ARCH)
    return dst


def _xlsx(dst):
    return dst / "input" / ARCH / "default" / f"{ARCH}.xlsx"


def _run(dst, *args):
    return subprocess.run([sys.executable, *args], cwd=dst,
                          capture_output=True, text=True)


def _generate(dst):
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{ARCH}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{ARCH}/default/configs"],
        cwd=dst, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"
    return {sw: (dst / "output" / ARCH / "default" / "configs" / f"{sw}-config.sh")
            .read_text().splitlines() for sw in ("csl-01", "csl-02")}


ORIENTATIONS = pytest.mark.parametrize(
    "switch_on_side_a", [False, True], ids=["server-on-side-a", "switch-on-side-a"])

BLANK_FIX = (f"profile 'Storage' lists Allowed VLANs '{ALLOWED}' but has no "
             f"Native/Access VLAN and no Untagged VLAN. Enter the trunk's "
             f"untagged VLAN in Native/Access VLAN, or in Untagged VLAN.")
TEXT_FIX = ("Native/Access VLAN '300.0' of profile 'Storage' is not a whole "
            "VLAN number. Enter 300.")
# Native/Access cell -> the one error validate-excel and the parser report.
DEFECTIVE = pytest.mark.parametrize("native, message", [
    (None, BLANK_FIX),
    ("300.0", TEXT_FIX),
], ids=["native-blank", "native-text-300.0"])


def _storage_bridge_lines(cfg):
    return [line for line in cfg
            if line.startswith("nv set interface bond5s0,bond5s1 bridge domain ")]


@DEFECTIVE
@ORIENTATIONS
def test_validate_excel_rejects_the_defective_native(
        scratch, native, message, switch_on_side_a):
    """Exactly one error, naming the cell, the profile and the fix."""
    ref = _author_storage_trunk(_xlsx(scratch), native,
                                switch_on_side_a=switch_on_side_a)
    r = _run(scratch, "scripts/validate_excel.py", str(_xlsx(scratch)))
    errors = [line for line in r.stdout.splitlines() if line.startswith("  ❌  ")]
    assert (r.returncode, errors) == (1, [f"  ❌  [Network Data] {ref}: {message}"]), \
        f"rc={r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}"
    assert "❌  Validation failed: 1 error(s)," in r.stdout


@DEFECTIVE
@ORIENTATIONS
def test_parser_refuses_the_defective_native_and_emits_nothing(
        scratch, native, message, switch_on_side_a):
    """`GENERATE_SKIP_VALIDATE=1` runs the parser with --skip-validate. It must
    stop with the named error, not a traceback, and write no inventory, so
    nothing can render `access 200,400,501` or `access 300.0`."""
    _author_storage_trunk(_xlsx(scratch), native, switch_on_side_a=switch_on_side_a)
    r = _run(scratch, "scripts/excel_parser.py", "--arch", ARCH,
             "--site", "default", "--skip-validate")
    assert "Traceback" not in r.stderr, \
        f"parser crashed: {r.stderr.strip().splitlines()[-1]}"
    if r.returncode == 0:
        emitted = {sw: _storage_bridge_lines(cfg) for sw, cfg in _generate(scratch).items()}
        pytest.fail(f"parser accepted the profile; storage bond lines emitted: {emitted}")
    assert (r.returncode, r.stderr.strip().splitlines()[-1:]) == \
        (1, [f"❌ Port Profiles: {message}"]), \
        f"rc={r.returncode}\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}"
    out = scratch / "output" / ARCH / "default"
    assert not (out / "inventory" / "host_vars" / "csl-01.yml").exists()
    assert not list(out.glob("configs/*.sh"))


@pytest.mark.parametrize("native, fix", [
    ("300,", "Enter 300."),
    (",300", "Enter 300."),
    ("+300", "Enter 300."),
    (",", "Enter one VLAN number as digits, e.g. 300."),
], ids=["trailing-comma", "leading-comma", "plus-sign", "comma-only"])
def test_validate_excel_and_the_parser_agree_on_non_digit_native_text(
        scratch, native, fix):
    """Text the parser refuses must not pass validate-excel: `validate_port_profiles`
    drops empty comma tokens and accepts a signed int, so `'300,'` used to pass
    validation and then stop generate."""
    ref = _author_storage_trunk(_xlsx(scratch), native)
    r = _run(scratch, "scripts/validate_excel.py", str(_xlsx(scratch)))
    errors = [line for line in r.stdout.splitlines() if line.startswith("  ❌  ")]
    assert (r.returncode, errors) == (1, [
        f"  ❌  [Network Data] {ref}: Native/Access VLAN {native!r} of profile "
        f"'Storage' is not a whole VLAN number. {fix}"]), \
        f"rc={r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}"
    r = _run(scratch, "scripts/excel_parser.py", "--arch", ARCH,
             "--site", "default", "--skip-validate")
    assert r.returncode == 1 and "Traceback" not in r.stderr, r.stderr[-1500:]
    assert r.stderr.strip().splitlines()[-1].startswith(
        f"❌ Port Profiles: Native/Access VLAN {native!r} of profile 'Storage' "
        f"is not a whole VLAN number."), r.stderr[-1500:]


@ORIENTATIONS
def test_blank_native_with_untagged_vlan_renders_exactly_the_trunk(
        scratch, switch_on_side_a):
    """Not over-rejected: `Untagged VLAN` alone names the trunk's untagged
    VLAN, so blank Native + Untagged 300 is accepted and the storage bond gets
    exactly `vlan 200,400,501` + `untagged 300` on both switches, in both
    orientations (switch-on-side-a relies on ERA-202's storage trunk rendering)."""
    _author_storage_trunk(_xlsx(scratch), None, untagged="300",
                          switch_on_side_a=switch_on_side_a)
    r = _run(scratch, "scripts/excel_parser.py", "--arch", ARCH, "--site", "default")
    assert r.returncode == 0, f"validate/parse failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"
    for switch, cfg in _generate(scratch).items():
        assert _storage_bridge_lines(cfg) == [
            f"nv set interface bond5s0,bond5s1 bridge domain br_default vlan {ALLOWED}",
            "nv set interface bond5s0,bond5s1 bridge domain br_default untagged 300",
        ], switch
        assert not _access_violations(cfg), (switch, _access_violations(cfg))


@ORIENTATIONS
def test_whitespace_padded_native_text_renders_trimmed(scratch, switch_on_side_a):
    """The one accepted-input byte change: Native text `' 300 '` with no Allowed
    VLANs is accepted and renders `access 300`, not `access  300 ` (the
    parser keeps the trimmed digits)."""
    _author_storage_trunk(_xlsx(scratch), " 300 ", allowed=None,
                          switch_on_side_a=switch_on_side_a)
    r = _run(scratch, "scripts/excel_parser.py", "--arch", ARCH, "--site", "default")
    assert r.returncode == 0, f"validate/parse failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}"
    for switch, cfg in _generate(scratch).items():
        assert _storage_bridge_lines(cfg) == [
            "nv set interface bond5s0,bond5s1 bridge domain br_default access 300",
        ], switch


@pytest.mark.parametrize("field, value", [
    ("allowed vlans", "200"),
    ("untagged vlan", "300.0"),
], ids=["allowed-200", "untagged-text-300.0"])
def test_an_l3_profile_with_an_ignored_l2_field_still_passes(scratch, field, value):
    """An L3 port is unbridged: Allowed VLANs and Untagged VLAN on it are
    ignored with a warning (`validate_port_profiles`), not a trunk with no
    untagged VLAN. Neither ERA-210 check applies to the shipped L3
    `Storage Uplink` profile (VRF STORAGE, Native blank) given one."""
    wb = openpyxl.load_workbook(_xlsx(scratch))
    ws, cols, first = workbook_access.section_table(wb, "Network Data", "Port Profiles")
    row = next(r for r in range(first, ws.max_row + 1)
               if ws.cell(r, cols["profile"]).value == "Storage Uplink")
    assert (ws.cell(row, cols["port mode"]).value,
            ws.cell(row, cols["native/access vlan"]).value) == ("L3", None)
    ws.cell(row, cols[field]).value = value
    wb.save(_xlsx(scratch))
    r = _run(scratch, "scripts/validate_excel.py", str(_xlsx(scratch)))
    errors = [line for line in r.stdout.splitlines() if line.startswith("  ❌  ")]
    assert (r.returncode, errors) == (0, []), \
        f"rc={r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}"
    label = {"allowed vlans": "Allowed VLANs", "untagged vlan": "Untagged VLAN"}[field]
    assert f"('Storage Uplink'): Port Mode = L3 but '{label}' is set ({value!r}). " \
           f"L3 ports are unbridged; the value is ignored." in r.stdout, r.stdout[-3000:]

    r = _run(scratch, "scripts/excel_parser.py", "--arch", ARCH,
             "--site", "default", "--skip-validate")
    assert r.returncode == 0, r.stderr[-1500:]
