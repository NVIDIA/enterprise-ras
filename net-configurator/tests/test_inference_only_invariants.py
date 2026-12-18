# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Invariants an inference-only (North/South-only) fabric must satisfy (ERA-192).

ERA-188 decides which architectures get inference-only support, the toggle's
shape and what it removes. Nothing here depends on that decision; the cases
that do are listed in the ERA-192 test plan and are written as code only once
ERA-188 gives them an expected result.

What these tests pin now:

* The checkers (`ew_switches`, `gpu_vrf_lines`, `gpu_switch_vars`,
  `gpu_vlan_definitions`, `ns_unreachable_nodes`) are the E/W-free and N/S
  reachability invariants for any N/S-only build. Each must fire on every
  shipped site (all of which have an E/W fabric), pass a copy of a shipped
  site with its E/W fabric cut out, and catch a dropped N/S bond.
* Every shipped site is N/S-reachable today.
* With no inference-only setting in the workbook, regenerating every shipped
  workbook reproduces the committed output. The build must keep this true.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

NC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NC / "scripts"))
from _valid_archs import load_valid_archs  # noqa: E402

ARCHS = load_valid_archs()
SITES = ("default", "largescale")
SHIPPED = [(a, s) for a in ARCHS for s in SITES
           if (NC / "output" / a / s / "inventory" / "hosts").exists()]
# ADR-0150: the ERA-00017 `NA` archs ship N/S-only output; every other site has E/W.
SHIPPED_NA = [(a, s) for a, s in SHIPPED if a.endswith("-NA")]
SHIPPED_EW = [(a, s) for a, s in SHIPPED if not a.endswith("-NA")]

# E/W fabric switches: GPU leaf+spine (`gsl`, `gsl-planeN`), split GPU leaf
# (`gl-planeN`) and GPU spine (`gs-planeN`). `cs`/`cl`/`csl`/`core` are N/S;
# `oob-switch-*`/`rack-oob-*` are OOB.
EW_SWITCH_RE = re.compile(r"^(?:gsl|gl|gs)(?:-plane\d+)?-\d+$")
EW_GROUP_RE = re.compile(r"^(?:gsl|gl|gs)(?:_plane\d+)?$")
OOB_SWITCH_RE = re.compile(r"^(?:oob-switch|rack-oob)-")
GPU_VRF_RE = re.compile(r"\bvrf GPU\b")
# Switch inventory keys that carry E/W GPU ports, rails or the GPU VRF loopback.
GPU_SWITCH_KEYS = frozenset({
    "gpu_interfaces", "gpu_rail_interfaces", "gpu_rail_planes", "gpu_rails",
    "gpu_subports", "gpu_breakout_parents", "gpu_rail_subports",
    "gpu_rail_plane_subports", "vrf_gpu_loopback",
})
_COPY_IGNORE = shutil.ignore_patterns(
    "output", "input", "archive", ".git", ".venv*", "__pycache__", "*.pyc",
    ".pytest_cache", ".era-secrets", "legacy",
)
_ENV_PLACEHOLDERS = {"ERA_DEV_ALLOW_PLACEHOLDER_SECRETS": "1"}


# ---------------------------------------------------------------- checkers

def _inventory_groups(site):
    """Return {group: [members]} from `inventory/hosts` (INI)."""
    groups, current = {}, None
    for line in (site / "inventory" / "hosts").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        m = re.fullmatch(r"\[([^\]]+)\]", line)
        if m:
            current = m.group(1)
            groups.setdefault(current, [])
        elif current is not None:
            groups[current].append(line.split()[0])
    return groups


def _configs(site):
    return {p.name[:-len("-config.sh")]: p.read_text()
            for p in sorted((site / "configs").glob("*-config.sh"))}


def _switch_names(site):
    groups = _inventory_groups(site)
    names = set()
    for group in ("switches",):
        for child in groups.get(f"{group}:children", []):
            names.update(groups.get(child, []))
            for grandchild in groups.get(f"{child}:children", []):
                names.update(groups.get(grandchild, []))
    return names | set(_configs(site))


