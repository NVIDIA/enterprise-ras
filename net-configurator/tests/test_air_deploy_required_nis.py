# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-255: a no-ZTP Air sim must not boot incomplete, and a cancelled
duplicate deploy must not report success.

Drives the real ``air-deploy.py`` ``main()`` against a throwaway project tree
with the Air API replaced by fakes, so each test sees exactly which calls the
script made and whether it reached ``start_simulation``.

F06: every intended switch must have acknowledged Node Instructions before
boot; a missing ``<host>-config.sh`` or a failed upload stops the run and names
the switch. A requested ``--server-config`` failure also stops the run.
F10: declining the duplicate-sim prompt, or EOF at it, returns a distinct
non-zero status and makes no further Air, SSH or ZTP calls.
"""
import importlib.util
import itertools
import io
import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from rich.console import Console

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

ARCH = "2-4-3-200"
SITE = "era255"
SWITCHES = ["csl-leaf-01", "csl-leaf-02", "csl-leaf-03"]
SERVER = "gpu-server-01"
TITLE = f"ERA-{SITE}-{ARCH}"


def load_air_deploy():
    spec = importlib.util.spec_from_file_location("air_deploy_era255", SCRIPTS / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


JUMP = "dhcp-oob"
OLD_ENDPOINT = {"ansible_host": "old.air.invalid", "ansible_port": 20001,
                "ansible_user": "ubuntu", "hostname": JUMP}


def build_project(root: Path, *, missing=(), empty=(), omit=(), no_hosts=False,
                  no_devices=False, old_endpoint=False, extra_server=None,
                  legacy_edge=False, no_jump=False, topo_only=None, topo_switch=None,
                  switch_os="cumulus-vx-5.19.0") -> None:
    """A minimal generated site: three switches, one server and the jump host."""
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    site = root / "output" / ARCH / SITE
    topo = site / "topology"
    topo.mkdir(parents=True)
    nodes = {n: {"os": switch_os} for n in SWITCHES}
    nodes.update({SERVER: {"os": "generic/ubuntu2204"}, JUMP: {"os": "generic/ubuntu2204"}})
    if extra_server:
        nodes[extra_server] = {"os": "generic/ubuntu2204"}
    if no_jump:
        nodes.pop(JUMP)
    if topo_only:  # booted by the topology, but not declared in the inventory
        nodes[topo_only] = {"os": "generic/ubuntu2204"}
    if topo_switch:  # a switch the topology boots, with no inventory entry or config
        nodes[topo_switch] = {"os": switch_os}
    (topo / f"{ARCH}-topology.json").write_text(json.dumps({"content": {"nodes": nodes}}))
    inv = site / "inventory"
    (inv / "group_vars" / "all").mkdir(parents=True)
    (inv / "host_vars").mkdir()
    if not no_hosts:
        (inv / "hosts").write_text("[csl]\n" + "\n".join(s for s in SWITCHES if s not in omit) + "\n")
    servers = [SERVER] + ([extra_server] if extra_server else [])
    (inv / "group_vars" / "all" / "main.yml").write_text(
        "common: {}\n" if no_devices else "devices:\n" + "".join(
            f"  {s}:\n    eth0_ip: 192.168.200.{50 + i}\n" for i, s in enumerate(servers)))
    if old_endpoint:
        (inv / "host_vars" / f"{JUMP}.yml").write_text(yaml.safe_dump(OLD_ENDPOINT))
    if legacy_edge:
        (inv / "host_vars" / "dhcp-edge.yml").write_text(
            yaml.safe_dump({**OLD_ENDPOINT, "hostname": "dhcp-edge", "ansible_port": 20002}))
    configs = site / "configs"
    configs.mkdir()
    for sw in SWITCHES:
        if sw not in missing:
            (configs / f"{sw}-config.sh").write_text("" if sw in empty else "nv set system hostname x\n")


class _Sim:
    def __init__(self, title):
        self.title, self.state, self.id, self.owner = title, "LOADED", "sim-old", ""


class _Stop(Exception):
    pass


def install_fakes(mod, root: Path, *, fail_upload=(), fail_server=(),
                  duplicate=False, answer="n", wrong_node=(), boot=False, fail_ssh=(),
                  bad_reply=(), error_reply=(), replay_id=(), image_names=None):
    """Replace every Air / SSH entry point ``main()`` can reach with a recorder.

    Returns the call log. ``answer`` is what the operator types at the
    duplicate prompt; ``EOFError`` simulates a closed stdin.
    """
    calls: list = []
    acked: list = []
    out = io.StringIO()

    def rec(name, result=None):
        def _f(*a, **k):
            calls.append(name)
            return result
        return _f

    class _NodeIds(dict):
        def get(self, name, default=None):
            return f"id-{name}"

    seq = itertools.count(1)

    def ack(node_name):
        """HTTP 201 body: Air names the node the instruction landed on."""
        node = "id-someone-else" if node_name in wrong_node else f"id-{node_name}"
        if node_name in replay_id:  # the same record returned for each instruction
            return {"id": f"ni-{node_name}", "node": node}
        if node_name in bad_reply:
            return {"node": node}
        if node_name in error_reply:
            return {"id": f"ni-{node_name}-{next(seq)}", "node": node, "error": "instruction rejected"}
        return {"id": f"ni-{node_name}-{next(seq)}", "node": node}

    def file_ni(client, base_url, token, sim_id, node_name, files, post_commands, **kw):
        calls.append(("file_ni", node_name))
        if node_name in fail_upload:
            raise mod.AirAPIError(f"HTTP 500 creating instruction on {node_name}")
        if node_name not in wrong_node and node_name not in bad_reply and node_name not in error_reply:
            acked.append(node_name)
        return ack(node_name)

    def shell_ni(client, base_url, token, sim_id, node_name, commands, **kw):
        calls.append(("shell_ni", node_name))
        if node_name in fail_upload or node_name in fail_server:
            raise mod.AirAPIError(f"HTTP 500 creating instruction on {node_name}")
        return ack(node_name)

    def start(*a, **k):
        calls.append("start_simulation")
        calls.append(("acked_at_start", tuple(sorted(set(acked)))))
        if not boot:
            raise mod.AirAPIError("test stops at start")

    class _Service:
        host, src_port, is_ready = "new.air.invalid", 22022, True

    def ssh_service(client, base_url, token, sim_id, node_name):
        calls.append("ssh_service")
        if node_name in fail_ssh:
            raise mod.AirAPIError(f"HTTP 503 creating SSH service on {node_name}")
        return _Service()

    def poll(*a, **k):
        calls.append("poll")
        return mod.SimState.LOADED

    def probe(*a, **k):
        calls.append("ssh_probe")
        return True

    def ask(prompt=""):
        calls.append("prompt")
        if answer is EOFError:
            raise EOFError
        return answer

    mod.__file__ = str(root / "scripts" / "air-deploy.py")
    mod.console = Console(file=out, width=400, color_system=None)
    mod.input = ask
    mod.load_air_config = lambda *a, **k: {"base_url": "https://air.invalid", "api_key": "k"}
    mod.get_key_fingerprint = lambda *a, **k: "SHA256:test"
    mod.authenticate = rec("authenticate", "tok")
    mod.check_topology_images = lambda *a, **k: ["img"]
    mod.list_image_names = lambda *a, **k: dict(image_names or {})
    mod.get_resource_budget = rec("budget")
    mod.list_simulations = lambda *a, **k: [_Sim(TITLE)] if duplicate else []
    mod.import_topology = rec("import_topology", {"id": "sim-new", "title": TITLE})
    mod.wait_for_inactive = lambda *a, **k: "INACTIVE"
    mod._resolve_infra_nodes = lambda topo: {
        "mode": "l2", "air_bridge": None, "jump_host": "dhcp-oob",
        "nat_host": "dhcp-oob", "dhcp_server": "dhcp-oob",
        "status_page_host": "dhcp-oob", "ssh_service_nodes": [JUMP]}
    mod._inject_customer_side_instructions = rec("customer_side")
    mod._inject_dhcp_oob_netplan_ni = rec("dhcp_oob_netplan")
    mod._inject_ubuntu_node_instructions = rec("ubuntu", 0)
    mod._inject_server_ip_instructions = rec("server_ip", 0)
    mod._archive_stale_local_reports = rec("archive_reports")
    mod.load_switch_password = lambda inv: "pw"
    mod.build_server_ni_commands = lambda node, dev, common: ["true"]
    mod.prefetch_node_ids = lambda *a, **k: _NodeIds()
    mod.create_file_instruction = file_ni
    mod.create_node_instruction = shell_ni
    mod.start_simulation = start
    mod.cleanup_failed_sim = rec("cleanup_failed_sim")
    mod.poll_until_loaded = poll
    mod.create_ssh_service_for_node = ssh_service
    mod.create_service_for_node = rec("http_service")
    mod.check_port_open = probe
    return calls, out


def run_main(monkeypatch, tmp_path, *flags, missing=(), project=None, **fakes):
    build_project(tmp_path, missing=missing, **(project or {}))
    mod = load_air_deploy()
    calls, out = install_fakes(mod, tmp_path, **fakes)
    monkeypatch.setattr("sys.argv", ["air-deploy.py", "--arch", ARCH, "--site", SITE,
                                     "--skip-budget-check", *flags])
    rc = mod.main()
    return mod, rc, calls, out.getvalue()


# --------------------------------------------------------------------------
# F06 — the no-ZTP switch plan must be complete before boot
# --------------------------------------------------------------------------

def test_complete_noztp_plan_boots_with_every_switch_acknowledged(monkeypatch, tmp_path):
    """Control: with every file present and every upload accepted, the run
    reaches start_simulation, and by then every intended switch is acked."""
    _, _, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp")
    assert "start_simulation" in calls
    assert ("acked_at_start", tuple(SWITCHES)) in calls
    per_switch = sum(1 for c in calls if c == ("file_ni", SWITCHES[0]) or c == ("shell_ni", SWITCHES[0]))
    assert f"{per_switch * len(SWITCHES)} Node Instructions acknowledged for 3 switches" in out


def test_missing_file_and_failed_upload_prevent_boot_and_name_both_switches(
        monkeypatch, tmp_path):
    """The review's acceptance case: three switches, one missing config file,
    one failed upload. The sim must not start and the error names both."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp",
                                 missing=("csl-leaf-01",), fail_upload=("csl-leaf-02",))
    assert rc != 0
    assert "start_simulation" not in calls
    err = out[out.index("No-ZTP"):]
    assert "csl-leaf-01" in err and "csl-leaf-02" in err
    assert "2 of 3" in err
    # Codex round 8 B2: the hint names this sim, not whichever one its title matches.
    assert re.search(rf"make air-destroy ARCH={ARCH} SITE={SITE} SIM=sim-new\b", out), out


