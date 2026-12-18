# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-241 / ADR-0152: legacy L2 OOB uplinks, Air vs physical.

On NVIDIA Air the L2 OOB switch shuts its spine bond and the bond's members
(`roles/oob-switch/templates/oob_nvue_cli.j2`), so the switch LLDP check
must not require a neighbour on those links. It may waive one only when the
generated config sets the member down AND the switch reports it
administratively down; every other link keeps the strict neighbour check.
On physical hardware the same uplinks render up, as the 2-4-3-200
reference OOB configs have them.

Fixtures in `fixtures/air-l2/<arch>/` are the two architectures the nc-v9
matrix ran with legacy L2 OOB, rendered at ca52184b with
`make generate-excel ARCH=<arch> SU=<n> OOB_MODE=l2` and `make generate`:
2-4-3-200 SU2 (Wiremap rows 119-122 are the four cables seen 18/26 on Air)
and 2-8-9-800 SU1. Each holds the workbook, the generated topology and the
generated OOB switch configs. The switch captures are built from the
topology's cables in the `switch_lldp_probe.sh` format.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

NC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(NC / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))

import isolated_tree  # noqa: E402
import lldp_wiremap_check as lw  # noqa: E402
import workbook_access as wa  # noqa: E402
from normalize_nvue import normalize_and_expand  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "air-l2"
CHECKER = NC / "scripts" / "lldp_wiremap_check.py"
REFERENCE = NC.parent / "release" / "REFERENCES" / "2-4-3-200" / "configs"
ARCHS = {
    # arch: (managed switches, the four shut cables (oob end, core end))
    "2-4-3-200": (["core-01", "core-02", "oob-switch-01", "oob-switch-02"],
                  {("oob-switch-01", "swp49"): ("core-01", "swp59s0"),
                   ("oob-switch-01", "swp51"): ("core-02", "swp59s0"),
                   ("oob-switch-02", "swp49"): ("core-01", "swp59s1"),
                   ("oob-switch-02", "swp51"): ("core-02", "swp59s1")}),
    "2-8-9-800": (["csl-01", "csl-02", "gsl-plane1-01", "gsl-plane1-02", "gsl-plane2-01",
                   "gsl-plane2-02", "oob-switch-01", "oob-switch-02"],
                  {("oob-switch-01", "swp49"): ("csl-01", "swp53s0"),
                   ("oob-switch-01", "swp51"): ("csl-02", "swp53s0"),
                   ("oob-switch-02", "swp49"): ("csl-01", "swp53s1"),
                   ("oob-switch-02", "swp51"): ("csl-02", "swp53s1")}),
}


def _workbook(arch):
    return FIX / arch / f"{arch}.xlsx"


def _topology(arch):
    return FIX / arch / "topology" / f"{arch}-topology.json"


def _cables(arch):
    doc = json.loads(_topology(arch).read_text())
    for link in doc["content"]["links"]:
        if isinstance(link, list) and len(link) == 2 and all(isinstance(e, dict) for e in link):
            yield (link[0]["node"], link[0]["interface"]), (link[1]["node"], link[1]["interface"])


def _port_block(port, peer, peer_port):
    return f"@@PORT {port}\n" + json.dumps({"neighbor": {peer: {
        "chassis": {"system-name": peer},
        "port": {"name": peer_port, "type": "ifname"}}}, "state": "enabled"}, indent=2)


def _captures(arch, admin_down=None, drop=(), rewire=None, admin=True):
    """{switch: probe output}: an LLDP neighbour on every topology cable whose
    ends are both up, and every port's admin state. `admin_down` defaults to
    the spine bond and its members on each OOB switch, as Air runs them."""
    switches, shut = ARCHS[arch]
    down = admin_down if admin_down is not None else (
        {(sw, p) for sw, p in shut} | {(sw, "spine_bond") for sw, _ in shut})
    seen, ports = {sw: [] for sw in switches}, {sw: set() for sw in switches}
    for a, b in _cables(arch):
        for (here, port), (there, there_port) in ((a, b), (b, a)):
            if here not in seen:
                continue
            ports[here].add(port)
            if a in down or b in down or (here, port) in drop:
                continue
            peer = (rewire or {}).get((here, port), (there, there_port))
            seen[here].append(_port_block(port, *peer))
    out = {}
    for sw in switches:
        text = f"RESULT|{sw}|OK|192.0.2.1|{sw}\n---RAW:lldp_nv---\n" + "\n".join(seen[sw]) + "\n"
        if admin:
            names = sorted(ports[sw] | {p for s, p in down if s == sw} | {"spine_bond"}
                           if sw.startswith("oob") else ports[sw])
            text += "---RAW:link_admin---\n" + "".join(
                f"{p} {'down' if (sw, p) in down else 'up'}\n" for p in names)
        out[sw] = text
    return out


