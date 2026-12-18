# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A switch that rejects one config line fails the run (ERA-204, ADR-0138).

Each test feeds the REAL runner a config whose middle command is refused by a
stubbed `nv`, and a clean control config that must still pass:

* ZTP: the rendered `ztp.sh` `load_configuration` (with its `trap error ERR`).
* NOZTP: the `apply.sh` that `air-deploy.py` installs as a Node Instruction.
* push: the `push-switch-configs.yml` play, run by Ansible against localhost.
* validate-config: the playbook's own compare shell, rendered and run.

Before ADR-0138 all three runners reported success for the rejected line:
`if source` / `if ( set -e; . config )` ignore errexit inside an `if`
condition, and `bash config.sh` returns only the last command's status.
"""
import base64
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, FileSystemLoader

sys.path.insert(0, str(Path(__file__).parent))
from _shadow_stub import write_shadow  # noqa: E402

NC = Path(__file__).resolve().parent.parent
ZTP_TEMPLATE = NC / "roles" / "ztp-server" / "templates" / "ztp.sh.j2"
PUSH_PLAYBOOK = NC / "playbooks" / "push-switch-configs.yml"
VALIDATE_PLAYBOOK = NC / "playbooks" / "validate-config.yml"
ANSIBLE = Path(sys.executable).parent / "ansible-playbook"
if not ANSIBLE.exists():
    ANSIBLE = Path(shutil.which("ansible-playbook") or "ansible-playbook")

HOST = "oob-switch-01"
PASSWORD = "Era!hardened-pw7"  # pragma: allowlist secret
REJECTED = "nv set vrf OOB router bgp address-family ipv4-unicast multipaths ebgp 129"
AFTER = "nv set interface lo ipv4 address 10.255.255.1/32"
CLEAN = (
    "#!/bin/bash\n"
    "# rendered NVUE config\n"
    f"nv set system hostname {HOST}\n"
    "nv set vrf OOB router bgp address-family ipv4-unicast multipaths ebgp 64\n"
    f"{AFTER}\n"
)
MID_FILE_REJECT = CLEAN.replace("multipaths ebgp 64", "multipaths ebgp 129")


def _nv_stub(bin_dir, calls):
    """`nv` that refuses REJECTED (as NVUE refuses an out-of-range value),
    logs every call, and reads back this switch's hostname after an apply."""
    (bin_dir / "nv").write_text(
        "#!/bin/bash\n"
        f'printf "%s\\n" "nv $*" >> {calls}\n'
        f'if [ "nv $*" = {shlex.quote(REJECTED)} ]; then\n'
        "  echo 'Error: Invalid config [rev_id: 1]: multipaths ebgp: 129 is greater than the maximum 128' >&2\n"
        "  exit 1\n"
        "fi\n"
        'if [ "$1" = config ] && [ "$2" = show ]; then\n'
        f'  echo "nv set system hostname {HOST}"\n'
        "fi\n"
        "exit 0\n")


def _calls(path):
    return path.read_text().splitlines() if path.exists() else []


# ── ZTP ──────────────────────────────────────────────────────────────────

