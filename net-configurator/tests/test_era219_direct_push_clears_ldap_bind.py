# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ERA-219 / ADR-0168 (Greptile P1 on !408, thread aeec0f37): direct push clears a
stored LDAP bind credential on an existing switch.

Each LDAP-enabled switch role template is rendered through the real workbook ->
inventory -> generate-cli-configs path, and the script is run through the real
`push-switch-configs` play (stub `nv` logs every call). Both unsets must be staged
before the play's `nv config apply`.
"""
import pytest

from test_era144_ldap_on_every_switch_role import _render_site  # noqa: E402
from test_rejected_config_line_fails_the_run import _push  # noqa: E402

ARCH = "2-4-5-800"  # renders all four switch role templates
ROLES = {"core": "csl-", "gl": "gl-plane1-", "spine": "gs-plane1-", "oob": "oob-switch-"}
UNSETS = ("nv unset system aaa ldap bind-dn", "nv unset system aaa ldap secret")
APPLY = "nv config apply --assume-yes --confirm"


@pytest.fixture(scope="module")
def ldap_scripts(tmp_path_factory):
    scripts = _render_site(tmp_path_factory.mktemp("render"), ARCH, "Yes")
    picked = {}
    for role, prefix in ROLES.items():
        match = [p for p in scripts if p.name.startswith(prefix)]
        assert match, f"{ARCH}: no {prefix}* script rendered"
        picked[role] = match[0].read_text()
    return picked


@pytest.mark.parametrize("role", sorted(ROLES))
def test_direct_push_stages_the_ldap_credential_unsets_before_apply(tmp_path, ldap_scripts, role):
    proc, calls = _push(tmp_path, ldap_scripts[role])
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
    assert APPLY in calls, f"{role}: the play never applied"
    applied_at = calls.index(APPLY)
    for line in UNSETS:
        assert line in calls, f"{role}: {line!r} not staged by direct push"
        assert calls.index(line) < applied_at, f"{role}: {line!r} staged after the apply"