def _run(tmp_path, arch, files, topology=True, configs=None):
    raw = tmp_path / "raw"
    raw.mkdir(parents=True)
    for name, text in files.items():
        (raw / f"switch-{name}.txt").write_text(text)
    switches = ",".join(ARCHS[arch][0])
    args = ["--links", "switches", "--workbook", str(_workbook(arch)), "--raw-dir", str(raw),
            "--devices", switches, "--peers", switches]
    if topology:
        args += ["--air-topology", str(topology if topology is not True else _topology(arch))]
    if configs:
        args += ["--air-configs", str(configs)]
    proc = subprocess.run([sys.executable, str(CHECKER), *args],
                          capture_output=True, text=True, cwd=NC)
    return proc


def _rows(proc, status):
    return [l for l in proc.stdout.splitlines() if l.strip().startswith(status + " ")]


# ── Air L2: shut links pass only when intended and live state are down ──────

@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_air_l2_shut_links_pass_when_intended_and_live_down(tmp_path, arch):
    proc = _run(tmp_path, arch, _captures(arch))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    shut = _rows(proc, "SHUT")
    assert len(shut) == 8, proc.stdout
    for (oob, port), (core, core_port) in ARCHS[arch][1].items():
        assert any(f" {oob} {port} " in l and f"expected {core}:{core_port}" in l for l in shut)
        assert any(f" {core} {core_port} " in l and f"expected {oob}:{port}" in l for l in shut)
    assert "8 intentionally down" in proc.stdout and "0 mismatched, 0 not checked" in proc.stdout


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_shut_link_live_up_fails(tmp_path, arch):
    switches, shut = ARCHS[arch]
    (oob, port), (core, core_port) = next(iter(shut.items()))
    down = {k for k in shut if k != (oob, port)} | {(sw, "spine_bond") for sw, _ in shut}
    # Live up but still no neighbour (e.g. the far end ignores it): the
    # member's live state contradicts the generated intent.
    proc = _run(tmp_path, arch, _captures(arch, admin_down=down, drop={(oob, port), (core, core_port)}))
    assert proc.returncode == 1, proc.stdout
    bad = _rows(proc, "SHUT_LIVE_UP")
    assert len(bad) == 1 and f" {oob} {port} " in bad[0], proc.stdout
    assert any(f" {core} {core_port} " in l for l in _rows(proc, "MISSING")), proc.stdout
    assert len(_rows(proc, "SHUT")) == 6


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_shut_link_with_bond_live_up_fails(tmp_path, arch):
    switches, shut = ARCHS[arch]
    oob = sorted({sw for sw, _ in shut})[0]
    down = set(shut) | {(sw, "spine_bond") for sw, _ in shut if sw != oob}
    proc = _run(tmp_path, arch, _captures(arch, admin_down=down))
    assert proc.returncode == 1, proc.stdout
    bad = _rows(proc, "SHUT_LIVE_UP")
    assert len(bad) == 2 and all(f" {oob} " in l for l in bad), proc.stdout
    assert len(_rows(proc, "SHUT")) == 4, proc.stdout


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_shut_link_without_live_state_fails(tmp_path, arch):
    proc = _run(tmp_path, arch, _captures(arch, admin=False))
    assert proc.returncode == 1, proc.stdout
    assert len(_rows(proc, "SHUT_NO_STATE")) == 4, proc.stdout
    assert len(_rows(proc, "MISSING")) == 4 and not _rows(proc, "SHUT")


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_intended_up_link_without_or_with_wrong_neighbour_fails(tmp_path, arch):
    switches, _ = ARCHS[arch]
    expected = lw.load_expected_isl(_workbook(arch), set(switches), str(_topology(arch)))
    a = switches[0]
    up = [l for l in expected[a] if l["iface"] != "eth0" and not l.get("shut")]
    gone, swapped = up[0], up[1]
    proc = _run(tmp_path, arch, _captures(
        arch, drop={(a, gone["iface"])},
        rewire={(a, swapped["iface"]): (swapped["switch"], gone["port"])}))
    assert proc.returncode == 1, proc.stdout
    assert any(f" {a} {gone['iface']} " in l for l in _rows(proc, "MISSING")), proc.stdout
    assert any(f" {a} {swapped['iface']} " in l for l in _rows(proc, "WRONG_PORT")), proc.stdout
    assert len(_rows(proc, "SHUT")) == 8


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_live_down_without_generated_intent_is_missing(tmp_path, arch):
    """Observed down state alone cannot waive a neighbour: drop the generated
    shutdown of one member and the link is strict again."""
    configs = tmp_path / "configs"
    shutil.copytree(FIX / arch / "configs", configs)
    cfg = configs / "oob-switch-01-config.sh"
    cfg.write_text(cfg.read_text().replace(
        "nv set interface swp49,swp51 link state down", "nv set interface swp51 link state down"))
    proc = _run(tmp_path, arch, _captures(arch), configs=configs)
    assert proc.returncode == 1, proc.stdout
    (core, core_port) = ARCHS[arch][1][("oob-switch-01", "swp49")]
    missing = _rows(proc, "MISSING")
    assert len(missing) == 2 and any(f" {core} {core_port} " in l for l in missing), proc.stdout
    assert len(_rows(proc, "SHUT")) == 6


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_exception_is_air_l2_only(tmp_path, arch):
    files = _captures(arch)
    phys = _run(tmp_path / "phys", arch, files, topology=False)
    assert phys.returncode == 1 and not _rows(phys, "SHUT")
    l3 = tmp_path / "l3" / "topology"
    l3.mkdir(parents=True)
    doc = json.loads(_topology(arch).read_text())
    doc["_oob_uplink_mode"] = "l3"
    (l3 / f"{arch}-topology.json").write_text(json.dumps(doc))
    shutil.copytree(FIX / arch / "configs", l3.parent / "configs")
    air_l3 = _run(tmp_path / "l3run", arch, files, topology=l3 / f"{arch}-topology.json")
    assert air_l3.returncode == 1 and not _rows(air_l3, "SHUT")
    assert len(_rows(air_l3, "MISSING")) == 8


