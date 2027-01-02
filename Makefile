SHELL := /bin/bash

WORKDIR := $(CURDIR)
VENVDIR ?= $(WORKDIR)/.venv
REQUIREMENTS_TXT := requirements.txt services/dns/requirements.txt
# Plan paths are relative to the private root (PRIVATE_TF_DIR) because private-tf uses Terraform -chdir.
PRIVATE_TF_PLAN ?= private.tfplan
# The configuration's inventory, through the grumpylab_config inventory plugin.
PRIVATE_INVENTORY := orchestration/ansible/inventory.yml
ANSIBLE_PLAYBOOK_DIR := orchestration/ansible/playbooks
# Always this checkout's config (and so its roles): the toolbox exports
# ANSIBLE_CONFIG for the main checkout, which from a git worktree would run the
# main checkout's roles against the worktree's playbooks.
override ANSIBLE_CONFIG := $(WORKDIR)/orchestration/ansible/ansible.cfg
export ANSIBLE_CONFIG
# The bootstrap toolbox image installs every Python dependency, so the toolbox
# uses its own python3 and never the workspace .venv: that venv belongs to the
# host and is built against the host's Python. Detected from the image's
# GRUMPYLAB_TOOLBOX=1, or from the container runtime's marker file.
GRUMPYLAB_TOOLBOX ?= $(if $(wildcard /run/.containerenv /.dockerenv),1)
export GRUMPYLAB_TOOLBOX
ifeq ($(GRUMPYLAB_TOOLBOX),1)
PYTHON := python3
PIP := python3 -m pip
else
PYTHON ?= $(VENV)/python
PIP ?= $(VENV)/pip
endif
DNS_CONFIG = $(CONFIG_DIR)/services/dns/config.yaml
# Cloud templates and the agent sandbox: everything else comes from
# metadata/virtual-machines/images/cloud-images.yaml and metadata/config/private/
# (proxmox-templates.yaml, proxmox-access.yaml, agent-sandbox.yaml).
TEMPLATE_TARGET ?=
TEMPLATE_IMAGE ?=
TEMPLATE_ARGS ?=
TEMPLATE_FLAGS = $(if $(TEMPLATE_TARGET),--target $(TEMPLATE_TARGET)) $(foreach image,$(TEMPLATE_IMAGE),--image $(image)) $(TEMPLATE_ARGS)
SANDBOX_ARGS ?=
# Not exported, and said before the first $(shell): make would expand the value
# to export it, and so run any $(shell ...) in a command meant for a guest.
unexport SANDBOX_ARGS
# The same for the texts of work-claim, work-block, work-release, work-priority and work-file.
unexport TICKET NEED NEED_FILE FOR BY BRANCH NOTE NOTE_FILE OPERATOR REPO TITLE BODY_FILE PRIORITY WHO
# The configuration tree (docs/specifications/data-specification.md#configuration-tree), asked
# once and exported. Unset, it is this checkout. A wrong value stops make, and so
# does an example for any goal not in OFFLINE_TARGETS: a new target counts as one
# that reaches a live system until it is listed here.
OFFLINE_TARGETS := help show-tree tf-fmt tf-fmt-check tf-validate-private tf-validate-sandbox tf-check \
	test ansible-syntax ansible-lint yaml-lint secret-scan identity-check check check-without-tests check-fast test-changed bootstrap-order config-validate \
	config-check dns-install venv show-venv clean-venv certificates-collection \
	bootstrap-preflight bootstrap-machine-up bootstrap-env-init bootstrap-compose-up \
	bootstrap-quickstart bootstrap-recreate
# Goals that need no installation's configuration: in a core alone they use its
# test data, so `make help` works on a fresh clone. Every other goal stops there.
NO_CONFIG_TARGETS := help venv show-venv clean-venv tf-fmt tf-fmt-check tf-validate-private tf-validate-sandbox \
	tf-check test ansible-syntax ansible-lint yaml-lint secret-scan identity-check publication-check example-names-check check \
	check-without-tests check-fast test-changed bootstrap-preflight bootstrap-machine-up bootstrap-env-init bootstrap-compose-up \
	bootstrap-quickstart bootstrap-recreate
# make check, the validation gate, has its own lookup: the checkout's own
# configuration, or the core's test data. It ignores GRUMPYLAB_CONFIG_DIR, so a
# real configuration can't reach the log of a public core's CI. Its parts, run
# alone, still follow the variable, so a configuration can validate its own roots.
# With another goal next to it, the variable would decide after all: refused.
ifneq ($(and $(filter check,$(MAKECMDGOALS)),$(filter-out check,$(MAKECMDGOALS)),$(filter-out undefined,$(origin GRUMPYLAB_CONFIG_DIR))),)
$(error make check runs alone while GRUMPYLAB_CONFIG_DIR is set: it ignores the variable, another goal would not)
endif
GOALS := $(or $(MAKECMDGOALS),help)
# What may run outside the toolbox (docs/specifications/technical-specification.md#operator-toolbox-prerequisites): what makes the
# toolbox, the tickets, the offline checks, and commands that ask GitHub or a registry, not the lab. The last line starts
# the toolbox itself where it needs it. A new target counts as one that runs only in the toolbox until it is listed here.
HOST_TARGETS := $(filter-out dns-install,$(OFFLINE_TARGETS)) certificates-collection example-names example-names-check \
	publication-check publication-list tb \
	work-next work-claim work-block work-release work-priority work-file \
	pinned-images linux-releases github-check github-fetch github-update pins-pr host-key-repin automation-host-key \
	coordinator-github-check \
	coordinator-github-token command-token-check recovery-bundles recovery-bundles-check \
	agent-access-sudo-grant agent-access-sudo-revoke agent-access-sudo-report sandbox-host-rebuild
TOOLBOX_GOALS := $(if $(filter 1,$(GRUMPYLAB_TOOLBOX)),,$(filter-out $(HOST_TARGETS),$(GOALS)))
ifneq ($(TOOLBOX_GOALS),)
$(error $(TOOLBOX_GOALS): runs only in the toolbox. Use: scripts/toolbox make $(MAKECMDGOALS), with the same settings behind it)
endif
CONFIG_LOOKUP := $(if $(filter-out check,$(GOALS)),$(if $(filter-out $(NO_CONFIG_TARGETS),$(GOALS)),$(if \
	$(filter-out $(OFFLINE_TARGETS),$(GOALS)),live-config-dir,config-dir),offline-config-dir),check-config-dir)
CONFIG_DIR := $(shell $(if $(filter undefined,$(origin GRUMPYLAB_CONFIG_DIR)),,GRUMPYLAB_CONFIG_DIR='$(value GRUMPYLAB_CONFIG_DIR)') \
	python3 "$(dir $(abspath $(firstword $(MAKEFILE_LIST))))scripts/checkout_paths.py" $(CONFIG_LOOKUP))
ifeq ($(CONFIG_DIR),)
$(error The configuration lookup failed (see above); nothing falls back to another tree)
endif
override GRUMPYLAB_CONFIG_DIR := $(CONFIG_DIR)
export GRUMPYLAB_CONFIG_DIR
# The core's commit (docs/specifications/technical-specification.md#the-core-commit). A goal that changes a live system needs the core
# that this configuration was tested with, core.ref, or CORE_COMMIT with the full commit that is checked out. What is
# listed here changes none; a new target counts as one that does until it is listed (tests/test_core_commit.py).
override CORE_FREE_TARGETS := $(OFFLINE_TARGETS) $(filter-out agent-access-sudo-grant agent-access-sudo-revoke,$(HOST_TARGETS)) \
	agent-host-status ansible-keys-prepare ansible-keys-check ansible-keys-clean ansible-ping-private \
	ansible-validate-opnsense ansible-validate-proxmox automation-host-key-read \
	certificates-check certificates-store certificates-token-check dns-migrate dns-serials dns-validate env-set \
	podman-logs preflight pve-backup-check pve-host-key pve-notes-check pve-read secrets-check template-list tf-init-private validate \
	sandbox-baseline sandbox-converge sandbox-copy sandbox-create sandbox-destroy sandbox-down sandbox-exec sandbox-extend \
	sandbox-firewall sandbox-gc sandbox-host-check sandbox-host-converge sandbox-host-init sandbox-host-key \
	sandbox-host-patch-test sandbox-identity-bring-up sandbox-list sandbox-reset sandbox-ssh-config sandbox-up
# These only preview: always, or with ANSIBLE_CHECK=1. They are warned and go on.
override CORE_PLAN_TARGETS := ansible-check dns-plan ldap-ids-plan sandbox-host-plan template-pending template-plan tf-plan-private
override CORE_CHECKED_TARGETS := agent-access-converge agent-host-converge ansible-key-converge base-converge certificates-bootstrap certificates-get \
	certificates-put certificates-put-files dhcp-server-converge dns-key-rotate dns-server-converge foundation-converge identity-bring-up identity-bring-up-finish identity-bring-up-load identity-bring-up-look \
	identity-server-converge ldap-client-converge mail-hub-converge mail-relay-converge operators-converge package-cache-converge package-cache-remove \
	playbook-runner-converge pod-move-back pod-move-in pod-remove-old pod-run-job podman-converge podman-firewall-converge proxmox-access-bootstrap proxmox-backup-jobs proxmox-converge \
	proxmox-ldap-realm site-converge storage-shares vm-converge watcher-converge
CORE_COMMIT ?=
export CORE_COMMIT
# Templates for the sandbox are free, unless TEMPLATE_ARGS names a target of its own (--target, --all-targets, or short for them).
override CORE_SANDBOX := $(and $(filter sandbox,$(TEMPLATE_TARGET)),$(if $(filter-out sandbox,$(TEMPLATE_TARGET))$(findstring --t,$(TEMPLATE_ARGS))$(findstring --a,$(TEMPLATE_ARGS)),,yes))
override CORE_GOALS := $(filter-out $(CORE_FREE_TARGETS) $(if $(CORE_SANDBOX),template-%),$(GOALS))
ifneq ($(CORE_GOALS),)
override CORE_KIND := $(if $(filter-out $(CORE_PLAN_TARGETS) $(if $(ANSIBLE_CHECK),$(CORE_CHECKED_TARGETS)),$(CORE_GOALS)),change,preview)
ifneq ($(shell python3 "$(dir $(abspath $(firstword $(MAKEFILE_LIST))))scripts/checkout_paths.py" core-commit $(CORE_KIND) \
	"$(CONFIG_DIR)" '$(value CORE_COMMIT)'),ok)
$(error $(CORE_GOALS): not started (see above))
endif
endif
# yes in a checkout with an installation's configuration of its own, no in a core
# alone (checkout_paths.own_configuration): only there may a check skip.
OWN_CONFIGURATION := $(shell python3 "$(dir $(abspath $(firstword $(MAKEFILE_LIST))))scripts/checkout_paths.py" own-configuration)
# This installation's own defaults, if it has any: a make file in the configuration
# tree, read before the core's defaults (?=) below, so its values win over them and
# the command line wins over both.
-include $(CONFIG_DIR)/metadata/config/private/make-defaults.mk
# LIMIT keeps a run to one host, or a group where a target takes one. It is refused where nothing would read it, and so is each name
# that it had before: a run without its limit reaches more hosts than meant.
LIMIT ?=
OLD_LIMITS := $(addsuffix _LIMIT,LDAP LDAP_CLIENT DNS DHCP MAIL_RELAY NFS ANSIBLE PROXMOX PROXMOX_ACCESS VM BASE AGENT_HOST AGENT_ACCESS OPNSENSE) FIREWALL_HOST
$(foreach old,$(OLD_LIMITS),$(if $(filter-out undefined,$(origin $(old))),$(error $(old) is called LIMIT now: make $(GOALS) LIMIT=$($(old)))))
LIMIT_TARGETS := agent-access-bootstrap agent-host-converge agent-host-status ansible-check ansible-key-converge ansible-validate-opnsense ansible-validate-proxmox \
	base-converge dhcp-server-converge dns-server-converge identity-server-converge ldap-client-converge mail-relay-converge podman-converge \
	podman-deploy podman-firewall-converge podman-logs proxmox-access-bootstrap proxmox-backup-jobs proxmox-converge proxmox-ldap-realm \
	storage-shares validate vm-converge
$(if $(LIMIT),$(if $(filter-out $(LIMIT_TARGETS),$(GOALS)),$(error $(filter-out $(LIMIT_TARGETS),$(GOALS)) takes no LIMIT)))
comma := ,
# localhost too: some playbooks begin with a play there, and stop without it.
limit_args = $(if $(LIMIT),--limit "localhost$(comma)$(LIMIT)")
one_host_given = @[[ "$(LIMIT)" =~ ^[a-z0-9][a-z0-9-]*$$ ]] || { echo "Usage: make $@$(if $(SERVICE), SERVICE=$(SERVICE)) LIMIT=<one host> [ANSIBLE_CHECK=1]" >&2; exit 1; }
HOST_KEY_ARGS ?=
REPIN_HOST ?=
REPIN_ARGS ?=
# The Terraform roots are in the configuration tree; their modules stay in the
# core, which each root finds through TF_VAR_core_dir, relative to the root
# (docs/specifications/infrastructure-as-code-specification.md#layout).
PRIVATE_TF_DIR := $(CONFIG_DIR)/iac/terraform/environments/private
SANDBOX_TF_DIR := $(CONFIG_DIR)/iac/terraform/environments/agent-sandbox
# terraform in the root $(1), with TF_VAR_core_dir; a failed lookup stops the recipe.
tf_in_root = core_dir="$$(python3 scripts/checkout_paths.py core-dir-from '$(1)')" && \
	TF_VAR_core_dir="$$core_dir" terraform -chdir='$(1)'
SANDBOX_CONNECT_USER ?=
ANSIBLE_CHECK ?=
ANSIBLE_CHECK_ARGS = $(if $(ANSIBLE_CHECK),--check --diff)
AGENT_RW_PUBLIC_KEY_ENV = AGENT_RW_SSH_PUBLIC_KEY="$${AGENT_RW_SSH_PUBLIC_KEY:-$$(cat "$(AGENT_RW_PUBLIC_KEY_FILE)")}"
# One certificate of the list by name (the collection's cert_get_put_only).
CERTIFICATES_ONLY ?=
CERTIFICATES_ONLY_ARGS = $(if $(CERTIFICATES_ONLY),-e '{"cert_get_put_only": ["$(CERTIFICATES_ONLY)"]}')
# 1: certificates-get requests it even when it isn't due, which always makes a new key (the collection's cert_get_put_force).
CERTIFICATES_NEW_KEY ?=
# From the toolbox: the CA's environment, and the one certificate by name. Not
# cert_get_put_only, which as an extra variable would win over the due selection.
CERTIFICATES_ACME ?= staging
# The store is in the configuration's key folder (docs/specifications/toolbox-structure-specification.md#first-case-the-certificate-store).
# Without a configuration there is no key folder. So it is asked for once, by the first recipe that uses it, and make stops there.
key_folder = $(or $(shell GRUMPYLAB_CONFIG_DIR='$(CONFIG_DIR)' python3 "$(dir $(abspath $(firstword $(MAKEFILE_LIST))))scripts/checkout_paths.py" $(1) "$(WORKDIR)"),$(error \
	$(GOALS): this needs a key, and there is no key folder (see above)))