def test_missing_config_file_alone_prevents_boot(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", missing=("csl-leaf-03",))
    assert rc != 0
    assert "start_simulation" not in calls
    assert "csl-leaf-03" in out and "config file not found" in out


def test_failed_switch_upload_alone_prevents_boot(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", fail_upload=("csl-leaf-02",))
    assert rc != 0
    assert "start_simulation" not in calls
    assert "csl-leaf-02" in out and "HTTP 500" in out


def test_requested_server_config_failure_prevents_boot(monkeypatch, tmp_path):
    """--server-config was asked for, so its failure is not a warning: the
    wrapper would otherwise go on to print 'Deployment complete (with server
    config)'."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--server-config",
                                 fail_server=(SERVER,))
    assert rc != 0
    assert "start_simulation" not in calls
    assert SERVER in out


def test_server_config_success_still_boots(monkeypatch, tmp_path):
    _, _, calls, _ = run_main(monkeypatch, tmp_path, "--server-config")
    assert "start_simulation" in calls


def test_required_parallel_nis_raise_naming_every_failed_node(tmp_path):
    mod = load_air_deploy()
    install_fakes(mod, tmp_path, fail_upload=("a", "c"))
    jobs = [{"node_name": n, "commands": ["true"], "name": n} for n in ("a", "b", "c")]
    try:
        mod._parallel_create_nis(None, "u", "t", "sim", jobs)
    except mod.AirError as exc:
        msg = str(exc)
    else:
        raise AssertionError("required Node Instruction failures were swallowed")
    assert "a" in msg.split(":", 1)[1] and "c" in msg
    assert "2 of 3" in msg


def test_best_effort_ubuntu_instructions_stay_best_effort(tmp_path):
    """Disabling unattended-upgrades is genuinely best-effort: one node
    failing must not raise, and the count reflects the successes."""
    mod = load_air_deploy()
    ubuntu_nis = mod._inject_ubuntu_node_instructions
    install_fakes(mod, tmp_path, fail_upload=("utility",))
    topo = {"content": {"nodes": {"utility": {}, "gpu-server-01": {}}}}
    assert ubuntu_nis(None, "u", "t", "sim", topo) == 1


# --------------------------------------------------------------------------
# F10 — a cancelled duplicate deploy must not look like success
# --------------------------------------------------------------------------

FOLLOW_ON = {"import_topology", "start_simulation", "ssh_service", "http_service",
             "ssh_probe", "poll"}


def _cancel(monkeypatch, tmp_path, answer):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", "--server-config",
                                 duplicate=True, answer=answer)
    return rc, calls, out


def test_declining_duplicate_returns_distinct_nonzero_and_stops(monkeypatch, tmp_path):
    rc, calls, out = _cancel(monkeypatch, tmp_path, "n")
    assert "prompt" in calls
    assert rc not in (0, 1, 2, 3), rc
    assert not FOLLOW_ON.intersection(c for c in calls if isinstance(c, str))
    assert not [c for c in calls if isinstance(c, tuple)], "no Node Instructions"
    assert "Cancelled" in out


def test_eof_at_duplicate_prompt_returns_same_status_and_stops(monkeypatch, tmp_path):
    rc_eof, calls, out = _cancel(monkeypatch, tmp_path, EOFError)
    rc_no, _, _ = _cancel(monkeypatch, tmp_path / "decline", "n")
    assert rc_eof == rc_no and rc_eof not in (0, 1, 2, 3)
    assert not FOLLOW_ON.intersection(c for c in calls if isinstance(c, str))
    assert "No TTY" in out


def test_accepting_duplicate_still_deploys(monkeypatch, tmp_path):
    rc, calls, _ = _cancel(monkeypatch, tmp_path, "y")
    assert "import_topology" in calls and "start_simulation" in calls


# --------------------------------------------------------------------------
# Codex review of !444: membership, acknowledgement identity, SSH handoff
# --------------------------------------------------------------------------

def _no_boot(rc, calls):
    assert rc != 0
    assert "start_simulation" not in calls


def test_switch_left_out_of_the_inventory_prevents_boot(monkeypatch, tmp_path):
    """The expected switches come from the topology, not from the inventory."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", missing=("csl-leaf-03",),
                                 project={"omit": ("csl-leaf-03",)})
    _no_boot(rc, calls)
    assert "csl-leaf-03" in out and "not a switch in" in out


def test_missing_inventory_prevents_boot(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", missing=tuple(SWITCHES),
                                 project={"no_hosts": True})
    _no_boot(rc, calls)
    assert "3 of 3" in out


def test_empty_switch_config_prevents_boot(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp",
                                 project={"empty": ("csl-leaf-02",)})
    _no_boot(rc, calls)
    assert "csl-leaf-02" in out and "config file is empty" in out


def test_server_config_without_server_inventory_prevents_boot(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--server-config",
                                 project={"no_devices": True})
    _no_boot(rc, calls)
    assert SERVER in out and "no entry under `devices`" in out


@pytest.mark.parametrize("flag,node", [("--no-ztp", "csl-leaf-02"), ("--server-config", SERVER)])
def test_acknowledgement_naming_another_node_prevents_boot(monkeypatch, tmp_path, flag, node):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, flag, wrong_node=(node,))
    _no_boot(rc, calls)
    assert node in out and "id-someone-else" in out


