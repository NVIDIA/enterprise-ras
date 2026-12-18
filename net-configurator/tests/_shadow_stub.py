# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""A stand-in /etc/shadow for the ZTP and NOZTP password tests (ADR-0078 D7d).

The scripts under test verify the cumulus password against /etc/shadow with
libcrypt; the tests point them at a temporary file written here. A fixed
SHA-512 salt makes the hash a function of the password alone, so the stubbed
`nv`/`chpasswd` can model password history by comparing hashes.
"""
import ctypes
from pathlib import Path

import pytest

SALT = b"$6$eratest$"
HASH_PY = (
    "import ctypes, sys\n"
    "lib = ctypes.CDLL('libcrypt.so.1')\n"
    "lib.crypt.restype = ctypes.c_char_p\n"
    "lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]\n"
    f"print(lib.crypt(sys.stdin.read().encode(), {SALT!r}).decode())\n"
)


def _crypt(password):
    try:
        lib = ctypes.CDLL("libcrypt.so.1")
    except OSError:
        pytest.skip("libcrypt.so.1 unavailable")
    lib.crypt.restype = ctypes.c_char_p
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    return lib.crypt(password.encode(), SALT).decode()


def write_shadow(path, password, user="cumulus"):
    """Write a shadow file whose `user` entry verifies `password` (None = locked)."""
    field = _crypt(password) if password is not None else "!"
    Path(path).write_text(f"root:*:20000:0:99999:7:::\n{user}:{field}:20000:0:180:15:::\n")


def write_history(path, passwords):
    Path(path).write_text("".join(f":{_crypt(p)}:\n" for p in passwords))


def write_hasher(path):
    Path(path).write_text(HASH_PY)
