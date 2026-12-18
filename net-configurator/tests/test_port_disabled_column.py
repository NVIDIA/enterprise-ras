# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ADR-0143: the Wiremap `Port Disabled` column (ERA-186).

`Port Disabled = Yes` disables every populated endpoint of the row (A only,
Z only or both) and leaves the row's Network Profile in charge of everything
else. Each scenario is authored on a copy of a shipped workbook, so the
shipped rows themselves are the fixtures.
"""
import difflib
import re
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent))
SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import isolated_tree  # noqa: E402
import workbook_access as wa  # noqa: E402

ARCH = "2-4-3-200"
GL_ARCH = "2-8-9-800"
DOWN_RE = re.compile(r"^nv set interface (\S+) link state down$", re.M)
UP_RE = re.compile(r"^nv set interface (\S+) link state up$")


# ------------------------------------------------------------ authoring

def _wiremap(wb):
    ws, cols, first = wa.sheet_table(wb, "Wiremap")
    if "port disabled" not in cols:
        ws.cell(first - 1, max(cols.values()) + 1, "Port Disabled")
        ws, cols, first = wa.sheet_table(wb, "Wiremap")
    return ws, cols, first


def _row(wb, a=None, z=None):
    ws, cols, first = _wiremap(wb)
    for r in range(first, ws.max_row + 1):
        ra = (ws.cell(r, cols["system name (a)"]).value, ws.cell(r, cols["port (a)"]).value)
        rz = (ws.cell(r, cols["system name (z)"]).value, ws.cell(r, cols["port (z)"]).value)
        if (a is None or ra == a) and (z is None or rz == z):
            return r
    raise AssertionError(f"no Wiremap row A={a} Z={z}")


def _set(wb, r, **fields):
    ws, cols, _ = _wiremap(wb)
    for name, value in fields.items():
        ws.cell(r, cols[name.replace("_", " ")]).value = value


def _blank_a(wb, r):
    _set(wb, r, **{"system_name (a)": None, "port_(a)": None})


def _z_to_a(wb, r):
    """Author row `r`'s Z endpoint on side A instead, Z blank (its A-only twin)."""
    ws, cols, _ = _wiremap(wb)
    for field in ("system name", "port", "port side", "cable split"):
        a, z = cols.get(f"{field} (a)"), cols.get(f"{field} (z)")
        if a and z:
            ws.cell(r, a).value, ws.cell(r, z).value = ws.cell(r, z).value, None


def _author_mixed(wb, value, z_as_a=False):
    """Rows covering both-ends, A-only and Z-only across six profiles.
    `z_as_a` authors the Z-only rows as their A-only twins."""
    # Both ends, host + switch: CPU/In-Band Network.
    _set(wb, _row(wb, a=("su-01-node-01", "B3220 PCIe Slot 6 Port 1")),
         port_disabled=value)
    # Both ends, two switches: ISL.
    _set(wb, _row(wb, a=("core-01", "swp27s0"), z=("core-02", "swp27s0")),
         port_disabled=value)
    # Z only: Edge Uplink and Support with the A side blanked.
    for z in (("core-01", "swp64s0"), ("core-01", "swp25s0")):
        r = _row(wb, z=z)
        _z_to_a(wb, r) if z_as_a else _blank_a(wb, r)
        _set(wb, r, port_disabled=value)
    # A only: the Storage Uplink switch port moved to A, Z blanked.
    r = _row(wb, z=("core-01", "swp62s0"))
    _set(wb, r, **{"system_name (a)": "core-01", "port_(a)": "swp62s0",
                   "system_name (z)": None, "port_(z)": None,
                   "port_disabled": value})
    # Both ends, switch + BMC: OOB / IPMI.
    _set(wb, _row(wb, a=("su-01-node-01", "OCP 3.0 NIC Port 1")),
         port_disabled=value)


def _seeded(tmp_path, arch, author, value, name):
    root = isolated_tree.context_tree(tmp_path / name)
    xlsx = isolated_tree.seed_site(root, arch)
    wb = openpyxl.load_workbook(xlsx)
    author(wb, value)
    wb.save(xlsx)
    return root, xlsx


