<!-- SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

# NVUE Version Compatibility

## Current Target: Cumulus Linux 5.19.0

Templates in this release target **Cumulus Linux 5.15 and later**. The shipped
workbooks pin **5.19.0** (Air image `cumulus-vx-5.19.0`) for every switch
function (core, oob, csl, gsl). On Air that image reports the version string
5.19.0.0089; ERA tracks it as 5.19.0. ERA adopts one 5.19 feature:

**Skip re-export of VRF-leaked EVPN routes.** On a switch whose role targets
5.19 or later, every VRF that imports routes from another VRF and exports to
EVPN (EXIT, INBAND and OOB on core, CSL and CL) gets
`nv set vrf <V> router bgp address-family ipv4-unicast route-export to-evpn skip-evpn-imported enabled`.
The switch then no longer re-advertises, as its own type-5 routes, leaked routes
whose source it learned from EVPN. Leaked routes from any other source, such as
connected routes or the default route from its own edge peers, are still
advertised. The command does not exist on 5.18, so it is not rendered
for a role that targets an earlier version. L3 VXLAN device mode is off by
default and not emitted.

The workbook's Cumulus version decides whether the line is generated; nothing
checks the image a switch is running. Re-applying an older config does not
remove the setting. To roll it back on a 5.19 switch:

1. **Take exclusive NVUE configuration ownership of the switch.** Pause
   configuration automation and keep every other operator and job from
   changing the NVUE configuration from the first `nv config diff` in step 2
   through `nv config apply` and any required `nv config save` in step 5.
   A change staged in between would be committed with the rollback.
2. **Start only with no unrelated pending changes.** `nv config apply` commits
   everything pending, so `nv config diff` must show nothing before you begin.
   If it shows any change, it belongs to someone else: stop and coordinate with
   its owner.
3. **Stage the rollback** in each affected VRF (EXIT, INBAND and OOB where they
   render it); OOB is the example here:

   ```bash
   nv unset vrf OOB router bgp address-family ipv4-unicast route-export to-evpn skip-evpn-imported
   ```
4. **Inspect the diff.** `nv config diff` must contain only the
   `skip-evpn-imported` removals you staged.
5. **Apply** only then:

   ```bash
   nv config apply
   nv config save     # only if auto-save is off
   ```

Restoring an earlier NVUE revision also works, but it reverts every other change
made since.

**Air checks for skip-evpn-imported (5.19.0).** Three cells passed the
integrated checks: `2-4-3-200` with DHCP ZTP, `2-8-9-800`, and `2-8-9-400-SP`
largescale (197 nodes). On one core, CSL or CL switch per cell, turning the
setting off added exactly the EVPN-learned leaked prefixes to its type-5 routes,
and turning it back on withdrew them; connected, edge and native prefixes stayed
advertised. In the largescale cell, a receiving CL switch accepted 173 of the 178
re-advertised prefixes: BGP loop prevention rejected the other 5, which another
CL switch received. Two more cells (`2-4-3-200` core, `2-4-5-800` CSL) took all
five edge uplinks of one switch down. Observed while the uplinks were down: OOB
and INBAND default routes stayed installed, and probes through the peer
succeeded. The CSL cell observed 2 of its 4 OOB switches (`oob-switch-01/02`). Reconvergence time
after the uplinks came back was not measured. Physical switches, RDMA and
storage I/O were not tested.

**BFD offload.** The generated config keeps `nv set router bfd offload enabled`
for physical switches; 5.19 maps it to `offload-mode kernel`. Cumulus VX has no
BFD offload driver and rejects that line, so the configuration delivered to
switches in NVIDIA Air (no-ZTP, ZTP and push-switch-configs) sets
`nv set router bfd offload disabled` instead and BFD runs in software. Only
that line changes; BFD state, profiles and timers are the same. `validate-config`
expects `disabled` on an Air switch and `enabled` on a physical switch.

**Default IPv6 control-plane ACL.** Cumulus Linux 5.19.0 adds a default IPv6
control-plane ACL, `acl-ipv6-default-whitelist`. ERA does not generate it.
`validate-config` recognises its lines on switches running 5.19.0 or later
instead of reporting them as extra; any other ACL rule or binding is still
reported.

**5.19.0 Air validation status:**

