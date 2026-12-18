# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-80 / ADR-0152: LLDP neighbours vs the Wire Map, switch-to-host and
switch-to-switch, through one comparison core.

switch-to-host: the server probe dumps `lldpctl` under `---RAW:lldp---`
(`validate-servers` and `make validate-lldp-hosts`). switch-to-switch:
`switch_lldp_probe.sh` dumps `nv show interface <port> lldp -o json` under
`---RAW:lldp_nv---` (`make validate-lldp-switches`). These tests pin the
parsers, the per-row comparison (wrong switch, wrong port, missing link),
the exit codes and the playbook / make wiring.

Fixtures in `fixtures/lldpctl/` are in the lldpd 1.0.x `lldpctl` default
output format with `portidsubtype ifname` on the far end (Cumulus default),
for `support-01` / `support-02` of the shipped 2-8-5-200 default workbook:
  support-01: eth0 -> oob-switch-01:swp11, eth1 -> core-01:swp26s0,
              eth2 -> core-02:swp26s0
  support-02: eth0 -> oob-switch-02:swp12, eth1 -> core-01:swp26s1,
              eth2 -> core-02:swp26s1

Fixtures in `fixtures/nv-lldp/` are `switch_lldp_probe.sh` output for
core-01 / core-02 of the same workbook (40 core-to-core rows, each seen
from both ends). Every port block has the structure of the Cumulus 5.18.3
Air capture in internal-docs/validation-evidence/2026-11-09-mr374-whole-
port-isl-air (core-02 swp27); `swp27` in core-02-correct.txt is that capture
verbatim, a port no Wire Map row names. The rest change only the peer name,
chassis id, management address and port name.
"""
import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import jinja2
import openpyxl
import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))

import lldp_wiremap_check as lw  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "lldpctl"
NV_FIX = Path(__file__).resolve().parent / "fixtures" / "nv-lldp"
WORKBOOK = NC / "input" / "2-8-5-200" / "default" / "2-8-5-200.xlsx"
PLAYBOOK = NC / "playbooks" / "validate-servers.yml"
LLDP_PLAYBOOK = NC / "playbooks" / "validate-lldp.yml"
SHARED = NC / "playbooks" / "tasks" / "lldp-wiremap-check.yml"
CHECKER = NC / "scripts" / "lldp_wiremap_check.py"
FAIL_TASK = "Fail if any server unreachable, failing checks, or cross-ping failures"


def _fixture(name):
    return (FIX / name).read_text()


def _raw_file(name, lldp_text):
    """A reports/raw/server-<name>.txt as validate-servers.yml writes it."""
    return (f"{name}  (192.168.200.40)\n"
            "Captured during validate-servers, 2026-11-10T18:00:00Z\n\n"
            "=== bond ===\n=== /proc/net/bonding/bond0 ===\n"
            "Bonding Mode: IEEE 802.3ad Dynamic link aggregation\n\n"
            f"=== lldp ===\n{lldp_text}\n"
            "=== ping_gw ===\nPING 10.0.0.1 ... 0% packet loss\n")


@pytest.fixture(scope="module")
def expected():
    return lw.load_expected(WORKBOOK)


# ── parsing the existing probe output ─────────────────────────────────────

def test_lldp_section_is_cut_from_probe_and_raw_file():
    text = _fixture("support-01-correct.txt")
    probe = ("RESULT|support-01|OK|x\n---RAW:bond---\nbond\n"
             f"---RAW:lldp---\n{text}---RAW:ping_gw---\nPING\n")
    assert lw.lldp_section(probe).strip() == text.strip()
    assert lw.lldp_section(_raw_file("support-01", text)).strip() == text.strip()
    assert lw.lldp_section("RESULT|x|OK\n---RAW:bond---\n") is None


def test_parse_lldpctl_reads_sysname_and_ifname_port():
    seen = lw.parse_lldpctl(_fixture("support-01-correct.txt"))
    assert seen == {
        "eth0": [{"switch": "oob-switch-01", "port": "swp11"}],
        "eth1": [{"switch": "core-01", "port": "swp26s0"}],
        "eth2": [{"switch": "core-02", "port": "swp26s0"}],
    }


def test_parse_lldpctl_no_neighbours():
    assert lw.parse_lldpctl("(lldpctl not installed)\n") == {}


# ── expected links come from the Wire Map rows ────────────────────────────

def test_expected_links_name_the_intake_wiremap_row(expected):
    links = {l["iface"]: l for l in expected["support-01"]}
    assert {i: (l["switch"], l["port"]) for i, l in links.items()} == {
        "eth0": ("oob-switch-01", "swp11"),
        "eth1": ("core-01", "swp26s0"),
        "eth2": ("core-02", "swp26s0"),
    }
    wb = openpyxl.load_workbook(WORKBOOK, read_only=True, data_only=True)
    try:
        ws = wb["Wiremap"]
        for link in links.values():
            assert link["sheet"] == "Wiremap"
            row = next(ws.iter_rows(min_row=link["row"], max_row=link["row"],
                                    values_only=True))
            assert "support-01" in row and link["switch"] in row and link["port"] in row
    finally:
        wb.close()


# ── the three cases the ticket names, plus wrong switch ───────────────────

def _statuses(findings):
    return {f["iface"]: f["status"] for f in findings}


def test_correct_cabling_matches_every_row(expected):
    for name in ("support-01", "support-02"):
        seen = lw.parse_lldpctl(_fixture(f"{name}-correct.txt"))
        findings = lw.compare(expected[name], seen)
        assert _statuses(findings) == {"eth0": "OK", "eth1": "OK", "eth2": "OK"}


def test_swapped_ports_are_wrong_port_on_both_rows(expected):
    f1 = lw.compare(expected["support-01"],
                    lw.parse_lldpctl(_fixture("support-01-swapped.txt")))
    f2 = lw.compare(expected["support-02"],
                    lw.parse_lldpctl(_fixture("support-02-swapped.txt")))
    assert _statuses(f1) == {"eth0": "OK", "eth1": "WRONG_PORT", "eth2": "OK"}
    assert _statuses(f2) == {"eth0": "OK", "eth1": "WRONG_PORT", "eth2": "OK"}
    bad = next(f for f in f1 if f["iface"] == "eth1")
    assert (bad["expected_switch"], bad["expected_port"]) == ("core-01", "swp26s0")
    assert bad["seen"] == ["core-01:swp26s1"]


def test_missing_neighbour_is_missing_link(expected):
    findings = lw.compare(expected["support-01"],
                          lw.parse_lldpctl(_fixture("support-01-missing.txt")))
    assert _statuses(findings) == {"eth0": "OK", "eth1": "OK", "eth2": "MISSING"}


def test_crossed_uplinks_are_wrong_switch(expected):
    text = (_fixture("support-01-correct.txt")
            .replace("SysName:      core-01", "SysName:      core-XX")
            .replace("SysName:      core-02", "SysName:      core-01")
            .replace("SysName:      core-XX", "SysName:      core-02"))
    findings = lw.compare(expected["support-01"], lw.parse_lldpctl(text))
    assert _statuses(findings) == {"eth0": "OK", "eth1": "WRONG_SWITCH",
                                   "eth2": "WRONG_SWITCH"}


def test_fqdn_sysname_matches_short_switch_name(expected):
    text = _fixture("support-01-correct.txt").replace(
        "SysName:      core-01", "SysName:      core-01.lab.example")
    findings = lw.compare(expected["support-01"], lw.parse_lldpctl(text))
    assert set(_statuses(findings).values()) == {"OK"}



# ── physical hardware: names compare on the short hostname, either side ──
# lldpd advertises the FQDN that resolving `uname -n` gives (/etc/hosts or
# DNS), else the bare hostname; the repo sets single-label hostnames.

@pytest.mark.parametrize("seen,wired", [
    ("core-01.lab.example", "core-01"),
    ("core-01", "core-01.lab.example"),
    ("CORE-01.Lab.Example", "core-01"),
    ("core-01", "CORE-01.LAB.EXAMPLE"),
    ("Core-01", "cORE-01"),
    ("core-01.a.example", "core-01.b.example"),
    ("core-01.lab.example.", "core-01"),
    (" core-01 ", "core-01"),
])
def test_switch_names_match_on_the_short_hostname_either_side(seen, wired):
    assert lw._same_switch(seen, wired)


@pytest.mark.parametrize("seen,wired", [
    ("core-011", "core-01"), ("core-0", "core-01"), ("core-01-a.lab.example", "core-01"),
    ("lab.core-01", "core-01"), ("core-02.core-01", "core-01"), ("", "core-01"),
])
def test_a_different_short_name_never_matches(seen, wired):
    assert not lw._same_switch(seen, wired)


def test_fqdn_in_the_wire_map_matches_a_short_sysname(expected):
    links = [dict(l, switch=l["switch"].upper() + ".Site.Example") for l in expected["support-01"]]
    findings = lw.compare(links, lw.parse_lldpctl(_fixture("support-01-correct.txt")))
    assert set(_statuses(findings).values()) == {"OK"}


def test_a_short_name_match_still_checks_the_port(expected):
    text = (_fixture("support-01-correct.txt")
            .replace("SysName:      core-01", "SysName:      core-01.lab.example")
            .replace("ifname swp26s0", "ifname swp26s1"))
    findings = lw.compare(expected["support-01"], lw.parse_lldpctl(text))
    assert _statuses(findings)["eth1"] == "WRONG_PORT"


def test_switch_side_fqdn_system_names_still_pass(tmp_path):
    for f in AIR_RAW.glob("switch-*.txt"):
        text = f.read_text()
        for sw in ("core-01", "core-02", "oob-switch-01", "oob-switch-02", "oob-switch-03"):
            text = text.replace(f'"system-name": "{sw}"', f'"system-name": "{sw.upper()}.Site.Example"')
        (tmp_path / f.name).write_text(text)
    assert "Site.Example" in (tmp_path / "switch-core-01.txt").read_text()
    proc = _replay("--air-topology", str(AIR_TOPOLOGY), raw=tmp_path)
    assert proc.returncode == 0, proc.stdout
    assert "5 switches, 94 OK, 0 mismatched, 0 not checked" in proc.stdout


def test_nv_port_name_is_the_port_only_for_an_ifname_port_id():
    def block(port, nb):
        return f"@@PORT {port}\n" + json.dumps({"neighbor": {"x": nb}}) + "\n"
    text = (block("swp1", {"chassis": {"system-name": "core-02"},
                           "port": {"name": "48:b0:2d:00:00:01", "type": "mac", "description": "swp28s0"}})
            + block("swp2", {"chassis": {"system-name": "core-02"},
                             "port": {"name": "swp29s0", "type": "ifname", "description": "to core-01"}})
            + block("swp3", {"chassis": {"system-name": "core-02"},
                             "port": {"name": "swp30s0", "type": "local"}})
            + block("swp4", {"chassis": {"system-name": "core-02"}, "port": {"name": "swp31s0"}}))
    seen, errors = lw.parse_nv_lldp(text)
    assert not errors
    assert {k: v[0]["port"] for k, v in seen.items()} == {
        "swp1": "swp28s0", "swp2": "swp29s0", "swp3": "swp30s0", "swp4": "swp31s0"}


# ── physical hosts whose NICs aren't named ethN: NOT_CHECKED, never a false MISSING ──
# The Wire Map names host NICs ethN and the server netplan
# (roles/*/templates/interfaces.j2) uses those names with no match/set-name.

PREDICTABLE = {"eth0": "eno1", "eth1": "enp65s0f0", "eth2": "enp65s0f1"}


def _renamed(text, names):
    for old, new in names.items():
        text = text.replace(f"Interface:    {old},", f"Interface:    {new},")
    return text


def _run_text(tmp_path, texts):
    raw = tmp_path / "raw"
    raw.mkdir()
    for name, text in texts.items():
        (raw / f"server-{name}.txt").write_text(_raw_file(name, text))
    return _cli("--workbook", str(WORKBOOK), "--raw-dir", str(raw), "--devices", ",".join(texts))


def test_host_with_predictable_nic_names_is_not_checked_not_missing(tmp_path):
    text = _renamed(_fixture("support-01-correct.txt"), PREDICTABLE)
    assert "Interface:    enp65s0f0," in text
    proc = _run_text(tmp_path, {"support-01": text})
    assert proc.returncode == 2, proc.stdout
    assert "MISSING" not in proc.stdout
    assert ("NOT_CHECKED  support-01: lldpctl reports neighbours on eno1, enp65s0f0, enp65s0f1, "
            "which the Wire Map does not name (it expects eth0, eth1, eth2)") in proc.stdout
    assert "boot with net.ifnames=0" in proc.stdout


def test_host_with_one_renamed_nic_is_not_checked(tmp_path):
    text = _renamed(_fixture("support-01-correct.txt"), {"eth2": "enp65s0f1"})
    proc = _run_text(tmp_path, {"support-01": text,
                                "support-02": _fixture("support-02-correct.txt")})
    assert proc.returncode == 2 and "MISSING" not in proc.stdout
    assert "NOT_CHECKED  support-01: lldpctl reports neighbours on enp65s0f1," in proc.stdout
    assert "2 servers, 3 OK, 0 mismatched, 1 not checked" in proc.stdout


def test_an_extra_non_ethn_nic_does_not_hide_a_good_run(tmp_path):
    text = _fixture("support-01-correct.txt")
    extra = text[text.index("Interface:    eth0,"):text.index("Interface:    eth1,")]
    text += extra.replace("Interface:    eth0,", "Interface:    enp1s0,")
    proc = _run_text(tmp_path, {"support-01": text})
    assert proc.returncode == 0, proc.stdout


def test_ethn_host_with_a_missing_link_is_still_missing(tmp_path):
    proc = _run_text(tmp_path, {"support-01": _fixture("support-01-missing.txt")})
    assert proc.returncode == 1 and "MISSING" in proc.stdout and "NOT_CHECKED" not in proc.stdout


# ── the CLI the playbooks run: report per row, exit non-zero ──────────────

def _cli(*args):
    return subprocess.run([sys.executable, str(CHECKER), *args],
                          capture_output=True, text=True, cwd=NC)


def _run(tmp_path, files):
    raw = tmp_path / "raw"
    raw.mkdir()
    for name, fixture in files.items():
        (raw / f"server-{name}.txt").write_text(_raw_file(name, _fixture(fixture)))
    report = tmp_path / "lldp-wiremap-hosts.txt"
    proc = _cli("--workbook", str(WORKBOOK), "--raw-dir", str(raw),
                "--devices", ",".join(files), "--report", str(report))
    return proc, report


def test_cli_passes_correct_cabling(tmp_path):
    proc, report = _run(tmp_path, {"support-01": "support-01-correct.txt",
                                   "support-02": "support-02-correct.txt"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = report.read_text()
    assert "(switch-to-host)" in text and "6 OK, 0 mismatched" in text
    ok_rows = [l for l in text.splitlines() if l.startswith("  OK ")]
    assert len(ok_rows) == 6
    assert all("Wiremap row" in l and "expected" in l for l in ok_rows)
    assert any("support-01" in l and "eth1" in l and "core-01:swp26s0" in l
               for l in ok_rows)
    assert "  OK " not in proc.stdout and "RESULT: PASS" in proc.stdout


def test_cli_fails_and_reports_each_row(tmp_path):
    proc, report = _run(tmp_path, {"support-01": "support-01-swapped.txt",
                                   "support-02": "support-02-swapped.txt"})
    assert proc.returncode == 1, proc.stdout + proc.stderr
    text = report.read_text()
    assert proc.stdout == "".join(
        l for l in text.splitlines(keepends=True) if not l.startswith("  OK "))
    lines = [l for l in text.splitlines() if "WRONG_PORT" in l]
    assert len(lines) == 2
    assert any("support-01" in l and "eth1" in l and "Wiremap row" in l
               and "core-01:swp26s0" in l and "core-01:swp26s1" in l for l in lines)


def test_cli_fails_on_missing_link(tmp_path):
    proc, report = _run(tmp_path, {"support-01": "support-01-missing.txt"})
    assert proc.returncode == 1
    assert any("MISSING" in l and "eth2" in l and "core-02:swp26s0" in l
               for l in report.read_text().splitlines())


def test_cli_cannot_check_a_server_without_raw_output(tmp_path):
    _run(tmp_path, {"support-01": "support-01-correct.txt"})
    proc = _cli("--workbook", str(WORKBOOK), "--raw-dir", str(tmp_path / "raw"),
                "--devices", "support-01,support-02")
    assert proc.returncode == 2
    assert "NOT_CHECKED  support-02: no raw probe output" in proc.stdout


@pytest.mark.parametrize("lldp_out", ["", "(lldpctl not installed)\n",
                                      "(lldpctl failed)\n"])
def test_empty_lldpctl_is_not_checked_not_missing(tmp_path, lldp_out):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "server-support-01.txt").write_text(_raw_file("support-01", lldp_out))
    proc = _cli("--workbook", str(WORKBOOK), "--raw-dir", str(raw),
                "--devices", "support-01")
    assert proc.returncode == 2, proc.stdout
    assert "MISSING" not in proc.stdout
    assert "NOT_CHECKED  support-01: lldpctl returned no neighbours" in proc.stdout


def test_unreachable_server_is_not_checked(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "server-support-01.txt").write_text(
        "RESULT|support-01|UNREACHABLE|192.168.200.40||||||||\n")
    proc = _cli("--workbook", str(WORKBOOK), "--raw-dir", str(raw),
                "--devices", "support-01")
    assert proc.returncode == 2
    assert "NOT_CHECKED  support-01: unreachable from the jump" in proc.stdout


@pytest.mark.parametrize("links", ["hosts", "switches"])
def test_crash_is_not_reported_as_miscabling(tmp_path, links):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a workbook")
    proc = _cli("--links", links, "--workbook", str(bad), "--raw-dir", str(tmp_path),
                "--devices", "core-01")
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "ERROR" in proc.stdout and "Traceback" not in proc.stderr


# ── switch-to-switch: nv LLDP JSON, Wire Map switch-to-switch rows ────────

def _nv(name):
    return (NV_FIX / name).read_text()


@pytest.fixture(scope="module")
def expected_isl():
    return lw.load_expected_isl(WORKBOOK, {"core-01", "core-02"})


def test_parse_nv_lldp_reads_the_captured_cumulus_json():
    seen, errors = lw.parse_nv_lldp(lw.lldp_section(_nv("core-02-correct.txt"), "lldp_nv"))
    assert errors == []
    assert seen["swp27"] == [{"switch": "core-01", "port": "swp27"}]
    assert seen["swp28s0"] == [{"switch": "core-01", "port": "swp28s0"}]
    assert len(seen) == 41


def test_parse_nv_lldp_accepts_the_full_interface_json():
    text = ('@@PORT swp1\n{"type": "swp", "lldp": {"neighbor": {"core-02": '
            '{"chassis": {"system-name": "core-02"}, "port": {"name": "swp9", '
            '"type": "ifname"}}}, "state": "enabled"}}\n')
    assert lw.parse_nv_lldp(text) == ({"swp1": [{"switch": "core-02", "port": "swp9"}]}, [])


def test_parse_nv_lldp_reports_failed_ports():
    seen, errors = lw.parse_nv_lldp("@@ERR swp3\n@@PORT swp4\n{not json\n")
    assert seen == {} and errors == ["swp3", "swp4"]


def test_isl_rows_are_expected_from_both_ends(expected_isl):
    assert len(expected_isl["core-01"]) == len(expected_isl["core-02"]) == 40
    a = next(l for l in expected_isl["core-01"] if l["iface"] == "swp28s0")
    b = next(l for l in expected_isl["core-02"] if l["iface"] == "swp28s0")
    assert (a["switch"], a["port"]) == ("core-02", "swp28s0")
    assert (b["switch"], b["port"]) == ("core-01", "swp28s0")
    assert a["sheet"] == b["sheet"] == "Wiremap" and a["row"] == b["row"]
    wb = openpyxl.load_workbook(WORKBOOK, read_only=True, data_only=True)
    try:
        row = next(wb["Wiremap"].iter_rows(min_row=a["row"], max_row=a["row"],
                                           values_only=True))
    finally:
        wb.close()
    assert "core-01" in row and "core-02" in row and "swp28s0" in row


def test_isl_peers_limit_the_rows():
    full = lw.load_expected_isl(WORKBOOK, {"core-01", "core-02", "oob-switch-01",
                                           "oob-switch-02", "oob-switch-03"})
    assert len(full["core-01"]) == 44
    assert {l["switch"] for l in full["oob-switch-01"]} == {"core-01", "core-02"}
    assert not any(l["switch"] == "cust-net-edge-01" for l in full["core-01"])


def _isl(expected_isl, name, fixture, text=None):
    section = lw.lldp_section(text or _nv(fixture), "lldp_nv")
    return _statuses(lw.compare(expected_isl[name], lw.parse_nv_lldp(section)[0]))


def test_isl_correct_cabling_matches_every_row(expected_isl):
    for name in ("core-01", "core-02"):
        assert set(_isl(expected_isl, name, f"{name}-correct.txt").values()) == {"OK"}


def test_isl_swapped_ports_are_wrong_port_on_both_rows(expected_isl):
    st = _isl(expected_isl, "core-01", "core-01-swapped.txt")
    assert st["swp28s0"] == st["swp28s1"] == "WRONG_PORT"
    assert [p for p, s in st.items() if s != "OK"] == ["swp28s0", "swp28s1"]


def test_isl_missing_link_is_missing(expected_isl):
    st = _isl(expected_isl, "core-01", "core-01-missing.txt")
    assert [p for p, s in st.items() if s != "OK"] == ["swp29s0"]
    assert st["swp29s0"] == "MISSING"


def test_isl_wrong_switch(expected_isl):
    text = _nv("core-01-correct.txt").replace(
        '"system-name": "core-02"', '"system-name": "oob-switch-01"', 1)
    st = _isl(expected_isl, "core-01", None, text)
    assert list(st.values()).count("WRONG_SWITCH") == 1


def _run_switches(tmp_path, files):
    raw = tmp_path / "raw"
    raw.mkdir(parents=True)
    for name, text in files.items():
        (raw / f"switch-{name}.txt").write_text(text)
    report = tmp_path / "lldp-wiremap-switches.txt"
    proc = _cli("--links", "switches", "--workbook", str(WORKBOOK), "--raw-dir", str(raw),
                "--devices", ",".join(files), "--peers", "core-01,core-02",
                "--report", str(report))
    return proc, report


def test_cli_switches_pass_and_fail_per_row(tmp_path):
    proc, report = _run_switches(tmp_path / "ok", {"core-01": _nv("core-01-correct.txt"),
                                                   "core-02": _nv("core-02-correct.txt")})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = report.read_text()
    assert "(switch-to-switch)" in text and "80 OK, 0 mismatched" in text
    proc, report = _run_switches(tmp_path / "bad", {"core-01": _nv("core-01-swapped.txt"),
                                                    "core-02": _nv("core-02-correct.txt")})
    assert proc.returncode == 1
    bad = [l for l in report.read_text().splitlines() if "WRONG_PORT" in l]
    assert len(bad) == 2 and all("Wiremap row" in l for l in bad)
    assert any("core-01 swp28s0" in l and "expected core-02:swp28s0" in l
               and "seen core-02:swp28s1" in l for l in bad)


@pytest.mark.parametrize("body,why", [
    ("RESULT|core-01|UNREACHABLE|192.168.200.11\n", "unreachable from the jump"),
    ("RESULT|core-01|OK|x|core-01\n---RAW:lldp_nv---\n", "nv reported no LLDP neighbour"),
    ("RESULT|core-01|OK|x|core-01\n---RAW:lldp_nv---\n@@ERR swp28s0\n",
     "nv show interface <port> lldp failed on swp28s0"),
])
def test_switch_that_cannot_be_read_is_not_checked(tmp_path, body, why):
    proc, _ = _run_switches(tmp_path, {"core-01": body})
    assert proc.returncode == 2, proc.stdout
    assert "MISSING" not in proc.stdout
    assert f"NOT_CHECKED  core-01: {why}" in proc.stdout


# ── probes: fresh collection, only what the LLDP check needs ──────────────

def _stub(d, name, body):
    (d / name).write_text("#!/bin/bash\n" + body)
    (d / name).chmod(0o755)


def test_server_probe_lldp_mode_runs_only_lldpctl(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls"
    _stub(bin_dir, "timeout", 'shift; exec "$@"\n')
    _stub(bin_dir, "sshpass", 'shift; exec "$@"\n')
    _stub(bin_dir, "ssh", 'eval "${@: -1}"\n')
    _stub(bin_dir, "hostname", "echo support-01\n")
    _stub(bin_dir, "systemctl", "echo active\n")
    _stub(bin_dir, "sudo", f'echo "sudo $*" >> {log}; [ "$1" = -n ] && shift; exec "$@"\n')
    _stub(bin_dir, "lldpctl", f"cat {FIX / 'support-01-correct.txt'}\n")
    for cmd in ("ping", "ip"):
        _stub(bin_dir, cmd, f'echo "{cmd} $*" >> {log}\n')
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "SSHPASS": "pw"}
    out = subprocess.run(
        ["bash", str(NC / "scripts" / "server_validate_probe.sh"), "192.168.200.40",
         "support-01", "", "", "unknown", "", "lldp"],
        capture_output=True, text=True, env=env).stdout
    assert out.startswith("RESULT|support-01|OK|192.168.200.40|support-01|")
    assert [l for l in out.splitlines() if l.startswith("---RAW:")] == ["---RAW:lldp---"]
    assert lw.parse_lldpctl(lw.lldp_section(out))["eth1"] == [
        {"switch": "core-01", "port": "swp26s0"}]
    assert log.read_text().splitlines() == ["sudo -n lldpctl"]


def test_server_probe_full_mode_reads_lldpctl_the_same_way():
    probe = (NC / "scripts" / "server_validate_probe.sh").read_text()
    assert probe.count("sudo -n lldpctl") == 1
    assert 'echo "---RAW:lldp---"; lldp_dump' in probe
    assert "sudo -n lldpctl" in probe


def test_switch_probe_reads_nv_lldp_from_the_switch():
    probe = (NC / "scripts" / "switch_lldp_probe.sh").read_text()
    assert 'sshpass -e ssh $OPTS "cumulus@${IP}"' in probe
    assert 'nv show interface "$p" lldp -o json' in probe
    assert "---RAW:lldp_nv---" in probe and "UNREACHABLE" in probe
    assert "sudo" not in probe.split("REMOTE", 2)[1]


# ── playbooks: one comparison, two collectors ─────────────────────────────

def _plays(path):
    return yaml.safe_load(path.read_text())


def _tasks(path=PLAYBOOK):
    return [t for play in _plays(path) for t in (play.get("tasks") or [])]


def _names(path):
    return [t.get("name") for t in _tasks(path)]


def test_one_shared_task_file_runs_the_checker():
    tasks = yaml.safe_load(SHARED.read_text())
    argv = tasks[0]["command"]["argv"]
    assert any(a.endswith("scripts/lldp_wiremap_check.py") for a in argv)
    assert argv[argv.index("--links") + 1] == "{{ lldp_links }}"
    assert tasks[0]["delegate_to"] == "localhost"
    users = [p for p in (NC / "playbooks").glob("*.yml")
             if "lldp_wiremap_check.py" in p.read_text()]
    assert users == []
    imports = sorted(p.name for p in (NC / "playbooks").glob("*.yml")
                     if "tasks/lldp-wiremap-check.yml" in p.read_text())
    assert imports == ["validate-lldp.yml", "validate-servers.yml"]


def test_validate_servers_runs_switch_to_host_on_its_raw_output():
    names = _names(PLAYBOOK)
    i = names.index("Cross-check switch-to-host LLDP against the Wire Map")
    assert names.index("Write per-server raw output files") < i < names.index(FAIL_TASK)
    task = _tasks()[i]
    assert task["import_tasks"] == "tasks/lldp-wiremap-check.yml"
    assert task["vars"]["lldp_links"] == "hosts"
    assert task["vars"]["lldp_raw_dir"] == "{{ raw_report_dir }}"
    copies = [t for t in _tasks() if "copy" in t and "src" in t["copy"]]
    assert [t["copy"]["src"] for t in copies] == [
        "{{ playbook_dir }}/../scripts/server_validate_probe.sh"]


def test_validate_lldp_collects_fresh_and_only_lldp():
    tasks = _tasks(LLDP_PLAYBOOK)
    names = [t.get("name") for t in tasks]
    clean = names.index("Remove the previous run's LLDP raw output and report")
    write = names.index("Write this run's per-device LLDP output")
    check = names.index("Cross-check LLDP against the Wire Map")
    hosts = names.index("Collect server LLDP in parallel (fan-out of probe calls)")
    switches = names.index("Collect switch LLDP in parallel (fan-out of probe calls)")
    assert max(hosts, switches) < clean < write < check
    assert tasks[clean]["loop"] == ["{{ lldp_raw_dir }}", "{{ lldp_report }}"]
    assert tasks[check]["import_tasks"] == "tasks/lldp-wiremap-check.yml"
    host_shell = tasks[hosts]["shell"]
    assert "server_validate_probe.sh" in host_shell and "lldp >" in host_shell
    assert "switch_lldp_probe.sh" in tasks[switches]["shell"]
    assert tasks[hosts]["when"] == "lldp_links == 'hosts'"
    assert tasks[switches]["when"] == "lldp_links == 'switches'"
    play = _plays(LLDP_PLAYBOOK)[0]
    assert play["hosts"] == "jump"
    assert play["vars"]["lldp_raw_dir"] == "{{ report_dir }}/lldp-{{ lldp_links }}-raw"
    text = LLDP_PLAYBOOK.read_text()
    assert "raw_report_dir" not in text and "cross-ping" not in text.lower()


def _render(task_vars, ctx, env):
    for k, expr in task_vars.items():
        out = env.from_string(str(expr)).render(**ctx)
        try:
            ctx[k] = ast.literal_eval(out)
        except (ValueError, SyntaxError):
            ctx[k] = out
    return ctx


def _verdict_ctx(rc, **extra):
    env = jinja2.Environment()
    env.filters["dirname"] = lambda p: str(Path(p).parent)
    env.filters["bool"] = bool
    ctx = {"server_results": [], "xping_parsed": [], "lldp_wiremap": {"rc": rc},
           "report_file": "reports/x.txt", **extra}
    verdict = next(t for t in yaml.safe_load(SHARED.read_text())
                   if t.get("name") == "LLDP / Wire Map verdict")
    return _render(verdict["set_fact"], ctx, env), env


def _fires(task, ctx, env):
    when = task["when"]
    conds = when if isinstance(when, list) else [when]
    return all(env.from_string("{{ (" + c + ") }}").render(**ctx) == "True"
               for c in conds)


@pytest.mark.parametrize("rc,verdict", [(1, "FAIL: miscabling"),
                                        (2, "FAIL: not checked"),
                                        (3, "ERROR: check did not run (rc 3)")])
def test_validate_servers_fails_and_names_why(rc, verdict):
    ctx, env = _verdict_ctx(rc)
    task = next(t for t in _tasks() if t.get("name") == FAIL_TASK)
    ctx = _render(task["vars"], ctx, env)
    assert _fires(task, ctx, env) is True
    msg = env.from_string(task["fail"]["msg"]).render(**ctx)
    assert f"LLDP vs Wire Map {verdict} (see reports/lldp-wiremap-hosts.txt)" in msg


def test_validate_servers_passes_lldp_rc_0():
    ctx, env = _verdict_ctx(0)
    task = next(t for t in _tasks() if t.get("name") == FAIL_TASK)
    assert _fires(task, _render(task["vars"], ctx, env), env) is False


@pytest.mark.parametrize("links,title", [("hosts", "switch-to-host"),
                                         ("switches", "switch-to-switch")])
@pytest.mark.parametrize("rc,verdict", [(0, None), (1, "FAIL: miscabling"),
                                        (2, "FAIL: not checked"),
                                        (3, "ERROR: check did not run (rc 3)")])
def test_validate_lldp_fails_and_names_why(links, title, rc, verdict):
    ctx, env = _verdict_ctx(rc, lldp_links=links, lldp_report="r.txt")
    task = next(t for t in _tasks(LLDP_PLAYBOOK)
                if t.get("name") == "Fail on any LLDP mismatch or device not checked")
    assert _fires(task, ctx, env) is (verdict is not None)
    if verdict:
        msg = env.from_string(task["fail"]["msg"]).render(**ctx)
        assert msg == f"LLDP vs Wire Map ({title}) {verdict} (see r.txt)"


# ── make: two standalone targets; validate-servers recipe unchanged ───────

MAKEFILE = (NC / "Makefile").read_text()


def _recipe(target):
    import re
    m = re.search(rf"^{re.escape(target)}:.*\n((?:\t.*\n)*)", MAKEFILE, re.MULTILINE)
    return m.group(1) if m else ""


@pytest.mark.parametrize("links", ["hosts", "switches"])
def test_make_target_runs_one_option_of_validate_lldp(links):
    target = f"validate-lldp-{links}"
    assert f"\n{target}:  ## " in MAKEFILE
    recipe = _recipe(target)
    assert "playbooks/validate-lldp.yml" in recipe
    assert f'"lldp_links": "{links}"' in recipe
    assert f"lldp-wiremap-{links}.txt" in recipe
    phony = MAKEFILE.split(".PHONY:", 1)[1].split("\n\n", 1)[0]
    assert target in phony


def test_validate_servers_make_target_is_unchanged():
    recipe = _recipe("validate-servers")
    assert "playbooks/validate-servers.yml" in recipe and "lldp" not in recipe


# ── Air re-homes switch eth0: expect the topology there, physical elsewhere ──

AIR_RAW = NV_FIX / "air-2-8-5-200"
AIR_TOPOLOGY = NC / "output" / "2-8-5-200" / "default" / "topology" / "2-8-5-200-topology.json"


def _replay(*extra, raw=AIR_RAW):
    devices = sorted(p.name[len("switch-"):-len(".txt")] for p in raw.glob("switch-*.txt"))
    return _cli("--links", "switches", "--workbook", str(WORKBOOK), "--raw-dir", str(raw),
                "--devices", ",".join(devices), "--peers", ",".join(devices), *extra)


def test_air_capture_passes_with_the_air_topology():
    proc = _replay("--air-topology", str(AIR_TOPOLOGY))
    assert proc.returncode == 0, proc.stdout
    assert "5 switches, 94 OK, 0 mismatched, 0 not checked" in proc.stdout


def test_physical_expectation_is_unchanged_without_the_topology():
    proc = _replay()
    assert proc.returncode == 1
    assert "expected oob-switch-01:swp25  seen cust-net-edge-02:swp11" in proc.stdout
    assert "expected oob-switch-02:swp25  seen cust-net-edge-02:swp12" in proc.stdout
    exp = lw.load_expected_isl(WORKBOOK, {"core-01", "core-02", "oob-switch-01",
                                          "oob-switch-02", "oob-switch-03"})
    eth0 = next(l for l in exp["core-01"] if l["iface"] == "eth0")
    assert (eth0["switch"], eth0["port"], eth0["sheet"]) == ("oob-switch-01", "swp25", "Wiremap")
    assert any(l["iface"] == "swp25" and l["switch"] == "core-01" for l in exp["oob-switch-01"])


def test_air_topology_rehomes_only_switch_eth0():
    peers = {"core-01", "core-02", "oob-switch-01", "oob-switch-02", "oob-switch-03"}
    phys = lw.load_expected_isl(WORKBOOK, peers)
    air = lw.load_expected_isl(WORKBOOK, peers, str(AIR_TOPOLOGY))
    strip = lambda e: {(sw, l["iface"], l["switch"], l["port"]) for sw, ls in e.items()
                       for l in ls if not (l["iface"] == "eth0" or (sw.startswith("oob") and l["port"] == "eth0"))}
    assert strip(phys) == strip(air)
    eth0 = next(l for l in air["core-01"] if l["iface"] == "eth0")
    assert (eth0["switch"], eth0["port"], eth0["sheet"]) == ("cust-net-edge-02", "swp11", "Air topology eth0")


# ── Air vs physical, no variable needed: Deploy in Air decides, ON_AIR overrides ──
# These run the real recipe with ansible-playbook stubbed to record its argv.

def _lldp_switches(tmp_path, *args, site="default"):
    ap, argv = tmp_path / "ansible-playbook", tmp_path / "argv"
    ap.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$STUB_ARGV"\n')
    ap.chmod(0o755)
    proc = subprocess.run(
        ["make", "--no-print-directory", "validate-lldp-switches", "ARCH=2-8-5-200",
         f"SITE={site}", f"REPORT_DIR={tmp_path / 'reports'}", f"ANSIBLE_PLAYBOOK={ap}", *args],
        cwd=NC, capture_output=True, text=True, timeout=120,
        env={**os.environ, "STUB_ARGV": str(argv)})
    topo = None
    if argv.exists():
        for arg in argv.read_text().splitlines():
            if arg.startswith("{") and "lldp_air_topology" in arg:
                topo = json.loads(arg)["lldp_air_topology"]
    return proc, topo


def _physical_workbook(tmp_path, value="No"):
    sys.path.insert(0, str(Path(__file__).parent))
    import workbook_access
    wb = openpyxl.load_workbook(WORKBOOK)
    workbook_access.set_setting(wb, "deploy_in_air", value)
    dst = tmp_path / "physical.xlsx"
    wb.save(dst)
    return dst


def test_air_site_gets_the_air_topology_with_no_variable_set(tmp_path):
    """The shipped workbook says Deploy in Air = Yes, as check_air_connection reads it."""
    proc, topo = _lldp_switches(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert topo == str(AIR_TOPOLOGY)
    assert "Expectations: NVIDIA Air (Deploy in Air in input/2-8-5-200/default/2-8-5-200.xlsx)" in proc.stdout


def test_physical_site_gets_the_physical_wire_map_with_no_variable_set(tmp_path):
    xlsx = _physical_workbook(tmp_path)
    proc, topo = _lldp_switches(tmp_path, f"INPUT_XLSX={xlsx}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not topo
    assert f"Expectations: physical Wire Map (Deploy in Air in {xlsx})" in proc.stdout


ON_AIR_NAMES = ["ON_AIR", "on_air", "On_Air", "oN_aIr"]
ON_AIR_TRUE = ["1", "yes", "YES", "Yes", "true", "TRUE", "True", "y", "Y", "on", "ON", "On"]
ON_AIR_FALSE = ["0", "no", "NO", "No", "false", "FALSE", "False", "n", "N", "off", "OFF", "Off"]


@pytest.mark.parametrize("name", ON_AIR_NAMES)
@pytest.mark.parametrize("value", ON_AIR_TRUE)
def test_on_air_true_in_any_case_forces_air_on_a_physical_site(tmp_path, name, value):
    xlsx = _physical_workbook(tmp_path)
    proc, topo = _lldp_switches(tmp_path, f"INPUT_XLSX={xlsx}", f"{name}={value}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert topo == str(AIR_TOPOLOGY)
    assert f"Expectations: NVIDIA Air (ON_AIR={value})" in proc.stdout


@pytest.mark.parametrize("name", ON_AIR_NAMES)
@pytest.mark.parametrize("value", ON_AIR_FALSE)
def test_on_air_false_in_any_case_forces_physical_on_an_air_site(tmp_path, name, value):
    proc, topo = _lldp_switches(tmp_path, f"{name}={value}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not topo
    assert f"Expectations: physical Wire Map (ON_AIR={value})" in proc.stdout


@pytest.mark.parametrize("name", ON_AIR_NAMES)
def test_unrecognised_on_air_value_stops_before_collecting(tmp_path, name):
    proc, topo = _lldp_switches(tmp_path, f"{name}=maybe")
    assert proc.returncode == 2
    assert topo is None and not (tmp_path / "argv").exists()
    assert "ON_AIR='maybe': use 1/yes/true/on or 0/no/false/off (any case)" in proc.stdout


def test_canonical_on_air_wins_over_another_spelling(tmp_path):
    proc, topo = _lldp_switches(tmp_path, "ON_AIR=0", "on_air=1")
    assert proc.returncode == 0 and not topo


def test_unreadable_deploy_in_air_stops_before_collecting(tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a workbook")
    proc, topo = _lldp_switches(tmp_path, f"INPUT_XLSX={bad}")
    assert proc.returncode == 2 and topo is None
    assert "Cannot read 'Deploy in Air'" in proc.stdout


def test_air_site_without_a_generated_topology_stops_before_collecting(tmp_path):
    proc, topo = _lldp_switches(tmp_path, site="zzz-no-generated-topology")
    assert proc.returncode == 2 and topo is None
    assert "no generated topology at" in proc.stdout and "run make generate" in proc.stdout


def test_on_air_is_a_case_insensitive_user_variable():
    user_vars = MAKEFILE.split("_USER_VARS :=", 1)[1].split("\n\n", 1)[0].split()
    assert "ON_AIR" in user_vars


def test_shared_step_hands_the_topology_to_the_checker():
    argv = yaml.safe_load(SHARED.read_text())[0]["command"]["argv"]
    assert argv[argv.index("--air-topology") + 1] == "{{ lldp_air_topology | default('') }}"



def _deployed_tree(tmp_path, deploy_in_air="Yes", site="lldp-review"):
    """What `make deploy EXCEL=... SITE=<site>` leaves: the workbook under
    input/<arch>/<site>/, its generated topology, and `.era-context`. Scripts
    are copied, not linked, so `_era_context.py` reads this tree's context."""
    tree = tmp_path / "tree"
    tree.mkdir()
    for entry in NC.iterdir():
        if entry.name in ("input", "output", "scripts", ".era-context") or entry.name.startswith("."):
            continue
        (tree / entry.name).symlink_to(entry)
    shutil.copytree(NC / "scripts", tree / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    (tree / "input" / "2-8-5-200" / site).mkdir(parents=True)
    xlsx = _physical_workbook(tmp_path, deploy_in_air)
    shutil.copy(xlsx, tree / "input" / "2-8-5-200" / site / "2-8-5-200.xlsx")
    topo = tree / "output" / "2-8-5-200" / site / "topology"
    topo.mkdir(parents=True)
    shutil.copy(AIR_TOPOLOGY, topo / "2-8-5-200-topology.json")
    (tree / ".era-context").write_text(f"arch: 2-8-5-200\nsite: {site}\n")
    return tree, topo / "2-8-5-200-topology.json"


def _bare_lldp_switches(tmp_path, tree, *args):
    ap, argv = tmp_path / "ansible-playbook", tmp_path / "argv"
    ap.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$STUB_ARGV"\n')
    ap.chmod(0o755)
    proc = subprocess.run(["make", "--no-print-directory", "validate-lldp-switches",
                           f"REPORT_DIR={tmp_path / 'reports'}", f"ANSIBLE_PLAYBOOK={ap}", *args],
                          cwd=tree, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "STUB_ARGV": str(argv)})
    topo = next((json.loads(a)["lldp_air_topology"] for a in argv.read_text().splitlines()
                 if a.startswith("{") and "lldp_air_topology" in a), None) if argv.exists() else None
    return proc, topo


