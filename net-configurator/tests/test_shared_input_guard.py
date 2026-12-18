# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""ADR-0137: the suite-wide guard fails any test that touches the shared `input/` tree.

The guard is exercised end to end: a scratch tool root gets a copy of this
suite's `conftest.py` and `isolated_tree.py` plus probe tests, and a nested
pytest run must pass exactly the probes that stay within the rule.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import isolated_tree

TESTS = Path(__file__).resolve().parent
ARCH = "2-8-9-800"

PROBES = '''
import os, shutil, subprocess, sys
from pathlib import Path
import pytest
import isolated_tree

INPUT = isolated_tree.SHARED_INPUT
PUB = INPUT / "{arch}" / "default" / "{arch}.xlsx"
SCRATCH = INPUT / "{arch}" / "scratch" / "{arch}.xlsx"


def test_ok_read_published_workbook():
    PUB.read_bytes()
    (INPUT / "sample-{arch}.xlsx").read_bytes()


def test_ok_list_input_and_published_site():
    os.listdir(INPUT)
    os.listdir(INPUT / "{arch}" / "default")


def test_ok_seed_private_site(tmp_path):
    assert isolated_tree.seed_site(tmp_path, "{arch}", "x").read_bytes() == PUB.read_bytes()


def test_ok_published_workbooks_never_lists_a_site():
    assert isolated_tree.published_workbooks(flat=True) == [PUB, INPUT / "sample-{arch}.xlsx"]


def test_ok_subprocess_names_published_workbook():
    subprocess.run([sys.executable, "-c", "pass", str(PUB)], check=True)


def test_bad_list_arch_dir():
    os.listdir(INPUT / "{arch}")


def test_bad_glob_every_site():
    sorted(INPUT.glob("*/*/*.xlsx"))


def test_bad_copytree_tool_root(tmp_path):
    shutil.copytree(INPUT.parent, tmp_path / "nc", ignore=shutil.ignore_patterns("tests"))


def test_bad_read_unpublished():
    SCRATCH.read_bytes()


def test_bad_write_published():
    with open(PUB, "ab"):
        pass


def test_bad_create_site():
    (INPUT / "{arch}" / "new-site").mkdir()


def test_bad_rmtree_site():
    shutil.rmtree(INPUT / "{arch}" / "scratch", ignore_errors=True)


def test_bad_swallowed_violation():
    try:
        os.listdir(INPUT / "{arch}")
    except Exception:
        pass


def test_bad_subprocess_writes_and_cleans_up():
    d = INPUT / "{arch}" / "sub-site"
    subprocess.run([sys.executable, "-c",
                    f"import os; os.mkdir({{str(d)!r}}); os.rmdir({{str(d)!r}})"], check=True)


def test_bad_subprocess_names_unpublished_path():
    subprocess.run([sys.executable, "-c", "pass", str(SCRATCH)], check=True)


def test_bad_dir_fd_with_an_absolute_path():
    fd = os.open("/", os.O_RDONLY)
    try:
        os.mkdir(INPUT / "{arch}" / "fd-site", dir_fd=fd)
    finally:
        os.close(fd)


def test_bad_dir_fd_relative_to_an_input_dir():
    with isolated_tree._exempt():  # the fd itself is not under test; the mkdir through it is
        fd = os.open(INPUT / "{arch}", os.O_RDONLY)
    try:
        os.mkdir("fd-rel-site", dir_fd=fd)
    finally:
        os.close(fd)


def test_bad_rename_out_of_input_with_only_dst_dir_fd(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY)
    cwd = os.getcwd()
    os.chdir(INPUT / "{arch}" / "default")
    try:
        os.rename("{arch}.xlsx", "taken.xlsx", dst_dir_fd=fd)  # src is relative to cwd
    finally:
        os.chdir(cwd)
        os.close(fd)


def test_bad_write_after_a_nested_guard_exits():
    with isolated_tree.guarded():
        pass
    os.mkdir(INPUT / "{arch}" / "after-nested-site")


def test_bad_subprocess_cwd_in_input():
    subprocess.run([sys.executable, "-c", "pass"], cwd=INPUT, check=True)


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception,
                   reason="ADR-0137 known limit: a read inside a child process is not seen")
def test_gap_subprocess_derives_and_lists_an_input_path():
    p = subprocess.run([sys.executable, "-c", "import os; print(os.listdir('input/{arch}'))"],
                       cwd=INPUT.parent, capture_output=True, text=True)
    assert p.returncode == 0 and "scratch" in p.stdout, p.stderr  # the child did list it
    pytest.fail("undetected: a child process listed input/{arch}/ through a path it derived")
'''

