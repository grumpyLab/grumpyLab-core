variable "core_dir" {
  description = "The core checkout relative to this root (TF_VAR_core_dir, from scripts/checkout_paths.py core-dir-from)."
  type        = string
  const       = true
  validation {
    condition     = startswith(var.core_dir, "../")
    error_message = "core_dir must be the core checkout relative to this root, starting with ../; run Terraform through make or scripts/private-tf."
  }
}

variable "proxmox_api_token_secret" {
  description = "Secret of the provider identity's token."
  type        = string
  sensitive   = true
}

variable "ssh_public_key" {
  description = "SSH public key for Ansible's login on the VMs."
  type        = string
  sensitive   = true
}