def test_deployed_air_site_is_detected_with_no_variables(tmp_path):
    tree, topo = _deployed_tree(tmp_path)
    proc, seen = _bare_lldp_switches(tmp_path, tree)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "arch=2-8-5-200  site=lldp-review" in proc.stdout
    assert ("Expectations: NVIDIA Air (Deploy in Air in "
            "input/2-8-5-200/lldp-review/2-8-5-200.xlsx)") in proc.stdout
    assert Path(seen).resolve() == topo.resolve()


def test_deployed_physical_site_gets_the_wire_map_with_no_variables(tmp_path):
    tree, _ = _deployed_tree(tmp_path, deploy_in_air="No")
    proc, seen = _bare_lldp_switches(tmp_path, tree)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not seen
    assert ("Expectations: physical Wire Map (Deploy in Air in "
            "input/2-8-5-200/lldp-review/2-8-5-200.xlsx)") in proc.stdout


@pytest.mark.parametrize("arg", ["on_air=0", "ON_AIR=0", "On_Air=No"])
def test_override_on_a_deployed_air_site_in_any_case(tmp_path, arg):
    tree, _ = _deployed_tree(tmp_path)
    proc, seen = _bare_lldp_switches(tmp_path, tree, arg)
    assert proc.returncode == 0 and not seen
    assert "Expectations: physical Wire Map (ON_AIR=" in proc.stdout