def _ztp(tmp_path, config):
    env = Environment(loader=FileSystemLoader(str(ZTP_TEMPLATE.parent)))
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    out = env.get_template(ZTP_TEMPLATE.name).render(
        switch_password=PASSWORD, switch_user="cumulus",
        cumulus_target_release="", ztp_monitoring_config="")
    funcs = []
    for name in ("error", "log", "install_ldap_packages", "password_verifies",
                 "stage_password", "load_configuration"):
        m = re.search(rf"^function {name}\(\) ?\{{.*?^\}}$", out, re.M | re.S)
        assert m, f"function {name} not found in rendered ztp.sh"
        funcs.append(m.group(0))
    assert re.search(r"^trap error ERR$", out, re.M), "ztp.sh must keep its ERR trap"
    shadow = tmp_path / "shadow"
    write_shadow(shadow, PASSWORD)
    body = ("\n".join(funcs).replace("/tmp/config-", f"{tmp_path}/config-")
            .replace("/etc/shadow", str(shadow)))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "nv.calls"
    _nv_stub(bin_dir, calls)
    (tmp_path / "served-config.sh").write_text(config)
    (bin_dir / "wget").write_text(
        "#!/bin/bash\n"
        f"case \"$3\" in */switch-password) printf '%s' {shlex.quote(PASSWORD)} > \"$2\"; exit 0 ;; esac\n"  # ERA-219 fetch
        f"cp {tmp_path / 'served-config.sh'} \"$2\"\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    work = tmp_path / "tmp"
    work.mkdir()
    script = tmp_path / "ztp-run.sh"
    script.write_text(body + "\ntrap error ERR\nhostname=" + HOST
                      + "\nPROVISION_URL=\nload_configuration\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "TMPDIR": str(work)}
    proc = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                          env=env, cwd=str(tmp_path), timeout=60)
    load_log = tmp_path / "config-load.log"
    return proc, _calls(calls), load_log.read_text() if load_log.exists() else ""


def test_ztp_fails_when_a_mid_file_line_is_rejected(tmp_path):
    proc, calls, load_log = _ztp(tmp_path, MID_FILE_REJECT)
    assert proc.returncode != 0, (
        "ztp.sh reported success although the switch rejected a config line\n"
        + proc.stdout + proc.stderr)
    assert "nv config apply -y" not in calls, "a rejected config was still applied"
    assert AFTER not in calls, "staging continued past the rejected line"
    assert "line 4" in load_log, load_log
    assert list((tmp_path / "tmp").iterdir()) == [], "config left on the switch"


def test_ztp_clean_config_still_applies(tmp_path):
    proc, calls, _ = _ztp(tmp_path, CLEAN)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert AFTER in calls
    assert "nv config apply -y" in calls


# ── NOZTP (Air Node Instruction apply.sh) ────────────────────────────────

def _apply_sh(tmp_path, config):
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "air_deploy_era204", NC / "scripts" / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cmds = mod.build_switch_ni_commands(HOST, config, "172.20.0.5", PASSWORD)
    line = next(c for c in cmds if "> /opt/era/apply.sh" in c and "base64 -d" in c)
    script = base64.b64decode(re.search(r"echo '([^']+)'", line).group(1)).decode()

    era_dir = tmp_path / "opt-era"
    era_dir.mkdir()
    (era_dir / f"{HOST}-config.sh").write_text(config)
    shadow = tmp_path / "shadow"
    write_shadow(shadow, PASSWORD)   # already current: chpasswd is not needed
    script = script.replace("/opt/era", str(era_dir)).replace("/etc/shadow", str(shadow))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "nv.calls"
    sysctl = tmp_path / "systemctl.calls"
    _nv_stub(bin_dir, calls)
    (bin_dir / "systemctl").write_text(f'#!/bin/bash\necho "$*" >> {sysctl}\n')
    for name in ("ip", "sleep", "chpasswd"):
        (bin_dir / name).write_text("#!/bin/bash\nexit 0\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    proc = subprocess.run(["bash"], input=script, capture_output=True, text=True,
                          env=env, timeout=60)
    return proc, _calls(calls), _calls(sysctl)


def test_noztp_apply_fails_when_a_mid_file_line_is_rejected(tmp_path):
    proc, calls, sysctl = _apply_sh(tmp_path, MID_FILE_REJECT)
    assert proc.returncode != 0, (
        "apply.sh reported success although the switch rejected a config line\n"
        + proc.stderr[-3000:])
    assert "nv config apply --assume-yes" not in calls, "a rejected config was applied"
    assert AFTER not in calls, "staging continued past the rejected line"
    assert "nv config save" not in calls
    assert not any("disable era-apply.service" in c for c in sysctl), \
        "the unit retired itself after a rejected line"
    assert "all attempts failed" in proc.stderr


def test_noztp_clean_config_still_applies(tmp_path):
    proc, calls, sysctl = _apply_sh(tmp_path, CLEAN)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "nv config apply --assume-yes" in calls
    assert "nv config save" in calls
    assert any("disable era-apply.service" in c for c in sysctl)


# ── push-switch-configs ──────────────────────────────────────────────────

def _push(tmp_path, config):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / f"{HOST}-config.sh").write_text(config)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "nv.calls"
    _nv_stub(bin_dir, calls)
    (bin_dir / "nv").chmod(0o755)
    plays = yaml.safe_load(PUSH_PLAYBOOK.read_text())
    play = next(p for p in plays if p["name"] == "Push config and apply (with confirm)")
    play["hosts"] = "localhost"
    play["connection"] = "local"
    play["vars"] = {**play.get("vars", {}), "config_output_dir": str(cfg_dir),
                    "hostname": HOST, "switch_ansible_password": PASSWORD,
                    "ansible_python_interpreter": sys.executable}
    pb = tmp_path / "play.yml"
    pb.write_text(yaml.safe_dump([play], sort_keys=False))
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-local"),
           "ANSIBLE_REMOTE_TEMP": str(tmp_path / "ansible-remote"),
           "ANSIBLE_NOCOLOR": "1"}
    proc = subprocess.run([str(ANSIBLE), "-i", "localhost,", str(pb)], cwd=str(NC),
                          capture_output=True, text=True, env=env, timeout=300)
    return proc, _calls(calls)