def ew_switches(site):
    """E/W switch names found in the inventory groups, host_vars or configs."""
    groups = _inventory_groups(site)
    found = {n for n in _switch_names(site) if EW_SWITCH_RE.match(n)}
    found |= {g for g in groups if EW_GROUP_RE.match(g.split(":")[0])}
    found |= {p.stem for p in (site / "inventory" / "host_vars").glob("*.yml")
              if EW_SWITCH_RE.match(p.stem)}
    return sorted(found)


def gpu_vrf_lines(site):
    """`<switch>: <line>` for every rendered line that touches VRF GPU."""
    return [f"{name}: {line}" for name, text in _configs(site).items()
            for line in text.splitlines() if GPU_VRF_RE.search(line)]


def gpu_switch_vars(site):
    """`<file>: <key>` for every E/W GPU key in switch host_vars / group_vars."""
    switches = _switch_names(site)
    inv = site / "inventory"
    files = [p for p in (inv / "host_vars").glob("*.yml") if p.stem in switches]
    files += [p for p in (inv / "group_vars").glob("*.yml")
              if p.stem not in ("servers", "switches")]
    hits = []
    for path in sorted(files):
        data = yaml.safe_load(path.read_text()) or {}
        hits += [f"{path.name}: {k}" for k in sorted(set(data) & GPU_SWITCH_KEYS)]
    return hits


def gpu_vlan_definitions(site):
    """`common.<key>` entries defining a GPU (E/W) VLAN, rail or plane."""
    main = yaml.safe_load(
        (site / "inventory" / "group_vars" / "all" / "main.yml").read_text()) or {}
    return sorted(f"common.{k}" for k in (main.get("common") or {})
                  if str(k).startswith("gpu_"))


def ns_unreachable_nodes(site):
    """Compute nodes with no N/S bond or no management address.

    A node is N/S-reachable when some N/S switch (not E/W, not OOB) renders a
    bond described with the node's name, and its host_vars has `ansible_host`.
    """
    nodes = _inventory_groups(site).get("nodes", [])
    ns_configs = [t for n, t in _configs(site).items()
                  if not EW_SWITCH_RE.match(n) and not OOB_SWITCH_RE.match(n)]
    bad = []
    for node in nodes:
        bond = re.compile(rf"^nv set interface bond\S+ description {re.escape(node)}$", re.M)
        hv = site / "inventory" / "host_vars" / f"{node}.yml"
        mgmt = (yaml.safe_load(hv.read_text()) or {}).get("ansible_host") if hv.exists() else None
        if not mgmt or not any(bond.search(t) for t in ns_configs):
            bad.append(node)
    return bad


def ew_findings(site):
    return {
        "ew_switches": ew_switches(site),
        "gpu_vrf_lines": gpu_vrf_lines(site),
        "gpu_switch_vars": gpu_switch_vars(site),
        "gpu_vlan_definitions": gpu_vlan_definitions(site),
    }


# --------------------------------------------- checker tests (no decision)

def test_shipped_site_split():
    assert len(SHIPPED_EW) == 18 and len(SHIPPED_NA) == 6


@pytest.mark.parametrize("arch,site", SHIPPED_EW, ids=[f"{a}/{s}" for a, s in SHIPPED_EW])
def test_checkers_flag_every_shipped_e_w_site(arch, site):
    """Every shipped site has an E/W fabric, so every checker must fire on it.

    Converged-core sites (no gsl/gl/gs switch) still carry the GPU VRF, GPU
    ports and GPU VLANs on `core`; there `ew_switches` must be empty, and on
    every `dedicated_gpu` site it must find the E/W switches.
    """
    site_dir = NC / "output" / arch / site
    findings = ew_findings(site_dir)
    for name in ("gpu_vrf_lines", "gpu_switch_vars", "gpu_vlan_definitions"):
        assert findings[name], f"{arch}/{site}: {name} found nothing on an E/W site"
    # The generated `convergence` is derived from the Wire Map independently
    # of these regexes: `dedicated_gpu` exactly when E/W plane switches exist.
    main = yaml.safe_load((site_dir / "inventory" / "group_vars" / "all" / "main.yml").read_text())
    if main["convergence"] == "dedicated_gpu":
        assert findings["ew_switches"], f"{arch}/{site}: dedicated_gpu site but no E/W switch found"
    else:
        assert findings["ew_switches"] == [], f"{arch}/{site}: converged site has E/W switches"