# ── validate-all runs both LLDP checks; a failure is reported, never stops the rest ──

VALIDATE_ALL_STEPS = ["validate-topology", "validate-config", "validate-ztp",
                      "validate-switch-health", "validate-servers",
                      "validate-lldp-hosts", "validate-lldp-switches"]


def _validate_all(tmp_path, fail=(), site="default"):
    """Run the real validate-all recipe with each sub-make stubbed to pass or fail."""
    stub, calls = tmp_path / "make-stub", tmp_path / "calls"
    stub.write_text('#!/bin/bash\necho "$1" >> "$STUB_CALLS"\n'
                    'case " $STUB_FAIL " in *" $1 "*) exit 2;; esac\nexit 0\n')
    stub.chmod(0o755)
    proc = subprocess.run(
        ["make", "--no-print-directory", "validate-all", "ARCH=2-8-5-200", f"SITE={site}",
         f"REPORT_DIR={tmp_path / 'reports'}", f"MAKE={stub}", "SKIP_UPLOAD=1"],
        cwd=NC, capture_output=True, text=True, timeout=120,
        env={**os.environ, "STUB_CALLS": str(calls), "STUB_FAIL": " ".join(fail)})
    ran = calls.read_text().split() if calls.exists() else []
    return proc, ran



def test_validate_all_hands_a_lower_case_override_to_its_sub_makes(tmp_path):
    stub = tmp_path / "make-stub"
    stub.write_text('#!/bin/bash\necho "$1 $MAKEFLAGS" >> "$STUB_CALLS"\nexit 0\n')
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    subprocess.run(["make", "--no-print-directory", "validate-all", "ARCH=2-8-5-200", "SITE=default",
                    f"REPORT_DIR={tmp_path / 'reports'}", f"MAKE={stub}", "SKIP_UPLOAD=1", "on_air=0"],
                   cwd=NC, capture_output=True, text=True, timeout=120,
                   env={**os.environ, "STUB_CALLS": str(calls)})
    line = next(l for l in calls.read_text().splitlines() if l.startswith("validate-lldp-switches "))
    assert "on_air=0" in line


