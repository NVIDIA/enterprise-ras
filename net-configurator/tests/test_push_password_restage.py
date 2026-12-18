# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""push-switch-configs stages the switch password only when it is not already current.

ADR-0078 D7d, extended to push-switch-configs (ERA-111 / ERA-201): NVUE's
password-history rule refuses `nv set ... password <current>`, so a re-push
with the password already current failed at `Stage switch password in NVUE`
on every switch (rev-7 Air). Play 2 now asks root's /etc/shadow, with the
password on stdin, whether it already verifies, and stages only when it does
not, including when the check itself cannot run (sudo refused, no python3,
no libcrypt). These tests run the playbook's own tasks under ansible-playbook
with `become` kept (a stub sudo), a stub `nv`, a stub `ssh` that behaves like
a Cumulus login (with a forced password change when expired) and a private
shadow file.
"""

import importlib.util
import json
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
PLAYBOOK = NC / "playbooks" / "push-switch-configs.yml"
CHECK = "Check whether switch_ansible_password is already current"
STAGE = "Stage switch password in NVUE"
needs_ansible = pytest.mark.skipif(not shutil.which("ansible-playbook"),
                                   reason="ansible-playbook not installed")

# Ansible skips the become exe when the runner already is the become user (a
# root CI runner with become_user root), so the harness becomes a user that is
# never the runner; the stub sudo then always runs, whatever the runner's uid.
BECOME_USER = "era111-become-stub"
SUDO_OK = """#!/bin/bash
printf '%s\\0' "$@" >> "$STUB_DIR/sudo.argv"
while [ $# -gt 0 ]; do case "$1" in -u|-p) shift 2;; -*) shift;; *) break;; esac; done
exec "$@"
"""
SUDO_REFUSED = """#!/bin/bash
printf '%s\\0' "$@" >> "$STUB_DIR/sudo.argv"
echo "sudo: a password is required" >&2
exit 1
"""
NV = """#!/bin/bash
printf '%s\\n' "$*" >> "$STUB_DIR/nv.log"
"""
PYTHON3 = """#!/bin/bash
printf '%s\\0' "$@" >> "$STUB_DIR/python3.argv"
{env}exec {py} "$@"
"""
SSHPASS = """#!/bin/bash
printf '%s\\0' "$@" >> "$STUB_DIR/sshpass.argv"
[ "$1" = "-e" ] && shift
exec "$@"
"""
# A Cumulus login: /bin/true checks $SSHPASS; -tt prompts like sshd + passwd,
# forcing the change when the account is expired, and updates the shadow file.
SSH = """#!/bin/bash
printf '%s\\0' "$@" >> "$STUB_DIR/ssh.argv"
cur=$(cat "$STUB_DIR/current")
if [ "${@: -1}" = "/bin/true" ]; then
  [ ! -e "$STUB_DIR/expired" ] && [ "$SSHPASS" = "$cur" ] && exit 0
  echo "Permission denied, please try again." >&2; exit 5
fi
printf "cumulus@10.0.0.1's password: "; IFS= read -r pw
[ "$pw" = "$cur" ] || { echo "Permission denied"; exit 255; }
if [ -e "$STUB_DIR/expired" ]; then
  echo "You are required to change your password immediately (administrator enforced)."
  printf "Current password: "; IFS= read -r old
  printf "New password: "; IFS= read -r new
  printf "Retype new password: "; IFS= read -r again
  [ "$old" = "$cur" ] && [ "$new" = "$again" ] || { echo "passwd: Authentication token manipulation error"; exit 1; }
  printf '%s' "$new" > "$STUB_DIR/current"; rm -f "$STUB_DIR/expired"
  printf '%s' "$new" | {py} "$STUB_DIR/setshadow.py"
  echo "passwd: password updated successfully"; exit 0
fi
printf "cumulus@sw1:mgmt:~$ "; IFS= read -r _; exit 0
"""
SETSHADOW = """import ctypes, sys
lib = ctypes.CDLL("libcrypt.so.1")
lib.crypt.restype = ctypes.c_char_p
lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
h = lib.crypt(sys.stdin.read().encode(), b"$6$era111salt$").decode()
open(sys.argv[0].rsplit("/", 1)[0] + "/shadow", "w").write(
    "root:*:20000:0:99999:7:::\\ncumulus:%s:20000:0:99999:7:::\\n" % h)
"""


def _plays():
    return yaml.safe_load(PLAYBOOK.read_text())


def _play(name):
    return next(p for p in _plays() if p["name"] == name)


def _play2():
    return _play("Push config and apply (with confirm)")


def _task(name):
    for task in _play2()["tasks"]:
        if task.get("name") == name:
            return json.loads(json.dumps(task))
    raise AssertionError(f"push-switch-configs.yml: no Play 2 task named {name!r}")


def _verify(check):
    """The command task inside the check block (the block itself has no command)."""
    inner = [t for t in check.get("block", []) if "ansible.builtin.command" in t]
    assert len(inner) == 1, "the check must be a block around exactly one command task"
    return inner[0]


def _pw():
    return "Era111Rp" + secrets.token_hex(6) + "#7"


def _run(tmp_path, password, *, shadow=True, current=None, sudo=SUDO_OK, python3="real",
         check_mode=False, play1=False, expired=False, boot=None):
    """Run Play 2's check + Stage (optionally after Play 1); return (result, stub dir)."""
    d = tmp_path / "stub"
    d.mkdir()
    stubs = {"sudo": sudo, "nv": NV, "sshpass": SSHPASS,
             "ssh": SSH.replace("{py}", sys.executable)}
    if python3 == "real":
        stubs["python3"] = PYTHON3.format(env="", py=sys.executable)
    elif python3 == "no-libcrypt":
        (d / "lib").mkdir()
        (d / "lib" / "libcrypt.so.1").write_text("not an ELF\n")
        stubs["python3"] = PYTHON3.format(env=f"LD_LIBRARY_PATH={d / 'lib'} ", py=sys.executable)
    path = f"{d}:/usr/bin:/bin"
    if python3 == "missing":
        sysbin = d / "sysbin"
        sysbin.mkdir()
        for src in (Path("/usr/bin"), Path("/bin")):
            for tool in src.iterdir():
                if not tool.name.startswith("python") and not (sysbin / tool.name).exists():
                    (sysbin / tool.name).symlink_to(tool)
        path = f"{d}:{sysbin}"
    for name, body in stubs.items():
        (d / name).write_text(body)
        (d / name).chmod(0o755)
    (d / "setshadow.py").write_text(SETSHADOW)
    login = current if current is not None else password
    (d / "current").write_text(login)
    if expired:
        (d / "expired").write_text("")
    if shadow:
        subprocess.run([sys.executable, str(d / "setshadow.py")], input=login, text=True,
                       check=True)
    check, stage = _task(CHECK), _task(STAGE)
    _verify(check)["ansible.builtin.command"]["argv"][-1] = str(d / "shadow")
    plays = []
    if play1:
        plays.append(_play("Bootstrap switch password"))
    play2 = {k: v for k, v in _play2().items() if k != "tasks"}
    play2["tasks"] = [check, stage]
    plays.append(play2)
    for p in plays:
        p["hosts"] = "sw1"
    (tmp_path / "play.yml").write_text(yaml.safe_dump(plays, sort_keys=False))
    (tmp_path / "hosts").write_text(
        f"sw1 ansible_host=10.0.0.1 ansible_connection=local "
        f"ansible_python_interpreter={sys.executable} ansible_become_exe={d / 'sudo'} "
        f"ansible_become_user={BECOME_USER}\n"
        f"localhost ansible_connection=local ansible_python_interpreter={sys.executable}\n")
    variables = {"switch_ansible_password": password}
    if boot is not None:
        variables["switch_bootstrap_password"] = boot
    (tmp_path / "vars.json").write_text(json.dumps(variables))
    env = {"PATH": path,
           "HOME": str(tmp_path), "STUB_DIR": str(d),
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "at"), "ANSIBLE_INJECT_INVOCATION": "true",
           "ANSIBLE_CALLBACK_RESULT_FORMAT": "json", "ANSIBLE_HOST_KEY_CHECKING": "False",
           # Pipelining: no module temp file to hand to the unprivileged stub user.
           "ANSIBLE_PIPELINING": "True"}
    cmd = [shutil.which("ansible-playbook"), "-vvv", "-i", str(tmp_path / "hosts"),
           str(tmp_path / "play.yml"), "-e", f"@{tmp_path / 'vars.json'}"]
    if check_mode:
        cmd.append("--check")
    r = subprocess.run(cmd, cwd=tmp_path, env=env, capture_output=True, text=True)
    return r, d


