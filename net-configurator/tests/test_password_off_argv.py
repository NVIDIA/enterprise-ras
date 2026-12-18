# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-111 (ADR-0145): no password in any argv the tool constructs.

Process arguments are world-readable (``ps auxww``). Every path that hands a
password to ``sshpass`` must use ``sshpass -e`` with ``SSHPASS`` set only in the
child's environment, and Ansible ``environment:`` is not such a path: Ansible
prepends ``VAR=value`` to the module command and runs it as ``/bin/sh -c``.

These tests inspect what is constructed, not ``ps``:

* the Air ``ProxyCommand`` string Ansible passes to ``ssh``;
* the module command lines Ansible executes (its ``-vvv`` ``EXEC`` lines) for
  ``restart-ldap-switches`` and ``push-switch-configs``, run against stub
  ``sshpass``/``ssh``/``timeout`` that record their argv and ``SSHPASS``;
* the ``ansible`` argv ``fix-ext-storage-frr.py`` builds;
* the ``deploy-servers-via-jump`` entry point that supplies ``SSHPASS``;
* every shipped file, for a literal ``sshpass -p``.
"""
import base64
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
needs_ansible = pytest.mark.skipif(not shutil.which("ansible-playbook"),
                                   reason="ansible-playbook required")

STUB_TIMEOUT = '#!/bin/bash\nshift\nexec "$@"\n'
STUB_SSHPASS = """#!/bin/bash
f="$STUB_LOG/sshpass.$$.$RANDOM"
printf '%s\\0' "$@" > "$f.argv"
printf '%s' "$SSHPASS" > "$f.env"
[ "$1" = "-e" ] && shift
exec "$@"
"""
STUB_SSH = """#!/bin/bash
f="$STUB_LOG/ssh.$$.$RANDOM"
printf '%s\\0' "$@" > "$f.argv"
echo ok
"""


def _password(tmp_path):
    """A fresh token per run, wrapped in shell metacharacters."""
    token = secrets.token_hex(8)
    m1, m2 = tmp_path / "PWN1", tmp_path / "PWN2"
    return token, f"-{token}'q\"d$HOME $(touch {m1}) `touch {m2}`;&x y\\z", [m1, m2]


def _stub(bin_dir, name, body):
    path = bin_dir / name
    path.write_text(body)
    path.chmod(0o755)


def _task(playbook, name):
    for play in yaml.safe_load((NC / "playbooks" / playbook).read_text()):
        for task in play.get("tasks", []):
            if task.get("name") == name:
                return dict(task)
    raise AssertionError(f"{playbook}: no task named {name!r}")


def _pipelining():
    """The repo's ansible.cfg value: module args then travel on stdin, not a file."""
    cfg = (NC / "ansible.cfg").read_text()
    m = re.search(r"^pipelining\s*=\s*(\S+)", cfg, re.MULTILINE)
    return m.group(1) if m else "False"


def _ansible_env(tmp_path, bin_dir, log):
    return {"PATH": f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin",
            "HOME": str(tmp_path), "STUB_LOG": str(log),
            "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-tmp"),
            "ANSIBLE_PIPELINING": _pipelining(),
            "ANSIBLE_HOST_KEY_CHECKING": "False"}


# (playbook, task name, extra vars; the password var is listed first)
TASK_CASES = [
    ("restart-ldap-switches.yml", "Restart LDAP service on each switch",
     {"switch_password": None, "ldap_switches": ["sw1"]}),
    ("push-switch-configs.yml", "Probe whether switch_ansible_password already works",
     {"_target_password": None, "_bootstrap_user": "cumulus", "_ssh_opts": "-o X=1"}),
    ("push-switch-configs.yml", "Confirm switch_ansible_password works",
     {"_target_password": None, "_bootstrap_user": "cumulus", "_ssh_opts": "-o X=1"}),
]

INVENTORY = """[jump]
localhost ansible_connection=local ansible_python_interpreter={py}
[switches]
sw1 ansible_host=10.0.0.1
"""