def _summary(stdout, label):
    return next(l for l in stdout.splitlines() if l.strip().startswith(label))


def test_validate_all_passes_when_every_check_passes(tmp_path):
    proc, ran = _validate_all(tmp_path)
    assert ran == VALIDATE_ALL_STEPS
    assert proc.returncode == 0, proc.stdout
    assert "passed" in _summary(proc.stdout, "6/7  LLDP hosts")
    assert "passed" in _summary(proc.stdout, "7/7  LLDP switches")


@pytest.mark.parametrize("failing", ["validate-lldp-hosts", "validate-lldp-switches"])
def test_an_lldp_failure_does_not_stop_validate_all_but_fails_it(tmp_path, failing):
    proc, ran = _validate_all(tmp_path, fail=[failing])
    assert ran == VALIDATE_ALL_STEPS
    assert proc.returncode != 0
    label = "6/7  LLDP hosts" if failing.endswith("hosts") else "7/7  LLDP switches"
    assert "failed" in _summary(proc.stdout, label)
    for other in ("1/7  Topology", "2/7  Config", "3/7  ZTP", "4/7  Switch Health", "5/7  Servers"):
        assert "passed" in _summary(proc.stdout, other)


def test_a_failure_before_the_lldp_checks_still_runs_them(tmp_path):
    proc, ran = _validate_all(tmp_path, fail=["validate-servers"])
    assert ran == VALIDATE_ALL_STEPS and proc.returncode != 0
    assert "passed" in _summary(proc.stdout, "7/7  LLDP switches")


