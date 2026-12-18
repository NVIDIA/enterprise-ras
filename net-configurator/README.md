<!-- SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved. -->
<!-- SPDX-License-Identifier: MIT -->

# ERA Switch Automation using NVIDIA NVUE

Ansible automation for ERA (Enterprise Reference Architecture) network switch configuration. Fill out an Excel spreadsheet describing your deployment, and this tool generates Ansible inventory, NVUE switch configs, and an NVIDIA Air topology -- then deploys everything via Zero Touch Provisioning (ZTP).

## Upgrading from nc-v8 to nc-v9

Regenerating an existing nc-v8 site can change its switch configuration, and
some workbooks that nc-v8 accepted are now rejected. Before you deploy:

1. Run `make validate-excel` on your workbook and fix every new error. The
   [CHANGELOG](CHANGELOG.md) lists each newly rejected case under "Stricter
   validation".
2. If you used the `2-8-9-800` single-plane variant, use the `2-8-9-400-SP`
   architecture instead.
3. Check that `switch_password` and `switch_ansible_password` pass the Cumulus
   password-hardening rules, which every switch now enables.
4. Regenerate, then diff the output against what is deployed. The CHANGELOG's
   "Upgrade impact" section lists the generated changes.
5. On core, CSL and CL switches whose role targets 5.19 or later, the VRFs that
   leak routes and export to EVPN (EXIT, INBAND and OOB) gain
   `skip-evpn-imported`. Re-applying an older config does not remove it; the
   CHANGELOG's "Upgrade impact" section gives the rollback.

nc-v9 targets Cumulus Linux 5.19.0; the shipped workbooks set it for each
switch function they list. See
[NVUE Version Compatibility](docs/NVUE_VERSION_COMPAT.md) for its validation
status.

## Upgrading from v7 to v8 — required workflow changes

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

