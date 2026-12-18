#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
# NVUE CLI Configuration for gl-plane1-06
# Generated: 2026-10-21T11:40:11Z
# Format: NVUE CLI commands (GSL - GPU Spine/Leaf, plane 1)
#============================================================================
# Bridge and VLAN
#============================================================================
nv set bridge domain br_default type vlan-aware
nv set bridge domain br_default vlan 900 vni 4900
nv set bridge domain br_default vlan 901 vni 4901
nv set bridge domain br_default vlan 902 vni 4902
nv set bridge domain br_default vlan 903 vni 4903
nv set bridge domain br_default vlan 904 vni 4904
nv set bridge domain br_default vlan 905 vni 4905
nv set bridge domain br_default vlan 906 vni 4906
nv set bridge domain br_default vlan 907 vni 4907

#============================================================================
# EVPN
#============================================================================
nv set evpn state enabled
nv set evpn route-advertise svi-ip enabled

#============================================================================
# Interfaces - eth0 (mgmt), loopback, breakout, GPU access ports, SVI
#============================================================================
nv set interface eth0 type eth
nv set interface eth0 vrf mgmt

nv set interface lo ipv4 address 10.1.1.6/32
nv set interface lo type loopback

# 2x breakout on GPU access ports + ISL ports
nv set interface swp1,swp2,swp3,swp4,swp5,swp6,swp7,swp8,swp9,swp10,swp11,swp12,swp13,swp14,swp15,swp16,swp17,swp18,swp19,swp20,swp21,swp22,swp23,swp24,swp25,swp26,swp27,swp28,swp29,swp30,swp31,swp32,swp33,swp34,swp35,swp36,swp37,swp38,swp39,swp40,swp41,swp42,swp43,swp44,swp45,swp46,swp47,swp48,swp49,swp50,swp51,swp52,swp53,swp54,swp55,swp56,swp57,swp58,swp59,swp60,swp61,swp62,swp63,swp64 link breakout 2x

nv set interface swp1s0,swp1s1,swp2s0,swp2s1,swp3s0,swp3s1,swp4s0,swp4s1,swp5s0,swp5s1,swp6s0,swp6s1,swp7s0,swp7s1,swp8s0,swp8s1,swp9s0,swp9s1,swp10s0,swp10s1,swp11s0,swp11s1,swp12s0,swp12s1,swp13s0,swp13s1,swp14s0,swp14s1,swp15s0,swp15s1,swp16s0,swp16s1,swp17s0,swp17s1,swp18s0,swp18s1,swp19s0,swp19s1,swp20s0,swp20s1,swp21s0,swp21s1,swp22s0,swp22s1,swp23s0,swp23s1,swp24s0,swp24s1,swp25s0,swp25s1,swp26s0,swp26s1,swp27s0,swp27s1,swp28s0,swp28s1,swp29s0,swp29s1,swp30s0,swp30s1,swp31s0,swp31s1,swp32s0,swp32s1,swp33s0,swp33s1,swp34s0,swp34s1,swp35s0,swp35s1,swp36s0,swp36s1,swp37s0,swp37s1,swp38s0,swp38s1,swp39s0,swp39s1,swp40s0,swp40s1,swp41s0,swp41s1,swp42s0,swp42s1,swp43s0,swp43s1,swp44s0,swp44s1,swp45s0,swp45s1,swp46s0,swp46s1,swp47s0,swp47s1,swp48s0,swp48s1,swp49s0,swp49s1,swp50s0,swp50s1,swp51s0,swp51s1,swp52s0,swp52s1,swp53s0,swp53s1,swp54s0,swp54s1,swp55s0,swp55s1,swp56s0,swp56s1,swp57s0,swp57s1,swp58s0,swp58s1,swp59s0,swp59s1,swp60s0,swp60s1,swp61s0,swp61s1,swp62s0,swp62s1,swp63s0,swp63s1,swp64s0,swp64s1 type swp