def test_switches_only_site_reports_lldp_hosts_na_and_still_checks_switches(tmp_path):
    site = "zzz-lldp-switches-only-probe"
    out = NC / "output" / "2-8-5-200" / site
    out.mkdir(parents=True)
    try:
        (out / ".switches-only").touch()
        proc, ran = _validate_all(tmp_path, site=site)
    finally:
        shutil.rmtree(out)
    assert "validate-lldp-hosts" not in ran and "validate-servers" not in ran
    assert ran[-1] == "validate-lldp-switches"
    assert "n/a" in _summary(proc.stdout, "6/7  LLDP hosts")
    assert proc.returncode == 0, proc.stdout


# ── ISL down on Air (round 2): the far end keeps the neighbour until its TTL ──

ISL_DOWN_RAW = NV_FIX / "air-2-8-5-200-isl-down"


def _rows(stdout, status):
    return [l.split()[1:3] for l in stdout.splitlines() if l.strip().startswith(status + " ")]


def test_isl_down_within_the_ttl_fails_on_the_down_end():
    """Captured ~38 s after core-01 swp28s0 went down: core-02 still holds core-01 (ttl 120)."""
    core02 = (ISL_DOWN_RAW / "switch-core-02.txt").read_text()
    seen, errors = lw.parse_nv_lldp(core02)
    assert seen["swp28s0"] == [{"switch": "core-01", "port": "swp28s0"}] and not errors
    assert '"ttl": 120' in core02.split("@@PORT swp28s0", 1)[1].split("@@PORT", 1)[0]
    proc = _replay("--air-topology", str(AIR_TOPOLOGY), raw=ISL_DOWN_RAW)
    assert proc.returncode == 1, proc.stdout
    assert "5 switches, 93 OK, 1 mismatched, 0 not checked" in proc.stdout
    assert _rows(proc.stdout, "MISSING") == [["core-01", "swp28s0"]]


