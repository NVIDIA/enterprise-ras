<!-- SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

# Security Policy

## Reporting a Vulnerability

**Do not open a public GitHub issue for a security report.** The scope below
includes flaws in generated switch configurations and in credential handling;
a public report discloses those against live network fabric before a fix
exists. Please use one of the coordinated-disclosure channels instead:

1. **NVIDIA PSIRT** — email **psirt@nvidia.com**, or use the reporting form at
   <https://www.nvidia.com/en-us/security/>. This is the preferred route and
   the one to use if you are unsure.
2. **GitHub private vulnerability reporting** — the *Security* tab →
   *Report a vulnerability*, which opens a private advisory visible only to
   the maintainers.

In your report, please include the affected file(s), a minimal reproduction,
the impact you've observed, and the release or commit you tested against.
We will acknowledge your report and coordinate disclosure timing with you.

Non-security bugs, questions, and feature requests are welcome as ordinary
public GitHub issues.

## Scope

In scope:

- This repository's Python scripts, Ansible playbooks/roles, Jinja2
  templates, and Makefile
- Generated switch configurations that expose an exploitable flaw
  (e.g. template injection, weak defaults)
- Credential handling in the shared vault (`.era-secrets/air-secrets.yml`)

Out of scope:

- Vulnerabilities in upstream dependencies (Ansible, openpyxl, httpx,
  Cumulus Linux, NVIDIA Air itself) — please report those to the
  respective projects
- Issues in sample / placeholder credentials committed for local
  testing (`Cumu1usLinux!`, `nvidia`, `CHANGE_ME`) — these are
  documented placeholders, not secrets
- Social-engineering or physical-access scenarios

## Known Operational Risks

### Passwords stay out of process arguments

Process arguments are visible to every local user (`ps auxww`); a process's
environment is readable only by the same user and root
(`/proc/<pid>/environ`). Every `sshpass` call the tool makes therefore uses
`sshpass -e`, with `SSHPASS` set only in the environment of the process that
needs it (ADR-0090, ADR-0145):

- **Air `ProxyCommand`** (`playbooks/vars/air_proxy.yml`, used by
  `make deploy-servers-via-jump`): the target starts `ansible-playbook` through
  `scripts/with-server-sshpass.py`, which resolves `server_ansible_password`
  with Ansible itself (same inventory, vault sources and `-e` overrides as the
  playbook run) and sets `SSHPASS` in that process's environment only; the
  `ProxyCommand` is `sshpass -e ssh …`. If you run
  `playbooks/era-servers.yml -e via_server=true` yourself, wrap it the same
  way: `python3 scripts/with-server-sshpass.py -- ansible-playbook …`.
- **`restart-ldap-switches`, `push-switch-configs`, the validation playbooks
  (`validate-ztp`, `validate-servers`, `validate-config`,
  `validate-switch-health`, `validate-oob-bgp`, `validate-ping-matrix`) and
  `make fix-ext-storage`**: the password reaches the task on **stdin** and the
  task's shell exports it as `SSHPASS`; a remote `sudo` reads it on stdin. It is
  never a positional argument, never shell text, and never passed through
  Ansible's `environment:`, which Ansible puts in the arguments of its
  `/bin/sh -c` wrapper.
- **Air SSH helpers** (`scripts/airlib/ssh.py`, used by `air-deploy` /
  `air-ssh-check`) set `SSHPASS` in the child's environment.

The LDAP server provisioning role (`roles/ldap/tasks/main.yml`) feeds the
admin bind password to `slappasswd` and `ldapadd` from a mode-`0600` file
(`-T` / `-y`), not the command line.

Each LDAP user's password reaches its task on stdin and `slappasswd` reads it
from a protected file (`-T`), so it is not in any command line. One exposure remains, on the hosts being configured rather than
the host running the tool:

1. `push-switch-configs` stages the switch password with
   `nv set system aaa user … password <pw>`, so it is in the switch's process
   table while that command runs. The stage is skipped, and no password
   reaches argv, only when a check as root confirms that `/etc/shadow`
   already verifies the password (ADR-0078 D7d), as on a re-push or right
   after the playbook's own first-login change. Every other outcome stages
   it: a first push or rotation, a password that does not verify, and a check
   that cannot run or cannot tell (sudo refused, no `python3` or libcrypt,
   unreadable shadow).

**Mitigation:** run `make push-switch-configs` while no untrusted local users
are logged in to the switches.

