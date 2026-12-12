#!/usr/bin/env python3
"""Generate ignored local inventory and a DNS host mapping from real TF outputs."""
import ipaddress
import json
import os
import pathlib
import stat
import subprocess
import tempfile

import yaml


def require_mapping(value, label):
    if not isinstance(value, dict):
        raise SystemExit(f'Expected a mapping for {label}.')
    return value


def require_output(outputs, key):
    entry = outputs.get(key)
    if not isinstance(entry, dict) or 'value' not in entry:
        raise SystemExit(f'Terraform output {key!r} is missing or malformed.')
    return entry['value']


def parse_ipv4(value, label):
    if not isinstance(value, str) or not value:
        raise SystemExit(f'Invalid IPv4 address for {label}: {value!r}')
    try:
        return str(ipaddress.IPv4Address(value))
    except ValueError as exc:
        raise SystemExit(f'Invalid IPv4 address for {label}: {value!r}') from exc


def parse_ipv4_network(value, label):
    if not isinstance(value, str) or not value:
        raise SystemExit(f'Invalid IPv4 CIDR for {label}: {value!r}')
    try:
        return str(ipaddress.IPv4Network(value))
    except ValueError as exc:
        raise SystemExit(f'Invalid IPv4 CIDR for {label}: {value!r}') from exc


def load_yaml_document(path):
    try:
        return yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError) as exc:
        raise SystemExit(f'Failed to load {path}: {exc}') from exc


def load_yaml_documents(path):
    try:
        return list(yaml.safe_load_all(path.read_text(encoding='utf-8')))
    except (OSError, yaml.YAMLError) as exc:
        raise SystemExit(f'Failed to load {path}: {exc}') from exc


def load_terraform_outputs(terraform_dir):
    raw = subprocess.check_output(['terraform', f'-chdir={terraform_dir}', 'output', '-json'])
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f'Invalid JSON from terraform output: {exc}') from exc


def validate_terraform_outputs(raw_outputs, template_hosts):
    outputs = require_mapping(raw_outputs, 'terraform output -json')
    capacity_raw = require_mapping(require_output(outputs, 'wings_capacity'), 'wings_capacity')
    instances_raw = require_mapping(require_output(outputs, 'wings_instances'), 'wings_instances')
    net = require_mapping(require_output(outputs, 'network'), 'network')

    has_lab_host = False
    if 'lab_host' in outputs:
        lab_entry = require_mapping(outputs['lab_host'], 'lab_host')
        if 'value' not in lab_entry:
            raise SystemExit("Terraform output 'lab_host' is missing 'value'.")
        if lab_entry['value'] is not None:
            require_mapping(lab_entry['value'], 'lab_host.value')
            has_lab_host = True

    router = parse_ipv4(net.get('router_private_ip'), 'network.router_private_ip')
    raw_routes = net.get('advertised_routes')
    if not isinstance(raw_routes, list) or not raw_routes:
        raise SystemExit('Terraform must supply at least one actual OCI route.')
    routes = [parse_ipv4_network(cidr, 'network.advertised_routes') for cidr in raw_routes]

    instances = {}
    for name, entry in instances_raw.items():
        if not isinstance(name, str) or not name:
            raise SystemExit(f'Invalid wings_instances host name: {name!r}')
        host_data = require_mapping(entry, f'wings_instances[{name!r}]')
        if name not in template_hosts:
            raise SystemExit(f'Unknown Wings host {name!r} missing from ansible/inventory.example.yaml.')
        instances[name] = {
            'private_ip': parse_ipv4(host_data.get('private_ip'), f'wings_instances[{name!r}].private_ip'),
            'public_ip': parse_ipv4(host_data.get('public_ip'), f'wings_instances[{name!r}].public_ip'),
        }

    capacity = {}
    for name, node in capacity_raw.items():
        if not isinstance(name, str) or not name:
            raise SystemExit(f'Invalid wings_capacity host name: {name!r}')
        if name not in instances:
            raise SystemExit(f'Terraform output wings_capacity[{name!r}] has no matching wings_instances entry.')
        node_data = require_mapping(node, f'wings_capacity[{name!r}]')
        data_gb = node_data.get('data_gb')
        if isinstance(data_gb, bool) or not isinstance(data_gb, (int, float)) or data_gb <= 0:
            raise SystemExit(f'Invalid wings_capacity[{name!r}].data_gb: {data_gb!r}')
        capacity[name] = data_gb

    if 'wings-04' not in instances or (has_lab_host and 'wings-02' not in instances):
        raise SystemExit('Missing required router or lab instance.')

    return {
        'router': router,
        'routes': routes,
        'instances': instances,
        'capacity': capacity,
        'has_lab_host': has_lab_host,
    }


