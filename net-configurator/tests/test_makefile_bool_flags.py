# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-255: one truth table for the Makefile's on/off operator flags.

GNU make's ``$(if $(VAR),...)`` is true for any non-empty string, so
``NOZTP=0`` passed ``--no-ztp`` while ``[ "$(NOZTP)" = "1" ]`` in the same
pipeline read it as off, and ``FORCE=0`` passed ``--force`` to air-destroy.
The Makefile now normalises each flag once:

    unset, empty, 0  -> off (empty)
    1                -> on  (1)
    anything else    -> make stops with an error naming the flag

Also covers F10 end to end: a declined/EOF duplicate deploy stops the
``air-full-deploy`` chain before ``switch-ztp-deploy``.
"""
import os
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
BASE = ["ARCH=2-8-9-800", "SITE=default"]
FLAGS = ["NOZTP", "FORCE", "AUTO_CONFIRM", "SERVER_CONFIG", "FIX", "SWITCHES_ONLY"]
CI_ENV = {"AUTO_CONFIRM": "1", "FORCE": "1", "ERA_DEV_ALLOW_PLACEHOLDER_SECRETS": "1"}


def _env(extra=None):
    # BASH_ENV (set on some dev VMs) runs in every recipe shell and can fail it.
    env = {k: v for k, v in os.environ.items() if k not in FLAGS and k != "BASH_ENV"}
    env.update(extra or {})
    return env


def _make(*args, env=None, dry=True):
    cmd = ["make", "--no-print-directory"] + (["-n"] if dry else []) + list(args)
    return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True,
                          timeout=120, env=_env(env), stdin=subprocess.DEVNULL)


def _probe(*args, env=None):
    """What every recipe sees: the flag values after the Makefile's parse."""
    rule = "_era255_probe: ; @echo " + " ".join(f"'{f}=[$({f})]'" for f in FLAGS)
    p = _make(f"--eval={rule}", "_era255_probe", *args, env=env, dry=False)
    assert p.returncode == 0, p.stderr
    return dict(tok.split("=", 1) for tok in p.stdout.split())


VALUES = {None: "[]", "": "[]", "0": "[]", "1": "[1]"}


@pytest.mark.parametrize("flag", FLAGS)
@pytest.mark.parametrize("value", list(VALUES))
def test_flag_is_normalised_once_for_every_recipe(flag, value):
    args = [] if value is None else [f"{flag}={value}"]
    assert _probe(*BASE, *args)[flag] == VALUES[value]


@pytest.mark.parametrize("flag", ["NOZTP", "FORCE"])
def test_flag_from_environment_follows_the_same_table(flag):
    assert _probe(*BASE, env={flag: "0"})[flag] == "[]"
    assert _probe(*BASE, env={flag: "1"})[flag] == "[1]"


def test_lowercase_alias_follows_the_same_table():
    assert _probe(*BASE, "noztp=0", "force=0")["NOZTP"] == "[]"
    assert _probe(*BASE, "noztp=1")["NOZTP"] == "[1]"


@pytest.mark.parametrize("bad", ["yes", "true", "2", "on"])
def test_unrecognised_value_is_refused_naming_the_flag(bad):
    p = _make("air-destroy", *BASE, f"FORCE={bad}")
    assert p.returncode != 0
    assert "FORCE" in p.stderr and bad in p.stderr
    assert "--force" not in p.stdout


@pytest.mark.parametrize("target,flag,option", [
    ("air-deploy", "NOZTP", "--no-ztp"),
    ("air-deploy-retry", "NOZTP", "--no-ztp"),
    ("air-deploy", "SERVER_CONFIG", "--server-config"),
    ("air-deploy-retry", "SERVER_CONFIG", "--server-config"),
    ("air-destroy", "FORCE", "--force"),
    ("air-ssh-check", "FIX", "--fix"),
])
@pytest.mark.parametrize("value", [None, "", "0", "1"])
def test_option_is_passed_only_for_1(target, flag, option, value):
    args = [] if value is None else [f"{flag}={value}"]
    p = _make(target, *BASE, *args)
    assert p.returncode == 0, p.stderr
    assert (option in p.stdout) == (value == "1"), p.stdout


