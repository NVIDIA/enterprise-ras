# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: MIT

SHELL := /bin/bash

ANSIBLE_PLAYBOOK := scripts/ansible-playbook.sh

.PHONY: help test generate deploy clean clean-output clean-all docs setup ztp-setup ztp-update oob-setup \
        lint restart-ldap restart-ldap-direct \
        list-archs list-sites switch-ztp-deploy \
        help-generate help-ztp-setup help-oob-setup help-switch-ztp-deploy \
        help-deploy-servers deploy-servers deploy-servers-via-jump help-air \
        use show-context clear-context import \
        topology validate-topology validate validate-excel validate-ztp validate-ztp-direct \
        convert-workbook complete-workbook \
        validate-config validate-servers validate-oob-bgp validate-mh-failover fix-ext-storage \
        validate-ping-matrix validate-lldp-hosts validate-lldp-switches \
        air-setup help-air-setup air-connect air-show air-auth-test air-ssh-check air-deploy air-destroy air-list air-budget air-full-deploy deploy-exclude-servers \
        inventory status test-coverage test-fast push-switch-configs \
        deploy validate-all

# ASCII upper-case, shell-free (a $(shell) per variable would cost a fork on
# every make invocation).
_UC = $(subst a,A,$(subst b,B,$(subst c,C,$(subst d,D,$(subst e,E,$(subst f,F,\
      $(subst g,G,$(subst h,H,$(subst i,I,$(subst j,J,$(subst k,K,$(subst l,L,\
      $(subst m,M,$(subst n,N,$(subst o,O,$(subst p,P,$(subst q,Q,$(subst r,R,\
      $(subst s,S,$(subst t,T,$(subst u,U,$(subst v,V,$(subst w,W,$(subst x,X,\
      $(subst y,Y,$(subst z,Z,$(1)))))))))))))))))))))))))))

# ARCH and SITE must be shell-safe before they reach a shell, and so before the
# first $(shell): make 4.4+ expands every exported variable, command-line ones
# included, into the environment of each $(shell) it runs. A command-line or
# environment variable is recursively expanded, so the checks read the raw text
# with $(value …) and never expand it: `ARCH='x$(shell cmd)'` or a `${…}`
# reference is refused as text instead of running while it is being checked.
# Only make's own string functions are used, and no $(eval): a function result
# is not expanded again, so nothing in the value is ever interpreted.
_NAME_CHARS := a b c d e f g h i j k l m n o p q r s t u v w x y z \
               A B C D E F G H I J K L M N O P Q R S T U V W X Y Z \
               0 1 2 3 4 5 6 7 8 9 _ - .
_strip_name_chars = $(if $(2),$(call _strip_name_chars,$(subst $(firstword $(2)),,$(1)),$(wordlist 2,$(words $(2)),$(2))),$(1))
_NAME_LPAREN := (
_NAME_RPAREN := )
# $(call _assert_safe_var,VAR,LABEL,Noun) checks VAR and names it LABEL in the
# operator-facing message; $(call _assert_safe_name,VAR,Noun) checks VAR itself.
_assert_safe_var = $(strip \
  $(if $(findstring $$,$(value $(1))),$(error Invalid $(2) '$(value $(1))': '$$' is not allowed. $(3) match [A-Za-z0-9._-])) \
  $(if $(filter-out 1,$(words $(value $(1)))),$(error Invalid $(2) '$(value $(1))': whitespace is not allowed. $(3) match [A-Za-z0-9._-])) \
  $(if $(findstring $(_NAME_LPAREN),$(value $(1)))$(findstring $(_NAME_RPAREN),$(value $(1))),$(error Invalid $(2) '$(value $(1))': parentheses are not allowed. $(3) match [A-Za-z0-9._-])) \
  $(if $(call _strip_name_chars,$(value $(1)),$(_NAME_CHARS)),$(error Invalid $(2) '$(value $(1))': contains character(s) outside [A-Za-z0-9._-])))
_assert_safe_name = $(call _assert_safe_var,$(1),$(1),$(2))
# Every command-line spelling (ARCH=, arch=, Site=, …) and the canonical names
# from any origin.
$(foreach _v,$(.VARIABLES),$(if $(filter command line,$(origin $(_v))),\
    $(if $(filter ARCH,$(call _UC,$(_v))),$(call _assert_safe_var,$(_v),ARCH,Architecture names))\
    $(if $(filter SITE,$(call _UC,$(_v))),$(call _assert_safe_var,$(_v),SITE,Site names))))
ifdef ARCH
$(call _assert_safe_name,ARCH,Architecture names)
endif
ifdef SITE
$(call _assert_safe_name,SITE,Site names)
endif

# ============================================================================
# Architecture + Site Configuration
# ============================================================================
# ARCH  — deployment architecture type (e.g. 2-8-5-200)
# SITE  — deployment site name         (default: default)
#
# Priority order for each variable:
#   1. Command line:   make generate ARCH=2-8-5-200 SITE=customer-a
#   2. Context file:   .era-context   (set with: make use ARCH=... SITE=...)
#   3. Environment variable
#   4. SITE falls back to "default" if not set anywhere
#
# The supported-arch set is read from the generated registry
# scripts/valid_archs.yml (source of truth: data-models/models, ERA-88) —
# the same file scripts/_valid_archs.py serves to every Python reader.
# The registry-repair targets (Makefile.internal) must stay runnable when the
# registry is missing, so only they are exempt from the fail-closed guard.
VALID_ARCHS     := $(shell sed -n 's/^  - //p' scripts/valid_archs.yml 2>/dev/null)
_REGISTRY_REPAIR_GOALS := valid-archs check-valid-archs
_REGISTRY_HINT := $(if $(wildcard ../Makefile.internal),regenerate it with `make valid-archs`,restore it from your release: re-extract scripts/valid_archs.yml from the release tarball or run `git checkout -- scripts/valid_archs.yml` in a git clone)
ifeq ($(strip $(VALID_ARCHS)),)
    ifneq ($(filter-out $(_REGISTRY_REPAIR_GOALS),$(MAKECMDGOALS)),)
        $(error scripts/valid_archs.yml is missing or empty — $(_REGISTRY_HINT))
    else ifeq ($(strip $(MAKECMDGOALS)),)
        $(error scripts/valid_archs.yml is missing or empty — $(_REGISTRY_HINT))
    endif
endif

# Reusable architecture description block — keeps help/error messages DRY
define print_archs
	@echo "  2-2-3-400   (2 CPUs, 2 GPUs, 3 NICs, 400G — Air-validated: noztp SU 5)"
	@echo "  2-4-3-200   (2 CPUs, 4 GPUs, 3 NICs, 200G)"
	@echo "  2-4-5-400   (2 CPUs, 4 GPUs, 5 NICs, 400G — depopulated 2-8-5-200)"
	@echo "  2-4-5-800   (2 CPUs, 4 GPUs, 5 NICs, 800G — GB300 NVL72)"
	@echo "  2-8-5-200   (2 CPUs, 8 GPUs, 5 NICs, 200G)"
	@echo "  2-8-5-400   (2 CPUs, 8 GPUs, 5 NICs, 400G — generated only, not yet Air-deployed)"
	@echo "  2-8-9-400   (2 CPUs, 8 GPUs, 9 NICs, 400G)"
	@echo "  2-8-9-800   (2 CPUs, 8 GPUs, 9 NICs, 800G — dual-plane GPU fabric)"
	@echo "  2-8-9-400-SP (2 CPUs, 8 GPUs, 9 NICs, 400G — single-plane GPU fabric)"
	@echo "  2-2-1-NA    (2 CPUs, 2 GPUs, 1 NIC, no E/W — inference, not yet Air-deployed)"
	@echo "  2-4-1-NA    (2 CPUs, 4 GPUs, 1 NIC, no E/W — inference, Air-validated: noztp SU 5)"
	@echo "  2-8-1-NA    (2 CPUs, 8 GPUs, 1 NIC, no E/W — inference, not yet Air-deployed)"
endef

# Shell-context version for use inside if/for blocks (no @ prefix, with \)
ARCHS_ECHO = echo "  • 2-2-3-400   (2 CPUs, 2 GPUs, 3 NICs, 400G — Air-validated: noztp SU 5)"; \
             echo "  • 2-4-3-200   (2 CPUs, 4 GPUs, 3 NICs, 200G)"; \
             echo "  • 2-4-5-400   (2 CPUs, 4 GPUs, 5 NICs, 400G — depopulated 2-8-5-200)"; \
             echo "  • 2-4-5-800   (2 CPUs, 4 GPUs, 5 NICs, 800G — GB300 NVL72)"; \
             echo "  • 2-8-5-200   (2 CPUs, 8 GPUs, 5 NICs, 200G)"; \
             echo "  • 2-8-5-400   (2 CPUs, 8 GPUs, 5 NICs, 400G — generated only, not yet Air-deployed)"; \
             echo "  • 2-8-9-400   (2 CPUs, 8 GPUs, 9 NICs, 400G)"; \
             echo "  • 2-8-9-800   (2 CPUs, 8 GPUs, 9 NICs, 800G — dual-plane GPU fabric)";	\
             echo "  • 2-8-9-400-SP (2 CPUs, 8 GPUs, 9 NICs, 400G — single-plane GPU fabric)"; \
             echo "  • 2-2-1-NA    (2 CPUs, 2 GPUs, 1 NIC, no E/W — inference, not yet Air-deployed)"; \
             echo "  • 2-4-1-NA    (2 CPUs, 4 GPUs, 1 NIC, no E/W — inference, Air-validated: noztp SU 5)"; \
             echo "  • 2-8-1-NA    (2 CPUs, 8 GPUs, 1 NIC, no E/W — inference, not yet Air-deployed)";

# ---------------------------------------------------------------------------
# Case-insensitive command-line variable names
# ---------------------------------------------------------------------------
# Make variable names are case-sensitive, so `make ... site=default` silently
# sets an unrelated variable and SITE falls through to .era-context — the
# command appears to work while targeting a different deployment. Any case is
# now accepted: site=, Site=, SITE= all reach SITE.
#
# Runs BEFORE the .era-context block so an alias wins over the context file,
# exactly as the canonical uppercase form does. A variable already given in its
# canonical form is never overwritten, so `ARCH=x arch=y` keeps x.
#
# Every variable an operator may pass. Anything not listed is left alone —
# aliasing arbitrary names would let a typo silently become a real setting.
_USER_VARS := ARCH SITE EXCEL LDAP NOZTP SIM FIX FORCE ALL MIN VRF \
              IMPORT_SITE IMPORT_SKIP_VALIDATE GENERATE_SKIP_VALIDATE \
              DEPLOY_SKIP_VALIDATE SKIP_UPLOAD SERVER_CONFIG SWITCHES_ONLY \
              AUTO_CONFIRM RETRIES RETRY_DELAY ANSIBLE_VER AIR_DISPLAY_FIX ON_AIR

# A lower/mixed-case command-line alias beats an environment or file value of
# the canonical name (`FORCE=1 make air-destroy force=0` is off); only an
# explicit canonical command-line value (`FORCE=...`) wins over the alias.
# On/off flags (normalised below). Their aliases are `override` so `make -e`
# cannot let an environment value beat them; other variables (ARCH, SITE)
# stay plain so their later value normalisation still applies.
_BOOL_FLAGS := NOZTP FORCE AUTO_CONFIRM SERVER_CONFIG FIX SWITCHES_ONLY
define _alias_to_canonical
  ifneq ($$(origin $(2)),command line)
    $(if $(filter $(2),$(_BOOL_FLAGS)),override )$(2) := $$(value $(1))
  endif
endef

$(foreach _v,$(.VARIABLES),$(if $(filter command line,$(origin $(_v))),\
    $(if $(filter $(call _UC,$(_v)),$(_USER_VARS)),\
        $(if $(filter $(call _UC,$(_v)),$(_v)),,\
            $(eval $(call _alias_to_canonical,$(_v),$(call _UC,$(_v))))))))

# On/off operator flags: one truth table for every recipe (ERA-255).
#   unset, empty or 0 -> off (empty)    1 -> on (1)    anything else -> error
# Normalised here, once, so `$(if $(NOZTP),...)` and `[ "$(NOZTP)" = "1" ]`
# can never disagree, and FORCE=0 no longer reaches air-destroy as --force.

define _normalise_flag
  ifeq ($$(strip $$($(1))),1)
    override $(1) := 1
  else ifeq ($$(strip $$($(1))),0)
    override $(1) :=
  else ifeq ($$(strip $$($(1))),)
    override $(1) :=
  else
    $$(error $(1)='$$($(1))' ($$(origin $(1))) is not a recognised value: use $(1)=1 for on, $(1)=0 or leave it unset for off)
  endif
endef

# An explicit SERVER_CONFIG=0 is an opt-out (air-deploy --no-server-config):
# without it NOZTP=1 turns server config on (ERA-255).
# A recursive make sees SERVER_CONFIG already normalised to empty, so the
# opt-out is passed down in ERA_SERVER_CONFIG_OFF.
_SERVER_CONFIG_OFF := $(if $(filter 0,$(strip $(SERVER_CONFIG))),1,$(if $(strip $(SERVER_CONFIG)),,$(ERA_SERVER_CONFIG_OFF)))
export ERA_SERVER_CONFIG_OFF := $(_SERVER_CONFIG_OFF)
$(foreach _f,$(_BOOL_FLAGS),$(eval $(call _normalise_flag,$(_f))))

# Normalize the ARCH *value* case-insensitively against the known set, so
# `2-8-9-400-sp` resolves to `2-8-9-400-SP`. Only `-SP` carries uppercase, and
# it is the one arch people reliably mistype. Unknown values pass through
# untouched so check_arch still reports them with the value the operator typed.
#
# A plain `ARCH := …` is ignored by make when ARCH came from the command line
# (`make generate ARCH=…`), so that spelling needs `override`. `override` changes
# `$(origin ARCH)` to `override`; every origin test below therefore accepts both
# `command line` and `override` via _ARCH_ON_CLI.
_ARCH_ON_CLI := $(filter command line,$(origin ARCH))
# Any command-line spelling of SITE (SITE=, site=, Site=) counts as explicit; the
# canonical SITE materialised from an alias above has origin `file`, not
# `command line`, so $(origin SITE) alone would miss `site=`.
_SITE_ON_CLI := $(strip $(foreach _v,$(.VARIABLES),\
    $(if $(and $(filter command line,$(origin $(_v))),$(filter SITE,$(call _UC,$(_v)))),1)))
ifdef ARCH
    _ARCH_MATCH := $(shell printf '%s\n' $(VALID_ARCHS) | \
        awk -v a='$(ARCH)' 'tolower($$0)==tolower(a){print; exit}')
    ifneq ($(_ARCH_MATCH),)
        ifneq ($(_ARCH_ON_CLI),)
            override ARCH := $(_ARCH_MATCH)
        else
            ARCH := $(_ARCH_MATCH)
        endif
    endif
endif