def _run_task(tmp_path, playbook, name, extra, password):
    bin_dir, log = tmp_path / "bin", tmp_path / "log"
    bin_dir.mkdir()
    log.mkdir()
    for stub, body in (("timeout", STUB_TIMEOUT), ("sshpass", STUB_SSHPASS),
                       ("ssh", STUB_SSH)):
        _stub(bin_dir, stub, body)
    task = _task(playbook, name)
    for key in ("when", "run_once", "delegate_to"):
        task.pop(key, None)
    play = [{"hosts": "localhost", "gather_facts": False, "tasks": [task]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    (tmp_path / "hosts").write_text(INVENTORY.format(py=sys.executable))
    pw_var = next(iter(extra))
    variables = {**extra, pw_var: password, "ansible_host": "10.0.0.1"}
    (tmp_path / "vars.json").write_text(json.dumps(variables))
    r = subprocess.run(["ansible-playbook", "-vvv", "-i", str(tmp_path / "hosts"),
                        str(tmp_path / "play.yml"), "-e", f"@{tmp_path / 'vars.json'}"],
                       cwd=tmp_path, env=_ansible_env(tmp_path, bin_dir, log),
                       capture_output=True, text=True)
    return r, log


@needs_ansible
@pytest.mark.parametrize("playbook,name,extra", TASK_CASES,
                         ids=[f"{c[0]}:{c[1][:28]}" for c in TASK_CASES])
def test_module_command_carries_no_password(tmp_path, playbook, name, extra):
    secret, password, markers = _password(tmp_path)
    r, log = _run_task(tmp_path, playbook, name, extra, password)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:].replace(password, "<PW>")

    execs = [ln for ln in out.splitlines() if " EXEC " in ln]
    assert execs, "ansible -vvv printed no EXEC lines; the check would be vacuous"
    leaked = [ln.replace(secret, "<PW>")[:200] for ln in execs if secret in ln]
    assert not leaked, f"password in the module command Ansible runs: {leaked}"

    envs = sorted(log.glob("sshpass.*.env"))
    assert envs, "task never called sshpass"
    for env_file in envs:
        assert env_file.read_bytes() == password.encode(), "SSHPASS is not the exact password"
    for argv in sorted(log.glob("*.argv")):
        assert secret not in argv.read_text(), f"password in argv: {argv.name}"
        if argv.name.startswith("sshpass."):
            assert argv.read_text().split("\0")[0] == "-e"
    for marker in markers:
        assert not marker.exists(), "command substitution in the password executed"
    assert secret not in out, "password reached Ansible's output (set no_log)"


AIR_INVENTORY = """[jump]
utility ansible_host=203.0.113.7 ansible_port=2222 ansible_user=ubuntu
[nodes]
srv1 ansible_host=10.1.0.1
[storage]
[support]
"""


@needs_ansible
def test_air_proxy_command_carries_no_password(tmp_path):
    secret, password, _ = _password(tmp_path)
    shutil.copytree(NC / "playbooks" / "vars", tmp_path / "vars")
    play = [{"hosts": "srv1", "gather_facts": False, "vars_files": ["vars/air_proxy.yml"],
             "tasks": [{"debug": {"msg": "ARGS<<{{ ansible_ssh_common_args }}>>"}}]}]
    (tmp_path / "play.yml").write_text(yaml.safe_dump(play, sort_keys=False))
    (tmp_path / "hosts").write_text(AIR_INVENTORY)
    (tmp_path / "vars.json").write_text(json.dumps(
        {"server_ansible_password": password, "via_server": True}))
    env = {**os.environ, "HOME": str(tmp_path), "ANSIBLE_LOCAL_TEMP": str(tmp_path / "t")}
    r = subprocess.run(["ansible-playbook", "-i", str(tmp_path / "hosts"),
                        str(tmp_path / "play.yml"), "-e", f"@{tmp_path / 'vars.json'}"],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-2000:].replace(password, "<PW>")
    m = re.search(r"ARGS<<(.*?)>>", r.stdout, re.DOTALL)
    assert m, r.stdout[-2000:]
    args = m.group(1)
    assert "ProxyCommand=" in args, args
    assert secret not in args, "password in the ssh ProxyCommand argv"
    assert re.search(r"ProxyCommand=\S*sshpass -e ssh ", args), args


_FIX = NC / "scripts" / "fix-ext-storage-frr.py"


def _load_fix():
    sys.path.insert(0, str(NC / "scripts"))
    spec = importlib.util.spec_from_file_location("fix_ext_storage_frr_era111", _FIX)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


NODE_SHELL = "ext-storage-node-shell.yml"


def test_fix_ext_storage_hop_carries_no_password(tmp_path, monkeypatch):
    secret, password, _ = _password(tmp_path)
    fix = _load_fix()
    calls = []

    result = "ERA_NODE_RESULT rc=0 out=%s err=" % base64.b64encode(b"FIX|n|OK|x").decode()

    def fake_run(cmd, **kw):
        calls.append((cmd, kw.get("env") or {}))
        return subprocess.CompletedProcess(cmd, 0, f'    "msg": "{result}"\n', "")

    monkeypatch.setattr(fix.subprocess, "run", fake_run)
    rc, out = fix._run_via_jump(tmp_path / "hosts", password, "172.20.0.9", "echo hi")
    assert (rc, out) == (0, "FIX|n|OK|x\n") and len(calls) == 1
    cmd, env = calls[0]
    assert not [a for a in cmd if secret in a], "password in the ansible-playbook argv"
    assert password in env.values(), "password must reach the ansible-playbook child by env"
    assert cmd[0] == "ansible-playbook" and Path(cmd[3]) == NC / "playbooks" / NODE_SHELL
    assert "sshpass -e ssh " in json.loads(cmd[cmd.index("-e") + 1])["era_node_cmd"]
    task = _task(NODE_SHELL, "Run the remediation on the node")
    assert task["no_log"] is True and "lookup('env'" in task["ansible.builtin.shell"]["stdin"]


_WRAPPER = NC / "scripts" / "with-server-sshpass.py"
STUB_PLAYBOOK = """#!/usr/bin/env python3
import json, os, sys
json.dump({"argv": sys.argv, "sshpass": os.environ.get("SSHPASS")},
          open(os.environ["STUB_REC"], "w"))
"""
VAULT_PW = "era111-vault"  # pragma: allowlist secret


def _site(tmp_path, secrets_text):
    inv = tmp_path / "inventory"
    (inv / "group_vars" / "all").mkdir(parents=True)
    (inv / "hosts").write_text("[jump]\nutility ansible_host=203.0.113.7\n[nodes]\nsrv1\n")
    (inv / "group_vars" / "all" / "secrets.yml").write_text(secrets_text)
    stub = tmp_path / "fake-playbook"
    stub.write_text(STUB_PLAYBOOK)
    stub.chmod(0o755)
    (tmp_path / "vault-pw").write_text(VAULT_PW + "\n")
    return inv, stub, tmp_path / "vault-pw"


def _vault(*args, stdin=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANSIBLE_VAULT")}
    return subprocess.run(["ansible-vault", *args], input=stdin, check=True,
                          capture_output=True, text=True, env=env).stdout


def _run_wrapper(tmp_path, command, **extra_env):
    env = {k: v for k, v in os.environ.items()
           if k not in ("SSHPASS", "ANSIBLE_ARGS") and not k.startswith("ANSIBLE_VAULT")}
    env.update(STUB_REC=str(tmp_path / "rec.json"), HOME=str(tmp_path),
               ANSIBLE_CONFIG=str(tmp_path / "no-ansible.cfg"), **extra_env)
    r = subprocess.run([sys.executable, str(_WRAPPER), "--", *command], cwd=tmp_path,
                       env=env, capture_output=True, text=True, timeout=120)
    rec = tmp_path / "rec.json"
    return r, (json.loads(rec.read_text()) if rec.exists() else None)


def _check(r, got, password, secret):
    assert r.returncode == 0, r.stderr.replace(password, "<PW>")[-2000:]
    assert got["sshpass"] == password
    assert not [a for a in got["argv"] if secret in a], "password in the child argv"
    assert secret not in r.stdout + r.stderr


@needs_ansible
def test_deploy_via_jump_supplies_sshpass_by_env_only(tmp_path):
    secret, password, _ = _password(tmp_path)
    inv, stub, _ = _site(tmp_path, yaml.safe_dump({"server_ansible_password": password}))
    r, got = _run_wrapper(tmp_path, [str(stub), "-i", str(inv / "hosts"), "play.yml"])
    _check(r, got, password, secret)

    makefile = (NC / "Makefile").read_text()
    recipe = makefile.split("\ndeploy-servers-via-jump:", 1)[1].split("\n\n", 1)[0]
    assert "scripts/with-server-sshpass.py -- \\" in recipe, recipe


@needs_ansible
@pytest.mark.parametrize("source", ["ANSIBLE_ARGS", "command", "env"])
def test_wrapper_decrypts_whole_file_vault_from_every_source(tmp_path, source):
    """Greptile/Devin review on !390: vault sources the playbook honours work here too."""
    secret, password, _ = _password(tmp_path)
    inv, stub, vault_pw = _site(tmp_path, yaml.safe_dump({"server_ansible_password": password}))
    _vault("encrypt", str(inv / "group_vars" / "all" / "secrets.yml"),
           "--vault-password-file", str(vault_pw))
    command = [str(stub), "-i", str(inv / "hosts"), "play.yml"]
    extra = {}
    if source == "ANSIBLE_ARGS":
        extra["ANSIBLE_ARGS"] = f"--vault-password-file {vault_pw}"
    elif source == "command":
        command.append(f"--vault-password-file={vault_pw}")
    else:
        extra["ANSIBLE_VAULT_PASSWORD_FILE"] = str(vault_pw)
    r, got = _run_wrapper(tmp_path, command, **extra)
    _check(r, got, password, secret)


@needs_ansible
def test_wrapper_resolves_inline_vault_alias_and_extra_vars(tmp_path):
    secret, password, _ = _password(tmp_path)
    inv, stub, vault_pw = _site(tmp_path, "")
    inline = _vault("encrypt_string", "--vault-password-file", str(vault_pw),
                    "--stdin-name", "real_pw", stdin=password)
    (inv / "group_vars" / "all" / "secrets.yml").write_text(
        inline + 'server_ansible_password: "{{ real_pw }}"\n')
    command = [str(stub), "-i", str(inv / "hosts"), "play.yml"]
    r, got = _run_wrapper(tmp_path, command, ANSIBLE_ARGS=f"--vault-password-file {vault_pw}")
    _check(r, got, password, secret)

    r, got = _run_wrapper(tmp_path, command + ["-e", "server_ansible_password=from-extra-vars"],
                          ANSIBLE_ARGS=f"--vault-password-file {vault_pw}")
    assert r.returncode == 0 and got["sshpass"] == "from-extra-vars"


@needs_ansible
def test_wrapper_uses_saved_vault_pass_only_without_an_explicit_source(tmp_path, monkeypatch):
    sys.path.insert(0, str(NC / "scripts"))
    spec = importlib.util.spec_from_file_location("with_server_sshpass_era111", _WRAPPER)
    wrapper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wrapper)
    saved = tmp_path / "saved"
    saved.write_text("x\n")
    monkeypatch.setattr(wrapper, "find_vault_password_file", lambda **_: saved)
    monkeypatch.setattr(wrapper, "has_native_vault_source", lambda env: False)
    env = {}
    wrapper._default_vault_source(["-i", "h"], env)
    assert env == {"ANSIBLE_VAULT_PASSWORD_FILE": str(saved)}
    for args in (["--ask-vault-pass"], ["-J"], ["--vault-id", "dev@prompt"],
                 ["--vault-password-file=/p"]):
        env = {}
        wrapper._default_vault_source(args, env)
        assert env == {}, args
    assert wrapper.playbook_args(["pb", "-i", "h"], {"ANSIBLE_ARGS": "-v --ask-vault-pass"}) \
        == ["-i", "h", "-v", "--ask-vault-pass"]


@needs_ansible
def test_wrapper_failures_are_actionable(tmp_path):
    secret, password, _ = _password(tmp_path)
    inv, stub, vault_pw = _site(tmp_path, yaml.safe_dump({"server_ansible_password": password}))
    hosts = str(inv / "hosts")
    r, _ = _run_wrapper(tmp_path, [str(stub)])
    assert r.returncode == 1 and "rejected these arguments" in r.stderr
    r, _ = _run_wrapper(tmp_path, [str(stub), "-i", "localhost,", "play.yml"])
    assert r.returncode == 1 and "no [jump] host" in r.stderr
    r, _ = _run_wrapper(tmp_path, [str(tmp_path / "no-such-command"), "-i", hosts, "p.yml"])
    assert r.returncode == 127 and "cannot run" in r.stderr
    r = subprocess.run([sys.executable, str(_WRAPPER), "true"], capture_output=True, text=True)
    assert r.returncode == 2
    _vault("encrypt", str(inv / "group_vars" / "all" / "secrets.yml"),
           "--vault-password-file", str(vault_pw))
    r, got = _run_wrapper(tmp_path, [str(stub), "-i", hosts, "p.yml"])
    assert r.returncode == 1 and got is None
    assert "cannot resolve server_ansible_password" in r.stderr


_SKIP_DIRS = {".git", "tests", "input", "output", "archive", "__pycache__"}
_SSHPASS_P = re.compile(r"""sshpass['",\s]+-p\b""")


def test_no_shipped_file_uses_sshpass_p():
    hits = []
    for root, dirs, files in os.walk(NC):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".venv")]
        for name in files:
            path = Path(root) / name
            if path.suffix not in {".py", ".sh", ".yml", ".yaml", ".j2", ".md"} \
                    and name != "Makefile":
                continue
            for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                if _SSHPASS_P.search(line):
                    hits.append(f"{path.relative_to(NC)}:{n}")
    assert hits == [], f"sshpass -p puts the password in argv: {hits}"