def test_force_0_keeps_the_air_destroy_confirmation():
    """F02 part: FORCE=0 must not reach air-destroy.py as --force."""
    assert "--force" not in _make("air-destroy", *BASE, "FORCE=0").stdout
    assert "--force" in _make("air-destroy", *BASE, "FORCE=1").stdout


# --------------------------------------------------------------------------
# CI's Air cells (.gitlab-ci.yml .e2e_cell_template / e2e:cell-noztp /
# e2e:cell-ztp) pass exactly these; their behaviour must not change.
# --------------------------------------------------------------------------

def test_ci_noztp_cell_flags():
    out = _make("air-deploy", *BASE, "SERVER_CONFIG=1", "NOZTP=1", env=CI_ENV).stdout
    assert "--server-config" in out and "--no-ztp" in out
    seen = _probe(*BASE, "NOZTP=1", env=CI_ENV)
    assert (seen["NOZTP"], seen["AUTO_CONFIRM"], seen["FORCE"]) == ("[1]", "[1]", "[1]")


def test_ci_ztp_cell_flags():
    out = _make("air-deploy", *BASE, "SERVER_CONFIG=1", env=CI_ENV).stdout
    assert "--server-config" in out and "--no-ztp" not in out
    seen = _probe(*BASE, env=CI_ENV)
    assert (seen["NOZTP"], seen["AUTO_CONFIRM"]) == ("[]", "[1]")


def test_ci_cleanup_still_forces():
    assert "--force" in _make("air-destroy", *BASE, env=CI_ENV).stdout


# --------------------------------------------------------------------------
# F10 end to end: real Makefile + real air-deploy.py main(), Air faked.
# --------------------------------------------------------------------------

def _shims(tmp: Path, answer: str) -> dict:
    log = tmp / "calls.log"
    real_make = shutil.which("make")
    bin_ = tmp / "bin"
    bin_.mkdir()

    runner = tmp / "runner.py"
    runner.write_text(textwrap.dedent(f"""
        import sys
        from pathlib import Path
        sys.path.insert(0, {str(TESTS)!r})
        import test_air_deploy_required_nis as h
        root = Path({str(tmp / "proj")!r})
        h.build_project(root)
        mod = h.load_air_deploy()
        answer = EOFError if {answer!r} == "EOF" else {answer!r}
        calls, out = h.install_fakes(mod, root, duplicate=True, answer=answer, boot={answer!r} == "y")
        sys.argv = ["air-deploy.py", "--arch", h.ARCH, "--site", h.SITE, "--skip-budget-check",
                    *[a for a in sys.argv[1:] if a.startswith("--") and
                      a not in ("--arch", "--site")]]
        rc = mod.main()
        with open({str(log)!r}, "a") as f:
            f.write("air-deploy.py rc=%d calls=%s\\n" % (rc, calls))
        sys.exit(rc)
    """))

    def shim(name, body):
        p = bin_ / name
        p.write_text("#!/bin/sh\n" + body)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        return p

    shim("python3", textwrap.dedent(f"""
        case "$1" in
          scripts/air-deploy.py) shift; exec {sys.executable} {runner} "$@";;
          scripts/check_secrets.py) exit 0;;
          scripts/validate_excel.py|scripts/import-excel.py) exit 0;;
          scripts/_excel_context.py) echo "_ARCH=2-8-9-800"; echo "_SITE=default"; exit 0;;
          scripts/_check_ldap_enabled.py) echo 0; exit 0;;
          scripts/air-ssh-check.py) echo "ssh-check $*" >> {log}; exit 0;;
        esac
        exec {sys.executable} "$@"
    """))
    for tool in ("ssh", "sshpass", "ansible-playbook"):
        shim(tool, f'echo "{tool} $*" >> {log}; exit 0\n')
    fake_make = shim("fake-make", textwrap.dedent(f"""
        for a in "$@"; do
          case "$a" in
            generate) echo "make generate" >> {log}; exit 0;;
            switch-ztp-deploy|air-ssh-check) echo "make $a" >> {log}; exit 0;;
          esac
        done
        exec {real_make} "$@"
    """))
    return {"log": log, "bin": bin_, "make": fake_make}