# GPU access ports per rail - gpu_vlan_mode = per_rail
nv set interface swp11s0,swp11s1,swp12s0,swp12s1,swp27s0,swp27s1,swp28s0,swp28s1 bridge domain br_default access 900
# vlan900 SVI (rail0)
nv set interface vlan900 ipv4 address 192.168.0.7/24
nv set interface vlan900 vrf GPU
nv set interface vlan900 ipv4 vrr address 192.168.0.1/24
nv set interface vlan900 ipv4 vrr state enabled
nv set interface vlan900 ipv4 vrr vrr-state up
nv set interface vlan900 type svi
nv set interface vlan900 vlan 900
nv set interface swp9s0,swp9s1,swp10s0,swp10s1,swp25s0,swp25s1,swp26s0,swp26s1 bridge domain br_default access 901
# vlan901 SVI (rail1)
nv set interface vlan901 ipv4 address 192.168.1.7/24
nv set interface vlan901 vrf GPU
nv set interface vlan901 ipv4 vrr address 192.168.1.1/24
nv set interface vlan901 ipv4 vrr state enabled
nv set interface vlan901 ipv4 vrr vrr-state up
nv set interface vlan901 type svi
nv set interface vlan901 vlan 901
nv set interface swp7s0,swp7s1,swp8s0,swp8s1,swp23s0,swp23s1,swp24s0,swp24s1 bridge domain br_default access 902
# vlan902 SVI (rail2)
nv set interface vlan902 ipv4 address 192.168.2.7/24
nv set interface vlan902 vrf GPU
nv set interface vlan902 ipv4 vrr address 192.168.2.1/24
nv set interface vlan902 ipv4 vrr state enabled
nv set interface vlan902 ipv4 vrr vrr-state up
nv set interface vlan902 type svi
nv set interface vlan902 vlan 902
nv set interface swp5s0,swp5s1,swp6s0,swp6s1,swp21s0,swp21s1,swp22s0,swp22s1 bridge domain br_default access 903
# vlan903 SVI (rail3)
nv set interface vlan903 ipv4 address 192.168.3.7/24
nv set interface vlan903 vrf GPU
nv set interface vlan903 ipv4 vrr address 192.168.3.1/24
nv set interface vlan903 ipv4 vrr state enabled
nv set interface vlan903 ipv4 vrr vrr-state up
nv set interface vlan903 type svi
nv set interface vlan903 vlan 903
nv set interface swp3s0,swp3s1,swp4s0,swp4s1,swp19s0,swp19s1,swp20s0,swp20s1 bridge domain br_default access 904
# vlan904 SVI (rail4)
nv set interface vlan904 ipv4 address 192.168.4.7/24
nv set interface vlan904 vrf GPU
nv set interface vlan904 ipv4 vrr address 192.168.4.1/24
nv set interface vlan904 ipv4 vrr state enabled
nv set interface vlan904 ipv4 vrr vrr-state up
nv set interface vlan904 type svi
nv set interface vlan904 vlan 904
nv set interface swp1s0,swp1s1,swp2s0,swp2s1,swp17s0,swp17s1,swp18s0,swp18s1 bridge domain br_default access 905
# vlan905 SVI (rail5)
nv set interface vlan905 ipv4 address 192.168.5.7/24
nv set interface vlan905 vrf GPU
nv set interface vlan905 ipv4 vrr address 192.168.5.1/24
nv set interface vlan905 ipv4 vrr state enabled
nv set interface vlan905 ipv4 vrr vrr-state up
nv set interface vlan905 type svi
nv set interface vlan905 vlan 905
nv set interface swp15s0,swp15s1,swp16s0,swp16s1,swp31s0,swp31s1,swp32s0,swp32s1 bridge domain br_default access 906
# vlan906 SVI (rail6)
nv set interface vlan906 ipv4 address 192.168.6.7/24
nv set interface vlan906 vrf GPU
nv set interface vlan906 ipv4 vrr address 192.168.6.1/24
nv set interface vlan906 ipv4 vrr state enabled
nv set interface vlan906 ipv4 vrr vrr-state up
nv set interface vlan906 type svi
nv set interface vlan906 vlan 906
nv set interface swp13s0,swp13s1,swp14s0,swp14s1,swp29s0,swp29s1,swp30s0,swp30s1 bridge domain br_default access 907
# vlan907 SVI (rail7)
nv set interface vlan907 ipv4 address 192.168.7.7/24
nv set interface vlan907 vrf GPU
nv set interface vlan907 ipv4 vrr address 192.168.7.1/24
nv set interface vlan907 ipv4 vrr state enabled
nv set interface vlan907 ipv4 vrr vrr-state up
nv set interface vlan907 type svi
nv set interface vlan907 vlan 907

#============================================================================
# NVE / VxLAN
#============================================================================
nv set nve vxlan arp-nd-suppress enabled
nv set nve vxlan decapsulation dscp action preserve
nv set nve vxlan state enabled
nv set nve vxlan encapsulation dscp action copy
nv set nve vxlan source address 10.1.1.6

