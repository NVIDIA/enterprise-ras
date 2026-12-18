# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""
ERA-70 / ADR-0119: the correction of ADR-0045's EVPN-MH df-preference decision
is recorded where a reader of ADR-0045 will find it.

ADR-0045 deferred `df-preference 50000` on the rationale "match Spectrum-X".
ADR-0119 keeps `auto`. This pins the cross-file links, not the ADR's wording:

* ADR-0119 exists, amends ADR-0045, and carries `**Topics:**` after `**Status:**`;
* ADR-0045's status line points to ADR-0119 (ADRs are amended, never deleted);
* the index lists ADR-0119 and marks ADR-0045 as amended;
* ADR-0119 does not lean on the stale 5.16 bug scrub.

Internal-only: `internal-docs/` never ships public (ADR-0027).
"""
import re
from pathlib import Path

import pytest

ADR_DIR = Path(__file__).resolve().parents[2] / "internal-docs" / "adr"

pytestmark = pytest.mark.internal_only("internal-docs/adr")


def _adr(number):
    files = sorted(ADR_DIR.glob(f"{number}-*.md"))
    assert len(files) == 1, f"expected one ADR-{number} file, found {files}"
    return files[0].read_text()


def _status_line(text):
    m = re.search(r"^\*\*Status:\*\*.*$", text, re.M)
    assert m, "no **Status:** line"
    return m.group(0)


def test_adr_0119_amends_adr_0045():
    text = _adr("0119")
    assert re.search(r"^\*\*Amends:\*\* \[ADR-0045\]", text, re.M)
    lines = text.splitlines()
    status = next(i for i, ln in enumerate(lines) if ln.startswith("**Status:**"))
    assert lines[status + 1].startswith("**Topics:** BGP/EVPN/Addressing")


def test_adr_0119_does_not_cite_the_stale_516_scrub():
    assert "CUMULUS-5.16-BUG-SCRUB" not in _adr("0119")


def test_adr_0045_status_points_to_adr_0119():
    assert "Amended by [ADR-0119](0119-" in _status_line(_adr("0045"))


def test_index_lists_adr_0119_and_marks_0045_amended():
    index = (ADR_DIR / "README.md").read_text()
    topic, flat = index.split("## Index (flat, numeric)", 1)
    row_0045 = next(ln for ln in topic.splitlines() if ln.startswith("| [0045]"))
    assert "*amended by ADR-0119*" in row_0045
    assert "df-preference 50000` → ERA-70 remain Proposed" not in row_0045
    bgp = topic.split("### BGP / EVPN / Addressing", 1)[1].split("\n### ", 1)[0]
    assert re.search(r"^\| \[0119\]\(0119-[^)]+\.md\) \|", bgp, re.M)
    assert re.search(r"^- \[0119\]\(0119-[^)]+\.md\) — ", flat, re.M)
