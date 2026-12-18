<!-- SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

# net-configurator — Public Changelog

Public releases, newest first. Each section describes what changed for users since the previous public release.

## nc-v9.0.0 — 2026-12-18

### Upgrade impact: generated output changes for existing sites

Regenerating an existing site with nc-v9 can change its switch configuration. Diff the regenerated output against the deployed one before you deploy.

- **Password hardening is enabled on every switch.** Every generated switch config sets `nv set system security password-hardening state enabled`, `expiration 180` and `expiration-warning 15`. ZTP sets the switch password in the same apply as the configuration. `switch_password` and `switch_ansible_password` must now pass the Cumulus password-hardening rules: `SECRETS_PASSWORD_POLICY=placeholder` no longer relaxes them (it still relaxes `ldap_user_default_password`). A password that fails the rules does not become the switch password; the switch keeps the one it had, and later steps log in with the wrong one.
- **Leaking VRFs stop re-advertising EVPN-learned leaked routes (Cumulus Linux 5.19).** On core, CSL and CL switches whose role targets 5.19 or later, EXIT, INBAND and OOB gain `route-export to-evpn skip-evpn-imported enabled` (see Switch configuration below). The workbook's Cumulus version decides this; nothing checks the image a switch is running. Re-applying an older config does not remove the setting. To roll it back on a 5.19 switch, take exclusive NVUE configuration ownership of the switch, with configuration automation paused, from the first `nv config diff` below through `nv config apply` and any required `nv config save`: a change another operator or job stages in between would be committed with the rollback. Start only when `nv config diff` shows no pending changes; if it shows any, they belong to someone else, so stop and coordinate with their owner (`nv config apply` would commit them too). Then unset the setting in each affected VRF (EXIT, INBAND and OOB where they render it), for example `nv unset vrf OOB router bgp address-family ipv4-unicast route-export to-evpn skip-evpn-imported`, inspect `nv config diff` again, and run `nv config apply` only if it contains just those removals, plus `nv config save` if auto-save is off. Restoring an earlier NVUE revision also works, but it reverts every other change made since. The command does not exist on earlier images.
- **Physical OOB DHCP can use multiple free ranges on one subnet.** If the largest range is too small, the planner adds only the missing leases. Check each range against site IPAM and existing DHCP scopes before deployment. Air skips lease demand for physical-only links and still checks for address conflicts.
- **OOB VRF eBGP multipath is capped at 64.** OOB switches now render `nv set vrf OOB router bgp address-family ipv4-unicast multipaths ebgp 64` instead of 128, the SN2201 limit.
- **OOB switch SVI and eth0 order follows Switch Data rows.** OOB switches' SVI and Air eth0 addresses are assigned in Switch Data row order, not hostname order. A workbook whose OOB switch rows are not in hostname order gets different addresses; the shipped sites are unchanged.
- **Switch pairing, numbering, ASN groups and ESIs follow Function.** They come from each switch's Switch Data `Function`, and from the hostname only when `Function` is blank. A workbook with custom switch names can get different pairs, switch numbers, ASNs and ESIs; the shipped sites are unchanged.
- **Physical host DHCP reservations use the real management MAC.** For `deploy_in_air = No`, enter a unique, nonzero unicast `Mac Address` on each **Host Data** management row that needs a reservation. A blank MAC keeps the inventory IP and skips the reservation. Air continues to use generated MACs.
- **Whole-port inter-switch links are generated as `swpN`.** A `Breakout` 1 inter-switch link is now generated as the whole port (for example `swp62`), never as a sub-interface such as `swp62s0`.

### Breaking and model changes

- **2-8-9-800 is dual-plane only.** Its single-plane variant is retired. Migration: use the `2-8-9-400-SP` architecture, which generates the same workbook values that the variant did.
- **Every BlueField-3 DPU BMC is cabled as one OOB row.** A GPU node or support server with a BlueField-3 DPU has one more `OOB / IPMI` Wiremap row for the DPU's BMC, kept at `Display in Air = No`, which takes its address from the OOB DHCP pool. At SU4, 2-4-3-200, 2-4-5-400, 2-8-5-200, 2-8-5-400, 2-8-9-400-SP and 2-8-9-800 now expect 3 OOB switches, and 2-8-9-800 expects 4 at SU6. The OOB subnet is sized `/24`, `/23` or `/22` to hold its DHCP clients, which changes OOB addresses and prefix lists on the shipped largescale sites.

### New: Architecture support

- Added support for 2-2-3-400 (2 CPU / 2 GPU / 3 NIC / 400 Gbps per GPU), with default and largescale reference examples.
- Added the inference-only architectures 2-2-1-NA, 2-4-1-NA and 2-8-1-NA: a converged N/S pair with no East/West fabric, with default and largescale reference examples. Only 2-4-1-NA default (no-ZTP) has run in NVIDIA Air; the others are not tested in Air.

### New: Intake-form workbook

- New Wire Map `Port Disabled` column: `Yes` shuts down every populated endpoint port on the row, `No` or blank leaves it up. It is independent of `Network Profile`, which still describes the port's purpose. The Deployment `disabled_ports` row is deprecated: leave it blank. A value keeps its old limited effect in nc-v9 and draws a warning.
- New Deployment toggle `inference_only_enabled`: required as `Yes` on an NA architecture and rejected on every other architecture. With `Yes`, any East/West switch, GPU NIC Wiremap row or GPU VLAN is an error. Missing or blank means `No`.
- New Deployment toggle `storage_multihoming_enabled`. Missing, blank or `Yes` keeps each L2 storage server dual-homed on an EVPN multihoming bond, as before. `No` renders each storage link authored in the Wiremap as a plain port in the storage VLAN, with no bond and no ESI, so only the storage legs you author are configured.
- The shipped workbooks no longer carry the obsolete Deployment rows `disabled_ports`, `netq_ip` and `ztp_server`, or the `TELEMETRY` banner. Generated output is unchanged, and workbooks that still have the rows are accepted.
- The L2 storage trunk on the CSL pair renders the same, with its VLANs and `Auto-Negotiate`, whichever Wiremap side the switch is on. A reference L2-storage site ships as `input/2-8-9-800/l2-storage/2-8-9-800.xlsx` with its generated output; it sets `storage_multihoming_enabled` to `No` and has passed both ZTP and no-ZTP deployment in NVIDIA Air. That evidence covers deployment and configuration; storage I/O was not measured.

