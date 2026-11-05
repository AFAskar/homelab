# Official config-driven imports. DO NOT apply the full root to import only.
# Follow migration.md: CLI imports mutate state only, then review a full plan.
import {
  to = oci_core_instance.wings_04
  id = var.existing_instance_ocid
}
import {
  to = oci_core_boot_volume.wings_04
  id = var.retained_boot_volume_ocid
}
import {
  for_each = var.retained_data_volumes
  to       = oci_core_volume.wings_04[each.key]
  id       = each.value
}


import {
  to = oci_core_vcn.retained_vcn_0
  id = "ocid1.vcn.oc1.me-riyadh-1.example"
}
import {
  to = oci_core_subnet.retained_subnet_0
  id = "ocid1.subnet.oc1.me-riyadh-1.example2"
}
import {
  to = oci_core_subnet.retained_subnet_1
  id = "ocid1.subnet.oc1.me-riyadh-1.example1"
}
import {
  to = oci_core_route_table.retained_route_table_0
  id = "ocid1.routetable.oc1.me-riyadh-1.example1"
}
import {
  to = oci_core_route_table.retained_route_table_1
  id = "ocid1.routetable.oc1.me-riyadh-1.example2"
}
import {
  to = oci_core_security_list.retained_security_list_0
  id = "ocid1.securitylist.oc1.me-riyadh-1.example2"
}
import {
  to = oci_core_security_list.retained_security_list_1
  id = "ocid1.securitylist.oc1.me-riyadh-1.example1"
}
import {
  to = oci_core_internet_gateway.retained_internet_gateway_0
  id = "ocid1.internetgateway.oc1.me-riyadh-1.example"
}
import {
  to = oci_core_nat_gateway.retained_nat_gateway_0
  id = "ocid1.natgateway.oc1.me-riyadh-1.example"
}
import {
  to = oci_core_service_gateway.retained_service_gateway_0
  id = "ocid1.servicegateway.oc1.me-riyadh-1.example"
}

# Imports the current policy for an explicit diff; does not silently overwrite it.
import {
  to = tailscale_acl.tailnet
  id = "acl"
}
