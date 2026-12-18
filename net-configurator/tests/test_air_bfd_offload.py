# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Air delivers software BFD to Cumulus VX; physical keeps offload (ERA-221,
ADR-0170).

Cumulus VX 5.19.0 has no `sx_bfd`, so it rejects `nv set router bfd offload
enabled` and the whole apply fails. The generated config keeps that line for
physical switches. Only the configuration DELIVERED in Air is rewritten to an
explicit `nv set router bfd offload disabled`, using the existing Air context:

* NOZTP: `air-deploy.py` Node Instructions (Air-only by construction);
* ZTP: the ztp-server role and the status page copy, for switches with
  `ip_assignment_mode: dhcp` (Deploy in Air = Yes, ERA-48);
* direct push: `push-switch-configs.yml`, same per-switch Air context;
* validate-config compares an Air switch with what Air delivered.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment

sys.path.insert(0, str(Path(__file__).parent))
import test_rejected_config_line_fails_the_run as runners  # noqa: E402

NC = Path(__file__).resolve().parent.parent
OUTPUT = NC / "output"
TEMPLATE = NC / "roles" / "core" / "templates" / "core_nvue_cli.j2"
ENABLED = "nv set router bfd offload enabled"
DISABLED = "nv set router bfd offload disabled"
HOST = runners.HOST
MINI = ("#!/bin/bash\n"
        f"nv set system hostname {HOST}\n"
        "nv set router bfd state enabled\n"
        "nv set router bfd profile underlay min-tx-interval 300\n"
        f"{ENABLED}\n"
        f"{runners.AFTER}\n")


def _air_deploy():
    spec = importlib.util.spec_from_file_location("air_deploy_bfd", NC / "scripts" / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _offload_configs():
    return [p for p in sorted(OUTPUT.glob("*/*/configs/*-config.sh")) if "bfd offload" in p.read_text()]


# ── the source (physical) config is unchanged ───────────────────────────

def test_generated_config_keeps_offload_enabled_for_physical():
    assert f"\n{ENABLED}\n" in TEMPLATE.read_text()
    configs = _offload_configs()
    assert configs
    for p in configs:
        text = p.read_text()
        assert text.splitlines().count(ENABLED) == 1, p
        assert DISABLED not in text and "nv show platform" not in text, p


def test_air_rewrite_changes_exactly_the_offload_line():
    mod = _air_deploy()
    for p in _offload_configs():
        src = p.read_text().splitlines()
        air = mod.air_vx_config(p.read_text()).splitlines()
        assert len(air) == len(src), p
        changed = [(a, b) for a, b in zip(src, air) if a != b]
        assert changed == [(ENABLED, DISABLED)], p


def test_air_rewrite_matches_only_the_exact_command():
    mod = _air_deploy()
    text = f"# {ENABLED}\n  {ENABLED}\n{ENABLED} x\nnv set router bfd state enabled\n"
    assert mod.air_vx_config(text) == text


# ── NOZTP (Air Node Instructions) ───────────────────────────────────────

def test_noztp_node_instruction_delivers_software_bfd():
    mod = _air_deploy()
    nis = mod.build_switch_nis(HOST, MINI, "172.20.0.5", runners.PASSWORD)
    delivered = next(n for n in nis if n["executor"] == "file")["files"][f"/opt/era/{HOST}-config.sh"]
    assert delivered == MINI.replace(ENABLED, DISABLED)


def test_noztp_review_script_delivers_software_bfd():
    import base64
    import re
    mod = _air_deploy()
    cmds = mod.build_switch_ni_commands(HOST, MINI, "172.20.0.5", runners.PASSWORD)
    line = next(c for c in cmds if f"> /opt/era/{HOST}-config.sh" in c)
    delivered = base64.b64decode(re.search(r"echo '([^']+)'", line).group(1)).decode()
    assert delivered == MINI.replace(ENABLED, DISABLED)


# ── ZTP server and status page (Air vs physical by Deploy in Air) ───────

AIR_SW, PHYS_SW = "air-sw", "phys-sw"


def _play_tasks(path: Path, names: list[str], tmp_path: Path) -> list[dict]:
    doc = yaml.safe_load(path.read_text())
    tasks = doc if isinstance(doc[0], dict) and "hosts" not in doc[0] else \
        [t for play in doc for t in play.get("tasks", [])]
    picked = []
    for name in names:
        task = next(t for t in tasks if t.get("name") == name)
        task = yaml.safe_load(yaml.safe_dump(task).replace("/var/www/ztp", str(tmp_path / "www"))
                              .replace("/var/lib/era-ztp", str(tmp_path / "lib"))
                              .replace("/var/lib/era-status", str(tmp_path / "status-lib")))
        for mod in ("copy", "ansible.builtin.copy"):
            if mod in task:
                task[mod].pop("owner", None)
                task[mod].pop("group", None)
        picked.append(task)
    return picked


def _serve(tmp_path: Path, path: Path, names: list[str]) -> dict[str, str]:
    cfg = tmp_path / "configs"
    cfg.mkdir()
    for sw in (AIR_SW, PHYS_SW):
        (cfg / f"{sw}-config.sh").write_text(MINI)
    (tmp_path / "www" / "configs").mkdir(parents=True)
    inv = tmp_path / "hosts"
    inv.write_text(
        "[local]\nlocalhost ansible_connection=local\n"
        f"[switches]\n{AIR_SW} hostname={AIR_SW} ip_assignment_mode=dhcp\n"
        f"{PHYS_SW} hostname={PHYS_SW} ip_assignment_mode=static\n")
    pb = tmp_path / "play.yml"
    pb.write_text(yaml.safe_dump([{
        "hosts": "localhost", "gather_facts": False,
        "vars": {"config_output_dir": "configs", "ansible_python_interpreter": sys.executable},
        "tasks": _play_tasks(path, names, tmp_path)}], sort_keys=False))
    env = {**os.environ, "ANSIBLE_LOCAL_TEMP": str(tmp_path / "al"), "ANSIBLE_NOCOLOR": "1"}
    proc = subprocess.run([str(runners.ANSIBLE), "-i", str(inv), str(pb)], cwd=str(tmp_path),
                          capture_output=True, text=True, env=env, timeout=300)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    return {sw: (tmp_path / "www" / "configs" / f"{sw}-config.sh").read_text() for sw in (AIR_SW, PHYS_SW)}


@pytest.mark.parametrize("path,names", [
    (NC / "roles" / "ztp-server" / "tasks" / "main.yml",
     ["Stage the switch configs to serve (ERA-254)", "Copy CLI switch configurations into the staged set",
      "Serve software BFD to Air (Cumulus VX) switches", "Publish the staged switch configurations (ERA-254)"]),
    (NC / "playbooks" / "setup-status-page.yml",
     ["Decide whether the ZTP server step already serves the switch configs here (ERA-254)",
      "Stage the switch configs for the status page (ERA-254)", "Copy generated switch configs into the staged set",
      "Serve software BFD to Air (Cumulus VX) switches", "Publish the staged switch configs to web root (ERA-254)"]),
], ids=["ztp-server", "status-page"])
def test_air_ztp_serves_software_bfd_and_physical_keeps_offload(tmp_path, path, names):
    served = _serve(tmp_path, path, names)
    assert served[AIR_SW] == MINI.replace(ENABLED, DISABLED)
    assert served[PHYS_SW] == MINI


# ── direct push ─────────────────────────────────────────────────────────

def _push(tmp_path: Path, ip_mode: str):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / f"{HOST}-config.sh").write_text(MINI)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "nv.calls"
    runners._nv_stub(bin_dir, calls)
    (bin_dir / "nv").chmod(0o755)
    plays = yaml.safe_load(runners.PUSH_PLAYBOOK.read_text())
    play = next(p for p in plays if p["name"] == "Push config and apply (with confirm)")
    play.update(hosts="localhost", connection="local")
    play["vars"] = {**play.get("vars", {}), "config_output_dir": str(cfg_dir), "hostname": HOST,
                    "switch_ansible_password": runners.PASSWORD, "ip_assignment_mode": ip_mode,
                    "ansible_python_interpreter": sys.executable}
    pb = tmp_path / "play.yml"
    pb.write_text(yaml.safe_dump([play], sort_keys=False))
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "al"), "ANSIBLE_REMOTE_TEMP": str(tmp_path / "ar"),
           "ANSIBLE_NOCOLOR": "1"}
    proc = subprocess.run([str(runners.ANSIBLE), "-i", "localhost,", str(pb)], cwd=str(NC),
                          capture_output=True, text=True, env=env, timeout=300)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    return runners._calls(calls)