@pytest.mark.parametrize("arch,site", SHIPPED_NA, ids=[f"{a}/{s}" for a, s in SHIPPED_NA])
def test_inference_only_sites_carry_no_e_w(arch, site):
    """ADR-0150: no E/W switch, GPU VRF, GPU switch vars or GPU VLAN on an NA site."""
    site_dir = NC / "output" / arch / site
    assert ew_findings(site_dir) == {k: [] for k in ew_findings(site_dir)}
    main = yaml.safe_load((site_dir / "inventory" / "group_vars" / "all" / "main.yml").read_text())
    assert main["inference_only_enabled"] is True


@pytest.mark.parametrize("arch,site", SHIPPED, ids=[f"{a}/{s}" for a, s in SHIPPED])
def test_shipped_sites_are_ns_reachable(arch, site):
    assert ns_unreachable_nodes(NC / "output" / arch / site) == []


def _copy_site(arch, site, dst):
    src = NC / "output" / arch / site
    for sub in ("inventory", "configs"):
        shutil.copytree(src / sub, dst / sub)
    return dst


def _cut_e_w(site):
    """Remove the E/W fabric from a copied site, as an N/S-only build should."""
    for p in list((site / "configs").glob("*-config.sh")):
        name = p.name[:-len("-config.sh")]
        if EW_SWITCH_RE.match(name):
            p.unlink()
        else:
            p.write_text("".join(line for line in p.read_text().splitlines(True)
                                 if not GPU_VRF_RE.search(line)))
    inv = site / "inventory"
    for p in list((inv / "host_vars").glob("*.yml")) + list((inv / "group_vars").glob("*.yml")):
        if EW_SWITCH_RE.match(p.stem) or EW_GROUP_RE.match(p.stem):
            p.unlink()
            continue
        data = yaml.safe_load(p.read_text()) or {}
        if set(data) & GPU_SWITCH_KEYS:
            p.write_text(yaml.safe_dump({k: v for k, v in data.items()
                                         if k not in GPU_SWITCH_KEYS}))
    main = inv / "group_vars" / "all" / "main.yml"
    data = yaml.safe_load(main.read_text())
    data["common"] = {k: v for k, v in data["common"].items() if not str(k).startswith("gpu_")}
    main.write_text(yaml.safe_dump(data))
    kept, skip = [], False
    for line in (inv / "hosts").read_text().splitlines():
        m = re.fullmatch(r"\[([^\]]+)\]", line.strip())
        if m:
            skip = bool(EW_GROUP_RE.match(m.group(1).split(":")[0]))
        if skip or EW_SWITCH_RE.match(line.strip()) or EW_GROUP_RE.fullmatch(line.strip()):
            continue
        kept.append(line)
    (inv / "hosts").write_text("\n".join(kept) + "\n")


@pytest.mark.parametrize("arch", ["2-4-3-200", "2-8-9-800"])
def test_checkers_accept_a_site_with_the_e_w_fabric_cut_out(arch, tmp_path):
    """No false positives: a site with E/W removed passes every invariant."""
    site = _copy_site(arch, "default", tmp_path / "site")
    _cut_e_w(site)
    assert ew_findings(site) == {k: [] for k in ew_findings(site)}
    assert ns_unreachable_nodes(site) == []


def test_ns_reachability_checker_detects_a_dropped_bond(tmp_path):
    site = _copy_site("2-8-9-800", "default", tmp_path / "site")
    victim = _inventory_groups(site)["nodes"][0]
    for p in (site / "configs").glob("*-config.sh"):
        p.write_text("".join(line for line in p.read_text().splitlines(True)
                             if not line.rstrip().endswith(f" description {victim}")))
    assert ns_unreachable_nodes(site) == [victim]


# ------------------------------------- feature absent: output unchanged