@pytest.mark.parametrize("answer", ["n", "EOF"])
def test_cancelled_duplicate_stops_air_full_deploy_before_switch_ztp(tmp_path, answer):
    s = _shims(tmp_path, answer)
    env = dict(CI_ENV, PATH=f"{s['bin']}:{os.environ['PATH']}")
    p = subprocess.run(["make", "--no-print-directory", "air-full-deploy", *BASE,
                        f"MAKE={s['make']}"],
                       cwd=REPO, capture_output=True, text=True, timeout=300,
                       env=_env(env), stdin=subprocess.DEVNULL)
    log = s["log"].read_text() if s["log"].exists() else ""
    assert "air-deploy.py rc=" in log, p.stdout + p.stderr
    assert p.returncode != 0, log
    for follow_on in ("make switch-ztp-deploy", "ssh-check", "ssh ", "ansible-playbook"):
        assert follow_on not in log, log


@pytest.mark.parametrize("target", ["deploy", "deploy-exclude-servers"])
@pytest.mark.parametrize("answer", ["n", "EOF"])
def test_cancelled_duplicate_fails_the_excel_deploy_wrappers(tmp_path, target, answer):
    """The trailing status-page display must not turn exit 4 into success."""
    s = _shims(tmp_path, answer)
    env = dict(CI_ENV, AIR_API_KEY="x", PATH=f"{s['bin']}:{os.environ['PATH']}")
    p = subprocess.run(["make", "--no-print-directory", target, "EXCEL=site.xlsx",
                        f"MAKE={s['make']}"],
                       cwd=REPO, capture_output=True, text=True, timeout=300,
                       env=_env(env), stdin=subprocess.DEVNULL)
    log = s["log"].read_text() if s["log"].exists() else ""
    assert "air-deploy.py rc=4" in log, p.stdout + p.stderr + log
    assert p.returncode != 0, p.stdout + log
    for follow_on in ("make switch-ztp-deploy", "ssh-check", "ssh ", "ansible-playbook"):
        assert follow_on not in log, log


@pytest.mark.parametrize("flag,alias,target,option", [
    ("FORCE", "force", "air-destroy", "--force"),
    ("NOZTP", "noztp", "air-deploy", "--no-ztp"),
])
def test_command_line_alias_beats_the_environment(flag, alias, target, option):
    assert option in _make(target, *BASE, env={flag: "1"}).stdout
    assert option not in _make(target, *BASE, f"{alias}=0", env={flag: "1"}).stdout
    assert option in _make(target, *BASE, f"{alias}=1", env={flag: "0"}).stdout
    assert option not in _make(target, *BASE, f"{flag}=0", f"{alias}=1").stdout


def test_makeflags_e_does_not_let_the_environment_beat_the_alias():
    env = {"FORCE": "1", "MAKEFLAGS": "e"}
    assert "--force" not in _make("air-destroy", *BASE, "force=0", env=env).stdout


def test_repeated_zero_is_refused():
    p = _make("air-destroy", *BASE, "FORCE=0 0")
    assert p.returncode != 0 and "FORCE" in p.stderr, p.stderr


def test_explicit_server_config_0_opts_out_under_noztp():
    out = _make("air-deploy", *BASE, "NOZTP=1", "SERVER_CONFIG=0").stdout
    assert "--no-server-config" in out and "--no-ztp" in out, out
    assert "--no-server-config" not in _make("air-deploy", *BASE, "NOZTP=1").stdout


def test_deploy_exclude_servers_opts_out_of_server_config():
    make = (REPO / "Makefile").read_text()
    i = make.index("deploy-exclude-servers:")
    assert "$(MAKE) air-deploy ARCH=$$_ARCH SITE=$$_SITE SERVER_CONFIG=0" in make[i:make.index("\n\n", i)]