def _read(path):
    return path.read_text() if path.exists() else ""


def _staged(d):
    return _read(d / "nv.log").splitlines()


def _assert_clean(r, d, password):
    """No password in Ansible's output or in any argv except a staging `nv set`."""
    assert password not in r.stdout + r.stderr
    for argv in ("python3.argv", "sudo.argv", "ssh.argv", "sshpass.argv"):
        assert password not in _read(d / argv), argv


def _recap_ok(r):
    assert r.returncode == 0, r.stdout[-3000:]
    assert "failed=0" in r.stdout and "unreachable=0" in r.stdout


@needs_ansible
def test_repush_with_current_password_skips_the_stage(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw)
    _recap_ok(r)
    assert _staged(d) == [], "a password that already verifies must not be re-staged"
    assert BECOME_USER in _read(d / "sudo.argv"), "the check must run through become"
    _assert_clean(r, d, pw)


@needs_ansible
def test_password_not_yet_current_is_still_staged(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw, current="SomeOther1!x")
    _recap_ok(r)
    assert _staged(d) == [f"set system aaa user cumulus password {pw}"]
    _assert_clean(r, d, pw)


@needs_ansible
def test_unreadable_shadow_is_rc2_and_still_stages(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw, shadow=False)
    _recap_ok(r)
    assert _staged(d) == [f"set system aaa user cumulus password {pw}"]
    assert _read(d / "python3.argv"), "the verifier must have run"
    program = _play2()["vars"]["_era_password_verify_py"]
    rc = subprocess.run([sys.executable, "-c", program, "cumulus", str(d / "shadow")],
                        input=pw, text=True).returncode
    assert rc == 2, "a missing shadow file is the verifier's rc 2, not rc 1"
    _assert_clean(r, d, pw)


