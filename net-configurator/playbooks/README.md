<!-- SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

# Playbooks Directory

This directory contains Ansible playbooks for ERA network automation.

## Active Playbooks

### Switch Configuration

#### `generate-cli-configs.yml` — Generate Switch Configs

**Purpose**: Generate NVUE CLI configurations for all switches
**What it does**:
- Renders Jinja2 templates with inventory variables
- Generates `.sh` files with NVUE CLI commands
- Outputs to `output/<arch>/<site>/configs/`

**Usage**:
```bash
# Via Makefile (recommended — runs full pipeline: Excel → inventory → configs → topology)
make generate ARCH=2-8-5-200

# Direct execution (configs only, requires inventory to already exist)
ansible-playbook playbooks/generate-cli-configs.yml \
  -i output/2-8-5-200/default/inventory/hosts \
  -e "config_output_dir=../output/2-8-5-200/default/configs"
```

---

#### `setup-ztp-server.yml` — ZTP Server Setup

**Purpose**: Set up ZTP server for automatic switch provisioning
**What it does**:
- Installs nginx web server
- Configures dnsmasq (DHCP + DNS)
- Generates unified ZTP script (`ztp.sh`)
- Copies CLI switch configurations to `/var/www/ztp/configs/`
- Configures DHCP with hostname-based IP assignment
- Creates ZTP status web page

**Usage**:
```bash
make ztp-setup ARCH=2-8-5-200     # Initial setup
make ztp-update ARCH=2-8-5-200    # Update configs after changes
```

---

#### `setup-oob-server.yml` — OOB Server Setup

**Purpose**: Configure OOB server as gateway/router for management networks
**What it does**:
- Enables IP forwarding
- Configures netplan for static IPs on OOB interfaces
- Sets up routing between isolated management subnets

**Usage**:
```bash
make oob-setup ARCH=2-8-5-200
```

---

#### `era-servers.yml` — Server Configuration

**Purpose**: Deploy configurations to compute, storage, and support servers
**What it does**:
- Configures network interfaces (bonds, VLANs)
- Sets up DNS, LLDP, and node-specific settings
- Optionally configures LDAP (with `--tags ldap`)

**Usage**:
```bash
make deploy-servers ARCH=2-8-5-200              # Direct SSH
make deploy-servers-via-jump ARCH=2-8-5-200   # Via the OOB jump host (for Air)
```

---

### Validation

#### `validate-ztp-direct.yml` — Validate ZTP on Switches

**Purpose**: SSH to switches directly and verify configuration was applied

```bash
make validate-ztp-direct ARCH=2-8-5-200
```

#### `validate-ztp.yml` — Validate ZTP via Server

**Purpose**: Test ZTP deployment by SSHing through the ZTP server

```bash
make validate-ztp ARCH=2-8-5-200
```

#### `validate-config.yml` — Compare Running vs Generated Config

**Purpose**: Compare running switch config against generated config via ZTP server

```bash
make validate-config ARCH=2-8-5-200
```

#### `validate-switch-health.yml` — Switch Operational Health

**Purpose**: Tier-1 switch health — clean config apply + BGP sessions Established + EVPN ES/VNI + interface state, in one per-switch SSH session (also runs as phase 4 of `validate-all`)

```bash
make validate-switch-health ARCH=2-8-5-200
```

#### `validate-oob-bgp.yml` — OOB↔CSL BGP Check

**Purpose**: Gating check that every OOB-switch BGP neighbor is Established (L3 OOB only; N/A otherwise). Runs as part of `validate-ztp`.

```bash
make validate-oob-bgp ARCH=2-8-5-200
```

#### `validate-servers.yml` — Validate Server Config

**Purpose**: Verify server bonds, VLANs, LLDP, gateway/internet connectivity via the jump host

```bash
make validate-servers ARCH=2-8-5-200
```

#### `validate-lldp.yml` — LLDP Neighbours vs Wire Map

**Purpose**: Cabling check on its own, with fresh LLDP data every run.
`lldp_links=hosts` reads `lldpctl` on every server (switch-to-host);
`lldp_links=switches` reads `nv` LLDP on every switch (switch-to-switch,
no servers needed). Same comparison as `validate-servers`
(`tasks/lldp-wiremap-check.yml`).

```bash
make validate-lldp-hosts ARCH=2-8-5-200
make validate-lldp-switches ARCH=2-8-5-200            # Air or physical from the workbook's Deploy in Air
make validate-lldp-switches ARCH=2-8-5-200 on_air=no   # override: physical expectations (ON_AIR=0/1, any case)
```

#### `validate-ping-matrix.yml` — Server-to-Server Ping Matrix

**Purpose**: Full server-to-server ping matrix across all VLANs

```bash
make validate-ping-matrix ARCH=2-8-5-200
```

Exits non-zero if any server did not report (results could not be fetched
from the jump, or the server never finished its script) or if any same-VRF
ping failed / any cross-VRF ping unexpectedly passed. Results are collected
from the jump in batches of `collect_batch_size` (default 32, a play var)
concurrent SSH sessions, so a large arch cannot starve the tail of the loop.

#### `push-switch-configs.yml` — Push Configs to Switches

**Purpose**: Push and apply generated NVUE CLI configs to core and OOB switches.

If `switch_ansible_password` already works, the playbook skips the
password-change step and does copy / run generated CLI / stage
`nv set system aaa user … password` (last) / `nv config apply` / confirm.
The stage is skipped only when a check as root confirms that `/etc/shadow`
already verifies the password (checked with the password on stdin; ADR-0078
D7d): NVUE refuses to re-stage the current password. Every other outcome,
including a check that cannot run, stages it, and then the password is in
the switch's argv while that `nv set` runs.