# ── derivation from the generated config, not a list ────────────────────────

@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_shut_members_derive_from_the_generated_bond(arch):
    for cfg in sorted((FIX / arch / "configs").glob("oob-switch-*-config.sh")):
        assert lw.intentionally_shut(cfg.read_text()) == {"swp49", "swp51"}


@pytest.mark.parametrize("text,shut", [
    ("nv set interface up_bond bond member swp50,swp52\n"
     "nv set interface up_bond link state down\nnv set interface swp50,swp52 link state down\n",
     {"swp50", "swp52"}),
    ("nv set interface spine_bond bond member swp49-50\n"
     "nv set interface spine_bond link state down\nnv set interface swp49-50 link state down\n",
     {"swp49", "swp50"}),
    # Port Disabled (ADR-0143) alone is not a shut bond member.
    ("nv set interface swp3 link state down\n", set()),
    # The bond is up: its members are not waived even if one is down.
    ("nv set interface spine_bond bond member swp49,swp51\n"
     "nv set interface spine_bond link state up\nnv set interface swp49 link state down\n", set()),
    # The bond is down but a member is not.
    ("nv set interface spine_bond bond member swp49,swp51\n"
     "nv set interface spine_bond link state down\nnv set interface swp49 link state down\n",
     {"swp49"}),
])
def test_shut_member_derivation(text, shut):
    assert lw.intentionally_shut(text) == shut


def test_switch_probe_reports_admin_state_of_every_port():
    probe = (NC / "scripts" / "switch_lldp_probe.sh").read_text()
    assert "---RAW:link_admin---" in probe and "/flags" in probe
    text = "---RAW:lldp_nv---\n---RAW:link_admin---\nswp49 down\nspine_bond down\nswp1 up\n"
    assert lw.parse_link_admin(lw.lldp_section(text, "link_admin")) == {
        "swp49": "down", "spine_bond": "down", "swp1": "up"}


# ── physical L2 render: uplinks up, as the 2-4-3-200 reference has them ─────

UPLINK_STATE_RE = re.compile(r"^nv set interface (\S+) link state (up|down)$")


def _link_states(text, ifaces):
    out = {}
    for line in text.splitlines():
        if not line.startswith("nv set interface"):
            continue
        for norm in normalize_and_expand(line):
            m = UPLINK_STATE_RE.match(norm)
            if m and m.group(1) in ifaces:
                out[m.group(1)] = m.group(2)
    return out


SITE = "l2fx"  # the site the fixtures were rendered under


