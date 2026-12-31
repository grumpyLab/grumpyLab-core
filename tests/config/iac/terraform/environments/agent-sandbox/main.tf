
terraform {
  required_version = ">= 1.17.2" # const variables in module sources; the toolbox's version

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.123.1"
    }
  }
}

locals {
  repo         = "${path.module}/../../../.."
  sandbox      = yamldecode(file("${local.repo}/metadata/config/private/agent-sandbox.yaml"))
  placement    = yamldecode(file("${local.repo}/metadata/config/private/proxmox-templates.yaml"))
  access       = yamldecode(file("${local.repo}/metadata/config/private/proxmox-access.yaml"))
  agent_access = yamldecode(file("${local.repo}/metadata/config/private/agent-access.yaml"))
  hypervisors  = yamldecode(file("${local.repo}/hosts/hypervisors/proxmox-standalone-nodes.yaml"))

  outer      = local.sandbox.outer
  target     = local.placement.targets[local.outer.target]
  hypervisor = one([for h in local.hypervisors.hypervisors : h if h.name == local.target.hypervisor])
  identity   = local.access.pve_access_targets[local.outer.target].identities.terraform

  endpoint      = trimsuffix(local.hypervisor.api_url, "api2/json")
  admin_sources = join(",", local.agent_access.agent_access_key_sources)
  firewall      = local.outer.firewall
}

provider "proxmox" {
  endpoint  = local.endpoint
  api_token = "${local.identity.user}!${local.identity.token}=${var.proxmox_api_token_secret}"
  insecure  = false
}

module "sandbox_host" {
  source = "${var.core_dir}/iac/terraform/modules/proxmox-vm"

  vm_name         = local.outer.name
  vm_id           = local.outer.vmid
  node_name       = local.hypervisor.name
  template_image  = local.outer.image
  pool_id         = local.outer.pool
  cpu_type        = "host"
  cores           = local.outer.sizing.cores
  memory_mb       = local.outer.sizing.memory_mib
  disk_size       = local.outer.sizing.disk_gib
  datastore_id    = local.outer.sizing.storage
  bridge          = local.outer.network.bridge
  firewall        = true
  ipv4_address    = local.outer.network.address
  ipv4_gateway    = local.outer.network.gateway
  dns_servers     = local.outer.network.dns_servers
  search_domain   = local.outer.network.search_domain
  cloud_init_user = local.outer.bootstrap_user
  ssh_public_key  = var.bootstrap_ssh_public_key
  on_boot         = false
  tags            = ["agent-sandbox", "nested-pve"]
  description     = "Agent sandbox host (nested Proxmox VE). Managed by iac/terraform/environments/agent-sandbox; see docs/runbooks/agent-sandbox.md."
}

resource "proxmox_virtual_environment_firewall_ipset" "blocked" {
  node_name = local.hypervisor.name
  vm_id     = module.sandbox_host.vm_id
  name      = "sandbox-blocked"
  comment   = "Destinations the sandbox host must not reach (agent-sandbox.yaml)"

  dynamic "cidr" {
    for_each = local.firewall.blocked_destinations
    content {
      name = cidr.value
    }
  }
}

resource "proxmox_virtual_environment_firewall_ipset" "ipfilter_net0" {
  node_name = local.hypervisor.name
  vm_id     = module.sandbox_host.vm_id
  name      = "ipfilter-net0"
  comment   = "Addresses net0 may send from (agent-sandbox.yaml)"

  cidr {
    name = split("/", local.outer.network.address)[0]
  }
}

resource "proxmox_virtual_environment_firewall_rules" "sandbox_host" {
  node_name = local.hypervisor.name
  vm_id     = module.sandbox_host.vm_id

  dynamic "rule" {
    for_each = local.firewall.inbound_tcp_ports
    content {
      type    = "in"
      action  = "ACCEPT"
      proto   = "tcp"
      dport   = tostring(rule.value)
      source  = local.admin_sources
      comment = "Management from the agent jump host"
    }
  }

  dynamic "rule" {
    for_each = ["udp", "tcp"]
    content {
      type    = "out"
      action  = "ACCEPT"
      proto   = rule.value
      dport   = "53"
      dest    = join(",", local.outer.network.dns_servers)
      comment = "DNS to configured resolvers"
    }
  }

  rule {
    type    = "out"
    action  = "DROP"
    dest    = "+${proxmox_virtual_environment_firewall_ipset.blocked.name}"
    comment = "No other private destinations"
  }

  dynamic "rule" {
    for_each = local.firewall.outbound_internet
    content {
      type    = "out"
      action  = "ACCEPT"
      proto   = rule.value.proto
      dport   = rule.value.dport
      comment = "Internet egress"
    }
  }
}

resource "proxmox_virtual_environment_firewall_options" "sandbox_host" {
  node_name     = local.hypervisor.name
  vm_id         = module.sandbox_host.vm_id
  enabled       = true
  input_policy  = local.firewall.input_policy
  output_policy = local.firewall.output_policy
  dhcp          = false
  ipfilter      = true
  macfilter     = true

  depends_on = [
    proxmox_virtual_environment_firewall_rules.sandbox_host,
    proxmox_virtual_environment_firewall_ipset.ipfilter_net0,
  ]
}

output "sandbox_host" {
  value = {
    name             = local.outer.name
    vm_id            = module.sandbox_host.vm_id
    template         = module.sandbox_host.template_vm_id
    current_template = module.sandbox_host.current_template_vm_id
    address          = local.outer.network.address
  }
}
