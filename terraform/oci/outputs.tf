output "public_ip" {
  description = "Reserved public IPv4; point the DNS A records here."
  value       = oci_core_public_ip.host.ip_address
}

output "ssh" {
  value = "ssh ubuntu@${oci_core_public_ip.host.ip_address}"
}

output "instance_id" {
  value = oci_core_instance.host.id
}
