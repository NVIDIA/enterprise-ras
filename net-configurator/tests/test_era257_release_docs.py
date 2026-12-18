# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-257: README, SECURITY.md and the nc-v9 CHANGELOG match the code.

Each check reads the code fact it depends on first, so a doc claim is only
required while the code still behaves that way.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
SECURITY = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def _section(text, start, stop_prefix):
    i = text.index(start)
    j = text.find(stop_prefix, i + len(start))
    return text[i:] if j < 0 else text[i:j]


NC9 = _section(CHANGELOG, "## nc-v9.0.0", "\n## ")
NC9_LIMITS = _section(NC9, "### Known limitations", "\n### ")
NC9_STRICTER = _section(NC9, "### Stricter validation", "\n### ")
README_LIMITS = _section(README, "## Known Limitations", "\n## ")
README_HOSTKEY = _section(README, "### SSH Host Key Verification", "\n---")


def _flat(text):
    return " ".join(text.split())


def test_nc_v9_heading_carries_the_ga_date():
    assert NC9.splitlines()[0] == "## nc-v9.0.0 — 2026-12-18"


def test_readme_install_uses_the_published_release_zip():
    # The GitHub release asset is nc-v<version>.zip with one top-level
    # net-configurator/ folder; no nc-v<version>.tar.gz asset is published.
    option_a = _section(README, "### Option A:", "\n### ")
    assert "`nc-v<version>.zip`" in option_a
    assert "unzip nc-v<version>.zip" in option_a
    assert "cd net-configurator/" in option_a
    assert ".tar.gz" not in option_a and "tar -x" not in option_a
    assert "pip install -r requirements.txt" in option_a


def test_readme_does_not_say_the_air_client_is_untested():
    assert "MockTransport" in (ROOT / "tests/test_airlib_auth.py").read_text()
    flat = _flat(README_LIMITS)
    assert "the Air API client and several utility scripts do not yet" not in flat
    assert "mocked" in flat and "live NVIDIA Air" in flat


def _sets_strict_off(rel):
    return "StrictHostKeyChecking=no" in (ROOT / rel).read_text()


@pytest.mark.parametrize("rel", [
    "playbooks/validate-config.yml",
    "playbooks/push-switch-configs.yml",
    "scripts/airlib/ssh.py",
])
def test_host_key_docs_name_each_command_that_turns_checking_off(rel):
    assert _sets_strict_off(rel)
    for name, text in (("README Security Considerations", README_HOSTKEY),
                       ("SECURITY.md", SECURITY)):
        assert rel in text, f"{name} does not name {rel}"


def test_readme_does_not_promise_ansible_cfg_enables_checking():
    assert _sets_strict_off("playbooks/validate-config.yml")
    flat = _flat(README_LIMITS)
    assert "re-enable `host_key_checking` and populate `known_hosts` first" not in flat
    assert "does not turn host-key checking on" in flat
    assert "does not turn host-key checking on" in _flat(SECURITY)


def test_stricter_validation_lists_the_new_workbook_rejections():
    flat = _flat(NC9_STRICTER)
    assert "routing table" in flat
    assert "more than one OOB VLAN" in flat


@pytest.mark.parametrize("code_fact, rel, doc_terms", [
    ("find_loaded_simulation", "scripts/air-destroy.py",
     ("make air-destroy", "SIM=", "only loaded simulation")),
    ("carrier", "scripts/switch_health_probe.sh",
     ("BGP", "carrier-down")),
    ("import crypt", "playbooks/setup-status-page.yml",
     ("crypt", "3.13")),
    ("mode: '0644'", "playbooks/validate-config.yml",
     ("validate-config", "0644", "other local users")),
], ids=["air-destroy", "bgp-carrier", "status-page-crypt", "report-modes"])
def test_nc_v9_known_limitation_matches_code(code_fact, rel, doc_terms):
    assert code_fact in (ROOT / rel).read_text()
    flat = _flat(NC9_LIMITS)
    for term in doc_terms:
        assert term in flat, term


def test_nc_v9_limits_state_unsupported_multi_vlan_oob_and_version_check():
    flat = _flat(NC9_LIMITS)
    assert "Multi-VLAN OOB is not supported" in flat
    assert re.search(r"Nothing checks the Cumulus Linux version a switch is running", flat)


def test_nc_v9_known_limitations_have_no_duplicate_bullets():
    bullets = [b for b in NC9_LIMITS.splitlines() if b.startswith("- ")]
    assert len(bullets) == len(set(bullets))