### Air API key only travels over HTTPS; SSH helpers do not forward your agent

Every Air API call carries the NGC API key as a bearer token. `make air-setup`
accepts only `https://` Air URLs, and every Air script refuses to start when
the URL from the vault or `AIR_BASE_URL` is not `https://`. The SSH commands
built by `scripts/airlib/ssh.py` (including the one `air-deploy` prints for
reaching a sim) do not use agent forwarding (`-A`); add it yourself only for a
host you trust, since anyone with root on that host can use your forwarded
keys while the session is open.

### Rendered switch configs are not left on the switch

A rendered `<host>-config.sh` holds no LDAP bind credential: switches bind
anonymously for directory lookup (ADR-0168). It is still not left on the switch.
`make push-switch-configs` copies it to a private `mktemp` file (mode `0600`,
random name) and deletes it after it has run, whether or not it succeeded.
ZTP (`ztp.sh`) downloads it the same way and deletes it once it has been
sourced; `/tmp/config-load.log` and `/tmp/config-apply.log` are written mode
`0600`. The ZTP server's `/opt/ztp/manual-ztp.sh` helper reads the switch
password from `SSHPASS` or a no-echo prompt and passes it with `sshpass -e`,
never on the command line.

The NOZTP deploy (`make air-deploy NOZTP=1`) never puts a secret in a shell
Node Instruction line, because the Air agent logs each line to the journal.
A shell NI makes `/opt/era` mode `0700`; a file NI then lands the config and
`/opt/era/apply.sh`, which holds the switch password, and sets them to mode
`0600` and `0700`. The wrapper does not trace the config while sourcing it. After a successful apply
it deletes both files and the NVUE read-back, `applied-config.txt`, keeping
only the config's SHA-256 in `/opt/era/<host>-config.sha256`. A failed apply
keeps them for the retry timer.

