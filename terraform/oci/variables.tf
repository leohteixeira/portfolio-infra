variable "tenancy_ocid" {
  description = "Tenancy OCID; the budget targets the whole tenancy."
  type        = string
}

variable "compartment_ocid" {
  description = "Compartment for every resource. Defaults to the tenancy root."
  type        = string
  default     = null
}

variable "region" {
  description = "Home region; Always Free Ampere instances exist only there."
  type        = string
  default     = "sa-saopaulo-1"
}

variable "config_file_profile" {
  description = "Profile of ~/.oci/config used by the provider."
  type        = string
  default     = "DEFAULT"
}

variable "name" {
  description = "Prefix for display names and DNS labels."
  type        = string
  default     = "portfolio"
}

variable "ssh_public_key" {
  description = "OpenSSH public key installed for the ubuntu user."
  type        = string
}

variable "admin_cidrs" {
  description = "Source CIDRs allowed to reach SSH (TCP 22)."
  type        = list(string)

  validation {
    condition     = length(var.admin_cidrs) > 0 && alltrue([for cidr in var.admin_cidrs : can(cidrhost(cidr, 0))])
    error_message = "Provide at least one valid CIDR, for example 203.0.113.10/32."
  }
}

variable "budget_alert_email" {
  description = "Recipient of the first-charge budget alert."
  type        = string
}

variable "availability_domain_index" {
  description = "Availability domain to try; change it when one reports Out of host capacity."
  type        = number
  default     = 0
}

# Always Free Ampere allowance: 1,500 OCPU hours and 9,000 GB hours per month (2 OCPU, 12 GB).
variable "ocpus" {
  type    = number
  default = 2
}

variable "memory_gbs" {
  type    = number
  default = 12
}

# Always Free block storage: 200 GB across the boot and the data volume.
variable "boot_volume_gbs" {
  type    = number
  default = 50
}

variable "data_volume_gbs" {
  type    = number
  default = 150
}
