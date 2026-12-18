# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A VLAN gateway on the subnet's network or broadcast address is an error.

Both addresses are inside the subnet, so the membership check passed them and
generate rendered them as the VRR anycast gateway (e.g. `vrr address
172.16.178.0/24`) and shifted every switch SVI address.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import workbook_access  # noqa: E402,F401  (puts scripts/ on sys.path)
import intake_reader  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
VALIDATE = REPO / "scripts" / "validate_excel.py"
BASE = REPO / "input" / "2-4-3-200" / "default" / "2-4-3-200.xlsx"

pytestmark = pytest.mark.skipif(not BASE.exists(), reason="2-4-3-200 default workbook not present")


def _validate_with_gateway(tmp_path, fabric, gateway):
    xlsx = tmp_path / BASE.name
    shutil.copy(BASE, xlsx)
    wb = openpyxl.load_workbook(xlsx)
    ws = wb["Network Data"]
    cols = intake_reader.column_map(ws)
    for r in range(intake_reader.header_row(ws) + 1, ws.max_row + 1):
        if ws.cell(r, cols["fabric name"]).value == fabric:
            ws.cell(r, cols["gateway addr"]).value = gateway
            break
    else:
        raise AssertionError(f"{fabric} not in Network Data")
    wb.save(xlsx)
    proc = subprocess.run([sys.executable, str(VALIDATE), str(xlsx)],
                          capture_output=True, text=True, timeout=300)
    return proc.returncode, proc.stdout + proc.stderr


@pytest.mark.parametrize("fabric,gateway,which,subnet", [
    ("CPU/In-Band", "172.16.178.0", "network", "172.16.178.0/24"),
    ("CPU/In-Band", "172.16.178.255", "broadcast", "172.16.178.0/24"),
    ("OOB", "192.168.200.255", "broadcast", "192.168.200.0/24"),
])
def test_gateway_on_subnet_endpoint_is_error(tmp_path, fabric, gateway, which, subnet):
    rc, out = _validate_with_gateway(tmp_path, fabric, gateway)
    assert rc == 1, out[-2000:]
    assert f"Gateway {gateway} is the {which} address of {subnet}" in out


def test_host_address_gateway_still_accepted(tmp_path):
    rc, out = _validate_with_gateway(tmp_path, "CPU/In-Band", "172.16.178.254")
    assert rc == 0, out[-2000:]