| Run | Result |
|---|---|
| No-ZTP, 2-8-9-800, a local authorized Air run (not a CI job) | PASS |
| No-ZTP, 11 release cells in CI: 10 of the 12 architectures at default size (2-2-1-NA and 2-8-1-NA not run), plus 2-8-9-800 L2 storage | 11/11 PASS |
| Deep DHCP ZTP, 2-4-3-200, first run | **FAIL.** The EVPN multihoming failover check did not run: both core switches reported themselves designated forwarder for the same Ethernet Segment. The check assumed one designated and one non-designated forwarder, which does not hold for Ethernet Segments that use LACP bypass. The check has since been fixed. |
| Deep DHCP ZTP, 2-4-3-200, CI rerun with the fixed check | **FAIL.** ZTP stopped at 3 of 5 switches before the failover check ran: the two core switches fetched the ZTP script, their configuration and the switch password, then kept retrying ZTP. The cause is not known. |
| Deep DHCP ZTP, 2-4-3-200, local reproduction of that rerun (a local authorized Air run) | **PASS.** ZTP reached 5 of 5 switches and all seven integrated checks passed on the second attempt. The cause of the CI failure is still not known. |
| EVPN multihoming failover, active-backup bond on an LACP-bypass Ethernet Segment (a paired local authorized Air experiment) | **PASS (functional).** Both ends of the active link were taken down. The server switched from eth1 to eth2 in 1.1 s and returned to eth1 in 1.1 s. Baseline, standby-path and post-recovery pings each passed 10/10. A continuous probe measured a 0.811 s failover gap and one 3.669 s failback gap. |
| Deep DHCP ZTP, 2-4-3-200, CI run with the fixed check | **PASS.** All 5 switches completed ZTP and validate-all passed on the first attempt. The failover check passed, with the designated forwarder reported not applicable for LACP bypass; validate-config, validate-servers and the ping matrix passed. Three supplementary checks that connect directly from the controller cannot reach an Air simulation; they fail in Air and do not gate the run. |

The no-ZTP runs tested the 5.19.0 uprev before the LDAP anonymous-bind change
was merged with it; those cells have not yet run on the combined code. The
last deep ZTP run includes it.

**DHCP ZTP on 5.19.0 in Air.** The last deep ZTP run passed. One earlier CI
run stopped before every switch completed ZTP, for a reason that is not known;
it did not reproduce. ZTP mode on 5.19.0 has run in Air on 2-4-3-200 only.

**Failover timing.** Transition times and ping reply gaps are reported as
measurements; their duration does not affect the verdict. In NVIDIA Air,
taking down only the switch port does not drop the server's carrier, so the Air
test takes down both ends of the active link. Failover timing on physical
switches is not verified.

The 5.19.0 release cells above are at default size; the targeted
skip-evpn-imported checks above add one largescale cell. The newest complete
Air campaign is the 5.18.3 one below.
The October 7–9, 2026 end-to-end Air campaign passed **48 final runs on
5.18.3**: all eight architectures, including `2-8-5-400`, at default and
largescale, in NOZTP, DHCP ZTP and switches-only modes. The 32 full-server
runs also passed all-rail connectivity checks. This covers the shipped L3 OOB
workbooks, not every optional feature combination or physical hardware; see
[ARCH_SUPPORT_MATRIX](ARCH_SUPPORT_MATRIX.md) for scope and limitations.
NVUE underwent significant structural changes in 5.15. Configs generated by these
templates will **not work** on Cumulus Linux 5.14 and earlier. Nothing checks this
floor — `make validate-excel` does not reject a lower `cumulus_version` — so
confirm the version yourself.

## Breaking Changes: 5.14 → 5.15+

