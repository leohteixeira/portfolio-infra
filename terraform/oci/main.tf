locals {
  compartment_id      = coalesce(var.compartment_ocid, var.tenancy_ocid)
  availability_domain = data.oci_identity_availability_domains.all.availability_domains[var.availability_domain_index].name
  # Consistent device path for the first attached block volume on Oracle platform images.
  data_device = "/dev/oracleoci/oraclevdb"
}

data "oci_identity_availability_domains" "all" {
  compartment_id = var.tenancy_ocid
}

data "oci_core_images" "ubuntu" {
  compartment_id           = local.compartment_id
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

# --- Network -------------------------------------------------------------------------------

resource "oci_core_vcn" "main" {
  compartment_id = local.compartment_id
  display_name   = "${var.name}-vcn"
  cidr_blocks    = ["10.0.0.0/16"]
  dns_label      = var.name
}

resource "oci_core_internet_gateway" "main" {
  compartment_id = local.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-igw"
}

resource "oci_core_route_table" "public" {
  compartment_id = local.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-public"

  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_internet_gateway.main.id
  }
}

resource "oci_core_security_list" "public" {
  compartment_id = local.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.name}-public"

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "all"
  }

  # Caddy is the only public listener.
  dynamic "ingress_security_rules" {
    for_each = [80, 443]
    content {
      source   = "0.0.0.0/0"
      protocol = "6"
      tcp_options {
        min = ingress_security_rules.value
        max = ingress_security_rules.value
      }
    }
  }

  dynamic "ingress_security_rules" {
    for_each = var.admin_cidrs
    content {
      source   = ingress_security_rules.value
      protocol = "6"
      tcp_options {
        min = 22
        max = 22
      }
    }
  }

  # Path MTU discovery.
  ingress_security_rules {
    source   = "0.0.0.0/0"
    protocol = "1"
    icmp_options {
      type = 3
      code = 4
    }
  }
}

resource "oci_core_subnet" "public" {
  compartment_id    = local.compartment_id
  vcn_id            = oci_core_vcn.main.id
  display_name      = "${var.name}-public"
  cidr_block        = "10.0.0.0/24"
  dns_label         = "public"
  route_table_id    = oci_core_route_table.public.id
  security_list_ids = [oci_core_security_list.public.id]
}

# --- Host ----------------------------------------------------------------------------------

resource "oci_core_instance" "host" {
  compartment_id      = local.compartment_id
  availability_domain = local.availability_domain
  display_name        = "${var.name}-host"
  shape               = "VM.Standard.A1.Flex"

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_gbs
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_gbs
  }

  create_vnic_details {
    subnet_id = oci_core_subnet.public.id
    # The reserved address below is the public one; it survives instance replacement.
    assign_public_ip = false
    hostname_label   = "host"
  }

  metadata = {
    ssh_authorized_keys = var.ssh_public_key
    user_data           = base64encode(templatefile("${path.module}/cloud-init.yaml", { data_device = local.data_device }))
  }

  lifecycle {
    # A newer image or edited cloud-init must not replace the running host.
    ignore_changes = [source_details[0].source_id, metadata["user_data"]]
  }
}

resource "oci_core_volume" "data" {
  compartment_id      = local.compartment_id
  availability_domain = local.availability_domain
  display_name        = "${var.name}-data"
  size_in_gbs         = var.data_volume_gbs

  lifecycle {
    # Docker volumes, /etc/portfolio and local backups live here.
    prevent_destroy = true
  }
}

resource "oci_core_volume_attachment" "data" {
  attachment_type = "paravirtualized"
  instance_id     = oci_core_instance.host.id
  volume_id       = oci_core_volume.data.id
  device          = local.data_device
}

# Weekly incremental backups kept four weeks: at most five, the Always Free allowance.
resource "oci_core_volume_backup_policy" "weekly" {
  compartment_id = local.compartment_id
  display_name   = "${var.name}-weekly"

  schedules {
    backup_type       = "INCREMENTAL"
    period            = "ONE_WEEK"
    day_of_week       = "SUNDAY"
    hour_of_day       = 6
    offset_type       = "STRUCTURED"
    retention_seconds = 28 * 24 * 3600
    time_zone         = "UTC"
  }
}

resource "oci_core_volume_backup_policy_assignment" "data" {
  asset_id  = oci_core_volume.data.id
  policy_id = oci_core_volume_backup_policy.weekly.id
}

data "oci_core_vnic_attachments" "host" {
  compartment_id = local.compartment_id
  instance_id    = oci_core_instance.host.id
}

data "oci_core_private_ips" "host" {
  vnic_id = data.oci_core_vnic_attachments.host.vnic_attachments[0].vnic_id
}

resource "oci_core_public_ip" "host" {
  compartment_id = local.compartment_id
  display_name   = "${var.name}-public"
  lifetime       = "RESERVED"
  private_ip_id  = data.oci_core_private_ips.host.private_ips[0].id
}

# --- Cost guard ----------------------------------------------------------------------------

resource "oci_budget_budget" "tenancy" {
  compartment_id = var.tenancy_ocid
  display_name   = "${var.name}-always-free"
  amount         = 1
  reset_period   = "MONTHLY"
  target_type    = "COMPARTMENT"
  targets        = [var.tenancy_ocid]
}

resource "oci_budget_alert_rule" "first_charge" {
  budget_id      = oci_budget_budget.tenancy.id
  display_name   = "first-charge"
  type           = "ACTUAL"
  threshold_type = "ABSOLUTE"
  threshold      = 0.01
  recipients     = var.budget_alert_email
  message        = "Oracle Cloud charged the portfolio tenancy: a resource left the Always Free allowance."
}