CERTIFICATES_KEY_DIR = $(eval CERTIFICATES_KEY_DIR := $$(call key_folder,secrets-dir))$(CERTIFICATES_KEY_DIR)
CERTIFICATES_STORE ?= $(CERTIFICATES_KEY_DIR)/certificates
CERTIFICATES_BOOTSTRAP_ARGS = -e @$(ANSIBLE_PLAYBOOK_DIR)/vars/certificates-bootstrap.yml -e certificates_acme=$(CERTIFICATES_ACME) \
	-e '{"certificates_store": "$(CERTIFICATES_STORE)", "certificates_key_dir": "$(CERTIFICATES_KEY_DIR)"}' \
	$(if $(CERTIFICATES_ONLY),-e '{"certificates_only": ["$(CERTIFICATES_ONLY)"]}')
# The configuration's own collection list, else the core's (which follows main).
CERTIFICATES_REQUIREMENTS = $(firstword $(wildcard $(CONFIG_DIR)/metadata/config/private/certificates-collection.yaml) \
	orchestration/ansible/requirements.yml)
# main's commit on GitHub, for a run in the toolbox, which cannot ask GitHub.
AGENT_HOST_MAIN ?=
# For a configuration beside the core: the commit on main of the configuration's repository.
AGENT_HOST_CONFIG_MAIN ?=
AGENT_HOST_MAIN_ARGS = $(if $(AGENT_HOST_MAIN),-e "agent_host_main=$(AGENT_HOST_MAIN)") \
	$(if $(AGENT_HOST_CONFIG_MAIN),-e "agent_host_config_main=$(AGENT_HOST_CONFIG_MAIN)")
# Every Make target that logs in to a host with Ansible's key runs through this and accepts
# only the keys pinned in AGENT_KNOWN_HOSTS.
# It shares SSH connections with no other run (vars/own-connections.yml). The options hang on
# an equals sign, because `ansible` would take their -o for its own.
# ssh says the same for a missing file as for a host that isn't in it, so say which it is.
PINNED_KEYS_THERE = { [[ -s "$(abspath $(AGENT_KNOWN_HOSTS))" ]] || { echo "No pinned SSH host keys: $(abspath $(AGENT_KNOWN_HOSTS)) is missing or empty. Is this the right configuration?" >&2; exit 1; }; }
PINNED_PLAYBOOK = $(PINNED_KEYS_THERE) && ANSIBLE_HOST_KEY_CHECKING=True ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PRIVATE_KEY_ARG) \
	-e @$(ANSIBLE_PLAYBOOK_DIR)/vars/own-connections.yml \
	--ssh-common-args="-o StrictHostKeyChecking=yes -o UserKnownHostsFile=$(abspath $(AGENT_KNOWN_HOSTS)) -o GlobalKnownHostsFile=/dev/null"
# The same for a single module, without a playbook.
PINNED_ANSIBLE = $(subst ansible-playbook -i,ansible -i,$(PINNED_PLAYBOOK))
PODMAN_SERVICE ?= whoami
# Agent keys live in the configuration's gitignored secrets/runtime; a git worktree of it always
# uses its main checkout's (the rule is in scripts/checkout_paths.py).
KEY_CHECKOUT := $(shell python3 "$(dir $(abspath $(firstword $(MAKEFILE_LIST))))scripts/checkout_paths.py" main-checkout "$(WORKDIR)")
# The agent keys: the configuration's key folder when it holds them, else an agent host's
# fetched set (scripts/checkout_paths.py agent-keys-dir). A set that can't be used stops
# the recipe that needs a key, and no other.
AGENT_KEY_DIR = $(eval AGENT_KEY_DIR := $$(call key_folder,agent-keys-dir))$(AGENT_KEY_DIR)
AGENT_RO_SSH_PRIVATE_KEY_FILE ?= $(AGENT_KEY_DIR)/agent-ro.key
AGENT_RW_SSH_PRIVATE_KEY_FILE ?= $(AGENT_KEY_DIR)/agent-rw.key
# The checkout names the public key agent-rw.key.pub, the fetched set agent-rw.pub.
AGENT_RW_PUBLIC_KEY_FILE ?= $(firstword $(wildcard $(AGENT_RW_SSH_PRIVATE_KEY_FILE).pub $(basename $(AGENT_RW_SSH_PRIVATE_KEY_FILE)).pub) \
	$(AGENT_RW_SSH_PRIVATE_KEY_FILE).pub)
# From the configuration tree: the first jump host and its address (agent-access.yaml),
# and every standalone node's address (hosts/hypervisors/), read only when used.
AGENT_ACCESS_JUMP ?= agent-rw@$(shell python3 scripts/agent_access_config.py jump-host)
AGENT_ACCESS_JUMP_ADDRESS ?= $(shell python3 scripts/agent_access_config.py jump-address)
AGENT_KNOWN_HOSTS ?= $(CONFIG_DIR)/metadata/config/private/ssh/known_hosts
AGENT_ACCESS_SEED_HOSTS ?= $(shell python3 scripts/agent_access_config.py node-addresses)
AGENT_ACCESS_HOSTS ?=
AGENT_ACCESS_CONNECT_USER ?= root
AGENT_SUDO_HOURS ?= 8
# A configuration beside the core keeps its .env in its own main checkout, as
# its keys (checkout_paths.py env-file); otherwise this checkout's, as before.
CONFIG_ENV_FILE := $(shell python3 "$(WORKDIR)/scripts/checkout_paths.py" env-file "$(WORKDIR)" 2>/dev/null)
ROOT_ENV_FILE := $(or $(CONFIG_ENV_FILE),$(WORKDIR)/.env)

ANSIBLE_PRIVATE_KEY_ARG = --private-key "$${ANSIBLE_PRIVATE_KEY_FILE}"
# A git worktree under .claude/worktrees has no .env (it is gitignored), so
# recipes load the main checkout's. A worktree's own .env still wins. Found from the path, not git, so it also
# works where the worktree's host gitdir is not visible.
WORKTREE_MARKER := /.claude/worktrees/
MAIN_CHECKOUT := $(if $(findstring $(WORKTREE_MARKER),$(WORKDIR)),$(firstword $(subst $(WORKTREE_MARKER), ,$(WORKDIR))))
OPERATOR_ENV_FILE := $(if $(CONFIG_ENV_FILE),$(CONFIG_ENV_FILE),$(if $(or $(wildcard $(ROOT_ENV_FILE)),$(if $(MAIN_CHECKOUT),,none)),$(ROOT_ENV_FILE),$(MAIN_CHECKOUT)/.env))
GRUMPYLAB_ENV_FILE ?= $(OPERATOR_ENV_FILE)
export GRUMPYLAB_ENV_FILE

# Names that repeat per node (type first, node last): every node in the
# caller's environment is kept, so a new node needs no change here.
OPERATOR_ENV_PER_NODE := PROXMOX_API_URL_% AGENT_RO_TOKEN_ID_% AGENT_RO_TOKEN_SECRET_% \
	HOST_KEY_READER_TOKEN_SECRET_% SANDBOX_OPERATOR_TOKEN_SECRET_% \
	TEMPLATE_BUILDER_TOKEN_SECRET_% TERRAFORM_TOKEN_SECRET_%
OPERATOR_ENV_VARS := CLOUDFLARE_TOKEN CERT_GET_PUT_DNS_TOKEN \
	INTERNAL_DNS_HOST INTERNAL_DNS_PORT INTERNAL_DNS_KEY_NAME INTERNAL_DNS_KEY_SECRET INTERNAL_DNS_KEY_ALGORITHM \
	TF_VAR_ssh_public_key \
	OPNSENSE_API_URL OPNSENSE_API_KEY OPNSENSE_API_SECRET ARGOCD_SERVER ARGOCD_AUTH_TOKEN RD_URL RD_TOKEN \
	GRUMPYLAB_KEY_DIR ANSIBLE_PRIVATE_KEY_FILE ANSIBLE_PRIVATE_KEY_B64 \
	ANSIBLE_PUBLIC_KEY ANSIBLE_PUBLIC_KEY_FILE TEMPLATE_SSHKEY BWS_PROJECT_ID BWS_PROJECT_ID_AGENTS \
	GRUMPYLAB_AGENT_SOURCE_CIDR AGENT_RO_SSH_USER AGENT_RO_SSH_PUBLIC_KEY AGENT_RO_SSH_PRIVATE_KEY_B64 \
	AGENT_RW_SSH_USER AGENT_RW_SSH_PUBLIC_KEY AGENT_RW_SSH_PRIVATE_KEY_B64 AGENT_SSH_JUMP_HOST \
	$(filter $(OPERATOR_ENV_PER_NODE),$(.VARIABLES)) \
	SANDBOX_TOKEN_SECRET \
	LDAP_URI LDAP_BASE_DN LDAP_BIND_METHOD LDAP_ADMIN_DN LDAP_ADMIN_PASSWORD LDAP_READER_DN LDAP_READER_PASSWORD \
	LDAP_BIND_DN LDAP_BIND_PASSWORD \
	PROXMOX_BOOTSTRAP_SSH_USER PROXMOX_BOOTSTRAP_HOSTS

define save_operator_environment
ifneq ($$(filter environment environment override,$$(origin $(1))),)
ifneq ($$(strip $$(value $(1))),)
ifeq ($$(filter replace-me changeme you@example.com your-token-here replace-with-project-id,$$(strip $$(value $(1)))),)
_operator_saved_$(1) := $$(value $(1))
_operator_present_$(1) := yes
endif
endif
endif
endef
$(foreach name,$(OPERATOR_ENV_VARS),$(eval $(call save_operator_environment,$(name))))
define restore_operator_environment
ifeq ($$(_operator_present_$(1)),yes)
override $(1) := $$(value _operator_saved_$(1))
endif
endef
$(foreach name,$(OPERATOR_ENV_VARS),$(eval $(call restore_operator_environment,$(name))))
$(eval $(call save_operator_environment,BWS_ACCESS_TOKEN))
$(eval $(call restore_operator_environment,BWS_ACCESS_TOKEN))

# The secrets each target needs. A recipe gets from .env only these and the
# settings scripts/operator_env.py lists (grumpyLab-config-private#341).
# Whatever neither the environment nor .env holds is fetched from Secrets
# Manager with the read token before each recipe line
# (docs/specifications/technical-specification.md#runtime-retrieval). KEY@FILEVAR: only when the file in
# FILEVAR is missing. PREFIX*: every .env name with that start, never fetched.
# `private` keeps prerequisites from inheriting them. A caller can neither widen
# a declaration: the variable is set here, whatever the environment or the
# command line says. make 3.81 (macOS) lacks `private` and skips them all: what
# needs a secret runs only in the toolbox (HOST_TARGETS), which has a newer make.
TEMPLATE_TOKEN_TARGETS := template-refresh template-pending template-rollback template-plan template-build \
	template-test template-promote template-prune template-list template-replicate
SANDBOX_TOKEN_TARGETS := sandbox-list sandbox-gc sandbox-ssh-config sandbox-host-check sandbox-reset sandbox-host-key \
	sandbox-baseline sandbox-create sandbox-extend sandbox-destroy sandbox-converge sandbox-up sandbox-down \
	sandbox-exec sandbox-copy sandbox-host-init sandbox-host-plan sandbox-host-apply sandbox-host-patch-test \
	sandbox-host-converge sandbox-firewall
PROXMOX_TOKEN_PREFIXES := AGENT_RO_TOKEN_SECRET_* HOST_KEY_READER_TOKEN_SECRET_* SANDBOX_OPERATOR_TOKEN_SECRET_* \
	SANDBOX_TOKEN_SECRET* TEMPLATE_BUILDER_TOKEN_SECRET_* TERRAFORM_TOKEN_SECRET_*
override GRUMPYLAB_SECRETS :=
export GRUMPYLAB_SECRETS
ifeq ($(filter 3.80 3.81,$(MAKE_VERSION)),)
ansible-keys-prepare: private export GRUMPYLAB_SECRETS = ANSIBLE_PRIVATE_KEY_B64@ANSIBLE_PRIVATE_KEY_FILE
dns-validate dns-plan dns-apply dns-force: private export GRUMPYLAB_SECRETS = CLOUDFLARE_TOKEN
# Only for an installation whose settings still name the key's variable; otherwise the primary has the only copy.
dns_key_from_env = $(if $(shell grep -E '^[^\#]*secret_env:' "$(CONFIG_DIR)/metadata/config/private/dns-server.yaml" 2>/dev/null),INTERNAL_DNS_KEY_SECRET)
dns-server-converge: private export GRUMPYLAB_SECRETS = $(dns_key_from_env)
identity-server-converge: private export GRUMPYLAB_SECRETS = LDAP_READER_DN LDAP_READER_PASSWORD
validate: private export GRUMPYLAB_SECRETS = $(if $(filter identity,$(SERVICE)),LDAP_READER_DN LDAP_READER_PASSWORD)
identity-bring-up-look identity-bring-up-load: private export GRUMPYLAB_SECRETS = LDAP_READER_DN LDAP_READER_PASSWORD LDAP_BIND_PASSWORD LDAP_ADMIN_PASSWORD
identity-bring-up-finish: private export GRUMPYLAB_SECRETS = LDAP_READER_DN LDAP_READER_PASSWORD
ldap-client-converge proxmox-ldap-realm: private export GRUMPYLAB_SECRETS = LDAP_BIND_PASSWORD
# The login for the mail provider, under the names that mail.yaml gives; make config-validate checks that the catalog has them.
mail-hub-converge: private export GRUMPYLAB_SECRETS = $(mail_provider_secrets)
mail_provider_secrets = $(shell awk '$$1 == "user_env:" || $$1 == "password_env:" {print $$2}' "$(CONFIG_DIR)/metadata/config/private/mail.yaml" 2>/dev/null)
ldap-ids-plan: private export GRUMPYLAB_SECRETS = LDAP_URI LDAP_BASE_DN LDAP_READER_DN LDAP_READER_PASSWORD
ldap-ids-apply: private export GRUMPYLAB_SECRETS = LDAP_URI LDAP_BASE_DN LDAP_READER_DN LDAP_READER_PASSWORD \
	$(if $(findstring admin,$(LDAP_IDS_ARGS)),LDAP_ADMIN_DN LDAP_ADMIN_PASSWORD,LDAP_BIND_DN LDAP_BIND_PASSWORD)