# Read from .era-context if not already set on command line.
#
# We route the read through scripts/_era_context.py so malformed or
# hostile context values (path traversal in site, command-substitution
# in arch, etc.) never reach make-variable assignment. The validator
# rejects such values with a non-zero exit and prints nothing on
# stdout; on success it prints shell-quoted assignments that we
# parse with make's string functions. A raw `$(shell grep | cut)`
# here would let untrusted content influence every make invocation.
ifneq ($(wildcard .era-context),)
    _CTX := $(shell python3 scripts/_era_context.py 2>/dev/null)
    ifndef ARCH
        # Extract the _ARCH='...' token, strip the prefix + surrounding
        # single quotes emitted by shlex.quote.
        _CTX_ARCH := $(patsubst _ARCH=%,%,$(filter _ARCH=%,$(_CTX)))
        _CTX_ARCH := $(subst ',,$(_CTX_ARCH))
        # Belt-and-braces: only accept values in the known arch set.
        _CTX_ARCH := $(filter $(VALID_ARCHS),$(_CTX_ARCH))
        ifneq ($(_CTX_ARCH),)
            ARCH := $(_CTX_ARCH)
        endif
    endif
    ifndef SITE
        _CTX_SITE := $(patsubst _SITE=%,%,$(filter _SITE=%,$(_CTX)))
        _CTX_SITE := $(subst ',,$(_CTX_SITE))
        ifneq ($(_CTX_SITE),)
            SITE := $(_CTX_SITE)
        endif
    endif
endif

# Default site if still not set
SITE ?= default

# ---------------------------------------------------------------------------
# SITE must be shell-safe BEFORE it reaches a shell.
#
# `scripts/_era_context.py` already validates SITE against
# `^[A-Za-z0-9_-][A-Za-z0-9._-]*$` — but only for the value read from
# `.era-context`. A command-line `SITE=` bypasses that entirely, and the very
# next block splices it into `$(shell ... '$(SITE)' ...)`, which make evaluates
# on EVERY invocation regardless of target. A single quote in the value ends
# the quoting there, before any recipe runs. The same value also reaches 29
# recipe lines unquoted.
#
# Validating once, here, covers the parse-time shell and every recipe at the
# same time. Done with make's own string functions rather than a shell test:
# handing the value to a shell in order to decide whether it is safe for a
# shell is the bug, not the fix.
# Re-run here because SITE may now come from .era-context or the default.
$(call _assert_safe_name,SITE,Site names)

# A command-line SITE= must name the directory import-excel.py actually writes.
# The importer collapses hyphen runs, trims edge hyphens and maps `.` to `-`
# (scripts/_site_name.py); applying the same rule here keeps import, generate
# and deploy on one directory. Safe to hand to $(shell): the charset guard
# above has already run. `override` because a command-line value cannot be
# reassigned otherwise (see _ARCH_ON_CLI).
ifneq ($(_SITE_ON_CLI),)
    _SITE_CANON := $(shell python3 scripts/_site_name.py '$(SITE)')
    ifneq ($(_SITE_CANON),)
        ifneq ($(_SITE_CANON),$(SITE))
            $(warning SITE '$(SITE)' is stored on disk as '$(_SITE_CANON)' (import-excel.py naming) — using '$(_SITE_CANON)')
            override SITE := $(_SITE_CANON)
        endif
    endif
endif


# Normalize the SITE *value* against the site directories that actually exist
# for this arch. Sites are operator-named, so there is no fixed list to match
# against — `Customer-A` and `customer-a` are both plausible spellings of one
# real directory. An exact directory always wins; otherwise look in output/
# first (where a generated site lives), then input/, for a case-insensitive
# match. No match leaves SITE as typed, so the "no generated output at ..."
# error still names what the operator asked for. On a case-insensitive
# filesystem (macOS default) the $(wildcard) already hits the differently-cased
# directory, so SITE keeps the typed spelling and no warning is printed.
# `override`: a plain `SITE :=` cannot reassign a command-line variable, which
# is how every operator and CI passes it (GitLab #63) — so the block used to
# fire only for environment/.era-context values. Downstream code keys on
# _SITE_ON_CLI, not $(origin SITE), for the same reason as _ARCH_ON_CLI.
# Skipped when EXCEL= is given: those targets take the arch from the workbook
# (import-excel.py / _excel_context.py), so $(ARCH) here may be a stale
# .era-context value and a match under it would retarget the wrong arch's site.
# The importer still applies _site_name.py to the typed value.
ifdef ARCH
ifeq ($(EXCEL),)
    ifeq ($(wildcard output/$(ARCH)/$(SITE)/ input/$(ARCH)/$(SITE)/),)
        _SITE_MATCH := $(shell for d in output/$(ARCH)/*/ input/$(ARCH)/*/; do \
            [ -d "$$d" ] || continue; \
            b=$$(basename "$$d"); \
            if [ "$$(printf '%s' "$$b" | tr 'A-Z' 'a-z')" = \
                 "$$(printf '%s' '$(SITE)' | tr 'A-Z' 'a-z')" ]; then \
                printf '%s' "$$b"; break; \
            fi; \
        done 2>/dev/null)
        ifneq ($(_SITE_MATCH),)
            ifneq ($(_SITE_MATCH),$(SITE))
                $(warning SITE '$(SITE)' matches existing site directory '$(_SITE_MATCH)' — using '$(_SITE_MATCH)')
                override SITE := $(_SITE_MATCH)
            endif
        endif
    endif
endif
endif

INPUT_XLSX        = input/$(ARCH)/$(SITE)/$(ARCH).xlsx
INVENTORY_DIR     = output/$(ARCH)/$(SITE)/inventory

# Auto-detect LDAP: explicit LDAP=1 on command line takes priority,
# otherwise detected at runtime inside targets (not at Makefile parse time).
ifdef LDAP
    _LDAP_ACTIVE := 1
endif

# Runtime LDAP detection — call this inside targets that need it.
# Checks the generated inventory only when actually needed.
define detect_ldap
	$(if $(_LDAP_ACTIVE),,$(eval _LDAP_ACTIVE := $(shell grep -A1 '^ldap:' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null | grep -q 'enabled: true' && echo 1)))
endef

# Shell condition: LDAP=1 on the command line, else the inventory as it is
# when the recipe line runs; switch-ztp-deploy regenerates it in Step 1, so
# Step 4 follows the workbook the parser just read (ERA-254).
_ldap_on_now = { [ "$(_LDAP_ACTIVE)" = "1" ] || grep -A1 '^ldap:' '$(INVENTORY_DIR)/group_vars/all/main.yml' 2>/dev/null | grep -q 'enabled: true'; }
CONFIG_OUTPUT_DIR = output/$(ARCH)/$(SITE)/configs

# Validate ansible-core version meets the floor. The floor is read from
# requirements.txt rather than restated here: a hardcoded copy silently went
# stale across the 2.20.4 -> 2.21.4 bump and stopped warning about the very
# versions that bump was removing (ERA-114).
define check_ansible
	@ANSIBLE_VER=$$(ansible --version 2>/dev/null | head -1 | grep -oP 'core \K[0-9.]+'); \
	MIN=$$(grep -oP '^ansible-core>=\K[0-9]+(\.[0-9]+)*' requirements.txt 2>/dev/null); \
	if [ -z "$$ANSIBLE_VER" ]; then \
		echo "⚠️  WARNING: ansible not found — install with: pip install -r requirements.txt"; \
	elif [ -z "$$MIN" ]; then \
		echo "⚠️  WARNING: could not read the ansible-core floor from requirements.txt — version not checked"; \
	elif [ "$$(printf '%s\n' "$$MIN" "$$ANSIBLE_VER" | sort -V | head -1)" != "$$MIN" ]; then \
		echo "⚠️  WARNING: ansible-core $$ANSIBLE_VER is below minimum $$MIN — upgrade with: pip install -r requirements.txt"; \
	fi
endef

# Refuse to generate/deploy with a switch password that fails the ERA policy
# (ADR-0078: Cumulus password-security rules; placeholders such as CHANGE_ME,
# ADR-0091/0100), or with the status page enabled but no
# dedicated, non-placeholder status_page_password. Server-side passwords are
# not gated. SECRETS_PASSWORD_POLICY=placeholder cannot relax switch passwords
# (generated configs enable hardening, ADR-0078 D7c); ERA_DEV_ALLOW_PLACEHOLDER_SECRETS=1
# (development only: warns, records output/<arch>/<site>/DEV-PLACEHOLDER-SECRETS.txt)
# accepts the shipped switch placeholders; GENERATE_SKIP_VALIDATE=1 (generate)
# or DEPLOY_SKIP_VALIDATE=1 (deploy targets) bypasses, like their Excel gates.
SECRETS_PASSWORD_POLICY ?= hardening
define check_secrets
	@python3 scripts/check_secrets.py --arch $(ARCH) --site $(SITE) --policy $(SECRETS_PASSWORD_POLICY) || { \
		echo "   Set GENERATE_SKIP_VALIDATE=1 or DEPLOY_SKIP_VALIDATE=1 to bypass (not recommended)."; \
		[ -z "$(GENERATE_SKIP_VALIDATE)$(DEPLOY_SKIP_VALIDATE)" ] && exit 1; \
		echo "   *_SKIP_VALIDATE set — proceeding anyway."; \
	}
endef

# Validate ARCH is set and input directory exists
define check_arch
	@if [ -z "$(ARCH)" ]; then \
		echo "❌ ERROR: ARCH not specified"; \
		echo ""; \
		echo "Set architecture with one of:"; \
		echo "  • make use ARCH=<type>              (saves to .era-context)"; \
		echo "  • make $(1) ARCH=<type>             (one-time override)"; \
		echo "  • make $(1) ARCH=<type> SITE=<name> (specific site)"; \
		echo ""; \
		echo "Available architectures:"; \
		$(ARCHS_ECHO) \
		echo ""; \
		exit 1; \
	fi
	@if [ ! -d "input/$(ARCH)" ]; then \
		echo "❌ ERROR: Unknown architecture '$(ARCH)'"; \
		echo ""; \
		echo "Available architectures:"; \
		ls -1d input/*/ 2>/dev/null | xargs -n1 basename | sed 's/^/  • /'; \
		echo ""; \
		exit 1; \
	fi
endef

# ============================================================================
# Context Management
# ============================================================================

import:  ## Import a filled-out Excel file — auto-detects arch/site from the file
	@if [ -z "$(EXCEL)" ]; then \
		echo "❌ ERROR: EXCEL not specified"; \
		echo ""; \
		echo "Usage: make import EXCEL=/path/to/your-config.xlsx"; \
		echo "       make import EXCEL=/path/to/your-config.xlsx SITE=my-lab"; \
		echo ""; \
		echo "The script reads 'architecture' and 'site_name' from the Excel"; \
		echo "Settings tab and copies the file to input/<arch>/<site>/<arch>.xlsx,"; \
		echo "then saves the context so all make commands use it automatically."; \
		echo ""; \
		exit 1; \
	fi
	@# Validate before importing so a poisoned workbook is rejected at ingest
	@# (security review #6): import is the documented first step and several Excel-sourced
	@# fields reach root-executed configs. IMPORT_SKIP_VALIDATE=1 escapes it.
	@if [ "$(IMPORT_SKIP_VALIDATE)" != "1" ]; then \
		python3 scripts/validate_excel.py "$(EXCEL)" || \
			{ echo "❌ Excel validation failed — not importing. Fix the issues above (or IMPORT_SKIP_VALIDATE=1 to override)."; exit 1; }; \
	fi
	@if [ -n "$(IMPORT_SITE)" ]; then \
		python3 scripts/import-excel.py "$(EXCEL)" --site "$(IMPORT_SITE)" || \
			{ echo "❌ Import failed. Check the Excel file and try again."; exit 1; }; \
	else \
		python3 scripts/import-excel.py "$(EXCEL)" || \
			{ echo "❌ Import failed. Check the Excel file and try again."; exit 1; }; \
	fi

complete-workbook:  ## Write <arch>-complete.xlsx with every resolved IP - requires ARCH, optional SITE
	$(call check_arch,$@)
	@python3 scripts/emit_complete_workbook.py \
		--source input/$(ARCH)/$(SITE)/$(ARCH).xlsx \
		--arch $(ARCH) --site $(SITE)

# IMPORT_SITE is only set when the user explicitly passes SITE= (any spelling) on
# the command line. This prevents the SITE ?= default fallback from overriding
# the Excel site_name.
ifneq ($(_SITE_ON_CLI),)
    IMPORT_SITE := $(SITE)
else
    IMPORT_SITE :=
endif

use:  ## Set current architecture and site (saves to .era-context)
	@if [ -z "$(ARCH)" ]; then \
		echo "❌ ERROR: ARCH not specified"; \
		echo ""; \
		echo "Usage: make use ARCH=<type> [SITE=<name>]"; \
		echo ""; \
		echo "Available architectures:"; \
		$(ARCHS_ECHO) \
		exit 1; \
	fi
	@if [ ! -d "input/$(ARCH)" ]; then \
		echo "❌ ERROR: Unknown architecture '$(ARCH)'"; \
		exit 1; \
	fi
	@echo "# ERA Deployment Context" > .era-context
	@echo "# Auto-generated. Do not commit to version control." >> .era-context
	@echo "# Set with: make use ARCH=<type> [SITE=<name>]" >> .era-context
	@echo "" >> .era-context
	@echo "arch: $(ARCH)" >> .era-context
	@echo "site: $(SITE)" >> .era-context
	@echo ""
	@echo "✓ Set arch=$(ARCH)  site=$(SITE)"
	@echo ""
	@echo "You can now run commands without specifying ARCH/SITE:"
	@echo "  make generate"
	@echo "  make switch-ztp-deploy"
	@echo "  make validate-ztp"
	@echo ""

show-context:  ## Show current deployment context
	@if [ -f ".era-context" ]; then \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  Current Deployment Context"; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo ""; \
		grep -v '^#' .era-context | grep -v '^$$'; \
		echo ""; \
		echo "  Input:     input/$(ARCH)/$(SITE)/$(ARCH).xlsx"; \
		echo "  Inventory: output/$(ARCH)/$(SITE)/inventory/"; \
		echo "  Configs:   output/$(ARCH)/$(SITE)/configs/"; \
		echo ""; \
		echo "To change: make use ARCH=<type> [SITE=<name>]"; \
		echo "To clear:  make clear-context"; \
	else \
		echo "No deployment context set."; \
		echo ""; \
		echo "Set with: make use ARCH=<type> [SITE=<name>]"; \
		echo ""; \
		echo "Available architectures:"; \
		$(ARCHS_ECHO) \
	fi

clear-context:  ## Clear deployment context (removes .era-context)
	@rm -f .era-context
	@echo "✓ Cleared deployment context"
	@echo "  You will need to specify ARCH=<type> for commands."

help:  ## Show this help message
	@echo "ERA Network Automation - Available Commands:"
	@echo ""
	@if [ -f ".era-context" ]; then \
		_ARCH=$$(grep '^arch:' .era-context 2>/dev/null | cut -d' ' -f2); \
		_SITE=$$(grep '^site:' .era-context 2>/dev/null | cut -d' ' -f2); \
		echo "Current context: arch=$$_ARCH  site=$$_SITE (from .era-context)"; \
		echo ""; \
	else \
		echo "No context set. Use: make use ARCH=<type> [SITE=<name>]"; \
		echo ""; \
	fi
	@grep -hE '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-25s\033[0m %s\n", $$1, $$2}'
	@echo ""
	@echo "Architectures (CPUs-GPUs-NICs-Speed):"
	$(print_archs)
	@echo ""
	@echo "Quick Start (one command each):"
	@echo "  make deploy EXCEL=my-config.xlsx   # Full pipeline: validate + import + generate + Air + ZTP"
	@echo "  make validate-all                  # Validate everything: topology + ZTP + config + servers"
	@echo ""
	@echo "Step by Step:"
	@echo "  make import EXCEL=my-config.xlsx   # Import filled Excel (auto-detects arch/site)"
	@echo "  make generate                      # Generate switch configs + topology"
	@echo "  make air-full-deploy               # Generate + Air simulation + ZTP deploy"
	@echo "  make switch-ztp-deploy             # ZTP deployment only"
	@echo ""
	@echo "Manual Context:"
	@echo "  make use ARCH=2-8-5-200           # Set arch once (SITE defaults to 'default')"
	@echo "  make use ARCH=2-8-5-200 SITE=lab  # Set arch + custom site"
	@echo ""
	@echo "Detailed Help (available topics):"
	@echo "  make help-generate           make help-switch-ztp-deploy"
	@echo "  make help-ztp-setup          make help-oob-setup"
	@echo "  make help-deploy-servers     make help-air"
	@echo "  make help-air-setup          make help-air-destroy"

list-archs:  ## List available architecture types
	@echo "Available architectures:"
	@echo ""
	$(print_archs)
	@echo ""
	@echo "Naming: {CPUs}-{GPUs}-{NICs}-{B}  (B = avg per-GPU East/West bandwidth, Gbps)"
	@echo ""
	@echo "Usage: make <command> ARCH=<type> [SITE=<name>]"

list-sites:  ## List existing sites for current or specified ARCH
	@if [ -z "$(ARCH)" ]; then \
		echo "Sites across all architectures:"; \
		echo ""; \
		for arch in input/*/; do \
			arch=$${arch%/}; arch=$${arch#input/}; \
			echo "  $$arch:"; \
			ls -1 input/$$arch/ 2>/dev/null | sed 's/^/    • /'; \
		done; \
	else \
		echo "Sites for arch=$(ARCH):"; \
		echo ""; \
		ls -1 input/$(ARCH)/ 2>/dev/null | sed 's/^/  • /'; \
	fi

# ============================================================================
# Detailed Help
# ============================================================================

help-switch-ztp-deploy:  ## Show detailed help for switch-ztp-deploy
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make switch-ztp-deploy - Complete ZTP Deployment Workflow"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "DESCRIPTION:"
	@echo "  Orchestrates the complete ZTP deployment process in one command."
	@echo "  Validates the workbook first, generates configs, then sets up the"
	@echo "  OOB server, LDAP, the status page and the ZTP server."
	@echo ""
	@echo "REQUIRED:"
	@echo "  ARCH=<type>    Architecture type ($(VALID_ARCHS))"
	@echo ""
	@echo "OPTIONAL:"
	@echo "  SITE=<name>    Site name (default: 'default')"
	@echo "  LDAP=1         Force LDAP setup (auto-detected from Excel ldap_enabled)"
	@echo ""
	@echo "EXAMPLES:"
	@echo "  make switch-ztp-deploy ARCH=2-8-5-200"
	@echo "  make switch-ztp-deploy ARCH=2-8-5-200 SITE=customer-a"
	@echo "  make switch-ztp-deploy ARCH=2-8-5-200 LDAP=1"
	@echo ""
	@echo "WORKFLOW STEPS:"
	@echo "  0. Validate the workbook (before any remote call; DEPLOY_SKIP_VALIDATE=1 skips it)"
	@echo "  1. Generate Inventory from Excel"
	@echo "  2. Generate Switch Configs + Topology"
	@echo "  3. Configure OOB Server"
	@echo "  4. Configure LDAP (if enabled; a failure stops the deploy)"
	@echo "  5. Setup ZTP Server (skipped with NOZTP=1; a failure stops the deploy)"
	@echo "  6. Install Operator Status Page"
	@echo ""

help-generate:  ## Show detailed help for generate
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make generate - Generate Inventory, Configs & Topology"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "DESCRIPTION:"
	@echo "  Pipeline that regenerates everything from the Excel source:"
	@echo "    0. Validate the Excel, check secrets.yml passwords"
	@echo "    1. Parse Excel → Ansible inventory (host_vars, group_vars, hosts)"
	@echo "    2. Generate NVUE CLI configuration scripts for all switches"
	@echo "    3. Generate NVIDIA Air topology file"
	@echo "    4. Generate per-node Node Instruction scripts"
	@echo "    5. Cross-check netplan ↔ topology eth-numbering"
	@echo "    6. Prune per-node files of nodes that left the inventory"
	@echo ""
	@echo "  Step 6 DELETES files. It removes only host_vars/<node>.yml,"
	@echo "  configs/<node>-config.sh and node-instructions/<node>.sh that an"
	@echo "  earlier 'make generate' wrote (recorded in generated-manifest.json)"
	@echo "  and whose node is no longer in inventory/hosts (renamed/disabled in"
	@echo "  the Excel). Hand-made files are reported and left alone; secrets.yml,"
	@echo "  hosts, group_vars and topology JSON are never touched. Preview with:"
	@echo "    python3 scripts/prune_stale_artifacts.py --arch <arch> --site <site> --dry-run --adopt-all"
	@echo ""
	@echo "REQUIRED:"
	@echo "  ARCH=<type>    Architecture type"
	@echo ""
	@echo "OPTIONAL:"
	@echo "  SITE=<name>    Site name (default: 'default')"
	@echo ""
	@echo "EXAMPLES:"
	@echo "  make generate ARCH=2-8-5-200"
	@echo "  make generate ARCH=2-8-5-200 SITE=customer-a"
	@echo ""
	@echo "OUTPUT:"
	@echo "  output/<arch>/<site>/inventory/   (hosts, host_vars/, group_vars/)"
	@echo "  output/<arch>/<site>/configs/     (core-01-config.sh, oob-switch-01-config.sh, etc.)"
	@echo "  output/<arch>/<site>/topology/    (Air topology JSON, node-instructions/)"
	@echo "  output/<arch>/<site>/generated-manifest.json  (per-node files owned by the generator)"
	@echo ""

help-ztp-setup:  ## Show detailed help for ztp-setup
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make ztp-setup - Setup ZTP Server"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "DESCRIPTION:"
	@echo "  One-time setup of ZTP server with dnsmasq (DHCP) and nginx."
	@echo "  Generates switch configs and copies them to ZTP server."
	@echo ""
	@echo "REQUIRED:"
	@echo "  ARCH=<type>    Architecture type"
	@echo ""
	@echo "OPTIONAL:"
	@echo "  SITE=<name>    Site name (default: 'default')"
	@echo ""
	@echo "EXAMPLES:"
	@echo "  make ztp-setup ARCH=2-8-5-200"
	@echo ""
	@echo "⚠️  WARNING: This will configure dnsmasq for DHCP"
	@echo "⚠️  Do NOT use if you already have isc-dhcp-server running!"
	@echo ""

help-oob-setup:  ## Show detailed help for oob-setup
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make oob-setup - Setup OOB Server"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "DESCRIPTION:"
	@echo "  Configures OOB server as gateway/router for management networks."
	@echo ""
	@echo "REQUIRED:"
	@echo "  ARCH=<type>    Architecture type"
	@echo ""
	@echo "OPTIONAL:"
	@echo "  SITE=<name>    Site name (default: 'default')"
	@echo ""
	@echo "EXAMPLES:"
	@echo "  make oob-setup ARCH=2-8-5-200"
	@echo ""

help-deploy-servers:  ## Show detailed help for deploy-servers
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Deploy Server Configurations"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "TWO VARIANTS:"
	@echo ""
	@echo "  make deploy-servers ARCH=<type>"
	@echo "    Direct SSH from the control host to each server's ansible_host."
	@echo "    Use when:"
	@echo "      • running on-prem with workstation→server reachability, OR"
	@echo "      • running from inside an Air sim on the [jump] host (utility in"
	@echo "        L3 OOB, dhcp-oob in legacy L2) — recommended for manual"
	@echo "        fallback, no jump-host bottleneck"
	@echo ""
	@echo "  make deploy-servers-via-jump ARCH=<type>"
	@echo "    SSH from the laptop through the OOB jump host as a ProxyJump"
	@echo "    (utility in L3 OOB, oob-server-01 in legacy L2)."
	@echo "    Use when running from a laptop with an Air sim (no shell on the"
	@echo "    in-sim jump host). Throughput is limited by that host's SSH concurrency"
	@echo "    (~3 parallel connections)."
	@echo ""
	@echo "REQUIRED:"
	@echo "  ARCH=<type>    Architecture type ($(VALID_ARCHS))"
	@echo ""
	@echo "OPTIONAL:"
	@echo "  SITE=<name>    Site name (default: 'default')"
	@echo ""
	@echo "Both variants prompt for a BECOME password — press Enter for"
	@echo "Air Ubuntu VMs (NOPASSWD sudo), or type the real sudo password"
	@echo "for on-prem hardware."
	@echo ""

help-air:  ## Show NVIDIA Air deployment guide
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  NVIDIA Air Deployment - Quick Reference"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "AUTOMATED WORKFLOW (recommended):"
	@echo ""
	@echo "  Setup (one-time):"
	@echo "    1. make air-setup                        # vault-encrypt NGC API key"
	@echo "    2. Set air_url in Excel Settings tab (AIR DEPLOYMENT section)"
	@echo "    3. make air-auth-test ARCH=<type>        # verify credentials"
	@echo ""
	@echo "  Deploy:"
	@echo "    make generate ARCH=<type>                # Excel -> configs + topology"
	@echo "    make air-deploy ARCH=<type>              # create Air sim + configure SSH"
	@echo "    make switch-ztp-deploy ARCH=<type>       # push configs to switches"
	@echo ""
	@echo "  Or all at once:"
	@echo "    make air-full-deploy ARCH=<type>         # generate + deploy + ZTP"
	@echo ""
	@echo "  Management:"
	@echo "    make air-list ARCH=<type>                # list simulations"
	@echo "    make air-budget ARCH=<type>              # check resource budget"
	@echo "    make air-ssh-check ARCH=<type>           # check SSH key auth on jump hosts"
	@echo "    make air-ssh-check ARCH=<type> FIX=1    # auto-inject SSH key if auth fails"
	@echo "    make air-destroy ARCH=<type>             # teardown simulation (auto-detect)"
	@echo "    make air-destroy ARCH=<type> SIM=<name-or-id>  # destroy specific simulation"
	@echo ""
	@echo "  Tip: run 'make air-list' first to see simulation names and IDs."
	@echo "       Use 'make help-air-destroy' for full usage."
	@echo ""
	@echo "MANUAL WORKFLOW (fallback):"
	@echo "  1. Upload topology JSON at air.nvidia.com"
	@echo "  2. Add SSH services to the jump + DHCP hosts (L3: utility,"
	@echo "     external-dhcp; legacy L2: oob-server-01, dhcp-oob)"
	@echo "  3. make air-connect ARCH=<type>            # enter SSH details"
	@echo "  4. make switch-ztp-deploy ARCH=<type>"
	@echo ""
	@echo "FULL GUIDE: docs/AIR_DEPLOYMENT_GUIDE.md"
	@echo ""

# ============================================================================
# Test Environment
# ============================================================================

setup:  ## Setup test environment
	@echo "Setting up test environment..."
	python3 -m venv .venv-test
	.venv-test/bin/pip install -r requirements.txt -r tests/requirements.txt
	@echo "✅ Test environment ready!"

test:  ## Run all tests
	@if [ ! -f .venv-test/bin/pytest ]; then \
		echo "❌ Test environment not set up. Run 'make setup' first."; \
		exit 1; \
	fi
	@echo "Running tests..."
	.venv-test/bin/pytest -v

test-coverage:  ## Run tests with coverage report
	@echo "Running tests with coverage..."
	.venv-test/bin/pytest --cov=scripts --cov-report=html --cov-report=term
	@echo "✅ Coverage report: htmlcov/index.html"

test-fast:  ## Run tests in parallel
	@echo "Running tests in parallel..."
	.venv-test/bin/pytest -v -n auto

# ============================================================================
# Core Workflow
# ============================================================================

generate:  ## Generate inventory + switch configs + Air topology - requires ARCH, optional SITE
	$(call check_arch,$@)
	$(call check_ansible)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "Step 0: Validating Excel before generation..."
	@AIR_DISPLAY_FIX="$(AIR_DISPLAY_FIX)" python3 scripts/validate_excel.py input/$(ARCH)/$(SITE)/$(ARCH).xlsx || { \
		echo ""; \
		echo "❌ Validation failed. Refusing to generate from an invalid Excel."; \
		echo "   Set GENERATE_SKIP_VALIDATE=1 to bypass (not recommended)."; \
		[ -z "$(GENERATE_SKIP_VALIDATE)" ] && exit 1; \
		echo "   GENERATE_SKIP_VALIDATE=1 set — proceeding anyway."; \
	}
	@echo "Step 0b: Checking switch passwords in secrets.yml..."
	$(call check_secrets)
	@python3 scripts/prune_stale_artifacts.py --arch $(ARCH) --site $(SITE) --mark-start
	@echo ""
	@echo "Step 1: Generating inventory from Excel for arch=$(ARCH) site=$(SITE)..."
	python3 scripts/excel_parser.py --arch $(ARCH) --site $(SITE) --skip-validate
	@echo ""
	@echo "Step 2: Generating NVUE CLI configurations..."
	@mkdir -p $(CONFIG_OUTPUT_DIR)
	$(ANSIBLE_PLAYBOOK) playbooks/generate-cli-configs.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)"
	@echo "✅ CLI configurations generated in $(CONFIG_OUTPUT_DIR)/"
	@# ERA-45: hard-fail instead of shipping a config that rendered without its
	@# Wire-Map-derived subports (usually a mislabeled GPU spine/leaf — see the
	@# validate-excel name/role warnings). The gl template emits this marker.
	@if grep -rl "rendered without Wire Map-derived" $(CONFIG_OUTPUT_DIR)/ >/dev/null 2>&1; then \
		echo ""; \
		echo "❌ generate produced switch config(s) missing Wire-Map-derived subports:"; \
		grep -rl "rendered without Wire Map-derived" $(CONFIG_OUTPUT_DIR)/ | sed 's/^/     /'; \
		echo "   A switch rendered without its Wire-Map GPU/ISL ports — commonly a"; \
		echo "   mislabeled Function (e.g. a gs-plane spine given a gl-plane Function)."; \
		echo "   Fix the node's Function in the Excel, then re-run. Aborting."; \
		exit 1; \
	fi
	@echo ""
	@echo "Step 3: Generating Air topology..."
	python3 scripts/topology_generator.py generate --arch $(ARCH) --site $(SITE) $(if $(SWITCHES_ONLY),--switches-only,)
	@if [ -n "$(SWITCHES_ONLY)" ]; then touch "output/$(ARCH)/$(SITE)/.switches-only"; \
	 else rm -f "output/$(ARCH)/$(SITE)/.switches-only"; fi
ifdef SWITCHES_ONLY
	@echo "  SWITCHES_ONLY: server VMs omitted; switch configs unchanged (server-facing ports kept as unconnected stubs)."
	@echo "  SWITCHES_ONLY: patching breakout parents -> sub-port stubs..."
	@python3 scripts/patch-air-breakout-stubs.py --arch $(ARCH) --site $(SITE)
endif
ifdef AIR_SWITCHES_ONLY
	@echo "  AIR_SWITCHES_ONLY: patching OOB to L3 mode..."
	@sed -i 's/oob_uplink_mode: l2/oob_uplink_mode: l3/' $(INVENTORY_DIR)/group_vars/oob.yml $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null || true
	@$(ANSIBLE_PLAYBOOK) playbooks/generate-cli-configs.yml \
		-i $(INVENTORY_DIR) \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)" \
		--limit "oob" > /dev/null 2>&1
	@echo "  AIR_SWITCHES_ONLY: patching topology with breakout sub-port stubs..."
	@python3 scripts/patch-air-breakout-stubs.py --arch $(ARCH) --site $(SITE)
endif
	@echo "✅ Air topology generated"
	@echo ""
	@echo "Step 4: Generating Node Instruction scripts..."
	python3 scripts/generate-node-instructions.py --arch $(ARCH) --site $(SITE)
	@echo "✅ Node Instructions generated"
	@echo ""
ifdef SWITCHES_ONLY
	@echo "Step 5: Skipping netplan ↔ topology eth-check (SWITCHES_ONLY: no server VMs)."
else
	@echo "Step 5: Cross-check netplan ↔ topology eth-numbering..."
	@python3 scripts/check-eth-consistency.py --arch $(ARCH) --site $(SITE)
endif
	@echo ""
	@echo "Step 6: Pruning per-node artefacts of nodes no longer in the inventory..."
	@python3 scripts/prune_stale_artifacts.py --arch $(ARCH) --site $(SITE)

topology:  ## Generate Air topology only - requires ARCH, optional SITE
	$(call check_arch,$@)
	python3 scripts/topology_generator.py generate --arch $(ARCH) --site $(SITE)

ip-report:  ## Emit read-only IP-assignment report from generated artifacts - requires ARCH, optional SITE
	$(call check_arch,$@)
	python3 scripts/emit_ip_report.py --arch $(ARCH) --site $(SITE)

validation-bundle:  ## Package configs/inventory/topology/reports + Excel into a sendable .zip - requires ARCH, optional SITE
	$(call check_arch,$@)
	python3 scripts/make_validation_bundle.py --arch $(ARCH) --site $(SITE)

convert-workbook:  ## Convert a legacy workbook to the intake form (ADR-0064) - EXCEL=<path> or ARCH
	@if [ -n "$(EXCEL)" ]; then \
		SRC="$(EXCEL)"; \
	elif [ -n "$(ARCH)" ]; then \
		SRC="input/$(ARCH)/$(SITE)/$(ARCH).xlsx"; \
	else \
		echo "Usage: make convert-workbook EXCEL=/path/to/legacy.xlsx"; \
		echo "       make convert-workbook ARCH=2-8-9-800 [SITE=default]"; \
		echo ""; \
		echo "Writes <name>.intake.xlsx alongside the source workbook."; \
		echo "Override the destination with OUT=/path/to/out.xlsx"; \
		exit 1; \
	fi; \
	if [ ! -f "$$SRC" ]; then \
		echo "❌ ERROR: no such workbook: $$SRC"; exit 1; \
	fi; \
	DEST="$(OUT)"; \
	if [ -z "$$DEST" ]; then \
		DEST="$${SRC%.xlsx}.intake.xlsx"; \
	fi; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "Converting to the intake form (ADR-0064)"; \
	echo "  from: $$SRC"; \
	echo "  to  : $$DEST"; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	python3 scripts/convert_workbook.py "$$SRC" "$$DEST" || exit 1; \
	echo ""; \
	echo "✓ Wrote $$DEST"; \
	echo ""; \
	echo "The intake form is the only input format (ADR-0064). Point"; \
	echo "\`make import\` / \`make generate\` at the converted workbook;"; \
	echo "the legacy original is no longer read."

validate-excel:  ## Validate Excel file before import/generate - requires EXCEL=<path> or ARCH
	@if [ -n "$(EXCEL)" ]; then \
		AIR_DISPLAY_FIX="$(AIR_DISPLAY_FIX)" python3 scripts/validate_excel.py "$(EXCEL)"; \
	elif [ -n "$(ARCH)" ]; then \
		AIR_DISPLAY_FIX="$(AIR_DISPLAY_FIX)" python3 scripts/validate_excel.py input/$(ARCH)/$(SITE)/$(ARCH).xlsx; \
	else \
		echo "Usage: make validate-excel EXCEL=/path/to/file.xlsx"; \
		echo "       make validate-excel ARCH=2-8-5-200 [SITE=default]"; \
		exit 1; \
	fi

validate-topology:  ## Validate Air topology against wiremap - requires ARCH, optional SITE
	$(call check_arch,$@)
	@echo "Validating Air topology for arch=$(ARCH) site=$(SITE)..."
	python3 scripts/topology_generator.py validate --arch $(ARCH) --site $(SITE) $(if $(wildcard output/$(ARCH)/$(SITE)/.switches-only),--switches-only,)

push-switch-configs:  ## Push NVUE configs to core + OOB (bootstraps factory/expired password if needed) - requires ARCH, optional SITE
	$(call check_arch,$@)
	$(call check_secrets)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Pushing switch configs  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	$(ANSIBLE_PLAYBOOK) playbooks/push-switch-configs.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)"