def test_isl_down_after_the_ttl_fails_on_both_ends(tmp_path):
    """Same capture once core-02's neighbour has expired: both ISL endpoints are MISSING."""
    for f in ISL_DOWN_RAW.glob("switch-*.txt"):
        text = f.read_text()
        if f.name == "switch-core-02.txt":
            head, rest = text.split("@@PORT swp28s0\n", 1)
            block, _, tail = rest.partition("\n@@PORT ")
            doc = json.loads(block)
            doc["neighbor"] = {}
            text = head + "@@PORT swp28s0\n" + json.dumps(doc, indent=2) + "\n@@PORT " + tail
        (tmp_path / f.name).write_text(text)
    proc = _replay("--air-topology", str(AIR_TOPOLOGY), raw=tmp_path)
    assert proc.returncode == 1, proc.stdout
    assert "5 switches, 92 OK, 2 mismatched, 0 not checked" in proc.stdout
    assert sorted(_rows(proc.stdout, "MISSING")) == [["core-01", "swp28s0"], ["core-02", "swp28s0"]]


# ── Custom switch names: a switch is what the Wire Map role declares ──────────
# Release-owner Test 6 (2-8-9-800, GPU planes): the four gsl leaves carry valid
# custom names (`leaf-amber-*` = gsl-plane1, `leaf-blue-*` = gsl-plane2), so a
# hostname pattern does not identify them as switches. Captured on Air: the
# workbook, the generated topology and `switch_lldp_probe.sh` output verbatim.