#============================================================================
# QoS - RoCE lossless for GPU traffic
#============================================================================
nv set qos roce state enabled
nv set qos roce mode lossless
nv set qos traffic-pool default-lossy memory-percent 10
nv set qos traffic-pool roce-lossless memory-percent 90

# GPU role - QoS PFC watchdog
nv set interface swp11s0,swp11s1,swp12s0,swp12s1,swp27s0,swp27s1,swp28s0,swp28s1 qos pfc-watchdog state enable
nv set interface swp9s0,swp9s1,swp10s0,swp10s1,swp25s0,swp25s1,swp26s0,swp26s1 qos pfc-watchdog state enable
nv set interface swp7s0,swp7s1,swp8s0,swp8s1,swp23s0,swp23s1,swp24s0,swp24s1 qos pfc-watchdog state enable
nv set interface swp5s0,swp5s1,swp6s0,swp6s1,swp21s0,swp21s1,swp22s0,swp22s1 qos pfc-watchdog state enable
nv set interface swp3s0,swp3s1,swp4s0,swp4s1,swp19s0,swp19s1,swp20s0,swp20s1 qos pfc-watchdog state enable
nv set interface swp1s0,swp1s1,swp2s0,swp2s1,swp17s0,swp17s1,swp18s0,swp18s1 qos pfc-watchdog state enable
nv set interface swp15s0,swp15s1,swp16s0,swp16s1,swp31s0,swp31s1,swp32s0,swp32s1 qos pfc-watchdog state enable
nv set interface swp13s0,swp13s1,swp14s0,swp14s1,swp29s0,swp29s1,swp30s0,swp30s1 qos pfc-watchdog state enable

#============================================================================
# Router policy
#============================================================================
nv set router bgp autonomous-system 4260395893
nv set router bgp state enabled
nv set router bgp router-id 10.1.1.6
nv set router bgp graceful-restart mode full
nv set router bgp graceful-restart restart-time 180
nv set router bgp graceful-restart path-selection-deferral-time 180
nv set router bgp graceful-restart stale-routes-time 180
nv set router policy route-map LOOPBACK_BGP rule 10 action permit
nv set router policy route-map LOOPBACK_BGP rule 10 description permit_loopback_interface_routes
nv set router policy route-map LOOPBACK_BGP rule 10 match interface lo
nv set router policy route-map LOOPBACK_BGP rule 10 match type ipv4
nv set router policy route-map WEIGHTED_ECMP rule 10 action permit
nv set router policy route-map WEIGHTED_ECMP rule 10 description enable_w_ecmp_adjustment
nv set router policy route-map WEIGHTED_ECMP rule 10 set ext-community-bw multipaths
nv set router vrr state enabled

#============================================================================
# NTP
#============================================================================
nv set system ntp server 0.cumulusnetworks.pool.ntp.org association-type server
nv set system ntp server 1.cumulusnetworks.pool.ntp.org association-type server
nv set system ntp server 2.cumulusnetworks.pool.ntp.org association-type server
nv set system ntp server 3.cumulusnetworks.pool.ntp.org association-type server

#============================================================================
# AAA - local user 'cumulus' (password set via ZTP)
#============================================================================
nv set system aaa authentication order local
nv set system aaa class nvapply action allow
nv set system aaa class nvapply command-path / permission all
nv set system aaa class nvshow action allow
nv set system aaa class nvshow command-path / permission ro
nv set system aaa class sudo action allow
nv set system aaa class sudo command-path / permission all
nv set system aaa role nvue-admin class nvapply
nv set system aaa role nvue-monitor class nvshow
nv set system aaa role system-admin class nvapply
nv set system aaa role system-admin class sudo
nv set system aaa user cumulus full-name cumulus,,,
nv set system aaa user cumulus role system-admin
nv set system aaa user cumulus state enabled

#============================================================================
# System
#============================================================================
nv set system api state enabled
nv set system config auto-save state enabled
nv set system control-plane acl acl-default-dos inbound
nv set system control-plane acl acl-default-whitelist inbound
nv set system hostname gl-plane1-06
nv set system message pre-login '##############################################################################
#      You are accessing an Information System (IS) that is provided for authorized use only.
##############################################################################'
nv set system message post-login '####################################################################
#       You are successfully logged in to: gl-plane1-06 - site: largescale / arch: 2-8-9-400
####################################################################'
nv set system security password-hardening expiration 180
nv set system security password-hardening expiration-warning 15
nv set system security password-hardening state enabled
nv set system ssh-server state enabled