deploy-servers:  ## Deploy server configs (direct SSH) - requires ARCH, optional SITE
	$(call check_arch,$@)
	@echo "Deploying to servers (direct) for arch=$(ARCH) site=$(SITE)..."
	$(ANSIBLE_PLAYBOOK) playbooks/era-servers.yml -i $(INVENTORY_DIR)/hosts --ask-become-pass

deploy-servers-via-jump:  ## Deploy server configs via ProxyJump through the OOB jump host (Air from laptop) - requires ARCH
	$(call check_arch,$@)
	@echo "Deploying to servers (ProxyJump via the OOB jump host) for arch=$(ARCH) site=$(SITE)..."
	python3 scripts/with-server-sshpass.py -- \
		$(ANSIBLE_PLAYBOOK) playbooks/era-servers.yml -i $(INVENTORY_DIR)/hosts --ask-become-pass \
		-e "via_server=true" -f 5

ztp-setup:  ## Setup ZTP server (dnsmasq + nginx) - requires ARCH, optional SITE
	$(call check_arch,$@)
	$(call check_secrets)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Setting up ZTP Server  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "⚠️  WARNING: This will configure dnsmasq for DHCP"
	@echo "⚠️  Do NOT use if you already have isc-dhcp-server running!"
	@echo ""
	@mkdir -p $(CONFIG_OUTPUT_DIR)
	@$(ANSIBLE_PLAYBOOK) playbooks/setup-ztp-server.yml -i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)" \
		--ask-become-pass
	@echo "✅ ZTP server ready!"

