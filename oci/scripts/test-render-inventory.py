#!/usr/bin/env python3
"""Exercise inventory rendering without cloud access or live inventory writes."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for relative in (
            'oci/scripts/render-inventory.py',
            'oci/ansible/inventory.example.yaml',
            'kubernetes/pelican/manifests/wings-endpoints.yaml',
            'kubernetes/pelican/manifests/game-probes.yaml',
        ):
            destination = self.root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        self.inventory = self.root / 'oci/ansible/inventory.yaml'
        self.hosts = self.root / 'oci/inventory/wings.hosts'
        self.endpoints = self.root / 'kubernetes/pelican/manifests/wings-endpoints.yaml'
        self.probes = self.root / 'kubernetes/pelican/manifests/game-probes.yaml'
        self.endpoints.chmod(0o644)
        self.probes.chmod(0o644)
        terraform = self.root / 'terraform'
        terraform.write_text('#!/bin/sh\ncat "$TEST_OUTPUTS"\n')
        terraform.chmod(0o700)

    def build_values(self, paid=False, null_lab=False, route='10.0.0.0/24', octet_offset=0):
        base = 4 + octet_offset
        instances = {'wings-04': {'private_ip': f'10.0.0.{base}', 'public_ip': f'192.0.2.{base}'}}
        capacity = {}
        values = {'network': {'router_private_ip': f'10.0.0.{base}', 'advertised_routes': [route]}}
        if paid:
            for index, size in ((1, 400), (2, 200)):
                name = f'wings-0{index}'
                octet = index + octet_offset
                instances[name] = {'private_ip': f'10.0.0.{octet}', 'public_ip': f'192.0.2.{octet}'}
                capacity[name] = {'data_gb': size}
            values['lab_host'] = {'private_ip': f'10.0.0.{2 + octet_offset}'}
        elif null_lab:
            values['lab_host'] = None
        values.update(wings_instances=instances, wings_capacity=capacity)
        return values

    def run_renderer(self, values, check=True):
        outputs = self.root / 'outputs.json'
        outputs.write_text(json.dumps({key: {'value': value} for key, value in values.items()}))
        env = dict(os.environ, PATH=f'{self.root}{os.pathsep}{os.environ["PATH"]}', TEST_OUTPUTS=str(outputs))
        return subprocess.run(
            [sys.executable, self.root / 'oci/scripts/render-inventory.py'],
            env=env,
            check=check,
            capture_output=True,
            text=True,
        )

    def render(self, paid=False, null_lab=False):
        self.run_renderer(self.build_values(paid=paid, null_lab=null_lab), check=True)
        return yaml.safe_load(self.inventory.read_text())['all']['children']

    def snapshot_destinations(self):
        destinations = (self.inventory, self.hosts, self.endpoints, self.probes)
        return {
            path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode)) if path.exists() else None
            for path in destinations
        }

    def assert_no_temp_files(self):
        for directory in (self.inventory.parent, self.hosts.parent, self.endpoints.parent):
            if directory.exists():
                strays = [entry.name for entry in directory.iterdir() if entry.name.endswith('.tmp')]
                self.assertEqual(strays, [], f'Unexpected temporary files in {directory}: {strays}')

    def test_fresh_inventory_omits_disabled_hosts(self):
        groups = self.render()
        self.assertEqual(set(groups['wings']['hosts']), {'wings-04'})
        self.assertEqual(groups['lab']['hosts'], {})

    def test_disabling_paid_hosts_preserves_retained_host_overrides(self):
        groups = self.render(paid=True)
        self.assertEqual(set(groups['wings']['hosts']), {'wings-01', 'wings-02', 'wings-04'})
        self.assertIn('wings-02', groups['lab']['hosts'])
        self.assertEqual(groups['wings']['hosts']['wings-02']['ansible_host'], '10.0.0.2')
        groups['wings']['hosts']['wings-04']['ansible_user'] = 'operator'
        self.inventory.write_text(yaml.safe_dump({'all': {'children': groups}}))

        groups = self.render(null_lab=True)
        self.assertEqual(set(groups['wings']['hosts']), {'wings-04'})
        self.assertEqual(groups['wings']['hosts']['wings-04']['ansible_user'], 'operator')
        self.assertEqual(groups['lab']['hosts'], {})

        self.assertEqual(self.hosts.read_text().splitlines(), ['10.0.0.4 wings-04.oci.home.internal'])
        self.assertEqual([e['hostname'] for e in yaml.safe_load(self.endpoints.read_text())['endpoints']], ['wings-04'])
        for doc in yaml.safe_load_all(self.probes.read_text()):
            if doc['kind'] == 'Probe':
                self.assertEqual(doc['spec']['targets']['staticConfig']['static'], ['192.0.2.4:25565'])

    def test_invalid_capacity_leaves_all_outputs_unchanged(self):
        self.render()
        before = self.snapshot_destinations()
        for bad in (None, 0, -1, True, 1.5, float('nan'), float('inf')):
            with self.subTest(capacity=bad):
                values = self.build_values(paid=True)
                if bad is None:
                    del values['wings_capacity']['wings-02']
                else:
                    values['wings_capacity']['wings-02']['data_gb'] = bad
                self.assertNotEqual(self.run_renderer(values, check=False).returncode, 0)
                self.assertEqual(self.snapshot_destinations(), before)

    def test_permissions_and_outputs_preserve_privacy_and_manifest_modes(self):
        self.render(paid=True)
        self.assertEqual(stat.S_IMODE(self.inventory.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.hosts.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.hosts.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.endpoints.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(self.probes.stat().st_mode), 0o644)

        self.assertEqual(
            self.hosts.read_text().splitlines(),
            [
                '10.0.0.4 wings-04.oci.home.internal',
                '10.0.0.1 wings-01.oci.home.internal',
                '10.0.0.2 wings-02.oci.home.internal',
            ],
        )
        endpoints = yaml.safe_load(self.endpoints.read_text())
        self.assertEqual(
            [(item['hostname'], item['addresses']) for item in endpoints['endpoints']],
            [('wings-04', ['10.0.0.4']), ('wings-01', ['10.0.0.1']), ('wings-02', ['10.0.0.2'])],
        )
        probe_docs = list(yaml.safe_load_all(self.probes.read_text()))
        probe = next(doc for doc in probe_docs if doc.get('kind') == 'Probe')
        self.assertEqual(
            probe['spec']['targets']['staticConfig']['static'],
            ['192.0.2.1:25565', '192.0.2.2:25565', '192.0.2.4:25565'],
        )
        self.assert_no_temp_files()

        # Reconciling an existing inventory preserves operator vars and file modes.
        existing = yaml.safe_load(self.inventory.read_text())
        existing['all']['vars']['ansible_user'] = 'custom-operator'
        existing['all']['children']['wings']['hosts']['wings-04']['retained_data_reviewed'] = True
        self.inventory.write_text(yaml.safe_dump(existing, sort_keys=False))
        self.run_renderer(self.build_values(paid=True, route='10.0.50.0/24'), check=True)
        reconciled = yaml.safe_load(self.inventory.read_text())
        self.assertEqual(reconciled['all']['vars']['ansible_user'], 'custom-operator')
        self.assertTrue(reconciled['all']['children']['wings']['hosts']['wings-04']['retained_data_reviewed'])
        self.assertEqual(
            reconciled['all']['children']['homelab']['vars']['oci_subnet_cidrs'],
            ['10.0.50.0/24'],
        )
        self.assertEqual(stat.S_IMODE(self.inventory.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.hosts.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.endpoints.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(self.probes.stat().st_mode), 0o644)
        self.assert_no_temp_files()

    def test_null_public_ip_leaves_all_destinations_unchanged(self):
        # Fresh checkout: no private files created and tracked manifests stay untouched.
        fresh_before = self.snapshot_destinations()
        fresh_values = self.build_values(paid=False, route='10.0.99.0/24', octet_offset=10)
        fresh_values['wings_instances']['wings-04']['public_ip'] = None
        result = self.run_renderer(fresh_values, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.inventory.exists())
        self.assertFalse(self.hosts.parent.exists())
        self.assertEqual(self.snapshot_destinations(), fresh_before)
        self.assert_no_temp_files()

        # Existing destinations: a null public IP on a later host leaves all four outputs unchanged.
        groups = self.render(paid=True)
        groups['wings']['hosts']['wings-04']['ansible_user'] = 'operator'
        self.inventory.write_text(yaml.safe_dump({'all': {'children': groups}}))
        existing_before = self.snapshot_destinations()

        bad_values = self.build_values(paid=True, route='10.0.99.0/24', octet_offset=10)
        bad_values['wings_instances']['wings-02']['public_ip'] = None
        result = self.run_renderer(bad_values, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.snapshot_destinations(), existing_before)
        self.assert_no_temp_files()

    def test_malformed_late_input_leaves_all_destinations_unchanged(self):
        groups = self.render(paid=True)
        groups['wings']['hosts']['wings-04']['ansible_user'] = 'operator'
        self.inventory.write_text(yaml.safe_dump({'all': {'children': groups}}))
        baseline = self.snapshot_destinations()

        def restore_baseline():
            for path, state in baseline.items():
                path.write_bytes(state[0])
                path.chmod(state[1])

        cases = (
            ('malformed_game_probes_yaml', self.probes, 'kind: Probe\nspec: [\n', None),
            ('missing_probe_document', self.probes, 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: only\n', None),
            ('incomplete_probe_spec', self.probes, 'apiVersion: monitoring.coreos.com/v1\nkind: Probe\nspec: {}\n', None),
            ('malformed_endpoints_yaml', self.endpoints, 'kind: EndpointSlice\nendpoints: [\n', None),
            ('invalid_late_public_ip', None, None, lambda vals: vals['wings_instances']['wings-02'].__setitem__('public_ip', 'not-an-ip')),
            ('invalid_late_private_ip', None, None, lambda vals: vals['wings_instances']['wings-02'].__setitem__('private_ip', '999.0.0.1')),
        )

        for label, corrupt_path, corrupt_text, mutate_values in cases:
            with self.subTest(case=label):
                restore_baseline()
                if corrupt_path is not None:
                    corrupt_path.write_text(corrupt_text)
                before = self.snapshot_destinations()
                values = self.build_values(paid=True, route='10.0.99.0/24', octet_offset=10)
                if mutate_values is not None:
                    mutate_values(values)
                result = self.run_renderer(values, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.snapshot_destinations(), before)
                self.assert_no_temp_files()


if __name__ == '__main__':
    unittest.main()
