"""Unit tests for the load duration curves before and after the market (enginiite.visualization.load_duration_curves)."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from enginiite.visualization import load_duration_curves as ldc

NET = {'trafo': pd.DataFrame({'name': ['Trafo 0-1', 'Trafo 0-12']}),
       'bus': pd.DataFrame({'name': ['Bus 0', 'Bus 1', 'Bus 2']})}


def series(values):
    return pd.Series(values, index=range(len(values)), dtype=float)


class DurationTableTests(unittest.TestCase):
    def test_the_values_are_sorted_from_the_highest_and_keep_their_time_step(self):
        table = ldc.duration_table(series([50.0, 106.0, 97.0, 106.0, 80.0]))
        self.assertEqual(list(table['Value']), [106.0, 106.0, 97.0, 80.0, 50.0])
        self.assertEqual(list(table['Time step']), [1, 3, 2, 4, 0])
        self.assertEqual(list(table['Share of window [%]']), [20.0, 40.0, 60.0, 80.0, 100.0])


class ElementSelectionTests(unittest.TestCase):
    def setUp(self):
        self.ts = {'trafo_loading_percent': pd.DataFrame({0: [90.0, 106.0, 102.0, 97.0], 1: [100.0, 100.0, 99.0, 98.0]}),
                   'bus_vm_pu': pd.DataFrame({0: [1.0, 1.0, 1.0, 1.0], 1: [0.95, 0.94, 0.96, 0.97],
                                              2: [1.04, 1.06, 1.05, 1.03]})}

    def test_only_the_elements_outside_their_limits_are_selected(self):
        found = ldc.violated_elements(NET, self.ts, 0.95, 1.05)
        self.assertEqual([(e['table'], e['index']) for e in found], [('trafo', 0), ('bus', 1), ('bus', 2)])
        self.assertEqual(found[0]['name'], 'Trafo 0-1')

    def test_a_value_equal_to_the_limit_is_inside_the_limits(self):
        found = ldc.violated_elements(NET, self.ts, 0.95, 1.05)
        self.assertNotIn(('trafo', 1), [(e['table'], e['index']) for e in found])

    def test_every_element_is_selected_with_the_setting_all(self):
        found = ldc.violated_elements(NET, self.ts, 0.95, 1.05, only_violated=False)
        self.assertEqual(len(found), 5)


class AfterMarketTests(unittest.TestCase):
    def test_the_market_changes_only_the_time_steps_it_cleared(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'res_trafo'))
            pd.DataFrame({0: [97.0, 99.0]}, index=[1, 2]).to_csv(os.path.join(root, 'res_trafo', 'loading_percent.csv'))
            element = dict(folder='res_trafo', file='loading_percent', index=0, series=series([90.0, 106.0, 102.0, 97.0]))
            after = ldc._after_market(element, root)
        self.assertEqual(list(after), [90.0, 97.0, 99.0, 97.0])

    def test_without_post_market_results_there_is_no_after_market_curve(self):
        element = dict(folder='res_trafo', file='loading_percent', index=0, series=series([90.0, 106.0]))
        self.assertIsNone(ldc._after_market(element, None))


class SettingsTests(unittest.TestCase):
    def test_the_defaults_apply_to_missing_keys(self):
        self.assertEqual(ldc._settings(None), ldc.DEFAULTS)

    def test_a_switch_written_as_text_is_read_strictly(self):
        self.assertFalse(ldc._settings({'after_market': 'False'})['after_market'])
        with self.assertRaises(ValueError):
            ldc._settings({'after_market': 'no'})

    def test_an_unknown_choice_of_elements_is_rejected(self):
        with self.assertRaises(ValueError):
            ldc._settings({'elements': 'some'})


class DrawTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        post = self.root / 'post' / 'res_trafo'
        post.mkdir(parents=True)
        pd.DataFrame({0: [97.0, 99.0]}, index=[1, 2]).to_csv(post / 'loading_percent.csv')
        self.ts = {'trafo_loading_percent': pd.DataFrame({0: [90.0, 106.0, 102.0, 97.0], 1: [60.0, 61.0, 62.0, 63.0]})}

    def draw(self, ts, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return ldc.draw_load_duration_curves(NET, ts, str(self.root / 'out'), 0.95, 1.05,
                                                 post_ts_root=str(self.root / 'post'), save_pdf=False, **kwargs)

    def test_one_figure_and_one_workbook_are_written_for_an_overloaded_transformer(self):
        path = self.draw(self.ts)
        self.assertEqual(Path(path), self.root / 'out' / ldc.WORKBOOK)
        self.assertEqual(sorted(p.name for p in (self.root / 'out').glob('*.png')), ['LDC_trafo_0_Trafo_0-1.png'])
        summary = pd.read_excel(path, sheet_name='Summary')
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary.loc[0, 'Before market: hours outside limits'], 2)
        self.assertEqual(summary.loc[0, 'After market: hours outside limits'], 0)
        self.assertEqual(summary.loc[0, 'Before market: maximum'], 106.0)
        self.assertEqual(summary.loc[0, 'After market: maximum'], 99.0)
        curve = pd.read_excel(path, sheet_name='trafo 0')
        self.assertEqual(list(curve['Before market: time step']), [1, 2, 3, 0])

    def test_nothing_is_written_when_no_element_is_outside_its_limits(self):
        quiet = {'trafo_loading_percent': self.ts['trafo_loading_percent'][[1]]}
        self.assertIsNone(self.draw(quiet))
        self.assertFalse((self.root / 'out').exists())

    def test_nothing_is_written_when_the_curves_are_switched_off(self):
        self.assertIsNone(self.draw(self.ts, settings={'enabled': False}))
        self.assertFalse((self.root / 'out').exists())


if __name__ == '__main__':
    unittest.main()