@needs_ansible
def test_era_servers_guard_passes_when_sshpass_is_set(tmp_path):
    (tmp_path / "hosts").write_text("[jump]\n[nodes]\n[storage]\n[support]\n")
    env = {k: v for k, v in os.environ.items() if k != "SSHPASS"}
    env.update(HOME=str(tmp_path), ANSIBLE_LOCAL_TEMP=str(tmp_path / "t"),
               SSHPASS="x")  # pragma: allowlist secret
    r = subprocess.run(["ansible-playbook", "playbooks/era-servers.yml", "-i",
                        str(tmp_path / "hosts"), "-e", "via_server=true"],
                       cwd=NC, env=env, capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-2000:]


@needs_ansible
@pytest.mark.parametrize("extra", [
    pytest.param([], id="no-limit"),
    pytest.param(["-l", "srv1"], id="limit-server"),
    pytest.param(["-l", "srv1", "--tags", "lldp"], id="limit-and-tags"),
])
def test_era_servers_guard_fires_under_limit_and_tags(tmp_path, extra):
    # The documented direct-run form is `-l <server>`, which excludes localhost;
    # the guard must still fire before any ProxyCommand connection is tried.
    (tmp_path / "hosts").write_text(
        "[jump]\nutility ansible_host=192.0.2.9\n"
        "[nodes]\nsrv1 ansible_host=192.0.2.5\nsrv2 ansible_host=192.0.2.6\n"
        "srv3 ansible_host=192.0.2.7\nsrv4 ansible_host=192.0.2.8\n"
        "[storage]\n[support]\n")
    env = {k: v for k, v in os.environ.items() if k != "SSHPASS"}
    env.update(HOME=str(tmp_path), ANSIBLE_LOCAL_TEMP=str(tmp_path / "t"))
    try:
        r = subprocess.run(["ansible-playbook", "playbooks/era-servers.yml", "-i",
                            str(tmp_path / "hosts"), "-e", "via_server=true", *extra],
                           cwd=NC, env=env, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        pytest.fail("guard did not fire: ansible-playbook tried to connect (timed out)")
    out = r.stdout + r.stderr
    assert r.returncode != 0, out[-2000:]
    assert "needs the jump-host password in SSHPASS" in out, out[-2000:]
    assert "TASK [wait_for_connection]" not in out, out[-2000:]
    assert "TASK [Set hostname]" not in out, out[-2000:]


# --- Ansible's module invocation log (Codex review of 25d0d0a8) -------------
# A module logs "Invoked with <every arg>" to the target's journal/syslog unless
# the task is no_log; `stdin` is not a no_log argument, so a password delivered
# on stdin is logged on the jump. The sitecustomize below replaces the journal
# and syslog writers in the module process, so a test can read that log.
SITECUSTOMIZE = """import os, sys, types
_log = os.environ.get("ERA_MODULE_LOG")
if _log:
    def _rec(*a, **k):
        with open(_log, "a") as f:
            f.write(repr((a, k)) + "\\n")
    import syslog
    syslog.syslog = _rec
    syslog.openlog = lambda *a, **k: None
    sd, j, d = (types.ModuleType(n) for n in ("systemd", "systemd.journal", "systemd.daemon"))
    j.send = j.sendv = _rec
    d.booted = lambda: True
    sd.journal, sd.daemon = j, d
    sys.modules.update({"systemd": sd, "systemd.journal": j, "systemd.daemon": d})
"""
STUB_SSH_FIX = """#!/bin/bash
printf '%s\\0' "$@" > "$STUB_LOG/ssh.$$.argv"
cat >/dev/null
echo "FIX|ext-storage-01|OK|stub node"
"""
# Ansible's real ssh connection plugin, with a stand-in ssh that runs the remote
# command locally: at -vvv the plugin prints each command's raw (rc, stdout,
# stderr), which holds the module's whole result, invocation included
# (Codex re-review of 99f5e617).
STUB_JUMP_SSH = """#!/bin/bash
for a; do last=$a; done
exec /bin/sh -c "$last"
"""
JUMP_ONLY = ("[jump]\nutility ansible_host=192.0.2.10 ansible_connection=ssh"
             " ansible_ssh_executable={ssh} ansible_python_interpreter={py}\n")
VERBOSE = {"ANSIBLE_INJECT_INVOCATION": "true", "ANSIBLE_VERBOSITY": "3",
           "ANSIBLE_PIPELINING": "True"}


def _logged_env(tmp_path):
    """Stub sshpass/ssh, a module-log interceptor, and a verbose ssh-connected jump."""
    bin_dir, log, pp = tmp_path / "bin", tmp_path / "log", tmp_path / "pp"
    for d in (bin_dir, log, pp):
        d.mkdir()
    for stub, body in (("sshpass", STUB_SSHPASS), ("ssh", STUB_SSH_FIX),
                       ("jump-ssh", STUB_JUMP_SSH)):
        _stub(bin_dir, stub, body)
    (pp / "sitecustomize.py").write_text(SITECUSTOMIZE)
    (tmp_path / "hosts").write_text(JUMP_ONLY.format(ssh=bin_dir / "jump-ssh",
                                                     py=sys.executable))
    env = {**_ansible_env(tmp_path, bin_dir, log), **VERBOSE, "PYTHONPATH": str(pp),
           "ERA_MODULE_LOG": str(tmp_path / "module.log")}
    return env, log


def _module_log(tmp_path):
    path = tmp_path / "module.log"
    return path.read_text() if path.exists() else ""


def _sshpass_envs(log):
    return [p.read_text() for p in log.glob("sshpass.*.env")]


def _ad_hoc(tmp_path, env, *extra):
    return subprocess.run(["ansible", "jump", "-i", str(tmp_path / "hosts"), "-m", "shell",
                           "-a", json.dumps({"cmd": "cat >/dev/null",
                                             "stdin": "{{ lookup('env', 'LEAK_PW') }}"}),
                           *extra], cwd=tmp_path, env=env, capture_output=True, text=True,
                          timeout=120)


@needs_ansible
def test_harness_catches_an_unprotected_stdin(tmp_path):
    """Control: the harness sees the leaks Codex reproduced, so clean checks mean something.

    ``ansible_no_target_syslog`` alone (99f5e617) clears the module log, but the
    verbose SSH output still carries the injected invocation's stdin.
    """
    secret, password, _ = _password(tmp_path)
    env, _ = _logged_env(tmp_path)
    env["LEAK_PW"] = password
    r = _ad_hoc(tmp_path, env)
    assert r.returncode == 0, (r.stdout + r.stderr)[-2000:].replace(password, "<PW>")
    assert secret in _module_log(tmp_path)
    assert secret in r.stdout + r.stderr
    (tmp_path / "module.log").unlink()
    r = _ad_hoc(tmp_path, env, "-e", '{"ansible_no_target_syslog": true}')
    assert r.returncode == 0
    assert secret not in _module_log(tmp_path)
    assert secret in r.stdout + r.stderr, "the 99f5e617 fix no longer leaks; control is stale"


@needs_ansible
def test_fix_ext_storage_hop_keeps_password_out_of_every_log(tmp_path, monkeypatch):
    """fix-ext-storage-frr.py's own hop, run for real against a verbose ssh-connected jump."""
    secret, password, markers = _password(tmp_path)
    fix = _load_fix()
    env, log = _logged_env(tmp_path)
    ran = []
    real_run = subprocess.run

    def run(cmd, **kw):
        kw["env"] = {**kw["env"], **env}
        ran.append(real_run(cmd, cwd=tmp_path, **kw))
        return ran[-1]

    monkeypatch.setattr(fix.subprocess, "run", run)
    rc, node_out = fix._run_via_jump(tmp_path / "hosts", password, "172.20.0.9", "echo hi")
    (r,) = ran
    out = r.stdout + r.stderr
    assert r.returncode == 0 and rc == 0, out.replace(password, "<PW>")[-3000:]
    assert " EXEC " in out, "not verbose; the check would be vacuous"
    assert _sshpass_envs(log) == [password], "the node password must reach sshpass -e"
    assert secret not in _module_log(tmp_path), "password in the jump's module log"
    assert secret not in out, "password in the controller's output"
    assert "stdout and stderr censored due to no log" in out
    assert not [m for m in markers if m.exists()], "password was shell-evaluated"
    assert [ln for ln in node_out.splitlines() if ln.startswith("FIX|")] == [
        "FIX|ext-storage-01|OK|stub node"]


def _ztp_doc_command():
    doc = (NC / "docs" / "ZTP_VALIDATION.md").read_text()
    blocks = [b for b in re.findall(r"```bash\n(.*?)```", doc, re.DOTALL) if '"stdin"' in b]
    assert len(blocks) == 1, "expected one documented ad-hoc stdin command"
    return blocks[0]


@needs_ansible
def test_ztp_validation_doc_command_keeps_password_out_of_every_log(tmp_path):
    secret, password, markers = _password(tmp_path)
    env, log = _logged_env(tmp_path)
    script = _ztp_doc_command().replace("output/<arch>/<site>/inventory/hosts",
                                        str(tmp_path / "hosts"))
    r = subprocess.run(["bash", "-c", script], input=password + "\n", cwd=tmp_path, env=env,
                       capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out.replace(password, "<PW>")[-3000:]
    assert " EXEC " in out and "utility | CHANGED" in out
    assert _sshpass_envs(log) == [password]
    assert secret not in _module_log(tmp_path), "password in the jump's module log"
    assert secret not in out, "password in the verbose output"
    assert not [m for m in markers if m.exists()]


def _tasks(node):
    for task in node or []:
        if isinstance(task, dict):
            yield task
            for key in ("block", "rescue", "always"):
                yield from _tasks(task.get(key))


def _stdin_tasks():
    for path in sorted([*NC.glob("playbooks/**/*.yml"), *NC.glob("roles/**/*.yml")]):
        doc = yaml.safe_load(path.read_text())
        if not isinstance(doc, list):
            continue
        plays = [p for p in doc if isinstance(p, dict)]
        roots = [p.get(k) for p in plays for k in ("pre_tasks", "tasks", "post_tasks", "handlers")]
        if "roles" in path.parts:
            roots = [plays]
        for root in roots:
            for task in _tasks(root):
                if any(isinstance(v, dict) and "stdin" in v for v in task.values()):
                    yield path.relative_to(NC), task


def test_every_stdin_task_is_no_log():
    found = list(_stdin_tasks())
    assert len(found) >= 14, "stdin task discovery found too few tasks"
    assert not [f"{p}: {t.get('name')}" for p, t in found if t.get("no_log") is not True]


def test_every_ad_hoc_stdin_command_is_no_log():
    """An ad-hoc `-a {...stdin...}` has no task keywords, so it must run under ANSIBLE_NO_LOG.

    The set is pinned to the one whose logs are checked live above.
    """
    hits = {}
    for path in [NC / "Makefile", *NC.glob("scripts/**/*.py"), *NC.glob("scripts/**/*.sh"),
                 *NC.glob("docs/**/*.md"), NC / "README.md"]:
        text = path.read_text(errors="replace")
        if re.search(r"""["']stdin["']\s*:""", text):
            hits[str(path.relative_to(NC))] = "ANSIBLE_NO_LOG=True ansible " in text
    assert hits == {"docs/ZTP_VALIDATION.md": True}
