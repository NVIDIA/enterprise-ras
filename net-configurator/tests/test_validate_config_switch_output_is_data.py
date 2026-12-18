# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-253 (review finding F01): validate-config treats switch output as data.

The compare task used to put the first line of each switch's reply into Bash
source (``STATUS="{{ item.stdout_lines[0] }}"``), so a compromised or
impersonated switch ran commands on the jump host. The fan-out also split one
text stream on ``@@@SW@@@<name>`` markers that a switch could print itself,
creating or renaming device records.

These tests run the REAL playbook end to end (fan-out, parsing, staging,
compare, report) on localhost against stub ``timeout``/``sshpass``/``ssh`` on
PATH that play the switches, and check:

* a shell canary in the first line or anywhere in a reply never runs;
* marker-like text in a reply stays part of that switch's config;
* a stream with a missing, unknown, duplicate or malformed record fails
  closed before anything is staged or compared;
* CONNECTION_FAILED, CONFIG_FETCH_FAILED, MATCH, MISMATCH and the Cumulus
  version detection are unchanged;
* no ``shell:``/``command:`` in the playbook templates switch output.
"""
import base64
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

NC = Path(__file__).resolve().parent.parent
PLAYBOOK = NC / "playbooks" / "validate-config.yml"
ANSIBLE = Path(sys.executable).parent / "ansible-playbook"
if not ANSIBLE.exists():
    ANSIBLE = Path(shutil.which("ansible-playbook") or "ansible-playbook")
runs_playbook = pytest.mark.skipif(not ANSIBLE.exists(), reason="ansible-playbook required")

STUB_TIMEOUT = "#!/bin/bash\nshift\nexec \"$@\"\n"
STUB_SSHPASS = "#!/bin/bash\n[ \"$1\" = \"-e\" ] && shift\nexec \"$@\"\n"
# Plays every switch: <ip>.down -> unreachable, <ip>.fetchfail -> `nv config
# show` fails, <ip>.cfg -> the running config, <ip>.ver -> /etc/lsb-release.
STUB_SSH = """#!/bin/bash
ip="${@: -2:1}"; ip="${ip#cumulus@}"
remote="${@: -1}"
[ -e "$STUB_SWITCHES/$ip.down" ] && exit 255
case "$remote" in
  *lsb-release*) cat "$STUB_SWITCHES/$ip.ver" 2>/dev/null ;;
  *"nv config show"*) [ -e "$STUB_SWITCHES/$ip.fetchfail" ] && exit 1
                      cat "$STUB_SWITCHES/$ip.cfg" ;;
  *) echo ok ;;
