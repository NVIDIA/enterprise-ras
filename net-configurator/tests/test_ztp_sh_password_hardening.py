# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Password hardening is emitted explicitly and ZTP sets the password with it (ERA-201).

Every role template emits `nv set system security password-hardening state
enabled` directly before `nv set system ssh-server state enabled`, and so does
every shipped config. ZTP stages the cumulus password as the last `nv set` of
the switch config's pending revision and applies both once, instead of a
second apply after hardening is already on; it no longer edits PAM or the
password expiry. The ZTP checks render the real template and run
`load_configuration` in bash with `wget` and `nv` stubbed on PATH; they say
nothing about how a real Cumulus switch applies that revision.
"""
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

sys.path.insert(0, str(Path(__file__).parent))
from _shadow_stub import write_hasher, write_history, write_shadow  # noqa: E402

NC = Path(__file__).resolve().parent.parent
TEMPLATE = NC / "roles" / "ztp-server" / "templates" / "ztp.sh.j2"
HARDENING = "nv set system security password-hardening state enabled"
SSH = "nv set system ssh-server state enabled"
EXPIRY = "nv set system security password-hardening expiration 180"
WARNING = "nv set system security password-hardening expiration-warning 15"
HARDENING_BLOCK = [EXPIRY, WARNING, HARDENING, SSH]  # ADR-0078 D7 + D7b
ROLE_TEMPLATES = (
    "roles/core/templates/core_nvue_cli.j2",
    "roles/gl/templates/gl_nvue_cli.j2",
    "roles/oob-switch/templates/oob_nvue_cli.j2",
    "roles/spine/templates/spine_nvue_cli.j2",
)
PASSWORD = "Zt9!hardened-pw"  # pragma: allowlist secret
CONFIG_LINES = (
    "nv set system security password-hardening state enabled",
    "nv set system aaa user cumulus full-name cumulus,,,",
    "nv set system aaa user cumulus role system-admin",
)


def _rendered():
    env = Environment(loader=FileSystemLoader(str(TEMPLATE.parent)))
    env.filters["quote"] = lambda s: shlex.quote(str(s))
    return env.get_template(TEMPLATE.name).render(
        switch_password=PASSWORD, switch_user="cumulus",
        cumulus_target_release="", ztp_monitoring_config="")


OLD_PASSWORD = "Old!hardened-pw9"  # pragma: allowlist secret


def _run(tmp_path, fail_password=False, fail_apply=False, current=OLD_PASSWORD,
         history=(), drop_on_apply=False):
    """Run load_configuration against a stand-in /etc/shadow.

    `current` is the password the shadow entry verifies before ZTP runs. The
    `nv` stub models the measured VX 5.18.3 behaviour: staging a password that
    is the current one or in `history` is refused inside the `nv set`, and an
    apply writes a staged password to shadow (`drop_on_apply` instead locks the
    entry, i.e. the password stops verifying).
    """
    out = _rendered()
    funcs = []
    for name in ("log", "install_ldap_packages", "password_verifies",
                 "stage_password", "load_configuration"):
        m = re.search(rf"^function {name}\(\) ?\{{.*?^\}}$", out, re.M | re.S)
        assert m, f"function {name} not found in rendered ztp.sh"
        funcs.append(m.group(0))
    shadow = tmp_path / "shadow"
    funcs = ("\n".join(funcs).replace("/tmp/config-", f"{tmp_path}/config-")
             .replace("/etc/shadow", str(shadow)))
    write_shadow(shadow, current)
    used = tmp_path / "history"
    write_history(used, history)
    hasher = tmp_path / "hash.py"
    write_hasher(hasher)
    staged = tmp_path / "staged"
    work = tmp_path / "tmp"
    work.mkdir()
    calls = tmp_path / "nv-calls"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # The ZTP server serves the switch config and, separately, the password
    # file the script fetches and deletes (ERA-219).
    (bin_dir / "wget").write_text(
        "#!/bin/bash\ncase \"$3\" in\n"
        f"  */switch-password) printf '%s' {shlex.quote(PASSWORD)} > \"$2\" ;;\n"
        "  *) cat > \"$2\" <<'CFG'\n" + "\n".join(CONFIG_LINES) + "\nCFG\n;;\nesac\n")
    refuse = "  exit 1\n" if fail_password else ""
    apply_fail = "  exit 1\n" if fail_apply else ""
    if drop_on_apply:
        apply_write = f"  printf 'cumulus:!:20000:0:180:15:::\\n' > {shadow}\n"
    else:
        apply_write = (f"  [ -f {staged} ] && printf 'cumulus:%s:20000:0:180:15:::\\n'"
                       f" \"$(cat {staged})\" > {shadow}\n")
    (bin_dir / "nv").write_text(
        "#!/bin/bash\n"
        f"printf '%s\\n' \"$*\" >> {calls}\n"
        'if [ "$1" = set ] && [ "$6" = password ]; then\n'
        + refuse +
        f"  h=$(printf '%s' \"$7\" | python3 {hasher})\n"
        f"  if grep -qF \":$h:\" {shadow} {used}; then\n"
        "    echo 'Error: password must differ from the ten previous passwords' >&2\n"
        "    exit 1\n"
        "  fi\n"
        f"  printf '%s' \"$h\" > {staged}\n"
        "fi\n"
        'if [ "$1 $2" = "config apply" ]; then\n'
        + apply_fail + apply_write +
        "fi\n"
        "exit 0\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    script = tmp_path / "funcs.sh"
    script.write_text("set -x\n" + funcs + "\nhostname=leaf01\nPROVISION_URL=\nload_configuration\n")  # pragma: allowlist secret
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "TMPDIR": str(work)}
    p = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       cwd=str(tmp_path), timeout=30)
    return p, calls.read_text().splitlines() if calls.exists() else []


def test_password_is_the_last_nv_set_before_the_only_apply(tmp_path):
    p, calls = _run(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert calls == [line[len("nv "):] for line in CONFIG_LINES] + [
        f"set system aaa user cumulus password {PASSWORD}",
        "config apply -y",
        "config save",
    ]


def test_password_does_not_reach_the_ztp_journal(tmp_path):
    p, _ = _run(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert PASSWORD not in p.stdout + p.stderr


def test_a_refused_password_stops_ztp_before_anything_is_applied(tmp_path):
    p, calls = _run(tmp_path, fail_password=True)
    assert p.returncode == 1
    assert not any(c.startswith("config apply") for c in calls)


def test_a_failed_apply_stops_ztp_before_save(tmp_path):
    """The apply is piped to tee; ZTP must test nv's status, not tee's."""
    p, calls = _run(tmp_path, fail_apply=True)
    assert p.returncode == 1, p.stdout + p.stderr
    assert "config apply -y" in calls
    assert "config save" not in calls


def test_ztp_applies_once_and_no_longer_weakens_pam_or_expiry():
    out = _rendered()
    assert len(re.findall(r"^[^#\n]*\bnv config apply\b", out, re.M)) == 1
    for gone in ("set_password", "pam_pwhistory", "common-password", "chpasswd", "passwd -x"):
        assert gone not in out, gone


CONFIG_CALLS = [line[len("nv "):] for line in CONFIG_LINES]
PASSWORD_SET = f"set system aaa user cumulus password {PASSWORD}"


def test_same_password_rerun_skips_staging_and_succeeds(tmp_path):
    """ADR-0078 D7d. Re-provisioning from the same secrets.yml: the password
    already verifies, so it is not staged (history would refuse it inside
    `nv set`, before the apply, as measured on VX 5.18.3) and ZTP completes."""
    p, calls = _run(tmp_path, current=PASSWORD)
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    assert calls == CONFIG_CALLS + ["config apply -y", "config save"]
    assert "already correct" in out
    assert "and cumulus password staged" not in out
    assert PASSWORD not in out


def test_fresh_password_rotation_is_staged_applied_and_verified(tmp_path):
    p, calls = _run(tmp_path, current=OLD_PASSWORD)
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    assert calls == CONFIG_CALLS + [PASSWORD_SET, "config apply -y", "config save"]
    assert "CLI configuration and cumulus password staged" in out
    assert "password verifies after the apply" in out
    assert PASSWORD not in out


def test_wrong_password_is_still_refused_before_anything_is_applied(tmp_path):
    """A password that does not verify and that history refuses (an older one
    from secrets.yml) still stops ZTP inside staging, before the apply."""
    p, calls = _run(tmp_path, current=OLD_PASSWORD, history=[PASSWORD])
    assert p.returncode == 1, p.stdout + p.stderr
    assert PASSWORD_SET in calls
    assert not any(c.startswith("config apply") for c in calls)
    assert PASSWORD not in p.stdout + p.stderr


@pytest.mark.parametrize("current", [PASSWORD, OLD_PASSWORD], ids=["skipped", "rotated"])
def test_post_apply_detection_fires_when_the_password_stops_verifying(tmp_path, current):
    """Detection only: ZTP fails loudly; nothing here can restore access."""
    p, calls = _run(tmp_path, current=current, drop_on_apply=True)
    out = p.stdout + p.stderr
    assert p.returncode == 1, out
    assert "does not verify after the apply" in out
    assert "config apply -y" in calls
    assert PASSWORD not in out


def test_the_ztp_and_noztp_checks_run_the_same_verifier():
    import importlib.util
    spec = importlib.util.spec_from_file_location("air_deploy_parity", NC / "scripts" / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    body = _rendered().split("python3 -c '", 1)[1].split("' cumulus /etc/shadow", 1)[0]
    assert body.lstrip("\n") == mod.PASSWORD_VERIFY_PY


def _hardening_block_ok(lines):
    """Every password-hardening line is in exactly one EXPIRY/WARNING/HARDENING/SSH block."""
    hard = [i for i, line in enumerate(lines) if "password-hardening" in line]
    if lines.count(SSH) != 1 or len(hard) != 3:
        return False
    return lines[hard[0]:hard[0] + 4] == HARDENING_BLOCK


@pytest.mark.parametrize("template", ROLE_TEMPLATES)
def test_every_role_template_enables_hardening_with_explicit_expiry_before_ssh(template):
    assert _hardening_block_ok((NC / template).read_text().splitlines())


def test_every_shipped_config_enables_hardening_with_explicit_expiry_before_ssh():
    configs = sorted((NC / "output").glob("*/*/configs/*-config.sh"))
    assert configs
    bad = [str(cfg.relative_to(NC)) for cfg in configs
           if not _hardening_block_ok(cfg.read_text().splitlines())]
    assert not bad, bad
