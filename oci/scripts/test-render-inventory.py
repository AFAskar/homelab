#!/usr/bin/env python3
"""Exercise inventory rendering without cloud access or live inventory writes."""
import json
import os
from pathlib import Path
import shutil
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
        terraform = self.root / 'terraform'
        terraform.write_text('#!/bin/sh\ncat "$TEST_OUTPUTS"\n')
        terraform.chmod(0o700)
        self.inventory = self.root / 'oci/ansible/inventory.yaml'

    def render(self, paid=False, null_lab=False):
        instances = {'wings-04': {'private_ip': '10.0.0.4', 'public_ip': '192.0.2.4'}}
        capacity = {}
        values = {'network': {'router_private_ip': '10.0.0.4', 'advertised_routes': ['10.0.0.0/24']}}
        if paid:
            for index, size in ((1, 400), (2, 200)):
                name = f'wings-0{index}'
                instances[name] = {'private_ip': f'10.0.0.{index}', 'public_ip': f'192.0.2.{index}'}
                capacity[name] = {'data_gb': size}
            values['lab_host'] = {'private_ip': '10.0.0.2'}
        elif null_lab:
            values['lab_host'] = None
        values.update(wings_instances=instances, wings_capacity=capacity)
        outputs = self.root / 'outputs.json'
        outputs.write_text(json.dumps({key: {'value': value} for key, value in values.items()}))
        env = dict(os.environ, PATH=f'{self.root}{os.pathsep}{os.environ["PATH"]}', TEST_OUTPUTS=str(outputs))
        subprocess.run([sys.executable, self.root / 'oci/scripts/render-inventory.py'],
                       env=env, check=True, capture_output=True, text=True)
        return yaml.safe_load(self.inventory.read_text())['all']['children']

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


if __name__ == '__main__':
    unittest.main()
