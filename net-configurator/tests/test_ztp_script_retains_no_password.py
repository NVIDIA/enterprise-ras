# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""The ZTP script holds no switch password, so the copy Cumulus keeps does not either (ERA-219).

Cumulus ZTP keeps the downloaded script as /var/lib/cumulus/ztp/ztp_script-<ts>,
mode 0644 (ERA-219 Air run 3, all five switches). The script used to render
`switch_password` into two functions, so every account that could log in
could read the cumulus password. It now fetches the password from the ZTP
server into a root-only temporary file, passes it on stdin and removes it.
These checks render the real template and run load_configuration with `wget`
and `nv` stubbed; they say nothing about a real switch.
"""
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import test_ztp_sh_password_hardening as hard  # noqa: E402

NC = Path(__file__).resolve().parent.parent
TASKS = NC / "roles" / "ztp-server" / "tasks" / "main.yml"


def _forms(pw):
    return {pw, hard.shlex.quote(pw)}


def test_rendered_ztp_script_holds_no_switch_password():
    out = hard._rendered()
    assert not [f for f in _forms(hard.PASSWORD) if f in out]


def test_retained_script_and_switch_files_hold_no_password_after_ztp(tmp_path):
    retained = tmp_path / "var/lib/cumulus/ztp/ztp_script-202611182256"
    retained.parent.mkdir(parents=True)
    retained.write_text(hard._rendered())
    retained.chmod(0o644)
    p, calls = hard._run(tmp_path, current=hard.OLD_PASSWORD)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "config apply -y" in calls
    stubs = {tmp_path / "bin" / "wget", tmp_path / "bin" / "nv", tmp_path / "nv-calls"}
    left = [f for f in tmp_path.rglob("*") if f.is_file() and f not in stubs
            and hard.PASSWORD.encode() in f.read_bytes()]
    assert left == [], [str(f.relative_to(tmp_path)) for f in left]
    assert not list((tmp_path / "tmp").iterdir()), "temporary files left behind"
    assert hard.PASSWORD not in p.stdout + p.stderr


def test_the_password_file_is_published_without_logging_and_not_world_readable():
    tasks = yaml.safe_load(TASKS.read_text())
    pub = [t for t in tasks if (t.get("copy") or {}).get("dest", "").endswith("/configs/switch-password")]
    assert len(pub) == 1
    t = pub[0]
    assert t.get("no_log") is True
    assert t["copy"]["mode"] == "0640" and t["copy"]["owner"] == "www-data"
    assert re.fullmatch(r"\{\{\s*switch_password\b[^}]*\}\}", t["copy"]["content"])
