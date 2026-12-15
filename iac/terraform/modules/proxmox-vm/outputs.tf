output "vm_id" {
  description = "Provisioned VMID"
  value       = proxmox_virtual_environment_vm.vm.vm_id
}

output "template_vm_id" {
  description = "VMID of the template this VM was cloned from (kept in state; clone changes are ignored)"
  value       = proxmox_virtual_environment_vm.vm.clone[0].vm_id
}

output "current_template_vm_id" {
  description = "VMID of the image's current template; differs from template_vm_id after a promotion until the VM is replaced"
  value       = local.template_vm_id
}

output "vm_name" {
  description = "Provisioned VM name"
  value       = proxmox_virtual_environment_vm.vm.name
}

output "ipv4_address" {
  description = "Configured IPv4 address"
  value       = var.ipv4_address
}