air-setup:  ## Onboarding wizard: create encrypted shared Air credentials vault
	@python3 scripts/air-setup.py

help-air-setup:  ## Show air-setup usage
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make air-setup — One-time NVIDIA Air credentials onboarding"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "  Interactively collects your NGC API key, username, and SSH key path,"
	@echo "  then saves them encrypted to:"
	@echo "      .era-secrets/air-secrets.yml  (in this repo; gitignored)"
	@echo ""
	@echo "  Run this once per checkout — every 'make air-*' command across every"
	@echo "  arch and site in this repo will read from this shared vault."
	@echo ""
	@echo "  You'll be asked whether to save the vault password so it's not"
	@echo "  prompted every time. Saved passwords live at:"
	@echo "      .era-secrets/vault-pass  (mode 0600, gitignored)"
	@echo ""
	@echo "  Re-run any time to update fields — existing values are preserved"
	@echo "  for fields you don't change."
	@echo ""

# ARCH is OPTIONAL here (unlike other per-deployment targets): without it the
# wizard edits the shared template inventories/secrets.yml. Only an explicit
# command-line ARCH= selects a deployment — .era-context is deliberately NOT
# consulted, so `make secrets` always means the template.
# SITE likewise: only a command-line SITE= counts; the global $(SITE) has already
# absorbed .era-context, which must not leak another customer's site into here.
# _SITE_ON_CLI, not $(origin SITE): canonicalisation above may have `override`d
# the value, which changes its origin.
ifneq ($(_SITE_ON_CLI),)
_SECRETS_SITE := $(SITE)
else
_SECRETS_SITE := default
endif
secrets:  ## Create/edit/vault-encrypt secrets.yml (shared template; ARCH=... for one deployment)
ifneq ($(filter command line,$(origin arch) $(origin site) $(origin Arch) $(origin Site)),)
	@echo "❌ ERROR: make variables are case-sensitive — use ARCH=... / SITE=... (got a lowercase/mixed-case spelling)."; \
	 echo "   Refusing to guess: a misspelled ARCH would silently edit the shared template instead of the deployment."; \
	 exit 1
endif
ifneq ($(_ARCH_ON_CLI),)
	$(call check_arch,$@)
	@python3 scripts/secrets-setup.py --arch $(ARCH) --site $(_SECRETS_SITE)
else
	@python3 scripts/secrets-setup.py
endif

help-secrets:  ## Show secrets usage
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make secrets — Create, edit and vault-encrypt secrets.yml"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "  make secrets                         edit the shared template"
	@echo "      inventories/secrets.yml  (created from secrets.yml.example if absent)"
	@echo "      This is the seed 'make generate' copies into every arch/site the"
	@echo "      first time it runs. Existing sites keep their own copy."
	@echo ""
	@echo "  make secrets ARCH=<type> [SITE=<name>]   edit one deployment's copy"
	@echo "      output/<arch>/<site>/inventory/group_vars/all/secrets.yml"
	@echo "      (directories are created if 'make generate' has not run yet)."
	@echo "      ARCH and SITE must be given on the command line — .era-context is"
	@echo "      ignored here so a bare 'make secrets' always means the template"
	@echo "      and 'make secrets ARCH=x' always means x/default."
	@echo "      If Step 0b reports a placeholder, use the arch and site in its path."
	@echo "      For output/2-4-3-200/v9test/ run make secrets ARCH=2-4-3-200 SITE=v9test"
	@echo ""
	@echo "  The wizard prompts for active keys in docs/SECRETS_AND_VAULT.md, keeps"
	@echo "  values you don't change, and rejects switch-side passwords"
	@echo "  (switch_password, switch_ansible_password) that fail the ERA policy."
	@echo "  Generate/deploy enforce those switch checks via scripts/check_secrets.py."
	@echo "  The wizard also checks ldap_user_default_password when LDAP is enabled"
	@echo "  or deployment LDAP settings are unknown."
	@echo "  Cumu1usLinux! is allowed without an override. Other placeholders such"
	@echo "  as CHANGE_ME remain rejected; SECRETS_PASSWORD_POLICY=placeholder"
	@echo "  cannot relax switch passwords (generated configs enable hardening)."
	@echo "  Disabled LDAP skips both LDAP passwords. Deployment settings come from"
	@echo "  the workbook and inventory; unknown deployment state still checks LDAP."
	@echo "  Only the shared template asks whether to configure LDAP (default no)."
	@echo ""
	@echo "  At the end it offers to 'ansible-vault encrypt' the file. A vault"
	@echo "  password found in ANSIBLE_VAULT_PASSWORD_FILE or .era-secrets/vault-pass"
	@echo "  (the one 'make air-setup' uses for the Air vault) is offered, never"
	@echo "  assumed: say n to type a different one, then choose whether to save it"
	@echo "  to .era-secrets/vault-pass (replacing the Air password needs explicit"
	@echo "  consent). An already-encrypted secrets.yml is decrypted in memory,"
	@echo "  edited and re-encrypted — with the same password or a new one (rekey)."
	@echo "  Values are never echoed."
	@echo ""

air-connect:  ## Set Air SSH connection details - requires ARCH, optional SITE
	$(call check_arch,$@)
	@python3 scripts/air-connect.py --arch $(ARCH) --site $(SITE)

air-show:  ## Show current Air connection settings - requires ARCH, optional SITE
	$(call check_arch,$@)
	@python3 scripts/air-connect.py --arch $(ARCH) --site $(SITE) --show

# ============================================================================
# NVIDIA Air Simulation Management (API-driven)
# ============================================================================

air-auth-test:  ## Test Air API credentials and connectivity - requires ARCH
	$(call check_arch,$@)
	@python3 scripts/air-auth-test.py --arch $(ARCH) --site $(SITE)

air-deploy:  ## Create Air simulation, configure SSH, and connect - requires ARCH
	$(call check_arch,$@)
	$(call check_secrets)
	@python3 scripts/air-deploy.py --arch $(ARCH) --site $(SITE) $(if $(SERVER_CONFIG),--server-config,) $(if $(_SERVER_CONFIG_OFF),--no-server-config,) $(if $(NOZTP),--no-ztp,) $(if $(RETRIES),--retry-on-capacity $(RETRIES),) $(if $(RETRY_DELAY),--retry-delay $(RETRY_DELAY),)

air-deploy-retry:  ## Same as air-deploy but retries on capacity errors - RETRIES=3 RETRY_DELAY=300 by default
	$(call check_arch,$@)
	$(call check_secrets)
	@python3 scripts/air-deploy.py --arch $(ARCH) --site $(SITE) $(if $(SERVER_CONFIG),--server-config,) $(if $(_SERVER_CONFIG_OFF),--no-server-config,) $(if $(NOZTP),--no-ztp,) --retry-on-capacity $(or $(RETRIES),3) --retry-delay $(or $(RETRY_DELAY),300)

air-deploy-switches-only:  ## Deploy a switches-only, no-ZTP Air sim (no server VMs; full switch config + unconnected stubs) - requires ARCH
	$(call check_arch,$@)
	$(call check_secrets)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Switches-only / no-ZTP deploy  arch=$(ARCH)  site=$(SITE)"
	@echo "  (server VMs omitted; switch configs unchanged; server-facing ports"
	@echo "   kept as unconnected stubs. Validate with: make validate-switch-health)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@$(MAKE) --no-print-directory generate ARCH=$(ARCH) SITE=$(SITE) SWITCHES_ONLY=1 AIR_SWITCHES_ONLY=1
	@python3 scripts/air-deploy.py --arch $(ARCH) --site $(SITE) --no-ztp $(if $(RETRIES),--retry-on-capacity $(RETRIES),) $(if $(RETRY_DELAY),--retry-delay $(RETRY_DELAY),)

air-destroy:  ## Destroy Air simulation and clean up - requires ARCH
	$(call check_arch,$@)
	@python3 scripts/air-destroy.py --arch $(ARCH) --site $(SITE) $(if $(SIM),--sim $(SIM),) $(if $(FORCE),--force,)