def test_push_fails_when_a_mid_file_line_is_rejected(tmp_path):
    proc, calls = _push(tmp_path, MID_FILE_REJECT)
    assert proc.returncode != 0, (
        "push-switch-configs reported success although the switch rejected a "
        "config line\n" + proc.stdout[-3000:])
    assert not any(c.startswith("nv config apply") for c in calls), \
        "a rejected config was applied"
    assert AFTER not in calls, "staging continued past the rejected line"
    assert "line 4" in proc.stdout, proc.stdout[-3000:]


def test_push_clean_config_still_applies(tmp_path):
    proc, calls = _push(tmp_path, CLEAN)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    assert AFTER in calls
    assert "nv config apply --assume-yes --confirm" in calls


# ── validate-config: a missing REQUIRED line fails ───────────────────────

def _compare(tmp_path, generated, running, unset=()):
    """Run the playbook's real compare shell for one switch."""
    plays = yaml.safe_load(VALIDATE_PLAYBOOK.read_text())
    task = next(t for p in plays for t in p.get("tasks", [])
                if t.get("name") == "Compare and format results for each switch")
    sw = "leaf01"
    shell = Environment().from_string(task["shell"]).render(
        item={"item": sw, "stdout_lines": ["nv set system hostname leaf01"]},
        hostvars={sw: {"ansible_host": "10.0.0.1"}},
        custom_unset_map={sw: list(unset)})
    work = tmp_path / "w"
    work.mkdir()
    shutil.copy(NC / "scripts" / "normalize_nvue.py", work / "normalize_nvue.py")
    (work / f"gen_{sw}.txt").write_text(generated)
    (work / f"run_{sw}.txt").write_text(running)
    shell = shell.replace("/tmp/", f"{work}/")
    proc = subprocess.run(["bash", "-c", shell], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return re.search(r"RESULT:(\w+)", proc.stdout).group(1), proc.stdout


BASE = ("nv set system hostname leaf01\n"
        "nv set system security password-hardening state enabled\n"
        "nv set router bgp autonomous-system 65001\n")


def test_validate_config_matches_identical_configs(tmp_path):
    assert _compare(tmp_path, BASE, BASE)[0] == "MATCH"


@pytest.mark.parametrize("line", [
    "nv set router bgp autonomous-system 65001",
    "nv set system security password-hardening state enabled",
])
def test_validate_config_fails_on_a_missing_required_line(tmp_path, line):
    running = BASE.replace(line + "\n", "")
    result, out = _compare(tmp_path, BASE, running)
    assert result == "MISMATCH", (
        f"`{line}` was generated but is absent from the switch, and "
        f"validate-config reported {result}\n{out.split('===RAW-DETAIL===')[0]}")


@pytest.mark.parametrize("generated,running", [
    ("nv set system aaa user cumulus password 'x'\n",  # pragma: allowlist secret
     "nv set system aaa user cumulus hashed-password '$6$abc'\n"),
    ("nv set system aaa ldap secret 'x'\n", ""),  # pragma: allowlist secret
    ("nv set system aaa ldap bind-password 'x'\n", ""),  # pragma: allowlist secret
])
def test_validate_config_secret_lines_the_switch_stores_hashed_are_not_required(
        tmp_path, generated, running):
    result, out = _compare(tmp_path, BASE + generated, BASE + running)
    assert result == "MATCH", out.split("===RAW-DETAIL===")[0]


def test_validate_config_operator_unset_key_is_not_required(tmp_path):
    gen = (BASE + "nv set system wjh channel forwarding trigger l2\n"
           "nv unset system wjh channel forwarding\n")
    result, out = _compare(tmp_path, gen, BASE, unset=["system wjh channel forwarding"])
    assert result == "MATCH", out.split("===RAW-DETAIL===")[0]


def test_validate_config_generated_ldap_credential_unset_is_not_required(tmp_path):
    """ADR-0168: the templates unset bind-dn/secret; an unset is an instruction,
    never running state, so it must not be reported MISSING."""
    gen = BASE + "nv unset system aaa ldap bind-dn\nnv unset system aaa ldap secret\n"
    result, out = _compare(tmp_path, gen, BASE)
    assert result == "MATCH", out.split("===RAW-DETAIL===")[0]


def test_validate_config_play_fails_on_any_mismatch():
    plays = yaml.safe_load(VALIDATE_PLAYBOOK.read_text())
    task = next(t for p in plays for t in p.get("tasks", [])
                if t.get("name") == "Fail if any mismatch or failure")
    assert task["when"] == "(mismatch_count | int + fail_count | int) > 0"
    assert "ignore_errors" not in task