def _jump_host_vars(tmp_path):
    return tmp_path / "output" / ARCH / SITE / "inventory" / "host_vars"


def _air_ssh_check():
    spec = importlib.util.spec_from_file_location("air_ssh_check_g", SCRIPTS / "air-ssh-check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_boot_without_a_jump_host_endpoint_fails_and_drops_the_old_one(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, boot=True, fail_ssh=(JUMP,),
                                 project={"old_endpoint": True})
    assert "start_simulation" in calls
    assert rc == 1, out
    assert "Deployment complete" not in out
    assert JUMP in out and "HTTP 503" in out and "sim-new" in out
    # Codex round 8 B2: the cleanup hint is bound to this sim.
    assert re.search(rf"make air-destroy ARCH={ARCH} SITE={SITE} SIM=sim-new\b", out), out
    hv = yaml.safe_load((_jump_host_vars(tmp_path) / f"{JUMP}.yml").read_text())
    assert "ansible_host" not in hv and "ansible_port" not in hv, hv
    ssh_check = _air_ssh_check()
    ssh_check.console = Console(file=io.StringIO())
    assert ssh_check._load_jump_host_targets(_jump_host_vars(tmp_path), mode="l2") == [], \
        "the follow-on SSH check could still reach the previous simulation"


def test_boot_with_a_jump_host_endpoint_replaces_the_old_one(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, boot=True, project={"old_endpoint": True})
    assert rc == 0, out
    assert "Deployment complete" in out
    hv = yaml.safe_load((_jump_host_vars(tmp_path) / f"{JUMP}.yml").read_text())
    assert (hv["ansible_host"], hv["ansible_port"]) == ("new.air.invalid", 22022)


