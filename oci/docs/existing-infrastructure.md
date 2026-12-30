# OCI resource inventory

Use this resource map when importing, rebuilding or planning removal. Refresh
live details before changing resources. Load the OCI profile and set
`OCI_TENANCY_OCID` from the table below first; generated inventory is private:

```bash
oci/scripts/inventory.sh
terraform -chdir=oci/terraform output -json wings_instances
terraform -chdir=oci/terraform output -json network
terraform -chdir=oci/terraform output -json data_volumes
terraform -chdir=oci/terraform state list
```

## Tenancy and permissions

| Setting | Value |
|---|---|
| Tenancy | `<tenancy-name>` |
| Tenancy OCID | `ocid1.tenancy.oc1..REPLACE_TENANCY_OCID` |
| Home/subscribed region | me-riyadh-1 |
| Availability domain | `<AD-PREFIX>:ME-RIYADH-1-AD-1` |
| Compartment | Ymir: `ocid1.compartment.oc1..REPLACE_COMPARTMENT_OCID` |
| Object namespace | `<object-storage-namespace>` |

The configured API user belongs to the Default-domain Administrators group;
the root Tenant Admin Policy grants that group management of tenancy
resources. Use narrower bucket/operator policies where described in the
README. Keep API keys, identity-domain responses and billing records private.
Check quota/image compatibility against a fresh saved Terraform plan. Set
`COMPARTMENT_OCID`, `OCI_AD` and `UBUNTU_IMAGE_OCID` to the same values used by
that plan, then run from the repository root:

```bash
umask 077
mkdir -p oci/inventory
terraform -chdir=oci/terraform plan -out=../inventory/review.tfplan
terraform -chdir=oci/terraform show -json ../inventory/review.tfplan >oci/inventory/review-plan.json
python3 oci/scripts/preflight.py --plan-json oci/inventory/review-plan.json \
  --compartment "$COMPARTMENT_OCID" --ad "$OCI_AD" --ubuntu-image "$UBUNTU_IMAGE_OCID"
```