@pytest.mark.parametrize("ip_mode,want", [("dhcp", DISABLED), ("static", ENABLED)], ids=["air", "physical"])
def test_direct_push_delivers_the_mode_for_its_deployment(tmp_path, ip_mode, want):
    calls = _push(tmp_path, ip_mode)
    assert [c for c in calls if c.startswith("nv set router bfd offload")] == [want]
    assert "nv set router bfd state enabled" in calls
    assert "nv set router bfd profile underlay min-tx-interval 300" in calls
    assert "nv config apply --assume-yes --confirm" in calls


# ── validate-config compares an Air switch with what Air delivered ──────

def _compare(tmp_path, generated, running, ip_mode):
    plays = yaml.safe_load(runners.VALIDATE_PLAYBOOK.read_text())
    task = next(t for p in plays for t in p.get("tasks", [])
                if t.get("name") == "Compare and format results for each switch")
    sw = "leaf01"
    shell = Environment().from_string(task["shell"]).render(
        item={"item": sw, "stdout_lines": ["nv set system hostname leaf01"]},
        hostvars={sw: {"ansible_host": "10.0.0.1", "ip_assignment_mode": ip_mode}},
        custom_unset_map={sw: []})
    work = tmp_path / "w"
    work.mkdir()
    shutil.copy(NC / "scripts" / "normalize_nvue.py", work / "normalize_nvue.py")
    (work / f"gen_{sw}.txt").write_text(generated)
    (work / f"run_{sw}.txt").write_text(running)
    proc = subprocess.run(["bash", "-c", shell.replace("/tmp/", f"{work}/")],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.split("RESULT:")[1].split()[0]


BASE = "nv set system hostname leaf01\nnv set router bfd state enabled\n"


@pytest.mark.parametrize("ip_mode,running,want", [
    ("dhcp", DISABLED, "MATCH"),
    ("dhcp", ENABLED, "MISMATCH"),
    ("static", ENABLED, "MATCH"),
    ("static", DISABLED, "MISMATCH"),
], ids=["air-software", "air-offload", "physical-offload", "physical-software"])
def test_validate_config_expects_the_delivered_mode(tmp_path, ip_mode, running, want):
    assert _compare(tmp_path, BASE + ENABLED + "\n", BASE + running + "\n", ip_mode) == want
