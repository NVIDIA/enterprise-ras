# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-217: a switch port's capitalisation never changes what Port Disabled does.

The validator accepts `SWP1s0` as `swp1s0` (ERA-96). Generation must read it
the same way: a workbook that differs from its lowercase twin only in the
case of switch-port tokens produces the same inventory, `interfaces_down`
included, whichever endpoint side carries the token.
"""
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


def _cols(wb):
    ws, cols, first = wa.sheet_table(wb, "Wiremap")
    return ws, cols, first


def _row(wb, a=None, z=None):
    ws, cols, first = _cols(wb)
    for r in range(first, ws.max_row + 1):
        ra = (ws.cell(r, cols["system name (a)"]).value, ws.cell(r, cols["port (a)"]).value)
        rz = (ws.cell(r, cols["system name (z)"]).value, ws.cell(r, cols["port (z)"]).value)
        if (a is None or ra == a) and (z is None or rz == z):
            return r
    raise AssertionError(f"no Wiremap row A={a} Z={z}")


def _set(wb, r, **fields):
    ws, cols, _ = _cols(wb)
    for name, value in fields.items():
        ws.cell(r, cols[name]).value = value


def _author(wb, spell, repeat):
    """Yes rows whose switch ports are spelt by `spell`:
    Z side (host + switch), both sides (ISL), A side only (Storage Uplink),
    and a second Yes row repeating the first row's port, spelt by `repeat`."""
    _set(wb, _row(wb, z=("core-01", "swp1s0")),
         **{"port (z)": spell("swp1s0"), "port disabled": "Yes"})
    _set(wb, _row(wb, a=("core-01", "swp27s0"), z=("core-02", "swp27s0")),
         **{"port (a)": spell("swp27s0"), "port (z)": spell("swp27s0"),
            "port disabled": "Yes"})
    _set(wb, _row(wb, z=("core-01", "swp62s0")),
         **{"system name (a)": "core-01", "port (a)": spell("swp62s0"),
            "system name (z)": None, "port (z)": None, "port disabled": "Yes"})
    wa.add_wiremap_row(wb, **{"display in air": "No", "system name (z)": "core-01",
                              "port (z)": repeat("swp1s0"), "port disabled": "Yes"})


def _capitalised(port):
    return "Swp" + port[3:].replace("s", "S")


# name: (spelling of each Yes row's ports, spelling of the repeated port)
SPELLINGS = {
    "lower": (str, str),
    "upper": (str.upper, _capitalised),
    "mixed": (_capitalised, str.upper),
}


def _parse(tmp, name, spell, repeat):
    root = isolated_tree.context_tree(tmp / name)
    xlsx = isolated_tree.seed_site(root, ARCH)
    wb = openpyxl.load_workbook(xlsx)
    _author(wb, spell, repeat)
    wb.save(xlsx)
    p, inv = isolated_tree.run_parser(root, ARCH, "default", "--skip-validate")
    assert p.returncode == 0, f"parser failed:\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}"
    return inv


def _inventory(inv):
    return {str(f.relative_to(inv)): yaml.safe_load(f.read_text())
            for f in sorted(inv.rglob("*.yml"))}


@pytest.fixture(scope="module")
def inventories(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("port_case")
    return {name: _inventory(_parse(tmp, name, *spells))
            for name, spells in SPELLINGS.items()}


def _down(inventory, host):
    return str(inventory[f"host_vars/{host}.yml"].get("interfaces_down") or "").split(",")


@pytest.mark.parametrize("spelling", ["upper", "mixed"])
@pytest.mark.parametrize("host,port", [
    ("core-01", "swp1s0"),    # Z side, host on A
    ("core-01", "swp27s0"),   # A side of a switch-switch row
    ("core-02", "swp27s0"),   # Z side of the same row
    ("core-01", "swp62s0"),   # A-only row
])
def test_capitalised_port_is_shut_down(inventories, spelling, host, port):
    assert port in _down(inventories[spelling], host)


@pytest.mark.parametrize("spelling", ["upper", "mixed"])
def test_repeated_port_is_shut_down_once_whatever_its_case(inventories, spelling):
    down = _down(inventories[spelling], "core-01")
    assert down.count("swp1s0") == 1, down


@pytest.mark.parametrize("spelling", ["upper", "mixed"])
def test_capitalised_ports_generate_the_lowercase_inventory(inventories, spelling):
    lower, other = inventories["lower"], inventories[spelling]
    assert sorted(other) == sorted(lower)
    changed = [f for f in lower if other[f] != lower[f]]
    assert not changed, changed


# ------------------------------------------------------------ validator

def _validate(tmp_path, author):
    import validate_excel
    root = isolated_tree.context_tree(tmp_path / "v")
    xlsx = isolated_tree.seed_site(root, ARCH)
    wb = openpyxl.load_workbook(xlsx)
    rows = author(wb)
    wb.save(xlsx)
    return validate_excel.validate_excel(xlsx), rows


@pytest.mark.parametrize("yes_spelling,no_spelling", [
    ("SWP1s0", "swp1s0"), ("swp1s0", "SWP1S0"), ("Swp1s0", "sWp1s0")])
@pytest.mark.parametrize("side", ["a", "z"])
def test_same_port_yes_and_no_in_any_case_is_error(tmp_path, side, yes_spelling, no_spelling):
    def author(wb):
        r = _row(wb, z=("core-01", "swp1s0"))
        _set(wb, r, **{"port (z)": yes_spelling, "port disabled": "Yes"})
        no = wa.add_wiremap_row(wb, **{"display in air": "No",
                                       f"system name ({side})": "core-01",
                                       f"port ({side})": no_spelling,
                                       "network profile": "CPU/In-Band Network",
                                       "port disabled": "No"})
        return r, no
    res, (yes, no) = _validate(tmp_path, author)
    assert [e for e in res.errors
            if f"core-01 swp1s0 has Port Disabled Yes in row {yes} and No in row {no}." in e
            ], res.errors


@pytest.mark.parametrize("side", ["a", "z"])
def test_capitalised_port_validates_like_lowercase(tmp_path, side):
    def author(wb):
        r = _row(wb, z=("core-01", "swp62s0"))
        other = "z" if side == "a" else "a"
        _set(wb, r, **{f"system name ({side})": "core-01", f"port ({side})": "SWP62S0",
                       f"system name ({other})": None, f"port ({other})": None,
                       "port disabled": "Yes"})
    res, _ = _validate(tmp_path, author)
    assert not [e for e in res.errors if "Port Disabled" in e], res.errors