ldap-group: private export GRUMPYLAB_SECRETS = LDAP_BIND_DN LDAP_BIND_PASSWORD $(if $(filter set,$(LDAP_GROUP_ARGS)),LDAP_ADMIN_DN LDAP_ADMIN_PASSWORD)
ansible-validate-opnsense: private export GRUMPYLAB_SECRETS = OPNSENSE_API_KEY OPNSENSE_API_SECRET
# The certificates' DNS token, for every run but a preview, which requests nothing.
certificates-bootstrap: private export GRUMPYLAB_SECRETS = $(if $(ANSIBLE_CHECK),,CERT_GET_PUT_DNS_TOKEN)
certificates-token-check: private export GRUMPYLAB_SECRETS = CERT_GET_PUT_DNS_TOKEN
# The get host's converge writes the same token to its credentials file, and each get does so first, so a rebuilt get host has it
# with no hand step. Not in a preview, and only where the configuration has certificates. make can't tell which hosts a limit
# holds, so a converge of another container host needs the token stored too.
certificates_token = $(if $(wildcard $(CONFIG_DIR)/metadata/config/private/certificates.yaml),CERT_GET_PUT_DNS_TOKEN)
certificates-get podman-converge site-converge: private export GRUMPYLAB_SECRETS = $(if $(ANSIBLE_CHECK),,$(certificates_token))
# The Proxmox tools take each token from the environment or fetch it themselves
# (proxmox_config.token_secret), so these targets get their identities' tokens
# from .env when there (PREFIX*), and the read token to fetch the rest.
pve-read pve-backup-check pve-notes-check: private export GRUMPYLAB_SECRETS = AGENT_RO_TOKEN_SECRET_* BWS_ACCESS_TOKEN
pve-host-key: private export GRUMPYLAB_SECRETS = HOST_KEY_READER_TOKEN_SECRET_* BWS_ACCESS_TOKEN
# TEMPLATE_TARGET=sandbox (sandbox-host-rebuild) builds with the sandbox's own token.
$(TEMPLATE_TOKEN_TARGETS): private export GRUMPYLAB_SECRETS = TEMPLATE_BUILDER_TOKEN_SECRET_* \
	$(if $(filter sandbox,$(TEMPLATE_TARGET)),SANDBOX_TOKEN_SECRET*) BWS_ACCESS_TOKEN
tf-init-private tf-plan-private tf-apply-private: private export GRUMPYLAB_SECRETS = TERRAFORM_TOKEN_SECRET_* BWS_ACCESS_TOKEN
# The sandbox tools also read the outer node's firewall as agent-ro (sandbox_host.py).
$(SANDBOX_TOKEN_TARGETS): private export GRUMPYLAB_SECRETS = SANDBOX_TOKEN_SECRET* SANDBOX_OPERATOR_TOKEN_SECRET_* \
	AGENT_RO_TOKEN_SECRET_* TERRAFORM_TOKEN_SECRET_* BWS_ACCESS_TOKEN
# The proxmox_access role keeps each identity's stored token (proxmox-access.yaml).
# proxmox-converge doesn't include it, so it declares none.
proxmox-access-bootstrap node-first-login: private export GRUMPYLAB_SECRETS = $(PROXMOX_TOKEN_PREFIXES) BWS_ACCESS_TOKEN
# Container secrets come from Secrets Manager (the podman_bitwarden_secrets role).
podman-deploy: private export GRUMPYLAB_SECRETS = BWS_ACCESS_TOKEN
endif

.PHONY: help show-tree ansible-keys-prepare ansible-keys-check ansible-keys-clean tf-fmt tf-init-private tf-plan-private tf-apply-private ansible-ping-private ansible-key-converge base-converge vm-converge podman-converge podman-deploy podman-logs agent-access-seed agent-access-unseed agent-access-bootstrap agent-access-converge agent-access-sudo-grant agent-access-sudo-revoke agent-access-sudo-report template-refresh template-pending template-rollback template-plan template-build template-test template-promote template-prune template-list template-replicate sandbox-list sandbox-create sandbox-extend sandbox-destroy sandbox-gc sandbox-firewall sandbox-ssh-config sandbox-reset sandbox-host-key sandbox-baseline sandbox-host-init sandbox-host-plan sandbox-host-apply sandbox-host-converge sandbox-host-check sandbox-host-rebuild sandbox-host-patch-test proxmox-access-bootstrap pve-host-key host-key-repin automation-host-key automation-host-key-read pve-read ldap-ids-plan ldap-ids-apply tf-validate-sandbox bootstrap-preflight bootstrap-machine-up bootstrap-env-init bootstrap-compose-up bootstrap-quickstart bootstrap-recreate bootstrap-order tb test tf-fmt-check tf-validate-private tf-check ansible-syntax ansible-lint yaml-lint secret-scan identity-check publication-check config-check publication-list example-names example-names-check work-next github-check check check-fast test-changed bws-push bws-push-force env-set secrets-check dns-install config-validate dns-validate dns-plan dns-apply dns-force dns-migrate sandbox-converge sandbox-up sandbox-down sandbox-exec sandbox-copy proxmox-converge ansible-validate-proxmox proxmox-backup-jobs proxmox-ldap-realm ansible-check foundation-converge