def render_inventory(template, inventory_path, validated):
    router = validated['router']
    routes = validated['routes']
    instances = validated['instances']
    capacity = validated['capacity']
    defaults = template['all']['children']['wings']['hosts']
    if inventory_path.exists():
        inv = load_yaml_document(inventory_path)
        message = 'Reconciled generated OCI subnet routes; kept operator settings. Review instance addresses manually.'
    else:
        inv = template
        inv['all']['vars'].update(router_private_ip=router, admin_source_cidrs=[router + '/32'],
                                  router_source_cidrs=[router + '/32'])
        message = 'Wrote private inventory; review package versions, users, TLS paths and preservation gates.'

    # Keep existing operator addresses. Use Terraform addresses for new hosts only.
    current = inv['all']['children']
    hosts = require_mapping(current['wings']['hosts'], 'wings.hosts')
    for name in set(hosts) - instances.keys():
        del hosts[name]
    for name, values in instances.items():
        if inv is template or name not in hosts:
            hosts[name] = dict(defaults[name], ansible_host=values['private_ip'])
        host = require_mapping(hosts[name], f'wings.hosts.{name}')
        if name in capacity:
            host['wings_data_size_gb'] = capacity[name]

    for group in ('subnet_routers', 'thor_bootstrap'):
        for host in current.get(group, {}).get('hosts', {}).values():
            host['tailscale_routes'] = list(routes)
    current['homelab'].setdefault('vars', {})['oci_subnet_cidrs'] = routes
    if validated['has_lab_host']:
        current.setdefault('lab', {}).setdefault('hosts', {}).setdefault('wings-02', {})
    else:
        current.get('lab', {}).get('hosts', {}).pop('wings-02', None)
    return yaml.safe_dump(inv, sort_keys=False), message


def render_endpoints(endpoint_path, instances):
    endpoint_doc = require_mapping(load_yaml_document(endpoint_path), str(endpoint_path))
    if endpoint_doc.get('kind') != 'EndpointSlice':
        raise SystemExit(f'Expected an EndpointSlice document in {endpoint_path}.')
    endpoint_doc['endpoints'] = [
        {
            'addresses': [values['private_ip']],
            'hostname': name,
            'conditions': {'ready': True},
        }
        for name, values in instances.items()
    ]
    return yaml.safe_dump(endpoint_doc, sort_keys=False), stat.S_IMODE(endpoint_path.stat().st_mode) & 0o777


def render_probes(probe_path, instances):
    probes = load_yaml_documents(probe_path)
    if not probes:
        raise SystemExit(f'Expected YAML documents in {probe_path}.')
    static_targets = [f"{values['public_ip']}:25565" for _, values in sorted(instances.items())]
    updated_probes = 0
    for index, probe in enumerate(probes):
        doc = require_mapping(probe, f'{probe_path} document #{index + 1}')
        if doc.get('kind') == 'Probe':
            spec = require_mapping(doc.get('spec'), f'{probe_path} Probe.spec')
            targets = require_mapping(spec.get('targets'), f'{probe_path} Probe.spec.targets')
            static_config = require_mapping(
                targets.get('staticConfig'),
                f'{probe_path} Probe.spec.targets.staticConfig',
            )
            static_config['static'] = list(static_targets)
            updated_probes += 1
    if updated_probes == 0:
        raise SystemExit(f'No Probe document found in {probe_path}.')
    return yaml.safe_dump_all(probes, sort_keys=False), stat.S_IMODE(probe_path.stat().st_mode) & 0o777


def write_atomic(dest, content, mode):
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=dest.parent,
            prefix=f'.{dest.name}.',
            suffix='.tmp',
            delete=False,
        ) as handle:
            tmp_path = pathlib.Path(handle.name)
            os.fchmod(handle.fileno(), mode)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass


def main():
    root = pathlib.Path(__file__).resolve().parents[1]
    template_path = root / 'ansible/inventory.example.yaml'
    inventory_path = root / 'ansible/inventory.yaml'
    hosts_path = root / 'inventory/wings.hosts'
    endpoint_path = root.parent / 'kubernetes/pelican/manifests/wings-endpoints.yaml'
    probe_path = root.parent / 'kubernetes/pelican/manifests/game-probes.yaml'

    template_inv = require_mapping(load_yaml_document(template_path), str(template_path))
    template_hosts = template_inv['all']['children']['wings']['hosts']
    raw_outputs = load_terraform_outputs(root / 'terraform')
    validated = validate_terraform_outputs(raw_outputs, template_hosts)

    # Render all four outputs in memory before publishing any file.
    inventory_text, inventory_message = render_inventory(template_inv, inventory_path, validated)
    hosts_lines = [
        f"{values['private_ip']} {name}.oci.home.internal"
        for name, values in validated['instances'].items()
    ]
    hosts_text = '\n'.join(hosts_lines) + '\n'
    endpoint_text, endpoint_mode = render_endpoints(endpoint_path, validated['instances'])
    probe_text, probe_mode = render_probes(probe_path, validated['instances'])

    os.umask(0o077)
    hosts_path.parent.mkdir(mode=0o700, exist_ok=True)

    write_atomic(inventory_path, inventory_text, 0o600)
    print(inventory_message)
    write_atomic(hosts_path, hosts_text, 0o600)
    print('Refreshed private DNS mapping from Terraform outputs.')

    # Write actual monitoring targets for subsequent reviewed GitOps commit/sync.
    write_atomic(endpoint_path, endpoint_text, endpoint_mode)
    print('Updated tracked monitoring EndpointSlice: review and commit the actual targets before sync.')
    write_atomic(probe_path, probe_text, probe_mode)
    print('Refreshed public game probe addresses from actual Terraform outputs.')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, TypeError, AttributeError) as exc:
        raise SystemExit(f"Malformed inventory structure: {exc}") from exc