See [workbook migration](docs/EXCEL_CONFIGURATION_GUIDE.md#migrating-a-legacy-workbook)
and [secrets and Vault](docs/SECRETS_AND_VAULT.md#make-secrets--create-edit-and-vault-encrypt-secretsyml)
for details.

## Terms used in this guide

| Term | What it means |
|---|---|
| **ERA** | NVIDIA's Enterprise Reference Architecture — the set of network topologies this tool configures (2-2-1-NA, 2-2-3-400, 2-4-1-NA, 2-4-3-200, 2-4-5-400, 2-4-5-800, 2-8-1-NA, 2-8-5-200, 2-8-5-400, 2-8-9-400, 2-8-9-800, 2-8-9-400-SP). |
| **NVUE** | NVIDIA User Experience CLI — the config language for Cumulus Linux switches (`nv set ...`). This tool generates `.sh` scripts of NVUE commands. |
| **Cumulus Linux** | The switch OS running on NVIDIA Spectrum hardware. NVUE is its management interface. |
| **ZTP** | Zero Touch Provisioning — the switch boots, DHCP hands it a provisioning script, the script applies the NVUE config, done. No console access required. |
| **NGC** | [NVIDIA GPU Cloud](https://ngc.nvidia.com) — NVIDIA's cloud service portal. You'll need an NGC account and API key to use NVIDIA Air. |
| **NVIDIA Air** | A cloud-hosted network simulator. Runs your generated topology as virtual Cumulus switches so you can validate configs before touching physical hardware. Optional — you can skip Air and deploy straight to physical gear. |
| **OOB** | Out-of-band — the dedicated management network that configures switches separately from the data plane. The current architecture routes it as an **L3 OOB** network (its own VRF with external connectivity, NAT, and eBGP); older deployments used a flat L2 OOB subnet. This tool builds the OOB network + switches in every deployment. |
| **`utility`** | The L3 OOB jumpbox that Ansible connects through. Also hosts the status page and is the OOB-side DHCP relay target. In Air it's a virtual node; on physical hardware it's the customer's management server. (Supersedes the legacy L2 `oob-server-01`.) |
| **`external-dhcp`** | The node that runs the ZTP DHCP + web server — switches fetch their bootstrap script from here. Also the inter-VRF EXIT relay target. (Supersedes the legacy L2 `dhcp-oob`.) |
| **`external-conn`** | The NAT host (`172.20.0.1`) that routes OOB traffic outbound — provides internet access and the eBGP control plane into the OOB VRF. |
| **`cust-net-edge-01` / `-02`** | Simulated customer-edge switches that bridge the management network and run the EXIT-VRF eBGP underlay (`-02` is the HA NAT return path). |
| **`oob-server-01` / `dhcp-oob`** | Legacy L2 OOB jump host and DHCP/ZTP node. Still referenced in some sections of this guide; their L3 OOB equivalents are `utility` and `external-dhcp`. |
| **Site** | A named deployment within an architecture (e.g., `customer-a`, `lab`, `default`). Lets you run multiple isolated deployments from one checkout. |

## Supported Architectures

Architecture names follow the pattern `{CPUs}-{GPUs}-{NICs}-{B}` per compute
node, where **B = average per-GPU bandwidth on the East/West (compute)
network, in Gbps**.

| Architecture | CPUs | GPUs | Network Adapters | Per-GPU E/W bandwidth | Fabric |
|---|---|---|---|---|---|
| `2-4-3-200` | 2 | 4 | 3 | 200 Gbps | Converged (core) |
| `2-8-5-200` | 2 | 8 | 5 | 200 Gbps | Converged (core); dedicated CSL+GSL split at larger deployments |
| `2-4-5-400` | 2 | 4 | 5 | 400 Gbps | Depopulated `2-8-5-200` — same fabric, half the GPUs, half the external uplink capacity |
| `2-8-9-400` | 2 | 8 | 9 | 400 Gbps | Converged (core); dedicated-GPU CSL+GSL 2-tier at larger deployments |
| `2-8-5-400` | 2 | 8 | 5 | 400 Gbps | Converged (core) through SU 3; dedicated N/S CSL pair from SU 4, E/W leaf+spine from SU 5 (ERA-00014-001). Air-tested at default (SU 3) and largescale (SU 8); the intermediate SU 4 GSL stage was not a campaign cell. See [support matrix](docs/ARCH_SUPPORT_MATRIX.md) |
| `2-4-5-800` | 2 | 4 | 5 | 800 Gbps | **Multi-tier dedicated-GPU dual-plane** (GB300 NVL72 Mini-Cloud) |
| `2-8-9-800` | 2 | 8 | 9 | 800 Gbps | **Dual-plane** (CSL + GSL) |
| `2-8-9-400-SP` | 2 | 8 | 9 | 400 Gbps | **Dedicated-GPU B300 single-plane** (CSL + GSL plane 1; separate first-class architecture) |
| `2-2-3-400` | 2 | 2 | 3 | 400 Gbps | Converged (core), as `2-4-3-200` with 2 GPUs per node |
| `2-2-1-NA` | 2 | 2 | 1 | none (no E/W network) | **Inference only**: converged N/S pair, no E/W fabric |
| `2-4-1-NA` | 2 | 4 | 1 | none (no E/W network) | **Inference only**: converged N/S pair, no E/W fabric |
| `2-8-1-NA` | 2 | 8 | 1 | none (no E/W network) | **Inference only**: converged N/S pair, no E/W fabric |


### Converged vs dual-plane fabric

- **Converged (`core-*` switches):** one switch tier handles CPU/in-band,
  storage, support, OOB, *and* GPU east-west traffic on the same fabric.
  Used by 2-2-3-400 / 2-4-3-200 / 2-4-5-400 / 2-8-5-200 / 2-8-9-400.
- **Dual-plane (`csl-*` + `gsl-plane1-*` + `gsl-plane2-*`):** CSL leaves
  carry CPU/in-band, storage, support, and OOB. The GPU fabric is split
  across two independent planes — `gsl-plane1-*` and `gsl-plane2-*` — each
  with its own underlay loopback subnet, EVPN scope, and BGP graph. The
  default workbooks give each plane its own GPU VLANs (plane 1: 900+,
  plane 2: 920+); the planes are L3-isolated by design.
  Used by 2-8-9-800 (HGX B300) and, multi-tier, by 2-4-5-800 (GB300 NVL72
  Mini-Cloud). `2-8-9-400-SP` is a separate first-class B300 single-plane
  architecture (GSL plane 1 only); `2-8-9-800` is dual-plane only.
- **Inference only (`2-2-1-NA`, `2-4-1-NA`, `2-8-1-NA`):** one converged N/S
  switch pair and no GPU East/West fabric. These workbooks set
  `inference_only_enabled = Yes`.

See [`docs/ROLES.md`](docs/ROLES.md) for the full role taxonomy and
[`docs/ARCH_SUPPORT_MATRIX.md`](docs/ARCH_SUPPORT_MATRIX.md) for per-arch scale
and validation status.

### Tested

**nc-v9 targets Cumulus Linux 5.19.0.** On 5.19.0, NVIDIA Air has run 11
NOZTP release cells at default size (10 of the 12 architectures, with
`2-2-1-NA` and `2-8-1-NA` not run, plus `2-8-9-800` L2 storage) and the
`2-4-3-200` deep DHCP ZTP cell, which includes the EVPN multihoming failover
check. Later targeted checks of `skip-evpn-imported` added three feature-check
cells on 5.19.0, one of them largescale (`2-8-9-400-SP`), plus two
edge-uplink-failure cells. No
physical switch has run on 5.19.0. See
[NVUE Version Compatibility](docs/NVUE_VERSION_COMPAT.md) for each run.

The October 7–9, 2026 campaign passed **48 final Air runs**: the eight
architectures shipped then, at default and largescale, in NOZTP, DHCP ZTP and
switches-only modes, on Cumulus Linux 5.18.3 with L3 OOB. Full-server runs also passed
all-rail connectivity checks. LDAP and the status page were disabled in that
campaign; their earlier feature-specific coverage is listed separately.

See the [architecture support matrix](docs/ARCH_SUPPORT_MATRIX.md) for tested
scales, feature-specific limits and resource sizing. These results do not
establish physical-switch, RDMA, throughput, storage-I/O or failover validation.
The matrix is a record of testing with this tool, not an official product
support statement.

The following rows are a subset of the matrix. A checkmark applies only to
the named configuration or test, with any qualifications shown in the cell.

| Feature | `2-4-3-200` | `2-8-5-200` / `2-4-5-400` | `2-8-9-400` | `2-8-5-400` | `2-4-5-800` | `2-8-9-800` | `2-8-9-400-SP` | `2-2-1-NA` / `2-4-1-NA` / `2-8-1-NA` | `2-2-3-400` |
|---------|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| Dedicated GPU (CSL N/S split from GSL E/W) | — | ✅ at scale | ✅ at scale | ✅ at scale | ✅ | ✅ | ✅ | — | — |
| Multi-tier (dedicated spine switches) | — | — | ✅ at scale | ✅ at scale | ✅ | ✅ at scale | ✅ at scale | — | — |
| Dual-plane GPU fabric | — | — | — | — | ✅ | ✅ | — | — | — |
| L3 OOB underlay + EVPN | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | untested | ✅ default (SU 5), NOZTP |
| STORAGE VRF configuration (Air) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | untested | ✅ default (SU 5), NOZTP |
| External storage (STORAGE BGP to the storage peers, storage I/O) | untested | untested | untested | untested | untested | untested | untested | untested | untested |
| Inter-VRF DHCP relay configuration (OOB + EXIT) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | untested | ✅ default (SU 5), NOZTP |
| SSH login banner configuration | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | untested | ✅ default (SU 5), NOZTP |
| Air deploy — NOZTP (Node Instructions) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | untested | ✅ default (SU 5) |
| LDAP (auto-detected from Excel) | ✅ | ✅ | ✅ | untested | ✅ default, L3 OOB, NOZTP | ✅ | untested | untested | untested |
| Status page (HTTP report dashboard) | ✅ | ✅ | ✅ | untested | ✅ | ✅ | ✅ | untested | untested |
| Shipped GPU VLAN mode (all-rail connectivity) | ✅ per_rail | ✅ per_rail | ✅ per_rail | ✅ per_rail | ✅ per_rail_per_plane | ✅ per_rail_per_plane | ✅ per_rail | — | ✅ per_rail, default (SU 5), NOZTP |

These checkmarks come from Cumulus Linux 5.18.3 runs. The LDAP checkmarks
also predate nc-v9's anonymous LDAP bind. Server bonds are active-backup; the
matrix's [EVPN multihoming section](docs/ARCH_SUPPORT_MATRIX.md#evpn-multihoming-and-server-bonds)
says what failover testing covers.

## Features

- **One-command deployment**: `make deploy EXCEL=...` handles the full pipeline
- **Excel-driven workflow**: Fill out a spreadsheet, everything else is generated
- **Zero Touch Provisioning (ZTP)**: Switches auto-configure on first boot via DHCP
- **NVIDIA Air integration**: Automated simulation creation and SSH setup (optional — physical-only deployments work without it)
- **Switches-only deploy**: Stand up and validate just the switch fabric with the server VMs omitted (`make deploy-switches-only`) — faster sims, less Air budget, full switch config still applied
- **Multi-site support**: Deploy the same architecture to multiple sites
- **LDAP authentication**: Optional centralized user management (auto-detected from Excel)
- **Inter-VRF DHCP relay**: VLAN clients in any VRF can lease from servers in OOB or EXIT (per the ERA Architecture Principals deck)
- **Ansible Vault**: Encrypt secrets at rest

## Known Limitations

- **The documented switch default is allowed.** `Cumu1usLinux!` passes
  `make secrets`, generation and deployment checks without an override on
  Air and physical targets. Other placeholders such as `CHANGE_ME` remain
  rejected. Use unique passwords for production; see
  [`SECURITY.md`](SECURITY.md) for credential handling.
- **SSH host-key checking is disabled** for lab/Air use, in `ansible.cfg`
  and in SSH commands that set `StrictHostKeyChecking=no` themselves, such
  as the switch connections of `make validate-config`. Re-enabling
  `host_key_checking` in `ansible.cfg` does not turn host-key checking on
  for those commands, and the tool has no single setting that does. On
  production hardware, run it only over a trusted management network. See
  [Security Considerations](#security-considerations) below.
- **Passwords stay out of process arguments** on the host running the tool
  and on the jump host: every `sshpass` call uses `sshpass -e`, with
  `SSHPASS` only in the environment of the process that needs it. One
  exposure remains on the hosts being configured: the switch password on each
  switch during `make push-switch-configs`, unless it already verifies; see
  [`SECURITY.md`](SECURITY.md).
- **If a deploy fails mid-flight**, see [`docs/MANUAL_FALLBACK_GUIDE.md`](docs/MANUAL_FALLBACK_GUIDE.md)
  for the manual Air-deployment path (legacy L2 OOB only — uses Node
  Instructions + Ansible from `dhcp-oob`).
- **Test coverage is uneven.** Parser/template/topology have unit tests.
  The Air API client is tested against mocked HTTP responses (for example
  `tests/test_airlib_auth.py`); no unit test talks to live NVIDIA Air, so
  problems only the real Air API shows surface at runtime. Several utility
  scripts have no unit tests.

---

## Installation

**Prerequisites:** Python 3.12+, Git, Make, SSH key pair for Air access (only if using NVIDIA Air), NGC account (only if using NVIDIA Air)

> **macOS users:** After creating your venv, run `pip install certifi` before any other commands to avoid SSL certificate errors when connecting to NVIDIA Air.

### Option A: Download a release zip

Download the latest `nc-v<version>.zip` from the
[GitHub Releases page](https://github.com/NVIDIA/enterprise-ras/releases).

```bash
unzip nc-v<version>.zip
cd net-configurator/

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### Option B: Clone the repo

```bash
git clone https://github.com/NVIDIA/enterprise-ras.git
cd enterprise-ras/net-configurator

python3 -m venv .venv
source .venv/bin/activate        # Linux/macOS
# On Windows, run inside WSL — native Windows is not supported as a controller

pip install -r requirements.txt

# Verify
ansible --version    # should show 2.21.6+
make help            # list available commands
```

> Re-run `source .venv/bin/activate` at the start of each terminal session.

> **macOS users:** Run `pip install certifi` after activating your venv to avoid SSL
> certificate errors when connecting to NVIDIA Air.

**Windows users:** Use WSL (Windows Subsystem for Linux) — Ansible does not support
Windows as a controller.

---

## Quick Start

The recommended path is a single command that validates your Excel, imports it, generates all configs, creates an NVIDIA Air simulation, and deploys via ZTP.

### Step 1 -- Fill out the Excel template

Copy the template for your architecture and fill it in. The workbook is the
**intake form** — seven sheets: `Read Me`, `Wiremap`, `Network Data`,
`Switch Data`, `Host Data`, `Deployment`, `Derived` (ADR-0064). It is the only
input format; a workbook in the older layout is refused with a pointer to
`make convert-workbook`. See the
[Excel Configuration Guide](docs/EXCEL_CONFIGURATION_GUIDE.md).

Server data-plane addresses (CPU/In-Band, Support, Storage bonds and GPU
NICs) are allocated automatically when their `Host Data` `IP` cell is blank,
and used exactly as written when it is filled — see the guide's
*"Data-plane addresses: declared if filled, allocated if blank"* (ADR-0034).

**Ready-to-use sample files** (recommended — deploy directly without modifying defaults):

| Architecture | Sample File | Description |
|---|---|---|
| `2-4-3-200` | `input/sample-2-4-3-200.xlsx` | 2 CPU, 4 GPU, 3 NIC, 200G — converged |
| `2-8-5-200` | `input/sample-2-8-5-200.xlsx` | 2 CPU, 8 GPU, 5 NIC, 200G — converged |
| `2-4-5-400` | `input/sample-2-4-5-400.xlsx` | 2 CPU, 4 GPU, 5 NIC, 400G — depopulated `2-8-5-200`, identical fabric |
| `2-8-9-400` | `input/sample-2-8-9-400.xlsx` | 2 CPU, 8 GPU, 9 NIC, 400G — converged |
| `2-8-5-400` | `input/sample-2-8-5-400.xlsx` | 2 CPU, 8 GPU, 5 NIC, 400G — converged, N/S + E/W split at larger deployments |
| `2-4-5-800` | `input/sample-2-4-5-800.xlsx` | 2 CPU, 4 GPU, 5 NIC, 800G — multi-tier dedicated-GPU dual-plane |
| `2-8-9-800` | `input/sample-2-8-9-800.xlsx` | 2 CPU, 8 GPU, 9 NIC, 800G — dual-plane (CSL + GSL) |
| `2-8-9-400-SP` | `input/sample-2-8-9-400-SP.xlsx` | 2 CPU, 8 GPU, 9 NIC, 400G — dedicated-GPU single-plane |
| `2-2-3-400` | `input/sample-2-2-3-400.xlsx` | 2 CPU, 2 GPU, 3 NIC, 400G — converged |
| `2-2-1-NA` | `input/sample-2-2-1-NA.xlsx` | 2 CPU, 2 GPU, 1 NIC — inference only, no E/W fabric |
| `2-4-1-NA` | `input/sample-2-4-1-NA.xlsx` | 2 CPU, 4 GPU, 1 NIC — inference only, no E/W fabric |
| `2-8-1-NA` | `input/sample-2-8-1-NA.xlsx` | 2 CPU, 8 GPU, 1 NIC — inference only, no E/W fabric |

These sample files have `site_name` set to `sample` so they import to their own
directory (`input/<arch>/sample/`) without overwriting the committed defaults.

Every shipped example has routed storage uplinks. For L2 storage, with or
without EVPN multihoming, see the guide's
[Choosing a storage workbook](docs/EXCEL_CONFIGURATION_GUIDE.md#choosing-a-storage-workbook).

**Largescale samples** — for each architecture there is also a
`input/largescale-<arch>.xlsx` sized to the largest scale verified in Air using
this repo, including `2-8-5-400` (see [`docs/ARCH_SUPPORT_MATRIX.md`](docs/ARCH_SUPPORT_MATRIX.md) for
the exact SU/node/GPU counts). Deploy one the same way, e.g.:

```bash
make deploy EXCEL=input/largescale-2-8-9-800.xlsx
```

To deploy a sample as-is:
```bash
make deploy EXCEL=input/sample-2-8-5-200.xlsx
```

To customize, copy a sample and edit:
```bash
cp input/sample-2-8-5-200.xlsx ~/my-deployment.xlsx
# Edit the Excel, then:
make deploy EXCEL=~/my-deployment.xlsx
```

**Reference templates** (the committed defaults — do not edit directly):

| Architecture | Template |
|---|---|
| `2-4-3-200` | `input/2-4-3-200/default/2-4-3-200.xlsx` |
| `2-8-5-200` | `input/2-8-5-200/default/2-8-5-200.xlsx` |
| `2-4-5-400` | `input/2-4-5-400/default/2-4-5-400.xlsx` |
| `2-8-9-400` | `input/2-8-9-400/default/2-8-9-400.xlsx` |
| `2-8-5-400` | `input/2-8-5-400/default/2-8-5-400.xlsx` |
| `2-4-5-800` | `input/2-4-5-800/default/2-4-5-800.xlsx` |
| `2-8-9-800` | `input/2-8-9-800/default/2-8-9-800.xlsx` |
| `2-8-9-400-SP` | `input/2-8-9-400-SP/default/2-8-9-400-SP.xlsx` |
| `2-2-3-400` | `input/2-2-3-400/default/2-2-3-400.xlsx` |
| `2-2-1-NA` | `input/2-2-1-NA/default/2-2-1-NA.xlsx` |
| `2-4-1-NA` | `input/2-4-1-NA/default/2-4-1-NA.xlsx` |
| `2-8-1-NA` | `input/2-8-1-NA/default/2-8-1-NA.xlsx` |

Each template is pre-configured with default values. Update the sheets for your deployment:

- **Deployment** -- `site_name`, `architecture`, LDAP toggle, Air options, Cumulus versions
- **Switch Data** -- switch hostnames, ZTP MAC addresses, management IPs, per-switch loopback (router-id follows it) / ASN overrides (see [`docs/LOOPBACKS.md`](docs/LOOPBACKS.md))
- **Host Data** -- server hostnames, MAC addresses, management and data-plane IPs
- **Network Data** -- VLAN IDs, subnets, VRFs, port profiles
- **Wiremap** -- every physical cable connection
- **Derived** -- read-only: topology settings derived from the wiremap (`gpu_planes`, `convergence`)

See the [Excel Configuration Guide](docs/EXCEL_CONFIGURATION_GUIDE.md) for detailed field-by-field documentation.

### Step 2 -- Configure Air credentials (only if deploying to NVIDIA Air)

> **Skip this step if you are deploying to physical hardware only** — jump to
> Step 3 and use the `make switch-ztp-deploy` path instead of `make deploy`.
> You do not need an NGC account or Air credentials for physical-only
> deployments.

Run the onboarding wizard:

```bash
make air-setup
```

The wizard prompts for your NGC API key, which Air instance to use (public Air at `https://dsx-air.nvidia.com` vs. internal `https://inside.dsx-air.nvidia.com`), optional username, SSH key path, and a **vault password** you choose. The vault password encrypts the credentials file at rest (`.era-secrets/air-secrets.yml`). If you choose to save it to `.era-secrets/vault-pass`, subsequent `make` commands use it automatically. If you skip saving it, you will be prompted for it each time. The `.era-secrets/` directory is gitignored. Every arch/site in this checkout reads from that single shared vault — no per-deployment credential setup needed.

For one-off overrides (e.g. CI), export `AIR_API_KEY` / `AIR_BASE_URL` as shell environment variables instead of running the wizard.

> **Required before your first Air deploy — register your SSH public key in Air.**
> `make air-setup` only records the *local* path to your SSH key; it does not
> upload it. Air grants jump-host/node access based on keys registered in the
> web UI, so before `make deploy` you must add your **public** key at
> `https://dsx-air.nvidia.com` → **Settings → SSH Keys** (or the matching
> internal URL). Verify (and auto-inject if missing) with:
>
> ```bash
> make air-ssh-check ARCH=<arch>            # report SSH access to jump hosts
> make air-ssh-check ARCH=<arch> FIX=1      # inject your key if auth fails
> ```
>
> Skipping this is the most common first-run failure: the sim creates fine, then
> SSH to the jump host fails. See [docs/AIR_DEPLOYMENT_GUIDE.md](docs/AIR_DEPLOYMENT_GUIDE.md) Step 4.

### Step 3 -- Deploy

Pick the path that matches your target:

**Deploying to NVIDIA Air (virtual simulation):**

```bash
# Fastest path (recommended for Air): configs are injected at boot via Air
# Node Instructions — no DHCP/HTTP ZTP wait. Switches + servers come up
# already configured (~2-3 min after the sim reaches LOADED).
make deploy EXCEL=/path/to/your-config.xlsx NOZTP=1

# Standard ZTP path: switches fetch their configs over DHCP/HTTP after boot
# (5-10 min per switch). Use this to exercise the real ZTP server flow.
make deploy EXCEL=/path/to/your-config.xlsx

# Switch fabric only — server VMs OMITTED from the sim entirely (smaller/faster
# sim, less Air budget). Full switch config still applies; server-facing ports
# are kept as unconnected stubs. Validate with `make validate-all` (Servers → N/A).
make deploy-switches-only EXCEL=/path/to/your-config.xlsx

# Server VMs still in the sim, but skip their config (run
# make deploy-servers-via-jump afterwards to configure them)
make deploy-exclude-servers EXCEL=/path/to/your-config.xlsx
```

> **`NOZTP=1` is the quickest way to stand up an Air sim.** It skips the ZTP
> server setup (steps 7-8 below) and delivers configs as Node Instructions
> that apply via `era-apply.service` shortly after boot. Don't SSH in or run
> validation until that apply window passes (~2-3 min after LOADED), or a
> manual change can be overwritten by the deferred apply.

**Deploying to physical hardware only (no Air):**

> **Prerequisite:** Your OOB server (management host) must be running and reachable
> before you power on any switches. ZTP relies on the OOB server to hand out DHCP
> leases and serve config scripts. See [`docs/OOB_SERVER_SETUP.md`](docs/OOB_SERVER_SETUP.md)
> for setup instructions. **Do not power on switches until the OOB server is ready.**

```bash
# Validate + import the Excel
make validate-excel EXCEL=/path/to/your-config.xlsx
make import EXCEL=/path/to/your-config.xlsx

# Generate inventory, configs, and topology
make generate

# Deploy via ZTP to your physical fabric (requires a reachable ZTP server —
# see docs/OOB_SERVER_SETUP.md and docs/ZTP_MODES.md for preparing one)
make switch-ztp-deploy

# Confirm every switch took its config (direct SSH from this controller)
make validate-ztp-direct
```

> **Physical ZTP is supported in nc-v9.** Set `deploy_in_air = No` on the
> Deployment sheet, fill in each switch's **ZTP MAC Address** on Switch Data,
> and give it a mgmt IP inside its OOB VLAN subnet. The ZTP server then
> reserves that IP for that MAC and serves its config; no Air nodes, air-mgmt
> network or `air-connect.py` are involved. See
> [`docs/ZTP_MODES.md`](docs/ZTP_MODES.md#physical-ztp).
> The generated configuration is tested; a live ZTP boot on physical switches
> has not been run for this release.

> **No ZTP server? Apply the generated configs directly.** `make generate` writes
> ready-to-run NVUE CLI scripts to `output/<arch>/<site>/configs/*.sh` — one per
> switch. You can SCP-and-run or console-paste them without ZTP or Ansible at all.
> See [Applying Pre-built Configs Manually to Physical Switches](#applying-pre-built-configs-manually-to-physical-switches) below.

> **Re-generating into the same site prunes its own leftovers.** When a node is
> renamed or set to `Enabled=No` in the Excel, the last step of `make generate`
> deletes the `host_vars/<node>.yml`, `configs/<node>-config.sh` and
> `topology/node-instructions/<node>.sh` that an earlier run wrote for it
> (tracked in `output/<arch>/<site>/generated-manifest.json`). Files it did not
> write are reported and left alone; `secrets.yml`, `hosts`, `group_vars/` and
> the topology JSON are never touched. Preview with
> `python3 scripts/prune_stale_artifacts.py --arch <arch> --site <site> --dry-run --adopt-all`
> or see `make help-generate`.

Both Air commands run the same pipeline:

1. Validates the Excel file (structure, IPs, ports, duplicates)
2. Imports the Excel (copies to `input/<arch>/<site>/`, sets context)
3. Generates Ansible inventory, NVUE switch configs, and Air topology
4. Creates an NVIDIA Air simulation and configures SSH access
5. Configures the OOB server (gateway/routing)
6. Configures LDAP (if enabled in Excel)
7. Generates switch configs on the ZTP server
8. Sets up the ZTP server (dnsmasq + nginx)

`make deploy` also injects server configuration (hostname, netplan, lldp) as
Air Node Instructions in step 4, so servers are fully configured on first boot.
Use `make deploy-exclude-servers` if you want to skip server config and run
`make deploy-servers-via-jump` separately afterwards.

You will be prompted to confirm before deployment begins.

### Step 4 -- Wait for ZTP to complete

> **Be patient.** ZTP takes time — switches must boot, download their config, apply it,
> and reboot. This is normal and expected. Do not interrupt the process or re-run
> deployment commands while ZTP is in progress.

After `make deploy` finishes, the switches in the Air simulation will pick up their
configurations automatically. The timeline:

- **Switches**: a core switch commonly needs **12–15 minutes**; an OOB switch is much
  faster. ZTP is boot → DHCP → download config → apply → reboot, and a core carries
  roughly 1900 config lines against an OOB switch's ~280, so the two are not
  comparable. Measured in CI: both cores were **still converging at the 10-minute
  mark** on healthy runs.
- **Servers** (when using `make deploy`): 3–5 minutes for Node Instructions to run (boot → hostname + netplan + lldp)
- **Full simulation**: allow **up to 30 minutes** before suspecting a hang. That is a
  budget, not an expectation — a fast run finishes far sooner and costs nothing extra.

> **Not applicable to `NOZTP=1`.** With config pre-injected as Node Instructions and
> applied by a systemd unit on first boot, switches come up in roughly **90 seconds**.

Each switch goes through this sequence:

1. Boots and sends a DHCP request
2. Receives its IP address and the ZTP script URL
3. Downloads its NVUE config from the ZTP server (nginx)
4. Applies the config with `nv config apply`
5. Reboots with the final configuration

To check ZTP progress, SSH into a switch through the Air console and run:

```bash
cat /var/log/autoprovision    # ZTP log on the switch
```

> **Do not re-trigger ZTP at 10 minutes.** A core switch is normally still applying
> its config at that point, and `sudo ztp -r` restarts the run from the beginning.
> Only re-trigger when `/var/log/autoprovision` is **absent or empty after ~30
> minutes**, which indicates the switch never received the ZTP URL over DHCP —
> a different failure from a slow apply:
> `sudo ztp -r`

### Step 5 -- Validate

```bash
make validate-all
```

This runs seven validation phases (in order):
1. Topology validation (generated topology matches wiremap)
2. Config comparison (running switch config matches generated config)
3. ZTP validation (switches received correct configs via ZTP server)
4. Switch operational health (clean config apply + BGP sessions Established + EVPN ES/VNI + interface state)
5. Server validation (bonds, VLANs, connectivity, LLDP on all servers) — auto-reported **N/A** on switches-only sims
6. LLDP switch-to-host cabling vs the Wire Map (`validate-lldp-hosts`) — **N/A** on switches-only sims
7. LLDP switch-to-switch cabling vs the Wire Map (`validate-lldp-switches`; Air or physical expectations follow the workbook's `Deploy in Air`)

A failing phase is reported and the LLDP phases always run; only a failed config canary (phase 2) skips phases 3–5. `validate-all` exits non-zero at the end if any phase failed.

> **On-prem / physical note:** `make validate-all` and the individual
> `validate-config` / `validate-ztp` / `validate-switch-health` /
> `validate-servers` / `validate-ping-matrix` playbooks run **through the OOB
> jump host** (`hosts: jump`). A physical site keeps a jump host only if you
> point it at a real server (`dhcp-oob` in L2, `utility` in L3), so without one
> the suite **degrades to a near-no-op** rather than validating your gear. Use
> **`make validate-ztp-direct`** from a controller that can reach the switch
> mgmt IPs: it passes a switch only if it reports its own hostname and its
> generated config is applied, and fails the target otherwise. For BGP / EVPN
> state, inspect the switches directly. The **topology** phase (phase 1) is
> local and works regardless.

---

## Deployment Decision Matrix

Choose the right command based on where you are in the workflow:

| Command | Use When | What It Does |
|---------|----------|--------------|
| `make deploy EXCEL=... NOZTP=1` | **Fastest Air deploy** — want a configured sim quickly | Same all-in-one pipeline, but injects configs as Node Instructions at boot (no ZTP server, no DHCP wait) |
| `make deploy EXCEL=...` | Starting from scratch, deploying to **NVIDIA Air** | Validate + import + generate + Air sim + ZTP + server config (all-in-one; **Air only**) |
| `make deploy-switches-only EXCEL=...` | Want to test just the **switch fabric** — no server VMs | Switches-only / no-ZTP Air sim: server VMs omitted, full switch config applied, server-facing ports left as stubs (smaller sim, less budget) |
| `make deploy-exclude-servers EXCEL=...` | Air deploy without server config | Same as `make deploy` but skips server Node Instructions (server VMs stay in the sim) |
| `make switch-ztp-deploy` | Deploying to **physical hardware** (or Air sim already exists) | generate + OOB setup + LDAP + ZTP server setup + status page |
| `make air-full-deploy` | Excel already imported, need to (re)deploy to Air | Generate + create Air sim + ZTP deploy |
| `make generate` | Just want to create configs without deploying | Excel to inventory + configs + topology |

---

## Deployment Context

Every architecture-specific command needs to know which architecture and site to target. This is managed through a **context** -- a saved `architecture + site` pair stored in `.era-context`.

- **Set automatically** by `make import` or `make deploy` (reads from the Excel Deployment sheet)
- **Set manually** with `make use ARCH=2-8-5-200 SITE=customer-a`
- **Override anytime** by passing `ARCH=` and/or `SITE=` to any command
- **View** with `make show-context`
- **Clear** with `make clear-context`

Once context is set, all commands work without parameters:

```bash
make use ARCH=2-8-5-200 SITE=lab-west    # set context once
make generate                             # uses saved context
make air-deploy                           # uses saved context
make switch-ztp-deploy                    # uses saved context
make validate-all                         # uses saved context
```

If `SITE` is not specified, it defaults to `default`.

**Case doesn't matter.** Variable names are accepted in any case —
`site=`, `Site=` and `SITE=` all reach `SITE`, and the same applies to every
operator-facing variable (`EXCEL`, `LDAP`, `NOZTP`, `SIM`, `FORCE`, `ON_AIR`, …). Values
are matched case-insensitively too: `arch=2-8-9-400-sp` resolves to
`2-8-9-400-SP`, `on_air=YES` means `ON_AIR=1`, and `site=CUSTOMER-A` finds an existing `customer-a` (an exact
directory always wins; a case-only match is applied with a warning naming both
spellings; `EXCEL=`-driven targets skip it because the arch comes from the
workbook, not the current context). One exception: `make secrets` refuses a
lower- or mixed-case `arch=`/`site=` and asks for `ARCH=`/`SITE=`, so a typo
cannot silently edit the shared template. All four of these are equivalent:

```bash
make generate ARCH=2-8-9-400-SP SITE=customer-a
make generate arch=2-8-9-400-SP site=customer-a
make generate arch=2-8-9-400-sp site=CUSTOMER-A
make generate ARCH=2-8-9-400-sp site=customer-a
```

If both spellings are given, the canonical uppercase form wins. A value that
matches nothing is passed through as typed, so error messages quote what you
actually wrote — and only *known* variables are aliased, so a typo like
`sight=lab` stays a typo rather than silently becoming a real setting.

---

## Direct vs Via-Server Commands

Some commands have two variants -- **direct** and **via-server**:

| Direct | Via-Server | Difference |
|--------|------------|------------|
| `make deploy-servers` | `make deploy-servers-via-jump` | How server configs are pushed |
| `make validate-ztp-direct` | `make validate-ztp` | How ZTP is validated |
| `make restart-ldap-direct` | `make restart-ldap` | How LDAP is restarted |

- **Direct**: Your machine SSHs directly to the switches/servers. Use this when you have direct network access (e.g., lab environment on the same network).
- **Via-server**: Commands go through the OOB jump host (`utility` in L3 OOB, `oob-server-01` in legacy L2) as an SSH jump host. Required for NVIDIA Air simulations, where your machine cannot reach switches directly.

`make validate-all` uses the via-server path automatically, since it is designed for post-deployment validation in Air.

---

## After ZTP Completes

Once `make deploy` or `make switch-ztp-deploy` finishes, the ZTP server is running and switches will auto-provision on their next boot. **Allow up to 30 minutes** for the full simulation to converge before running validation.

1. **Wait for ZTP** — cores commonly need 12–15 minutes, and were measured still converging at 10. Resist the urge to re-run commands; let the process complete.
2. **Check progress** by SSHing to individual switches (via Air console) and inspecting the log:
   ```bash
   cat /var/log/autoprovision
   ```
3. **Validate the deployment** (run after all switches have rebooted):
   ```bash
   make validate-all
   ```
   This confirms topology correctness, ZTP success, config accuracy, and server network configuration.
4. **Run the ping matrix** (optional, confirms full server-to-server connectivity):
   ```bash
   make validate-ping-matrix
   ```
5. **View Air simulation details** (SSH connection info, node status):
   ```bash
   make air-list
   ```

If a switch did not provision correctly, you can re-trigger ZTP manually from the Air console:

```bash
sudo ztp -r
```

---

## Validation

### Full validation

```bash
make validate-all         # Runs all seven phases below (via-server):
                          #   1. Topology vs wiremap
                          #   2. Running config vs generated config
                          #   3. ZTP status on switches
                          #   4. Switch operational health (apply/BGP/EVPN)
                          #   5. Server architecture (bonds, VLANs, connectivity)
                          #      — N/A on switches-only sims
                          #   6. LLDP switch-to-host vs Wire Map (N/A on switches-only)
                          #   7. LLDP switch-to-switch vs Wire Map
                          #   A failure never stops the LLDP phases; exit is non-zero at the end
```

### Individual validation commands

```bash
make validate-excel EXCEL=/path/to/file.xlsx   # Validate Excel before import
make validate-topology                          # Topology JSON matches wiremap
make validate-ztp-direct                        # ZTP success (direct SSH)
make validate-ztp                               # ZTP success (via the OOB jump host)
make validate-config                            # Running config vs generated config
make validate-servers                           # Server config (bonds, VLANs, connectivity)
make validate-lldp-hosts                        # Server NIC <-> switch port cabling vs Wire Map (LLDP)
make validate-lldp-switches                     # Switch <-> switch cabling vs Wire Map (LLDP, no servers needed)
make validate-ping-matrix                       # Full server-to-server ping matrix (all VLANs)
make validate                                   # Ansible playbook syntax check
```

---

## Makefile Commands

### Context Management

```bash
make import EXCEL=my-config.xlsx          # Import filled Excel (sets context automatically)
make import EXCEL=my-config.xlsx SITE=lab # Import with site name override
#   Site names use [A-Za-z0-9_-]; `.` and repeated/edge hyphens are folded
#   (`lab--2.x` → `lab-2-x`, with a warning) so import/generate/deploy agree.
make use ARCH=2-8-5-200                   # Set arch manually (SITE defaults to 'default')
make use ARCH=2-8-5-200 SITE=customer-a   # Set arch + custom site
make show-context                         # Show current arch/site
make clear-context                        # Remove saved context
```

### Full Deployment Workflows

```bash
make deploy EXCEL=/path/to/config.xlsx                   # Full pipeline: validate + import + generate + Air + ZTP + server config
make deploy-switches-only EXCEL=/path/to/config.xlsx     # Switch fabric only — server VMs omitted from the sim (validate-all reports Servers N/A)
make deploy-exclude-servers EXCEL=/path/to/config.xlsx   # Same but skips server config (server VMs stay; run deploy-servers-via-jump afterwards)
make air-full-deploy                                     # Generate + create Air sim + ZTP deploy
make switch-ztp-deploy                    # generate + OOB + LDAP + ZTP server + status page (Air sim must exist)
make switch-ztp-deploy LDAP=1             # Force LDAP even if not set in Excel
```

### Individual Steps

```bash
make generate                    # Generate configs + Air topology from imported Excel
make oob-setup                   # Configure OOB server (gateway/routing)
make ztp-setup                   # Setup ZTP server (dnsmasq + nginx)
make ztp-update                  # Regenerate configs and push to ZTP server
make deploy-servers              # Deploy server configs (direct SSH)
make deploy-servers-via-jump     # Deploy server configs (via the OOB jump host, for Air)
make push-switch-configs         # Push NVUE configs (bootstraps factory/expired password if needed)
make restart-ldap                # Restart LDAP on switches (via OOB)
make restart-ldap-direct         # Restart LDAP on switches (direct SSH)
```

### NVIDIA Air

```bash
make air-full-deploy             # Full pipeline: generate + air-deploy + switch-ztp-deploy
make air-auth-test               # Test Air API credentials and connectivity
make air-ssh-check               # Check SSH key/password auth to jump hosts
make air-ssh-check FIX=1         # Auto-inject SSH key if auth fails
make air-deploy                  # Create Air simulation and configure SSH
make air-destroy                 # Destroy Air simulation and clean up
make air-list                    # List Air simulations with SSH info
make air-budget                  # Check Air resource budget
make air-connect                 # Set Air SSH connection details manually
make air-show                    # Show current Air connection settings
```

### Topology

```bash
make topology                    # Generate Air topology JSON only
make validate-topology           # Validate topology against wiremap
```

### Utilities

```bash
make list-archs              # Show available architectures
make list-sites              # List existing sites
make inventory               # Show Ansible inventory summary
make ip-report               # Read-only report of every assigned IP (see below)
make validation-bundle       # Package a deployment for endorsement (see below)
make validate                # Validate Ansible playbook syntax
make validate-excel          # Validate Excel file structure, IPs, ports
make lint                    # Lint YAML and Python files
make status                  # Project status overview
make clean                   # Clean caches and temp files
```

#### IP assignment report

To see every IP the tool assigned — servers, switch loopbacks and SVIs, VRF
loopbacks, management addresses — without opening the workbook:

```bash
make generate ARCH=2-8-5-200      # the report reads generated artifacts
make ip-report ARCH=2-8-5-200     # optional: SITE=<name>
```

This writes `output/<arch>/<site>/reports/ip-assignments.xlsx` (one row per
device / interface / IP, plus a per-node sheet) and prints a preview.

The report is **read-only output**. It derives from the generated inventory and
topology and never writes back into `input/` — your Excel workbook stays the
single source of truth. To change an IP, edit the workbook and re-run
`make generate`; re-running `make ip-report` alone will not alter anything.

Column headers are copied from the Wire Map verbatim (`System Name (A)`,
`Port (A)`, `System Name (B)`, `Port (B)`), so any row can be traced back to the
sheet it came from.

#### Validation bundle

Package a completed deployment into a single `.zip` to send on for endorsement:

```bash
make validation-bundle ARCH=2-8-5-200          # or SITE=<name>
```

It writes the bundle next to the artifacts it packages:

```
output/<arch>/<site>/validation-bundle-<arch>-<site>-<timestamp>.zip
```

The run prints that path three ways — repo-relative, absolute, and as a
`file://` URI most terminals turn into a clickable link. Use `--out` on the
script directly to write it elsewhere:

```bash
python3 scripts/make_validation_bundle.py --arch 2-8-5-200 --out ~/acme-bundle.zip
```

The archive contains the rendered switch `configs/`, the generated `inventory/`, the
`topology/`, any `reports/`, the source `.xlsx`, and a `MANIFEST.txt` listing a
SHA-256 for every file so a reviewer can confirm nothing changed in transit. A preceding
`make validate-ztp` capture includes the DRB-required `nv show evpn multihoming` and
`nv show nve vxlan` evidence in `reports/raw/`.

**The bundle is built to be safe to send.** `output/` contains a plaintext
`group_vars/all/secrets.yml`, and an LDAP-enabled deployment renders its LDAP
secret into the switch config scripts. So the bundle:

1. never includes `secrets.yml`;
2. redacts every value from it wherever else that value appears; and
3. scans the staged files for anything credential-shaped and **fails the build**
   rather than packaging a suspected leak.

If step 3 trips, no archive is written and the offending `file:line` is printed.
That usually means a template started emitting a new secret — fix the template
(or extend the redaction rules in `scripts/make_validation_bundle.py`) rather
than working around the check.

> One caveat worth knowing: the redaction is value-based, so a password that is
> also a common word would be blanked wherever that word appears. The bundler
> warns when a single value matches many files — the fix is to change the
> password, not to weaken the scrub.

Bundles are gitignored; they are a per-run artifact, not reference output.

### Help

```bash
make help                    # All available commands
make help-switch-ztp-deploy  # Detailed help for a specific command
make help-generate
make help-air                # Air deployment quick-reference
```

---

## Project Structure

```
net-configurator/
├── input/
│   ├── <arch>/<site>/<arch>.xlsx   # Filled-out config template ('default' site committed; other sites gitignored)
│   ├── sample-<arch>.xlsx          # Ready-to-use per-arch samples (default scale)
│   └── largescale-<arch>.xlsx      # Ready-to-use per-arch samples (largest verified scale)
├── output/
│   └── <arch>/<site>/
│       ├── inventory/   # Generated Ansible inventory (hosts, host_vars, group_vars)
│       ├── configs/     # Generated NVUE CLI scripts (.sh) — one per switch
│       └── topology/    # Generated NVIDIA Air topology JSON
├── roles/               # Ansible roles: switch fabric (cl/cs/gl/gs/csl/gsl/core/oob-switch) + server, OOB, ZTP, LDAP
├── playbooks/           # Ansible playbooks (generate, deploy, validate-*)
├── scripts/             # Python tooling (excel_parser, topology_generator, air-*, validate_excel, …)
│   └── airlib/          # NVIDIA Air API client library
├── docs/                # Documentation
├── Makefile             # Primary interface — run 'make help' for all commands
└── .era-context         # Saved deployment context (gitignored)
```

---

## Secrets Management

All passwords are stored in `output/<arch>/<site>/inventory/group_vars/all/secrets.yml`:

```yaml
switch_ansible_password: "Cumu1usLinux!"   # SSH to switches
switch_bootstrap_password: "cumulus"       # Factory / first-login password (optional; default cumulus)
server_ansible_password: "nvidia"          # SSH to servers
ansible_become_password: "nvidia"          # sudo (deploy-servers, deploy-servers-via-jump, ztp-setup, oob-setup, restart-ldap-direct still prompt)
switch_password: "Cumu1usLinux!"           # Password set on switches during ZTP
ldap_admin_password: "Ldap@123"            # LDAP bind password
ldap_user_default_password: "Cumu1usLinux!"  # Default LDAP user password
status_page_username: "era"                # Report / status-page basic-auth user
status_page_password: "CHANGE_ME"          # Report / status-page basic-auth password
```

The default values above are placeholders for development and Air simulations. For production deployments, change these passwords and encrypt the file with Ansible Vault — `make secrets` does both interactively:

```bash
make secrets                          # shared template inventories/secrets.yml (seed for new arch/sites)
make secrets ARCH=2-8-5-200 SITE=x    # one deployment's copy (ARCH is optional here on purpose)
```

Existing sites keep their own `secrets.yml` when the shared template changes.
If Step 0b still reports a placeholder, run `make secrets` with the `ARCH` and
`SITE` from the error path. [Troubleshoot a site password](docs/SECRETS_AND_VAULT.md#step-0b-still-reports-a-placeholder-after-you-set-a-password).

The wizard prompts for active keys, skips both LDAP passwords when deployment settings disable LDAP, and lets shared-template authors skip LDAP (default no). Deployment mode checks the workbook and generated inventory; unknown deployment state still requires a valid LDAP user password. It rejects switch passwords that fail the ERA switch-password policy on the spot (same rules as `make generate`), offers `ansible-vault encrypt` at the end, and re-runs safely on an already-encrypted file. See `make help-secrets`.

> **Report / status-page server.** Off by default (`status_page_enabled: No` in every
> shipped workbook). When `status_page_enabled: Yes` is set in the
> Excel Deployment sheet, the deploy stands up an HTTP server on the `[jump]`
> host (`utility` in L3 OOB, `dhcp-oob` in legacy L2) that
> serves the ZTP status page and the validation reports at `/reports/`. It is
> protected by HTTP basic auth using `status_page_username` / `status_page_password`
> above. The shipped `CHANGE_ME` is refused: with the page enabled, `make generate`
> and the deploy stop until `status_page_password` is a real, dedicated password
> (not a placeholder, not a switch password) — Air and physical alike, and the
> development opt-in does not waive it. There is no fallback to any other secret.
> With the page off, nginx serves only the unauthenticated, OOB-subnet-restricted ZTP
> endpoints (`/scripts/`, `/configs/`, `/authorized_keys`); the dashboard, `/reports/`,
> `/licenses/` and `/images/` return 404, and the deploy removes a dashboard and
> `.htpasswd` left by an earlier enabled install.

> **Ansible output is sensitive.** `no_log` does not hide every secret. Run
> without `-v` flags, leave `ANSIBLE_LOG_PATH` unset, and keep captured output
> and CI logs access-restricted. See
> [SECURITY.md → Ansible output and logs are sensitive](SECURITY.md#ansible-output-and-logs-are-sensitive).

### Encrypt with Ansible Vault (recommended for production)

```bash
# Encrypt
ansible-vault encrypt output/2-8-5-200/default/inventory/group_vars/all/secrets.yml

# Run commands with vault password
export ANSIBLE_VAULT_PASSWORD_FILE=~/.vault_pass
make switch-ztp-deploy
```

When no explicit vault source is set, `.era-secrets/vault-pass` is discovered
automatically by the Makefile wrapper.

See [docs/SECRETS_AND_VAULT.md](docs/SECRETS_AND_VAULT.md) for full details.

---

## Documentation

### Getting Started
- **[Excel Configuration Guide](docs/EXCEL_CONFIGURATION_GUIDE.md)** -- How to fill out the Excel template (every field explained)
- **[Air Deployment Guide](docs/AIR_DEPLOYMENT_GUIDE.md)** -- Step-by-step NVIDIA Air deployment walkthrough

### ZTP and Deployment
- **[ZTP Setup](docs/MULTI_INTERFACE_ZTP.md)** -- Zero Touch Provisioning details
- **[ZTP Validation](docs/ZTP_VALIDATION.md)** -- Testing and troubleshooting ZTP
- **[OOB Server Setup](docs/OOB_SERVER_SETUP.md)** -- Gateway/routing for Air and lab environments
- **[ZTP Modes](docs/ZTP_MODES.md)** -- ZTP configuration options
- **[ZTP Interface Configuration](docs/ZTP_INTERFACE_CONFIGURATION.md)** -- dnsmasq interface setup for ZTP
- **[ZTP MAC Addresses](docs/ZTP_MAC_ADDRESSES.md)** -- MAC address handling for ZTP reservations

### Security and Configuration
- **[Secrets and Vault](docs/SECRETS_AND_VAULT.md)** -- Password management and encryption
- **[LDAP Setup](docs/LDAP_CONFIGURATION.md)** -- Optional centralized authentication
- **[DNS Setup](docs/DNSMASQ_INTERFACE_SETUP.md)** -- dnsmasq configuration
- **[Ansible Sudo Setup](docs/ANSIBLE_SUDO_SETUP.md)** -- Configuring passwordless sudo for Ansible

### Development
- **[Testing](tests/README.md)** -- Unit tests and validation
- **[Scripts README](scripts/README.md)** -- Utility scripts reference
- **[NVUE Version Compatibility](docs/NVUE_VERSION_COMPAT.md)** -- NVUE syntax changes across Cumulus versions

---

## Security Considerations

### SSH Host Key Verification

SSH host key checking is **disabled by default** across this project. This is intentional for NVIDIA Air simulation and ZTP environments, where switches are frequently reprovisioned and their host keys change on every rebuild. Strict host key checking in these environments would cause constant connection failures and break automated workflows.

The settings that control this behavior:

- **`ansible.cfg`** -- `host_key_checking = False` (line 6) disables Ansible's built-in check, and `StrictHostKeyChecking=no` in `ssh_args` (line 26) disables the OpenSSH-level check. Both also suppress known_hosts warnings via `/dev/null`.
- **`scripts/airlib/ssh.py`** -- The `SSH_STRICT_OFF` constant passes the same `-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null` flags to SSH commands issued by the Air deployment scripts; `build_ssh_command()` starts every command with it.
- **`playbooks/validate-config.yml`** -- The switch connections run `sshpass -e ssh $OPTS` from the jump host, and `OPTS` sets `StrictHostKeyChecking=no` and `UserKnownHostsFile=/dev/null`. `ansible.cfg` does not apply to these commands.
- **`playbooks/push-switch-configs.yml`** -- The first play (bootstrap switch password) runs its probe and password change with `sshpass`/`expect` from the host running the tool, using `_ssh_opts`, which sets the same two options. The later plays use Ansible's own connection, which follows `ansible.cfg`.
- Several other playbooks and probe scripts, and `playbooks/vars/air_proxy.yml` for Air runs, also pass `StrictHostKeyChecking=no` on their own SSH commands.

Editing `ansible.cfg` alone does not turn host-key checking on for the commands that set these options themselves, and the tool has no single setting that does. Turning it on everywhere means changing each of those commands and pre-populating `~/.ssh/known_hosts`; that configuration is not shipped or tested. On production hardware, run the tool only over a trusted, isolated management network (see [`SECURITY.md`](SECURITY.md)).

---

## Troubleshooting

> **OOB node names — L3 (default) vs legacy L2.** Some recovery/SSH commands in
> this guide and in `docs/MANUAL_FALLBACK_GUIDE.md` / `docs/AIR_DEPLOYMENT_GUIDE.md`
> still use the **legacy L2** OOB node names. All shipped templates default to
> **L3 OOB**, where those nodes are renamed — substitute as you read:
> `oob-server-01` → **`utility`**, `dhcp-oob` → **`external-dhcp`** (NAT host:
> `external-conn`). If your deployment set `oob_uplink_mode=l2`, use the legacy
> names as written.

### Import and Generate Errors

**"Excel not found" or file path errors**
- Verify the path to your Excel file is correct and the file exists
- Use an absolute path if a relative path is not resolving

**"architecture key not found"**
- Open the Excel file and confirm the Deployment sheet has an `architecture` row
- The value must be one of the architectures `make list-archs` prints (12 in this release)

**"SameFileError" during import**
This happens when your Excel file already lives at the exact destination
path `make import` wants to copy it to — typically because you edited
it in place at `input/<arch>/<site>/<arch>.xlsx`. Two options:
- **Skip import and go straight to generate:** `make use ARCH=<type> SITE=<site>` then `make generate` — the Excel is already where the parser expects it.
- **Copy the source elsewhere first:** `cp input/2-8-5-200/default/2-8-5-200.xlsx /tmp/my-config.xlsx && make import EXCEL=/tmp/my-config.xlsx`

**`make import` put my file in the wrong site**
`make import` picks the destination site in this order: an explicit
`SITE=<name>` (`--site`) wins; otherwise, if the file already lives under
`input/<arch>/<site>/`, that folder name is used (a warning is printed when
the Excel's `site_name` cell disagrees); only for a file outside `input/`
does the **`site_name` cell on the Deployment sheet** decide, falling back
to `default` behind a confirmation prompt. If you want a file from elsewhere
to land at `input/2-8-5-200/customer-acme/`, pass `SITE=customer-acme` or
set `site_name: customer-acme` before importing.

**Ansible syntax errors during generate**
- Run `make validate-excel EXCEL=/path/to/file.xlsx` to check for invalid data
- Review the error message -- it usually points to a specific variable or sheet
- Common causes: empty required fields, invalid IP addresses, duplicate hostnames

### A host bond on a core/CSL switch is down with a BPDU-guard violation

Every N/S host-facing bond (`cpu`, `support`, custom server profiles) on the
core / CSL role is generated as an STP edge port with BPDU guard (ADR-0046):

```
nv set interface bond1s0,... bridge domain br_default stp admin-edge enabled
nv set interface bond1s0,... bridge domain br_default stp bpdu-guard enabled
```

If the host behind such a bond sends a BPDU (a bridged VM, a mis-cabled switch
under the rack, a lab device on a compute port), Cumulus Linux puts the bond
into `protodown` with reason `stp` and leaves it there — this is the intended
outcome, not a fault in the generated config. To recover after fixing the
device:

```bash
nv action clear interface <bond> bridge domain br_default stp bpduguardviolation
```

If the interface was removed from the bridge while protodown, clear the Linux
state directly: `ip link set <bond> protodown off protodown_reason stp off`.
ISL, uplink, GPU and storage interfaces are never BPDU-guarded.

### Applying Pre-built Configs Manually to Physical Switches

The `output/<arch>/default/configs/` directory contains ready-to-run NVUE CLI
scripts for each switch. To apply them without ZTP or Ansible:

> **Switch starting state:** Switches should be at factory defaults (or freshly
> reset via `nv config detach && nv config replace factory`). If a switch already
> has a partial config applied, run the factory reset first, then apply the script.

1. **Replace placeholder passwords first** — edit
   `output/<arch>/default/inventory/group_vars/all/secrets.yml` and replace
   all placeholder values (`Cumu1usLinux!`, `nvidia`, etc.) before touching
   real hardware.
2. **Apply the config** — two options:

   **Option A — SCP and run (SSH access required):**
   ```bash
   scp output/2-8-5-200/default/configs/core-01-config.sh admin@<switch-mgmt-ip>:~/
   ssh admin@<switch-mgmt-ip>
   chmod +x core-01-config.sh
   ./core-01-config.sh
   ```

   **Option B — Console and paste (no network access required):**
   Open a console session to the switch and paste the contents of
   `core-01-config.sh` directly into the NVUE CLI. The `nv set ...`
   commands can be pasted line by line or in bulk.
3. **Review and apply the staged config:**
   ```bash
   nv config diff    # review what will change
   nv config apply   # apply it
   ```
4. Repeat for each switch (`core-02`, `oob-switch-01`, etc.).

### ZTP Issues

**Switches not provisioning?**
```bash
# On the ZTP server (external-dhcp in L3 OOB, dhcp-oob in legacy L2):
sudo cat /var/lib/misc/dnsmasq.leases         # Check DHCP leases
sudo tail -f /var/log/nginx/ztp-access.log    # Check if switches are downloading configs

# On the switch (via Air console):
cat /var/log/autoprovision                    # ZTP log on the switch

# Automated check:
make validate-ztp                  # Validate via ZTP server
```

**Configuration errors?**
```bash
make validate                                 # Validate playbook syntax
cat output/<arch>/<site>/configs/core-01-config.sh  # Review generated config
```

**Network connectivity issues?**
```bash
# Verify MACs match between inventory and actual switch:
cat output/<arch>/<site>/inventory/host_vars/<switch>.yml
sudo cat /etc/dnsmasq.d/ztp.conf              # Check DHCP reservations on ZTP server
```

### Air Issues

**SSL certificate error on macOS (`CERTIFICATE_VERIFY_FAILED`)?**

Python on macOS does not use the system keychain by default. Install
the `certifi` certificate bundle inside your venv:

```bash
pip install certifi
```

Then retry the failed command.

**Air API authentication failing?**
```bash
make air-auth-test     # Test credentials and connectivity
```
- Verify your NGC API key (set via `make air-setup`) is correct and not expired — keys start with `nvapi-`
- Verify the Air instance URL is correct — re-run `make air-setup` and pick `[3] air_url` to update it

**Cannot SSH to Air nodes?**
```bash
make air-ssh-check         # Diagnose SSH key + password auth to jump hosts
make air-ssh-check FIX=1   # Auto-inject your SSH key if auth fails
make air-list              # Show SSH connection info for all nodes
make air-show              # Show current Air connection settings
```
- Ensure your SSH key path (set via `make air-setup`) matches the key registered in NGC
- If using a passphrase-protected key, load it into the agent: `eval $(ssh-agent) && ssh-add ~/.ssh/id_ed25519`
- If using an NGC Service API key (not personal), run `make air-ssh-check FIX=1` to inject your key
- `air-ssh-check` names the failing host and prints the real `ssh` exit code
  and stderr. It only points at `secrets.yml` when the password was genuinely
  rejected — if password auth succeeded, the credential is not the problem

**Validation returning NODATA, or can't reach switches from the jump host?**
The jump host needs its own `sshpass` for the second hop (jump host → switch),
and Air's image doesn't ship one. `make air-ssh-check FIX=1` checks for it and
installs it.

**Automated Air deploy failing mid-pipeline?** Fall back to the manual
procedure: [`docs/MANUAL_FALLBACK_GUIDE.md`](docs/MANUAL_FALLBACK_GUIDE.md)
(legacy L2 OOB only). You upload the topology through the Air web UI, SSH
into `dhcp-oob`, and
run the Ansible roles by hand from there. Slower, but every step is
inspectable.

### LDAP Issues

```bash
make restart-ldap                             # Restart LDAP on switches (via OOB)
ldapsearch -x -H ldap://<server-ip>          # Test LDAP server directly
```

### Validation Failures

After deploying, `make validate-all` runs the full validation suite in seven
phases: topology, running-config comparison, ZTP, switch health, server
checks, and LLDP cabling (switch-to-host, then switch-to-switch). When a stage fails, run the individual targets to narrow it down:

```bash
make validate-topology     # Air topology vs. wiremap
make validate-config       # Running switch config vs. generated config
make validate-ztp          # ZTP status on switches
make validate-switch-health  # Switch apply/BGP/EVPN health
make validate-servers      # Server bonds, VLANs, connectivity
make validate-lldp-hosts   # Server NIC <-> switch port cabling vs Wire Map
make validate-lldp-switches  # Switch <-> switch cabling vs Wire Map
make validate-ping-matrix  # Full server-to-server ping matrix across VLANs
```

- **`validate-ping-matrix` exits non-zero with servers listed as `FETCHFAIL`
  or `NODATA`:** `FETCHFAIL` means the jump host could not fetch that
  server's results (timeout / ssh / sshpass) — a harness fault, not a
  data-plane verdict; `NODATA` means the server never produced results for
  this run. Neither is a pass. Collection runs in batches of
  `collect_batch_size` (32) concurrent SSH sessions; raise it with `-e` if
  the jump has headroom.

- **`validate-config` reports diffs:** the switch is running a config
  that differs from the freshly generated one. Re-push with
  `make push-switch-configs`, or for a ZTP deployment re-run
  `make ztp-update` then reboot the affected switch. Cosmetic ordering
  differences (NVUE re-orders some stanzas on apply) are normalized by
  the comparison and should not be reported — if you see them, confirm
  you regenerated configs after the last Excel change.
- **`validate-servers` shows missing bonds or VLANs:** the server-side
  config did not land. Re-run `make deploy-servers` (direct SSH) or
  `make deploy-servers-via-jump` (Air, via the OOB jump host).
- **`validate-ping-matrix` flags failures:** confirm the VRF routing
  rules. Each host is in the VRF of its role's VLAN (compute: CPU,
  support: Support, storage: Storage, from the Network Data sheet); hosts
  in the same VRF can cross-ping. Pings between VRFs (e.g. a Support or
  Storage VLAN in its own VRF, the isolated GPU/East-West network, OOB)
  are *expected* to fail, and count as isolated only when ping ran and
  reported the loss; a probe that could not run (SSH, bind or route error,
  no ping output) is reported as a probe error and fails. Every ping's
  command, exit code and statistics line is in `ping-matrix-probes.txt`
  beside the report. On the
  dual-plane `2-8-9-800` architecture, GPU↔GPU pings *across* planes
  are also expected to fail, since each plane is a separate fabric.
- **`validate-topology` fails:** the generated topology references a
  port the wiremap does not define, or a link endpoint names a node that is
  not in the topology (e.g. a switch set to `Enabled=No` on the Switch Data
  tab while its Wiremap rows remain). Regenerate with `make generate` and
  confirm the Wiremap sheet matches your node list.

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE)
file for the full text.

> SPDX-License-Identifier: MIT
> Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES.