@pytest.mark.parametrize("reply", ["bad_reply", "error_reply"], ids=["no-id", "error"])
def test_reply_for_the_right_node_without_an_id_or_with_an_error_prevents_boot(monkeypatch, tmp_path, reply):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", **{reply: ("csl-leaf-01",)})
    _no_boot(rc, calls)
    assert "csl-leaf-01" in out and "not an instruction record" in out


def test_a_replayed_instruction_id_is_not_a_second_acknowledgement(monkeypatch, tmp_path):
    """Codex round 6 #3: a switch needs two instructions, so one id returned twice
    acknowledges only one of them."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", replay_id=("csl-leaf-01",))
    _no_boot(rc, calls)
    assert "csl-leaf-01" in out and "twice" in out, out


def test_noztp_output_claims_submitted_and_booted_not_applied(monkeypatch, tmp_path):
    """Codex 6: the deploy step checks acknowledgement and boot; validate-config checks applied."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", boot=True)
    assert rc == 0 and "start_simulation" in calls, out
    flat = " ".join(out.split())
    assert re.search(r"csl-leaf-01: acknowledged (ni-csl-leaf-01-\d+), (?!\1\b)ni-csl-leaf-01-\d+", flat), out
    assert "Submitted:" in flat and "Booted:" in flat, out
    assert "Applied: not verified yet" in flat and "make validate-config ARCH=" in flat, out
    assert "make validate-ztp" not in flat, out
    assert f"make switch-ztp-deploy ARCH={ARCH} SITE={SITE} NOZTP=1" in flat, out
    assert "Deployment complete" not in out and "switches configured" not in out, out


