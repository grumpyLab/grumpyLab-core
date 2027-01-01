locals {
  segments        = yamldecode(file("${local.repo}/metadata/networks/segments.yaml")).network_segments
  cloud_init_user = yamldecode(file("${local.repo}/metadata/config/shared/defaults/hosts.yaml")).host_defaults.ansible_user
  domain          = yamldecode(file("${local.repo}/metadata/config/shared/defaults/services.yaml"))
  agent_vms       = { for vm in yamldecode(file("${local.repo}/hosts/agents/agent-vms.yaml")).agent_vms : vm.name => vm }
  size_classes    = yamldecode(file("${local.core}/metadata/virtual-machines/size-classes.yaml")).size_classes
  vm_nodes        = toset(["node01", "node02", "node03"])
}

module "agent_vm" {
  source          = "${var.core_dir}/iac/terraform/modules/proxmox-vm"
  for_each        = { for name, vm in local.agent_vms : name => vm if contains(local.vm_nodes, vm.node) }
  vm_name         = each.value.name
  vm_id           = each.value.vmid
  node_name       = each.value.node
  template_image  = each.value.template_image
  cores           = local.size_classes[each.value.size_class].cores
  cpu_type        = can(each.value.cpu_type) ? each.value.cpu_type.value : null
  memory_mb       = local.size_classes[each.value.size_class].memory_mb
  memory_min_mb   = local.size_classes[each.value.size_class].memory_min_mb
  disk_size       = local.size_classes[each.value.size_class].disk_size
  datastore_id    = each.value.datastore_id
  pool_id         = each.value.pool
  protection      = each.value.protection
  bridge          = "vmbr0"
  ipv4_address    = "${each.value.address}/${split("/", local.segments[each.value.segment].cidr)[1]}"
  ipv4_gateway    = cidrhost(local.segments[each.value.segment].cidr, 1)
  dns_servers     = []
  search_domain   = local.domain.defaults.private_domain
  cloud_init_user = local.cloud_init_user
  ssh_public_key  = var.ssh_public_key
  tags            = [each.value.segment, "agent"]
  description     = "Agent VM ${each.value.fqdn}"
}
