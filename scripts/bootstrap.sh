#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF'
Bootstrap outline for grumpyLab:
1. Configure OPNsense networks and NAT
2. Validate the storage appliance's NFS exports
3. Prepare the Proxmox nodes
4. Initialize Terraform in iac/terraform/environments/private
5. Run orchestration/ansible bootstrap playbooks using metadata/inventory/private/hosts.yml
6. Bootstrap services/kubernetes via orchestration/argocd
7. Add orchestration/rundeck jobs for day-2 operations
EOF