help-air-destroy:  ## Show air-destroy usage and examples
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  make air-destroy — Destroy an Air simulation"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "Usage:"
	@echo "  make air-destroy ARCH=<type>                       # auto-detect simulation"
	@echo "  make air-destroy ARCH=<type> SIM=<name>            # by simulation name"
	@echo "  make air-destroy ARCH=<type> SIM=<uuid>            # by simulation ID"
	@echo "  make air-destroy ARCH=<type> SIM=<name> FORCE=1    # skip confirmation"
	@echo ""
	@echo "Options:"
	@echo "  ARCH    Architecture type (required)"
	@echo "  SITE    Site name (default: default)"
	@echo "  SIM     Simulation name or UUID (auto-detects if omitted)"
	@echo "  FORCE   Skip confirmation prompt (set to 1)"
	@echo ""
	@echo "What it does (scripts/air-destroy.py):"
	@echo "  1. Loads Air credentials (AIR_API_KEY env var or .era-secrets vault)"
	@echo "  2. Authenticates against Air (validates key with a 2xx health check)"
	@echo "  3. Finds the simulation — first match wins:"
	@echo "       - SIM=<name-or-uuid> if provided"
	@echo "       - else lookup by title 'ERA-<SITE>-<ARCH>'"
	@echo "       - else fall back to the single LOADED simulation in your account"
	@echo "         (errors if multiple loaded sims exist — pass SIM= to disambiguate)"
	@echo "  4. Prompts 'Continue? [y/N]' unless FORCE=1 is set"
	@echo "  5. Sends a single DELETE to /api/v3/simulations/<id>/"
	@echo "     NGC Air v3 deletes from any state (LOADED, INACTIVE, RUNNING) —"
	@echo "     no stop-then-delete sequence required"
	@echo "  6. Sweeps orphaned UserConfigs whose name starts with the sim's title"
	@echo "     (cloud-init scripts uploaded by air-deploy)"
	@echo ""
	@echo "What it does NOT do:"
	@echo "  - Does not reset local inventory: ansible_host / ansible_port in"
	@echo "    the infra-node host_vars (utility.yml, external-conn.yml and"
	@echo "    external-dhcp.yml in L3 OOB; oob-server-01.yml and dhcp-oob.yml"
	@echo "    in legacy L2) remain as stale"
	@echo "    pointers until the next 'make air-deploy' overwrites them"
	@echo "  - Does not remove status_page_url from group_vars/all/main.yml"
	@echo ""
	@echo "Examples:"
	@echo "  make air-destroy ARCH=2-4-3-200 SITE=sample"
	@echo "  make air-destroy ARCH=2-4-3-200 SIM=ERA-sample-2-4-3-200"
	@echo "  make air-destroy ARCH=2-4-3-200 SIM=9bead738-d107-4784-9b9c-f72c3e89a4f0"
	@echo ""
	@echo "Related:"
	@echo "  make air-list ARCH=<type>       Show all simulations and their IDs"
	@echo "  python3 scripts/air-destroy.py --arch <type> --site <name> --cleanup-only"
	@echo "                                  Delete only this site's UserConfigs"
	@echo "                                  (ERA-<site>-<arch> or ERA-<site>-<arch>-…);"
	@echo "                                  never a simulation, never another site's;"
	@echo "                                  lists matches, then asks unless --force"
	@echo "                                  (names at Air's 64-char limit are kept)"
	@echo "      Sweep orphaned UserConfigs without touching any simulation."
	@echo "      Use after a destroy that crashed mid-flight. (Not wired into Make.)"
	@echo ""
	@echo "If multiple simulations exist with the same name, specify by UUID."
	@echo ""

air-list:  ## List Air simulations with SSH info - requires ARCH
	$(call check_arch,$@)
	@python3 scripts/air-list.py --arch $(ARCH) --site $(SITE)

air-budget:  ## Check Air resource budget and project topology - requires ARCH
	$(call check_arch,$@)
	@python3 scripts/air-budget-check.py --arch $(ARCH) --site $(SITE)

air-ssh-check:  ## Check and fix SSH key access to Air jump hosts - requires ARCH
	$(call check_arch,$@)
	@python3 scripts/air-ssh-check.py --arch $(ARCH) --site $(SITE) $(if $(FIX),--fix,)

deploy:  ## One-command deployment: import Excel + generate + create Air sim + ZTP deploy + server config - requires EXCEL
	@if [ -z "$(EXCEL)" ]; then \
		echo "❌ ERROR: EXCEL not specified"; \
		echo ""; \
		echo "Usage: make deploy EXCEL=/path/to/your-config.xlsx"; \
		echo "       make deploy EXCEL=/path/to/your-config.xlsx SITE=my-lab"; \
		echo ""; \
		echo "This runs the full pipeline:"; \
		echo "  1. Validate Excel"; \
		echo "  2. Import Excel (sets ARCH/SITE from spreadsheet)"; \
		echo "  3. Generate inventory + configs + topology"; \
		echo "  4. Create Air simulation"; \
		echo "  5. Deploy via ZTP"; \
		echo ""; \
		exit 1; \
	fi
	@# Pre-flight: check Air credentials exist before starting the pipeline
	@_HAS_CREDS=0; \
	if [ -n "$$AIR_API_KEY" ]; then \
		_HAS_CREDS=1; \
	elif [ -f ".era-secrets/air-secrets.yml" ]; then \
		_HAS_CREDS=1; \
	fi; \
	if [ "$$_HAS_CREDS" = "0" ]; then \
		echo ""; \
		echo "❌ ERROR: Air API credentials not configured"; \
		echo ""; \
		echo "Run the onboarding wizard (one-time per machine):"; \
		echo ""; \
		echo "  make air-setup"; \
		echo ""; \
		echo "Or, for a one-off override:"; \
		echo ""; \
		echo "  export AIR_API_KEY=<your-ngc-key>"; \
		echo ""; \
		echo "Then re-run:  make deploy EXCEL=$(EXCEL)"; \
		echo ""; \
		exit 1; \
	fi
	@echo ""
	@echo "╔════════════════════════════════════════════════════════════════════╗"
	@echo "║           ERA One-Command Deployment                              ║"
	@echo "╚════════════════════════════════════════════════════════════════════╝"
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Step 1/8: Validating Excel..."
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@python3 scripts/validate_excel.py "$(EXCEL)" || \
		{ echo ""; echo "❌ Excel validation failed. Fix the issues above and try again."; exit 1; }
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Step 2/8: Importing Excel..."
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@if [ -n "$(IMPORT_SITE)" ]; then \
		python3 scripts/import-excel.py "$(EXCEL)" --site "$(IMPORT_SITE)" --yes || \
			{ echo "❌ Import failed."; exit 1; }; \
	else \
		python3 scripts/import-excel.py "$(EXCEL)" --yes || \
			{ echo "❌ Import failed."; exit 1; }; \
	fi
	@echo ""
	@set -e; eval "$$(python3 scripts/_excel_context.py '$(EXCEL)')"; \
	[ -z "$(IMPORT_SITE)" ] || _SITE="$(IMPORT_SITE)"; \
	if [ -n "$(_ARCH_ON_CLI)" ] && [ "$(ARCH)" != "$$_ARCH" ]; then \
		echo "⚠️  ARCH=$(ARCH) on the command line is ignored: the arch comes from the workbook ($$_ARCH)."; \
	fi; \
	_LDAP=$$(python3 scripts/_check_ldap_enabled.py "$$_ARCH" "$$_SITE"); \
	echo "╔════════════════════════════════════════════════════════════════════╗"; \
	if [ -n "$(_SERVER_CONFIG_OFF)" ]; then \
	echo "║           ERA Full Deployment Pipeline (server config off)         ║"; \
	else \
	echo "║           ERA Full Deployment Pipeline (with server config)        ║"; \
	fi; \
	echo "║           arch=$$_ARCH  site=$$_SITE"; \
	echo "╚════════════════════════════════════════════════════════════════════╝"; \
	echo ""; \
	echo "This will:"; \
	echo "  ✓ Step 1: Validate Excel input"; \
	if [ -n "$(IMPORT_SITE)" ]; then \
		echo "  ✓ Step 2: Import Excel (arch from workbook, site=$(IMPORT_SITE) from command line)"; \
	else \
		echo "  ✓ Step 2: Import Excel (auto-detect arch/site)"; \
	fi; \
	echo "  ✓ Step 3: Generate inventory + configs + topology"; \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  ✓ Step 4: Create Air sim + inject switch+server configs (NOZTP=1, no DHCP/HTTP fetch)"; \
	else \
		echo "  ✓ Step 4: Create Air simulation + configure SSH + inject server config"; \
	fi; \
	echo "  ✓ Step 5: Configure OOB Server (gateway/routing)"; \
	if [ "$$_LDAP" = "1" ]; then \
		echo "  ✓ Step 6: Configure LDAP Server"; \
	else \
		echo "  ○ Step 6: LDAP Server (skipped - set ldap_enabled=Yes in Excel or add LDAP=1)"; \
	fi; \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  ⏭  Step 7: Generate switch configs (on target)  — SKIPPED (NOZTP=1)"; \
		echo "  ⏭  Step 8: Setup ZTP Server (DHCP + nginx)      — SKIPPED (NOZTP=1)"; \
	else \
		echo "  ✓ Step 7: Generate switch configs (on target)"; \
		echo "  ✓ Step 8: Setup ZTP Server (DHCP + nginx)"; \
	fi; \
	echo ""; \
	if [ -n "$(_SERVER_CONFIG_OFF)" ]; then \
		echo "  Server config off (SERVER_CONFIG=0): run 'make deploy-servers-via-jump' afterwards."; \
	else \
		echo "  Server config (hostname, netplan, lldp) injected via Node Instructions."; \
		echo "  deploy-servers-via-jump is NOT needed."; \
	fi; \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  Switch configs injected via Node Instructions — no DHCP/ZTP server."; \
	fi; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if [ "$(AUTO_CONFIRM)" != "1" ]; then \
		echo "Press Enter to continue, or Ctrl+C to cancel..."; \
		bash -c 'read -r'; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  Step 3/8: Generating inventory + configs + topology..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	$(MAKE) generate ARCH=$$_ARCH SITE=$$_SITE && \
	echo "" && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  Step 4/8: Creating Air sim + injecting switch+server configs (NOZTP=1)..."; \
	else \
		echo "  Step 4/8: Creating Air simulation + injecting server config..."; \
	fi && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	python3 scripts/air-deploy.py --arch $$_ARCH --site $$_SITE $(if $(_SERVER_CONFIG_OFF),--no-server-config,--server-config) $(if $(NOZTP),--no-ztp,) && \
	echo "" && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	echo "  Step 4b/8: Injecting SSH key into Air jump hosts..." && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	$(MAKE) air-ssh-check ARCH=$$_ARCH SITE=$$_SITE FIX=1 && \
	echo "" && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  Steps 5-8: OOB+LDAP only (ZTP server skipped)..."; \
	else \
		echo "  Steps 5-8: ZTP deployment..."; \
	fi && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	$(MAKE) switch-ztp-deploy ARCH=$$_ARCH SITE=$$_SITE AUTO_CONFIRM=1 NOZTP=$(NOZTP) && \
	echo "" && \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║  Air simulation booted; switch configs submitted (NOZTP=1)        ║"; \
		echo "║                                                                    ║"; \
		echo "║  Not verified yet: the configs apply on first boot.               ║"; \
		echo "║    make validate-config — compare running and generated configs    ║"; \
		echo "║    make validate-all    — validate everything                      ║"; \
		echo "║      (both with ARCH=$$_ARCH SITE=$$_SITE)"; \
		echo "║    make air-list        — show SSH connection info                 ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
	else \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		if [ -n "$(_SERVER_CONFIG_OFF)" ]; then \
		echo "║  ✅ Deployment complete (server config off: SERVER_CONFIG=0)      ║"; \
		echo "║    make deploy-servers-via-jump — configure servers               ║"; \
		else \
		echo "║  ✅ Deployment complete (with server config)!                     ║"; \
		fi; \
		echo "║                                                                    ║"; \
		echo "║  Next steps:                                                       ║"; \
		echo "║    make validate-all    — validate everything                      ║"; \
		echo "║    make air-list        — show SSH connection info                 ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
	fi && \
	if [ "$(NOZTP)" = "1" ]; then \
		echo ""; \
		echo "⚠️  NOZTP=1 deferred-apply notice"; \
		echo "   Switch configs apply via era-apply.service AFTER multi-user.target"; \
		echo "   on each switch — typically 2–3 minutes after the sim reaches LOADED."; \
		echo "   Wait for that window before SSH'ing in or running validate-all."; \
		echo "   If you log in early and change the password manually, the deferred"; \
		echo "   apply's chpasswd will overwrite it — out-of-sync state, hard to debug."; \
		echo ""; \
		echo "   Quick check from a switch console:"; \
		echo "     systemctl status era-apply.service   # 'active (exited)' = applied"; \
		echo ""; \
	fi && \
	_STATUS_URL=$$(grep 'status_page_url:' output/$$_ARCH/$$_SITE/inventory/group_vars/all/main.yml 2>/dev/null | sed 's/.*: *//') && \
	if [ -n "$$_STATUS_URL" ]; then \
		echo ""; \
		echo "  ZTP Status Page: $$_STATUS_URL"; \
	fi

air-full-deploy:  ## Full pipeline: generate + air-deploy + switch-ztp-deploy - requires ARCH
	$(call check_arch,$@)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Full Air Deployment Pipeline  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	$(MAKE) generate ARCH=$(ARCH) SITE=$(SITE) && \
	$(MAKE) air-deploy ARCH=$(ARCH) SITE=$(SITE) && \
	$(MAKE) switch-ztp-deploy ARCH=$(ARCH) SITE=$(SITE)

deploy-switches-only:  ## EXCEL-driven switches-only no-ZTP pipeline: import + generate (switches-only) + air-deploy --no-ztp - requires EXCEL
	@if [ -z "$(EXCEL)" ]; then \
		echo "❌ ERROR: EXCEL not specified"; \
		echo ""; \
		echo "Usage: make deploy-switches-only EXCEL=/path/to/your-config.xlsx"; \
		echo "       make deploy-switches-only EXCEL=/path/to/your-config.xlsx IMPORT_SITE=my-lab"; \
		echo ""; \
		echo "Switches-only / no-ZTP one-command pipeline (mirrors 'make deploy'):"; \
		echo "  1. Validate + import Excel (auto-detects arch/site, sets context)"; \
		echo "  2. Generate inventory + configs + SWITCHES-ONLY topology"; \
		echo "  3. Create Air sim (NOZTP, server VMs omitted; server-facing ports"; \
		echo "     kept as unconnected stubs so the full switch config still applies)"; \
		echo ""; \
		echo "Then validate (Servers auto-detected as N/A):"; \
		echo "  make validate-all SKIP_UPLOAD=1"; \
		echo "  make validate-switch-health    # targeted fabric-health layer"; \
		echo ""; \
		exit 1; \
	fi
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Switches-only / no-ZTP pipeline   EXCEL=$(EXCEL)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@python3 scripts/validate_excel.py "$(EXCEL)" || \
		{ echo ""; echo "❌ Excel validation failed. Fix the issues above and try again."; exit 1; }
	@if [ -n "$(IMPORT_SITE)" ]; then \
		python3 scripts/import-excel.py "$(EXCEL)" --site "$(IMPORT_SITE)" --yes || { echo "❌ Import failed."; exit 1; }; \
	else \
		python3 scripts/import-excel.py "$(EXCEL)" --yes || { echo "❌ Import failed."; exit 1; }; \
	fi
	@set -e; eval "$$(python3 scripts/_excel_context.py '$(EXCEL)')"; \
	_DEPLOY_SITE="$(IMPORT_SITE)"; \
	[ -n "$$_DEPLOY_SITE" ] || _DEPLOY_SITE="$$_SITE"; \
	echo ""; \
	echo "  arch=$$_ARCH  site=$$_DEPLOY_SITE  — deploying switches-only (no server VMs, no ZTP)"; \
	$(MAKE) air-deploy-switches-only ARCH=$$_ARCH SITE=$$_DEPLOY_SITE