def _regenerate(arch, site, root):
    """Copy the tool and one published workbook (by exact path), regenerate.

    Never copies the shared `input/` or `output/` trees.
    """
    dst = root / "nc"
    shutil.copytree(NC, dst, ignore=_COPY_IGNORE)
    xlsx = dst / "input" / arch / site / f"{arch}.xlsx"
    xlsx.parent.mkdir(parents=True)
    shutil.copy2(NC / "input" / arch / site / f"{arch}.xlsx", xlsx)
    env = {**os.environ, **_ENV_PLACEHOLDERS}
    r = subprocess.run([sys.executable, "scripts/excel_parser.py", "--arch", arch,
                        "--site", site, "--skip-validate"],
                       cwd=dst, capture_output=True, text=True, env=env)
    assert r.returncode == 0, f"parser failed:\n{r.stderr[-2000:]}"
    gen = subprocess.run(["ansible-playbook", "playbooks/generate-cli-configs.yml",
                          "-i", f"output/{arch}/{site}/inventory/hosts",
                          "-e", f"config_output_dir=../output/{arch}/{site}/configs"],
                         cwd=dst, capture_output=True, text=True, env=env)
    assert gen.returncode == 0, f"generate failed:\n{gen.stderr[-2000:]}"
    return dst / "output" / arch / site


def _significant(path):
    return [line for line in path.read_text().splitlines()
            if line.strip() and not line.startswith("# Generated:")]


# `secrets.yml` is the ADR-0107 placeholder reference copy that
# `security:secrets` checks; it is not generated from the workbook.
_NOT_COMPARED = {Path("group_vars/all/secrets.yml")}


def _tree_diff(built, committed, sub):
    """Differences between two trees, ignoring `# Generated:` and blank lines
    exactly as the CI `generate` drift check does."""
    a = {p.relative_to(built / sub) for p in (built / sub).rglob("*") if p.is_file()} - _NOT_COMPARED
    b = {p.relative_to(committed / sub) for p in (committed / sub).rglob("*") if p.is_file()} - _NOT_COMPARED
    out = [f"only in build: {p}" for p in sorted(a - b)]
    out += [f"only committed: {p}" for p in sorted(b - a)]
    out += [f"differs: {rel}" for rel in sorted(a & b)
            if _significant(built / sub / rel) != _significant(committed / sub / rel)]
    return out


@pytest.mark.parametrize("arch,site", SHIPPED_EW, ids=[f"{a}/{s}" for a, s in SHIPPED_EW])
def test_shipped_workbook_without_the_feature_regenerates_committed_output(arch, site, tmp_path):
    """The baseline the inference-only build must preserve: no setting, no change."""
    built = _regenerate(arch, site, tmp_path)
    committed = NC / "output" / arch / site
    assert _tree_diff(built, committed, "configs") == []
    assert _tree_diff(built, committed, "inventory") == []


def test_tree_diff_detects_a_changed_and_a_missing_config(tmp_path):
    a = _copy_site("2-4-3-200", "default", tmp_path / "a")
    b = _copy_site("2-4-3-200", "default", tmp_path / "b")
    assert _tree_diff(a, b, "configs") == [] and _tree_diff(a, b, "inventory") == []
    cfg = a / "configs" / "core-01-config.sh"
    cfg.write_text(cfg.read_text() + "nv set system hostname changed\n")
    (a / "configs" / "oob-switch-01-config.sh").unlink()
    assert _tree_diff(a, b, "configs") == [
        "only committed: oob-switch-01-config.sh", "differs: core-01-config.sh"]


@pytest.mark.parametrize("arch,site", SHIPPED_NA, ids=[f"{a}/{s}" for a, s in SHIPPED_NA])
def test_inference_only_inventory_gives_every_compute_node_an_n_s_bond_ip(arch, site):
    """No GPU subnet must not cost a compute node its CPU/N-S bond address."""
    main = yaml.safe_load((NC / "output" / arch / site / "inventory" / "group_vars" / "all" / "main.yml").read_text())
    compute = {h: d for h, d in main["devices"].items() if d.get("role") == "compute"}
    assert len(compute) in (20, 32)
    assert sorted(h for h, d in compute.items() if not d.get("bond_ip")) == []
    assert len({d["bond_ip"] for d in compute.values()}) == len(compute)


@pytest.mark.parametrize("arch,site", SHIPPED_NA, ids=[f"{a}/{s}" for a, s in SHIPPED_NA])
def test_inference_only_workbook_regenerates_committed_output(arch, site, tmp_path):
    built = _regenerate(arch, site, tmp_path)
    committed = NC / "output" / arch / site
    assert _tree_diff(built, committed, "configs") == []
    assert _tree_diff(built, committed, "inventory") == []