def _render(tmp_path, arch, deploy_in_air, disable=None):
    root = isolated_tree.context_tree(tmp_path / f"{arch}-{deploy_in_air}")
    xlsx = isolated_tree.seed_site(root, arch, site=SITE, src=_workbook(arch))
    wb = openpyxl.load_workbook(xlsx)
    wa.set_setting(wb, "deploy_in_air", deploy_in_air)
    if disable:
        ws, cols, first = wa.sheet_table(wb, "Wiremap")
        if "port disabled" not in cols:
            ws.cell(first - 1, max(cols.values()) + 1, "Port Disabled")
            ws, cols, first = wa.sheet_table(wb, "Wiremap")
        for r in range(first, ws.max_row + 1):
            if (ws.cell(r, cols["system name (a)"]).value,
                    ws.cell(r, cols["port (a)"]).value) == disable:
                ws.cell(r, cols["port disabled"]).value = "Yes"
                break
        else:
            raise AssertionError(f"no Wiremap row {disable}")
    wb.save(xlsx)
    p, inv = isolated_tree.run_parser(root, arch, SITE, "--skip-validate")
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml",
         "-i", f"output/{arch}/{SITE}/inventory/hosts",
         "-e", f"config_output_dir=../output/{arch}/{SITE}/configs"],
        cwd=root, capture_output=True, text=True)
    assert gen.returncode == 0, gen.stdout[-1500:] + gen.stderr[-1500:]
    return root / "output" / arch / SITE / "configs"


UPLINKS = {"spine_bond", "swp49", "swp51"}


@pytest.fixture(scope="module")
def physical(tmp_path_factory):
    return _render(tmp_path_factory.mktemp("phys"), "2-4-3-200", "No")


@pytest.mark.internal_only("release/REFERENCES/2-4-3-200")
@pytest.mark.parametrize("host", ["oob-switch-01", "oob-switch-02"])
def test_physical_l2_uplinks_render_up_like_the_reference(physical, host):
    ref = _link_states((REFERENCE / f"{host}.sh").read_text(), UPLINKS)
    assert ref == {i: "up" for i in UPLINKS}
    assert _link_states((physical / f"{host}-config.sh").read_text(), UPLINKS) == ref


@pytest.mark.parametrize("arch", sorted(ARCHS))
def test_air_l2_render_still_shuts_the_uplinks(tmp_path, arch):
    configs = _render(tmp_path, arch, "Yes")
    stamp = re.compile(r"^# Generated: .*$", re.M)
    for cfg in sorted((FIX / arch / "configs").glob("*.sh")):
        got = (configs / cfg.name).read_text()
        assert _link_states(got, UPLINKS) == {i: "down" for i in UPLINKS}
        assert stamp.sub("", got) == stamp.sub("", cfg.read_text())


def test_missing_ip_assignment_mode_keeps_the_air_shutdown(tmp_path):
    configs = _render(tmp_path, "2-4-3-200", "No")
    root, inv = configs.parents[3], configs.parent / "inventory"
    for hv in inv.glob("host_vars/oob-switch-*.yml"):
        text = hv.read_text()
        assert re.search(r"^ip_assignment_mode: static$", text, re.M), hv
        hv.write_text(re.sub(r"^ip_assignment_mode: .*\n", "", text, flags=re.M))
    gen = subprocess.run(
        ["ansible-playbook", "playbooks/generate-cli-configs.yml", "-i", str(inv / "hosts"),
         "-e", f"config_output_dir={configs}", "--limit", "oob-switch-01,oob-switch-02"],
        cwd=root, capture_output=True, text=True)
    assert gen.returncode == 0, gen.stdout[-1500:] + gen.stderr[-1500:]
    for host in ("oob-switch-01", "oob-switch-02"):
        text = (configs / f"{host}-config.sh").read_text()
        assert _link_states(text, UPLINKS) == {i: "down" for i in UPLINKS}, host


def test_workbook_disabled_uplink_stays_down_on_physical(tmp_path):
    configs = _render(tmp_path, "2-4-3-200", "No", disable=("oob-switch-01", "swp51"))
    text = (configs / "oob-switch-01-config.sh").read_text()
    assert _link_states(text, UPLINKS) == {"spine_bond": "up", "swp49": "up", "swp51": "down"}
    ups = [l for l in text.splitlines() if l.endswith(" link state up")]
    assert not any("swp51" in normalize_and_expand(l)[0] or "swp51" in l for l in ups), ups
