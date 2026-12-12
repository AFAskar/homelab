#!/usr/bin/env python3
"""Generate ignored local inventory and a DNS host mapping from real TF outputs."""
import ipaddress, json, os, pathlib, subprocess
import yaml
root = pathlib.Path(__file__).resolve().parents[1]
d = json.loads(subprocess.check_output(['terraform', '-chdir='+str(root/'terraform'), 'output', '-json']))
get = lambda k: d[k]['value']
capacity = get('wings_capacity')
instances = get('wings_instances')
has_lab_host = d.get('lab_host', {}).get('value') is not None
inv = yaml.safe_load((root/'ansible/inventory.example.yaml').read_text())
net = get('network')
router = str(ipaddress.IPv4Address(net['router_private_ip']))
routes = [str(ipaddress.IPv4Network(cidr)) for cidr in net['advertised_routes']]
if not routes: raise SystemExit('Terraform must supply at least one actual OCI route.')
inv['all']['vars']['router_private_ip'] = router
inv['all']['vars']['admin_source_cidrs'] = [router+'/32']
inv['all']['vars']['router_source_cidrs'] = [router+'/32']
children = inv['all']['children']
template_hosts = children['wings']['hosts']
for name in list(template_hosts):
    if name not in instances:
        del template_hosts[name]
lines = []
for name, v in instances.items():
    ip = str(ipaddress.IPv4Address(v['private_ip']))
    children['wings']['hosts'][name]['ansible_host'] = ip
    if name in capacity:
        children['wings']['hosts'][name]['wings_data_size_gb'] = capacity[name]['data_gb']
    lines.append(f'{ip} {name}.oci.home.internal')
children['subnet_routers']['hosts']['wings-04']['tailscale_routes'] = routes
children['homelab']['vars']['oci_subnet_cidrs'] = routes
os.umask(0o077)
path=root/'ansible/inventory.yaml'
if path.exists():
    inv = yaml.safe_load(path.read_text())
    current = inv['all']['children']
    hosts = current['wings']['hosts']
    for name in list(hosts):
        if name not in instances:
            del hosts[name]
    for name, node in capacity.items():
        hosts.setdefault(name, children['wings']['hosts'][name])['wings_data_size_gb'] = node['data_gb']
    for group in ['subnet_routers', 'thor_bootstrap']:
        for host in current.get(group, {}).get('hosts', {}).values():
            host['tailscale_routes'] = routes
    current['homelab'].setdefault('vars', {})['oci_subnet_cidrs'] = routes
    message = 'Reconciled generated OCI subnet routes; kept operator settings. Review instance addresses manually.'
else:
    current = children
    message = 'Wrote private inventory; review package versions, users, TLS paths and preservation gates.'
if has_lab_host:
    current.setdefault('lab', {}).setdefault('hosts', {}).setdefault('wings-02', {})
else:
    current.get('lab', {}).get('hosts', {}).pop('wings-02', None)
path.write_text(yaml.safe_dump(inv, sort_keys=False))
print(message)
(root/'inventory').mkdir(exist_ok=True)
(root/'inventory/wings.hosts').write_text('\n'.join(lines)+'\n')
print('Refreshed private DNS mapping from Terraform outputs.')

# Write actual monitoring targets for subsequent reviewed GitOps commit/sync.
endpoint_path=root.parent/'kubernetes/pelican/manifests/wings-endpoints.yaml'
e=yaml.safe_load(endpoint_path.read_text())
e['endpoints']=[{'addresses':[str(ipaddress.IPv4Address(v['private_ip']))], 'hostname':name, 'conditions':{'ready':True}} for name,v in get('wings_instances').items()]
endpoint_path.write_text(yaml.safe_dump(e,sort_keys=False))
print('Updated tracked monitoring EndpointSlice: review and commit the actual targets before sync.')

probe_path=root.parent/'kubernetes/pelican/manifests/game-probes.yaml'
probes=list(yaml.safe_load_all(probe_path.read_text()))
for probe in probes:
    if probe.get('kind') == 'Probe':
        probe['spec']['targets']['staticConfig']['static']=[
            str(ipaddress.IPv4Address(v['public_ip']))+':25565'
            for _,v in sorted(get('wings_instances').items())]
probe_path.write_text(yaml.safe_dump_all(probes,sort_keys=False))
print('Refreshed public game probe addresses from actual Terraform outputs.')