help:
	@echo "Available targets:"
	@echo "  make show-tree"
	@echo "  make show-venv"
	@echo "  make clean-venv"
	@echo "  make check                 (all local validation gates, the gate before every push; about 4 min)"
	@echo "  make check-fast            (while working: the quick gates and the tests related to the change; seconds)"
	@echo "  make test"
	@echo "  make tf-fmt"
	@echo "  make tf-check              (tf-fmt-check + tf-validate-private + tf-validate-sandbox)"
	@echo "  make ansible-syntax"
	@echo "  make ansible-lint"
	@echo "  make yaml-lint"
	@echo "  make secret-scan"
	@echo "  make publication-check       [PUBLICATION_ARGS=<file>...]   (no value of the installation in the core; needs its configuration)"
	@echo "  make work-next [WORK_ARGS='--who agent|operator --limit N --json | --ticket REPO#N']   (on the host: the next tickets, read-only through gh)"
	@echo "  make work-claim|work-block|work-release TICKET=REPO#N [NEED_FILE=.ticket-text/NAME.txt | NEED='question' | BY=REPO#M] [NOTE_FILE=... | NOTE=...] [BRANCH=...]   (on the host: docs/specifications/work-priority-specification.md)"
	@echo "  make work-priority TICKET=REPO#N PRIORITY=1-4 NOTE_FILE=.ticket-text/NAME.txt | NOTE='why'   (on the host: another level for an open ticket)"
	@echo "  make work-file REPO=NAME TITLE='...' BODY_FILE=.ticket-text/NAME.md PRIORITY=1-4 WHO=agent|operator|both [BY=REPO#M,...]   (on the host: a new ticket, complete)"
	@echo "  make publication-list [PUBLICATION_ARGS=<file>...]    (the same, showing the values: for the screen only)"
	@echo "  make config-check            (the installation's configuration against this core: its files, and the tests of its own values)"
	@echo "  make example-names           (write the page example-names.yaml names: which machine each example name stands for)"
	@echo "  make tf-init-private"
	@echo "  make tf-plan-private [REPLACE_VM=app01]   (with a name: the plan replaces that one VM, and is refused if it touches anything else)"
	@echo "  make tf-apply-private"
	@echo "  make ansible-ping-private"
	@echo "  make ansible-keys-check | ansible-keys-clean   (Ansible's SSH key files are there, with the right modes | deletes them, in the main checkout only)"
	@echo "  make ansible-key-converge LIMIT=infra01 [ANSIBLE_CHECK=1]   (Tier 3: a host accepts the new key for Ansible's login in place of the old one; managed_linux for all)"
	@echo "  make base-converge LIMIT=infra01 [ANSIBLE_CHECK=1]   (Tier 3: the base of every host; managed_linux for all)"
	@echo "  make operators-converge OPERATOR_HOSTS='infra01 infra02' [ANSIBLE_CHECK=1]   (Tier 3: only the operators' accounts)"
	@echo "  make operator-password OPERATOR=NAME OPERATOR_HOSTS='infra01 infra02'   (Tier 3, the operator's: their sudo password, at a hidden prompt)"
	@echo "  make vm-converge [LIMIT=app01] [ANSIBLE_CHECK=1]   (Tier 3 on production VMs)"
	@echo "  make ansible-check [LIMIT=app01]   (VM and Podman baselines in check mode; Tier 1 live read, not in make check)"
	@echo "  make proxmox-converge LIMIT=node01 [ANSIBLE_CHECK=1] | ansible-validate-proxmox [LIMIT=...]"
	@echo "  make proxmox-backup-jobs LIMIT=node01 [ANSIBLE_CHECK=1]   (the node's backup jobs from the configuration)"
	@echo "  make proxmox-ldap-realm LIMIT=node01 [ANSIBLE_CHECK=1]   (a directory group as admins on the node)"
	@echo "  make ansible-validate-opnsense [LIMIT=fw01a]  (read-only OPNsense API checks; Tier 1)"
	@echo "  make validate SERVICE=<name> [LIMIT=app01]   (one service as it runs, read-only; Tier 3 by identity. Without a name it lists them)"
	@echo "  make storage-shares SHARE=<name>|all [LIMIT=nas01] [ANSIBLE_CHECK=1]   (Tier 3: makes the shares that the storage appliance lacks, and opens the containers' shares to exactly the Podman hosts)"
	@echo "  make podman-converge [LIMIT=app01] [ANSIBLE_CHECK=1]"
	@echo "  make podman-deploy [LIMIT=app01]"
	@echo "  make pod-move-in|pod-move-back|pod-remove-old SERVICE=<name> [ANSIBLE_CHECK=1]   (a service's files into the pod layout, back, or the old ones deleted; the last one with WITHOUT='data/a-file' for what the service has deleted rightly)"
	@echo "  make pod-run-job SERVICE=<name> [ANSIBLE_CHECK=1] [TIMER_IS_OFF=1]   (Tier 3: starts a job that a timer starts, once, and shows its log)"
	@echo "  make podman-firewall-converge LIMIT=app01 [ANSIBLE_CHECK=1]   (Tier 3: turns one container host's firewall on, and checks it)"
	@echo "  make podman-logs PODMAN_SERVICE=whoami [LIMIT=app01]"
	@echo "  make dns-key-rotate [ANSIBLE_CHECK=1]   (Tier 3, the operator's: a new DNS update key on the primary; asks for a word)"
	@echo "  make dns-server-converge [LIMIT=infra01] [ANSIBLE_CHECK=1]   (Tier 3: the DNS VMs from dns-server.yaml)"
	@echo "  make dhcp-server-converge [LIMIT=host] [ANSIBLE_CHECK=1]   (Tier 3: the hosts in the group dhcp_servers)"
	@echo "  make foundation-converge [ANSIBLE_CHECK=1]   (Tier 3: the foundational services foundation.yaml lists, in order)"
	@echo "  make dns-serials [WAIT=30]   (Tier 1: each zone's serial on every DNS server; WAIT: seconds until they have to be equal)"
	@echo "  make identity-bring-up [FROM=<export>] [ANSIBLE_CHECK=1]   (Tier 3: a new directory on LDAP VMs that have none; the operator, in a terminal)"
	@echo "  make sandbox-identity-bring-up SANDBOX_ARGS='sbx-NAME sbx-OTHER' [FROM=<export>]   (Tier 2: the same on two sandbox guests, without the typed words)"
	@echo "  make identity-server-converge [LIMIT=infra01] [ANSIBLE_CHECK=1]   (Tier 3: the LDAP VMs from directory.yaml)"
	@echo "  make watcher-converge [ANSIBLE_CHECK=1]   (Tier 3: the lab watcher, from watcher.yaml)"
	@echo "  make site-converge SITE_HOST=<one host> [ANSIBLE_CHECK=1]   (Tier 3: every layer in order; it lists what the host gets first)"
	@echo "  make package-cache-converge [ANSIBLE_CHECK=1]   (Tier 3: the package cache, from package-cache.yaml)"
	@echo "  make package-cache-remove [FOLDERS=1] [ANSIBLE_CHECK=1]   (Tier 3: takes the package cache off its host; its folders only with FOLDERS=1)"
	@echo "  make mail-hub-converge [ANSIBLE_CHECK=1]   (Tier 3: the lab's one way out for mail, from mail.yaml)"
	@echo "  make mail-relay-converge [LIMIT=app01] [ANSIBLE_CHECK=1]   (Tier 3: hosts send mail through the hub)"
	@echo "  make playbook-runner-converge [ANSIBLE_CHECK=1]   (Tier 3: what runs Ansible on the automation hosts, from playbook-runner.yaml)"
	@echo "  make ldap-client-converge [LIMIT=app01] [ANSIBLE_CHECK=1]   (Tier 3: directory logins on the hosts in ldap_clients)"
	@echo "  make certificates-collection   (install the cert_get_put collection into orchestration/ansible/collections)"
	@echo "  make certificates-get [CERTIFICATES_ONLY=name] [ANSIBLE_CHECK=1]   (Tier 3: request what is due on the get host, and its timer)"
	@echo "  make certificates-get CERTIFICATES_ONLY=name CERTIFICATES_NEW_KEY=1 [ANSIBLE_CHECK=1]   (Tier 3: a new key for this one now, due or not)"
	@echo "  make certificates-put [CERTIFICATES_ONLY=name] [ANSIBLE_CHECK=1]   (Tier 3: install on the targets, restart, check)"
	@echo "  make certificates-put-files CERTIFICATES_ONLY=name [ANSIBLE_CHECK=1]   (Tier 3: the files alone, before their service is set up)"
	@echo "  make certificates-check [CERTIFICATES_ONLY=name]   (check every installed and served certificate)"
	@echo "  make certificates-bootstrap [CERTIFICATES_ACME=staging|production] [CERTIFICATES_ONLY=name] [ANSIBLE_CHECK=1]"
	@echo "      (Tier 3: from the toolbox, request what the targets serve as due, install and check it)"
	@echo "  scripts/certificates-run [<configuration checkout>]   (Tier 3, on the workstation: staging, then each certificate, step by step)"
	@echo "  make certificates-store   (the toolbox's certificate store: names and dates, never a key)"
	@echo "  make certificates-token-check   (the operator's: whether the certificates' DNS token can be read, never its value)"
	@echo "  make recovery-bundles|recovery-bundles-check [BUNDLE_DIR=recovery-bundles]   (Git bundles of the configuration, the core and the collection, and their check)"
	@echo "  make agent-host-converge [LIMIT=workbench01] [ANSIBLE_CHECK=1]   (Tier 3: the hosts Claude Code sessions run on)"
	@echo "  make agent-host-status [LIMIT=workbench01]   (Tier 1: sessions, services, guardrail checksums, checkouts)"
	@echo "  make agent-github-key AGENT_VM=NAME KEY_FILE=secrets/runtime/FILE.pem | agent-github-key-remove AGENT_VM=NAME   (operator; an agent host or an automation host)"
	@echo "  make agent-secrets-token AGENT_VM=NAME   (operator; asks for the Bitwarden token)"
	@echo "  make coordinator-github-check | coordinator-github-token   (the coordinator's GitHub App: its key works; a new token)"
	@echo "  make github-fetch | github-update   (GitHub's main of the core and the configuration; update also brings both checkouts forward)"
	@echo "  make pins-pr               (a held pull request with the configuration's changed SSH host keys and API CAs; asks first)"
	@echo "  make command-token-check REPOSITORY=NAME   (a command's own GitHub token once, read-only: made, used, revoked)"
	@echo "  make github-check            (GitHub's settings against the ones the configuration records; reads only)"
	@echo "  make agent-access-seed     (temporary root key on hypervisors via the jump host)"
	@echo "  make node-first-login NODE=node01   (the operator's: root's password on a new node; agent accounts, access model and pins)"
	@echo "  make agent-access-bootstrap [LIMIT=node01] [AGENT_ACCESS_CONNECT_USER=agent-rw]"
	@echo "  make agent-access-converge AGENT_ACCESS_HOSTS='infra01 infra02' [ANSIBLE_CHECK=1]   (Tier 3: only the agent accounts, on running VMs)"
	@echo "  make agent-access-unseed   (remove the temporary root key)"
	@echo "  make agent-access-sudo-grant AGENT_SUDO_HOSTS='HOST ...' HOURS=N [AGENT_SUDO_OPERATOR=NAME] [AGENT_SUDO_VIA=JUMP] [DRY_RUN=1]   (Tier 3; agent-rw sudo for 1-72 h: operator login on the nodes and jump host, or one login through JUMP; Ansible on VMs)"
	@echo "  make agent-access-sudo-revoke AGENT_SUDO_HOSTS='HOST ...' | agent-access-sudo-report [AGENT_SUDO_HOSTS='HOST ...']   (report: Tier 1)"
	@echo "  make template-refresh [TEMPLATE_IMAGE=...] [TEMPLATE_TARGET=...|TEMPLATE_ARGS=--all-targets]   (build + test what changed)"
	@echo "  make template-pending   (what template-promote would move) | template-promote (Tier 3, the whole batch)"
	@echo "  make template-rollback TEMPLATE_IMAGE=debian-13 (Tier 3) | template-prune [TEMPLATE_ARGS=--dry-run]"
	@echo "  make template-plan|template-build|template-test|template-list [TEMPLATE_IMAGE=debian-13] [TEMPLATE_TARGET=node01]"
	@echo "  make linux-releases   (whether Debian, Ubuntu or Rocky has a newer long-term release than the image catalog)"
	@echo "  make template-replicate TEMPLATE_TARGET=<node> [TEMPLATE_IMAGE=<id>]   (Tier 2: copy the source's current template, boot-check, promote)"
	@echo "  make proxmox-access-bootstrap LIMIT=NODE[,NODE] [ANSIBLE_CHECK=1]   (Tier 3)"
	@echo "  make sandbox-host-init       (prepares Terraform for the sandbox host, before its first plan)"
	@echo "  make sandbox-host-plan | sandbox-host-apply (Tier 3) [SANDBOX_HOST_REBUILD=1] | sandbox-host-converge [SANDBOX_CONNECT_USER=agent-rw]"
	@echo "  make sandbox-host-check [SANDBOX_ARGS='--empty --boundary'] | sandbox-host-rebuild [SANDBOX_REBUILD_FROM=STEP] (the operator's, in a terminal)"
	@echo "  make sandbox-host-patch-test [PATCH_TEST_ARGS=--urgent]   (Tier 2, weekly: update the sandbox host, check it, record the versions)"
	@echo "  make sandbox-up SANDBOX_ARGS='NAME [--image I] [--ttl H] [--network nat|test|both]' | sandbox-down SANDBOX_ARGS='NAME'   (one session's guest)"
	@echo "  make sandbox-exec SANDBOX_ARGS='sbx-NAME -- COMMAND' | sandbox-exec SANDBOX_ARGS='sbx-NAME --script FILE [-- ARGS]'"
	@echo "  make sandbox-copy SANDBOX_ARGS='sbx-NAME push FILE GUEST_PATH' | SANDBOX_ARGS='sbx-NAME pull GUEST_PATH'"
	@echo "  make sandbox-list | sandbox-create SANDBOX_ARGS='NAME [--ttl H]' | sandbox-extend | sandbox-destroy | sandbox-gc"
	@echo "  make ldap-ids-plan | ldap-ids-apply LDAP_IDS_ARGS='--yes [--as admin]'   (match LDAP placeholder UIDs/GIDs to managed accounts)"
	@echo "  make ldap-group LDAP_GROUP_ARGS='plan|set NAME --gid N --member LOGIN [--member LOGIN]'   (one directory group with exactly these members; set is the operator's, in a terminal)"
	@echo "  make pve-host-key HOST_KEY_ARGS='app01.lab.example.net [--write]'   (pin a VM's SSH host key via the guest agent)"
	@echo "  make host-key-repin REPIN_HOST=app01.lab.example.net [REPIN_ARGS=--dry-run]   (after a rebuild: pin the new key and open its held PR; an agent runs it on its host)"
	@echo "  make pve-backup-check [PVE_BACKUP_NODES='node01 node02']   (Tier 1: the backup jobs and the age of each VM's newest backup)"
	@echo "  make pve-notes-check [PVE_NOTES_NODES='node01 node02']   (Tier 1: where a secret stands in the notes of VMs; never the value)"
	@echo "  make automation-host-key AUTOMATION_HOST=runner01 [AUTOMATION_KEY_ARGS=--dry-run]   (after an automation host's first converge or rebuild: propose its own key)"
	@echo "  make pve-read PVE_READ_ARGS='node02 /nodes/node02/qemu'   (Tier 1 read-only API GET as agent-ro)"
	@echo "  make sandbox-converge SANDBOX_ARGS='sbx-NAME PLAYBOOK [--check] [--group G] [-e VARS]'"
	@echo "  make sandbox-ssh-config | sandbox-host-key [SANDBOX_ARGS=--write] | sandbox-baseline [SANDBOX_ARGS=--replace] | sandbox-reset"
	@echo "  make sandbox-firewall SANDBOX_ARGS='build [--replace]|test [--script FILE [--pair]]'   (the sandbox's OPNsense test firewall; FILE is a trial of your own)"
	@echo "  make pinned-images   (which container images of the core and the configuration have a newer version; reads only)"
	@echo "  make bootstrap-preflight"
	@echo "  make preflight [PREFLIGHT_ARGS=--without-hosts]   (Tier 1: do the hypervisors, the firewall, the NFS exports and the hosts answer)"
	@echo "  make bootstrap-machine-up"
	@echo "  make bootstrap-env-init"
	@echo "  make bootstrap-compose-up"
	@echo "  make bootstrap-quickstart"
	@echo "  make bootstrap-recreate    (rebuild image and recreate toolbox container; without make: scripts/toolbox-up recreate)"
	@echo "  make bootstrap-order"
	@echo "  make tb CMD='make check'   (run a command in the running toolbox)"
	@echo "  make bws-push"
	@echo "  make bws-push-force"
	@echo "  make bws-push BWS_PROMPT=KEY   (store one cataloged secret, typed in at a hidden prompt)"
	@echo "  make env-set ENV_SET_ARGS='[--dry-run] from-token|rename|fill|push|agent-keys|ansible-key ...'   (operator .env changes; see scripts/env-set --help)"
	@echo "  make secrets-check   (the operator's, in a terminal: where each declared secret comes from, names only)"
	@echo "  make dns-install"
	@echo "  make config-validate"
	@echo "  make dns-validate"
	@echo "  make dns-plan   (prints the plan and its checksum)"
	@echo "  make dns-apply DNS_CHECKSUM=<sum>   (Tier 3: applies exactly the plan with that checksum)"
	@echo "  make dns-force DNS_CHECKSUM=<sum>   (Tier 3: the same, also for unusually many changes)"
	@echo "  make dns-migrate"

show-tree:
	@find . -maxdepth 5 | sort