def test_compute_host_named_like_a_switch_still_gets_its_server_config(monkeypatch, tmp_path):
    """Servers are picked by topology OS, not by hostname prefix."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--server-config",
                                 project={"extra_server": "core-compute-01"})
    assert ("shell_ni", "core-compute-01") in calls, out
    assert "start_simulation" in calls


def test_no_server_config_is_honoured_with_noztp(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", "--no-server-config")
    assert "start_simulation" in calls, out
    assert ("shell_ni", SERVER) not in calls, "a server instruction was sent despite the opt-out"


def test_new_simulation_drops_a_legacy_dhcp_edge_endpoint(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, boot=True,
                                 project={"old_endpoint": True, "legacy_edge": True})
    assert rc == 0, out
    edge = yaml.safe_load((_jump_host_vars(tmp_path) / "dhcp-edge.yml").read_text())
    assert "ansible_host" not in edge, edge
    ssh_check = _air_ssh_check()
    ssh_check.console = Console(file=io.StringIO())
    targets = ssh_check._load_jump_host_targets(_jump_host_vars(tmp_path), mode="l2")
    assert [t["name"] for t in targets] == [JUMP], targets
    assert targets[0]["host"] == "new.air.invalid"


def test_missing_jump_host_fails_without_claiming_endpoints(monkeypatch, tmp_path):
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", boot=True, project={"no_jump": True})
    assert rc == 1, out
    assert "not in the topology" in out and "SSH endpoints were created" not in out, out


@pytest.mark.parametrize("name", ["external-compute-01", "utility-gpu-01", "ext-storage-node",
                                  "air-oob-compute-01"])
def test_declared_server_with_an_infrastructure_like_name_gets_its_config(monkeypatch, tmp_path, name):
    """Codex 3 (round 3): infrastructure is an identity, not a name prefix."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--server-config",
                                 project={"extra_server": name})
    assert ("shell_ni", name) in calls, out


