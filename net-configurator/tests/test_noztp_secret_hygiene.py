# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""The NOZTP Node Instruction keeps its secrets private (ERA-213, ADR-0166).

The NOZTP deploy (`_inject_switch_config_via_ni`) delivers
`/opt/era/apply.sh` (holds the switch password) and
`/opt/era/<host>-config.sh` (holds the LDAP bind secret when LDAP is on).
These tests capture what air-deploy actually POSTs to Air, through the real
`airlib` helpers, and replay it the way the Air agent on the switch runs it:
each shell line in its own `/bin/sh`, each logged by the agent before it
runs (ERA-204 gate `NI_EXEC_MODE=per-line`). Both agents are modelled:

* `nvair-agent` (nbu-sws/air/nvidia-air-agent 6.x): logs
  ``Running shell command: `<line>` `` and, for a file, ``Writing to `<path>` ``;
  command output is discarded.
* `air-agent` 4.0.1 (nbu-sws/air/air-agent): logs ``EXEC shell :: <line>`` and
  ``EXEC file :: writing <path>``; command output reaches its journal. It also
  logs file *content* at DEBUG; the model runs it at INFO, and the Air packet
  checks the agent's effective log level on the switch.

With dummy secrets they check what a local user or a log reader could see:

* no POSTed shell line or post-command carries a secret, in plaintext or base64;
* the agent's journal carries neither secret;
* the directory and both files are private;
* a successful apply removes the secret-bearing files and keeps only a
  non-secret digest of the config;