If it does not (brand-new Cumulus `cumulus`, or an expired first-login
password), it completes that forced change from
`switch_bootstrap_password` (default `cumulus`) to
`switch_ansible_password`, then continues. Requires `pexpect` and
`sshpass` on the controller.

```bash
make push-switch-configs ARCH=2-8-5-200
```

#### `ext-storage-node-shell.yml` — Root Shell on an Ext-Storage Node

**Purpose**: Run one remediation script as root on an ext-storage node through
the Air jump. Called by `scripts/fix-ext-storage-frr.py`, not directly. The
node password reaches the jump on module stdin in a `no_log` task (ADR-0145);
a second task prints the node's output base64-wrapped for the script.

```bash
make fix-ext-storage ARCH=2-8-5-200
```

---

### LDAP

#### `restart-ldap-switches.yml` — Restart LDAP via OOB

```bash
make restart-ldap ARCH=2-8-5-200
```

#### `restart-ldap-switches-direct.yml` — Restart LDAP Direct SSH

```bash
make restart-ldap-direct ARCH=2-8-5-200
```

---

### Status Page & Reports

#### `setup-status-page.yml` — Status / Report Page

**Purpose**: Stand up the HTTP status + validation-report page (basic-auth from `status_page_username`/`status_page_password`) when `status_page_enabled=Yes`. Invoked automatically by the deploy pipeline; not a standalone Make target.

#### `upload-reports.yml` — Upload Validation Reports

**Purpose**: Publish the `validate-all` reports to `/reports/` on the status page. Invoked by the validation pipeline when the status page is enabled.

---

## Deployment Workflows

### Option 1: ZTP-Based Deployment (Recommended)

Automatic switch provisioning when switches first boot:

```bash
# 1. Import filled Excel (sets context automatically)
make import EXCEL=my-config.xlsx

# 2. Full deployment (OOB setup → Excel parse → config gen → ZTP server)
make switch-ztp-deploy
```

**How ZTP works**:
1. Switch boots and requests DHCP
2. dnsmasq assigns IP based on MAC address and provides hostname
3. Switch downloads unified `ztp.sh` script (DHCP option 239)
4. Script auto-detects hostname and downloads switch-specific config
5. Configuration is applied automatically

---

### Option 2: Manual Configuration Apply

For existing configured switches or manual control:

On NVIDIA Air (Cumulus VX), change `nv set router bfd offload enabled` to
`nv set router bfd offload disabled` in the copied file first: VX has no BFD
offload and rejects the whole apply (ADR-0170). The other paths do this for you.

```bash
# 1. Generate configurations
make generate ARCH=2-8-5-200

# 2. Copy config to switch, created owner-only (it can hold the LDAP bind password)
ssh cumulus@core-01 'umask 077; cat > core-01-config.sh' \
  < output/2-8-5-200/default/configs/core-01-config.sh

# 3. SSH to switch, apply, and remove the copy
ssh cumulus@core-01
bash core-01-config.sh; rm -f core-01-config.sh
```

---

### Option 3: Update Existing ZTP Server

After making configuration changes:

```bash
make ztp-update ARCH=2-8-5-200
```

---

## Playbook Summary

| Playbook | Purpose | Makefile Target |
|----------|---------|-----------------|
| `generate-cli-configs.yml` | Generate NVUE CLI configs | `make generate` |
| `setup-ztp-server.yml` | Configure ZTP server | `make ztp-setup` |
| `setup-oob-server.yml` | Configure OOB gateway | `make oob-setup` |
| `era-servers.yml` | Deploy server configs | `make deploy-servers` |
| `validate-ztp-direct.yml` | Validate switch configs | `make validate-ztp-direct` |
| `validate-ztp.yml` | Validate via ZTP server | `make validate-ztp` |
| `validate-config.yml` | Compare running vs generated config | `make validate-config` |
| `validate-switch-health.yml` | Switch operational health (apply/BGP/EVPN/interfaces) | `make validate-switch-health` |
| `validate-oob-bgp.yml` | OOB↔CSL BGP Established check | `make validate-oob-bgp` |
| `validate-servers.yml` | Server bonds/VLANs/LLDP/connectivity | `make validate-servers` |
| `validate-lldp.yml` | LLDP neighbours vs Wire Map (switch-to-host / switch-to-switch) | `make validate-lldp-hosts` / `make validate-lldp-switches` |
| `validate-ping-matrix.yml` | Server-to-server ping matrix | `make validate-ping-matrix` |
| `push-switch-configs.yml` | Push NVUE configs to switches (bootstraps factory/expired password if needed) | `make push-switch-configs` |
| `ext-storage-node-shell.yml` | Root shell on an ext-storage node via the jump (called by `fix-ext-storage-frr.py`) | `make fix-ext-storage` |
| `restart-ldap-switches.yml` | Restart LDAP (via OOB) | `make restart-ldap` |
| `restart-ldap-switches-direct.yml` | Restart LDAP (direct) | `make restart-ldap-direct` |
| `setup-status-page.yml` | Status / validation-report page | *(pipeline)* |
| `upload-reports.yml` | Publish reports to the status page | *(pipeline)* |

---

## Related Documentation

- [Air Deployment Guide](../docs/AIR_DEPLOYMENT_GUIDE.md)
- [ZTP Setup Guide](../docs/MULTI_INTERFACE_ZTP.md)
- [ZTP Validation](../docs/ZTP_VALIDATION.md)
- [Main README](../README.md)