def _parse(root, arch):
    p, inv = isolated_tree.run_parser(root, arch, "default", "--skip-validate")
    assert p.returncode == 0, f"parser failed:\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}"
    return inv


def _generate(root, arch):
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{arch}/default/inventory/hosts",
         "-e", f"config_output_dir=../output/{arch}/default/configs"],
        cwd=root, capture_output=True, text=True)
    assert gen.returncode == 0, f"generate failed:\n{gen.stdout[-1500:]}\n{gen.stderr[-1500:]}"
    return root / "output" / arch / "default" / "configs"


def _hv(inv, host):
    return yaml.safe_load((inv / "host_vars" / f"{host}.yml").read_text()) or {}


def _down(inv, host):
    value = _hv(inv, host).get("interfaces_down") or ""
    return set(filter(None, str(value).split(",")))


def _strip_disable(data):
    if isinstance(data, dict):
        return {k: _strip_disable(v) for k, v in data.items()
                if k not in ("interfaces_down", "access_ports_up")}
    if isinstance(data, list):
        return [_strip_disable(v) for v in data]
    return data


def _inventory(inv):
    out = {}
    for f in sorted(inv.rglob("*.yml")):
        out[str(f.relative_to(inv))] = _strip_disable(yaml.safe_load(f.read_text()))
    return out


@pytest.fixture(scope="module")
def mixed(tmp_path_factory):
    """`Yes` and its `No` twin. The profile path drops a Z-only `No` row
    (unchanged; release owner, 2026-11-16, Q2(b)), so the twin's Z-only rows
    are authored A-only: that is the profile config a Z-only `Yes` row keeps."""
    tmp = tmp_path_factory.mktemp("port_disabled")
    out = {}
    for value in ("Yes", "No"):
        root, _ = _seeded(tmp, ARCH, lambda wb, v: _author_mixed(wb, v, z_as_a=v == "No"),
                          value, value)
        inv = _parse(root, ARCH)
        out[value] = (root, inv, _generate(root, ARCH))
    return out


# ------------------------------------------------------------ parser

def test_yes_disables_every_populated_switch_endpoint(mixed):
    _, inv, _ = mixed["Yes"]
    assert _down(inv, "core-01") == {"swp1s0", "swp27s0", "swp64s0", "swp25s0", "swp62s0"}
    assert _down(inv, "core-02") == {"swp27s0"}
    assert _down(inv, "oob-switch-01") == {"swp1"}


def test_no_disables_nothing(mixed):
    _, inv, _ = mixed["No"]
    for host in ("core-01", "core-02", "oob-switch-01"):
        assert "interfaces_down" not in _hv(inv, host)


def test_profile_independent_of_port_disabled(mixed):
    """Yes vs No changes nothing in the inventory except the disable lists."""
    assert _inventory(mixed["Yes"][1]) == _inventory(mixed["No"][1])


def test_host_nic_on_disabled_row_stays_configured(mixed):
    """Release owner, 2026-11-16: nc-v9 disables only the switch end. The
    host's devices entry (its netplan input) is identical to the `No` twin."""
    def devices(inv):
        return yaml.safe_load((inv / "group_vars" / "all" / "main.yml").read_text())["devices"]
    yes, no = devices(mixed["Yes"][1]), devices(mixed["No"][1])
    assert yes == no
    assert not any("interfaces_down" in d for d in yes.values())


# ------------------------------------------------------------ rendering