CUSTOM_FIX = NV_FIX / "air-2-8-9-800-custom-gsl"
CUSTOM_WB = CUSTOM_FIX / "test06-gpu-planes.xlsx"
CUSTOM_TOPOLOGY = CUSTOM_FIX / "2-8-9-800-topology.json"
LEAVES = ["leaf-amber-01", "leaf-amber-02", "leaf-blue-01", "leaf-blue-02"]


def _custom(*extra, raw=CUSTOM_FIX):
    devices = sorted(p.name[len("switch-"):-len(".txt")] for p in raw.glob("switch-*.txt"))
    return _cli("--links", "switches", "--workbook", str(CUSTOM_WB), "--raw-dir", str(raw),
                "--devices", ",".join(devices), "--peers", ",".join(devices), *extra)


def test_custom_leaves_are_gsl_on_both_planes_and_not_switch_names():
    rows, _ = lw._wiremap(CUSTOM_WB)
    roles = {}
    for r in rows:
        for name, role in ((r["system_name"], r["system_role"]), (r["switch_name"], r["switch_role"])):
            if name in LEAVES:
                roles.setdefault(name, set()).add(role)
    assert roles == {"leaf-amber-01": {"gsl-plane1"}, "leaf-amber-02": {"gsl-plane1"},
                     "leaf-blue-01": {"gsl-plane2"}, "leaf-blue-02": {"gsl-plane2"}}
    from utils import is_switch
    assert not any(is_switch(n) for n in LEAVES)


