variable "core_dir" {
  description = "The core checkout relative to this root, whose iac/terraform/modules the module sources use. Set by scripts/sandbox-host-tf and make: TF_VAR_core_dir from scripts/checkout_paths.py core-dir-from (docs/specifications/technical-specification.md#terraform-roots-and-modules)."
  type        = string
  const       = true
  validation {
    condition     = startswith(var.core_dir, "../")
    error_message = "core_dir must be the core checkout relative to this root, starting with ../; run Terraform through make or scripts/sandbox-host-tf."
  }
}

variable "proxmox_api_token_secret" {
  description = "Secret of the terraform identity's token on the sandbox node (proxmox-access.yaml secret_env)"
  type        = string
  sensitive   = true
}

variable "bootstrap_ssh_public_key" {
  description = "Public key for the cloud-init bootstrap login (the agent-rw public key)"
  type        = string
}