#============================================================================
# WJH - what just happened, forwarding triggers
#============================================================================
nv set system wjh channel forwarding trigger l2
nv set system wjh channel forwarding trigger l3
nv set system wjh channel forwarding trigger tunnel
nv set system wjh state enabled

#============================================================================
# GPU VRF - EVPN, BGP
#============================================================================
nv set vrf GPU evpn state enabled
nv set vrf GPU evpn vlan 3003
nv set vrf GPU evpn vni 5003
nv set vrf GPU loopback ip address 10.1.1.26/32
nv set vrf GPU router bgp address-family ipv4-unicast state enabled
nv set vrf GPU router bgp address-family ipv4-unicast redistribute connected state enabled
nv set vrf GPU router bgp address-family ipv4-unicast route-export to-evpn state enabled
nv set vrf GPU router bgp address-family l2vpn-evpn state enabled
nv set vrf GPU router bgp autonomous-system 4260395893
nv set vrf GPU router bgp state enabled
nv set vrf GPU router bgp path-selection multipath aspath-ignore enabled
nv set vrf GPU router bgp address-family ipv4-unicast multipaths ebgp 128
nv set vrf GPU router bgp router-id 10.1.1.6
nv set vrf GPU table auto

#============================================================================
# Default VRF - BGP underlay + overlay (plane-internal)
#============================================================================
nv set vrf default router bgp address-family ipv4-unicast state enabled
nv set vrf default router bgp address-family ipv4-unicast redistribute connected state enabled
nv set vrf default router bgp address-family ipv4-unicast redistribute connected route-map LOOPBACK_BGP
nv set vrf default router bgp address-family l2vpn-evpn state enabled
nv set vrf default router bgp autonomous-system 4260395893
nv set vrf default router bgp state enabled