@pytest.mark.parametrize("name", ["utility2", "air-oob-compute-01", "cust-net-edge-host"])
def test_undeclared_server_named_like_infrastructure_stops_the_boot(monkeypatch, tmp_path, name):
    """Codex round 5 #1: only exact generated identities are infrastructure."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--server-config",
                                 project={"topo_only": name})
    assert rc != 0 and name in out, out
    assert "start_simulation" not in calls, calls



@pytest.mark.parametrize("mode", ["L2", "L3"])
def test_generator_infrastructure_is_never_a_required_server(tmp_path, mode):
    """Codex round 4 #1: in both OOB modes the set air-deploy requires is exactly
    the inventory's servers, on a topology from the real generator."""
    import openpyxl
    sys.path.insert(0, str(SCRIPTS))
    from topology_generator import TopologyGenerator
    site = SCRIPTS.parent / "input" / "2-4-3-200" / "default"
    wb = openpyxl.load_workbook(site / "2-4-3-200.xlsx")
    for row in wb["Deployment"].iter_rows():
        if row[0].value == "oob_uplink_mode":
            row[1].value = mode
    path = tmp_path / "2-4-3-200.xlsx"
    wb.save(path)
    topo = TopologyGenerator(path, "2-4-3-200").generate()
    assert topo["_oob_uplink_mode"] == mode.lower()
    nodes = topo["content"]["nodes"]
    infra = {"L2": {"oob-server-01", "dhcp-oob"}, "L3": {"external-conn", "external-dhcp", "utility"}}[mode]
    assert infra <= set(nodes), sorted(nodes)
    devices = yaml.safe_load((SCRIPTS.parent / "output" / "2-4-3-200" / "default" / "inventory" / "group_vars"
                              / "all" / "main.yml").read_text())["devices"]
    mod = load_air_deploy()
    required = {n for n, node in nodes.items() if "cumulus" not in (node.get("os") or "").lower()
                and (n in devices or not mod._is_infra_node(n))}
    assert required and required <= set(devices), sorted(required - set(devices))


@pytest.mark.parametrize("name", ["air-oob-leaf-01", "cust-net-edge-leaf"])
def test_switch_named_like_infrastructure_needs_its_config(monkeypatch, tmp_path, name):
    """Codex round 5 #1: only generated identities (air-oob-switch,
    cust-net-edge-NN) are exempt; any other booted switch needs its config."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", boot=True,
                                 project={"topo_switch": name})
    assert rc != 0 and name in out, out
    assert "start_simulation" not in calls, calls


def test_server_config_failure_cleanup_names_the_site_and_simulation(monkeypatch, tmp_path):
    """Codex round 5 #5: the cleanup hint must target this deployment."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--server-config",
                                 project={"topo_only": "utility2"})
    assert rc != 0 and "Server config injection failed" in out, out
    assert re.search(rf"make air-destroy ARCH={ARCH} SITE={SITE} SIM=\S+", " ".join(out.split())), out


# Air accepts an image id as a node's `os` (list_image_names maps ids to names).
IMAGE_IDS = {"img-cl": "cumulus-vx-5.19.0", "cumulus-vx-5.19.0": "cumulus-vx-5.19.0",
             "generic/ubuntu2204": "generic/ubuntu2204"}


@pytest.mark.parametrize("flags", [("--no-ztp", "--no-server-config"), ("--no-ztp", "--server-config")],
                         ids=["no-server-config", "server-config"])
def test_switches_named_by_image_id_are_still_switches(monkeypatch, tmp_path, flags):
    """Codex round 9 B1: switches whose `os` is an Air image id boot with
    their switch config, as in candidate f, and are not taken for servers."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, *flags, boot=True,
                                 project={"switch_os": "img-cl"}, image_names=IMAGE_IDS)
    assert "start_simulation" in calls, out
    assert ("acked_at_start", tuple(SWITCHES)) in calls, calls


def test_switch_named_by_image_id_missing_from_inventory_blocks_boot(monkeypatch, tmp_path):
    """Codex round 9 B1 (F06): a booted switch with an image-id `os` and no
    inventory entry or config stops the run, as a named-image one does."""
    _, rc, calls, out = run_main(monkeypatch, tmp_path, "--no-ztp", "--no-server-config", boot=True,
                                 project={"switch_os": "img-cl", "topo_switch": "csl-leaf-09"},
                                 image_names=IMAGE_IDS)
    assert rc != 0 and "csl-leaf-09" in out, out
    assert "start_simulation" not in calls, calls
