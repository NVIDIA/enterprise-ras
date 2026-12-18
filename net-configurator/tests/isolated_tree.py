# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private tool roots for tests, and the guard that keeps tests out of the
shared `input/` tree (ADR-0137).

Tests on other xdist workers run at the same time, so a test that lists,
copies or writes the shared `input/` races any test that creates or removes a
site there (pipeline 80620283: `input/2-8-9-800/era54-b` vanished mid-copy).
The rule:

- The only access allowed is opening a PUBLISHED workbook --
  `input/<arch>/{default,largescale}/<arch>.xlsx` or a top-level
  `input/{sample,largescale}-<arch>.xlsx` -- by exact path, read-only. Those
  are tracked files no test creates or removes, so reading one cannot race.
- A test that needs a tool root copies one with `context_tree()` (or
  `parser_tree()`) and seeds the workbook it needs with `seed_site()`.
- Listing is allowed only where nothing but published files live: `input/`
  itself and `input/<arch>/{default,largescale}/`. Listing `input/<arch>/`,
  where sites come and go, or anything below a site, is not. Python 3.12's
  `Path.glob("*/default/*.xlsx")` lists `input/<arch>/` too, so a test that
  needs every shipped workbook uses `published_workbooks()` (or
  `published_mirror()` for code that must list a whole tree).

`tests/conftest.py` turns the guard on during collection and every test phase:

- an audit hook rejects in-process listing (listdir/scandir/chdir) outside
  those directories, any copytree out of `input/`, any write, and any read
  except a published workbook;
- the same hook rejects a subprocess whose cwd is inside `input/` or whose argv
  names an unpublished path there (a wildcard pattern such as a `git ls-files`
  pathspec is not a path and is not checked);
- after each test the tree's (path, mtime, size) fingerprint must be unchanged,
  which catches writes by subprocesses even when they clean up.