### Stricter validation: workbooks that nc-v8 accepted can now be rejected

Run `make validate-excel` on every existing workbook before you regenerate.

- A `Breakout` 1 (whole-port) Port Profile's `Lanes` and `Speed`, where filled in, must match a supported whole-port profile on every switch it is cabled to: fabric ports 400G or 800G with 8 lanes, SN2201 uplinks 100G with 4 lanes. A `Breakout` 1 `GPU Network` profile is rejected.
- Port Profiles that claim one physical switch port with different `Breakout` values are rejected.
- A Wire Map row that uses a whole port (swpN) now counts toward its breakout parent, so a port wired both whole and broken out is rejected, in either row order and also for disabled rows.
- A trunk profile (`Allowed VLANs` set) needs an untagged VLAN in `Untagged VLAN` or `Native/Access VLAN`. A VLAN cell that is not a whole number (for example `300.0`) is rejected.
- `Auto-Negotiate` must be blank, `enabled`, `disabled`, `on` or `off`.
- Server bonds are checked against the switch ports they are cabled to: a bond's members must be on different leaves that give them the same Ethernet Segment, and no other bond may use that segment. Storage legs are not checked when `storage_multihoming_enabled` is `No`.
- Wire Map host links are checked by endpoint role, with the host on either side: a link whose endpoints are both hosts, both switches on a host profile, or a host port written as a switch port (`swpN`) is rejected. A switch port reused by managed host links is an error in either orientation.
- The OOB DHCP pool must contain no static or reserved address and must hold all of the Wiremap's OOB DHCP clients.
- A config line that the switch rejects now fails ZTP, no-ZTP and push-switch-configs at that line. Previously the remaining lines could still be applied and the run reported success. validate-config now fails when a required generated line is missing from the running config.
- GPU VLAN numbers that give two GPU NICs of one host the same policy-routing table, or a routing table of 0, 253, 254, 255 or the CPU VLAN, are rejected; on physical sites a single-plane GPU VLAN is itself the table of every host with an addressed GPU NIC, so it cannot be a kernel table either. The error names the hosts, NICs, VLANs, gateways and table; tables are not renumbered. A single-plane GPU layout whose addressed GPU NICs (wired GPU interfaces that get an address) would render without a source-routing policy each is rejected too: in Air it needs a common `GPU` network row (a blank gateway falls back to the subnet's `.1`, as the generator does), and on physical hardware only one addressed GPU NIC per host is supported. `gpu_vlan_mode = single` with `gpu_rail*` network rows is now an error instead of a warning.
- A workbook with more than one OOB VLAN (multi-VLAN OOB) is rejected; this release does not support it. The site needs exactly one OOB VLAN and OOB subnet, the VLAN numbered 200 and used by every OOB switch, in L2 and L3 OOB, in NVIDIA Air and on physical sites.
- Only one Network Data row may be named `OOB` or `OOB/…`, and it must be the VRF OOB network; only one may be named `CPU` or `CPU/…`, and hosts with a bond0 address need it. Compute hosts need that CPU network, and the VRF OOB network must be named `OOB` or `OOB/…`. Previously a second `OOB/…` row silently replaced the OOB routes, a CPU network with another name left bond0 in table 300 with no gateway (or hid GPU table collisions), and an OOB network with another name gave hosts an off-subnet gateway.

### New: Switch configuration

- Cumulus Linux moves from 5.18.3 to 5.19.0 on every switch role and architecture. The NVIDIA Air image is cumulus-vx-5.19.0.
- **Switches no longer re-advertise VRF-leaked EVPN routes (Cumulus Linux 5.19).** On core, CSL and CL switches whose role targets 5.19 or later, the EXIT, INBAND and OOB VRFs, which import routes from each other and export to EVPN, set `route-export to-evpn skip-evpn-imported enabled`. A switch then no longer re-advertises, as its own type-5 routes, leaked routes whose source it learned from EVPN. Leaked routes from any other source, such as connected routes or the default route from its own edge peers, are still advertised. The line is not generated for a role that targets an earlier version, where the command does not exist.
- validate-config recognises the default IPv6 control-plane ACL (acl-ipv6-default-whitelist) that Cumulus Linux 5.19.0 adds, and no longer reports its lines as extra on switches running 5.19.0 or later. Any other ACL rule or binding is still reported.
- Switches in NVIDIA Air (Cumulus VX) now run BFD in software: the configuration delivered to them by no-ZTP, ZTP or push-switch-configs sets BFD offload to disabled. The generated configuration for physical switches is unchanged and keeps BFD offload enabled. BFD itself, its profiles and its timers are unchanged.

### New: Air / deployment tooling

- make validate-lldp-hosts and make validate-lldp-switches compare LLDP neighbours with the Wire Map: server NIC to switch port, and switch to switch from both ends. validate-servers also checks each server's LLDP neighbours against its Wire Map rows. validate-all now runs seven phases, ending with both LLDP checks; the LLDP phases always run, and validate-all exits non-zero at the end if any phase failed.
- Updated EVPN multihoming failover validation for active-backup server bonds. On Air, if both switches report LACP bypass for the same Ethernet Segment, the deep test takes down both ends of the active link so the server observes the fault. On physical switches, the test takes down the switch port. The validator checks that traffic moves to the standby member, forwarding recovers, and the affected links are restored. DF-election checks apply to segments outside bypass. In all modes, the validator reports transition times and ping reply gaps as measurements. Their duration does not affect the verdict.

### Fixed

Excel-driven generation & validation:

- The switch count in the header of the generated inventory (`inventory/hosts`) now includes CL switches. The 2-8-9-800, 2-4-5-800 and 2-8-9-400-SP largescale inventories under-reported their switches (for example 68 instead of 76). The hosts in the inventory were always complete, and nothing reads the header.
- In aggregate GPU mode, a host's GPU plane is now taken from its leaf switch's Function instead of the leaf hostname, so GPU leaves with custom names no longer leave hosts without GPU addresses. A plane that can't be resolved is an error.
- In aggregate GPU mode, a GPU leaf's SVI and VRR gateway addresses now come from its plane's Network Data row, including custom plane subnets and renamed GPU leaves.
- A Wire Map switch port marked Port Disabled is now shut down whatever its capitalisation.

Switch configuration:

- With LDAP in the management VRF, nslcd@mgmt is now the only nslcd serving user lookups on the switch. ZTP, no-ZTP and push-switch-configs leave nslcd.service disabled and stopped and nslcd@mgmt enabled and running, also after a reboot. Previously the default-VRF nslcd could take over lookups and LDAP users could not be resolved. Other LDAP configurations are unchanged.
- Cumulus Linux 5.19.0 fixes bug 5079383 (BGP assertion crash with EVPN symmetric IRB and VRF route leaking), which matched this design.

Air / deployment tooling:

- validate-ping-matrix and validate-servers now choose each server's VRFs by role, including Support servers.
- A cross-VRF isolation probe in validate-servers and validate-ping-matrix now counts as isolated only when ping itself reports no reply. An SSH failure, a timeout or a ping error is an ERROR and fails, instead of passing as isolation. validate-ping-matrix logs every probe.
- Physical ZTP deployment (switch-ztp-deploy) validates the workbook before it configures the OOB server or LDAP, and stops when LDAP setup fails. The ZTP server stops before changing anything when a switch has no generated config, a failed config copy is an error, and the new dnsmasq files are tested with `dnsmasq --test` before they replace the working ones, so a failed test leaves the previous files serving. `make ztp-setup` on a site that was never generated now fails instead of serving no configs. The ZTP server now copies and checks every switch config before it stops dnsmasq; if a later step fails, it puts back the previous switch configs and dnsmasq files and restarts dnsmasq, and it stops serving configs of switches removed from the inventory. switch-ztp-deploy sets up the ZTP server (Step 5) before the status page (Step 6), so a failed ZTP server step stops the deploy first; on the ZTP server host the status page no longer publishes the switch configs again, and where it does publish them (`NOZTP=1`, or a separate host) it publishes only a complete set and a failed copy fails the play instead of being ignored; and it takes LDAP on or off from the inventory Step 1 has just generated (and stops if that inventory is missing), not from an earlier run's. A failed run restores only the set it snapshotted itself, and dnsmasq is stopped and started inside that rollback; a failed stop is no longer ignored. The rollback covers every file the ZTP server step replaces (switch configs, dnsmasq files, `ztp.sh`, authorized keys, the nginx site and its links, the dashboard and `resolv.conf`), removes those that did not exist before, and restores whether dnsmasq, nginx and systemd-resolved were enabled and running; nginx restarts inside that rollback. Unchanged files are left alone; a file that cannot be put back is reported, the rest of the rollback still runs, and dnsmasq is not restarted on dnsmasq files that were not put back. An empty generated switch config stops the ZTP server step, and the status page, before anything is changed.
- When the ZTP server step fails after its snapshot, the rollback now stops dnsmasq before it puts back any file, so a new dnsmasq that had already started does not keep serving while its files are replaced. dnsmasq is restarted only when it was running before and all its files, the switch configs, `ztp.sh` and the switches' authorized keys were put back; otherwise it stays stopped. If that stop fails and dnsmasq will not be restarted, it is tried again once the files are put back; if it still fails, the report warns that dnsmasq may still be serving the rejected settings. The report says whether the files were put back in full or only in part and what state dnsmasq was left in, and it no longer says the service states were put back when stopping or restarting dnsmasq failed.
- No-ZTP deployment in NVIDIA Air stops before booting the switches when a switch config is missing or rejected, and names each affected switch. A failed `SERVER_CONFIG=1` server config upload fails the run instead of reporting success. Declining to deploy over an existing deployment, or no answer at that prompt, exits with status 4, so `make air-full-deploy` stops instead of continuing to switch deployment. The switches and servers that must be configured come from the topology, so a switch missing from the inventory, an empty switch config or a missing server inventory also stops the run, Every server the inventory declares gets its server config whatever its hostname; an undeclared topology server stops the run unless it is one of the generated infrastructure nodes (named exactly, not by prefix). An instruction counts only when Air's reply is an instruction record for the node it was sent to, with an id not already returned for that switch; the acknowledged instruction ids are listed per switch. With `NOZTP=1`, air-deploy, `make deploy`, `make deploy-exclude-servers` and switch-ztp-deploy no longer report the deployment as complete: they say the switch configs were submitted and the simulation booted, that the configs apply on first boot, and that `make validate-config` (or `make validate-all`) verifies they were applied; the commands they print keep `ARCH`, `SITE` and `NOZTP`. An explicit `SERVER_CONFIG=0`, in `make deploy` too and also when set in the environment, and `make deploy-exclude-servers`, keep server config off even with `NOZTP=1`, and `make deploy` then says server config is off. A primary jump host missing from the topology fails air-deploy with status 1 instead of reporting that its SSH endpoint was created. If Air cannot create a jump host's SSH endpoint, air-deploy fails with status 1 instead of reporting success, and every jump-host endpoint of the previous simulation, including `dhcp-edge`, is removed from the inventory as soon as the new simulation exists. `make deploy` and `make deploy-exclude-servers` now return air-deploy's failure or cancellation status instead of 0.
- The on/off flags `NOZTP`, `FORCE`, `AUTO_CONFIRM`, `SERVER_CONFIG`, `FIX` and `SWITCHES_ONLY` accept only `1` (on) and `0` or empty (off). `NOZTP=0` and `FORCE=0` now mean off; `FORCE=0` keeps the air-destroy confirmation. Any other value, such as `yes` or `true`, stops make with an error naming the flag. The rule also applies to exported environment variables: an exported `FIX=true` stops every target, including `make help`. A lowercase command-line flag (for example `force=0`) now overrides an exported uppercase one, also under `make -e`; values such as `0 0` are refused.

### Security

- Passwords stay out of process arguments on the host running the tool and on the jump host: every sshpass call uses `sshpass -e`, with `SSHPASS` only in the environment of the process that needs it. One exposure remains on the hosts being configured: the switch password on each switch during make push-switch-configs, unless it already verifies. See SECURITY.md.
- Switches now bind to LDAP anonymously, for user lookup only, and store no LDAP bind DN or bind secret. Every LDAP-enabled switch config also removes a bind DN and secret left by an earlier deployment, whether it is delivered by ZTP, no-ZTP or direct push (push-switch-configs). Users still authenticate by binding with their own password.
- The ZTP script served to switches no longer contains the switch password, so the copy of the script that Cumulus Linux keeps on the switch holds none. The switch fetches the password from the ZTP server and keeps it only in a root-only temporary file that is removed on exit.
- No-ZTP deployment in NVIDIA Air no longer leaves the switch password readable on the switch. The configuration and apply script are delivered as files into a directory readable only by root, are never traced by the shell or written to the system journal, and are removed once the configuration has been applied. If the apply fails, they stay in place so it can be retried.
- The ldap role keeps LDAP users' passwords off the command line: each reaches the task on stdin and is staged in a temporary file only its owner can read, which `slappasswd -T` reads; every task that holds one is `no_log`. `no_log` has known gaps (the ansible-core advisories below), so do not run with `-v` against real credentials.
- SECURITY.md now describes two ansible-core advisories that have no fix in any ansible-core release: CVE-2026-123036 (a task exception can print sensitive values despite no_log: true) and CVE-2026-115622 (a module's warn() or deprecate() message can do the same). It gives the assessment of the tool's no_log tasks, the remaining risk, and what operators should do: treat all Ansible output and logs as sensitive, keep Jinja expressions out of secrets.yml, and use Ansible Vault for deployment secrets.
- validate-config treats the output it collects from switches as data on the jump host; the jump host's shell no longer interprets it. A switch reply that is missing, duplicated, malformed or claims another switch's name stops validate-config before any report is written. An empty reply is reported as a failure for that switch. A `RESULT:` line inside a switch's config no longer changes the summary counts or the exit code: each switch is counted once, from the comparator's own result.

### Dependencies

- Bumped ansible to >=14.6.0,<15 and ansible-core to >=2.21.6,<2.22 (CVE-2026-105929).

### Documentation

- The README, EXCEL_CONFIGURATION_GUIDE.md and ARCH_SUPPORT_MATRIX.md now cover all 12 architectures and the Cumulus Linux 5.19.0 target, and the matrix says what EVPN multihoming failover testing covers.
- SECRETS_AND_VAULT.md explains what to do when Step 0b still reports a placeholder for an existing site: existing sites keep their own `secrets.yml` when the shared template changes.
- docs/LOOPBACKS.md now documents the loopback map the tool generates. The generated loopbacks are unchanged. The per-VRF loopback blocks are capacity-checked: outgrowing one is an error naming the block, not a duplicate /32.
- The README and SECURITY.md say where host-key checking is turned off besides `ansible.cfg`, and the README describes the Air API client's mocked unit tests.

### Known limitations

- Switches look LDAP users up with an anonymous bind, so the directory must allow anonymous binds that can read the posixAccount and posixGroup lookup attributes. A directory that refuses anonymous binds, such as Active Directory, is not supported by the generated config. Anyone on the OOB network can make the same lookups and learn LDAP user names, uid/gid and group membership; passwords are never returned. Deploy LDAP only on an isolated OOB management network. See SECURITY.md.
- CVE-2026-123036 and CVE-2026-115622 are open in every supported ansible-core release. Treat Ansible output and logs as sensitive; see SECURITY.md.
- The switch password still reaches process arguments on each switch during make push-switch-configs, unless it already verifies. Run it while no untrusted local users are logged in to the switches. See SECURITY.md.
- Regenerating the tracked default or largescale sites with real passwords in the workbook changes their tracked secrets.yml. Use a site name of your own for real deployments.
- Not tested on physical switches. On physical hardware, most validate-* targets run through the jump group, which is filled only from Air nodes, so they check almost nothing; validate-ztp-direct is the only validation that connects to switches directly.
- L2 storage has one shipped reference site, 2-8-9-800 `l2-storage`, with `storage_multihoming_enabled` set to `No`. It has passed ZTP and no-ZTP deployment in NVIDIA Air; storage I/O was not measured. No shipped workbook exercises L2 storage with multihoming on; see the Excel guide's "Choosing a storage workbook".
- Loopback addresses can collide beyond the shipped scales: at the 21st OOB switch, or, when Loopbacks cells are left blank, at the 11th OOB switch or 11 N/S leaves. Generation detects a duplicate and stops with an error rather than producing it. No shipped site has a duplicate.
- Every OOB switch puts all 48 host ports in the VLAN 200 access bridge; the range can't be narrowed per switch.
- Some fabric shapes can't be expressed: SVIs in the default VRF, per-switch GPU VLANs, two subnets on one SVI, and, outside the inference-only `-NA` architectures, fabrics with no GPU network.
- 2-4-5-800 creates 12 generic support-NN servers, not the role-specific Mission Control layout.
- make air-destroy can delete UserConfigs whose names share the first 40 characters of the simulation title. air-destroy --cleanup-only matches only its own site and architecture.
- The image check before an Air import proves an image name exists, not that your account can use it.
- make air-destroy without `SIM=` falls back to the account's only loaded simulation when none has the site's simulation title. This is intentional. Pass `SIM=` to choose the simulation yourself.
- The BGP check in validate-switch-health skips a down peer on an unnumbered port whose interface is carrier-down or missing, so it can pass when such a peer is missing.
- Multi-VLAN OOB is not supported: a site with more than one OOB VLAN or OOB subnet, or an OOB VLAN other than 200, is rejected.
- Nothing checks the Cumulus Linux version a switch is running before version-specific commands are applied. Generated commands follow the workbook's Cumulus version; see docs/NVUE_VERSION_COMPAT.md.
- The optional status dashboard (setup-status-page, and the ztp-server role) needs Python earlier than 3.13 on the target host: it hashes the password with the `crypt` module, which Python 3.13 removed.
- validate-config writes its reports readable by other local users on the host running the tool: the summary and the per-switch files under `raw/` are mode 0644, in a 0755 directory. The per-switch files hold each switch's full generated and running config.
- No CI ships with the public repository.
- Cumulus Linux 5.19.0 bug 5364805: if bfdd crashes or is killed while BFD is offloaded, peers keep seeing BFD up while the switch's new BFD sessions stay down. It applies to physical switches, which keep BFD offload enabled, not to Cumulus VX in NVIDIA Air. Restart FRR after a bfdd restart.

### Known issues

- Cumulus Linux 5.19 issue 5374702 (EVPN multihoming): some remote MACs can forward through a single VTEP instead of load-balancing across the Ethernet Segment. Traffic continues while that path is available, but redundancy and load distribution are reduced. To recover, run `nv action clear router bgp soft`, then verify that the remote MAC's FDB entry uses the Ethernet Segment next-hop group again. A fix is targeted for Cumulus Linux 5.20 (per NVIDIA, as relayed by the release owner).

## nc-v8.0.0 — 2026-10-12

### Breaking changes: upgrading from v7 to v8 — required workflow changes

**Convert your v7 workbook and configure secrets before generating a v8 deployment.**
Run these commands from the net-configurator directory.

1. **Legacy workbooks are no longer accepted.** Convert once, review conversion
   warnings and the resulting sheets, then validate the new intake workbook:

   ```bash
   make convert-workbook EXCEL=/path/to/site-v7.xlsx
   make validate-excel EXCEL=/path/to/site-v7.intake.xlsx
   ```

   The converter writes `site-v7.intake.xlsx` beside the original; it does not
   overwrite the v7 workbook. It preserves populated optional override sheets and omits empty ones.
   Use the intake workbook from now on. The transitional converter is scheduled
   for removal in v10.

2. **Use `make secrets` to create or update deployment credentials.** Import
   the converted workbook first so the wizard can read its LDAP settings, then
   configure the matching architecture and site before generation. For example,
   for a `2-8-5-200` workbook and site `customer-a`:

   ```bash
   make import EXCEL=/path/to/site-v7.intake.xlsx SITE=customer-a
   make secrets ARCH=2-8-5-200 SITE=customer-a
   make generate ARCH=2-8-5-200 SITE=customer-a
   ```

   Substitute your workbook's architecture and chosen site. A bare
   `make secrets` edits the shared template, ignores the saved context, and
   does not update existing deployment copies. With `ARCH=… SITE=…`, it edits
   that deployment and offers Vault encryption. Existing valid secrets can be
   retained; you do not have to rotate them solely to upgrade. Disabled LDAP
   skips its password prompts. If you encrypt the file, configure the Vault
   password source before running unattended generation or deployment.

See the [upgrade instructions](README.md#upgrading-from-v7-to-v8--required-workflow-changes)
and [workbook guide](docs/EXCEL_CONFIGURATION_GUIDE.md#migrating-a-legacy-workbook).

### New: Architecture support

- Added support for 2-8-5-400 (2 CPU / 8 GPU / 5 NIC / 400 Gbps per GPU), the eighth supported architecture, from SU 1 to SU 8, with default and largescale reference examples.
- ZTP is now supported on physical switches (deploy_in_air = No), not only in NVIDIA Air.

### New: Intake-form workbook

- The intake form is now the only input format. Every shipped workbook has been converted to the seven-sheet intake form. A workbook in the previous layout is refused by make generate, with a pointer to make convert-workbook, which converts it.
- The five optional override sheets (Prefix lists, Route policy, Community lists, ACLs, Custom_Config) are omitted from the standard workbooks and read only if present. A populated
  [optional-sheet sample](docs/optional-overrides.xlsx) is available for copying
  and adapting; it is not a standalone deployment workbook.
- Validation findings now name the intake-form sheet and cell to fix.
- Host Data: an IP you fill in on a data-plane row is now applied as written; blank cells are still allocated automatically.
- Wire Map Port Side and Cable Split now identify the breakout cage and lane of each switch sub-port, instead of NA / 1.0 everywhere.
- GPU rails and planes in generated workbooks are now numbered from 0, matching GPU numbering. Hostnames, inventory groups and physical port labels still count from 1.

### New: Switch configuration

- BGP graceful restart is enabled on every switch role.
- Service VRFs use BGP multipath; spines allow up to 128 paths in the default VRF.
- Host-facing N/S bonds are STP edge ports with BPDU guard.
- Generated switch configuration scripts now carry an SPDX license header.
- Cumulus Linux moves from 5.18.0 to 5.18.3 on every switch role and architecture.

### New: Tooling

- make secrets creates, edits and vault-encrypts secrets.yml, either the shared template or a per-deployment copy.
- make secrets for a deployment skips the LDAP password prompts when the workbook or generated inventory disables LDAP and neither enables it; if the setting can't be read, the prompts still run. For the shared template, it asks whether to set LDAP passwords and defaults to no.
- A vault-encrypted secrets.yml now works with every make target that runs a playbook.
- Regenerating into an existing site now removes per-node files left over from an earlier generation. Only files the generator wrote are removed.
- The ZTP server user is configurable (ztp_server_user).
- make air-deploy checks that every image the topology uses exists on the Air instance before importing, instead of failing later with an INVALID simulation and a misleading resource error.
- A warning, with an offered fix, when every GPU/CPU link in an SU is set to Display in Air = No.
- air-destroy --cleanup-only now removes only the UserConfigs that belong to the given site and architecture.

### Structural changes

- The 2-4-3-200 default example moved from SU 8 to SU 5, so the default and largescale examples now cover different scales.
- Architecture names follow one rule with no exceptions: {CPUs}-{GPUs}-{NICs}-{Gbps per GPU}. Documentation that described "200" as a per-NIC link speed was corrected.

### Fixed

Excel-driven generation & validation:

- Air infrastructure addresses are now allocated inside the declared OOB / air-mgmt subnet. Previously a fixed offset could fall outside a smaller subnet such as a /26, leaving every server unreachable.
- External storage hosts are now placed correctly on a custom air-mgmt subnet.
- A Wire Map switch whose role can't be recognised now stops validation and generation, instead of being configured as the wrong role.
- Loopback uniqueness is checked before any file is written, so a collision no longer leaves a half-written inventory.
- A switch role with no resolvable Cumulus image is now an error. Previously it silently fell back to an unpinned 5.16.0 image.
- An invalid oob_uplink_mode value (for example LAYER3) is now handled the same way by every component, instead of producing an L2 inventory with an L3-labelled topology.
- The public OOB switch-count check now covers every architecture and SU, including the shipped largescale workbooks.
- 2-4-5-800 with L2 OOB: the core-side BGP seed now peers only over the ISL, fixing a BGP health failure.
- validate-topology no longer warns about external storage nodes on the default sites.
- The BGP/EVPN report now covers GPU leaf and spine switches.

Air / deployment tooling:

- Full-scale ping validation (for example 2-4-5-800 at SU 8) failed for compute hosts because the generated script exceeded the Linux argument-length limit; scripts are now streamed over SSH stdin.
- validate-ping-matrix now fails when a server's results can't be collected, instead of passing.
- make validate-ztp-direct now returns the playbook's exit status.
- LDAP is configured on every switch role, and restart-ldap covers every switch.
- A SITE= passed on the command line is now used by every step of make deploy, and by site directory matching. A lower-case ARCH= is normalised.
- ZTP downloads use wget -q, the documented workaround for a Cumulus ZTP decode error.

Documentation:

- Documentation names the intake-form sheets, says which OOB mode each oob-server-01 / dhcp-oob reference applies to, and states that validate-* playbooks run on the jump host.

### Security

- Workbook text is treated as data: cells containing template markers ({{, {%, {#) are rejected.
- Custom_Config entries are checked against a stricter command grammar.
- Several steps now read passwords from stdin instead of taking them on the command line. Some steps still expose passwords in the process table; see Known limitations.
- NVIDIA Air URLs must use https, since the NGC API key is sent with every Air call. SSH agent forwarding is no longer enabled by default.
- Switch passwords are checked against the Cumulus password policy before generate and deploy. CHANGE_ME, empty values, passwords that match the username and weak passwords are rejected. The documented example password Cumu1usLinux! is accepted, but unique production passwords are still recommended.
- Every shipped workbook sets status_page_enabled: No. When the status page is enabled, a placeholder, empty or reused-switch password for it is refused.

### Dependencies

- Bumped ansible to >=14.3.1,<15 and ansible-core to >=2.21.4,<2.22 (CVE-2026-16493, CVE-2026-11332).
- NOTICE now also lists test dependencies and certifi.

### Testing

- The public tree now passes its own test suite with no skipped tests.
- tests/ is now linted as part of make lint.
- Validated in NVIDIA Air: all eight architectures passed at both shipped scales (default and largescale) in NOZTP, DHCP ZTP and switches-only modes. This does not cover every optional feature combination. Physical switches were not tested for this release.

### Known limitations

- Don't run the tool on a multi-user host. The Air ProxyCommand (which server deployment through the jump host also uses), restart-ldap-switches, push-switch-configs and make fix-ext-storage still expose passwords in the process table (ps auxww) while they run. See SECURITY.md.
- Regenerating the tracked default or largescale sites with real passwords in the workbook changes their tracked secrets.yml. Use a site name of your own for real deployments.
- Not tested on physical switches. On physical hardware, most validate-* targets run through the jump group, which is filled only from Air nodes, so they check almost nothing; validate-ztp-direct is the only validation that connects to switches directly.
- L2 storage is supported but no shipped workbook, reference output or Air test uses it.
- Loopback addresses can collide beyond the shipped scales: at the 21st OOB switch, or at 11 N/S leaves when Loopbacks cells are left blank. No shipped site has a duplicate.
- Every OOB switch puts all 48 host ports in the VLAN 200 access bridge; the range can't be narrowed per switch.
- Some fabric shapes can't be expressed: SVIs in the default VRF, per-switch GPU VLANs, two subnets on one SVI, and fabrics with no GPU network.
- 2-4-5-800 creates 12 generic support-NN servers, not the role-specific Mission Control layout.
- make air-destroy can delete UserConfigs whose names share the first 40 characters of the simulation title. air-destroy --cleanup-only matches only its own site and architecture.
- The image check before an Air import proves an image name exists, not that your account can use it.
- No CI ships with the public repository.
- Cumulus Linux bug 5079383 (BGP assertion crash with EVPN symmetric IRB and VRF route leaking) matches this design and is not fixed in 5.18.3.

## nc-v7.0.0 — 2026-09-02

### New: Architecture support

- Added support for 2-4-5-400 — a depopulated variant of 2-8-5-200 (2 CPU / 4 GPU / 5 NIC / 400 Gbps, same fabric, half the GPU count and half the external uplink capacity).
- 2-4-5-400 ships a default and a largescale reference example (input workbook + generated output), like every other supported architecture.

### New: Increased Excel field support

- Custom_Config sheet — inject switch configuration the tool doesn't generate (login banner, SNMP target, local user, etc.), targeted by architecture role or hostname. Restricted to safe nv set/nv unset/nv show commands; your entries are applied last and take priority over generated settings.
- ACLs sheet — add, override, or remove the inbound control-plane ACL rules applied to every switch.
- Prefix lists / Route policy / Community lists sheets — add, override, or remove BGP prefix-lists, route-maps, and community-lists beyond what the tool computes by default.
- All of the above are optional and off by default — an empty or absent sheet produces identical output to previous versions.
- Loopbacks sheet: added a per-node BGP ASN column — ASNs can now be set per node instead of only at the fabric level.
- Nodes sheet: added an OOB VLAN column, allowing OOB switches to serve distinct management subnets.
- Versions sheet: added csl and gsl rows alongside the existing core/oob rows.
- Added support for deploying with deploy_in_air = No against real hardware using static management IPs, instead of only NVIDIA Air simulations.
- ntp_servers entries can now specify an NTP association type (server, pool, peer) per server.
- Port Profile Speed and link auto-negotiate are now honored by the generator instead of being ignored.

### New: Tooling

- Cumulus Linux moves from 5.16.1 to 5.18.0 on every switch role.
- Validation now checks fabric ISLs both by faceplate (physical transceivers at both ends) and by bandwidth.
- make ip-report — generates a read-only report of every IP address assigned in a deployment.
- make validation-bundle — packages a completed deployment for review/endorsement, with credential values automatically redacted.
- Command-line variables passed to make (ARCH=, SITE=, etc.) are now accepted in any letter case.

### Structural changes

- Reference inventory files are now fully generated per deployment (output/<arch>/<site>/) instead of being maintained as static, hand-edited per-architecture templates — reduces drift between what's checked in and what a deployment actually produces.
- VLAN/VRF/VNI numbering and prefix-list conventions are now consistent across every supported architecture model.
- Every architecture now includes a dedicated STORAGE VRF.
- BFD profile and OOB route-map naming standardized across switch roles.
- BGP peer-group naming unified to a single convention.
- Node naming refreshed for scale-up units and collapsed spine-leaf roles.

### Fixed

Excel-driven generation & validation:

- Server data-plane IP auto-assignment now respects the declared subnet instead of using a hardcoded stride.
- Storage server ports are no longer dropped from switch configs when an L3 storage uplink/VRF is defined.
- Fixed inventory IP selection when deploy_in_air = No.
- Fixed a case where an overridden loopback address wasn't picked up by the GPU-plane overlay neighbor, resulting in a dead EVPN session.
- Node-facing core switch ports are now correctly generated as sub-ports — previously a bare server link on certain port types was silently dropped from the config.
- OOB switch templates now correctly bring up their access-port links.
- Per-switch OOB VLAN assignment now reaches the access ports, not just the SVI.
- Fixed data-plane host IP collisions with core switch SVIs on non-/24 VLANs.
- Fixed a validation gap where an out-of-band subnet duplicate-IP check could silently pass without actually checking anything.
- Fixed a Wire Map port that could pass validation and then be silently dropped from the generated topology.
- Fixed incorrect ISL (inter-switch link) count detection on certain workbook formats, including a case where north/south ISLs were double-cabled on largescale workbooks.
- The interface breakout profile governing inter-switch links now applies consistently across all switch roles.
- Switch role is now determined from the authoritative Nodes-sheet field rather than inferred from hostname naming — previously a non-standard hostname could silently receive no configuration while validation still reported success.
- Added hard-fail validation when a management/OOB subnet is too small for its assigned node count.
- Added hard-fail validation for switch name/role consistency and incomplete config generation.
- Added validation for storage/exit uplink bandwidth floors.

Air / deployment tooling:

- Fixed an issue where clearing an optional Air setup field (e.g. NGC Org, Air username) back to blank would silently keep the old value instead, which could cause Air API calls to fail with a 403 error. Clearing now prompts for confirmation and then actually clears the field. (#14)
- Fixed the Air SSH connectivity check incorrectly reporting a password failure when password authentication was in fact working.
- At SU 32, the cust-net-edge node in Air no longer exceeds the 64-port platform limit.
- push-switch-configs keeps SSH authentication working through the NVUE apply, and no longer reports a network failure as a wrong password.
- A boot race in Air could lose the configuration-apply step; it now retries.
- External storage hosts reserve eth0 for management and use ethN (not swpN) ports in the Wire Map; air-deploy was broken on every architecture without this.
- A shipped 8x breakout on an even port broke its own ISL; fixed in the generator and the shipped examples.
- Shipped workbooks no longer carry a stale Cumulus version in the Versions sheet "Default Value" column.
- Generated workbooks no longer trigger an Excel repair prompt (duplicate ACLs-sheet relationship id).
- Fixed missing sshpass and SSH key injection issues on the Air out-of-band jump node that could cause dropped sessions.
- Fixed a case where the management subnet setting wasn't consistently honored between the config generator and the provisioning scripts.
- Fixed an issue where a malformed SITE= value passed on the command line could be misinterpreted by make.
- Documentation no longer references a jump-host name that doesn't exist in any shipped inventory.

Other:

- Fixed several previously-suppressed linter warnings that had been masking minor logic issues in validation code.
- Removed an outdated hardcoded example password from the ZTP documentation.

### Security

- Updated the vulnerability reporting process: security issues should now be reported privately via psirt@nvidia.com or GitHub's private vulnerability reporting feature rather than a public issue.
- Added a factory-password bootstrap step for first-time switch provisioning.
- Hardened make command-line variable handling against malformed input.

### Dependencies

- Bumped ansible-core to >=2.20.7,<2.21.
- Bumped jinja2 to >=3.1.6,<4.
- Added pexpect>=4.9.0,<5 (used for the new password bootstrap step).

### Testing

- Substantially expanded automated test coverage across configuration validation, IP/ASN/loopback allocation, and workbook parsing.

## nc-v6.0.0 — 2026-07-07

### New: Architecture support

- Added support for 2-4-5-800 and 2-8-9-400-SP (the single-plane 2-8-9-400 variant, with its switch roles strictly enforced).
- Multi-tier (largescale) fabrics are supported for every architecture, including two-tier N/S EVPN with per-bond ESIs and the cs-spine overlay.
- Every supported architecture now ships a largescale reference example (input workbook + generated output) alongside the default example.

### New: Tooling

- A switches-only, no-ZTP deploy path, with a switch-health check and faster parallel validate-all.
- Long validation steps show live progress instead of looking hung.
- Optional nv-ngc-org header for NVIDIA Air API calls, read from configuration and off by default.
- The site name is taken from the input folder when it and the workbook disagree, and failed Air simulations are cleaned up on a best-effort basis.
- Friendlier errors for unreadable .xlsx files.

### Structural changes

- "maxscale" is renamed "largescale".
- Default and sample server names follow the su-XX-node-YY convention.
- The OOB server inventory group is renamed oob_server everywhere.
- Removed duplicate per-architecture inventory files.

### Fixed

- Storage EVPN multihoming ARP flux.
- Storage VLAN tagging and SVI/VRR subnet correctness.
- A dead OOB_LOCAL_IF rule and a missing WEIGHTED_ECMP outbound policy on core/csl switches.
- A custom air_mgmt_subnet is now honored by the validation gate.
- A hard preflight gate for duplicate or reserved management-IP collisions.
- An OOB-to-csl BGP gate, a STORAGE warning, an external-storage fix and a server eth0 netplan fix.
- The Air setup vault write is atomic, and deploy-switches-only honors the imported site.
- The public validator accepts the shipped largescale workbooks.
- Node Instructions hostnames are quoted.

### Security

- Workbook values can no longer reach a root shell through the rendered configuration, and the input layer rejects unsafe hostnames, prefix-list entries and wiring.
- Secrets are kept out of ZTP logs and the status page.
- Status-page basic auth no longer defaults to the switch password.
- Added SECURITY.md and the canonical LICENSE; removed personal data from shipped workbooks.

### Dependencies

- Removed the unused paramiko dependency.
- Test dependencies moved to pytest 9 and pytest-cov 7.

### Testing

- All six architectures validated in NVIDIA Air at default and largescale, including ZTP, NOZTP and controller-from-node deploy modes.

## nc-v5.0.0 — 2026-05-29

### New: Architecture support

- Added support for 2-8-9-800 (HGX B300), dual-plane.
- External storage nodes (Ubuntu + FRR) peer with the fabric over eBGP in the STORAGE VRF.

### New: Increased Excel field support

- STORAGE VRF is first-class: validated, parsed and rendered from the workbook, and shipped in the 2-8-9-800 default.
- L2 or L3 OOB uplink mode is selected in the workbook.
- Loopbacks sheet: per-switch and per-VRF loopback overrides.
- VRF-aware DHCP relay, including inter-VRF relay through the EXIT VRF, with dnsmasq configured automatically.
- Per-rail GPU VLANs and a per_rail_per_plane gpu_vlan_mode (one VLAN per rail and plane); the Wire Map Allowed VLANs and L3 VNI columns are honored.
- Custom server roles from arbitrary Port Profile names.
- Operator-configurable pre- and post-login SSH banners.
- Named BFD profiles (default and overlay).
- Nodes sheet: Type, Notes, Enabled = Air and Cable Split (A)/(B) columns, with dropdowns.
- Per-bond descriptions name the connected node.
- Wire Map Network Profile names are validated; unused port-settings columns were removed.

### New: Tooling

- NOZTP=1, the fastest way to deploy to NVIDIA Air.
- End-to-end L3 OOB support, including the status page and per-NIC policy-based routing.
- A richer report when BGP sessions are down.
- push-switch-configs, validate-ztp-direct and restart-ldap-switches-direct work with every switch group name.
- validate-servers no longer gets stuck on poisoned ARP entries, and its reports are split per check.
- Reference output is shipped alongside the reference workbooks.

### Structural changes

- The static route in L3 OOB was removed.
- Removed the legacy input and template directories.

### Fixed

- The workbook validator is much stricter, across the Wire Map (phantom hosts, self-loops, port bounds), VLAN/VRF (types, uniqueness, reserved IPs), DHCP relay, Settings (duplicates, bounds, overlaps, MAC sanity), Loopbacks and Nodes sheets, with RFC 1123 hostname checks, reserved hostnames and cross-sheet checks. generate stops when validation fails.
- Server netplan eth numbering matches the topology.
- Enabled = No is honored for Wire Map rows and topology nodes.
- ERA_PREFIXES lists narrow VLAN subnets explicitly.
- Core switches no longer set update-source on unnumbered peers, and route distinguishers are derived automatically.
- The 8x breakout odd-port convention is validated.
- push-switch-configs matches generated file names and confirms the apply.

### Security

- NVUE values are shell-quoted in ZTP and LDAP scripts, the ZTP web server is restricted to the OOB network, and the LDAP password is kept off command lines.
- Shell metacharacters in Settings values are rejected.
- Fixed a password leak in shell trace output.

### Documentation

- Architecture names: B is the per-GPU bandwidth; added a feature support matrix.
- OEM deployment and Excel guide gaps closed; documented 2-8-9-800 / HGX B300 and LDAP prefill in NVIDIA Air.

## nc-v4.0.0 — 2026-05-01

First public release of net-configurator: fill in an Excel workbook describing a deployment, and the tool generates the Ansible inventory, NVUE switch configurations and an NVIDIA Air topology, then deploys them with Zero Touch Provisioning.

### Architecture support

- 2-4-3-200, 2-8-5-200 and 2-8-9-400, each with a sample workbook.

### Features

- make deploy EXCEL=... runs the whole pipeline.
- ZTP: switches configure themselves on first boot over DHCP.
- Optional NVIDIA Air integration, with automated simulation creation and SSH setup.
- Multiple sites per architecture.
- Optional LDAP authentication, detected from the workbook.
- Secrets encrypted at rest with Ansible Vault.

### Fixed

- .era-context no longer races when several deployments run in parallel.

### Structural changes

- Removed the legacy topology/ and templates/ directories.
- Added CONTRIBUTING.md and SPDX license headers.

### Dependencies

- ansible >=13.5.0,<14, ansible-core >=2.20.4,<2.21, httpx, openpyxl, pyyaml, rich, paramiko and jinja2.

## Earlier releases: spectrum-era (deprecated)

Before net-configurator, ERA switch automation shipped as separate Ansible projects for each architecture, in the [spectrum-era/](https://github.com/NVIDIA/enterprise-ras/tree/main/spectrum-era) folder of this repository. Their tags are named sp-<architecture>-v<version>. Each project was configured by editing its inventory files by hand; there was no workbook. The folder is deprecated and kept for reference only. Use net-configurator for new deployments. All spectrum-era releases were published on GitHub on 2026-03-01, except sp-2-8-5-200-v2.0.0 (2026-03-02).

### sp-2-4-3-200-v3.0.0, sp-2-8-5-200-v3.0.0, sp-2-8-9-400-v3.0.0 — 2026-03-01

- LDAP: an OpenLDAP server with example users is set up on the dhcp-oob host, and the core switches are configured to use it.
- Telemetry is enabled on the core switches, both system-wide and per interface.
- The edge VRF is renamed from COMMON to EXIT, along with its route map and prefix list.
- Unused core switch ports are disabled.
- 2-4-3-200: VLANs and VNIs are renumbered (OOB 200, CPU 300, support 400, storage 500, GPU 900), and the separate BCM VLAN is removed.
- 2-8-5-200: storage bond segment IDs are renumbered.
- Refreshed exported NVUE configurations. CLI scripts are added for the OOB switches (and for core-02 on 2-8-9-400).

### sp-2-8-5-200-v2.0.0 — 2026-03-02

- An intermediate 2-8-5-200 release that adds LDAP on the dhcp-oob host and updates the topology file, diagram and core switch configurations. Superseded by sp-2-8-5-200-v3.0.0.

### sp-2-4-3-200-v1.0.0, sp-2-8-5-200-v1.0.0, sp-2-8-9-400-v1.0.0 — 2026-03-01

- First releases for 2-4-3-200, 2-8-5-200 and 2-8-9-400. Each is a set of Ansible playbooks built on the NVIDIA NVUE collection that configures:
  - the core switches;
  - the OOB switches;
  - DHCP and DNS on the OOB server;
  - LLDP;
  - server, storage and support interfaces.

  Each release also includes exported NVUE configurations, a topology file and a wiring diagram.