ansible-keys-prepare:
	@set -euo pipefail; \
	key_dir="$${GRUMPYLAB_KEY_DIR}"; \
	if [[ "$$key_dir" != /* ]]; then key_dir="$(WORKDIR)/$$key_dir"; fi; \
	resolved_key_dir="$$(cd "$$(dirname "$$key_dir")" && pwd)/$$(basename "$$key_dir")"; \
	if [[ "$$resolved_key_dir" == "$$HOME" || "$$resolved_key_dir" == "$$HOME/"* || "$$resolved_key_dir" == "/root" || "$$resolved_key_dir" == "/root/"* ]]; then \
		echo "Refusing to use home-directory key path: $$resolved_key_dir" >&2; exit 1; \
	fi; \
	mkdir -p "$$resolved_key_dir"; \
	chmod 700 "$$resolved_key_dir"; \
	umask 077; \
	private_key_file="$${ANSIBLE_PRIVATE_KEY_FILE}"; \
	if [[ "$$private_key_file" != /* ]]; then private_key_file="$(WORKDIR)/$$private_key_file"; fi; \
	public_key_file="$${ANSIBLE_PUBLIC_KEY_FILE}"; \
	if [[ "$$public_key_file" != /* ]]; then public_key_file="$(WORKDIR)/$$public_key_file"; fi; \
	if [[ ! -s "$$private_key_file" ]]; then \
		if [[ -n "$${ANSIBLE_PRIVATE_KEY_B64:-}" ]]; then \
			if printf '%s' "$${ANSIBLE_PRIVATE_KEY_B64}" | base64 --decode > "$$private_key_file" 2>/dev/null; then :; else printf '%s' "$${ANSIBLE_PRIVATE_KEY_B64}" | base64 -D > "$$private_key_file"; fi; \
		else \
			echo "Missing key material. Set ANSIBLE_PRIVATE_KEY_FILE or ANSIBLE_PRIVATE_KEY_B64, or at bootstrap make the key: make env-set ENV_SET_ARGS=ansible-key" >&2; exit 1; \
		fi; \
	fi; \
	chmod 600 "$$private_key_file"; \
	if [[ ! -s "$$public_key_file" ]]; then \
		public_key="$${ANSIBLE_PUBLIC_KEY:-}"; \
		if [[ -z "$$public_key" ]]; then \
			public_key="$$(ssh-keygen -y -f "$$private_key_file" </dev/null)" || \
				{ echo "No ANSIBLE_PUBLIC_KEY, no $$public_key_file, and it can't be derived from $$private_key_file" >&2; exit 1; }; \
		fi; \
		printf '%s\n' "$$public_key" > "$$public_key_file"; \
	fi; \
	chmod 644 "$$public_key_file"

ansible-keys-check: ansible-keys-prepare
	@set -euo pipefail; \
	private_key_file="$${ANSIBLE_PRIVATE_KEY_FILE}"; \
	if [[ "$$private_key_file" != /* ]]; then private_key_file="$(WORKDIR)/$$private_key_file"; fi; \
	public_key_file="$${ANSIBLE_PUBLIC_KEY_FILE}"; \
	if [[ "$$public_key_file" != /* ]]; then public_key_file="$(WORKDIR)/$$public_key_file"; fi; \
	[[ -s "$$private_key_file" ]] || { echo "Missing private key file: $$private_key_file" >&2; exit 1; }; \
	[[ -s "$$public_key_file" ]] || { echo "Missing public key file: $$public_key_file" >&2; exit 1; }; \
	file_mode() { stat -c %a "$$1" 2>/dev/null || stat -f %Lp "$$1"; }; \
	[[ "$$(file_mode "$$private_key_file")" == "600" ]] || { echo "Invalid private key mode: $$private_key_file" >&2; exit 1; }; \
	[[ "$$(file_mode "$$public_key_file")" == "644" ]] || { echo "Invalid public key mode: $$public_key_file" >&2; exit 1; }; \
	[[ -n "$${ANSIBLE_PRIVATE_KEY_FILE}" ]] || { echo "ANSIBLE_PRIVATE_KEY_FILE must be explicit." >&2; exit 1; }; \
	[[ -n "$${TEMPLATE_SSHKEY}" ]] || { echo "TEMPLATE_SSHKEY must be explicit." >&2; exit 1; }

# A worktree uses the main checkout's key files (see KEY_CHECKOUT); only there may they go.
ansible-keys-clean:
	@[[ -z "$(KEY_CHECKOUT)" ]] || { echo "Refusing in a worktree: the key files belong to the main checkout $(KEY_CHECKOUT); run make ansible-keys-clean there." >&2; exit 1; }
	@rm -f "$${ANSIBLE_PRIVATE_KEY_FILE}" "$${ANSIBLE_PUBLIC_KEY_FILE}"

tf-fmt:
	terraform fmt -recursive iac/terraform/modules
	terraform fmt -recursive '$(CONFIG_DIR)/iac/terraform/environments'

tf-fmt-check:
	terraform fmt -check -recursive iac/terraform/modules
	terraform fmt -check -recursive '$(CONFIG_DIR)/iac/terraform/environments'

tf-validate-private:
	$(call tf_in_root,$(PRIVATE_TF_DIR)) init -backend=false -input=false -lockfile=readonly >/dev/null
	$(call tf_in_root,$(PRIVATE_TF_DIR)) validate

tf-validate-sandbox:
	$(call tf_in_root,$(SANDBOX_TF_DIR)) init -backend=false -input=false -lockfile=readonly >/dev/null
	$(call tf_in_root,$(SANDBOX_TF_DIR)) validate

tf-check: tf-fmt-check tf-validate-private tf-validate-sandbox

# Token from TERRAFORM_TOKEN_SECRET_<NODE>, TLS against the pinned node CA
# (scripts/private-tf; settings in metadata/config/private/terraform-private.yaml).
tf-init-private:
	$(PYTHON) scripts/private-tf init

# With REPLACE_VM, also an empty one, the saved plan replaces that one VM and nothing else, or there is none. The script takes the name
# from the environment.
tf-plan-private: venv
	$(if $(filter undefined,$(origin REPLACE_VM)),$(PYTHON) scripts/private-tf plan -out=$(PRIVATE_TF_PLAN),$(PYTHON) scripts/vm_replace_plan.py $(PRIVATE_TF_PLAN))

tf-apply-private: venv
	$(PYTHON) scripts/private-tf apply $(PRIVATE_TF_PLAN)

ansible-ping-private: ansible-keys-prepare
	$(PINNED_ANSIBLE) all -m ping

# After `env-set ansible-key switch` or `back`: the hosts take the key in use here in place of the one before it, one host at a time
# (docs/specifications/access-specification.md#exchange-ansible-key). Tier 3: run with ANSIBLE_CHECK=1 first.
ansible-key-converge: ansible-keys-prepare
	@[[ -n "$(LIMIT)" ]] || { echo "Usage: make ansible-key-converge LIMIT=<host, group, or managed_linux for all> [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/exchange-ansible-key.yml --limit "$(LIMIT)" \
		-e ansible_login_keys_private="$$(realpath -s "$${ANSIBLE_PRIVATE_KEY_FILE}")" $(ANSIBLE_CHECK_ARGS)

# The base alone (docs/specifications/technical-specification.md#base-configuration), on one
# host, a group, or managed_linux for all. Tier 3: run with ANSIBLE_CHECK=1 first.
base-converge: ansible-keys-prepare
	@[[ -n "$(LIMIT)" ]] || { echo "Usage: make base-converge LIMIT=<host, group, or managed_linux for all> [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-base.yml \
		--limit "$(LIMIT)" -e base_serial=1 $(ANSIBLE_CHECK_ARGS)

# Every layer in order, on one host: what needs no input of its own (site in orchestration/ansible/layers.yml).
# It says first what the host gets and what it leaves out. Tier 3: run with ANSIBLE_CHECK=1 first.
.PHONY: site-converge
SITE_HOST ?=
site-converge: ansible-keys-prepare
	@[[ "$(SITE_HOST)" =~ ^[a-z0-9][a-z0-9-]*$$ ]] || { echo "Usage: make site-converge SITE_HOST=<one host> [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/site.yml --limit "$(SITE_HOST)" $(ANSIBLE_CHECK_ARGS)

# The base on the cloud VMs. Tier 3 on production VMs: run with ANSIBLE_CHECK=1 first.
vm-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-base.yml \
		-e base_hosts=cloud_vms $(limit_args) $(ANSIBLE_CHECK_ARGS)

# Check mode (--check --diff) against the primary converge playbooks. A live read: Tier 3 until it connects as agent-ro (Tier 1 catalog in
# docs/specifications/access-specification.md). Not a validation gate and
# not part of `make check`. converge-dns-server.yml is left out until the first
# production DNS converge, because check mode can't model a first install; use
# `make dns-server-converge ANSIBLE_CHECK=1` for the DNS servers.
ansible-check: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-base.yml \
		-e base_hosts=cloud_vms --check --diff $(limit_args)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-podman-host.yml \
		--check --diff $(limit_args)

# Tier 3 on the production hypervisors: run with ANSIBLE_CHECK=1 first.
# As the agent's read-write account through the jump host (tasks/proxmox-agent-rw-connection.yml):
# each run needs an elevated-access grant on the nodes it converges.
proxmox-converge:
	$(one_host_given)
	@$(PINNED_KEYS_THERE)
	AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/converge-proxmox-node.yml \
		$(limit_args) $(ANSIBLE_CHECK_ARGS)

ansible-validate-proxmox:
	@$(PINNED_KEYS_THERE)
	AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/validate-proxmox.yml \
		$(limit_args)

# The node's backup jobs from the configuration (backup-jobs.yaml). Tier 3, one node at a time,
# with an elevated-access grant there; run with ANSIBLE_CHECK=1 first.
proxmox-backup-jobs:
	$(one_host_given)
	@$(PINNED_KEYS_THERE)
	AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/set-proxmox-backup-jobs.yml \
		$(limit_args) $(ANSIBLE_CHECK_ARGS)

# The members of a directory group as admins on one node (ldap_realm in proxmox-access.yaml).
# Tier 3, with an elevated-access grant there; run with ANSIBLE_CHECK=1 first.
proxmox-ldap-realm:
	$(one_host_given)
	@$(PINNED_KEYS_THERE)
	AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/set-proxmox-ldap-realm.yml \
		$(limit_args) $(ANSIBLE_CHECK_ARGS)

# One service as it runs, read only, with Ansible's login (Tier 3 by identity). Each with its playbook. Proxmox's and OPNsense's checks
# have targets of their own: they don't use Ansible's key, so agents can run them too.
VALIDATIONS := agent-host:validate-agent-host dns:validate-dns-server identity:validate-identity-server ldap-client:validate-ldap-client \
	mail-hub:validate-mail-hub nfs:configure-synology package-cache:validate-package-cache podman:validate-podman-services \
	podman-firewall:validate-podman-firewall watcher:validate-watcher
validation = $(patsubst $(SERVICE):%,%,$(filter $(SERVICE):%,$(VALIDATIONS)))
.PHONY: validate validate-names
validate: $(if $(filter 1,$(words $(validation))),ansible-keys-prepare,validate-names)
	$(if $(filter podman-firewall,$(SERVICE)),$(one_host_given))
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/$(validation).yml $(AGENT_HOST_MAIN_ARGS) \
		$(if $(filter dns identity,$(SERVICE)),$(if $(LIMIT),-e "$(SERVICE)_server_limit=$(LIMIT)"),$(limit_args))
validate-names:
	@echo "Usage: make validate SERVICE=<one of: $(foreach one,$(VALIDATIONS),$(firstword $(subst :, ,$(one))))> [LIMIT=<host>]" >&2; exit 1

# The shares that the storage appliance lacks (synology_shares in hosts/storage/nfs-server.yaml). Tier 3, first with
# ANSIBLE_CHECK=1. One by its name, so that the disposable one can go first, or all.
.PHONY: storage-shares
SHARE ?=
storage-shares: ansible-keys-prepare
	@[[ "$(SHARE)" =~ ^[A-Za-z][A-Za-z0-9_-]*$$ ]] || { echo "Usage: make $@ SHARE=<a name in synology_shares>|all [LIMIT=nas01] [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/make-storage-shares.yml -e synology_share=$(SHARE) $(limit_args) $(ANSIBLE_CHECK_ARGS)

# Read-only OPNsense API checks. Tier 1: a live
# read with OPNSENSE_API_KEY / OPNSENSE_API_SECRET (a read-only API user). Runs on the
# controller, so it needs no SSH key.
.PHONY: ansible-validate-opnsense
ansible-validate-opnsense:
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/validate-opnsense.yml \
		$(limit_args)

podman-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) orchestration/ansible/playbooks/converge-podman-host.yml --limit "$(or $(LIMIT),podman_hosts)" $(ANSIBLE_CHECK_ARGS)

podman-deploy: ansible-keys-prepare
	$(PINNED_PLAYBOOK) orchestration/ansible/playbooks/deploy-podman-services.yml --limit "$(or $(LIMIT),podman_hosts)"

# One service's files into the pod layout, back, or the old ones deleted, on the host that its entry names
# (docs/specifications/technical-specification.md#moving-an-installation-into-the-layout). The last one only after a clean validation.
.PHONY: pod-move-in pod-move-back pod-remove-old
SERVICE ?=
WITHOUT ?=
pod_without_given = @[[ -z "$${WITHOUT-}" || "$${WITHOUT-}" =~ ^[A-Za-z0-9_.@+/\ -]+$$ ]] || { echo "WITHOUT names files or folders exactly, as pod-remove-old has named them, with a space between two" >&2; exit 1; }
pod_service_given = @[[ "$(SERVICE)" =~ ^[a-z0-9][a-z0-9-]*$$ ]] || { echo "Usage: make $@ SERVICE=<a name in podman_pod_services> [ANSIBLE_CHECK=1]" >&2; exit 1; }
pod-move-in: ansible-keys-prepare
	$(pod_service_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/move-pod-files.yml -e pod_service=$(SERVICE) -e pod_move=in $(ANSIBLE_CHECK_ARGS)
pod-move-back: ansible-keys-prepare
	$(pod_service_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/move-pod-files.yml -e pod_service=$(SERVICE) -e pod_move=back $(ANSIBLE_CHECK_ARGS)
pod-remove-old: ansible-keys-prepare
	$(pod_service_given)
	$(pod_without_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/validate-podman-services.yml
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/move-pod-files.yml -e pod_service=$(SERVICE) -e pod_move=remove -e "pod_without='$(WITHOUT)'" $(ANSIBLE_CHECK_ARGS)

# Starts one job once, waits until it has ended and shows this run's log. Tier 3. With its timer off it stops and says so,
# because somebody may have stopped it on purpose; TIMER_IS_OFF=1 starts it all the same.
.PHONY: pod-run-job
TIMER_IS_OFF ?=
pod-run-job: ansible-keys-prepare
	$(pod_service_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/run-pod-job.yml -e pod_service=$(SERVICE) $(if $(filter 1,$(TIMER_IS_OFF)),-e pod_job_timer_is_off=true) $(ANSIBLE_CHECK_ARGS)

# One container host's firewall, then its check with a login of its own; without that check the firewall goes off again.
.PHONY: podman-firewall-converge
podman-firewall-converge: ansible-keys-prepare
	$(one_host_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-podman-firewall.yml $(limit_args) \
		-e podman_firewall_host=$(LIMIT) $(ANSIBLE_CHECK_ARGS)
	$(if $(ANSIBLE_CHECK),@echo "Only a preview; nothing was changed.",$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/validate-podman-firewall.yml $(limit_args))

podman-logs: ansible-keys-prepare
	$(PINNED_ANSIBLE) podman_hosts --limit "$(or $(LIMIT),podman_hosts)" -b -m ansible.builtin.command -a "journalctl -u $(PODMAN_SERVICE).service -n 100 --no-pager"

# Private authoritative DNS servers from
# metadata/config/private/dns-server.yaml; docs/runbooks/converge-dns-server.md.
# Tier 3 (live host); sandbox guests use `make sandbox-converge` with the same
# playbooks. The primary makes the update key itself.
.PHONY: dns-server-converge dhcp-server-converge
# The DHCP servers, the inventory group dhcp_servers (docs/runbooks/converge-dhcp-server.md).
dhcp-server-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-dhcp-server.yml \
		$(if $(LIMIT),-e "dhcp_server_limit=$(LIMIT)") $(ANSIBLE_CHECK_ARGS)

# The foundational services the configuration lists (foundation.yaml), each with its
# own target, in order, stopping at the first failure; ANSIBLE_CHECK=1 previews them all.
foundation-converge:
	@$(PYTHON) scripts/foundation_converge.py

# Replaces the key for signed DNS updates; the primary has the only copy. The operator's; Tier 3.
.PHONY: dns-key-rotate
dns-key-rotate: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/rotate-dns-key.yml $(ANSIBLE_CHECK_ARGS)

# DNS_NEW_SIGNING_KEYS=1 lets named make new DNSSEC keys for this one run, when the kept ones are lost or nobody trusts them
# (docs/specifications/technical-specification.md#dnssec-signing-keys). It counts only on the command line: from the environment or .env it would
# outlast that run, so the target stops there.
DNS_NEW_KEYS_ARGS = $(if $(DNS_NEW_SIGNING_KEYS),$(if $(filter command,$(origin DNS_NEW_SIGNING_KEYS)),$(if \
	$(filter 1,$(DNS_NEW_SIGNING_KEYS)),-e bind9_server_dnssec_new_keys=true,$(error DNS_NEW_SIGNING_KEYS takes only 1)),$(error \
	DNS_NEW_SIGNING_KEYS is set outside the command line. Unset it, and give it to the one run that needs it: \
	make dns-server-converge DNS_NEW_SIGNING_KEYS=1)))
dns-server-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-dns-server.yml \
		$(if $(LIMIT),-e "dns_server_limit=$(LIMIT)") $(DNS_NEW_KEYS_ARGS) $(ANSIBLE_CHECK_ARGS)

# Each zone's serial on every DNS server, the outside ones too. Asks DNS only: no login, no secret, no change.
.PHONY: dns-serials
dns-serials: venv
	@$(PYTHON) scripts/dns_serials.py $(if $(WAIT),--wait "$(WAIT)")

# The ldap role of the same VMs (metadata/config/private/ldap/directory.yaml).
# Tier 3 (live host); sandbox guests use `make sandbox-converge` with the same
# playbooks.
.PHONY: identity-server-converge
identity-server-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-identity-server.yml \
		$(if $(LIMIT),-e "identity_server_limit=$(LIMIT)") $(ANSIBLE_CHECK_ARGS)

# A new directory on servers that have none, or the end of such a run that was stopped: converge, certificates, the first entries,
# backup, validation (docs/runbooks/converge-identity-server.md#a-new-directory). Tier 3, in a terminal of the operator's toolbox;
# FROM=<export> fills it from an export instead, for the day when every server is lost.
# ANSIBLE_CHECK=1 only shows the plan. Each step is a make of its own, so that it gets its own secrets only.
.PHONY: identity-bring-up identity-bring-up-look identity-bring-up-load identity-bring-up-finish sandbox-identity-bring-up
IDENTITY_PLAN ?=
# From the environment it would outlast the one run that it is meant for.
identity_from_given = $(if $(filter environment,$(firstword $(origin FROM))),$(error FROM counts only on the command line: make $@ FROM=<export>))@[[ -z "$${FROM-}" || \
	"$${FROM-}" =~ ^/[A-Za-z0-9_./@+-]+$$ ]] || { echo "FROM is the full path of an export, of letters, digits and . _ @ + - only" >&2; exit 1; }
identity_from_args = $${FROM:+-e "identity_bring_up_from=$$FROM"}
# The row of steps, the same for the live servers and for two guests. Each target says itself what a step is, in shell functions.
override define identity_bring_up_row
	look; \
	$(if $(ANSIBLE_CHECK),echo "Only a preview; nothing was changed."; exit 0;) \
	mapfile -t steps <"$$plan"; \
	case "$${steps[0]-}" in \
	new) word directory "Now the directory is made, as shown above"; converge; certificates; load ;; \
	export) word export "$${steps[1]}. Everything that was changed after it is lost, passwords too"; \
		steps=(export "$${steps[@]:2}"); converge; certificates; load ;; \
	finish) word directory "Now the unfinished directory is finished, as shown above" ;; \
	finish-export) word export "Now the unfinished directory, which came from an export, is finished, as shown above" ;; \
	*) echo "$@: the first step left no plan; nothing was changed" >&2; exit 1 ;; \
	esac; \
	finish; validate; finished; \
	echo "The directory is up on every server. From now on this command refuses."
endef
identity-bring-up:
	$(if $(CERTIFICATES_ONLY),@echo "$@ takes no CERTIFICATES_ONLY: it is for every LDAP server" >&2; exit 1)
	$(identity_from_given)
	@set -euo pipefail; plan="$$(mktemp)"; trap 'rm -f "$$plan"' EXIT; \
	step() { $(MAKE) --no-print-directory "$$@"; }; \
	word() { ansible-playbook -i localhost, orchestration/ansible/playbooks/ask-for-a-word.yml -e "asked_word=$$1" -e "asked_for='$$2'"; }; \
	look() { step identity-bring-up-look IDENTITY_PLAN="$$plan"; }; \
	converge() { step identity-server-converge; }; \
	certificates() { \
		for name in "$${steps[@]:1}"; do \
			step certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY="$$name" ANSIBLE_CHECK=1; \
			word production "Now $$name is requested from Lets Encrypt, if it is due as shown above, and installed"; \
			step certificates-bootstrap CERTIFICATES_ACME=production CERTIFICATES_ONLY="$$name"; \
		done; }; \
	load() { step identity-bring-up-load; }; \
	finish() { step identity-bring-up-finish; }; \
	validate() { step validate SERVICE=identity; }; \
	finished() { step identity-bring-up-finish IDENTITY_DONE=1; }; \
$(identity_bring_up_row)

# The same row on two sandbox guests (Tier 2), each step through sandbox-converge and its checks. The throwaway authority stands in
# for Let's Encrypt, and no word is asked for.
sandbox-identity-bring-up: export SANDBOX_ARGV := $(value SANDBOX_ARGS)
sandbox-identity-bring-up:
	$(identity_from_given)
	@set -euo pipefail; \
	[[ "$$SANDBOX_ARGV" =~ ^(sbx-[a-z0-9][a-z0-9-]*)\ (sbx-[a-z0-9][a-z0-9-]*)$$ && "$${BASH_REMATCH[1]}" != "$${BASH_REMATCH[2]}" ]] || \
		{ echo "Usage: make $@ SANDBOX_ARGS='sbx-NAME sbx-OTHER'   (two guests; the first one gets the entries)" >&2; exit 1; }; \
	first="$${BASH_REMATCH[1]}"; other="$${BASH_REMATCH[2]}"; \
	plan="$$(mktemp)"; trap 'rm -f "$$plan"' EXIT; \
	address() { $(MAKE) --no-print-directory sandbox-exec SANDBOX_ARGS="$$1 -- hostname -I" | grep -oE '^[0-9]+(\.[0-9]+){3}' | head -n 1; }; \
	one="$$(address "$$first")"; two="$$(address "$$other")"; \
	step() { \
		local guest="$$1" peer="$$other:$$two"; [[ "$$guest" == "$$first" ]] || peer="$$first:$$one"; \
		$(MAKE) --no-print-directory sandbox-converge ANSIBLE_CHECK= \
			SANDBOX_ARGS="$$guest $$2 --group identity_servers -e identity_server_peer=$$peer -e identity_bring_up_first=$$first $${3-}"; }; \
	word() { echo "No word is asked for on guests: $$2"; }; \
	look_other() { step "$$other" identity-bring-up.yml "-e identity_bring_up_only_look=true"; }; \
	look() { look_other; step "$$first" identity-bring-up.yml "-e identity_bring_up_plan=$$plan$${FROM:+ -e identity_bring_up_from=$$FROM}"; }; \
	converge() { step "$$first" converge-identity-server.yml; step "$$other" converge-identity-server.yml; }; \
	certificates() { echo "The throwaway authority's certificates came with the converge."; }; \
	load() { look_other; step "$$first" identity-bring-up-load.yml "$${FROM:+-e identity_bring_up_from=$$FROM}"; }; \
	finish() { step "$$first" identity-bring-up-finish.yml; step "$$other" identity-bring-up-finish.yml; }; \
	validate() { step "$$first" validate-identity-server.yml; step "$$other" validate-identity-server.yml; }; \
	finished() { step "$$first" identity-bring-up-finish.yml "-e identity_bring_up_done=true"; }; \
$(identity_bring_up_row)

identity-bring-up-look: ansible-keys-prepare
	$(identity_from_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/identity-bring-up.yml $(if $(IDENTITY_PLAN),-e "identity_bring_up_plan=$(IDENTITY_PLAN)") $(identity_from_args) $(ANSIBLE_CHECK_ARGS)

identity-bring-up-load: ansible-keys-prepare
	$(identity_from_given)
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/identity-bring-up-load.yml $(identity_from_args) $(ANSIBLE_CHECK_ARGS)

identity-bring-up-finish: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/identity-bring-up-finish.yml $(if $(IDENTITY_DONE),-e identity_bring_up_done=true) $(ANSIBLE_CHECK_ARGS)

# Each host's mail goes to the hub (role mail_relay), on the hosts of the inventory group mail_relays. Tier 3;
# sandbox guests use `make sandbox-converge` with the same playbook.
.PHONY: mail-relay-converge
mail-relay-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-mail-relay.yml \
		$(if $(LIMIT),-e "mail_relay_limit=$(LIMIT)") $(ANSIBLE_CHECK_ARGS)

# The mail hub (role mail_hub) on the host of the inventory group mail_hub. Tier 3; the sandbox as above.
.PHONY: mail-hub-converge
mail-hub-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-mail-hub.yml $(ANSIBLE_CHECK_ARGS)

# Directory logins on ordinary hosts (role ldap_client). Tier 3; sandbox guests use
# `make sandbox-converge` with the same playbooks.
.PHONY: ldap-client-converge
ldap-client-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-ldap-client.yml \
		$(if $(LIMIT),-e "ldap_client_limit=$(LIMIT)") $(ANSIBLE_CHECK_ARGS)

# The lab watcher (role lab_watcher) on the host of the inventory group lab_watcher. Tier 3; sandbox
# guests use `make sandbox-converge` with the same playbooks.
.PHONY: watcher-converge
watcher-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-watcher.yml $(ANSIBLE_CHECK_ARGS)

# The package cache on the one host of the inventory group package_cache; the hosts' own setting comes with their base.
# The removal takes the container, its definition and its firewall rules away, and with FOLDERS=1 its folders too.
FOLDERS ?=
.PHONY: package-cache-converge package-cache-remove
package-cache-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-package-cache.yml $(ANSIBLE_CHECK_ARGS)

package-cache-remove: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/remove-package-cache.yml $(if $(filter 1,$(FOLDERS)),-e package_cache_folders_too=true) $(ANSIBLE_CHECK_ARGS)

# What runs Ansible on the automation hosts (role playbook_runner). Tier 3; sandbox guests use
# `make sandbox-converge` with the same playbook.
.PHONY: playbook-runner-converge
playbook-runner-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-playbook-runner.yml $(ANSIBLE_CHECK_ARGS)

# Read-only checks on the directory clients (uses become on them).
# Certificates through the cert_get_put collection (docs/specifications/technical-specification.md#certificates).
# The collection is installed again on every run, so it follows the list's version.
# A Proxmox node in the list is reached as the agents' read-write account, with a sudo grant there (tasks/certificates-targets.yml).
# The path has a name of its own, so that the targets' line doesn't name itself. It is worked out by the first recipe that uses
# it, since that may ask for the key folder. make 3.81 (macOS) works it out while it reads this file, for every target, and stops
# at := there. These targets run only in the toolbox, which has a newer make, so it skips the line.
agent_rw_key_text := $(value AGENT_RW_SSH_PRIVATE_KEY_FILE)
agent_rw_key_path = $(eval agent_rw_key_path := $$(abspath $(agent_rw_key_text)))$(agent_rw_key_path)
ifeq ($(filter 3.80 3.81,$(MAKE_VERSION)),)
certificates-get certificates-put certificates-put-files certificates-check certificates-bootstrap: \
	private export AGENT_RW_SSH_PRIVATE_KEY_FILE = $(agent_rw_key_path)
endif
.PHONY: certificates-collection certificates-get certificates-put certificates-put-files certificates-check certificates-bootstrap certificates-store certificates-token-check
certificates-collection:
	ansible-galaxy collection install --force -r "$(CERTIFICATES_REQUIREMENTS)" -p orchestration/ansible/collections

# The get host: what is due, and its renewal timer. A real request is Tier 3.
certificates-get: certificates-collection ansible-keys-prepare
	@[[ -z "$(CERTIFICATES_NEW_KEY)" || ( "$(CERTIFICATES_NEW_KEY)" == 1 && -n "$(CERTIFICATES_ONLY)" ) ]] || { echo "Usage: make certificates-get CERTIFICATES_ONLY=<one name of the list> CERTIFICATES_NEW_KEY=1 [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/certificates-get.yml $(CERTIFICATES_ONLY_ARGS) $(if $(CERTIFICATES_NEW_KEY),-e '{"cert_get_put_force": true}') $(ANSIBLE_CHECK_ARGS)

# From the toolbox: install on the list's targets, one at a time, and check. Tier 3.
certificates-put: certificates-collection ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/certificates-put.yml $(CERTIFICATES_ONLY_ARGS) $(ANSIBLE_CHECK_ARGS)

# One certificate's files, for a service that isn't set up yet: without them it can't start, and without
# it certificates-put would take them away again. Touches no service. Tier 3 but a preview.
certificates-put-files: certificates-collection ansible-keys-prepare
	@[[ "$(CERTIFICATES_ONLY)" =~ ^[a-z0-9][a-z0-9._-]*$$ ]] || { echo "Usage: make certificates-put-files CERTIFICATES_ONLY=<one name of the list> [ANSIBLE_CHECK=1]   (then set the service up, then make certificates-put)" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/certificates-put-files.yml $(CERTIFICATES_ONLY_ARGS) $(ANSIBLE_CHECK_ARGS)

# From the toolbox: request what the targets serve as due, install and check it
# (docs/specifications/technical-specification.md#bootstrap-from-the-toolbox). Tier 3 but a preview.
certificates-bootstrap: certificates-collection ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/certificates-bootstrap.yml $(CERTIFICATES_BOOTSTRAP_ARGS) $(ANSIBLE_CHECK_ARGS)

# Whether a recipe gets the certificates' DNS token, never its value (scripts/certificates-run).
certificates-token-check:
	@[[ -n "$$CERT_GET_PUT_DNS_TOKEN" ]] || { echo "CERT_GET_PUT_DNS_TOKEN has no value." >&2; exit 1; }
	@echo "The DNS token can be read."

# Reads only cert.pem files: names and dates, never a key.
certificates-store:
	@python3 scripts/certificates_store.py "$(CERTIFICATES_STORE)"

# Read-only: every installed and served certificate of the list.
certificates-check: certificates-collection ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/certificates-check.yml $(CERTIFICATES_ONLY_ARGS)

# Recovery copies as Git bundles (docs/specifications/bootstrap-order-specification.md#recovery-copies).
# The folder must be new or empty, and outside every checkout or ignored by Git.
BUNDLE_DIR ?= recovery-bundles
.PHONY: recovery-bundles recovery-bundles-check
recovery-bundles:
	python3 scripts/recovery-bundles create "$(BUNDLE_DIR)"

recovery-bundles-check:
	python3 scripts/recovery-bundles check "$(BUNDLE_DIR)"

# The hosts Claude Code sessions run on (metadata/config/private/agent-hosts.yaml);
# docs/runbooks/converge-agent-host.md. Tier 3 (live host); sandbox guests use
# `make sandbox-converge` with the same playbooks.
.PHONY: agent-host-converge
agent-host-converge: ansible-keys-prepare
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-agent-host.yml \
		$(limit_args) $(AGENT_HOST_MAIN_ARGS) $(ANSIBLE_CHECK_ARGS)

# Tier 1: each host's session status, which its own timer writes, read as agent-ro
# with pinned host keys (scripts/agent-host-status). Changes nothing.
.PHONY: agent-host-status
agent-host-status: venv
	$(PYTHON) scripts/agent-host-status $(LIMIT)

# Asks each image's own registry, without a login (scripts/pinned_images.py). Changes nothing; fails when one is newer.
.PHONY: pinned-images
pinned-images: venv
	@$(PYTHON) scripts/pinned_images.py

# Tier 1: whether the platform is there that a bootstrap builds on, asked as agent-ro with
# pinned host keys (scripts/platform_preflight.py). Changes nothing.
.PHONY: preflight
preflight: venv
	@$(PYTHON) scripts/platform_preflight.py $(PREFLIGHT_ARGS)

# The operator's: one agent host's GitHub App key, which only root on that host can read.
# KEY_FILE lies in the gitignored secrets/runtime/, which the toolbox sees. A relative
# KEY_FILE means the configuration's main checkout, as in .env (checkout_paths.py key-path).
.PHONY: agent-github-key agent-github-key-remove agent-secrets-token
agent-github-key: ansible-keys-prepare
	@[[ -n "$(AGENT_VM)" && -n "$(KEY_FILE)" ]] || { echo "Usage: make agent-github-key AGENT_VM=NAME KEY_FILE=secrets/runtime/FILE.pem" >&2; exit 1; }
	key_file="$$(python3 scripts/checkout_paths.py key-path '$(KEY_FILE)' '$(WORKDIR)')" && \
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/install-github-app-key.yml --limit "$(AGENT_VM)" -e github_key_file="$$key_file"

agent-github-key-remove: ansible-keys-prepare
	@[[ -n "$(AGENT_VM)" ]] || { echo "Usage: make agent-github-key-remove AGENT_VM=NAME" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/install-github-app-key.yml --limit "$(AGENT_VM)" -e github_key_action=remove

# The operator's: one agent host's Bitwarden token, at a hidden prompt; agents never handle it.
agent-secrets-token: ansible-keys-prepare
	@[[ -n "$(AGENT_VM)" ]] || { echo "Usage: make agent-secrets-token AGENT_VM=NAME" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/install-agent-secrets-token.yml --limit "$(AGENT_VM)"

# The coordinator's GitHub App (scripts/coordinator_github.py). Only these two read
# its key, from the key folder. gh and Git in the coordinator's sessions call
# coordinator-github-token through the toolbox when the token runs out.
.PHONY: coordinator-github-token coordinator-github-check
coordinator-github-token:
	python3 scripts/coordinator_github.py mint

coordinator-github-check:
	python3 scripts/coordinator_github.py check

# The whole way of a command's own token once, reading only: made for one repository,
# used by gh, revoked (docs/specifications/access-specification.md#github-from-the-toolbox).
.PHONY: command-token-check github-fetch github-update pins-pr
command-token-check:
	@[[ -n "$(REPOSITORY)" ]] || { echo "Usage: make command-token-check REPOSITORY=NAME" >&2; exit 1; }
	@python3 scripts/command_token.py check "$(REPOSITORY)"

# The operator's GitHub steps in the toolbox (scripts/github_steps.py): GitHub's main of both
# checkouts, bringing them forward to it, and a held PR for changed pins.
github-fetch:
	@python3 scripts/github_steps.py fetch

github-update:
	@python3 scripts/github_steps.py update

pins-pr:
	@python3 scripts/github_steps.py pins

agent-access-seed:
	bash scripts/seed-agent-root-key.sh --key "$(AGENT_RW_SSH_PRIVATE_KEY_FILE)" --jump "$(AGENT_ACCESS_JUMP)" \
		--known-hosts "$(AGENT_KNOWN_HOSTS)" \
		--jump-address "$(AGENT_ACCESS_JUMP_ADDRESS)" $(foreach h,$(AGENT_ACCESS_SEED_HOSTS),--host $(h))

agent-access-unseed:
	bash scripts/seed-agent-root-key.sh --remove --key "$(AGENT_RW_SSH_PRIVATE_KEY_FILE)" --jump "$(AGENT_ACCESS_JUMP)" \
		--known-hosts "$(AGENT_KNOWN_HOSTS)" \
		--jump-address "$(AGENT_ACCESS_JUMP_ADDRESS)" $(foreach h,$(AGENT_ACCESS_SEED_HOSTS),--host $(h))

agent-access-bootstrap:
	@$(PINNED_KEYS_THERE)
	$(AGENT_RW_PUBLIC_KEY_ENV) AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/bootstrap-agent-access.yml \
		--limit "$(or $(LIMIT),proxmox)" -e agent_access_connect_user=$(AGENT_ACCESS_CONNECT_USER) \
		-e agent_sudo_hours=$(AGENT_SUDO_HOURS) $(AGENT_ACCESS_ARGS)

# Only the agent accounts, on running VMs, as Ansible's login: for a VM built
# before its converge created them, and for a key change. Tier 3; the Proxmox
# nodes use agent-access-bootstrap.
agent-access-converge: ansible-keys-prepare
	@[[ -n "$(AGENT_ACCESS_HOSTS)" ]] || { echo "Usage: make agent-access-converge AGENT_ACCESS_HOSTS='infra01 infra02' [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-base.yml \
		--tags agent_accounts --limit "$(subst $(subst ,, ),$(comma),$(strip $(AGENT_ACCESS_HOSTS)))" -e base_serial=1 $(ANSIBLE_CHECK_ARGS)

# An operator's sudo password on hosts that already have the account, at a hidden prompt;
# stored nowhere else, so it is set again after a rebuild. The operator's own; Tier 3.
.PHONY: operator-password
operator-password: ansible-keys-prepare
	@[[ -n "$(OPERATOR)" && -n "$(OPERATOR_HOSTS)" ]] || { echo "Usage: make operator-password OPERATOR=NAME OPERATOR_HOSTS='infra01 infra02'" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/set-operator-password.yml \
		-e "operator_hosts=$(subst $(subst ,, ),$(comma),$(strip $(OPERATOR_HOSTS)))" -e "operator_name=$(OPERATOR)"

# Only the operators' accounts, on running hosts, as agent-access-converge does for the
# agents: for a change of the list without a whole converge. Tier 3.
.PHONY: operators-converge
operators-converge: ansible-keys-prepare
	@[[ -n "$(OPERATOR_HOSTS)" ]] || { echo "Usage: make operators-converge OPERATOR_HOSTS='infra01 infra02' [ANSIBLE_CHECK=1]" >&2; exit 1; }
	$(PINNED_PLAYBOOK) $(ANSIBLE_PLAYBOOK_DIR)/converge-base.yml \
		--tags local_users --limit "$(subst $(subst ,, ),$(comma),$(strip $(OPERATOR_HOSTS)))" -e base_serial=1 $(ANSIBLE_CHECK_ARGS)

# Time-limited agent-rw sudo (Tier 3, each run approved): over the operator's
# own login on the Proxmox nodes and the jump host, so a lapsed grant never
# blocks its own renewal, and through Ansible on VMs. HOURS counts only on the
# command line, never from the environment. In the toolbox it asks for root's password
# on a node; on the operator's machine it hands the VMs to the toolbox, where this
# prepares Ansible's key.
AGENT_SUDO_FLAGS = --hosts "$(AGENT_SUDO_HOSTS)" $(if $(AGENT_SUDO_OPERATOR),--operator "$(AGENT_SUDO_OPERATOR)") \
	$(if $(AGENT_SUDO_VIA),--via "$(AGENT_SUDO_VIA)") $(if $(DRY_RUN),--dry-run)
AGENT_SUDO_PREREQUISITES = $(if $(filter 1,$(GRUMPYLAB_TOOLBOX)),ansible-keys-prepare)

agent-access-sudo-grant: $(AGENT_SUDO_PREREQUISITES)
	python3 scripts/agent-access-sudo grant $(AGENT_SUDO_FLAGS) --hours "$(if $(filter command,$(origin HOURS)),$(HOURS))"

agent-access-sudo-revoke: $(AGENT_SUDO_PREREQUISITES)
	python3 scripts/agent-access-sudo revoke $(AGENT_SUDO_FLAGS)

# When each host's grant ends: a Tier 1 read as agent-ro.
agent-access-sudo-report:
	python3 scripts/agent-access-sudo report --hosts "$(AGENT_SUDO_HOSTS)"

template-refresh: venv
	$(PYTHON) scripts/pve-template refresh $(TEMPLATE_FLAGS)

# Read-only preview of template-promote (named so it does not match the
# template-promote approval rule).
template-pending: venv
	$(PYTHON) scripts/pve-template promote --dry-run $(TEMPLATE_FLAGS)

template-rollback: venv
	$(PYTHON) scripts/pve-template rollback $(TEMPLATE_FLAGS)

template-plan: venv
	$(PYTHON) scripts/pve-template plan $(TEMPLATE_FLAGS)

template-build: venv
	$(PYTHON) scripts/pve-template build $(TEMPLATE_FLAGS)

template-test: venv
	$(PYTHON) scripts/pve-template test $(TEMPLATE_FLAGS)

template-promote: venv
	$(PYTHON) scripts/pve-template promote $(TEMPLATE_FLAGS)

# Whether a vendor has a newer long-term release than the image catalog; reads their sites only.
.PHONY: linux-releases
linux-releases: venv
	@$(PYTHON) scripts/linux_versions.py releases

template-prune: venv
	$(PYTHON) scripts/pve-template prune $(TEMPLATE_FLAGS)

template-list: venv
	$(PYTHON) scripts/pve-template list $(TEMPLATE_FLAGS)

# Replicated targets (those with a source): copy the source's current
# template by dump and restore; the source comes from proxmox-templates.yaml.
template-replicate: venv
	$(PYTHON) scripts/pve-template replicate $(TEMPLATE_FLAGS)

# TLS is verified unless LDAP_IDS_TLS=--no-verify-tls, which an installation sets in its
# make-defaults.mk only while its directory's certificate can't be verified.
LDAP_IDS_TLS ?=

ldap-ids-plan: venv
	$(PYTHON) scripts/ldap-ids plan $(LDAP_IDS_TLS)

ldap-ids-apply: venv
	$(PYTHON) scripts/ldap-ids apply $(LDAP_IDS_TLS) $(LDAP_IDS_ARGS)

# One group of the directory and its members. "plan" reads only; "set" asks at the terminal (Tier 3).
.PHONY: ldap-group
ldap-group: venv
	@[[ -n "$(LDAP_GROUP_ARGS)" ]] || { echo "Usage: make ldap-group LDAP_GROUP_ARGS='plan|set NAME --gid N --member LOGIN [--member LOGIN]'" >&2; exit 1; }
	@$(PYTHON) scripts/ldap_group.py $(LDAP_GROUP_ARGS)

# After a rebuild: the key is read through the guest agent, then pinned on a branch of the
# configuration, with a held PR. The operator runs it in the toolbox, an agent on its host.
host-key-repin:
	@[[ -n "$(REPIN_HOST)" ]] || { echo "Usage: make host-key-repin REPIN_HOST=HOST [REPIN_ARGS='--node NODE --dry-run'] (see scripts/host-key-repin --help)" >&2; exit 1; }
	python3 scripts/host-key-repin $(REPIN_HOST) $(REPIN_ARGS)

automation-host-key:
	@[[ -n "$(AUTOMATION_HOST)" ]] || { echo "Usage: make automation-host-key AUTOMATION_HOST=HOST [AUTOMATION_KEY_ARGS=--dry-run] (see scripts/automation-host-key --help)" >&2; exit 1; }
	python3 scripts/automation-host-key $(AUTOMATION_HOST) $(AUTOMATION_KEY_ARGS)

# Its first part: reads the host's two public keys as agent-ro (Tier 1) and prints JSON.
automation-host-key-read: venv
	@[[ -n "$(AUTOMATION_HOST)" ]] || { echo "Usage: make automation-host-key-read AUTOMATION_HOST=HOST" >&2; exit 1; }
	@$(PYTHON) scripts/automation_host_key_read.py $(AUTOMATION_HOST)

pve-host-key: venv
	@[[ -n "$(HOST_KEY_ARGS)" ]] || { echo "Usage: make pve-host-key HOST_KEY_ARGS='HOST [--write]' (see scripts/pve-host-key --help)" >&2; exit 1; }
	$(PYTHON) scripts/pve-host-key $(HOST_KEY_ARGS)

# Tier 1 Proxmox reads: one API GET as the node's agent-ro token (PVEAuditor).
pve-read: venv
	@[[ -n "$(PVE_READ_ARGS)" ]] || { echo "Usage: make pve-read PVE_READ_ARGS='NODE /api/path [--param K=V]' (see scripts/pve-read --help)" >&2; exit 1; }
	$(PYTHON) scripts/pve-read $(PVE_READ_ARGS)

# Tier 1: where a secret stands in the notes of a VM, a container or a node; never the value.
.PHONY: pve-notes-check
pve-notes-check: venv
	@$(PYTHON) scripts/pve-notes-check $(PVE_NOTES_NODES)

# Tier 1: the backup jobs against the configuration, and the age of every VM's newest backup. A finding fails it.
.PHONY: pve-backup-check
pve-backup-check: venv
	@$(PYTHON) scripts/pve-backup-check $(PVE_BACKUP_NODES)

# The first login on a freshly installed node, as root with its password: the agent
# accounts, the access model and the pins, with no jump host. The operator's, in a terminal.
.PHONY: node-first-login
node-first-login:
	@[[ -n "$(NODE)" ]] || { echo "Usage: make node-first-login NODE=node01 [AGENT_SUDO_HOURS=8]" >&2; exit 1; }
	@$(AGENT_RW_PUBLIC_KEY_ENV) AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	python3 scripts/node-first-login "$(NODE)" --inventory "$(abspath $(PRIVATE_INVENTORY))" --sudo-hours "$(AGENT_SUDO_HOURS)"

proxmox-access-bootstrap:
	@[[ -n "$(LIMIT)" ]] || { echo "Usage: make proxmox-access-bootstrap LIMIT=NODE[,NODE] [ANSIBLE_CHECK=1]" >&2; exit 1; }
	@$(PINNED_KEYS_THERE)
	AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/bootstrap-proxmox-access.yml \
		--limit "$(LIMIT)" $(ANSIBLE_CHECK_ARGS)

# SANDBOX_ARGS goes to scripts/sandbox through the environment as literal text,
# so neither make nor a local shell expands it; in `sandbox-exec`, everything
# after ` -- ` is read by the guest's shell only.
SANDBOX_TARGETS := list gc firewall ssh-config host-check reset host-key baseline create extend destroy converge up down exec copy
$(SANDBOX_TARGETS:%=sandbox-%): export SANDBOX_ARGV := $(value SANDBOX_ARGS)

sandbox-list sandbox-gc sandbox-ssh-config sandbox-host-check sandbox-reset sandbox-host-key sandbox-baseline: venv
	@$(PYTHON) scripts/sandbox args-from-env $(patsubst sandbox-%,%,$@)

sandbox-create sandbox-extend sandbox-destroy: venv
	@[[ -n "$$SANDBOX_ARGV" ]] || { echo "Usage: make $@ SANDBOX_ARGS='...' (see scripts/sandbox --help)" >&2; exit 1; }
	@$(AGENT_RW_PUBLIC_KEY_ENV) $(PYTHON) scripts/sandbox args-from-env $(patsubst sandbox-%,%,$@)

# Tier 2: one playbook against one sandbox guest (sbx-* in the generated SSH
# config, address inside the nested NAT subnet); scripts/sandbox refuses the rest.
sandbox-converge: venv
	@[[ -n "$$SANDBOX_ARGV" ]] || { echo "Usage: make sandbox-converge SANDBOX_ARGS='sbx-NAME PLAYBOOK [--check] [--group G] [-e VARS]'" >&2; exit 1; }
	@$(PYTHON) scripts/sandbox args-from-env converge

# Tier 2, unattended: one session's guest from start to end.
sandbox-up: venv
	@$(AGENT_RW_PUBLIC_KEY_ENV) $(PYTHON) scripts/sandbox args-from-env up

# The test firewall's template and its test (technical specification, Sandbox firewall).
sandbox-firewall: venv
	@[[ -n "$$SANDBOX_ARGV" ]] || { echo "Usage: make sandbox-firewall SANDBOX_ARGS='build [--replace]|test [--script FILE [--pair]]'" >&2; exit 1; }
	@$(AGENT_RW_PUBLIC_KEY_ENV) $(PYTHON) scripts/sandbox args-from-env firewall

sandbox-down sandbox-exec sandbox-copy: venv
	@$(PYTHON) scripts/sandbox args-from-env $(patsubst sandbox-%,%,$@)

sandbox-host-init:
	$(PYTHON) scripts/sandbox-host-tf init

sandbox-host-plan: venv
	$(AGENT_RW_PUBLIC_KEY_ENV) $(PYTHON) scripts/sandbox-host-tf plan $(if $(SANDBOX_HOST_REBUILD),--rebuild)

sandbox-host-apply: venv
	$(AGENT_RW_PUBLIC_KEY_ENV) $(PYTHON) scripts/sandbox-host-tf apply $(if $(SANDBOX_HOST_REBUILD),--rebuild)

# The rebuild's steps in order, in the main checkout on the host, not in the
# toolbox. It stops at the operator's steps unless it runs in a terminal.
SANDBOX_REBUILD_FROM ?=
sandbox-host-rebuild:
	@python3 scripts/sandbox-rebuild $(if $(SANDBOX_REBUILD_FROM),--from "$(SANDBOX_REBUILD_FROM)")

# Updates and reboots the sandbox host; docs/runbooks/test-proxmox-patches.md.
sandbox-host-patch-test: venv
	@$(AGENT_RW_PUBLIC_KEY_ENV) AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	$(PYTHON) scripts/sandbox-patch-trial $(PATCH_TEST_ARGS)

sandbox-host-converge:
	@$(PINNED_KEYS_THERE)
	$(AGENT_RW_PUBLIC_KEY_ENV) AGENT_RW_SSH_PRIVATE_KEY_FILE="$(abspath $(AGENT_RW_SSH_PRIVATE_KEY_FILE))" \
	ansible-playbook -i $(PRIVATE_INVENTORY) $(ANSIBLE_PLAYBOOK_DIR)/converge-sandbox-host.yml \
		$(if $(SANDBOX_CONNECT_USER),-e sandbox_connect_user=$(SANDBOX_CONNECT_USER)) \
		$(if $(SANDBOX_NEW_TOKEN),-e proxmox_access_stored_secrets=false) \
		-e agent_sudo_hours=$(AGENT_SUDO_HOURS) $(ANSIBLE_CHECK_ARGS)

# The toolbox itself. scripts/toolbox-up does the work, in plain sh, so that a workstation
# without make or python3 can run it too; it mounts the configuration that make found.
TOOLBOX_UP = TOOLBOX_ENV_FILE="$(ROOT_ENV_FILE)" scripts/toolbox-up

bootstrap-preflight:
	@$(TOOLBOX_UP) preflight

bootstrap-machine-up:
	@$(TOOLBOX_UP) ready

bootstrap-env-init:
	@$(TOOLBOX_UP) env-init

bootstrap-compose-up bootstrap-quickstart:
	@$(TOOLBOX_UP)

bootstrap-recreate:
	@$(TOOLBOX_UP) recreate

tb:
	@[[ -n "$(CMD)" ]] || { echo "Usage: make tb CMD='<command>'" >&2; exit 1; }
	@scripts/toolbox $(CMD)

# The unit tests, one module per CPU (tests/run.py). TEST_PART=2/3 runs the second of three parts, for three machines side by side.
TEST_PART ?= 1/1
test:
	python3 tests/run.py --part "$(TEST_PART)"

# All playbooks in one Ansible start; an error names its playbook.
# The certificates playbooks import the collection's, so it must be there, also
# for the tests that syntax-check every playbook. In check and check-fast the
# parts share one install, which runs before any of them.
test test-changed ansible-syntax ansible-lint: certificates-collection
ansible-syntax:
	@ansible-playbook -i $(PRIVATE_INVENTORY) --syntax-check $(ANSIBLE_PLAYBOOK_DIR)/*.yml >/dev/null
	@echo "syntax ok: $(words $(wildcard $(ANSIBLE_PLAYBOOK_DIR)/*.yml)) playbooks in $(ANSIBLE_PLAYBOOK_DIR)"

ansible-lint:
	cd orchestration/ansible && ansible-lint --offline playbooks roles

yaml-lint:
	yamllint .

# The identity rules on this branch's own commits, against origin/main
# (docs/specifications/ai-pdlc-specification.md#identity): here as well as in CI, which skips drafts.
# Git only: no network and no token.
identity-check:
	python3 scripts/commit_identity.py

secret-scan:
	@python3 scripts/secret_scan.py

# No value of an installation in the public core (docs/specifications/data-specification.md#publication).
# The values come from the installation's configuration at run time: without a real one in
# GRUMPYLAB_CONFIG_DIR this fails. Only as a part of make check, check-fast and config-check
# may it be an example (PUBLICATION_FLAGS); it then still refuses a configuration's files. It
# names places and kinds, never a value. PUBLICATION_ARGS: only these files, such as a PR's text.
publication-check:
	python3 scripts/publication_check.py check --config-dir "$(GRUMPYLAB_CONFIG_DIR)" $(PUBLICATION_FLAGS) $(PUBLICATION_ARGS)

# The same with the values: for the screen only.
publication-list:
	python3 scripts/publication_check.py list --config-dir "$(GRUMPYLAB_CONFIG_DIR)" $(PUBLICATION_ARGS)

# The core's documents name an invented lab (docs/example-lab.yaml). This lab's
# configuration says which of its machines each example name stands for; the
# page is generated from it, and the check fails while the two differ.
EXAMPLE_NAMES_CONFIG ?= metadata/config/private/example-names.yaml

example-names:
	python3 scripts/example_names.py write $(EXAMPLE_NAMES_CONFIG)

example-names-check:
	python3 scripts/example_names.py check docs/example-lab.yaml
ifeq ($(OWN_CONFIGURATION),no)
	@echo "example-names-check: $(EXAMPLE_NAMES_CONFIG) skipped in a core without a configuration of its own."
else
	python3 scripts/example_names.py check $(EXAMPLE_NAMES_CONFIG)
endif

# The next tickets to pull (docs/specifications/work-priority-specification.md). Reads the GitHub Project through
# gh, so it runs on the host: WORK_ARGS='--who agent --limit 5 --json' or '--ticket REPO#N'.
work-next: venv
	@$(PYTHON) scripts/work_next.py $(WORK_ARGS)

# Compare the GitHub setup recorded in metadata/config/private/github.yaml with GitHub
# (docs/specifications/technical-specification.md#the-github-organization). Read-only.
github-check: venv
	@$(PYTHON) scripts/github_check.py

# Claim, block or release one ticket (docs/specifications/work-priority-specification.md#pulling-a-ticket). These, work-priority
# and work-file are the only commands that write to the Project. On the host too. The texts go through
# the environment as they are, like SANDBOX_ARGS.
.PHONY: work-claim work-block work-release
work-claim work-block work-release: export WORK_TICKET := $(value TICKET)
work-claim work-block work-release: export WORK_NEED := $(value NEED)
work-claim work-block work-release: export WORK_NEED_FILE := $(value NEED_FILE)
work-claim work-block work-release: export WORK_FOR := $(value FOR)
work-claim work-block work-release: export WORK_BY := $(value BY)
work-claim work-block work-release: export WORK_BRANCH := $(value BRANCH)
work-claim work-block work-release: export WORK_NOTE := $(value NOTE)
work-claim work-block work-release: export WORK_NOTE_FILE := $(value NOTE_FILE)
work-claim work-block work-release: export WORK_OPERATOR := $(value OPERATOR)
work-claim work-block work-release: venv
	@$(PYTHON) scripts/work_ticket.py $(patsubst work-%,%,$@)

# Another level for an open ticket, with the reason on it (docs/specifications/work-priority-specification.md#changing-a-level). On the host.
.PHONY: work-priority
work-priority: export WORK_TICKET := $(value TICKET)
work-priority: export WORK_PRIORITY := $(value PRIORITY)
work-priority: export WORK_NOTE := $(value NOTE)
work-priority: export WORK_NOTE_FILE := $(value NOTE_FILE)
work-priority: export WORK_OPERATOR := $(value OPERATOR)
work-priority: venv
	@$(PYTHON) scripts/work_ticket.py priority

# A new ticket, complete: the issue, its item in the Project with Status, Priority and Who,
# and the tickets it waits for (docs/specifications/work-priority-specification.md#filing-a-ticket). On the host.
.PHONY: work-file
work-file: export WORK_REPO := $(value REPO)
work-file: export WORK_TITLE := $(value TITLE)
work-file: export WORK_BODY_FILE := $(value BODY_FILE)
work-file: export WORK_PRIORITY := $(value PRIORITY)
work-file: export WORK_WHO := $(value WHO)
work-file: export WORK_BY := $(value BY)
work-file: export WORK_OPERATOR := $(value OPERATOR)
work-file: venv
	@$(PYTHON) scripts/work_ticket.py file

# The full gate (docs/specifications/technical-specification.md#validation-gates). tf-check first, alone,
# since some tests use the same Terraform roots; then the other parts side by side,
# each part's output printed whole when it ends, and every part run even if one fails.
CHECK_OTHERS := ansible-syntax ansible-lint yaml-lint secret-scan identity-check publication-check example-names-check
CHECK_PARTS := test $(CHECK_OTHERS)
check: tf-check
	@$(MAKE) --no-print-directory -j$(words $(CHECK_PARTS)) --keep-going --output-sync=target PUBLICATION_FLAGS=--allow-example $(CHECK_PARTS)
	@echo "All local validation gates passed."

# For CI, where other machines run the tests in parts (make check CHECK_PARTS=test TEST_PART=1/3).
.PHONY: check-without-tests
check-without-tests:
	@$(MAKE) --no-print-directory check CHECK_PARTS="$(CHECK_OTHERS)"

# While working: the parts that take seconds, and the tests related to what changed
# since origin/main, slow modules left out (tests/run.py --changed --skip-slow).
# Not a gate: `make check` runs before every push.
CHECK_FAST_PARTS := tf-check ansible-syntax yaml-lint secret-scan identity-check publication-check example-names-check test-changed
check-fast:
	@$(MAKE) --no-print-directory -j$(words $(CHECK_FAST_PARTS)) --keep-going --output-sync=target PUBLICATION_FLAGS=--allow-example $(CHECK_FAST_PARTS)
	@echo "Quick checks passed. Before a push: make check."

test-changed:
	python3 tests/run.py --changed --skip-slow

bootstrap-order:
	@cat docs/specifications/bootstrap-order-specification.md

# BWS_PROMPT=KEY pushes only that key, typed in at a hidden prompt.
bws-push: venv
	$(PYTHON) scripts/push-secrets-manager.py --env-file $(ROOT_ENV_FILE) $(if $(BWS_PROMPT),--prompt "$(BWS_PROMPT)")

bws-push-force: venv
	$(PYTHON) scripts/push-secrets-manager.py --env-file $(ROOT_ENV_FILE) --force

# Operator changes to the root .env: backup first, names only, hidden token
# prompt, safe to re-run (docs/specifications/access-specification.md#secrets-manager-integration).
env-set: venv
	@[[ -n "$(ENV_SET_ARGS)" ]] || { echo "Usage: make env-set ENV_SET_ARGS='[--dry-run] from-token|rename|fill|push|agent-keys|ansible-key ...' (see scripts/env-set --help)" >&2; exit 1; }
	$(PYTHON) scripts/env-set --env-file "$(GRUMPYLAB_ENV_FILE)" $(ENV_SET_ARGS)

# The operator's, in a terminal: where each declared secret would come from, without
# any value; Secrets Manager is only asked which keys exist (core#118). It refuses
# without a terminal, so agents don't run it: it reads .env.
secrets-check: venv
	@GRUMPYLAB_ENV_FILE="$(GRUMPYLAB_ENV_FILE)" $(PYTHON) scripts/secrets_check.py

dns-install: venv
	@echo "Python dependencies ready ($(PYTHON))"

# The configuration tree against the core's layout list (metadata/configuration-layout.tsv):
# a required path missing, or a file the list doesn't know, is refused.
# The layout, then the tests that check an installation's own values (tests/configuration.py):
# they run on the configuration checked and must all run there; an example skips them.
# Between them, the scan of this core for the installation's values.
# Last, the agent keys due within 14 days: a warning that never fails the check,
# silent on an example.
config-check:
	python3 scripts/config_check.py
	python3 scripts/settings_files.py check
	python3 scripts/operators_config.py
	python3 scripts/ansible_login_keys.py
	python3 scripts/address_plan.py
	python3 scripts/pod_layout_config.py
	python3 scripts/storage_config.py
	python3 scripts/bootstrap_levels.py
	python3 scripts/agent_access_config.py check
	python3 scripts/publication_check.py check --allow-example --config-dir "$(GRUMPYLAB_CONFIG_DIR)"
	python3 tests/configuration.py real-checks
	@python3 scripts/agent-key-expiry

config-validate: dns-install
	$(PYTHON) scripts/validate-config.py

dns-validate: config-validate
	./scripts/octodns validate $(DNS_CONFIG)

dns-plan: dns-validate
	./scripts/octodns plan $(DNS_CONFIG)

# DNS_CHECKSUM: what dns-plan printed; another plan than that one is refused.
dns-apply dns-force: export DNS_CHECKSUM := $(value DNS_CHECKSUM)
dns-apply: dns-validate
	./scripts/octodns apply $(DNS_CONFIG) --checksum "$$DNS_CHECKSUM"

dns-force: dns-validate
	./scripts/octodns force $(DNS_CONFIG) --checksum "$$DNS_CHECKSUM"

dns-migrate: dns-install
	./scripts/dns-migrate.sh $(DNS_CONFIG) $(CONFIG_DIR)/services/dns/zones

ifeq ($(GRUMPYLAB_TOOLBOX),1)
.PHONY: venv show-venv clean-venv
venv:
	@$(PYTHON) -c "import yaml, dns, natsort, octodns, octodns_cloudflare, octodns_bind, bitwarden_sdk" || \
		{ echo "The toolbox image lacks Python dependencies; run make bootstrap-recreate" >&2; exit 1; }

show-venv:
	@$(PYTHON) -V
	@echo "venv: none (the toolbox uses the image's Python)"

clean-venv:
	@echo "No venv in the toolbox; the workspace .venv belongs to the host and is left alone."
else
include Makefile.venv
endif

SHELL := $(dir $(abspath $(firstword $(MAKEFILE_LIST))))scripts/make-env-shell
