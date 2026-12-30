# Deployment checks

Run checks from the repository root after an approved change. Store raw plans,
logs, billing snapshots and reports under ignored `oci/inventory/`. Record
change-specific results and limitations in the PR, not in this runbook.

## Source and Terraform

Load the OCI profile, backend configuration and scoped Tailscale OAuth file
references described in the [README](../README.md#terraform-and-preservation).
Load the existing SOPS age identity for Kubernetes builds, DNS deployment, and
decrypting the SOPS-managed OCI Terraform/Tailscale inputs
(`oci/terraform/retained-ocids.tfvars.sops.json` and
`oci/ansible/tailscale/policy.hujson.sops`) before running Terraform.

```bash
terraform -chdir=oci/terraform fmt -check
terraform -chdir=oci/terraform init -backend-config=backend.hcl -lockfile=readonly
terraform -chdir=oci/terraform validate
terraform -chdir=oci/terraform plan -out=review.tfplan
terraform -chdir=oci/terraform show -json review.tfplan | python3 oci/scripts/check-plan.py
python3 oci/scripts/test-lifecycle.py
```

Review every replacement, deletion, shape/storage change and public ingress
change before applying. Retained imports must propose no unintended resource
changes. Nested Windows shares wings-02 and is managed through libvirt; the
Terraform root contains no separate native Windows instance. A targeted check
is not a clean full-environment plan. After applying, generate a fresh full-root
plan and explain any difference before making another change.

Build the Panel, Traefik and Argo roots with the authorized KSOPS environment:

```bash
(
  set -e
  umask 077
  validation_dir=$(mktemp -d)
  trap 'rm -rf -- "$validation_dir"' EXIT
  kustomize build --enable-alpha-plugins --enable-exec kubernetes/pelican/manifests > "$validation_dir/panel.yaml"
  kustomize build --enable-alpha-plugins --enable-exec kubernetes/traefik/manifests > "$validation_dir/traefik.yaml"
  kustomize build --enable-alpha-plugins --enable-exec kubernetes/argocd/manifests > "$validation_dir/argocd.yaml"
  kubeconform -strict -summary -ignore-missing-schemas "$validation_dir/"*.yaml
  kubectl apply --server-side --force-conflicts --dry-run=server -f "$validation_dir"
)
```

The temporary files can contain decrypted Secrets; keep them private. The API
dry run validates custom resources whose schemas Kubeconform does not have.
Server-side apply avoids the client-side annotation size limit on large CRDs;
`--force-conflicts` here applies only to the dry run. Run Ansible syntax/
production lint, ShellCheck, Python compilation and a redacted secret scan for
changed files before committing.

## DNS and private access

```bash
ansible-playbook -i pos, docker/adguardhome/deploy.yaml
dig @192.168.1.28 github.com
dig +tcp @192.168.1.28 pelican.home.internal
dig @100.114.113.82 wings-01.oci.home.internal
python3 oci/scripts/healthcheck.py
```

Each Wings FQDN must return exactly its private VNIC address. Verify fresh
key-authenticated SSH to all Linux private addresses and sudo where needed.
Check both approved OCI subnet routes, router forwarding/SNAT, and pod access
from both Kubernetes hosts. A tailnet peer being online is not a subnet-route
test. Keep a working recovery path before changing listeners or ingress.
Use [callback checks](callback-security.md) to confirm Thor can reach only the
authenticated Panel daemon API on the dedicated listener.

## Panel, games and storage

```bash
kubectl -n argocd get application pelican traefik-config
kubectl -n pelican get pods,pvc,certificates
kubectl -n pelican exec deployment/pelican -c panel -- supervisorctl status
python3 oci/scripts/check-games.py
```

Require Synced/Healthy applications, Ready certificates, a Bound retained PVC,
and running queue/scheduler processes. In Panel, check all active nodes and a
browser console/WebSocket round trip. Test each game's actual public protocol
and an external game client where applicable. The supplied game probe checks
Mindustry TCP/UDP discovery and public-admin port denial; adapt probes for
other games instead of treating an open TCP socket as gameplay acceptance.

For each node, inspect Docker/Wings service state, native image architecture,
disk space and the data mount. Paid data must mount by UUID at `/srv/pelican`;
Thor keeps `/var/lib/pelican/volumes` on its retained root disk. During an
approved reboot test, reboot one node at a time, router last. Require fresh
private access, automatic service/game recovery, unchanged data markers and
correct mounts. Never initialize an existing disk to fix a missing mount.

Select free allocations from the TCP/UDP 25565–25765 pool when adding games.
An unassigned allocation need not answer probes. Test a listener or actual
game at the chosen port; keep administrative services out of the public pool.

## Backups and monitoring

Follow [backup capture and restore](operations.md#backups-and-restores).
Download a named encrypted object, verify stored/local SHA256, decrypt into
new empty directories, check every member, SQLite integrity, APP_KEY and
selected saved worlds. Confirm previously running games resume after capture.
Archive checks alone do not prove complete host-loss recovery.

In the existing Prometheus UI, check private exporter `up`, Wings/systemd
state, disk/memory/CPU metrics and `probe_success{job="oci-public-games"}`.
Confirm the private path from both homelab nodes and the public game path.
Test notification delivery separately from rule installation. Read usage and
promotion balance with `spend-status.py`, compare with the cost model and
check promotion expiry; budget notifications do not cap spending.

## Nested guest acceptance

Verify wings-02 exposes `/dev/kvm`, AMD-V and a working KVM API before importing a guest. Run the role twice and require idempotence; confirm existing Wings/Docker services and public game rules are intact. Check Panel's reserved RAM/disk budgets against actual free capacity.

Use an immutable private bundle with matching disk, XML, firmware, NVRAM, TPM and RAM. Test checksum rejection and a refused overwrite before a real import. For a saved-state transfer, check CPU/QEMU compatibility and actual restore success; a cold image boot is a different test and must not be reported as RAM migration.

Inside Windows verify Secure Boot, TPM 2.0, RDP/NLA and the gateway-scoped firewall. From the approved tailnet path test RDP, including a rejected wrong-password attempt. Require direct public RDP/libvirt/VNC to fail. From the guest test public Internet access and denial of OCI metadata, homelab, tailnet and OCI private destinations.

Save/resume the guest and verify its desktop and data survive while Wings and the Linux host keep running. Exercise a bundle transfer from the real source only after arranging any source suspension; never silently discard a checkpoint or reboot Windows when restore fails. Leave the test guest saved/off when finished.
