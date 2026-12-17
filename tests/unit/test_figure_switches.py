"""Unit tests for the figure switches of the visualization section (enginiite.visualization.figure_switches)."""
import ast
import unittest
from pathlib import Path

import yaml

from enginiite.visualization import figure_switches as fs

ROOT = Path(__file__).resolve().parents[2]
VIZ = ROOT / 'src' / 'enginiite' / 'visualization' / 'run_visualization.py'
WORKFLOW = ROOT / 'src' / 'enginiite' / 'workflow.py'


class SwitchTests(unittest.TestCase):
    def tearDown(self):
        fs.configure({})

    def test_an_empty_section_draws_every_folder(self):
        switches = fs.read({})
        self.assertTrue(switches['figures'])
        self.assertTrue(all(switches['folders'].values()))

    def test_the_master_switch_stops_every_folder_even_one_switched_on(self):
        switches = fs.read({'figures': False, 'network_topology': True})
        self.assertFalse(switches['figures'])
        self.assertFalse(any(switches['folders'].values()))

    def test_a_folder_switched_off_is_never_drawn(self):
        for key in fs.FOLDERS:
            with self.subTest(key=key):
                folders = fs.read({'figures': True, key: False})['folders']
                self.assertFalse(folders[key])
                self.assertTrue(all(on for other, on in folders.items() if other != key))

    def test_text_values_are_read_strictly(self):
        self.assertFalse(fs.read({'figures': 'False'})['figures'])
        with self.assertRaises(ValueError):
            fs.read({'showcase': 'yes'})

    def test_every_key_of_an_earlier_version_is_refused_with_its_replacement(self):
        for old, new in fs.LEGACY.items():
            with self.subTest(key=old), self.assertRaisesRegex(ValueError, old):
                fs.read({old: True})

    def test_every_folder_key_is_named_after_its_folder(self):
        for key, (folder, _, _) in fs.FOLDERS.items():
            folder = folder.split('<')[0].rstrip('_')
            self.assertEqual(key.replace('_', ''), folder.replace(' ', '').replace('_', '').lower())

    def test_configure_sets_the_state_the_figure_modules_read(self):
        fs.configure({'technical_comparison': False})
        self.assertFalse(fs.enabled('technical_comparison'))
        self.assertTrue(fs.enabled('showcase'))


class WiringTests(unittest.TestCase):
    def test_every_folder_is_drawn_behind_its_switch(self):
        source = VIZ.read_text(encoding='utf-8') + WORKFLOW.read_text(encoding='utf-8')
        for key in fs.FOLDERS:
            with self.subTest(key=key):
                self.assertTrue(f"viz_plan['{key}']" in source or f"plan(cfg_file)['{key}']" in source)

    def test_the_switches_are_checked_before_the_markets_run(self):
        tree = ast.parse(WORKFLOW.read_text(encoding='utf-8'))
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, 'attr', '') == 'plan']
        self.assertTrue(calls)
        self.assertLess(min(c.lineno for c in calls), 200)

    def test_every_shipped_configuration_declares_every_switch(self):
        for path in sorted((ROOT / 'examples').glob('*/config/*.yaml')):
            with self.subTest(config=path.name):
                viz = yaml.safe_load(path.read_text(encoding='utf-8'))['visualization']
                fs.read(viz)
                for key in (fs.MASTER,) + tuple(fs.FOLDERS):
                    self.assertIn(key, viz)


if __name__ == '__main__':
    unittest.main()
