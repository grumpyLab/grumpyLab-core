terraform {
  required_version = ">= 1.17.2"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.123.1"
    }
  }
}

locals {
  repo        = "${path.module}/../../../.."
  core        = "${path.module}/${var.core_dir}"
  tf_private  = yamldecode(file("${local.repo}/metadata/config/private/terraform-private.yaml"))
  access      = yamldecode(file("${local.repo}/metadata/config/private/proxmox-access.yaml"))
  hypervisors = yamldecode(file("${local.repo}/hosts/hypervisors/proxmox-standalone-nodes.yaml"))

  provider_node = local.tf_private.provider_node
  hypervisor    = one([for h in local.hypervisors.hypervisors : h if h.name == local.provider_node])
  identity      = local.access.pve_access_targets[local.provider_node].identities[local.tf_private.identity]
}

provider "proxmox" {
  endpoint  = trimsuffix(local.hypervisor.api_url, "api2/json")
  api_token = "${local.identity.user}!${local.identity.token}=${var.proxmox_api_token_secret}"
  insecure  = false
}
