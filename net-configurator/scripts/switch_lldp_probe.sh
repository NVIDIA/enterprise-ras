#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
#
# Per-switch LLDP probe (SINGLE-SESSION, READ ONLY) for `make
# validate-lldp-switches` (ADR-0152). Runs ON the jump, opens ONE
# `ssh 'bash -s'` session to the switch (same path as ztp_collect_probe.sh) and
# prints the switch's LLDP neighbours as NVUE reports them:
#     RESULT|<name>|OK|<ip>|<hostname>
#     ---RAW:lldp_nv---
#     @@PORT <port>            then `nv show interface <port> lldp -o json`
#     @@ERR <port>             when that command fails
#     ---RAW:link_admin---
#     <iface> up|down          every interface's admin state (IFF_UP in
#                              /sys/class/net/<iface>/flags)
# Only ports that are operationally up are asked for LLDP; a down port has no
# neighbour, which the checker reports as MISSING unless the generated Air L2
# config shuts it and link_admin shows it down (ERA-241). `nv show` works as
# the cumulus user (no sudo). Unreachable: RESULT|<name>|UNREACHABLE|<ip>
#
# Args:  $1 IP   $2 NAME
# Env:   SSHPASS = ssh password (never an argument: argv is world-readable in ps)

IP="$1"; NAME="$2"
: "${SSHPASS:?SSHPASS must be set in the environment}"
export SSHPASS
OPTS="-o StrictHostKeyChecking=no -o ConnectTimeout=10 -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"

OUT=$(timeout 240 sshpass -e ssh $OPTS "cumulus@${IP}" "bash -s -- '${NAME}' '${IP}'" <<'REMOTE'
NAME="$1"; HOST="$2"
echo "RESULT|$NAME|OK|$HOST|$(hostname 2>/dev/null)"
echo "---RAW:lldp_nv---"
for p in $(ls /sys/class/net 2>/dev/null | grep -E '^(eth0|swp[0-9]+(s[0-9]+)?)$'); do
  [ "$(cat "/sys/class/net/$p/operstate" 2>/dev/null)" = "up" ] || continue
  if J=$(nv show interface "$p" lldp -o json 2>/dev/null); then
    echo "@@PORT $p"; printf '%s\n' "$J"
  else
    echo "@@ERR $p"
  fi
done
echo "---RAW:link_admin---"
for p in $(ls /sys/class/net 2>/dev/null); do
  F=$(cat "/sys/class/net/$p/flags" 2>/dev/null) || continue
  if [ $(( F & 1 )) -eq 1 ]; then echo "$p up"; else echo "$p down"; fi
done
REMOTE
)

if ! printf '%s' "$OUT" | grep -q '^RESULT|'; then
  echo "RESULT|$NAME|UNREACHABLE|$IP"
  exit 0
fi
printf '%s\n' "$OUT"
