#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run an ansible-playbook command with SSHPASS set to the jump password.

    with-server-sshpass.py -- <ansible-playbook command> [args...]

The Air ProxyCommand (playbooks/vars/air_proxy.yml) authenticates to the jump
host with `sshpass -e`, which reads SSHPASS from the environment that ssh
inherits from ansible-playbook. This wrapper resolves `server_ansible_password`
for the first `[jump]` host the way that ansible-playbook run will: Ansible's
own option parser, vault setup, inventory and templating, fed the command's
arguments plus ANSIBLE_ARGS. Whole-file and per-variable `!vault`, aliases,
`-e` overrides, `--vault-id`/`--vault-password-file`/`--ask-vault-pass` all
behave as in the playbook. When no vault source is explicit, the saved
`.era-secrets/vault-pass` is used, as in scripts/ansible-playbook.sh.

It then execs the command with SSHPASS in its environment only: never in
argv, never exported to the caller's shell, never written to disk (ADR-0145).
"""
import os
import sys

from secrets_loader import find_vault_password_file, has_native_vault_source

_VAULT_FLAGS = ("--ask-vault-pass", "--ask-vault-password", "-J")
_VAULT_OPTIONS = ("--vault-id", "--vault-password-file", "--vault-pass-file")


class ResolveError(Exception):
    """Actionable message; main prints it and exits 1."""


def has_vault_arg(args: list[str]) -> bool:
    return any(a in _VAULT_FLAGS or a in _VAULT_OPTIONS
               or a.startswith(tuple(f"{o}=" for o in _VAULT_OPTIONS)) for a in args)


def playbook_args(command: list[str], environ) -> list[str]:
    """What the playbook run sees: the command's arguments, then ANSIBLE_ARGS."""
    return command[1:] + environ.get("ANSIBLE_ARGS", "").split()


def _default_vault_source(args: list[str], environ) -> None:
    """scripts/ansible-playbook.sh: use the saved vault-pass only if nothing is explicit."""
    if environ.get("ANSIBLE_VAULT_PASSWORD_FILE") or has_native_vault_source(environ) \
            or has_vault_arg(args):
        return
    saved = find_vault_password_file(environ=environ)
    if saved is not None:
        environ["ANSIBLE_VAULT_PASSWORD_FILE"] = str(saved)


def server_password(args: list[str]) -> str:
    # Imported after the vault environment is settled: Ansible reads it at import.
    from ansible.cli.playbook import PlaybookCLI
    from ansible.errors import AnsibleError
    from ansible.template import Templar

    try:
        cli = PlaybookCLI(["ansible-playbook", *args])
        try:
            cli.parse()
        except SystemExit:
            raise ResolveError("ansible-playbook rejected these arguments (see above)") from None
        loader, inventory, variable_manager = cli._play_prereqs()
        jump = inventory.groups.get("jump")
        hosts = jump.get_hosts() if jump else []
        if not hosts:
            raise ResolveError("the inventory has no [jump] host")
        hostvars = variable_manager.get_vars(host=hosts[0])
        if "server_ansible_password" not in hostvars:
            raise ResolveError("server_ansible_password is not set for the jump host")
        value = Templar(loader=loader, variables=hostvars).template(
            hostvars["server_ansible_password"])
    except AnsibleError as exc:
        raise ResolveError(f"cannot resolve server_ansible_password: {exc.message}") from None
    password = str(value)
    if not password:
        raise ResolveError("server_ansible_password is empty")
    return password


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] != "--":
        print("usage: with-server-sshpass.py -- <ansible-playbook command> [args...]",
              file=sys.stderr)
        return 2
    command = argv[1:]
    args = playbook_args(command, os.environ)
    _default_vault_source(args, os.environ)
    try:
        password = server_password(args)
    except ResolveError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    env = {**os.environ, "SSHPASS": password}
    try:
        os.execvpe(command[0], command, env)
    except OSError as exc:
        print(f"❌ cannot run {command[0]}: {exc}", file=sys.stderr)
        return 127
    return 0  # pragma: no cover - execvpe does not return


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