COLLECT_SWALLOW_PROBE = '''
import isolated_tree
try:
    SITES = sorted(isolated_tree.SHARED_INPUT.glob("*/*/*.xlsx"))
except Exception:
    SITES = []


def test_bad_never_runs_either():
    pass
'''

COLLECT_PROBE = '''
import isolated_tree
SITES = sorted(isolated_tree.SHARED_INPUT.glob("*/*/*.xlsx"))


def test_bad_never_runs():
    pass
'''

# Run outside pytest, so no conftest guard encloses it and the counts are exact.
NESTED_PROBE = '''
import os, sys
sys.path.insert(0, "tests")
import isolated_tree
site = isolated_tree.SHARED_INPUT / "{arch}" / "after-nested-site"
with isolated_tree.guarded() as outer:
    try:
        os.listdir(isolated_tree.SHARED_INPUT / "{arch}")
    except isolated_tree.SharedInputAccess:
        pass
    with isolated_tree.guarded() as inner:
        pass
    try:
        os.mkdir(site)
    except isolated_tree.SharedInputAccess:
        pass
print("write refused after inner exit:", not site.exists())
print("outer violations:", len(outer), "inner violations:", len(inner))
'''


def _scratch_root(tmp_path):
    root = tmp_path / "nc"
    for rel in (f"input/{ARCH}/default/{ARCH}.xlsx", f"input/{ARCH}/scratch/{ARCH}.xlsx",
                f"input/sample-{ARCH}.xlsx"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"workbook")
    (root / "tests").mkdir()
    for name in ("conftest.py", "isolated_tree.py"):
        shutil.copy2(TESTS / name, root / "tests" / name)
    (root / "tests" / "test_probes.py").write_text(PROBES.format(arch=ARCH))
    (root / "tests" / "test_collect_probe.py").write_text(COLLECT_PROBE)
    (root / "tests" / "test_collect_swallow_probe.py").write_text(COLLECT_SWALLOW_PROBE)
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n")
    return root


def test_guard_fails_exactly_the_tests_that_touch_the_shared_input_tree(tmp_path):
    root = _scratch_root(tmp_path)
    r = subprocess.run([sys.executable, "-m", "pytest", "-rA", "-p", "no:cacheprovider",
                        "-o", "addopts=", "--continue-on-collection-errors", "tests"],
                       cwd=root, capture_output=True, text=True)
    out = r.stdout
    bad = set(re.findall(r"^(?:FAILED|ERROR) tests/test_probes\.py::(\w+)", out, re.M))
    good = set(re.findall(r"^PASSED tests/test_probes\.py::(\w+)", out, re.M)) - bad
    gap = set(re.findall(r"^XFAIL tests/test_probes\.py::(\w+)", out, re.M))
    probes = set(re.findall(r"^def (test_\w+)", PROBES, re.M))
    assert probes == bad | good | gap, out[-4000:]
    assert {t for t in probes if t.startswith("test_bad_")} == bad, out[-4000:]
    assert {t for t in probes if t.startswith("test_gap_")} == gap, out[-4000:]
    assert re.search(r"^ERROR tests/test_collect_probe\.py", out, re.M), out[-4000:]
    assert re.search(r"^ERROR tests/test_collect_swallow_probe\.py", out, re.M), out[-4000:]
    assert "SharedInputAccess" in out
    # Every rejected call was aborted: the shared tree is exactly as it was built.
    left = sorted(str(p.relative_to(root / "input")) for p in (root / "input").rglob("*"))
    assert left == [ARCH, f"{ARCH}/default", f"{ARCH}/default/{ARCH}.xlsx", f"{ARCH}/scratch",
                    f"{ARCH}/scratch/{ARCH}.xlsx", f"sample-{ARCH}.xlsx"], left


def test_outer_guard_still_enforces_and_keeps_its_violations_after_a_nested_one_exits(tmp_path):
    root = _scratch_root(tmp_path)
    r = subprocess.run([sys.executable, "-c", NESTED_PROBE.format(arch=ARCH)],
                       cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["write refused after inner exit: True",
                                     "outer violations: 2 inner violations: 0"], r.stdout
    assert not (root / "input" / ARCH / "after-nested-site").exists()


def test_context_tree_copies_no_shared_trees_and_no_local_state(tmp_path):
    src = tmp_path / "src"
    for rel in ("Makefile", "scripts/x.py", "input/a/default/a.xlsx", "output/a/default/f",
                ".venv-test/bin/python", ".pytest_cache/v", ".coverage",
                ".coverage.host.123", "archive/2026/x.bak", ".era-context", "tests/t.py"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text("x")
    work = isolated_tree.context_tree(tmp_path / "w", src=src)
    assert sorted(str(p.relative_to(work)) for p in work.rglob("*")) == [
        "Makefile", "scripts", "scripts/x.py"]
