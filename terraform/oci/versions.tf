terraform {
  required_version = ">= 1.12"

  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 9.15"
    }
  }

  # Native Object Storage backend with locking; settings come from backend.hcl.
  backend "oci" {}
}

provider "oci" {
  region              = var.region
  config_file_profile = var.config_file_profile
}