The report separates planned totals, verified live allocations and additional
quota needed. Existing instances count only in the same shape/AD/compartment;
[stopped instances still consume allocation](https://docs.oracle.com/en-us/iaas/Content/Compute/Tasks/resource-billing-stopped-instances.htm). Planned downsizes/deletions do not
provide headroom until executed, and replacements conservatively require full
new capacity. Zero incremental demand needs no quota-availability query.
Regenerate the plan after configuration or live-resource changes; keep its JSON
private because it can contain sensitive values.
Quota headroom does not reserve capacity. Recheck Always Free entitlements,
prices and promotional expiry using the [cost procedure](costs.md).

## Retained resources

Thor is logical wings-04. Preserve its A1 4 OCPU/24 GB allocation, Ubuntu
26.04 ARM64 installation and 100 GB boot volume at 10 VPUs. Its game data is
`/var/lib/pelican/volumes` on that retained root volume. Do not resize,
reimage, format or relocate it as part of paid-node provisioning.

- Instance: `ocid1.instance.oc1.me-riyadh-1.REPLACE_INSTANCE_OCID`.
- Boot volume: `ocid1.bootvolume.oc1.me-riyadh-1.REPLACE_BOOT_VOLUME_OCID`.
- Private/public/tailnet addresses: 10.10.50.10 / <ephemeral public IP> / 100.89.233.80.
- Ubuntu account/key: `ubuntu`, Bitwarden-backed SSH identity selected with
  `select-ssh-agent-key.py`. Preserve authorized keys, network configuration
  and `/var/lib/tailscale` when recovering the guest.
- SSH listens on the private and tailnet addresses; subnet-router SNAT and
  tag `tag:oci-router` support private administration and Panel callbacks.

| Shared resource | Address / purpose | Ownership |
|---|---|---|
| Jotunheim VCN | 10.10.0.0/16 | Retain/import |
| Public subnet-Jotunheim | 10.10.50.0/24; Wings/router | Retain/import |
| Private subnet-Jotunheim | 10.10.10.0/24; Windows | Retain/import |
| Internet gateway | Public default route | Retain/import |
| NAT gateway | Private default route; 203.0.113.10 (placeholder) | Retain/import |
| Service gateway | Regional Oracle services | Retain/import |
| Two route tables/security lists | Public/private subnet dependencies | Retain/import |

Parameterized import blocks are in `oci/terraform/imports.tf`; decrypt
`oci/terraform/retained-ocids.tfvars.sops.json` to ignored
`oci/terraform/retained-ocids.auto.tfvars.json` before running Terraform.
Imported preservation freezes deliberately retain
existing settings; inspect them before expecting ordinary drift correction.
Security-list SSH sources are scoped to the router private /32. NSGs are
additive: they cannot revoke a broad security-list allow. Preserve the
shared gateways, routes, DHCP defaults and Thor VNIC/storage dependencies.

## Managed resources and data

| Resource | Allocation / data | Recovery source |
|---|---|---|
| wings-01 | E6 4 OCPUs/32 GB, Ubuntu 26.04 amd64, 50 GB boot + 400 GB balanced data | Terraform + Wings role; retain data disk |
| wings-02 | E6 2 OCPUs/34 GB, Ubuntu 26.04 amd64, 50 GB boot + 200 GB balanced data | Terraform + Wings role; retain data disk |
| Paid Wings data | ext4 UUID mounts at `/srv/pelican`; games under `volumes/` | Selected encrypted backups |
| State bucket | Private Standard `homelab-tfstate`, versioned | Bootstrap prerequisite outside this root |
| Image-source bucket | Private `homelab-win11-images` | Terraform bucket; import tooling owns source objects/images |
| Backup bucket | Private `homelab-pelican-backups` | Terraform + capture/upload procedures |
| Wings/router/Windows NSGs | Public game pool; private administration/callbacks | Terraform |
| Budget | Native EUR monthly actual-spend alerts | Terraform; alerts do not cap spending |
| Windows image | Windows/Windows11, 81,920 MB, prepared from a sanitized 80 GiB clone | Import/configuration scripts |
| Nested Windows lab | Shared wings-02 KVM; private files under `/srv/pelican/lab` | libvirt bundle/checkpoint and guest backups |

Windows source/custom-image artifacts remain billable independently of an
instance. Preserve the MPMB reference VM; prepare/generalize only a separate
clone. Keep Secure Boot/TPM requirements and the Terraform compatibility gate
intact; use the [Windows procedure](operations.md#windows-lifecycle).

## Homelab dependencies

- pos: AlmaLinux, LAN 192.168.1.28, tailnet 100.114.113.82; k3s control-plane/
  agent and rootless AdGuard Quadlet. Use [DNS operations](../../docs/dns-adguardhome.md).
- optiplex: Alpine, LAN 192.168.1.27, tailnet 100.77.7.115; k3s agent, use doas.
- Pod CIDRs: 10.42.0.0/24 and 10.42.1.0/24; services: 10.43.0.0/16.
- Panel: Traefik/cert-manager with the existing homelab CA, SOPS APP_KEY and
  local-path PVC on optiplex. Preserve SQLite, APP_KEY and storage together;
  the Panel PV uses Retain. Local-path storage is not replicated.
- Both hosts accept the OCI routes with scoped pod SNAT. Advertise only
  10.10.50.0/24 and 10.10.10.0/24 from the router. Check overlap before adding
  another remote site. See [callback routing](callback-security.md).
- The public game pool is TCP/UDP 25565–25765 per Wings node. Administrative
  SSH/RDP/API/SFTP/metrics paths stay private.

## Removal decisions

Retain Thor, its boot/data/access dependencies and shared Jotunheim networking.
The obsolete Utgard-Loki instance and 50 GB boot volume were terminated before
this environment's discovery; they are not live cleanup targets. There is no
authorized live deletion set. Refresh attachments/reverse dependencies, verify
backups and replacement access, and obtain an OCID-specific deletion approval
before cleanup. Removing Terraform state alone does not remove billing.