deploy-exclude-servers:  ## Deploy switches only (no server config) - requires EXCEL
	@if [ -z "$(EXCEL)" ]; then \
		echo "❌ ERROR: EXCEL not specified"; \
		echo ""; \
		echo "Usage: make deploy-exclude-servers EXCEL=/path/to/your-config.xlsx"; \
		echo ""; \
		echo "Same as 'make deploy' but skips server config (hostname, netplan, lldp)."; \
		echo "Use 'make deploy-servers-via-jump' afterwards to configure servers."; \
		echo ""; \
		exit 1; \
	fi
	@# Pre-flight: check Air credentials exist before starting the pipeline
	@_HAS_CREDS=0; \
	if [ -n "$$AIR_API_KEY" ]; then \
		_HAS_CREDS=1; \
	elif [ -f ".era-secrets/air-secrets.yml" ]; then \
		_HAS_CREDS=1; \
	fi; \
	if [ "$$_HAS_CREDS" = "0" ]; then \
		echo ""; \
		echo "❌ ERROR: Air API credentials not configured"; \
		echo ""; \
		echo "Run the onboarding wizard (one-time per machine):"; \
		echo ""; \
		echo "  make air-setup"; \
		echo ""; \
		echo "Or, for a one-off override:"; \
		echo ""; \
		echo "  export AIR_API_KEY=<your-ngc-key>"; \
		echo ""; \
		echo "Then re-run:  make deploy-exclude-servers EXCEL=$(EXCEL)"; \
		echo ""; \
		exit 1; \
	fi
	@echo ""
	@echo "╔════════════════════════════════════════════════════════════════════╗"
	@echo "║           ERA Deployment (switches only)                           ║"
	@echo "╚════════════════════════════════════════════════════════════════════╝"
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Step 1/8: Validating Excel..."
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@python3 scripts/validate_excel.py "$(EXCEL)" || \
		{ echo ""; echo "❌ Excel validation failed. Fix the issues above and try again."; exit 1; }
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Step 2/8: Importing Excel..."
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@if [ -n "$(IMPORT_SITE)" ]; then \
		python3 scripts/import-excel.py "$(EXCEL)" --site "$(IMPORT_SITE)" --yes || \
			{ echo "❌ Import failed."; exit 1; }; \
	else \
		python3 scripts/import-excel.py "$(EXCEL)" --yes || \
			{ echo "❌ Import failed."; exit 1; }; \
	fi
	@echo ""
	@set -e; eval "$$(python3 scripts/_excel_context.py '$(EXCEL)')"; \
	[ -z "$(IMPORT_SITE)" ] || _SITE="$(IMPORT_SITE)"; \
	if [ -n "$(_ARCH_ON_CLI)" ] && [ "$(ARCH)" != "$$_ARCH" ]; then \
		echo "⚠️  ARCH=$(ARCH) on the command line is ignored: the arch comes from the workbook ($$_ARCH)."; \
	fi; \
	_LDAP=$$(python3 scripts/_check_ldap_enabled.py "$$_ARCH" "$$_SITE"); \
	echo "╔════════════════════════════════════════════════════════════════════╗"; \
	echo "║           ERA Deployment Pipeline (switches only)                  ║"; \
	echo "║           arch=$$_ARCH  site=$$_SITE"; \
	echo "╚════════════════════════════════════════════════════════════════════╝"; \
	echo ""; \
	echo "This will:"; \
	echo "  ✓ Step 1: Validate Excel input"; \
	if [ -n "$(IMPORT_SITE)" ]; then \
		echo "  ✓ Step 2: Import Excel (arch from workbook, site=$(IMPORT_SITE) from command line)"; \
	else \
		echo "  ✓ Step 2: Import Excel (auto-detect arch/site)"; \
	fi; \
	echo "  ✓ Step 3: Generate inventory + configs + topology"; \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  ✓ Step 4: Create Air sim + inject switch configs (NOZTP=1)"; \
	else \
		echo "  ✓ Step 4: Create Air simulation + configure SSH"; \
	fi; \
	echo "  ✓ Step 5: Configure OOB Server (gateway/routing)"; \
	if [ "$$_LDAP" = "1" ]; then \
		echo "  ✓ Step 6: Configure LDAP Server"; \
	else \
		echo "  ○ Step 6: LDAP Server (skipped - set ldap_enabled=Yes in Excel or add LDAP=1)"; \
	fi; \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "  ⏭  Step 7: Generate switch configs (on target)  — SKIPPED (NOZTP=1)"; \
		echo "  ⏭  Step 8: Setup ZTP Server (DHCP + nginx)      — SKIPPED (NOZTP=1)"; \
	else \
		echo "  ✓ Step 7: Generate switch configs (on target)"; \
		echo "  ✓ Step 8: Setup ZTP Server (DHCP + nginx)"; \
	fi; \
	echo ""; \
	echo "  Server config skipped — run 'make deploy-servers-via-jump' afterwards"; \
	echo "  to configure server hostnames, netplan, and lldp."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if [ "$(AUTO_CONFIRM)" != "1" ]; then \
		echo "Press Enter to continue, or Ctrl+C to cancel..."; \
		bash -c 'read -r'; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  Step 3/8: Generating inventory + configs + topology..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	$(MAKE) generate ARCH=$$_ARCH SITE=$$_SITE && \
	echo "" && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	echo "  Step 4/8: Creating Air simulation..." && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	$(MAKE) air-deploy ARCH=$$_ARCH SITE=$$_SITE SERVER_CONFIG=0 && \
	echo "" && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	echo "  Step 4b/8: Injecting SSH key into Air jump hosts..." && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	$(MAKE) air-ssh-check ARCH=$$_ARCH SITE=$$_SITE FIX=1 && \
	echo "" && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	echo "  Steps 5-8: ZTP deployment..." && \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" && \
	$(MAKE) switch-ztp-deploy ARCH=$$_ARCH SITE=$$_SITE AUTO_CONFIRM=1 && \
	echo "" && \
	if [ "$(NOZTP)" = "1" ]; then \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║  Air simulation booted; switch configs submitted (NOZTP=1)        ║"; \
		echo "║                                                                    ║"; \
		echo "║  Not verified yet: the configs apply on first boot.               ║"; \
		echo "║    make validate-config — compare running and generated configs    ║"; \
		echo "║    make validate-all    — validate everything                      ║"; \
		echo "║      (both with ARCH=$$_ARCH SITE=$$_SITE)"; \
		echo "║    make air-list        — show SSH connection info                 ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
	else \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║  ✅ Deployment complete (switches only)!                          ║"; \
		echo "║                                                                    ║"; \
		echo "║  Next steps:                                                       ║"; \
		echo "║    make deploy-servers-via-jump — configure servers               ║"; \
		echo "║    make validate-all    — validate everything                      ║"; \
		echo "║    make air-list        — show SSH connection info                 ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
	fi && \
	_STATUS_URL=$$(grep 'status_page_url:' output/$$_ARCH/$$_SITE/inventory/group_vars/all/main.yml 2>/dev/null | sed 's/.*: *//') && \
	if [ -n "$$_STATUS_URL" ]; then \
		echo ""; \
		echo "  ZTP Status Page: $$_STATUS_URL"; \
	fi

# Internal: check if Air connection is configured, prompt if not.
# Mode-aware: reads `_oob_uplink_mode` from the generated topology JSON
# and verifies the right jump-host host_vars file is configured. In L2
# the jump host is oob-server-01; in L3 it's utility. Without consulting
# the mode we'd risk accepting a stale L2 file in a site that's been
# reconfigured to L3 (or vice versa) and silently use the wrong target.
define check_air_connection
	@_AIR=$$(python3 scripts/_show_deploy_in_air.py "$(INPUT_XLSX)") || { \
		echo "  ✗ Cannot read 'Deploy in Air' from $(INPUT_XLSX) — run make validate-excel."; \
		exit 1; \
	}; \
	if [ "$$_AIR" = "no" ]; then \
		echo "  Deploy in Air = No — not an Air site, skipping air-connect."; \
		exit 0; \
	fi; \
	_MODE=$$(python3 scripts/_show_oob_mode.py "output/$(ARCH)/$(SITE)/topology/$(ARCH)-topology.json"); \
	case "$$_MODE" in l3) _CHECK="$(INVENTORY_DIR)/host_vars/utility.yml" ;; \
	                    *) _CHECK="$(INVENTORY_DIR)/host_vars/oob-server-01.yml" ;; esac; \
	if [ ! -f "$$_CHECK" ] || grep -q 'CHANGE_ME' "$$_CHECK" 2>/dev/null; then \
		echo ""; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  Air SSH not configured (mode=$$_MODE) — running air-connect..."; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		python3 scripts/air-connect.py --arch $(ARCH) --site $(SITE); \
	fi
endef

# Internal: a physical (Deploy in Air = No) site has no air-connect to fill in
# its server host_vars, so stop before Step 1 while any host switch-ztp-deploy
# connects to (oob_server, jump, dhcp) still has ansible_host CHANGE_ME —
# otherwise Step 5 dies on "Could not resolve hostname change_me" (ADR-0174).
define check_physical_hosts
	@_AIR=$$(python3 scripts/_show_deploy_in_air.py "$(INPUT_XLSX)") || { \
		echo "  ✗ Cannot read 'Deploy in Air' from $(INPUT_XLSX) — run make validate-excel."; \
		exit 1; \
	}; \
	if [ "$$_AIR" = "no" ]; then \
		_PH=$$(python3 scripts/_show_placeholder_hosts.py "$(INVENTORY_DIR)") || exit 1; \
		if [ -n "$$_PH" ]; then \
			echo ""; \
			echo "  ✗ Physical site (Deploy in Air = No): set ansible_host to your own server in:"; \
			for f in $$_PH; do echo "      $$f"; done; \
			echo "    (run make import first if the inventory is missing; see docs/ZTP_MODES.md)"; \
			exit 1; \
		fi; \
	fi
endef

oob-setup:  ## Setup OOB server - requires ARCH, optional SITE
	$(call check_arch,$@)
	$(check_air_connection)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Setting up OOB Server  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@$(ANSIBLE_PLAYBOOK) playbooks/setup-oob-server.yml -i $(INVENTORY_DIR)/hosts --ask-become-pass
	@echo "✅ OOB server configured!"

ztp-update:  ## Update ZTP configurations - requires ARCH, optional SITE
	$(call check_arch,$@)
	$(call check_secrets)
	@echo "Generating CLI configurations for arch=$(ARCH) site=$(SITE)..."
	@mkdir -p $(CONFIG_OUTPUT_DIR)
	$(ANSIBLE_PLAYBOOK) playbooks/generate-cli-configs.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)"
	@echo "Updating ZTP server..."
	$(ANSIBLE_PLAYBOOK) playbooks/setup-ztp-server.yml -i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)"
	@echo "✅ ZTP configurations updated!"

REPORT_DIR = output/$(ARCH)/$(SITE)/reports