* a failed apply keeps them, private, so the retry timer can run again.
"""
import base64
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from _shadow_stub import write_shadow  # noqa: E402

NC = Path(__file__).resolve().parents[1]
if str(NC / "scripts") not in sys.path:
    sys.path.insert(0, str(NC / "scripts"))
from airlib import api  # noqa: E402

BASE = "https://air.example.test"
TOKEN = "tok-era213"
HOST = "core-01"
HOST_IP = "172.20.0.5"
SWITCH_PW = "Era213-dummy-switch-pw!"  # pragma: allowlist secret
LDAP_SECRET = "Era213-dummy-ldap-bind"  # pragma: allowlist secret
SECRETS = (SWITCH_PW, LDAP_SECRET)
CONFIG = (
    "#!/bin/bash\n"
    f"nv set system hostname {HOST}\n"
    f"nv set system aaa ldap secret {LDAP_SECRET}\n"
    "nv set interface lo ipv4 address 10.255.255.1/32\n"
)

HEALTHY_NV = (
    "#!/bin/bash\n"
    'if [ "$1 $2" = "config show" ]; then\n'
    f'  echo "nv set system hostname {HOST}"\n'
    f'  echo "nv set system aaa ldap secret {LDAP_SECRET}"\n'
    "fi\n"
    "exit 0\n"
)
# nvued rejects every apply: the read-back never carries the hostname.
FAILING_NV = (
    "#!/bin/bash\n"
    'if [ "$1 $2" = "config show" ]; then\n'
    f'  echo "nv set system aaa ldap secret {LDAP_SECRET}"\n'
    "fi\n"
    "exit 0\n"
)
# The LDAP line itself is rejected, so the ERR trap fires on it.
REJECT_LDAP_NV = (
    "#!/bin/bash\n"
    'case "$*" in *"ldap secret"*) echo "Error: rejected" >&2; exit 1;; esac\n'
    "exit 0\n"
)


def _air_deploy():
    spec = importlib.util.spec_from_file_location(
        "air_deploy_era213", NC / "scripts" / "air-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _base64_forms(secret):
    """Base64 substrings that any base64 stream containing `secret` must hold.

    One per byte alignment (0, 1, 2 bytes of preceding data); groups that
    also encode neighbouring bytes are dropped.
    """
    raw = secret.encode()
    forms = []
    for k in range(3):
        enc = base64.b64encode(b"\0" * k + raw).decode().rstrip("=")
        lead = 4 if k else 0
        trail = (k + len(raw)) % 3
        forms.append(enc[lead:len(enc) - (trail + 1 if trail else 0)])
    return forms


def _decoded_tokens(text):
    for tok in re.findall(r"[A-Za-z0-9+/]{16,}={0,2}", text):
        try:
            yield base64.b64decode(tok + "=" * (-len(tok) % 4)).decode("latin-1")
        except ValueError:
            continue


def leaks(text):
    """The dummy secrets `text` reveals, in plaintext or base64."""
    found = set()
    for s in SECRETS:
        if s in text or any(f in text for f in _base64_forms(s)):
            found.add(s)
        if any(s in d for d in _decoded_tokens(text)):
            found.add(s)
    return found


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


class _Agent:
    """The Air agent replaying POSTed instructions, as described above."""

    def __init__(self, name):
        self.name = name
        self.legacy = name == "air-agent"
        self.journal = []

    def log_shell(self, cmd, post=False):
        if self.legacy:
            self.journal.append(f"EXEC {'file' if post else 'shell'} :: {cmd}")
        else:
            self.journal.append(f"Running shell command: `{cmd}`")

    def log_file(self, path):
        self.journal.append(f"EXEC file :: writing {path}" if self.legacy
                            else f"Writing to `{path}`")


AGENTS = ["nvair-agent", "air-agent"]


class _AirApi:
    """Records each Node Instruction POST; serves the node-id lookup."""

    def __init__(self):
        self.posts = []

    def __call__(self, request):
        if request.method == "GET":
            return httpx.Response(200, json={
                "results": [{"name": HOST, "id": "node-1"}], "next": None})
        body = json.loads(request.content)
        self.posts.append(body)
        return httpx.Response(201, json={"id": f"ni-{len(self.posts)}",
                                         "node": body.get("node", "node-1")})


def _instructions(posts):
    """The agent-side instruction for each POST body (what air-worker sends)."""
    out = []
    for body in posts:
        data = body["data"]
        if body["executor"] == "shell":
            commands = data.split("\n") if isinstance(data, str) else data["commands"]
            out.append({"executor": "shell", "commands": commands})
        elif body["executor"] == "file":
            out.append({"executor": "file", "files": data["files"],
                        "post_commands": data.get("post_commands", [])})
        else:
            raise AssertionError(f"unexpected executor {body['executor']}")
    return out


class _Switch:
    """A temporary stand-in for the switch filesystem and its tools."""

    def __init__(self, tmp_path, nv=HEALTHY_NV):
        self.root = tmp_path
        self.era = tmp_path / "opt-era"
        self.units = tmp_path / "systemd"
        self.units.mkdir()
        self.shadow = tmp_path / "shadow"
        write_shadow(self.shadow, SWITCH_PW)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.calls = tmp_path / "systemctl.calls"
        self.set_nv(nv)
        (self.bin / "systemctl").write_text(
            f'#!/bin/bash\necho "$*" >> {self.calls}\n')
        for tool in ("ip", "sleep", "chpasswd"):
            (self.bin / tool).write_text("#!/bin/bash\nexit 0\n")
        for f in self.bin.iterdir():
            f.chmod(0o755)
        self.posts = []

    def set_nv(self, text):
        (self.bin / "nv").write_text(text)
        (self.bin / "nv").chmod(0o755)

    def _localise(self, text):
        return (text.replace("/opt/era", str(self.era))
                    .replace("/etc/systemd/system", str(self.units))
                    .replace("/etc/shadow", str(self.shadow)))

    def _run(self, argv, script=""):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}")
        return subprocess.run(argv, input=script, capture_output=True, text=True,
                              env=env, timeout=60, cwd=self.root,
                              preexec_fn=lambda: os.umask(0o022))

    def deploy(self, monkeypatch):
        """POST the NOZTP instructions through air-deploy and the real airlib."""
        mod = _air_deploy()
        monkeypatch.setattr(mod, "load_switch_password", lambda inv: SWITCH_PW)
        inv = self.root / "inventory"
        (inv / "host_vars").mkdir(parents=True)
        (inv / "hosts").write_text(f"[core]\n{HOST}\n")
        (inv / "host_vars" / f"{HOST}.yml").write_text(f"ansible_host: {HOST_IP}\n")
        configs = self.root / "configs"
        configs.mkdir()
        (configs / f"{HOST}-config.sh").write_text(CONFIG)
        air = _AirApi()
        sim = f"sim-{id(self)}"
        with httpx.Client(transport=httpx.MockTransport(air)) as client:
            n = mod._inject_switch_config_via_ni(
                client, BASE, TOKEN, sim, inv, configs,
                {"content": {"nodes": {HOST: {}}}})
        api._NODE_ID_CACHE.pop(sim, None)
        assert n == 1
        self.posts = air.posts
        return air.posts

    def install(self, monkeypatch, agent_name="nvair-agent"):
        """Deploy, then run every instruction the way the Air agent does."""
        agent = _Agent(agent_name)
        for ins in _instructions(self.deploy(monkeypatch)):
            if ins["executor"] == "shell":
                for cmd in ins["commands"]:
                    if not self._shell(agent, cmd) and agent.legacy:
                        break
                continue
            ok = True
            for f in ins["files"]:
                path = Path(self._localise(f["path"]))
                agent.log_file(f["path"])
                try:
                    path.write_text(self._localise(f["content"]))
                except OSError as exc:
                    agent.journal.append(f"write failed: {exc}")
                    ok = False
                    if not agent.legacy:
                        break
            if ok or agent.legacy:
                for cmd in ins["post_commands"]:
                    self._shell(agent, cmd, post=True)
        # A base64 payload decodes on the "switch" with the real paths in it.
        apply_sh = self.era / "apply.sh"
        if apply_sh.exists():
            mode = _mode(apply_sh)
            apply_sh.write_text(self._localise(apply_sh.read_text()))
            apply_sh.chmod(mode)
        return agent

    def _shell(self, agent, cmd, post=False):
        agent.log_shell(cmd, post)
        proc = self._run(["/bin/sh", "-c", self._localise(cmd)])
        if agent.legacy:
            agent.journal.append(proc.stdout + proc.stderr)
        return proc.returncode == 0

    def apply(self):
        """Run the installed wrapper as era-apply.service does; output = journal."""
        return self._run(["bash", str(self.era / "apply.sh")])

    def systemctl_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []


@pytest.fixture
def switch(tmp_path):
    return _Switch(tmp_path)


def test_leak_detector_sees_plaintext_and_every_base64_alignment():
    assert leaks("") == set()
    assert leaks(f"x {LDAP_SECRET} y") == {LDAP_SECRET}
    for prefix in ("", "a", "ab", "nv set system aaa ldap secret "):
        blob = base64.b64encode((prefix + SWITCH_PW + "\n").encode()).decode()
        assert leaks(f"+ echo '{blob}'") == {SWITCH_PW}, prefix


class TestDelivery:
    def test_no_posted_command_carries_a_secret(self, switch, monkeypatch):
        for ins in _instructions(switch.deploy(monkeypatch)):
            cmds = ins["commands"] if ins["executor"] == "shell" else ins["post_commands"]
            assert leaks("\n".join(cmds)) == set(), ins["executor"]

    def test_secrets_travel_only_as_file_content_under_opt_era(self, switch, monkeypatch):
        files = [f for ins in _instructions(switch.deploy(monkeypatch))
                 if ins["executor"] == "file" for f in ins["files"]]
        carrying = sorted(f["path"] for f in files if leaks(f["content"]))
        assert carrying == ["/opt/era/apply.sh", f"/opt/era/{HOST}-config.sh"]

    def test_private_directory_is_made_before_the_files_land(self, switch, monkeypatch):
        ins = _instructions(switch.deploy(monkeypatch))
        assert [i["executor"] for i in ins] == ["shell", "file"]
        assert ins[0]["commands"].index("mkdir -p /opt/era") < \
            ins[0]["commands"].index("chmod 700 /opt/era")


class TestInstaller:
    @pytest.mark.parametrize("agent", AGENTS)
    def test_agent_journal_carries_no_secret(self, switch, monkeypatch, agent):
        journal = "\n".join(switch.install(monkeypatch, agent).journal)
        assert "/opt/era/apply.sh" in journal, "the model must see the delivery"
        assert leaks(journal) == set()

    @pytest.mark.parametrize("agent", AGENTS)
    def test_secret_files_are_private(self, switch, monkeypatch, agent):
        switch.install(monkeypatch, agent)
        assert _mode(switch.era) == 0o700
        assert _mode(switch.era / f"{HOST}-config.sh") == 0o600
        assert _mode(switch.era / "apply.sh") == 0o700

    def test_reinstall_over_world_readable_files_makes_them_private(
            self, switch, monkeypatch):
        switch.era.mkdir(mode=0o755)
        for name in (f"{HOST}-config.sh", "apply.sh", "applied-config.txt"):
            (switch.era / name).write_text("old\n")
            (switch.era / name).chmod(0o755)
        switch.era.chmod(0o755)
        switch.install(monkeypatch)
        assert _mode(switch.era) == 0o700
        assert _mode(switch.era / f"{HOST}-config.sh") == 0o600
        assert _mode(switch.era / "apply.sh") == 0o700

    def test_systemd_units_stay_world_readable(self, switch, monkeypatch):
        switch.install(monkeypatch)
        assert _mode(switch.units / "era-apply.service") == 0o644
        assert _mode(switch.units / "era-apply.timer") == 0o644
        assert "enable era-apply.service" in switch.systemctl_calls()
        assert "enable --now era-apply.timer" in switch.systemctl_calls()


class TestApply:
    def test_success_journal_carries_no_secret(self, switch, monkeypatch):
        switch.install(monkeypatch)
        proc = switch.apply()
        assert proc.returncode == 0, proc.stderr
        assert "+ " in proc.stderr, "non-secret steps should still be traced"
        assert leaks(proc.stdout + proc.stderr) == set()

    def test_success_removes_secret_material_and_keeps_a_digest(self, switch, monkeypatch):
        switch.install(monkeypatch)
        proc = switch.apply()
        assert proc.returncode == 0, proc.stderr
        assert "disable era-apply.service" in switch.systemctl_calls()
        assert sorted(p.name for p in switch.era.iterdir()) == [
            f"{HOST}-config.sha256"]
        digest = (switch.era / f"{HOST}-config.sha256").read_text()
        assert digest.split()[0] == hashlib.sha256(CONFIG.encode()).hexdigest()
        assert leaks(digest) == set()

    def test_failed_apply_keeps_private_files_for_retry(self, switch, monkeypatch):
        switch.set_nv(FAILING_NV)
        switch.install(monkeypatch)
        proc = switch.apply()
        assert proc.returncode != 0
        assert "leaving unit enabled for retry" in proc.stderr
        assert leaks(proc.stdout + proc.stderr) == set()
        assert "disable era-apply.service" not in switch.systemctl_calls()
        assert _mode(switch.era / f"{HOST}-config.sh") == 0o600
        assert _mode(switch.era / "apply.sh") == 0o700
        assert _mode(switch.era / "applied-config.txt") == 0o600

    def test_retry_after_failure_succeeds_and_cleans_up(self, switch, monkeypatch):
        switch.set_nv(FAILING_NV)
        switch.install(monkeypatch)
        assert switch.apply().returncode != 0
        switch.set_nv(HEALTHY_NV)
        proc = switch.apply()
        assert proc.returncode == 0, proc.stderr
        assert not (switch.era / "apply.sh").exists()
        assert not (switch.era / f"{HOST}-config.sh").exists()
        assert not (switch.era / "applied-config.txt").exists()
        assert leaks(proc.stdout + proc.stderr) == set()

    def test_rejected_ldap_line_names_the_line_not_the_secret(self, switch, monkeypatch):
        switch.set_nv(REJECT_LDAP_NV)
        switch.install(monkeypatch)
        proc = switch.apply()
        assert proc.returncode != 0
        assert re.search(rf"{HOST}-config\.sh: line 3: command exited 1", proc.stderr), \
            proc.stderr
        assert leaks(proc.stdout + proc.stderr) == set()
        assert (switch.era / f"{HOST}-config.sh").exists()


class TestFileInstructionHelper:
    FILES = {"/opt/era/x.sh": "echo hi\n"}
    POST = ["chmod 600 /opt/era/x.sh"]

    def _post(self, handler):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            api._NODE_ID_CACHE["sim-f"] = {HOST: "node-1"}
            try:
                return api.create_file_instruction(
                    client, BASE, TOKEN, "sim-f", HOST, self.FILES, self.POST,
                    name="x")
            finally:
                api._NODE_ID_CACHE.pop("sim-f", None)

    def test_posts_v3_file_data(self):
        seen = []

        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(201, json={"id": "ni-1"})

        assert self._post(handler) == {"id": "ni-1"}
        assert seen == [("/api/v3/simulations/nodes/instructions/", {
            "node": "node-1", "executor": "file", "name": "x",
            "wait_for_network": False,
            "data": {"files": [{"path": "/opt/era/x.sh", "content": "echo hi\n"}],
                     "post_commands": self.POST}})]

    def test_falls_back_to_v1_file_data(self):
        seen = []

        def handler(request):
            seen.append((request.url.path, json.loads(request.content)))
            if "/api/v3/" in request.url.path:
                return httpx.Response(404, json={})
            return httpx.Response(201, json={"id": "ni-1"})

        self._post(handler)
        path, body = seen[-1]
        assert path == "/api/v1/simulation-node/node-1/instructions/"
        assert json.loads(body["data"]) == {"/opt/era/x.sh": "echo hi\n",
                                            "post_cmd": self.POST}