@pytest.mark.parametrize("host", ["core-01", "core-02", "oob-switch-01"])
def test_switch_config_is_profile_config_plus_link_down(mixed, host):
    yes = (mixed["Yes"][2] / f"{host}-config.sh").read_text()
    no = (mixed["No"][2] / f"{host}-config.sh").read_text()
    assert not DOWN_RE.search(no)
    downs = DOWN_RE.findall(yes)
    assert downs, f"{host}: no `link state down` line"
    assert set(",".join(downs).split(",")) == _down(mixed["Yes"][1], host)
    # The only other differences allowed are the render timestamp and the
    # disable block's banner: every profile line is unchanged.
    allowed = re.compile(r"^(|#=+|# Disabled Interfaces.*|.*\d{4}-\d\d-\d\dT[\d:]+Z.*)$")
    diff = [ln for ln in difflib.unified_diff(no.splitlines(), yes.splitlines(),
                                              lineterm="", n=0)
            if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    # An OOB switch leaves its disabled access ports out of the access
    # `link state up` range (Test 7, oob-switch-02 swp48), so that one line
    # changes to exactly the range minus the disabled ports.
    from excel_parser import access_ports_excluding
    ups = [ln for ln in diff if UP_RE.match(ln[1:])]
    if ups:
        assert host.startswith("oob-switch"), ups
        (old_up,) = [UP_RE.match(ln[1:]).group(1) for ln in ups if ln[0] == "-"]
        (new_up,) = [UP_RE.match(ln[1:]).group(1) for ln in ups if ln[0] == "+"]
        assert new_up == access_ports_excluding(old_up, sorted(_down(mixed["Yes"][1], host)))
    assert [ln for ln in diff if not (DOWN_RE.match(ln[1:]) and ln[0] == "+")
            and not UP_RE.match(ln[1:]) and not allowed.match(ln[1:])] == []
    assert "breakout disabled" not in "\n".join(
        ln for ln in yes.splitlines() if any(p + " " in ln for p in downs))


def _author_gl_z_only(wb, value):
    r = _row(wb, z=("gsl-plane1-01", "swp1s0"))
    _blank_a(wb, r)
    _set(wb, r, port_disabled=value)


def test_z_only_gpu_row_disables_gl_switch_port(tmp_path):
    root, _ = _seeded(tmp_path, GL_ARCH, _author_gl_z_only, "Yes", "gl")
    inv = _parse(root, GL_ARCH)
    assert _down(inv, "gsl-plane1-01") == {"swp1s0"}
    cfg = (_generate(root, GL_ARCH) / "gsl-plane1-01-config.sh").read_text()
    assert DOWN_RE.findall(cfg) == ["swp1s0"]


# Release owner, 2026-11-16, Q2(b): a Z-only `Yes` row keeps its profile config
# and adds `link state down`, exactly as an A-only row; a Z-only `No` or blank
# row is unchanged.
Z_ONLY = (("core-01", "swp64s0"), ("core-01", "swp25s0"))   # Edge Uplink, Support
STAMP = re.compile(r"\d{4}-\d\d-\d\dT[\d:]+Z")


def _author_z_only(wb, value, z_as_a):
    for z in Z_ONLY:
        r = _row(wb, z=z)
        _z_to_a(wb, r) if z_as_a else _blank_a(wb, r)
        _set(wb, r, port_disabled=value)


@pytest.fixture(scope="module")
def z_only(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("z_only")
    out = {}
    for name, value, z_as_a in (("z-yes", "Yes", False), ("a-yes", "Yes", True),
                                ("a-no", "No", True), ("z-no", "No", False),
                                ("z-blank", None, False)):
        root, _ = _seeded(tmp, ARCH, lambda wb, v, a=z_as_a: _author_z_only(wb, v, a),
                          value, name)
        inv = _parse(root, ARCH)
        cfg = (_generate(root, ARCH) / "core-01-config.sh").read_text()
        out[name] = (inv, [ln for ln in cfg.splitlines() if not STAMP.search(ln)])
    return out


def _mentions(lines, port):
    return [ln for ln in lines if re.search(rf"(^|[ ,]){port}([ ,]|$)", ln)]


def test_z_only_yes_row_renders_like_its_a_only_twin(z_only):
    assert z_only["z-yes"][1] == z_only["a-yes"][1]
    assert _inventory(z_only["z-yes"][0]) == _inventory(z_only["a-yes"][0])
    assert _down(z_only["z-yes"][0], "core-01") == {"swp64s0", "swp25s0"}


@pytest.mark.parametrize("port", ["swp64s0", "swp25s0"])
def test_z_only_yes_row_keeps_profile_lines_plus_link_down(z_only, port):
    yes, profile = z_only["z-yes"][1], z_only["a-no"][1]
    kept = _mentions(profile, port)
    assert kept, f"{port}: the A-only `No` row renders no profile lines"
    assert [ln for ln in kept if ln not in yes] == []
    assert port in ",".join(DOWN_RE.findall("\n".join(yes))).split(",")
    if port == "swp64s0":
        assert "nv set vrf EXIT router bgp neighbor swp64s0 peer-group exit" in yes


def test_z_only_no_or_blank_row_is_unchanged(z_only):
    """Today's behaviour, kept: the profile path drops a Z-only row unless it
    is `Yes`, so the port gets no profile lines and is not disabled."""
    no, blank = z_only["z-no"], z_only["z-blank"]
    assert no[1] == blank[1]
    assert _inventory(no[0]) == _inventory(blank[0])
    assert not DOWN_RE.search("\n".join(no[1]))
    assert _mentions(no[1], "swp64s0") == []
    assert "interfaces_down" not in _hv(no[0], "core-01")


def test_every_switch_template_renders_interfaces_down():
    roles = SCRIPTS_DIR.parent / "roles"
    for tpl in ("core/templates/core_nvue_cli.j2", "gl/templates/gl_nvue_cli.j2",
                "spine/templates/spine_nvue_cli.j2",
                "oob-switch/templates/oob_nvue_cli.j2"):
        text = (roles / tpl).read_text()
        assert "{% if interfaces_down is defined and interfaces_down | length > 0 %}" in text, tpl
        assert "nv set interface {{ interfaces_down }} link state down" in text, tpl


def test_host_netplan_templates_do_not_disable():
    roles = SCRIPTS_DIR.parent / "roles"
    for tpl in ("nodes", "storage", "support"):
        text = (roles / tpl / "templates" / "interfaces.j2").read_text()
        assert "activation-mode" not in text, tpl
        assert "interfaces_down" not in text, tpl


# ------------------------------------------------------------ validator

def _validate(tmp_path, author, name="v"):
    import validate_excel
    root = isolated_tree.context_tree(tmp_path / name)
    xlsx = isolated_tree.seed_site(root, ARCH)
    wb = openpyxl.load_workbook(xlsx)
    _wiremap(wb)
    author(wb)
    wb.save(xlsx)
    return validate_excel.validate_excel(xlsx)


def _errors(result, needle):
    return [e for e in result.errors if needle in e]


def _warnings(result, needle):
    return [w for w in result.warnings if needle in w]


VARIANTS = {
    # name: (A endpoint, Z endpoint) on a CPU/In-Band row.
    "both": (("su-01-node-01", "B3220 PCIe Slot 6 Port 1"), ("core-01", "swp1s0")),
    "a_only": (("core-01", "swp1s0"), (None, None)),
    "z_only": ((None, None), ("core-01", "swp1s0")),
}


def _variant(wb, variant, value):
    a, z = VARIANTS[variant]
    r = _row(wb, z=("core-01", "swp1s0"))
    _set(wb, r, **{"system_name (a)": a[0], "port_(a)": a[1],
                   "system_name (z)": z[0], "port_(z)": z[1],
                   "port_disabled": value})
    return r


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_port_disabled_value_must_be_yes_no(tmp_path, variant):
    res = _validate(tmp_path, lambda wb: _variant(wb, variant, "Y"))
    assert _errors(res, "Port Disabled is 'Y'. Enter Yes or No (blank = No)."), res.errors


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_valid_variants_raise_no_port_disabled_error(tmp_path, variant):
    res = _validate(tmp_path, lambda wb: _variant(wb, variant, "yes"))
    assert not _errors(res, "Port Disabled"), res.errors


def test_port_disabled_needs_a_populated_endpoint(tmp_path):
    def author(wb):
        r = _variant(wb, "both", "Yes")
        _set(wb, r, **{"system_name (a)": None, "port_(a)": None, "port_(z)": None})
    res = _validate(tmp_path, author)
    assert _errors(res, "Port Disabled is Yes but neither endpoint has a System Name and Port"), res.errors


def test_port_disabled_on_8x_consumed_port_is_error(tmp_path):
    def author(wb):
        wa.add_wiremap_row(wb, **{"display in air": "No", "system name (a)": "core-02", "port (a)": "swp60",
                                  "network profile": "Edge Uplink",
                                  "port disabled": "Yes"})
    res = _validate(tmp_path, author)
    assert _errors(res, "core-02 swp60 is consumed by the 8x breakout on swp59"), res.errors


def test_port_disabled_on_missing_port_is_error(tmp_path):
    def author(wb):
        wa.add_wiremap_row(wb, **{"display in air": "No", "system name (z)": "core-01", "port (z)": "swp65",
                                  "network profile": "Edge Uplink",
                                  "port disabled": "Yes"})
    res = _validate(tmp_path, author)
    assert _errors(res, "Port Disabled on core-01 swp65"), res.errors


def test_same_endpoint_conflicting_port_disabled_is_error(tmp_path):
    def author(wb):
        _variant(wb, "both", "Yes")
        wa.add_wiremap_row(wb, **{"display in air": "No", "system name (z)": "core-01", "port (z)": "swp1s0",
                                  "network profile": "CPU/In-Band Network",
                                  "port disabled": "No"})
    res = _validate(tmp_path, author)
    assert _errors(res, "core-01 swp1s0 has Port Disabled Yes in row"), res.errors


E6_REMEDY = ("Remove the port from disabled_ports. To keep the port down, set "
             "Port Disabled = Yes on the Wiremap row instead.")


def test_field_port_used_by_row_is_error(tmp_path):
    res = _validate(tmp_path, lambda wb: wa.set_setting(wb, "disabled_ports", "1"))
    errs = _errors(res, "disabled_ports lists port 1")
    assert errs, res.errors
    assert all(e.endswith(E6_REMEDY) for e in errs), errs


@pytest.mark.parametrize("value", [None, "", "No"])
@pytest.mark.parametrize("yes_first", [True, False], ids=["yes_first", "yes_second"])
def test_same_endpoint_yes_and_no_or_blank_is_error(tmp_path, value, yes_first):
    # Blank means No, so Yes on one row and blank on another is E5, in either row order.
    rows = {}

    def author(wb):
        first = _variant(wb, "both", "Yes" if yes_first else value)
        second = wa.add_wiremap_row(wb, **{"display in air": "No", "system name (z)": "core-01",
                                           "port (z)": "swp1s0",
                                           "network profile": "CPU/In-Band Network",
                                           "port disabled": value if yes_first else "Yes"})
        rows["yes"], rows["no"] = (first, second) if yes_first else (second, first)
    res = _validate(tmp_path, author)
    assert _errors(res, f"core-01 swp1s0 has Port Disabled Yes in row {rows['yes']} "
                        f"and No in row {rows['no']}."), res.errors


def test_field_port_used_by_yes_row_is_error(tmp_path):
    # A Yes row keeps its profile config, which names the port the field removes.
    def author(wb):
        _variant(wb, "both", "Yes")
        wa.set_setting(wb, "disabled_ports", "1")
    res = _validate(tmp_path, author)
    errs = _errors(res, "cables core-01 swp1s0.")
    assert errs, res.errors
    # Yes rows fail E6 too, so the remedy must not offer Port Disabled = Yes on its own.
    assert all(e.endswith(E6_REMEDY) for e in errs), errs
    assert not _errors(res, "or set Port Disabled = Yes on that row"), res.errors


def test_legacy_field_warns_deprecated(tmp_path):
    res = _validate(tmp_path, lambda wb: wa.set_setting(wb, "disabled_ports", "60"))
    assert _warnings(res, "disabled_ports is deprecated (ADR-0143)"), res.warnings
    # nc-v10 (release owner, 2026-11-16): a set value is rejected, never ignored.
    assert _warnings(res, "A set value is rejected in nc-v10"), res.warnings
    # Where the field reaches (excel_parser.generate_group_vars, generate_host_vars).
    assert _warnings(res, "It sets interfaces_disabled in group_vars core.yml, csl.yml "
                          "and cl.yml, and in the host_vars of a core/csl/cl switch only "
                          "when the Wiremap gives it no direct interfaces"), res.warnings


@pytest.mark.parametrize("profile,warns", [
    ("Port Disabled by Neighbor", True), ("Disabled", True), ("Unused", False)])
def test_legacy_profile_marker_warns(tmp_path, profile, warns):
    res = _validate(tmp_path, lambda wb: _set(
        wb, _row(wb, z=("core-01", "swp1s0")), network_profile=profile),
        name=profile.replace(" ", "_"))
    hits = _warnings(res, "disables the port the old way (ADR-0143)")
    assert bool(hits) is warns, res.warnings
    if hits:
        # Release owner, 2026-11-16, Q3(a): warn in nc-v9, reject in nc-v10.
        assert "rejected in nc-v10" in str(hits) and "Port Disabled = Yes" in str(hits), hits


def test_default_disabled_interfaces_warns(capsys):
    """Q3(a): the parser's DEFAULT_DISABLED_INTERFACES fallback warns (W2)
    wherever it reaches a switch, and is rejected in nc-v10."""
    import excel_parser
    assert excel_parser.default_disabled_interfaces("2-4-3-200", "core-01") == [60, 62, 64]
    out = capsys.readouterr().out
    for text in ("core-01", "DEFAULT_DISABLED_INTERFACES", "ADR-0143",
                 "rejected in nc-v10", "Port Disabled = Yes"):
        assert text in out, out
    assert excel_parser.default_disabled_interfaces("2-4-5-400", "core-01") is None
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("value", ["Yes", "No"])
def test_host_endpoint_of_disabled_row_warns_it_stays_configured(tmp_path, value):
    res = _validate(tmp_path, lambda wb: _author_mixed(wb, value), name=value)
    for nic, switch in (("B3220 PCIe Slot 6 Port 1", "core-01"),
                        ("OCP 3.0 NIC Port 1", "oob-switch-01")):
        hits = _warnings(res, f"su-01-node-01 {nic} stays configured")
        assert bool(hits) is (value == "Yes"), res.warnings
        if hits:
            assert "re-enabled" in str(hits) and switch in str(hits), hits
    assert not _warnings(res, "gets no generated config"), res.warnings


def test_unrendered_endpoint_warns(tmp_path):
    def author(wb):
        _set(wb, _row(wb, a=("su-01-node-01", "OCP 3.0 NIC Port 1")), port_disabled="Yes")
        _set(wb, _row(wb, a=("ext-storage-01", "eth1")), port_disabled="Yes")
    res = _validate(tmp_path, author)
    # Both rows also have a switch end, so the BMC and the external peer
    # are named as left configured (release owner, 2026-11-16).
    assert _warnings(res, "su-01-node-01 OCP 3.0 NIC Port 1 stays configured"), res.warnings
    assert _warnings(res, "ext-storage-01 eth1 stays configured"), res.warnings
    assert not _errors(res, "Port Disabled"), res.errors


@pytest.mark.parametrize("variant", ["a_only", "z_only"])
def test_single_endpoint_host_row_warns(tmp_path, variant):
    def author(wb):
        r = _row(wb, z=("core-01", "swp1s0"))
        host = ("su-01-node-01", "B3220 PCIe Slot 6 Port 1")
        a, z = (host, (None, None)) if variant == "a_only" else ((None, None), host)
        _set(wb, r, **{"system_name (a)": a[0], "port_(a)": a[1],
                       "system_name (z)": z[0], "port_(z)": z[1],
                       "port_disabled": "Yes"})
    res = _validate(tmp_path, author)
    assert _warnings(res, "su-01-node-01 B3220 PCIe Slot 6 Port 1 gets no generated config"), res.warnings


# ------------------------------------------------------------ schema

def test_intake_layout_has_port_disabled_after_display_in_air():
    import intake_layout
    i = intake_layout.WIREMAP_HEADERS.index("Display in Air")
    assert intake_layout.WIREMAP_HEADERS[i + 1] == "Port Disabled"
    assert intake_layout.WIREMAP_COLUMN_MAP["Port Disabled"] == "Port Disabled"


def test_intake_to_legacy_carries_port_disabled():
    import intake_to_legacy
    assert "Port Disabled" in intake_to_legacy.WIRE_MAP_HEADERS


def test_workbook_without_column_reads_as_all_no(tmp_path):
    """A workbook that predates the column parses with nothing disabled."""
    root = isolated_tree.context_tree(tmp_path)
    isolated_tree.seed_site(root, ARCH)
    inv = _parse(root, ARCH)
    for f in (inv / "host_vars").glob("*.yml"):
        assert "interfaces_down" not in (yaml.safe_load(f.read_text()) or {}), f.name


@pytest.mark.parametrize("xlsx", isolated_tree.published_workbooks(),
                         ids=lambda p: "/".join(Path(p).parts[-3:-1]))
def test_shipped_workbooks_have_column_and_no_legacy_field(xlsx):
    wb = openpyxl.load_workbook(xlsx, read_only=False)
    _, cols, _ = wa.sheet_table(wb, "Wiremap")
    assert "port disabled" in cols
    assert not wa.settings(wb).get("disabled_ports")


# ------------------------------------------------------------ conversion

def _legacy_with_z_only(tmp_path, value):
    """The frozen legacy sample with rows 2 and 3 made Z-only; only row 2
    sets Port Disabled. Row 3 is the unchanged case: a Z-only row without
    Port Disabled is still not a link."""
    from conftest import LEGACY_SAMPLE
    wb = openpyxl.load_workbook(LEGACY_SAMPLE)
    ws = wb["Wire Map"]
    col = ws.max_column + 1
    ws.cell(1, col, "Port Disabled")
    assert (ws.cell(2, 6).value, ws.cell(2, 7).value) == ("csl-01", "swp1s0")
    assert (ws.cell(3, 6).value, ws.cell(3, 7).value) == ("csl-02", "swp1s0")
    for r in (2, 3):
        ws.cell(r, 2).value = ws.cell(r, 3).value = None
    ws.cell(2, col, value)
    path = tmp_path / "legacy.xlsx"
    wb.save(path)
    return path


def _z_only_rows(path):
    ws, cols, first = wa.sheet_table(openpyxl.load_workbook(path), "Wiremap")
    return {(ws.cell(r, cols["system name (z)"]).value, ws.cell(r, cols["port (z)"]).value):
            ws.cell(r, cols["port disabled"]).value
            for r in range(first, ws.max_row + 1)
            if not ws.cell(r, cols["system name (a)"]).value
            and ws.cell(r, cols["system name (z)"]).value}


@pytest.mark.parametrize("value", ["Yes", "Maybe"])
def test_convert_keeps_z_only_row_that_sets_port_disabled(tmp_path, value):
    """`Maybe` survives too, so validate-excel can reject it (E1)."""
    from convert_workbook import convert
    out = tmp_path / "intake.xlsx"
    convert(_legacy_with_z_only(tmp_path, value), out)
    assert _z_only_rows(out) == {("csl-01", "swp1s0"): value}


def test_converted_z_only_row_disables_the_switch_port(tmp_path):
    from conftest import LEGACY_SAMPLE_ARCH
    from convert_workbook import convert
    root = isolated_tree.context_tree(tmp_path / "tree")
    xlsx = isolated_tree.seed_site(root, LEGACY_SAMPLE_ARCH)
    convert(_legacy_with_z_only(tmp_path, "Yes"), xlsx)
    inv = _parse(root, LEGACY_SAMPLE_ARCH)
    assert _down(inv, "csl-01") == {"swp1s0"}
    assert not _down(inv, "csl-02")
    cfg = (_generate(root, LEGACY_SAMPLE_ARCH) / "csl-01-config.sh").read_text()
    assert DOWN_RE.findall(cfg) == ["swp1s0"]