Not covered: a subprocess that only READS `input/` through a path it derives
itself (e.g. the parser run with cwd=<tool root>). Neither check sees that.
"""
import contextlib
import functools
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

TOOL_ROOT = Path(__file__).resolve().parent.parent
SHARED_INPUT = TOOL_ROOT / "input"
SHIPPED_SITES = ("default", "largescale", "l2-storage")

# `input/` and `output/` are per-run state; the rest is local state that is
# either large, secret, or irrelevant to a scratch tree.
CONTEXT_IGNORE = (
    "input", "output", "tests", "archive", "legacy", ".git",
    ".venv*", "__pycache__", "*.pyc", ".pytest_cache", ".coverage*", "htmlcov",
    ".era-context", ".era-secrets",
)


# --------------------------------------------------------------- private trees

def shipped_workbook(arch, site="default"):
    """Path of a published workbook in the shared tree. Read it; never list its directory."""
    return SHARED_INPUT / arch / site / f"{arch}.xlsx"


def _link_data_models(base):
    """Let a copied `scripts/validate_excel.py` find the monorepo's `data-models/`.

    It looks two levels above itself, so a tree at `<base>/nc` needs
    `<base>/data-models`. Absent in the public tree; then nothing is linked.
    """
    models = TOOL_ROOT.parent / "data-models"
    if models.is_dir() and not (base / "data-models").exists():
        (base / "data-models").symlink_to(models, target_is_directory=True)


def context_tree(tmp_path, *, keep=(), ignore=(), with_data_models=False, src=TOOL_ROOT):
    """Scratch tool root at `tmp_path/nc`, without `input/` or `output/`.

    `keep` names entries of CONTEXT_IGNORE to copy after all (e.g. `"tests"`);
    `ignore` adds patterns.
    """
    patterns = [p for p in CONTEXT_IGNORE if p not in keep] + list(ignore)
    work = tmp_path / "nc"
    shutil.copytree(src, work, ignore=shutil.ignore_patterns(*patterns))
    if with_data_models:
        _link_data_models(tmp_path)
    return work


def parser_tree(tmp_path, *, with_data_models=False):
    """Smallest root `scripts/excel_parser.py` runs from: `tmp_path/nc` with
    `scripts/` + `inventories/` (the !373 `gen` fixture's tree)."""
    root = tmp_path / "nc"
    for name in ("scripts", "inventories"):
        shutil.copytree(TOOL_ROOT / name, root / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if with_data_models:
        _link_data_models(tmp_path)
    return root


def seed_site(root, arch, site="default", src=None):
    """Copy a workbook (default: the shipped `arch/default` one) into `root`'s private `input/`."""
    in_dir = root / "input" / arch / site
    in_dir.mkdir(parents=True, exist_ok=True)
    dst = in_dir / f"{arch}.xlsx"
    shutil.copy2(src or shipped_workbook(arch), dst)
    return dst


def run_parser(root, arch, site, *extra):
    """Run the real parser in `root`; return (CompletedProcess, inventory dir)."""
    p = subprocess.run(
        [sys.executable, str(root / "scripts" / "excel_parser.py"), "--arch", arch,
         "--site", site, *extra],
        capture_output=True, text=True, cwd=str(root))
    return p, root / "output" / arch / site / "inventory"


# ------------------------------------------------------ published workbooks

@functools.cache
def _top_level():
    with os.scandir(SHARED_INPUT) as it:
        return tuple(sorted((e.name, e.is_dir()) for e in it))


def published_workbooks(sites=SHIPPED_SITES, flat=False):
    """Published workbooks, sorted: nested `<arch>/<site>/<arch>.xlsx`, then flat ones."""
    nested = [shipped_workbook(a, s) for s in sites for a, is_dir in _top_level()
              if is_dir and shipped_workbook(a, s).is_file()]
    nested.sort()
    if not flat:
        return nested
    return nested + [SHARED_INPUT / name for name, is_dir in _top_level()
                     if not is_dir and _PUBLISHED.match(name)]


def published_mirror(tmp_path):
    """A private `input/` holding a copy of every published workbook, same layout."""
    dst = tmp_path / "input"
    for p in published_workbooks(flat=True):
        target = dst / p.relative_to(SHARED_INPUT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
    return dst


# -------------------------------------------------------------------- guard

class SharedInputAccess(AssertionError):
    """A test touched the shared input/ tree (ADR-0137)."""


_REAL_INPUT = os.path.realpath(SHARED_INPUT)
_PUBLISHED = re.compile(
    r"(?:(?P<arch>[0-9A-Za-z-]+)/(?:default|largescale|l2-storage)/(?P=arch)"
    r"|(?:sample|largescale)-[0-9A-Za-z-]+)\.xlsx\Z")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
# audit event -> (arg indices it writes, arg indices it lists)
_PATH_EVENTS = {
    "os.mkdir": ((0,), ()), "os.remove": ((0,), ()), "os.rmdir": ((0,), ()),
    "os.rename": ((0, 1), ()), "os.link": ((1,), ()), "os.symlink": ((1,), ()),
    "os.truncate": ((0,), ()), "os.chmod": ((0,), ()), "os.chown": ((0,), ()),
    "os.utime": ((0,), ()), "shutil.rmtree": ((0,), ()), "shutil.move": ((0, 1), ()),
    "shutil.copyfile": ((1,), ()), "shutil.copymode": ((1,), ()),
    "shutil.copystat": ((1,), ()), "shutil.unpack_archive": ((1,), ()),
    "shutil.copytree": ((1,), ()), "os.listdir": ((), (0,)), "os.scandir": ((), (0,)),
    "os.chdir": ((), (0,)),
}
# Directories that hold only published files; listing them cannot see a site.
_LISTABLE = re.compile(r"\.\Z|[0-9A-Za-z-]+/(?:default|largescale|l2-storage)\Z")
# path arg index -> the arg index of its dir_fd (a relative path is resolved
# against that directory). rename/link carry one fd per path.
_DIR_FD_ARGS = {
    "os.remove": {0: 1}, "os.rmdir": {0: 1}, "os.mkdir": {0: 2}, "os.chmod": {0: 2},
    "os.chown": {0: 3}, "os.utime": {0: 3}, "os.rename": {0: 2, 1: 3},
    "os.link": {0: 2, 1: 3}, "os.symlink": {1: 2},
}

_state = {"active": False, "violations": []}
_local = threading.local()


@contextlib.contextmanager
def _exempt():
    prev = getattr(_local, "exempt", False)
    _local.exempt = True
    try:
        yield
    finally:
        _local.exempt = prev


@contextlib.contextmanager
def guarded():
    """Enforce the rule inside the block; yields the list of violations seen."""
    violations = []
    outer = (_state["active"], _state["violations"])
    _state["active"], _state["violations"] = True, violations
    try:
        yield violations
    finally:
        # Restore the enclosing guard, which also sees what this one recorded.
        _state["active"], _state["violations"] = outer
        if outer[0]:
            outer[1].extend(violations)


def _shared_rel(path, base=None):
    """`path` relative to the shared input/, or None if it lies outside it."""
    if path is None or isinstance(path, int):
        return None
    try:
        s = os.fsdecode(path)
    except TypeError:
        return None
    s = os.path.realpath(os.path.join(base, s) if base else s)
    if s == _REAL_INPUT:
        return "."
    if s.startswith(_REAL_INPUT + os.sep):
        return s[len(_REAL_INPUT) + 1:]
    return None


def _is_published(rel):
    return bool(_PUBLISHED.match(rel.replace(os.sep, "/")))


def _violation(what, rel):
    msg = (f"test touched the shared input/ tree ({what}: input/{rel}); use "
           "isolated_tree.context_tree()/seed_site()/published_workbooks() (ADR-0137)")
    _state["violations"].append(msg)
    raise SharedInputAccess(msg)


def _check(event, args):
    if event == "open":
        path, mode, flags = args
        rel = _shared_rel(path)
        if rel is None:
            return
        writes = (any(c in mode for c in "wax+") if isinstance(mode, str)
                  else bool((flags or 0) & _WRITE_FLAGS))
        if writes:
            _violation("write", rel)
        if not _is_published(rel):
            _violation("read of an unpublished path", rel)
    elif event == "subprocess.Popen":
        _exe, argv, cwd, _env = args
        base = os.fsdecode(cwd) if cwd is not None else os.getcwd()
        if (rel := _shared_rel(base)) is not None:
            _violation("subprocess cwd", rel)
        if isinstance(argv, (str, bytes, os.PathLike)):
            argv = [argv]
        for a in argv or ():
            if not isinstance(a, (str, bytes, os.PathLike)):
                continue
            a = os.fsdecode(a).split("=", 1)[-1]
            if any(c in a for c in "*?["):
                continue  # a pattern (e.g. a `git ls-files` pathspec), not a path to open
            if (rel := _shared_rel(a, base)) is not None and not _is_published(rel):
                _violation("subprocess argument", rel)
    else:
        writes, lists = _PATH_EVENTS[event]
        fds = _DIR_FD_ARGS.get(event, {})

        def rel_of(i):
            # A relative path with a dir_fd is relative to that directory; an
            # absolute one ignores the fd.
            j = fds.get(i)
            fd = args[j] if j is not None and j < len(args) and args[j] not in (None, -1) else None
            path = args[i]
            if fd is not None and not isinstance(path, int) and not os.path.isabs(os.fsdecode(path)):
                try:
                    return _shared_rel(path, os.readlink(f"/proc/self/fd/{fd}"))
                except OSError:
                    return None
            return _shared_rel(path)

        for i in writes:
            if i < len(args) and (rel := rel_of(i)) is not None:
                _violation(f"{event} write", rel)
        for i in lists:
            if (i < len(args) and (rel := rel_of(i)) is not None
                    and not _LISTABLE.match(rel.replace(os.sep, "/"))):
                _violation(f"{event} listing", rel)
        if event == "shutil.copytree" and (rel := _shared_rel(args[0])) is not None:
            _violation("copytree out of the shared tree", rel)


def _audit(event, args):
    if not _state["active"] or getattr(_local, "exempt", False):
        return
    if event != "open" and event != "subprocess.Popen" and event not in _PATH_EVENTS:
        return
    with _exempt():
        _check(event, args)


sys.addaudithook(_audit)


def fingerprint():
    """{relative path: (mtime_ns, size)} for everything under the shared input/."""
    out = {}
    with _exempt():
        for dirpath, dirnames, filenames in os.walk(SHARED_INPUT):
            for name in (".", *dirnames, *filenames):
                p = os.path.join(dirpath, name)
                try:
                    st = os.lstat(p)
                except FileNotFoundError:
                    continue
                out[os.path.relpath(p, SHARED_INPUT)] = (st.st_mtime_ns, st.st_size)
    return out
