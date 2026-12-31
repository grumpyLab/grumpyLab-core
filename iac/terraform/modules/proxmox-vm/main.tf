terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.123.1"
    }
  }
}

# Templates are found by tags (docs/specifications/technical-specification.md#cloud-template-lifecycle):
# the one `current` template of the catalog image on this node. With
# cloud_init_login_from_template, it must also carry login-<cloud_init_user>:
# a template without it would give the keys to the image's own user.
data "proxmox_virtual_environment_vms" "template" {
  count     = var.template_vm_id == null ? 1 : 0
  node_name = var.node_name
  tags = concat(
    ["template", "current", "img-${lower(replace(var.template_image, "/[^a-zA-Z0-9_.+-]+/", "-"))}"],
    var.cloud_init_login_from_template ? ["login-${lower(var.cloud_init_user)}"] : [],
  )

  filter {
    name   = "template"
    values = ["true"]
  }
}

locals {
  # one() fails the plan if more than one template is tagged current. An unfinished copy has its source's tags, and a name that says so.
  template_vm_id = var.template_vm_id != null ? var.template_vm_id : one([
    for vm in data.proxmox_virtual_environment_vms.template[0].vms : vm.vm_id if !startswith(vm.name, "unfinished-")
  ])
}

resource "proxmox_virtual_environment_vm" "vm" {
  name        = var.vm_name
  vm_id       = var.vm_id
  node_name   = var.node_name
  description = var.description
  tags        = var.tags
  pool_id     = var.pool_id
  protection  = var.protection
  on_boot     = var.on_boot

  clone {
    vm_id   = local.template_vm_id
    full    = true
    retries = 3
  }

  cpu {
    cores = var.cores
    type  = var.cpu_type
  }

  memory {
    dedicated = var.memory_mb
    floating  = var.memory_min_mb
  }

  disk {
    datastore_id = var.datastore_id
    interface    = "scsi0"
    size         = var.disk_size
    discard      = "on"
    file_format  = "raw"
  }

  network_device {
    bridge   = var.bridge
    model    = "virtio"
    firewall = var.firewall
  }

  # Further cards, in order, each on its own network and without a gateway: the
  # first card's gateway stays the only default route.
  dynamic "network_device" {
    for_each = var.extra_networks
    content {
      bridge   = network_device.value.bridge
      model    = "virtio"
      firewall = var.firewall
    }
  }

  initialization {
    ip_config {
      ipv4 {
        address = var.ipv4_address
        gateway = var.ipv4_gateway
      }
    }

    # One per further card, in the same order as the cards.
    dynamic "ip_config" {
      for_each = var.extra_networks
      content {
        ipv4 {
          address = ip_config.value.ipv4_address
        }
      }
    }

    # From a template with the login baked in, only the keys: they go to
    # cloud-init's default user, which is that login.
    user_account {
      username = var.cloud_init_login_from_template ? null : var.cloud_init_user
      keys     = [var.ssh_public_key]
    }

    dns {
      servers = var.dns_servers
      domain  = var.search_domain
    }
  }

  agent {
    enabled = true
  }

  serial_device {}

  lifecycle {
    # An explicit template_vm_id skips the tag lookup, so its login can't be checked.
    precondition {
      condition     = !var.cloud_init_login_from_template || (var.template_vm_id == null && local.template_vm_id != null)
      error_message = "cloud_init_login_from_template needs the image's current template tagged login-${var.cloud_init_user} (core#176) and no template_vm_id; refresh the templates or leave it false."
    }
    # The clone source matters only at creation. Promoting a new `current`
    # template must not replace running VMs; rebuild from a new template with
    # an explicit `terraform apply -replace`.
    ignore_changes = [
      initialization,
      clone,
    ]
  }
}