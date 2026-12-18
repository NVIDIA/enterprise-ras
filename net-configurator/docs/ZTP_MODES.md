<!-- SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

# ZTP Modes: DHCP vs Static IP

> **Note:** The workbook has no ZTP-mode field. `make generate` sets each
> switch's generated `ip_assignment_mode` from the Deployment sheet's
> `deploy_in_air` row; see [What Deploy in Air generates](#what-deploy-in-air-generates).
> This document is a reference for the generated modes and for troubleshooting.

Two things in this document have similar names but are separate:

- **DHCP during ZTP bootstrap:** a factory-fresh switch, in Air or physical,
  requests an address over DHCP and receives the ZTP script URL (option 239)
  from the ZTP server.
- **The generated `ip_assignment_mode` field** in each switch's `host_vars`:
  `dhcp` for an Air site, `static` for a physical site. A physical switch
  generated as `static` still bootstraps over DHCP when its Switch Data row has
  a ZTP MAC Address (see [DHCP Server Configuration](#dhcp-server-configuration-1)).

## Table of Contents

- [What Deploy in Air generates](#what-deploy-in-air-generates)
- [Overview](#overview)
- [DHCP Mode (Automatic)](#dhcp-mode-automatic)
- [Static IP Mode (Manual)](#static-ip-mode-manual)
- [Configuration](#configuration)
- [Manual ZTP Execution](#manual-ztp-execution)
- [Troubleshooting](#troubleshooting)

---

## What Deploy in Air generates

`deploy_in_air` (Deployment sheet) sets the mode for every switch in the site.
There is no per-switch mode and no mixed mode.

| `deploy_in_air` | Generated `ip_assignment_mode` | Switch `ansible_host` | Switch `mac_address` |
|---|---|---|---|
| `Yes` (default) | `dhcp` | auto-assigned air-mgmt IP | generated from the switch name, matching the Air topology |
| `No` | `static` | Switch Data mgmt IP | Switch Data **ZTP MAC Address** (none when blank) |

### Do not hand-edit `ip_assignment_mode`

- **`make generate` overwrites hand edits.** It rewrites every switch's
  `host_vars` file and the generated inventory from the workbook. The only
  exception is the `ztp_interfaces` renames described under
  [Physical ZTP](#physical-ztp).
- **`dhcp` on a physical switch can disable BFD offload.** The delivery paths
  (`push-switch-configs`, the ZTP server and the status page setup) treat
  `dhcp` as Air (Cumulus VX). For any switch set to `dhcp` they rewrite
  `nv set router bfd offload enabled` to `nv set router bfd offload disabled`.
  Core, CSL and CL configs carry that line, so a physical core, CSL or CL
  switch set to `dhcp` by hand can be delivered with BFD offload disabled.
  `validate-config` applies the same rewrite before it compares, so it does not
  report the difference.

## Overview

### DHCP Mode (Default)
- **Generated for**: every switch of an Air site (`deploy_in_air = Yes`, the default)
- **How it works**: Switch boots → DHCP assigns IP → DHCP option 239 provides ZTP script URL → Switch auto-executes script
- **Advantages**: Fully automated, no manual intervention needed
- **Requirements**: Switch MAC address in inventory (generated to match the Air topology)

### Static IP Mode
- **Generated for**: every switch of a physical site (`deploy_in_air = No`)
- **How it works**: The switch is managed at its Switch Data mgmt IP. With a ZTP MAC Address, a factory-fresh switch bootstraps over DHCP from a reservation at that IP. Without one, an admin triggers ZTP manually or pushes the configs.
- **Advantages**: Uses your own management addresses
- **Requirements**: Network connectivity to ZTP server

---

## DHCP Mode (Automatic)

### Prerequisites

1. **Switch MAC address** (physical or simulated)
2. **Network connectivity** to ZTP server
3. **DHCP enabled** on switch management interface

### Configuration

Import your Excel file and generate the inventory:

```bash
make import EXCEL=your-config.xlsx
make generate
```

With `deploy_in_air = Yes` (the default), the parser sets
`ip_assignment_mode: dhcp` and generates each switch's eth0 MAC from its name,
so it matches the VM in the Air topology.

> **Note:** The mode is not a workbook field. It follows `deploy_in_air`.

### Generated Configuration

The pipeline generates `output/<arch>/<site>/inventory/host_vars/{switch-name}.yml` with:

```yaml
ansible_host: "10.0.0.201"
hostname: "core-01"
mac_address: "44:38:39:00:01:01"
ip_assignment_mode: "dhcp"
# ... rest of config
```

### DHCP Server Configuration

The `dnsmasq` configuration will include:

```conf
# core-01 - static IP and hostname by MAC
dhcp-host=44:38:39:00:01:01,core-01,10.0.0.201,12h
# every switch on the interface gets the same ZTP script URL, served from
# that interface's own address (the ZTP server, not the OOB gateway)
dhcp-option=interface:eth1,239,http://10.0.0.100/scripts/ztp.sh
```

### Workflow

1. **Switch boots** with factory defaults
2. **DHCP request** sent from management interface
3. **ZTP server** recognizes MAC address
4. **IP assigned** (e.g., `10.0.0.201`) via DHCP
5. **DHCP option 239** provides ZTP script URL
6. **Switch downloads** and executes ZTP script
7. **Configuration applied** automatically

---

## Static IP Mode (Manual)

### Prerequisites

1. **Switch has static IP** pre-configured
2. **Network connectivity** to ZTP server
3. **SSH access** to switch (optional, for remote execution)

### Configuration

Set `deploy_in_air = No` in the Deployment sheet, give each switch its mgmt IP
in Switch Data, then import:

```bash
make import EXCEL=your-config.xlsx
make generate
```

> **Note:** `static` applies to every switch of a physical site. It cannot be
> set per switch in the workbook, and `make generate` overwrites an edit to
> `host_vars`.

### Generated Configuration

The pipeline generates `output/<arch>/<site>/inventory/host_vars/{switch-name}.yml` with:

```yaml
ansible_host: "10.0.0.201"  # Pre-configured static IP
hostname: "core-01"
ip_assignment_mode: "static"
mac_address: "48:b0:2d:aa:01:01"  # Switch Data ZTP MAC Address; omitted when blank
# ... rest of config
```

### DHCP Server Configuration

For static IP switches, `dnsmasq` provides DHCP information mode:

```conf
# Mode: Static IP (192.168.200.10)
# Reserved at its static IP so the switch can still ZTP from this server
dhcp-host=48:b0:2d:aa:01:01,core-01,192.168.200.10,12h
```

When the switch row has a MAC, dnsmasq **reserves** the switch's static IP for
that MAC, so a factory-fresh switch that DHCPs on boot gets its own management
IP plus the per-interface option 239 (`ztp.sh`) and provisions itself. The
switch keeps the same address after ZTP. Without a MAC there is no DHCP entry
and the switch must be provisioned manually (below).

> Earlier releases rendered `dhcp-host=<mac>,<hostname>,ignore` here, which
> made dnsmasq refuse the switch outright, so a real switch could not ZTP.

### Physical ZTP

Physical (`deploy_in_air = No`) ZTP is supported in nc-v8. A physical site is
generated in static mode with real addresses:

| Generated | Physical site (`deploy_in_air = No`) | Air site (default) |
|-----------|--------------------------------------|--------------------|
| Switch `ansible_host` | Switch Data mgmt IP | auto-assigned air-mgmt IP |
| Switch `mac_address` | Switch Data **ZTP MAC Address** (none when blank) | MAC the Air topology gives the VM |
| DHCP entry | `dhcp-host=<mac>,<hostname>,<mgmt-ip>,12h` | same form, air-mgmt IP |
| `ztp_interfaces` | one per OOB VLAN subnet, starting at `eth1`; your renames are kept | `eth1` air-mgmt (`172.20.0.0/24`) + OOB subnets (L2) |
| ZTP server address | L2: `dhcp-oob` slot · L3: the `ztp_server` slot (`<oob-subnet>+100`) | Air infra addresses |
| Infra hosts in inventory | L2: `dhcp-oob` · L3: `external-dhcp`, `utility` (your own servers) | plus `oob-server-01`, `external-conn`, Air_Only nodes |
| `air-connect.py` | not run | run by `switch-ztp-deploy` |

Fill in the **ZTP MAC Address** column of Switch Data for every switch that
should ZTP, give each switch a mgmt IP inside its OOB VLAN subnet, and rename
the generated `ztp_interfaces` to your ZTP server's NICs (see
[ZTP_INTERFACE_CONFIGURATION.md](ZTP_INTERFACE_CONFIGURATION.md)); the
names are kept when the inventory is regenerated, including by
`switch-ztp-deploy`. The
server host_vars (`dhcp-oob`, or `external-dhcp` / `utility`) are generated
with `ansible_host: CHANGE_ME`: set them to your ZTP server and jump host. Then run
`make switch-ztp-deploy` and, once the switches are up, `make validate-ztp-direct`.
`switch-ztp-deploy` stops before Step 1, naming each of those files, while
any of them still has `CHANGE_ME`.

On a physical ZTP server, `setup-ztp-server` keeps the server's own upstream
DNS resolvers. It reads them from `/run/systemd/resolve/resolv.conf` or
`/etc/resolv.conf`, writes them to `/etc/resolv.conf` after
`nameserver 127.0.0.1` and uses them as dnsmasq's `server=` upstreams.

To choose them yourself, put them in
`output/<arch>/<site>/inventory/group_vars/all/ztp_overrides.yml` (create it):

```yaml
---
ztp_upstream_dns:
  - 10.20.30.53
  - 2001:db8::53
```

Generation never writes `inventory/group_vars/all/ztp_overrides.yml`, so it
survives `make generate` and Step 1 of `make switch-ztp-deploy`. Do not put
`ztp_upstream_dns` in `group_vars/all/main.yml`: that file is regenerated and
the value is lost. Ansible loads the files in `group_vars/all/` in name order,
so `ztp_overrides.yml` wins over `main.yml` and `secrets.yml`.

The play checks the resolvers before it stops, disables or reconfigures any
service, and stops with nothing changed when:
- `ztp_upstream_dns` is not a non-empty list of IPv4/IPv6 addresses
  (e.g. a bare string, a hostname, a CIDR or `2001:::53`);
- the server has no non-loopback resolver and `ztp_upstream_dns` is not set;
- the server uses split DNS: `resolvectl` sends some domains to different
  servers than others. dnsmasq would forward every name to every server, so
  set `ztp_upstream_dns` in `ztp_overrides.yml` instead.

A server already set up by an earlier release has 8.8.8.8 / 8.8.4.4 in
`/etc/resolv.conf`, and a re-run keeps them unless `ztp_upstream_dns` is set.
Air sites keep 8.8.8.8 / 8.8.4.4. The DNS servers handed to switches over DHCP
(option 6) are unchanged.

`setup-ztp-server` creates a local account on the ZTP server (default
`netadmin`) and publishes its SSH public key at `/ztp_server_key.pub`. To use a
different account, set `ztp_server_user: <name>` in the inventory's
`group_vars/all/` or pass `-e ztp_server_user=<name>`; the name must be a valid
Linux user name (`[a-z_][a-z0-9_-]`, at most 32 characters).

> **Not verified on hardware.** The generated inventory and the rendered
> dnsmasq configuration are covered by automated tests; no physical switch was
> available to run a real ZTP boot against this release.

### Workflow

Without a ZTP MAC Address (manual provisioning):

1. **Switch boots** with static IP already configured
2. **Admin decides** when to apply configuration
3. **Manual ZTP triggered** (see methods below)
4. **Configuration downloaded** from ZTP server
5. **Configuration applied** by switch

---

## Manual ZTP Execution

For switches with static IPs, you have multiple options to trigger ZTP:

### Option 1: Helper Script (Recommended)

The ZTP server includes a helper script at `/opt/ztp/manual-ztp.sh`:

```bash
# On ZTP server
/opt/ztp/manual-ztp.sh core-01 192.168.200.1
```

This script will:
- Check that `/var/www/ztp/scripts/ztp.sh` and `/var/www/ztp/configs/<switch>-config.sh` exist
- Display manual execution options
- Optionally SSH to the switch and run ZTP. The second argument is the ZTP
  server address as the switch reaches it (the switch fetches the URL); without
  it the helper only prints the options. It asks for the switch password
  (`switch_ansible_password` from `secrets.yml`) without echo, or uses
  `SSHPASS` if it is already exported, and passes it with `sshpass -e`, so the
  password never appears in the process list.

### Option 2: Direct Execution on Switch

SSH to the switch and run:

```bash
# SSH to switch
ssh cumulus@core-01

# Download and execute ZTP script
# (every switch runs the same ztp.sh; it fetches configs/<hostname>-config.sh, with
# <hostname> from the switch's DHCP lease, and stops if there is no lease; for a
# static management address use push-switch-configs)
curl http://192.168.200.1/scripts/ztp.sh | sudo bash

# OR download first, then execute
wget http://192.168.200.1/scripts/ztp.sh
sudo bash ztp.sh
```

### Option 3: Cumulus ZTP Command

Use the built-in Cumulus ZTP command:

```bash
# On switch
sudo /usr/lib/cumulus/ztp -v -r http://192.168.200.1/scripts/ztp.sh
```

### Option 4: Remote Execution from ZTP Server

Use `sshpass` to execute remotely:

```bash
# Install sshpass if not present
sudo apt install sshpass

# Execute ZTP on remote switch
# Enter switch_ansible_password from secrets.yml (no echo). sshpass -e reads
# it from SSHPASS, so it never appears in the process list.
read -rs SSHPASS && export SSHPASS
sshpass -e ssh cumulus@core-01 \
  "curl http://192.168.200.1/scripts/ztp.sh | sudo bash"
```

---

## Configuration

### Changing the mode

Change `deploy_in_air` in the Deployment sheet and run `make generate`. The
change applies to every switch in the site. Do not edit `ip_assignment_mode`
in `host_vars`: `make generate` overwrites it, and a physical core, CSL or CL
switch set to `dhcp` can be delivered with BFD offload disabled (see
[Do not hand-edit `ip_assignment_mode`](#do-not-hand-edit-ip_assignment_mode)).

### Generated host_vars example

A generated `output/<arch>/<site>/inventory/host_vars/{switch}.yml` looks like
this. Regenerate it instead of editing it:

```yaml
---
ansible_host: "10.0.0.201"
hostname: "core-01"
mac_address: "44:38:39:00:01:01"  # generated in Air; Switch Data ZTP MAC Address on a physical site
ip_assignment_mode: "dhcp"         # "static" when deploy_in_air = No

# Rest of switch configuration...
post_login_message: |
  #####################################################################################
  #                  You are successfully logged in to: core-01                     #
  #####################################################################################

lo_ip: "172.16.176.11/32"
router_id: "172.16.176.11"
# ... more config ...
```

---

## Troubleshooting

### DHCP Mode Issues

**Problem**: Switch not getting IP from DHCP

**Solutions**:
1. Check MAC address is correct in inventory
   ```bash
   # On switch
   ip link show eth0
   ```
2. Check dnsmasq is running
   ```bash
   # On ZTP server
   sudo systemctl status dnsmasq
   sudo journalctl -u dnsmasq -f
   ```
3. Check DHCP range and interface
   ```bash
   # On ZTP server
   cat /etc/dnsmasq.conf | grep -E 'dhcp-range|interface'
   ```
4. Test DHCP manually
   ```bash
   # On switch
   sudo dhclient -v eth0
   ```

**Problem**: Switch gets IP but doesn't run ZTP

**Solutions**:
1. Check DHCP option 239 is configured
   ```bash
   # On ZTP server
   cat /etc/dnsmasq.d/ztp.conf | grep -A2 "core-01"
   ```
2. Check ZTP script exists
   ```bash
   # On ZTP server
   ls -la /var/www/ztp/scripts/ztp.sh /var/www/ztp/configs/core-01-config.sh
   ```
3. Test ZTP script manually
   ```bash
   # On switch
   curl http://192.168.200.1/scripts/ztp.sh
   ```

### Static Mode Issues

**Problem**: Cannot reach ZTP server

**Solutions**:
1. Verify network connectivity
   ```bash
   # On switch
   ping 192.168.200.1
   curl http://192.168.200.1/
   ```
2. Check firewall rules
   ```bash
   # On ZTP server
   sudo iptables -L -n
   sudo ufw status
   ```
3. Check nginx is running
   ```bash
   # On ZTP server
   sudo systemctl status nginx
   ```

**Problem**: ZTP script fails

**Solutions**:
1. Download and inspect script
   ```bash
   # On switch
   curl --fail --show-error http://192.168.200.1/scripts/ztp.sh -o /tmp/ztp.sh && bash -n /tmp/ztp.sh  # syntax check only
   ```
   Do not run it to debug: it provisions the switch.
2. Check the configuration script exists (the ZTP server serves
   `configs/<hostname>-config.sh`)
   ```bash
   # Test from switch
   curl --fail --show-error http://192.168.200.1/configs/core-01-config.sh -o /tmp/core-01-config.sh
   ```
   `--fail` makes a missing file (HTTP 404) an error instead of saving the
   error page as the script.
3. If the download succeeded, check its shell syntax
   ```bash
   # On switch
   bash -n /tmp/core-01-config.sh
   ```

### General Debugging

**Check ZTP status page** (only with `status_page_enabled: Yes`; when it is off, `/` returns 404 and only the ZTP endpoints are served):
```bash
curl -u era http://192.168.200.1/
# Or open in browser: http://192.168.200.1/
```

**View dnsmasq logs**:
```bash
# On ZTP server
sudo journalctl -u dnsmasq -f
```

**Enable dnsmasq query logging**:
```bash
# On ZTP server
sudo vim /etc/dnsmasq.conf
# Uncomment: log-queries
sudo systemctl restart dnsmasq
```

**Check switch ZTP status**:
```bash
# On switch
ls -la /var/lib/cumulus/ztp-complete
cat /var/lib/cumulus/ztp-complete
```

---

## Best Practices

1. **Set `deploy_in_air = Yes`** (generated `dhcp`) for NVIDIA Air simulations.

2. **Set `deploy_in_air = No`** (generated `static`) for physical switches. Fill
   in each switch's ZTP MAC Address so it can bootstrap over DHCP from its
   reservation; without one, provision it manually.

3. **Regenerate instead of editing** `ip_assignment_mode` in `host_vars`.

4. **Always test** in a lab environment before production deployment

5. **Keep backups** of switch configurations before applying ZTP

---

## See Also

- [Multi-Interface ZTP Setup](./MULTI_INTERFACE_ZTP.md)
- [ZTP MAC Addresses Guide](./ZTP_MAC_ADDRESSES.md)
- [ZTP Validation](./ZTP_VALIDATION.md)