def test_air_mgmt_links_take_switches_from_the_declared_set():
    air = lw.air_mgmt_links(str(CUSTOM_TOPOLOGY), {"leaf-amber-01", "leaf-blue-02"})
    assert air == {"leaf-amber-01": ("cust-net-edge-02", "swp5"),
                   "leaf-blue-02": ("cust-net-edge-02", "swp8")}


def test_custom_named_leaves_on_both_planes_pass_on_air():
    proc = _custom("--air-topology", str(CUSTOM_TOPOLOGY))
    assert proc.returncode == 0, proc.stdout
    assert "8 switches, 94 OK, 0 mismatched, 0 not checked" in proc.stdout


def test_custom_leaf_eth0_and_data_ports_are_expected_by_role():
    peers = {p.name[len("switch-"):-len(".txt")] for p in CUSTOM_FIX.glob("switch-*.txt")}
    exp = lw.load_expected_isl(CUSTOM_WB, peers, str(CUSTOM_TOPOLOGY))
    for leaf, port in zip(LEAVES, ("swp5", "swp6", "swp7", "swp8")):
        eth0 = [l for l in exp[leaf] if l["iface"] == "eth0"]
        assert [(l["switch"], l["port"], l["sheet"]) for l in eth0] == \
            [("cust-net-edge-02", port, "Air topology eth0")]
        assert sum(1 for l in exp[leaf] if l["iface"].startswith("swp")) == 16
    for oob in ("oob-switch-01", "oob-switch-02"):
        assert not any(l["switch"] in LEAVES for l in exp[oob])


def test_custom_leaves_keep_the_physical_wiremap_without_the_topology():
    proc = _custom()
    assert proc.returncode == 1
    assert "leaf-amber-01 eth0  expected oob-switch-01:swp26  seen cust-net-edge-02:swp5  (Wiremap row 153)" \
        in proc.stdout
    assert "leaf-blue-02 eth0  expected oob-switch-02:swp27  seen cust-net-edge-02:swp8  (Wiremap row 188)" \
        in proc.stdout


@pytest.mark.parametrize("seen, status", [
    ('"name": "swp9"', "WRONG_PORT"),
    ('"cust-net-edge-01"', "WRONG_SWITCH"),
])
def test_custom_leaf_with_the_wrong_eth0_neighbour_is_still_a_mismatch(tmp_path, seen, status):
    for f in CUSTOM_FIX.glob("switch-*.txt"):
        shutil.copy(f, tmp_path / f.name)
    raw = tmp_path / "switch-leaf-blue-02.txt"
    text = raw.read_text()
    head, eth0, rest = text.partition("@@PORT eth0\n")
    block, nxt, tail = rest.partition("@@PORT ")
    old = '"name": "swp8"' if "name" in seen else '"cust-net-edge-02"'
    assert old in block
    raw.write_text(head + eth0 + block.replace(old, seen) + nxt + tail)
    proc = _custom("--air-topology", str(CUSTOM_TOPOLOGY), raw=tmp_path)
    assert proc.returncode == 1, proc.stdout
    assert "8 switches, 93 OK, 1 mismatched, 0 not checked" in proc.stdout
    bad = [l for l in proc.stdout.splitlines() if "mismatched" not in l and status in l]
    assert len(bad) == 1 and "leaf-blue-02 eth0  expected cust-net-edge-02:swp8" in bad[0]
    assert "(Air topology eth0)" in bad[0]


def test_custom_leaves_are_found_by_declared_role_without_a_peer_inventory():
    # No peers: the leaves must come from the Wire Map role alone, so the
    # inventory `_custom` passes cannot mask a role-discovery bug.
    rows, _ = lw._wiremap(CUSTOM_WB)
    assert set(LEAVES) <= lw.declared_switches(rows)
    exp = lw.load_expected_isl(CUSTOM_WB, None, str(CUSTOM_TOPOLOGY))
    captured = sorted(p.name[len("switch-"):-len(".txt")] for p in CUSTOM_FIX.glob("switch-*.txt"))
    kind, ok, bad, uplinks = lw.KINDS["switches"], 0, [], []
    for name in captured:
        links = [l for l in exp[name] if l["switch"] in captured or l["sheet"] == "Air topology eth0"]
        uplinks += [(name, l["iface"], l["switch"]) for l in exp[name] if l not in links]
        text = (CUSTOM_FIX / f"switch-{name}.txt").read_text()
        observed, _ = kind["observed"](lw.lldp_section(text, kind["section"]))
        for f in lw.compare(links, observed):
            if f["status"] == "OK":
                ok += 1
            else:
                bad.append((name, f["iface"], f["status"]))
        if name in LEAVES:
            assert [(l["switch"], l["sheet"]) for l in links if l["iface"] == "eth0"] == \
                [("cust-net-edge-02", "Air topology eth0")]
    assert (ok, bad) == (94, [])
    assert sorted(uplinks) == [("csl-01", "swp64s0", "cust-net-edge-01"), ("csl-01", "swp64s1", "cust-net-edge-01"),
                               ("csl-02", "swp64s0", "cust-net-edge-02"), ("csl-02", "swp64s1", "cust-net-edge-02")]