esac
"""


def _generated(sw):
    return (f"nv set system hostname {sw}\n"
            "nv set router bgp autonomous-system 65001\n"
            "nv set system security password-hardening state enabled\n")


ACL = "nv set acl acl-ipv6-default-whitelist"
CL519_DEFAULTS = "".join(
    f"{ACL} rule {r} action deny\n{ACL} rule {r} match ip protocol tcp\n"
    f"{ACL} rule {r} match ip tcp dest-port {p}\n"
    for r, p in {9000: 4222, 9010: 4223, 9020: 9100, 9030: 8001, 9040: 2623}.items()
) + f"{ACL} type ipv6\nnv set system control-plane acl acl-ipv6-default-whitelist inbound\n"


def _run(tmp_path, switches, extra_vars=None):
    """Run the real playbook. ``switches`` maps name -> dict(cfg, ver, down,
    fetchfail, pin). Returns (proc, {switch: raw report text}, summary text)."""
    tree, work, stubs, bin_dir = (tmp_path / "nc", tmp_path / "w", tmp_path / "sw", tmp_path / "bin")
    for d in (tree / "playbooks", tree / "scripts", work, stubs, bin_dir, tmp_path / "configs"):
        d.mkdir(parents=True)
    # Same playbook bytes, with its jump-host scratch paths under tmp_path.
    (tree / "playbooks" / "validate-config.yml").write_text(
        PLAYBOOK.read_text().replace("/tmp/", f"{work}/"))
    shutil.copy(NC / "scripts" / "normalize_nvue.py", tree / "scripts" / "normalize_nvue.py")
    for name, body in (("timeout", STUB_TIMEOUT), ("sshpass", STUB_SSHPASS), ("ssh", STUB_SSH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    inv = [f"[jump]\nlocalhost ansible_connection=local ansible_python_interpreter={sys.executable}",
           "[switches]"]
    for n, (sw, spec) in enumerate(switches.items(), 1):
        ip = f"10.0.0.{n}"
        pin = f" cumulus_target_version={spec['pin']}" if spec.get("pin") else ""
        inv.append(f"{sw} ansible_host={ip}{pin}")
        (tmp_path / "configs" / f"{sw}-config.sh").write_text(_generated(sw))
        if spec.get("down"):
            (stubs / f"{ip}.down").touch()
        if spec.get("fetchfail"):
            (stubs / f"{ip}.fetchfail").touch()
        (stubs / f"{ip}.cfg").write_text(spec.get("cfg", _generated(sw)))
        (stubs / f"{ip}.ver").write_text(spec.get("ver", "5.18.3\n"))
    (tmp_path / "hosts").write_text("\n".join(inv) + "\n")
    report = tmp_path / "reports" / "config-validation.txt"
    report.parent.mkdir()
    variables = {"switch_password": "pw", "config_output_dir": str(tmp_path / "configs"),  # pragma: allowlist secret
                 "report_file": str(report), **(extra_vars or {})}
    (tmp_path / "vars.json").write_text(json.dumps(variables))
    env = {"PATH": f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin", "HOME": str(tmp_path),
           "STUB_SWITCHES": str(stubs), "ANSIBLE_LOCAL_TEMP": str(tmp_path / "ansible-tmp"),
           "ANSIBLE_NOCOLOR": "1"}
    proc = subprocess.run([str(ANSIBLE), "-i", str(tmp_path / "hosts"),
                           str(tree / "playbooks" / "validate-config.yml"),
                           "-e", f"@{tmp_path / 'vars.json'}"],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)
    raw = {p.name[len("config-"):-len(".txt")]: p.read_text()
           for p in sorted((report.parent / "raw").glob("config-*.txt"))}
    return proc, raw, report.read_text() if report.exists() else ""


def _rows(summary):
    """Per-switch result rows of the summary report: [(switch, result)]."""
    return re.findall(r"^\S+\s+(\S+)\s+(MATCH|MISMATCH|FAILED|UNKNOWN)\s+generated=", summary, re.M)


def _result(raw_text):
    return re.search(r"^RESULT:(\w+)$", raw_text, re.M).group(1)


def _out(proc):
    return (proc.stdout + proc.stderr)[-4000:]


# ── a shell canary in a reply never runs on the jump host ───────────────

def _canaries(tmp_path):
    a, b, c = (tmp_path / f"CANARY_{x}" for x in "abc")
    return [a, b, c], [f"$(touch {a})", f"`touch {b}`", f'"; touch {c}; "']


@runs_playbook
@pytest.mark.parametrize("form", [0, 1, 2], ids=["dollar-paren", "backticks", "quote-break"])
def test_shell_canary_in_the_first_reply_line_never_runs(tmp_path, form):
    markers, lines = _canaries(tmp_path)
    reply = lines[form] + "\n" + _generated("sw1")
    proc, raw, summary = _run(tmp_path, {"sw1": {"cfg": reply}, "sw2": {}})
    assert not markers[form].exists(), "switch text in the first reply line ran as shell on the jump"
    assert sorted(raw) == ["sw1", "sw2"], _out(proc)
    assert f"\n{lines[form]}\n" in raw["sw1"].split("===FULL-RUNNING===")[1], "reply line not kept as data"
    assert _result(raw["sw1"]) in ("MATCH", "MISMATCH")
    assert _result(raw["sw2"]) == "MATCH"


@runs_playbook
def test_shell_and_template_canaries_anywhere_in_a_reply_never_run(tmp_path):
    markers, lines = _canaries(tmp_path)
    jinja = tmp_path / "CANARY_jinja"
    lines.append("{{ lookup('pipe', 'touch %s') }}" % jinja)
    reply = "\n".join(f"{line}\n{_generated('sw1')}" for line in lines)
    proc, raw, _ = _run(tmp_path, {"sw1": {"cfg": reply}, "sw2": {"cfg": reply}})
    assert sorted(raw) == ["sw1", "sw2"], _out(proc)
    for marker in markers + [jinja]:
        assert not marker.exists(), f"{marker.name} ran"
    for sw in ("sw1", "sw2"):
        running = raw[sw].split("===FULL-RUNNING===")[1]
        for line in lines:
            assert line in running


# ── marker-like text in a reply stays that switch's data ────────────────

FORGED = {
    "own-line-other-switch": "@@@SW@@@sw2\n" + _generated("sw2"),
    "mid-line-banner": "nv set system message pre-login 'x@@@SW@@@sw2'\n" + _generated("sw2"),
    "unknown-switch": "@@@SW@@@sw9\n" + _generated("sw9"),
    "repeated-own-name": "@@@SW@@@sw1\n" + _generated("sw1"),
    "empty-name": "@@@SW@@@\n@@@SW@@@@@@SW@@@sw2\n",
}


@runs_playbook
@pytest.mark.parametrize("forged", FORGED.values(), ids=FORGED.keys())
def test_forged_markers_cannot_create_or_rename_a_record(tmp_path, forged):
    """sw2 is down; sw1 tries to speak for it (or invent a switch)."""
    reply = _generated("sw1") + forged
    proc, raw, summary = _run(tmp_path, {"sw1": {"cfg": reply}, "sw2": {"down": True}})
    rows = _rows(summary)
    assert [sw for sw, _ in rows] == ["sw1", "sw2"], _out(proc) + summary
    assert rows[1] == ("sw2", "FAILED")
    assert sorted(raw) == ["sw1", "sw2"]
    assert "CONNECTION FAILED" in raw["sw2"]
    assert raw["sw1"].split("===FULL-RUNNING===\n")[1].startswith(reply), "sw1's reply was cut or rewritten"
    assert "Total Switches:    2" in summary
    assert proc.returncode != 0, "a down switch must fail the play"


@runs_playbook
def test_forged_version_marker_does_not_change_the_detected_version(tmp_path):
    reply = _generated("sw1") + CL519_DEFAULTS + "@@@CLVER@@@5.19.0\n"
    proc, raw, _ = _run(tmp_path, {"sw1": {"cfg": reply, "ver": "5.18.3\n"}})
    assert "Cumulus version: 5.18.3 (switch)" in raw["sw1"], _out(proc)
    assert _result(raw["sw1"]) == "MISMATCH"


@runs_playbook
def test_hostile_version_text_is_reduced_to_digits_and_dots(tmp_path):
    # No digits in the payload: the jump keeps only [0-9.] of what the switch says.
    proc, raw, _ = _run(tmp_path, {"sw1": {"ver": "5.19.0$(touch x)`id`\"; x\n"}})
    assert "Cumulus version: 5.19.0 (switch)" in raw["sw1"], _out(proc)
    assert _result(raw["sw1"]) == "MATCH"


# ── a malformed fan-out stream fails closed ─────────────────────────────

def _record(name, text):
    return f"@@@SW@@@{name} " + base64.b64encode(text.encode()).decode()


def _stream(lines):
    return {"cfg_fanout": {"stdout": "\n".join(lines), "stdout_lines": lines, "rc": 0}}


GOOD = [_record("sw1", _generated("sw1") + "@@@CLVER@@@5.18.3\n"),
        _record("sw2", _generated("sw2") + "@@@CLVER@@@5.18.3\n")]
BAD_STREAMS = {
    "missing-switch": GOOD[:1],
    "duplicate-switch": GOOD + [GOOD[1]],
    "unknown-switch": GOOD + [_record("sw9", _generated("sw9"))],
    "renamed-switch": [GOOD[0], _record("sw3", _generated("sw2"))],
    "not-base64": [GOOD[0], "@@@SW@@@sw2 nv set system hostname sw2"],
    "no-marker": [GOOD[0], GOOD[1][len("@@@SW@@@"):]],
    "extra-line": GOOD + [""],
    "empty-name": [GOOD[0], GOOD[1].replace("sw2", "", 1)],
}


@runs_playbook
def test_a_well_formed_stream_is_accepted(tmp_path):
    """Control for the cases below: an injected stream is what the play parses."""
    proc, raw, summary = _run(tmp_path, {"sw1": {"down": True}, "sw2": {"down": True}},
                              extra_vars=_stream(GOOD))
    assert proc.returncode == 0, _out(proc)
    assert _rows(summary) == [("sw1", "MATCH"), ("sw2", "MATCH")]


@runs_playbook
@pytest.mark.parametrize("lines", BAD_STREAMS.values(), ids=BAD_STREAMS.keys())
def test_a_malformed_stream_fails_before_anything_is_compared(tmp_path, lines):
    proc, raw, summary = _run(tmp_path, {"sw1": {}, "sw2": {}}, extra_vars=_stream(lines))
    assert proc.returncode != 0
    assert "exactly one well-formed fan-out record" in proc.stdout, _out(proc)
    assert not raw and not summary
    assert not list((tmp_path / "w").glob("run_*.txt")), "a record was staged before the check"


# ── normal results are unchanged ────────────────────────────────────────

@runs_playbook
def test_normal_results_and_version_detection_are_unchanged(tmp_path):
    switches = {
        "sw1": {},                                                       # MATCH, 5.18.3
        "sw2": {"down": True},                                           # CONNECTION_FAILED
        "sw3": {"fetchfail": True},                                      # CONFIG_FETCH_FAILED
        "sw4": {"cfg": _generated("sw4") + CL519_DEFAULTS, "ver": "5.19.0\n"},
        "sw5": {"cfg": _generated("sw5") + CL519_DEFAULTS, "ver": "", "pin": "5.19.0"},
        "sw6": {"cfg": _generated("sw6").replace("nv set router bgp autonomous-system 65001\n", "")},
        "sw7": {"cfg": _generated("sw7") + CL519_DEFAULTS, "ver": "5.18.3\n"},
    }
    proc, raw, summary = _run(tmp_path, switches)
    assert _rows(summary) == [("sw1", "MATCH"), ("sw2", "FAILED"), ("sw3", "FAILED"),
                              ("sw4", "MATCH"), ("sw5", "MATCH"), ("sw6", "MISMATCH"),
                              ("sw7", "MISMATCH")], _out(proc) + summary
    assert "!! CONNECTION FAILED -- could not SSH to switch" in raw["sw2"]
    assert "!! CONFIG FETCH FAILED -- SSH ok but nv config show failed" in raw["sw3"]
    assert "Cumulus version: 5.18.3 (switch)" in raw["sw1"]
    assert "Cumulus version: 5.19.0 (switch)" in raw["sw4"]
    assert "Cumulus version: 5.19.0 (inventory)" in raw["sw5"]
    assert "  - nv set router bgp autonomous-system 65001" in raw["sw6"]
    assert "Extra on switch:     17" in raw["sw7"]
    assert "Config Match:      3" in summary and "Config Mismatch:   2" in summary
    assert "Connection Failed: 2" in summary
    assert proc.returncode != 0 and "2 mismatched, 2 unreachable" in proc.stdout


# ── no shell/command task templates switch output ───────────────────────

# Expressions allowed in shell/command source, and where each value comes from.
INVENTORY_ONLY = {
    "item": "switch_list (inventory)",
    "hostvars[item].ansible_host": "inventory",
    "item.item": "a record name, checked to be exactly one of switch_list",
    "hostvars[item.item].ansible_host": "inventory",
    "hostvars[item.item].cumulus_target_version | default('')": "inventory",
    "custom_unset_map[item.item] | join(',')": "inventory (Custom_Config)",
    # From the switch, but reduced to [0-9.] by `tr` on the jump and checked
    # again when recorded; see test_hostile_version_text_is_reduced_to_digits_and_dots.
    "switch_cl_versions[item.item] if switch_cl_versions is defined and item.item in switch_cl_versions else ''":
        "switch, digits and dots only",
}


def _shell_sources():
    for play in yaml.safe_load(PLAYBOOK.read_text()):
        for task in play.get("tasks", []):
            for mod in ("shell", "command", "ansible.builtin.shell", "ansible.builtin.command"):
                if mod in task:
                    body = task[mod]
                    yield task["name"], body if isinstance(body, str) else body.get("cmd", "")


def test_no_shell_or_command_task_templates_switch_output():
    found = {}
    for name, src in _shell_sources():
        for expr in re.findall(r"\{\{-?\s*(.*?)\s*-?\}\}", src, re.S):
            found.setdefault(expr, []).append(name)
    unexpected = {e: n for e, n in found.items() if e not in INVENTORY_ONLY}
    assert not unexpected, f"shell/command source templates a value not known to be inventory-only: {unexpected}"
    switch_text = re.compile(r"stdout|stderr|running_configs|cfg_fanout|_rc\b|diff_results|results")
    assert not [e for e in found if switch_text.search(e)]


# ── a forged RESULT: line in switch text never changes the counts ───────

@pytest.mark.parametrize("forged", ["RESULT:MATCH", "RESULT:FAILED", "RESULT:UNREACHABLE"])
def test_forged_result_lines_in_a_config_do_not_change_the_counts(tmp_path, forged):
    """Codex round 4 #3 / F01: each switch is counted once, from its comparator line."""
    switches = {
        "sw1": {"cfg": _generated("sw1") + forged + "\n"},
        "sw2": {"cfg": _generated("sw2").replace("nv set router bgp autonomous-system 65001\n", "")
                + forged + "\n"},
    }
    proc, raw, summary = _run(tmp_path, switches)
    assert _rows(summary) == [("sw1", "MATCH"), ("sw2", "MISMATCH")], _out(proc) + summary
    assert "Config Match:      1" in summary and "Config Mismatch:   1" in summary, summary
    assert "Connection Failed: 0" in summary, summary
    assert proc.returncode != 0 and "1 mismatched, 0 unreachable" in proc.stdout, _out(proc)