Reference: [New and Changed NVUE Commands | Cumulus Linux 5.15](https://docs.nvidia.com/networking-ethernet-software/cumulus-linux-515/Whats-New/New-and-Changed-NVUE-Commands/)

### 1. Feature Toggles: `enable on|off` → `state enabled|disabled`

Nearly every feature enable/disable command changed from `enable on` / `enable off`
to `state enabled` / `state disabled`.

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set evpn enable on` | `nv set evpn state enabled` | core |
| `nv set evpn multihoming enable on` | `nv set evpn multihoming state enabled` | core |
| `nv set interface <id> evpn multihoming segment enable on` | `... segment state enabled` | core |
| `nv set interface <id> evpn multihoming uplink on` | `... uplink enabled` | core |
| `nv set interface <id> bond lacp-bypass on` | `... lacp-bypass enabled` | core |
| `nv set nve vxlan enable on` | `nv set nve vxlan state enabled` | core |
| `nv set nve vxlan flooding enable on` | `... flooding state enabled` | core |
| `nv set router bgp enable on` | `nv set router bgp state enabled` | core |
| `nv set router vrr enable on` | `nv set router vrr state enabled` | core |
| `nv set qos roce enable on` | `nv set qos roce state enabled` | core |
| `nv set system telemetry enable on` | `nv set system telemetry state enabled` | core |
| `nv set system wjh enable on` | `nv set system wjh state enabled` | core, oob |
| `nv set vrf <id> evpn enable on` | `... evpn state enabled` | core |
| `nv set vrf <id> router bgp enable on` | `... bgp state enabled` | core |
| `nv set vrf <id> router bgp address-family <af> enable on` | `... <af> state enabled` | core |
| `nv set vrf <id> router bgp address-family ipv4-unicast redistribute connected enable on` | `... redistribute connected state enabled` | core |
| `nv set vrf <id> router bgp address-family ipv4-unicast route-export to-evpn enable on` | `... route-export to-evpn state enabled` | core |
| `nv set vrf <id> router bgp address-family ipv4-unicast route-import from-vrf enable on` | `... route-import from-vrf state enabled` | core |
| `nv set vrf <id> router bgp peer-group <pg> address-family <af> enable on` | `... <af> state enabled` | core |
| `nv set vrf <id> router bgp peer-group <pg> bfd enable on` | `... bfd state enabled` | core |
| `nv set interface <id> qos pfc-watchdog state enable` | Unchanged (`enable`/`disable`, NOT `enabled`/`disabled`) | core |

### 2. IP Namespace Split: `ip` → `ipv4` / `ipv6`

Interface-level IP commands moved under explicit `ipv4` or `ipv6` namespaces.

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set interface <id> ip address <prefix>` | `nv set interface <id> ipv4 address <prefix>` | core (lo, SVIs), oob (SVI) |
| `nv set interface <id> ip vrr address <prefix>` | `nv set interface <id> ipv4 vrr address <prefix>` | core |
| `nv set interface <id> ip vrr enable on` | `nv set interface <id> ipv4 vrr state enabled` | core |
| `nv set interface <id> ip vrr state up` | `nv set interface <id> ipv4 vrr vrr-state up` | core |
| `nv set interface <id> ip vrf <name>` | `nv set interface <id> vrf <name>` | core, oob |
| `nv set interface <id> ip gateway <ip>` | `nv set interface <id> ipv4 gateway <ip>` | (not currently used) |

**Exception**: `nv set vrf <id> loopback ip address` stays unchanged — the `ip` → `ipv4`
split only applies to interface-level commands.

### 3. Service Reorganization

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set service ntp <vrf> server <server>` | `nv set system ntp server <server>` | core, oob |
| `nv set service lldp` | `nv set system lldp` | (not currently used) |
| `nv set service dhcp-server <vrf>` | `nv set vrf <vrf> dhcp-server-v4` | (not currently used) |
| `nv set service dns <vrf> server` | `nv set system dns server` | (not currently used) |

### 3a. DHCP Relay Restructured (5.14+)

The DHCP relay model changed from `interface`/`server` to `server-group`/`downstream-interface`/`gateway-interface`.

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set service dhcp-relay <vrf> interface <iface>` | `nv set service dhcp-relay <vrf> downstream-interface <iface> server-group-name <sg>` | core |
| `nv set service dhcp-relay <vrf> server <ip>` | `nv set service dhcp-relay <vrf> server-group <sg> server <ip>` | core |
| (no equivalent) | `nv set service dhcp-relay <vrf> gateway-interface <iface>` | core |

### 3b. AAA Authentication Order

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set system aaa authentication-order 1 local` | `nv set system aaa authentication order local` | core |
| `nv set system aaa authentication-order 2 ldap` | `nv set system aaa authentication order local ldap` (space-separated list) | core |

### 3c. BFD Profile Requirement

In 5.15+, BFD on peer-groups requires a named profile instead of a direct enable/disable toggle.

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set vrf <id> router bgp peer-group <pg> bfd enable on` | `nv set router bfd profile default` + `nv set vrf <id> router bgp peer-group <pg> bfd profile default` | core |

A minimal `nv set router bfd profile default` with no parameters uses system defaults (detect-multiplier 3, intervals 300ms).

### 4. Other Changes

| Old (≤5.14) | New (5.15+) | Templates Affected |
|---|---|---|
| `nv set system timezone <tz>` | `nv set system date-time timezone <tz>` | core, oob |
| `nv set system reboot mode cold` | Removed (not supported in VX) | core |
| `nv set interface eth0 ip address dhcp` | Removed (default behavior in VX) | core |

### 5. Unchanged Commands

These commands use the same syntax in both old and new versions:

- `nv set bridge domain ...` (type, vlan, vni)
- `nv set vrf <id> loopback ip address ...`
- `nv set vrf <id> router bgp autonomous-system / router-id / rd`
- `nv set vrf <id> router bgp route-export / route-import`
- `nv set router bgp autonomous-system / router-id`
- `nv set router policy prefix-list / community-list / route-map`
- `nv set nve vxlan source address / decapsulation / encapsulation`
- `nv set nve vxlan flooding head-end-replication`
- `nv set qos traffic-pool ...`
- `nv set interface <id> link state up/down` (admin state, not feature toggle)
- `nv set interface <id> link breakout ...`
- `nv set interface <id> type swp/svi/bond/eth/loopback`
- `nv set interface <id> bridge domain ...`
- `nv set interface <id> bond member ...`
- `nv set interface <id> evpn multihoming segment local-id / mac-address`
- `nv set interface <id> telemetry histogram ...`
- `nv set system hostname / message / api state / config auto-save state / ssh-server state`

## Template Files

| Template | Path | Target Version |
|---|---|---|
| Core switch | `roles/core/templates/core_nvue_cli.j2` | 5.15+ |
| OOB switch | `roles/oob-switch/templates/oob_nvue_cli.j2` | 5.15+ |

The last complete Air campaign for the generated NVUE configs ran on Cumulus
Linux 5.18.3; the 5.19.0 status is in the table above. The templates use 5.15+
syntax; a campaign on one release does not validate every other release.
Configs are not compatible with 5.14 and earlier.
