variable "vm_name" {
  description = "Virtual machine name"
  type        = string
}

variable "vm_id" {
  description = "Virtual machine ID"
  type        = number
}

variable "node_name" {
  description = "Proxmox node name"
  type        = string
}

variable "template_image" {
  description = "Catalog image id (metadata/virtual-machines/images/cloud-images.yaml); its `current` template on node_name is cloned"
  type        = string
  default     = null

  validation {
    condition     = var.template_image != null || var.template_vm_id != null
    error_message = "Set template_image (preferred) or template_vm_id."
  }
}

variable "template_vm_id" {
  description = "Explicit template VMID; overrides the tag lookup by template_image (exceptions only)"
  type        = number
  default     = null
}

variable "cpu_type" {
  description = "Processor type: the node's own, unless the VM's host data has an exception (docs/specifications/infrastructure-as-code-specification.md#where-a-value-comes-from). A change restarts a running VM"
  type        = string
  default     = "host"
  nullable    = false
}

variable "pool_id" {
  description = "Proxmox resource pool for the VM"
  type        = string
  default     = null
}

variable "protection" {
  description = "Set the Proxmox protection flag, which blocks removing the VM and its disks until the flag is cleared"
  type        = bool
  default     = false
  nullable    = false
}

variable "on_boot" {
  description = "Start the VM when its node starts"
  type        = bool
  default     = true
  nullable    = false
}

variable "firewall" {
  description = "Enable the Proxmox firewall on the VM's network device"
  type        = bool
  default     = false
}

variable "cloud_init_user" {
  description = "Cloud-init login user created with ssh_public_key (the installation's Ansible login)"
  type        = string
}

variable "cloud_init_login_from_template" {
  description = "The clone source carries cloud_init_user as cloud-init's default user (a template with a login- tag), so the VM gets no ciuser, whose `user:` string cloud-init reports as deprecated"
  type        = bool
  default     = false
  nullable    = false
}

variable "cores" {
  description = "Number of vCPU cores"
  type        = number
  default     = 2
}

variable "memory_mb" {
  description = "Dedicated (maximum) memory in MiB"
  type        = number
  default     = 2048
}

variable "memory_min_mb" {
  description = "Balloon minimum in MiB: below memory_mb the host balloons the VM between the two, equal to memory_mb is a fixed size with the balloon device, 0 is no balloon device"
  type        = number
  default     = 0
  nullable    = false

  validation {
    condition     = var.memory_min_mb >= 0 && var.memory_min_mb <= var.memory_mb
    error_message = "memory_min_mb must be between 0 and memory_mb."
  }
}

variable "disk_size" {
  description = "Disk size in GiB"
  type        = number
  default     = 32
}

variable "datastore_id" {
  description = "Proxmox datastore for VM disk"
  type        = string
  default     = "local-lvm"
}

variable "bridge" {
  description = "Proxmox network bridge"
  type        = string
}

variable "ipv4_address" {
  description = "IPv4 CIDR for cloud-init, or dhcp"
  type        = string
}

variable "ipv4_gateway" {
  description = "IPv4 gateway"
  type        = string
}

variable "extra_networks" {
  description = "Further network cards after the first, in order: each a bridge and an IPv4 CIDR, never a gateway"
  type = list(object({
    bridge       = string
    ipv4_address = string
  }))
  default = []

  validation {
    condition     = alltrue([for n in var.extra_networks : can(cidrhost(n.ipv4_address, 0))])
    error_message = "Each extra network needs ipv4_address as a CIDR, such as 192.0.2.10/24; DHCP is only for the first card."
  }
}

variable "dns_servers" {
  description = "DNS servers used by cloud-init"
  type        = list(string)
}

variable "search_domain" {
  description = "DNS search domain"
  type        = string
}

variable "ssh_public_key" {
  description = "SSH public key for the cloud-init login user"
  type        = string
  sensitive   = true
}

variable "tags" {
  description = "Optional VM tags"
  type        = list(string)
  default     = []
}

variable "description" {
  description = "Optional VM description"
  type        = string
  default     = ""
}