@needs_ansible
def test_refused_sudo_still_stages_and_the_play_continues(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw, sudo=SUDO_REFUSED)
    _recap_ok(r)
    assert _read(d / "sudo.argv"), "become must have been attempted"
    assert _staged(d) == [f"set system aaa user cumulus password {pw}"]
    _assert_clean(r, d, pw)


@needs_ansible
def test_missing_python3_still_stages(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw, python3="missing")
    _recap_ok(r)
    assert _staged(d) == [f"set system aaa user cumulus password {pw}"]
    _assert_clean(r, d, pw)


@needs_ansible
def test_missing_libcrypt_still_stages(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw, python3="no-libcrypt")
    _recap_ok(r)
    assert _read(d / "python3.argv"), "the verifier must have run"
    assert _staged(d) == [f"set system aaa user cumulus password {pw}"]


@needs_ansible
def test_check_mode_changes_nothing_and_does_not_fail(tmp_path):
    pw = _pw()
    r, d = _run(tmp_path, pw, current="SomeOther1!x", check_mode=True)
    _recap_ok(r)
    assert _staged(d) == []


@needs_ansible
def test_expired_bootstrap_then_check_skips_the_stage(tmp_path):
    pw, boot = _pw(), "Boot111x" + secrets.token_hex(4) + "!"
    r, d = _run(tmp_path, pw, current=boot, expired=True, play1=True, boot=boot)
    _recap_ok(r)
    assert "changed factory/expired password to switch_ansible_password" in r.stdout
    assert _read(d / "current") == pw and not (d / "expired").exists()
    assert _staged(d) == [], "Play 1 made the password current, so it must not be re-staged"
    _assert_clean(r, d, pw)
    assert boot not in r.stdout + r.stderr


def test_check_runs_as_root_on_stdin_with_no_log_on_every_path():
    names = [t.get("name") for t in _play2()["tasks"]]
    assert names.index(CHECK) + 1 == names.index(STAGE)
    assert names.index(CHECK) > names.index("Run config script (stage NVUE changes)")
    check, stage = _task(CHECK), _task(STAGE)
    verify = _verify(check)
    cmd = verify["ansible.builtin.command"]
    assert cmd["stdin"] == "{{ switch_ansible_password }}" and cmd["stdin_add_newline"] is False
    assert "switch_ansible_password" not in json.dumps(cmd["argv"])
    assert cmd["argv"][-1] == "/etc/shadow"
    assert verify["become"] is True and verify["failed_when"] is False
    assert verify["changed_when"] is False
    assert check.get("rescue"), "a check that cannot run must be rescued, not abort the play"
    for task in check["block"] + check["rescue"] + [stage]:
        assert task.get("no_log") is True, task.get("name")
    reg = verify["register"]
    assert stage["when"] == f"{reg}.rc | default(1) != 0"
    assert any(t.get("ansible.builtin.set_fact", {}).get(reg) == {"rc": 1}
               for t in check["rescue"])


def test_verifier_is_the_shared_d7d_program():
    assert _verify(_task(CHECK))["ansible.builtin.command"]["argv"][:2] == ["python3", "-c"]
    spec = importlib.util.spec_from_file_location("air_deploy", NC / "scripts" / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert _play2()["vars"]["_era_password_verify_py"] == mod.PASSWORD_VERIFY_PY
