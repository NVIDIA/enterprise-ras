# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""The ldap role never prints an LDAP user's password (ERA-213, ADR-0166).

The user tasks of the real `roles/ldap/tasks/main.yml`, from generating the
SSHA hashes to removing the temp files, run with `ansible-playbook` on
localhost under the repo's `ansible.cfg`. `slappasswd` and `ldapadd` are stubs.
The users get dummy passwords, and the play's whole output must hold none of
them at the default verbosity, at `-vvv`, and at `-vvv --diff`.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "roles" / "ldap" / "tasks" / "main.yml"
FIRST, LAST = "Generate SSHA passwords for users", "Remove LDIF + secret temp files"
DUMMIES = ["E213LdapUserPwOne", "E213LdapUserPwTwo"]

pytestmark = pytest.mark.skipif(not shutil.which("ansible-playbook"), reason="ansible-playbook required")


def _play(tmp_path):
    tasks = yaml.safe_load(TASKS.read_text())
    names = [t.get("name") for t in tasks]
    user_tasks = tasks[names.index(FIRST):names.index(LAST) + 1]
    for t in user_tasks:
        if "template" in str(next(k for k in t if k != "name")):
            t["ansible.builtin.template"]["src"] = str(ROOT / "roles" / "ldap" / "templates" / "users.j2")
    users = [{"username": u, "firstname": u, "lastname": "Test", "password": p}
             for u, p in zip(("jdoe", "asmith"), DUMMIES)]
    play = [{"name": "ldap role user tasks", "hosts": "localhost", "connection": "local",
             "gather_facts": False,
             "vars": {"ldap": {"users": users, "root_dn": "cn=admin,dc=example,dc=com",
                               "base_dn": "dc=example,dc=com", "domain": "example.com"}},
             "tasks": user_tasks}]
    path = tmp_path / "play.yml"
    path.write_text(yaml.safe_dump(play, sort_keys=False))
    return path, len(user_tasks)


def _stubs(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "slappasswd").write_text("#!/bin/sh\necho '{SSHA}stubhash'\n")
    (bin_ / "ldapadd").write_text("#!/bin/sh\ncat >/dev/null 2>&1; echo 'adding new entry \"uid=stub\"'\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    return bin_


@pytest.mark.parametrize("flags", [[], ["-vvv"], ["-vvv", "--diff"]], ids=["default", "vvv", "vvv-diff"])
def test_play_output_holds_no_ldap_user_password(tmp_path, flags):
    play, n = _play(tmp_path)
    env = {**os.environ, "PATH": f"{_stubs(tmp_path)}:{os.environ['PATH']}",
           "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-tmp"), "ANSIBLE_NOCOLOR": "1"}
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", str(play), *flags],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert out.count("TASK [") >= n, out[-3000:]
    leaked = [d for d in DUMMIES if d in out]
    assert not leaked, f"{len(leaked)} dummy LDAP user password(s) printed by ansible-playbook {' '.join(flags)}"
