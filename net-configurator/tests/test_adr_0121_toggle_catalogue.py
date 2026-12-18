# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
ADR-0121's toggle catalogue must name every workbook Yes/No setting and cite
lines that exist.

ADR-0121 (ERA-184) catalogues every way the workbook turns a feature on or off
and proposes one convention for new global toggles. A catalogue that silently
misses a toggle is the failure ERA-184 exists to prevent, so this pins two
things: every key the validator treats as a Yes/No setting (`_BOOL_KEYS`) and
every `Deployment` row that holds Yes/No in a shipped workbook is named in the
ADR, and every `path:line` the ADR cites points at a real line.

Internal-only: `internal-docs/` never ships public (ADR-0027), so this test is a
no-op in a public tree.
"""
import ast
import re
from pathlib import Path

import openpyxl
import pytest
import isolated_tree  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
TOOL = REPO / "net-configurator"
ADR_GLOB = "0121-*.md"

pytestmark = pytest.mark.internal_only("internal-docs/adr")


def _adr_text():
    found = sorted((REPO / "internal-docs" / "adr").glob(ADR_GLOB))
    assert len(found) == 1, f"expected one ADR-0121 file, found {found}"
    return found[0].read_text()


def _validator_bool_keys():
    tree = ast.parse((TOOL / "scripts" / "validate_excel.py").read_text())
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "_BOOL_KEYS"
                        for t in node.targets)):
            return set(ast.literal_eval(node.value))
    raise AssertionError("_BOOL_KEYS not found in validate_excel.py")


def _shipped_yes_no_rows():
    keys = set()
    for xlsx in isolated_tree.published_workbooks():
        wb = openpyxl.load_workbook(xlsx, read_only=True)
        try:
            if "Deployment" not in wb.sheetnames:
                continue
            for row in wb["Deployment"].iter_rows(max_col=2, values_only=True):
                name, value = (row + (None, None))[:2]
                if (isinstance(name, str) and isinstance(value, str)
                        and value.strip().lower() in ("yes", "no")):
                    keys.add(name.strip())
        finally:
            wb.close()
    return keys


def test_every_yes_no_setting_is_catalogued():
    text = _adr_text()
    keys = _validator_bool_keys() | _shipped_yes_no_rows()
    assert keys, "found no Yes/No settings to check"
    missing = sorted(k for k in keys if f"`{k}`" not in text)
    assert not missing, f"ADR-0121 does not catalogue: {missing}"


def test_every_cited_line_exists():
    cites = re.findall(r"`((?:net-configurator|data-models)/[^`\s:]+):(\d+)`",
                       _adr_text())
    assert cites, "ADR-0121 cites no path:line"
    bad = []
    for path, line in cites:
        f = REPO / path
        if not f.is_file():
            bad.append(f"{path}: no such file")
        elif int(line) > len(f.read_text().splitlines()):
            bad.append(f"{path}:{line}: past end of file")
    assert not bad, "\n".join(bad)