# Overlay peers (numbered, loopback-to-loopback)
nv set vrf default router bgp neighbor 10.1.1.41 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.41 type numbered
nv set vrf default router bgp neighbor 10.1.1.42 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.42 type numbered
nv set vrf default router bgp neighbor 10.1.1.43 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.43 type numbered
nv set vrf default router bgp neighbor 10.1.1.44 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.44 type numbered
nv set vrf default router bgp neighbor 10.1.1.45 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.45 type numbered
nv set vrf default router bgp neighbor 10.1.1.46 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.46 type numbered
nv set vrf default router bgp neighbor 10.1.1.47 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.47 type numbered
nv set vrf default router bgp neighbor 10.1.1.48 peer-group overlay
nv set vrf default router bgp neighbor 10.1.1.48 type numbered
# internal_isl peers - every breakout subport on the ISL trunk ports (unnumbered)
nv set vrf default router bgp neighbor swp33s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp33s0 type unnumbered
nv set vrf default router bgp neighbor swp33s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp33s1 type unnumbered
nv set vrf default router bgp neighbor swp34s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp34s0 type unnumbered
nv set vrf default router bgp neighbor swp34s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp34s1 type unnumbered
nv set vrf default router bgp neighbor swp35s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp35s0 type unnumbered
nv set vrf default router bgp neighbor swp35s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp35s1 type unnumbered
nv set vrf default router bgp neighbor swp36s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp36s0 type unnumbered
nv set vrf default router bgp neighbor swp36s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp36s1 type unnumbered
nv set vrf default router bgp neighbor swp37s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp37s0 type unnumbered
nv set vrf default router bgp neighbor swp37s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp37s1 type unnumbered
nv set vrf default router bgp neighbor swp38s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp38s0 type unnumbered
nv set vrf default router bgp neighbor swp38s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp38s1 type unnumbered
nv set vrf default router bgp neighbor swp39s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp39s0 type unnumbered
nv set vrf default router bgp neighbor swp39s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp39s1 type unnumbered
nv set vrf default router bgp neighbor swp40s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp40s0 type unnumbered
nv set vrf default router bgp neighbor swp40s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp40s1 type unnumbered
nv set vrf default router bgp neighbor swp41s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp41s0 type unnumbered
nv set vrf default router bgp neighbor swp41s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp41s1 type unnumbered
nv set vrf default router bgp neighbor swp42s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp42s0 type unnumbered
nv set vrf default router bgp neighbor swp42s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp42s1 type unnumbered
nv set vrf default router bgp neighbor swp43s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp43s0 type unnumbered
nv set vrf default router bgp neighbor swp43s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp43s1 type unnumbered
nv set vrf default router bgp neighbor swp44s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp44s0 type unnumbered
nv set vrf default router bgp neighbor swp44s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp44s1 type unnumbered
nv set vrf default router bgp neighbor swp45s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp45s0 type unnumbered
nv set vrf default router bgp neighbor swp45s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp45s1 type unnumbered
nv set vrf default router bgp neighbor swp46s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp46s0 type unnumbered
nv set vrf default router bgp neighbor swp46s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp46s1 type unnumbered
nv set vrf default router bgp neighbor swp47s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp47s0 type unnumbered
nv set vrf default router bgp neighbor swp47s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp47s1 type unnumbered
nv set vrf default router bgp neighbor swp48s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp48s0 type unnumbered
nv set vrf default router bgp neighbor swp48s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp48s1 type unnumbered
nv set vrf default router bgp neighbor swp49s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp49s0 type unnumbered
nv set vrf default router bgp neighbor swp49s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp49s1 type unnumbered
nv set vrf default router bgp neighbor swp50s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp50s0 type unnumbered
nv set vrf default router bgp neighbor swp50s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp50s1 type unnumbered
nv set vrf default router bgp neighbor swp51s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp51s0 type unnumbered
nv set vrf default router bgp neighbor swp51s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp51s1 type unnumbered
nv set vrf default router bgp neighbor swp52s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp52s0 type unnumbered
nv set vrf default router bgp neighbor swp52s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp52s1 type unnumbered
nv set vrf default router bgp neighbor swp53s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp53s0 type unnumbered
nv set vrf default router bgp neighbor swp53s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp53s1 type unnumbered
nv set vrf default router bgp neighbor swp54s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp54s0 type unnumbered
nv set vrf default router bgp neighbor swp54s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp54s1 type unnumbered
nv set vrf default router bgp neighbor swp55s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp55s0 type unnumbered
nv set vrf default router bgp neighbor swp55s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp55s1 type unnumbered
nv set vrf default router bgp neighbor swp56s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp56s0 type unnumbered
nv set vrf default router bgp neighbor swp56s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp56s1 type unnumbered
nv set vrf default router bgp neighbor swp57s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp57s0 type unnumbered
nv set vrf default router bgp neighbor swp57s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp57s1 type unnumbered
nv set vrf default router bgp neighbor swp58s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp58s0 type unnumbered
nv set vrf default router bgp neighbor swp58s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp58s1 type unnumbered
nv set vrf default router bgp neighbor swp59s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp59s0 type unnumbered
nv set vrf default router bgp neighbor swp59s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp59s1 type unnumbered
nv set vrf default router bgp neighbor swp60s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp60s0 type unnumbered
nv set vrf default router bgp neighbor swp60s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp60s1 type unnumbered
nv set vrf default router bgp neighbor swp61s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp61s0 type unnumbered
nv set vrf default router bgp neighbor swp61s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp61s1 type unnumbered
nv set vrf default router bgp neighbor swp62s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp62s0 type unnumbered
nv set vrf default router bgp neighbor swp62s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp62s1 type unnumbered
nv set vrf default router bgp neighbor swp63s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp63s0 type unnumbered
nv set vrf default router bgp neighbor swp63s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp63s1 type unnumbered
nv set vrf default router bgp neighbor swp64s0 peer-group internal_isl
nv set vrf default router bgp neighbor swp64s0 type unnumbered
nv set vrf default router bgp neighbor swp64s1 peer-group internal_isl
nv set vrf default router bgp neighbor swp64s1 type unnumbered

nv set vrf default router bgp path-selection multipath aspath-ignore enabled

# Peer-group definitions
nv set vrf default router bgp peer-group internal_isl address-family ipv4-unicast state enabled
nv set vrf default router bgp peer-group internal_isl address-family ipv4-unicast policy outbound route-map WEIGHTED_ECMP
nv set vrf default router bgp peer-group internal_isl remote-as external
nv set vrf default router bgp peer-group overlay address-family ipv4-unicast state disabled
nv set vrf default router bgp peer-group overlay address-family l2vpn-evpn state enabled
nv set router bfd state enabled
nv set router bfd profile overlay min-rx-interval 1000
nv set router bfd profile overlay min-tx-interval 1000
nv set vrf default router bgp peer-group overlay bfd profile overlay
nv set vrf default router bgp peer-group overlay multihop-ttl 2
nv set vrf default router bgp peer-group overlay remote-as external
nv set vrf default router bgp peer-group overlay update-source lo
nv set vrf default router bgp router-id 10.1.1.6