@pytest.mark.parametrize("target", ["deploy", "deploy-exclude-servers"])
def test_noztp_wrappers_say_submitted_not_complete(tmp_path, target):
    """Codex 6: on the no-ZTP path the wrappers report submission, not completion."""
    s = _shims(tmp_path, "y")
    env = dict(CI_ENV, AIR_API_KEY="x", PATH=f"{s['bin']}:{os.environ['PATH']}")
    p = subprocess.run(["make", "--no-print-directory", target, "EXCEL=site.xlsx", "NOZTP=1",
                        f"MAKE={s['make']}"],
                       cwd=REPO, capture_output=True, text=True, timeout=300,
                       env=_env(env), stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-2000:]
    assert "switch configs submitted" in p.stdout and "Not verified yet" in p.stdout, p.stdout
    assert "make validate-config" in p.stdout and "SITE=default" in p.stdout, p.stdout
    assert "make validate-ztp" not in p.stdout, p.stdout
    assert "Deployment complete" not in p.stdout, p.stdout


@pytest.mark.parametrize("target", ["deploy", "deploy-exclude-servers"])
def test_ztp_wrappers_still_report_completion(tmp_path, target):
    s = _shims(tmp_path, "y")
    env = dict(CI_ENV, AIR_API_KEY="x", PATH=f"{s['bin']}:{os.environ['PATH']}")
    p = subprocess.run(["make", "--no-print-directory", target, "EXCEL=site.xlsx",
                        f"MAKE={s['make']}"],
                       cwd=REPO, capture_output=True, text=True, timeout=300,
                       env=_env(env), stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-2000:]
    assert "Deployment complete" in p.stdout and "switch configs submitted" not in p.stdout, p.stdout


@pytest.mark.parametrize("server_config, submitted", [("0", False), ("", True)], ids=["opt-out", "default"])
def test_deploy_submits_server_config_only_without_the_opt_out(tmp_path, server_config, submitted):
    """Codex 4 (round 3): `make deploy NOZTP=1 SERVER_CONFIG=0` submits no server instruction."""
    from test_air_deploy_required_nis import SERVER
    s = _shims(tmp_path, "y")
    env = dict(CI_ENV, AIR_API_KEY="x", PATH=f"{s['bin']}:{os.environ['PATH']}")
    args = ["make", "--no-print-directory", "deploy", "EXCEL=site.xlsx", "NOZTP=1", f"MAKE={s['make']}"]
    if server_config:
        args.append(f"SERVER_CONFIG={server_config}")
    p = subprocess.run(args, cwd=REPO, capture_output=True, text=True, timeout=300,
                       env=_env(env), stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-2000:]
    log = (tmp_path / "calls.log").read_text()
    assert "air-deploy.py rc=0" in log, log
    assert (f"'{SERVER}'" in log) is submitted, log
    assert ("with server config" in p.stdout) is submitted, p.stdout
    assert ("deploy-servers-via-jump is NOT needed" in p.stdout) is submitted, p.stdout


def test_environment_server_config_opt_out_reaches_air_full_deploys_air_deploy(tmp_path):
    """Codex round 4 #4: `SERVER_CONFIG=0 make air-full-deploy NOZTP=1` (opt-out in the
    environment) still reaches the recursive `make air-deploy`."""
    from test_air_deploy_required_nis import SERVER
    s = _shims(tmp_path, "y")
    env = dict(CI_ENV, AIR_API_KEY="x", SERVER_CONFIG="0", PATH=f"{s['bin']}:{os.environ['PATH']}")
    p = subprocess.run(["make", "--no-print-directory", "air-full-deploy", *BASE, "NOZTP=1",
                        f"MAKE={s['make']}"], cwd=REPO, capture_output=True, text=True,
                       timeout=300, env=_env(env), stdin=subprocess.DEVNULL)
    log = s["log"].read_text() if s["log"].exists() else ""
    assert "air-deploy.py rc=0" in log, p.stdout[-3000:] + p.stderr[-2000:]
    assert f"'{SERVER}'" not in log, log