The `ldap` role passes each LDAP user's password to its task on stdin and stages
it in a temporary file only its owner can read, which `slappasswd -T` reads;
every task that holds one is `no_log`. `no_log` has known gaps, so do not run
verbose against real credentials; see
[Ansible output and logs are sensitive](#ansible-output-and-logs-are-sensitive).

Limits of this protection:

- The Air controller keeps each Node Instruction, file content included, so
  anyone with access to the simulation's instructions can read the secrets.
  Use dummy or simulation-only credentials in Air.
- The modern `nvair-agent` logs a landed file's path, not its content. The
  legacy `air-agent` logs file content at `DEBUG`, so do not run the agent at
  `DEBUG` on a switch that receives this NI.

### Air bootstrap disables SSH host-key checking (accepted risk)

The password-auth SSH helpers in `scripts/airlib/ssh.py` (used by
`air-ssh-check` / `air-deploy` to verify access and inject the operator's key on
freshly-created Air jump hosts) run with `StrictHostKeyChecking=no` and
`UserKnownHostsFile=/dev/null`. This is inherent to the bootstrap: an Air sim's
hosts are ephemeral and have no pre-known host key on first contact, so a
network-position attacker who can impersonate the jump host during that brief
window could capture the server password. The password is now passed via
`SSHPASS` (above), and the window is the initial key-injection only; afterward
all access is key-based.

**Mitigation:** run `air-ssh-check`/`air-deploy` from a trusted network path to
the Air endpoint. This is **accepted risk** for the bootstrap flow; pinning a
TOFU host key would require an Air-API-provided fingerprint that the platform
does not expose.

### Host-key checking is off outside `ansible.cfg` too

`ansible.cfg` sets `host_key_checking = False` and `StrictHostKeyChecking=no`
in `ssh_args`, but other SSH commands set the options themselves:

- `playbooks/validate-config.yml` connects from the jump host to each switch
  with `sshpass -e ssh $OPTS`; `OPTS` sets `StrictHostKeyChecking=no` and
  `UserKnownHostsFile=/dev/null`.
- `playbooks/push-switch-configs.yml` probes and changes the switch password
  from the host running the tool with `_ssh_opts`, which sets the same two
  options. Its later plays use Ansible's connection and follow `ansible.cfg`.
- `scripts/airlib/ssh.py` adds `SSH_STRICT_OFF` (the same two options) to
  every SSH command it builds (see above).
- Several other playbooks, probe scripts and `playbooks/vars/air_proxy.yml`
  do the same.

Editing `ansible.cfg` alone therefore does not turn host-key checking on for
these commands, and the tool has no setting that does. **Mitigation:** run the
tool only over a trusted management network, and keep the OOB network
isolated (below).

### The OOB management network is the trust boundary

ERA provisions and manages switches over a dedicated Out-of-Band (OOB)
management network. Two of the protocols on that network are
unauthenticated/unencrypted by design (see the two risks below). The
security model assumes the **OOB network is physically or logically
isolated and carries no untrusted hosts.** An attacker with a foothold
on the OOB segment — able to ARP-spoof, run a rogue DHCP server, or
sniff traffic — can exploit both of the following. Treat OOB isolation
as a hard requirement, not a convenience.

**The OOB subnet is advertised to the customer edge.** The generated
configs add the OOB management subnet (for example `192.168.200.0/24`) to the
`ERA_PREFIXES` prefix list. The `EXIT` VRF imports the OOB VRF's routes, and the
`OUTBOUND_ERA_PREFIXES` route map lets `ERA_PREFIXES` out to the customer edge
(from the CSL switches, or from the cores in collapsed architectures). This is
the return path for L3 OOB access. Unless you filter it, hosts in the customer
network can route to the OOB segment, including the ZTP server. When the OOB
prefix is advertised:

- Filter it at the customer edge, so that only the hosts that must manage the
  fabric can reach the OOB subnet.
- Block HTTP (TCP 80) and DHCP (UDP 67) to the ZTP server from everywhere
  except the OOB provisioning subnet(s), and keep `ztp_allow_subnets` to those
  subnets. The nginx allow-list checks the source address only; it does not
  authenticate.
- If the workbook relays DHCP from the `EXIT` VRF to the ZTP server, `dnsmasq`
  also listens on the server's customer-side interface. Accept DHCP on that
  interface only from the relay addresses.

### Zero-Touch Provisioning fetches and executes configuration over unauthenticated HTTP

During ZTP, a factory-fresh switch receives a provisioning URL via DHCP
option 239 and then downloads `ztp.sh`, its NVUE config script, its
`authorized_keys`, and its topology file over plain **HTTP**
(`roles/ztp-server/templates/ztp.sh.j2`). The config script is executed
as root. There is no transport encryption and no integrity check.

**Every ZTP deployment publishes the switch password over plain HTTP**,
whether or not LDAP is enabled. The rendered `ztp.sh` holds no password
(Cumulus keeps a world-readable copy of the downloaded script). Instead the
ZTP server writes the switch password to `/var/www/ztp/configs/switch-password`,
a persistent file (mode `0640`, owner `www-data`), and serves it from
`/configs/` with no authentication, to the same allow-list as the configs.
Each switch fetches it during ZTP and keeps it only in a root-only temporary
file that is removed on exit. Anyone who can fetch `/configs/` from an allowed
address, or observe OOB traffic during bring-up, can read the switch password.

This is inherent to ZTP: a blank switch has no pre-installed trust
anchor before provisioning runs, so HTTPS would fall back to
`--no-check-certificate` (no real gain), and a checksum manifest served
over the same channel is rewritable by an active MITM. Genuine
integrity would require image-signed configs with a key baked into the
switch OS image — outside this project's control.

**Mitigations:**

- Run ZTP only on an isolated OOB provisioning segment with no untrusted
  hosts present during bring-up.
- The nginx ZTP vhost restricts the secret-bearing locations (`/scripts/`,
  `/configs/`, `/authorized_keys`) to the OOB provisioning subnet(s) with an
  `allow`/`deny all` rule and disables directory listing, so a host outside
  the OOB segment can neither enumerate nor fetch them. The allowed CIDRs
  default to `192.168.200.0/24` + `192.168.210.0/24`; override the
  `ztp_allow_subnets` group var if your provisioning network differs (a
  mismatch will block ZTP delivery).
- For environments where even that is unacceptable, use the **non-ZTP
  delivery path** (`make air-deploy NOZTP=1`, or pre-staged Node
  Instructions): configurations are placed on the switch at first boot
  without any HTTP fetch, eliminating this vector entirely.

### LDAP (optional feature) — accepted residual risks

LDAP is **opt-in and off by default** — it is provisioned only when the
Excel workbook sets `ldap_enabled: Yes` (or `LDAP=1` is passed explicitly).
Deployments that do not enable LDAP are unaffected by everything in this
section. Because LDAP is optional and the residual risks all require either
the OOB network as a trust boundary or a prior local-shell compromise of the
LDAP/jump host, the project **accepts and documents** the following rather
than shipping TLS-certificate infrastructure for an optional feature. The
two argv/file-permission risks in this class were already fixed (see below).

When you do enable LDAP, deploy it **only on an isolated, trusted OOB
management network** and treat LDAP user passwords and directory lookup data
as exposed to anyone with OOB-network access, and the directory admin (RootDN)
credential as exposed to anyone with a local shell on the LDAP host.

- **Switches bind anonymously, for lookup only.** No switch stores a bind DN or
  bind secret, and every switch config unsets any left by an older deployment.
  The directory must therefore allow anonymous binds that can read the
  `posixAccount`/`posixGroup` lookup attributes (the reference `slapd` does).
  Anyone on the OOB network can make the same anonymous lookups and learn LDAP
  user names, uid/gid and group membership. Passwords are never returned to an
  anonymous lookup, and a user still authenticates by binding with their own
  password. A directory that refuses anonymous binds (e.g. Active Directory) is
  not supported by the generated config. *Accepted; mitigated by the
  isolated-OOB requirement above.*
- **Switch↔LDAP binds are not encrypted.** The generated switch config
  (`roles/core/templates/core_nvue_cli.j2` and the OOB/GSL equivalents) binds
  with `nv set system aaa ldap ...` and **no TLS directive**, so anonymous
  lookups and user-auth binds (with the user's password) cross the OOB network
  in cleartext. NVUE
  supports LDAPS/STARTTLS, but enabling it requires a server certificate for
  the LDAP host **and** CA distribution to every switch — infrastructure this
  project does not provide. *Accepted; mitigated by the isolated-OOB
  requirement above.*
- **LDAP password hashes use `{SSHA}`** (salted SHA-1). `slappasswd` in
  `roles/ldap/tasks/main.yml` runs without `-h`, so OpenLDAP's default
  `{SSHA}` scheme hashes `olcRootPW`, the `cn=admin` bind DN, and every
  provisioned user. `{SSHA}` is cheap to brute-force offline, so an attacker
  who already has read access to the slapd database (a prior compromise of the
  LDAP host) could recover passwords. *Accepted; the precondition is filesystem
  read on the LDAP host.*
- **debconf preseed interpolates the admin password into a shell `echo`.**
  The slapd preseed task pipes `echo "slapd … {{ ldap.admin_password }}"` to
  `debconf-set-selections` (with `no_log: true`); backticks/`$()` in the
  operator-set admin password would expand. The value is operator-controlled
  (not OEM-Excel-supplied), so this is low-risk. *Accepted.*

**Already fixed (not accepted risk):** LDAP passwords are no longer passed on
the command line — `slappasswd`/`ldapadd` read the secret from a mode-`0600`
file via `-T`/`-y`, and the generated LDIF files are `mode: '0600'`
and removed after use.

## Credential Handling

This project generates Ansible inventories that contain switch, server,
and LDAP passwords. The defaults shipped in `output/<arch>/<site>/inventory/group_vars/all/secrets.yml`
include documented defaults. `Cumu1usLinux!` is allowed for switch passwords
by `make secrets`, `make generate` and deploy checks, without an override on
Air or physical targets. This is a tool policy, not a statement that a
published password is private. Other placeholders such as `CHANGE_ME` remain
rejected; the development-only opt-in applies to those remaining placeholders
(see `docs/SECRETS_AND_VAULT.md`). The enabled status page still rejects the
published default and needs a dedicated password.

1. Use unique passwords for production. `make secrets ARCH=<arch> [SITE=<site>]`
   checks switch passwords and prompts for LDAP when the workbook or inventory
   enables it. Disabled LDAP skips both LDAP passwords; unknown deployment
   state still checks them. Only shared templates offer a default-no LDAP choice.
2. Encrypt the file with `ansible-vault encrypt` before committing (the
   wizard offers this step), or keep it outside version control entirely.
3. Rotate passwords on personnel change and on any suspected
   compromise. NGC API keys should be rotated at least every 90 days
   — re-run `make air-setup` to update the shared vault.

The Air credentials vault (`.era-secrets/air-secrets.yml`) is
gitignored and is created mode `0600` inside a mode `0700` directory.
If your vault password file (`.era-secrets/vault-pass`) is ever
exposed, rotate your NGC API key immediately and re-run
`make air-setup`.

### Ansible output and logs are sensitive

`no_log: true` does not keep every secret out of Ansible's output. Two
ansible-core advisories, CVE-2026-123036 (task exceptions) and CVE-2026-115622
(module `warn()` / `deprecate()` text), have no fix in any ansible-core release.
At `-vvv`, Ansible also prints each task's `environment:` in its `EXEC` line.
Treat everything a run prints as sensitive:

- **No verbose runs.** Do not pass `-v`, `-vv`, `-vvv` or `-vvvv` to
  `ansible` / `ansible-playbook` against a deployment with real credentials,
  and do not set them through `ANSIBLE_ARGS` or `ANSIBLE_VERBOSITY`. The `make`
  targets never add them.
- **No Ansible log file.** Leave `ANSIBLE_LOG_PATH` unset, and do not add
  `log_path` to any `ansible.cfg` (this project's `ansible.cfg` sets none).
  Otherwise every run is written to disk in full.
- **Handling.** Terminal scrollback, `tee` or `script` captures, CI job logs
  and copies of `output/<arch>/<site>/` hold the same data. Keep them where
  only the deployment team can read them, and do not paste them into tickets,
  chat or bug reports. Share only the lines that are needed, after checking
  that they hold no credential.
- **Retention.** Keep captured output only as long as the deployment record
  needs it, then delete it. If a capture may hold a credential, follow
  [On compromise](#on-compromise).

### Open ansible-core advisories: CVE-2026-123036 and CVE-2026-115622

Both advisories, introduced in [Ansible output and logs are
sensitive](#ansible-output-and-logs-are-sensitive), remain **open** for the
ansible-core range ERA supports (`ansible-core>=2.21.6,<2.22` in
`requirements.txt`).

- [CVE-2026-123036](https://www.cve.org/CVERecord?id=CVE-2026-123036): a task
  exception can print sensitive values despite `no_log: true`.
- [CVE-2026-115622](https://www.cve.org/CVERecord?id=CVE-2026-115622): a
  module's `warn()` or `deprecate()` message can print sensitive values despite
  `no_log: true`.

**Assessment.** A review of the current ERA `no_log` tasks found no known
disclosure path in those tasks under the documented usage, with one exception:
`secrets.yml` (below). The review and the log-handling rules above reduce
exposure. They do not fix either CVE.

**Exception: Jinja templating in `secrets.yml`.** When Jinja templating fails in
a plaintext `secrets.yml`, Ansible can quote nearby lines of the file in its
error and expose secret values (CVE-2026-123036). Keep Jinja expressions out of
`secrets.yml`, and use Ansible Vault for deployment secrets (see the
[Pre-deployment credential checklist](#pre-deployment-credential-checklist)).

**Not assessed.** Custom playbooks, and other variable files or extra vars that
you provide (for example `-e` values), are outside the assessment.

**What to do.** Follow [Ansible output and logs are
sensitive](#ansible-output-and-logs-are-sensitive): no Ansible verbosity flags,
`ANSIBLE_LOG_PATH` unset, and access to controller and CI logs restricted to
the deployment team.

### Pre-deployment credential checklist

Before `make deploy` or `make switch-ztp-deploy` against real hardware:

- [ ] Reviewed passwords for the services this deployment enables and chose
      unique values for production. `Cumu1usLinux!` is allowed for switches;
      unused LDAP credentials can be left unchanged.
- [ ] Ran `make secrets ARCH=<arch> [SITE=<site>]` and addressed any rejected
      values for active services. Status-page credentials must be dedicated.
- [ ] Ran `ansible-vault encrypt output/<arch>/<site>/inventory/group_vars/all/secrets.yml`
      (or kept the file outside version control).
- [ ] No `-v` flags, `ANSIBLE_VERBOSITY` or `ANSIBLE_LOG_PATH` are set, and captured output is stored as sensitive ([Ansible output and logs are sensitive](#ansible-output-and-logs-are-sensitive)).
- [ ] Rotated NGC API key within the last 90 days (`make air-setup`, select `[2] api_key`).
- [ ] Confirmed no untrusted local users are logged in to the switches during `make push-switch-configs`, which still puts the switch password in process arguments there (see [Known Operational Risks](#known-operational-risks)).

### On compromise

If you believe any credential has been exposed:

1. Rotate the affected credential at its source (NGC portal, LDAP, IPMI/BMC, etc.).
2. Re-run `make air-setup` and/or re-encrypt `secrets.yml`.
3. Redeploy affected switches — ZTP will pull the new password and apply it on next boot.

## Supported Versions

Security fixes are applied to `main` and to the most recent tagged
release. Older releases are not patched — please upgrade.