validate-ztp-direct:  ## Validate ZTP by SSHing directly to each switch (on-prem / non-Air) - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo "Validating ZTP configuration (direct SSH) for arch=$(ARCH) site=$(SITE)..."
	@ANSIBLE_STDOUT_CALLBACK=minimal PYTHONUNBUFFERED=1 $(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts \
		playbooks/validate-ztp-direct.yml \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/ztp-validation.txt"}' 2>&1 | \
		grep --line-buffered -v '^\[WARNING\]' | grep --line-buffered -v 'Callback dispatch' | grep --line-buffered -v '^$$'; \
		_STATUS=$${PIPESTATUS[0]}; \
		echo ""; \
		if [ -f $(REPORT_DIR)/ztp-validation.txt ]; then \
			sed '/RAW COMMAND OUTPUT/,$$d' $(REPORT_DIR)/ztp-validation.txt; \
			echo ""; \
			echo "📄 Full report with raw command output: $(REPORT_DIR)/ztp-validation.txt"; \
		fi; \
		exit $$_STATUS

validate-switch-health:  ## Tier-1 switch operational-health checks (apply/BGP/EVPN-ES/VNI/intf) via jump - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo ""
	@echo "========================================"
	@echo "Switch Health (Tier 1)  arch=$(ARCH)  site=$(SITE)"
	@echo "========================================"
	@ANSIBLE_STDOUT_CALLBACK=minimal PYTHONUNBUFFERED=1 $(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts \
		playbooks/validate-switch-health.yml \
		-e "arch=$(ARCH) site=$(SITE)" \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/switch-health.txt"}'

validate-mh-failover:  ## DISRUPTIVE: controlled EVPN-MH link failover + recovery on one segment (DF re-election, ping, restore) via jump - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo ""
	@echo "========================================"
	@echo "EVPN-MH failover + recovery  arch=$(ARCH)  site=$(SITE)"
	@echo "========================================"
	@ANSIBLE_STDOUT_CALLBACK=minimal PYTHONUNBUFFERED=1 $(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts \
		playbooks/validate-evpn-mh-failover.yml \
		-e "arch=$(ARCH) site=$(SITE)" \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/evpn-mh-failover.txt"}'

validate-oob-bgp:  ## Gating OOB↔CSL BGP check (L3 OOB only; N/A otherwise) via jump - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@_MODE=$$(python3 scripts/_show_oob_mode.py output/$(ARCH)/$(SITE)/topology/$(ARCH)-topology.json 2>/dev/null); \
	if [ "$$_MODE" != "l3" ]; then \
		echo "  ⏭️  OOB↔CSL BGP check N/A (OOB uplink mode = $${_MODE:-l2}, not l3)"; \
		exit 0; \
	fi; \
	echo ""; \
	echo "========================================"; \
	echo "OOB↔CSL BGP (gating)  arch=$(ARCH)  site=$(SITE)"; \
	echo "========================================"; \
	ANSIBLE_STDOUT_CALLBACK=minimal PYTHONUNBUFFERED=1 $(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts \
		playbooks/validate-oob-bgp.yml \
		-e "arch=$(ARCH) site=$(SITE)" \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/oob-bgp-validation.txt"}'

fix-ext-storage:  ## Auto-remediate ext-storage nodes missing/inactive FRR via the jump (idempotent) - requires ARCH, optional SITE
	$(call check_arch,$@)
	python3 scripts/fix-ext-storage-frr.py --arch $(ARCH) --site $(SITE)

validate-ztp:  ## Validate ZTP via the [jump] host (works from laptop or inside Air) - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo ""
	@echo "========================================"
	@echo "ZTP Validation  arch=$(ARCH)  site=$(SITE)"
	@echo "========================================"
	@ANSIBLE_STDOUT_CALLBACK=minimal PYTHONUNBUFFERED=1 $(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts \
		playbooks/validate-ztp.yml \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/ztp-validation.txt"}' 2>&1 | \
		grep --line-buffered -v '^\[WARNING\]' | grep --line-buffered -v 'Callback dispatch' | grep --line-buffered -v '^$$'; \
		_STATUS=$${PIPESTATUS[0]}; \
		echo ""; \
		if [ -f $(REPORT_DIR)/ztp-validation.txt ]; then \
			sed '/RAW COMMAND OUTPUT/,$$d' $(REPORT_DIR)/ztp-validation.txt; \
			echo ""; \
			echo "📄 Full report with raw command output: $(REPORT_DIR)/ztp-validation.txt"; \
		fi; \
		_STATUS_PAGE=$$(grep -q 'status_page_enabled.*[Yy]es\|status_page_enabled.*[Tt]rue' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null && echo 1); \
		if [ -z "$(SKIP_UPLOAD)" ] && [ "$$_STATUS_PAGE" = "1" ] && [ -f "$(REPORT_DIR)/ztp-validation.txt" ]; then \
			echo ""; \
			echo "Uploading ZTP validation report to status page..."; \
			$(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts playbooks/upload-reports.yml \
				-e '{"reports_dir": "$(CURDIR)/$(REPORT_DIR)"}' 2>/dev/null && \
				echo "  ✅ Report uploaded to status page" || \
				echo "  ⚠️  Report upload failed (non-critical)"; \
		fi; \
		if ! $(MAKE) --no-print-directory validate-oob-bgp ARCH=$(ARCH) SITE=$(SITE); then _STATUS=1; fi; \
		exit $$_STATUS

validate-config:  ## Compare running config vs generated config (runs on the [jump] host) - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Config Validation  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@set -o pipefail; \
	$(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts playbooks/validate-config.yml \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)" \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/config-validation.txt"}'; \
	_AP=$$?; \
	echo ""; \
	if [ -f $(REPORT_DIR)/config-validation.txt ]; then \
		cat $(REPORT_DIR)/config-validation.txt; \
	else \
		echo "  (no validation report generated)"; \
	fi; \
	_STATUS_PAGE=$$(grep -q 'status_page_enabled.*[Yy]es\|status_page_enabled.*[Tt]rue' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null && echo 1); \
	if [ -z "$(SKIP_UPLOAD)" ] && [ "$$_STATUS_PAGE" = "1" ] && [ -f "$(REPORT_DIR)/config-validation.txt" ]; then \
		echo ""; \
		echo "Uploading config validation report to status page..."; \
		$(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts playbooks/upload-reports.yml \
			-e '{"reports_dir": "$(CURDIR)/$(REPORT_DIR)"}' 2>/dev/null && \
			echo "  ✅ Report uploaded to status page" || \
			echo "  ⚠️  Report upload failed (non-critical)"; \
	fi; \
	exit $$_AP

validate-servers:  ## Validate server config — bonds, VLANs, connectivity (runs on the [jump] host) - requires ARCH
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Validating server architecture  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@set -o pipefail; \
	$(ANSIBLE_PLAYBOOK) playbooks/validate-servers.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e '{"report_file": "$(CURDIR)/$(REPORT_DIR)/server-validation.txt"}'; \
	_AP=$$?; \
	echo ""; \
	if [ -f $(REPORT_DIR)/server-validation.txt ]; then \
		cat $(REPORT_DIR)/server-validation.txt; \
	else \
		echo "  (no validation report generated)"; \
	fi; \
	_STATUS_PAGE=$$(grep -q 'status_page_enabled.*[Yy]es\|status_page_enabled.*[Tt]rue' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null && echo 1); \
	if [ -z "$(SKIP_UPLOAD)" ] && [ "$$_STATUS_PAGE" = "1" ] && [ -f "$(REPORT_DIR)/server-validation.txt" ]; then \
		echo ""; \
		echo "Uploading server validation report to status page..."; \
		$(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts playbooks/upload-reports.yml \
			-e '{"reports_dir": "$(CURDIR)/$(REPORT_DIR)"}' 2>/dev/null && \
			echo "  ✅ Report uploaded to status page" || \
			echo "  ⚠️  Report upload failed (non-critical)"; \
	fi; \
	exit $$_AP

validate-lldp-hosts:  ## Server NIC <-> switch port LLDP vs Wire Map, fresh lldpctl from every server via the [jump] host (run after recabling) - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  LLDP switch-to-host vs Wire Map  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@rm -f "$(REPORT_DIR)/lldp-wiremap-hosts.txt"; \
	$(ANSIBLE_PLAYBOOK) playbooks/validate-lldp.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e '{"lldp_links": "hosts", "report_dir": "$(CURDIR)/$(REPORT_DIR)"}'; \
	_AP=$$?; \
	echo ""; \
	if [ -f "$(REPORT_DIR)/lldp-wiremap-hosts.txt" ]; then \
		cat "$(REPORT_DIR)/lldp-wiremap-hosts.txt"; \
	else \
		echo "  (no LLDP report generated)"; \
	fi; \
	exit $$_AP

# validate-lldp-switches: physical Wire Map or NVIDIA Air expectations for switch
# eth0. Unset (the default) follows the workbook's `Deploy in Air`, the same
# signal check_air_connection uses to tell an Air site from a physical one.
# ON_AIR (any case, via _USER_VARS) overrides it: 1/yes/true/y/on or
# 0/no/false/n/off, values in any case. Anything else stops the target (rc 2).
_ON_AIR_UC = $(call _UC,$(strip $(ON_AIR)))
_LLDP_ON_AIR = $(if $(strip $(ON_AIR)),$(if $(filter 1 YES TRUE Y ON,$(_ON_AIR_UC)),yes,$(if $(filter 0 NO FALSE N OFF,$(_ON_AIR_UC)),no,invalid)),$(shell python3 scripts/_show_deploy_in_air.py "$(INPUT_XLSX)" 2>/dev/null || echo unreadable))

validate-lldp-switches:  ## Switch <-> switch LLDP vs Wire Map, fresh nv LLDP from every switch via the [jump] host (no servers needed; Air vs physical from Deploy in Air, ON_AIR=0/1 overrides) - requires ARCH, optional SITE
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  LLDP switch-to-switch vs Wire Map  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@_AIR='$(_LLDP_ON_AIR)'; \
	_WHY='$(if $(strip $(ON_AIR)),ON_AIR=$(subst ',,$(ON_AIR)),Deploy in Air in $(INPUT_XLSX))'; \
	_TOPO="$(CURDIR)/output/$(ARCH)/$(SITE)/topology/$(ARCH)-topology.json"; \
	case "$$_AIR" in \
	yes) \
		if [ ! -f "$$_TOPO" ]; then \
			echo "  ❌ NVIDIA Air site ($$_WHY) but no generated topology at $$_TOPO — run make generate"; \
			exit 2; \
		fi; \
		echo "  Expectations: NVIDIA Air ($$_WHY) — switch eth0 where the generated topology re-homes it"; \
		_AIR_TOPO="$$_TOPO" ;; \
	no) \
		echo "  Expectations: physical Wire Map ($$_WHY)"; \
		_AIR_TOPO="" ;; \
	invalid) \
		echo "  ❌ ON_AIR='$(subst ',,$(ON_AIR))': use 1/yes/true/on or 0/no/false/off (any case), or leave it unset to follow Deploy in Air"; \
		exit 2 ;; \
	*) \
		echo "  ❌ Cannot read 'Deploy in Air' from $(INPUT_XLSX) — run make validate-excel, or set ON_AIR=1 / ON_AIR=0"; \
		exit 2 ;; \
	esac; \
	rm -f "$(REPORT_DIR)/lldp-wiremap-switches.txt"; \
	$(ANSIBLE_PLAYBOOK) playbooks/validate-lldp.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e '{"lldp_links": "switches", "report_dir": "$(CURDIR)/$(REPORT_DIR)"}' \
		-e "{\"lldp_air_topology\": \"$$_AIR_TOPO\"}"; \
	_AP=$$?; \
	echo ""; \
	if [ -f "$(REPORT_DIR)/lldp-wiremap-switches.txt" ]; then \
		cat "$(REPORT_DIR)/lldp-wiremap-switches.txt"; \
	else \
		echo "  (no LLDP report generated)"; \
	fi; \
	exit $$_AP

validate-ping-matrix:  ## Run full server-to-server ping matrix (all VLANs) - requires ARCH
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Server Ping Matrix  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@rm -f "$(REPORT_DIR)/ping-matrix-report.txt"; \
	$(ANSIBLE_PLAYBOOK) playbooks/validate-ping-matrix.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e '{"local_report": "$(CURDIR)/$(REPORT_DIR)/ping-matrix-report.txt"}'; \
	_AP=$$?; \
	echo ""; \
	if [ -f "$(REPORT_DIR)/ping-matrix-report.txt" ]; then \
		cat "$(REPORT_DIR)/ping-matrix-report.txt"; \
	else \
		echo "  (no ping matrix report generated)"; \
	fi; \
	_STATUS_PAGE=$$(grep -q 'status_page_enabled.*[Yy]es\|status_page_enabled.*[Tt]rue' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null && echo 1); \
	if [ -z "$(SKIP_UPLOAD)" ] && [ "$$_STATUS_PAGE" = "1" ] && [ -f "$(REPORT_DIR)/ping-matrix-report.txt" ]; then \
		echo ""; \
		echo "Uploading ping matrix report to ZTP server..."; \
		$(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts playbooks/upload-reports.yml \
			-e '{"reports_dir": "$(CURDIR)/$(REPORT_DIR)"}' 2>/dev/null && \
			echo "  ✅ Report uploaded to ZTP status page" || \
			echo "  ⚠️  Report upload failed (non-critical)"; \
	fi; \
	exit $$_AP

validate-all:  ## Run all 7 validations: topology + config (canary) + ZTP + switch-health + servers + LLDP hosts + LLDP switches (Servers/LLDP hosts N/A for switches-only) - requires ARCH
	$(call check_arch,$@)
	@mkdir -p $(REPORT_DIR)
	@if ls $(REPORT_DIR)/*.txt 1>/dev/null 2>&1; then \
		_TS=$$(date +%Y%m%d-%H%M%S); \
		mkdir -p $(REPORT_DIR)/report-archive; \
		for f in $(REPORT_DIR)/*.txt; do \
			mv "$$f" "$(REPORT_DIR)/report-archive/$$(basename $$f .txt)-$$_TS.txt"; \
		done; \
		echo "  Archived previous reports to $(REPORT_DIR)/report-archive/ ($$_TS)"; \
		echo ""; \
	fi
	@echo ""
	@echo "╔════════════════════════════════════════════════════════════════════╗"
	@echo "║           ERA Full Validation  arch=$(ARCH)  site=$(SITE)"
	@echo "╚════════════════════════════════════════════════════════════════════╝"
	@echo ""
	@set -o pipefail; \
	_TOPO=PASS; _CFG=PASS; _ZTP=PASS; _SWH=PASS; _SRV=PASS; _LLH=PASS; _LLS=PASS; \
	_SWONLY=$$([ -f output/$(ARCH)/$(SITE)/.switches-only ] && echo 1 || echo 0); \
	[ "$$_SWONLY" = "1" ] && echo "  (switches-only sim — server data-plane validation will be N/A; switch-health is the fabric gate)" && echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  1/7: Validating topology against wiremap..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	{ echo "Report generated: $$(date '+%Y-%m-%d %H:%M:%S')"; echo ""; \
	$(MAKE) validate-topology ARCH=$(ARCH) SITE=$(SITE) SKIP_UPLOAD=1 2>&1; } | tee $(REPORT_DIR)/topology-validation.txt && \
		echo "  ✅ Topology validation passed" || \
		{ echo "  ❌ Topology validation failed"; _TOPO=FAIL; }; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  2/7: Comparing running config vs generated config (root canary)..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	_CFG_OK=0; \
	for _i in 1 2 3; do \
		if [ "$$_i" -gt 1 ]; then \
			echo ""; \
			echo "  (attempt $$_i/3 — sleeping 15s to absorb NVUE apply lag)"; \
			sleep 15; \
		fi; \
		if $(MAKE) validate-config ARCH=$(ARCH) SITE=$(SITE) SKIP_UPLOAD=1; then \
			_CFG_OK=1; break; \
		fi; \
	done; \
	if [ "$$_CFG_OK" = "1" ]; then \
		echo "  ✅ Config comparison passed"; \
	else \
		echo "  ❌ Config comparison failed after 3 attempts"; _CFG=FAIL; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  3/7: Validating ZTP on switches..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if [ "$$_CFG" = "FAIL" ]; then \
		echo "  ⏭️  Skipped — config validation failed (downstream tests would be noise)"; _ZTP=SKIP; \
	elif $(MAKE) validate-ztp ARCH=$(ARCH) SITE=$(SITE) SKIP_UPLOAD=1; then \
		echo "  ✅ ZTP validation passed"; \
	else \
		echo "  ❌ ZTP validation failed"; _ZTP=FAIL; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  4/7: Validating switch operational health (apply/BGP/EVPN)..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if [ "$$_CFG" = "FAIL" ]; then \
		echo "  ⏭️  Skipped — config validation failed (downstream tests would be noise)"; _SWH=SKIP; \
	elif $(MAKE) validate-switch-health ARCH=$(ARCH) SITE=$(SITE); then \
		echo "  ✅ Switch health passed"; \
	else \
		echo "  ❌ Switch health failed"; _SWH=FAIL; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  5/7: Validating server architecture..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if [ "$$_SWONLY" = "1" ]; then \
		echo "  ⏭️  N/A — switches-only sim (no server VMs deployed)"; _SRV=NA; \
	elif [ "$$_CFG" = "FAIL" ]; then \
		echo "  ⏭️  Skipped — config validation failed (downstream tests would be noise)"; _SRV=SKIP; \
	elif $(MAKE) validate-servers ARCH=$(ARCH) SITE=$(SITE) SKIP_UPLOAD=1; then \
		echo "  ✅ Server validation passed"; \
	else \
		echo "  ❌ Server validation failed"; _SRV=FAIL; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  6/7: Validating LLDP switch-to-host cabling vs Wire Map..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if [ "$$_SWONLY" = "1" ]; then \
		echo "  ⏭️  N/A — switches-only sim (no server VMs deployed)"; _LLH=NA; \
	elif $(MAKE) validate-lldp-hosts ARCH=$(ARCH) SITE=$(SITE); then \
		echo "  ✅ LLDP switch-to-host passed"; \
	else \
		echo "  ❌ LLDP switch-to-host failed (report: $(REPORT_DIR)/lldp-wiremap-hosts.txt)"; _LLH=FAIL; \
	fi; \
	echo ""; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "  7/7: Validating LLDP switch-to-switch cabling vs Wire Map..."; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	if $(MAKE) validate-lldp-switches ARCH=$(ARCH) SITE=$(SITE); then \
		echo "  ✅ LLDP switch-to-switch passed"; \
	else \
		echo "  ❌ LLDP switch-to-switch failed (report: $(REPORT_DIR)/lldp-wiremap-switches.txt)"; _LLS=FAIL; \
	fi; \
	echo ""; \
	_STATUS_PAGE=$$(grep -q 'status_page_enabled.*[Yy]es\|status_page_enabled.*[Tt]rue' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null && echo 1); \
	if [ -z "$(SKIP_UPLOAD)" ] && [ "$$_STATUS_PAGE" = "1" ] && [ -d "$(REPORT_DIR)" ]; then \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  Uploading reports to ZTP server..."; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		$(ANSIBLE_PLAYBOOK) -i $(INVENTORY_DIR)/hosts playbooks/upload-reports.yml \
			-e '{"reports_dir": "$(CURDIR)/$(REPORT_DIR)"}' 2>/dev/null && \
			echo "  ✅ Reports uploaded to ZTP status page" || \
			echo "  ⚠️  Report upload failed (non-critical)"; \
		echo ""; \
	fi; \
	_mark() { case "$$1" in PASS) echo "✅ passed";; FAIL) echo "❌ failed";; SKIP) echo "⏭️  skipped (config canary failed)";; NA) echo "➖ n/a (switches-only)";; esac; }; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo "                      Validation Summary"; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	printf "  1/7  Topology            %s\n" "$$(_mark $$_TOPO)"; \
	printf "  2/7  Config Comparison   %s\n" "$$(_mark $$_CFG)"; \
	printf "  3/7  ZTP                 %s\n" "$$(_mark $$_ZTP)"; \
	printf "  4/7  Switch Health       %s\n" "$$(_mark $$_SWH)"; \
	printf "  5/7  Servers             %s\n" "$$(_mark $$_SRV)"; \
	printf "  6/7  LLDP hosts          %s\n" "$$(_mark $$_LLH)"; \
	printf "  7/7  LLDP switches       %s\n" "$$(_mark $$_LLS)"; \
	echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
	echo ""; \
	if [ "$$_TOPO" = "FAIL" ] || [ "$$_ZTP" = "FAIL" ] || [ "$$_CFG" = "FAIL" ] || [ "$$_SWH" = "FAIL" ] || [ "$$_SRV" = "FAIL" ] || [ "$$_LLH" = "FAIL" ] || [ "$$_LLS" = "FAIL" ]; then \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║  ⚠️  Some validations failed — review the output above            ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
		_OVERALL=1; \
	else \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║  ✅ All validations passed!                                        ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
		_OVERALL=0; \
	fi; \
	_STATUS_URL=$$(grep 'status_page_url:' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null | sed 's/.*: *//'); \
	if [ -n "$$_STATUS_URL" ]; then \
		echo ""; \
		echo "  ZTP Status Page: $$_STATUS_URL"; \
		echo "  Reports:         $$_STATUS_URL/reports/"; \
	fi; \
	exit $$_OVERALL

restart-ldap:  ## Restart LDAP via OOB server - requires ARCH, optional SITE
	$(call check_arch,$@)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Restarting LDAP  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@$(ANSIBLE_PLAYBOOK) playbooks/restart-ldap-switches.yml -i $(INVENTORY_DIR)/hosts
	@echo "✅ LDAP service restart process complete!"

restart-ldap-direct:  ## Restart LDAP via direct SSH - requires ARCH, optional SITE
	$(call check_arch,$@)
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Restarting LDAP (direct)  arch=$(ARCH)  site=$(SITE)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@$(ANSIBLE_PLAYBOOK) playbooks/restart-ldap-switches-direct.yml -i $(INVENTORY_DIR)/hosts --ask-become-pass
	@echo "✅ LDAP service restart process complete!"

# ============================================================================
# ============================================================================
# Complete ZTP Deployment Workflow
# ============================================================================

switch-ztp-deploy:  ## Complete ZTP deployment - requires ARCH, optional SITE LDAP=1
	$(call check_arch,$@)
	$(call check_secrets)
	@# Validate before anything reaches a server (security review #6): this is the
	@# documented `make import && make switch-ztp-deploy` path, which otherwise
	@# never runs the validator. DEPLOY_SKIP_VALIDATE=1 escapes it.
	@if [ "$(DEPLOY_SKIP_VALIDATE)" != "1" ]; then \
		python3 scripts/validate_excel.py input/$(ARCH)/$(SITE)/$(ARCH).xlsx || \
			{ echo "❌ Excel validation failed — aborting deploy. Fix the issues above (or DEPLOY_SKIP_VALIDATE=1 to override)."; exit 1; }; \
	fi
	$(check_air_connection)
	$(check_physical_hosts)
	@echo ""
	@echo "╔════════════════════════════════════════════════════════════════════╗"
	@echo "║           ERA Switch ZTP Deployment                                ║"
	@echo "║           arch=$(ARCH)  site=$(SITE)"
	@echo "╚════════════════════════════════════════════════════════════════════╝"
	@echo ""
	@echo "This workflow will:"
	@echo "  ✓ Step 1: Generate Inventory from Excel"
	@echo "  ✓ Step 2: Generate Switch Configurations + Topology"
	@echo "  ✓ Step 3: Configure OOB Server (gateway/routing)"
	@if [ "$(_LDAP_ACTIVE)" = "1" ]; then \
		echo "  ✓ Step 4: Configure LDAP Server (LDAP=1)"; \
	else \
		echo "  ✓ Step 4: Configure LDAP Server if the workbook enables it (ldap_enabled=Yes, or LDAP=1)"; \
	fi
	@if [ "$(NOZTP)" = "1" ]; then \
		echo "  ⏭  Step 5: Setup ZTP Server (DHCP + ztp.sh)  — SKIPPED (NOZTP=1)"; \
		echo "  ✓ Step 6: Install Operator Status Page (nginx + /reports/)"; \
		echo "      Switch configs were already injected directly into Air via Node Instructions."; \
	else \
		echo "  ✓ Step 5: Setup ZTP Server (DHCP + ztp.sh)"; \
		echo "  ✓ Step 6: Install Operator Status Page (nginx + /reports/)"; \
	fi
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@if [ "$(AUTO_CONFIRM)" != "1" ]; then \
		echo "Press Enter to continue, or Ctrl+C to cancel..."; \
		bash -c 'read -r'; \
	fi
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  STEP 1/6: Generate Inventory from Excel"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	python3 scripts/excel_parser.py --arch $(ARCH) --site $(SITE) --skip-validate
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  STEP 2/6: Generate Switch Configurations + Topology"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@mkdir -p $(CONFIG_OUTPUT_DIR)
	$(ANSIBLE_PLAYBOOK) playbooks/generate-cli-configs.yml \
		-i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)"
	python3 scripts/topology_generator.py generate --arch $(ARCH) --site $(SITE)
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  STEP 3/6: Configure OOB Server"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@$(ANSIBLE_PLAYBOOK) playbooks/setup-oob-server.yml -i $(INVENTORY_DIR)/hosts
	@echo ""
	@[ -f '$(INVENTORY_DIR)/group_vars/all/main.yml' ] || { echo "❌ $(INVENTORY_DIR)/group_vars/all/main.yml is missing after Step 1; cannot tell whether LDAP is enabled."; exit 1; }
	@if $(_ldap_on_now); then \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  STEP 4/6: Configure LDAP Server"; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		$(ANSIBLE_PLAYBOOK) playbooks/era-servers.yml -i $(INVENTORY_DIR)/hosts --tags ldap || exit 1; \
		echo ""; \
	fi
	@# ERA-254: the ztp-server role stages, checks and activates the provisioning
	@# set before the status page copies the same configs into /var/www/ztp/configs
	@# (one host in L2 OOB), so a failed Step 5 stops make before Step 6 publishes.
	@if [ "$(NOZTP)" = "1" ]; then \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  STEP 5/6: Setup ZTP Server  ⏭  SKIPPED (NOZTP=1)"; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  Switch configs were injected directly into Air via Node Instructions."; \
		echo "  No DHCP/HTTP ZTP server needed."; \
	else \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		echo "  STEP 5/6: Setup ZTP Server"; \
		echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"; \
		$(ANSIBLE_PLAYBOOK) playbooks/setup-ztp-server.yml -i $(INVENTORY_DIR)/hosts \
			-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)"; \
	fi
	@echo ""
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  STEP 6/6: Install Operator Status Page"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "  Status page is independent of ZTP — runs even in NOZTP=1 so the"
	@echo "  operator dashboard + /reports/ landing zone exist for validate-*."
	@$(ANSIBLE_PLAYBOOK) playbooks/setup-status-page.yml -i $(INVENTORY_DIR)/hosts \
		-e "config_output_dir=../$(CONFIG_OUTPUT_DIR)" \
		$(if $(filter 1,$(NOZTP)),,-e status_page_configs_served_by_ztp=true)
	@echo ""
	@if [ "$(NOZTP)" = "1" ]; then \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║  OOB, LDAP and status page set up (NOZTP=1)                        ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
		echo ""; \
		echo "  Switch configs were submitted to Air as Node Instructions and apply"; \
		echo "  on first boot. Not verified yet: run make validate-config ARCH=$(ARCH) SITE=$(SITE)"; \
		echo "  (or make validate-all ARCH=$(ARCH) SITE=$(SITE))."; \
	else \
		echo "╔════════════════════════════════════════════════════════════════════╗"; \
		echo "║           ✅ ZTP DEPLOYMENT COMPLETE!                              ║"; \
		echo "╚════════════════════════════════════════════════════════════════════╝"; \
	fi
	@echo ""
	@echo "  arch=$(ARCH)  site=$(SITE)"
	@echo ""
	@echo "Next steps:"
	@echo "  1. Power on switches — they will auto-configure via ZTP"
	@echo "  2. Verify ZTP server (from the OOB subnet): curl http://<ztp-server-ip>/scripts/ztp.sh"
	@echo "  3. Validate switches after boot:"
	@echo ""
	@echo "     make validate-config ARCH=$(ARCH) SITE=$(SITE)"
	@echo ""
	@echo "     or directly (requires SSH access to each switch):"
	@echo ""
	@echo "     make validate-ztp-direct ARCH=$(ARCH) SITE=$(SITE)"
	@echo ""
	@echo "  4. Run full validation suite:"
	@echo ""
	@echo "     make validate-all ARCH=$(ARCH) SITE=$(SITE)"
	@echo ""
	@echo "Other useful commands:"
	@echo "  • Update configs:   make ztp-update ARCH=$(ARCH) SITE=$(SITE)"
	@echo "  • Push configs:     make push-switch-configs ARCH=$(ARCH) SITE=$(SITE)"
	@echo "  • Compare configs:  make validate-config ARCH=$(ARCH) SITE=$(SITE)"
	@if $(_ldap_on_now); then \
		echo "  • Restart LDAP:     make restart-ldap ARCH=$(ARCH) SITE=$(SITE)"; \
	fi
	@_STATUS_URL=$$(grep 'status_page_url:' $(INVENTORY_DIR)/group_vars/all/main.yml 2>/dev/null | sed 's/.*: *//'); \
	if [ -n "$$_STATUS_URL" ]; then \
		echo ""; \
		echo "  ZTP Status Page: $$_STATUS_URL"; \
	fi
	@echo ""

# ============================================================================
# Utilities
# ============================================================================

lint:  ## Lint YAML and Python files
	@echo "Linting YAML files..."
	@if command -v yamllint >/dev/null 2>&1; then \
		yamllint -c .yamllint playbooks/ roles/; \
	else \
		echo "❌ yamllint not installed — cannot lint. Run: pip install yamllint (or: make setup)"; \
		exit 1; \
	fi
	@echo "Linting Python files..."
	@if command -v flake8 >/dev/null 2>&1; then \
		flake8 scripts/ tests/ --max-line-length=120; \
	else \
		echo "❌ flake8 not installed — cannot lint. Run: pip install flake8 (or: make setup)"; \
		exit 1; \
	fi

clean:  ## Clean caches and temp files
	@echo "Cleaning generated files..."
	rm -rf .pytest_cache htmlcov .coverage coverage.xml
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -name "*.pyc" -delete 2>/dev/null || true
	@echo "✅ Cleaned!"

clean-output:  ## Remove generated output (inventory, configs, topology, reports) - requires ARCH
	$(call check_arch,$@)
	@if [ -d "output/$(ARCH)/$(SITE)" ]; then \
		echo "This will delete: output/$(ARCH)/$(SITE)/"; \
		echo "  inventory/  configs/  topology/  reports/"; \
		if bash -c 'read -r -p "  Continue? [y/N]: " _confirm; [ "$$_confirm" = "y" ] || [ "$$_confirm" = "Y" ]'; then \
			rm -rf "output/$(ARCH)/$(SITE)"; \
			echo "✅ Removed output/$(ARCH)/$(SITE)/"; \
		else \
			echo "  Cancelled."; \
		fi; \
	else \
		echo "Nothing to clean: output/$(ARCH)/$(SITE)/ does not exist"; \
	fi

clean-all:  ## Clean everything including test venv
	$(MAKE) clean
	rm -rf .venv-test/
	@echo "✅ All cleaned!"

validate:  ## Validate Ansible syntax - requires ARCH, optional SITE
	$(call check_arch,$@)
	@echo "Validating Ansible syntax for arch=$(ARCH) site=$(SITE)..."
	@for playbook in playbooks/*.yml; do \
		echo "  Checking $$playbook..."; \
		$(ANSIBLE_PLAYBOOK) $$playbook --syntax-check -i $(INVENTORY_DIR)/hosts; \
	done
	@echo "✅ Syntax validation complete"

inventory:  ## Show inventory summary - requires ARCH, optional SITE
	$(call check_arch,$@)
	@echo "📋 Inventory Summary for arch=$(ARCH) site=$(SITE)"
	@echo ""
	@# Drain ansible-inventory into a temp file, then truncate for display:
	@# piping straight into `head -50` closes the pipe early and Ansible dies
	@# with a "[Errno 32] Broken pipe" traceback. stderr and the exit status
	@# of ansible-inventory are passed through untouched.
	@tmp=$$(mktemp) || exit 1; trap 'rm -f "$$tmp"' EXIT; \
		ansible-inventory -i $(INVENTORY_DIR)/hosts --list --yaml > "$$tmp"; rc=$$?; \
		head -50 "$$tmp"; \
		total=$$(wc -l < "$$tmp"); \
		if [ "$$total" -gt 50 ]; then echo "  … ($$((total - 50)) more lines; run ansible-inventory -i $(INVENTORY_DIR)/hosts --list --yaml for the full output)"; fi; \
		exit $$rc

status:  ## Show project status
	@echo "📊 ERA Network Automation - Project Status"
	@echo ""
	@echo "Repository:"
	@du -sh . | awk '{print "  Size: " $$1}'
	@find . -name "*.yml" -o -name "*.yaml" | wc -l | awk '{print "  YAML files: " $$1}'
	@find . -name "*.md" | wc -l | awk '{print "  Documentation: " $$1}'
	@echo ""
	@echo "Input templates:"
	@for arch in input/*/; do \
		arch=$${arch%/}; arch=$${arch#input/}; \
		sites=$$(ls -1 input/$$arch/ 2>/dev/null | tr '\n' ' '); \
		echo "  $$arch: $$sites"; \
	done
	@echo ""
	@echo "Output sites:"
	@for arch in output/*/; do \
		arch=$${arch%/}; arch=$${arch#output/}; \
		sites=$$(ls -1 output/$$arch/ 2>/dev/null | tr '\n' ' '); \
		echo "  $$arch: $$sites"; \
	done
	@echo ""

docs:  ## Show documentation links
	@echo "📚 ERA Network Documentation"
	@echo ""
	@echo "Main Documentation:"
	@echo "  - README.md                          Project overview"
	@echo "  - docs/EXCEL_CONFIGURATION_GUIDE.md  Filling in the intake workbook"
	@echo "  - SECURITY.md                        Secrets, known risks, pre-deploy checklist"
	@echo ""
	@echo "Playbooks:"
	@echo "  - playbooks/README.md                Playbook documentation"
	@echo ""
	@echo "Zero Touch Provisioning:"
	@echo "  - docs/ZTP_INTERFACE_CONFIGURATION.md  Multi-interface ZTP setup"
	@echo "  - docs/AIR_DEPLOYMENT_GUIDE.md         NVIDIA Air deployment guide"

.DEFAULT_GOAL := help

# Internal-only targets. The leading dash means a checkout without this file
# (e.g. a public release) silently skips it.
# Internal-only targets live at the monorepo root (one level up from this public
# subtree). Present in the internal checkout, absent in the public distribution
# where net-configurator/ is the repo root — the leading dash makes that a no-op.
-include ../Makefile.internal
