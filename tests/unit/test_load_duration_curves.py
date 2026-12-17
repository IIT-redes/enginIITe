"""Unit tests for the load duration curves before and after the market (enginiite.visualization.load_duration_curves)."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

import pandapower as pp
import pandas as pd

from enginiite.visualization import ldc_market_tables as tables
from enginiite.visualization import load_duration_curves as ldc

NET = {'trafo': pd.DataFrame({'name': ['Trafo 0-1', 'Trafo 0-12']}),
       'bus': pd.DataFrame({'name': ['Bus 0', 'Bus 1', 'Bus 2']})}
HOURS = [18, 19]


def series(values):
    return pd.Series(values, index=range(len(values)), dtype=float)


def network():
    net = pp.create_empty_network()
    hv, lv = pp.create_bus(net, vn_kv=110.0), pp.create_bus(net, vn_kv=20.0)
    pp.create_transformer_from_parameters(net, hv, lv, sn_mva=25.0, vn_hv_kv=110.0, vn_lv_kv=20.0, vkr_percent=0.4,
                                          vk_percent=12.0, pfe_kw=14.0, i0_percent=0.07, name='Trafo 0-1')
    return net


def write_offers(path, letter, category, sheets):
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame({'res_category': [category]}, index=['%s1' % letter]).to_excel(writer, sheet_name='FSPinfo_' + letter)
        for name, values in sheets.items():
            pd.DataFrame([values], index=['%s1' % letter], columns=HOURS).to_excel(writer, sheet_name=name + '_' + letter)


def write_case(root):
    """A market case of two hours: one load (A1) and one generator (B1), Trafo 0-1 at 108 % in hour 18."""
    inputs = root / 'market_inputs'
    inputs.mkdir(parents=True)
    write_offers(inputs / 'FSPA_initT.xlsx', 'A', 'load', {'Winit': [2.0, 2.0], 'WLB_ULim': [1.0, 1.5],
                                                          'WUB_DLim': [2.5, 2.0]})
    write_offers(inputs / 'FSPA_initT_ACOP1.xlsx', 'A', 'load', {'Winit': [9.0, 9.0], 'WLB_ULim': [0.0, 0.0],
                                                                'WUB_DLim': [9.0, 9.0]})
    write_offers(inputs / 'FSPB_initT.xlsx', 'B', 'sgen', {'Winit': [1.0, 1.0], 'WUB_ULim': [3.0, 3.0],
                                                          'WLB_DLim': [0.0, 0.5]})
    pd.DataFrame({'hour': [18, 19], 'provider': ['A1', 'B1'], 'fsp_type': ['A', 'B'], 'product': ['P', 'P'],
                  'final_net_activation': [0.8, 0.4], 'settled_volume': [0.8, 0.4],
                  'final_direction': ['upward', 'upward'], 'final_net_settlement_cost_eur': [36.0, 16.0]}
                 ).to_csv(root / 'FinalNetSettlement.csv', index=False)
    result = root / 'model_results.xlsx'
    with pd.ExcelWriter(result) as writer:
        pd.DataFrame([[0.1, 0.0]], columns=HOURS).to_excel(writer, sheet_name='ABS_beta')
        pd.DataFrame([[0.0, 0.0]], columns=HOURS).to_excel(writer, sheet_name='ABS_alpha_primo')
    pre = {'trafo_loading_percent': pd.DataFrame({0: [108.0, 99.0]}, index=HOURS),
           'bus_vm_pu': pd.DataFrame({0: [1.0, 1.0], 1: [1.06, 0.94]}, index=HOURS)}
    post = {'trafo_loading_percent': pd.DataFrame({0: [99.0, 99.0]}, index=HOURS),
            'bus_vm_pu': pd.DataFrame({0: [1.0, 1.0], 1: [1.0, 1.0]}, index=HOURS)}
    return result, pre, post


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

    def test_only_the_workbook_is_written_when_the_figures_are_switched_off(self):
        path = self.draw(self.ts, draw_figures=False)
        self.assertEqual(Path(path), self.root / 'out' / ldc.WORKBOOK)
        self.assertEqual(sorted(p.name for p in (self.root / 'out').iterdir()), [ldc.WORKBOOK])


class MarketSheetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.result, self.pre, self.post = write_case(self.root)

    def sheets(self):
        sheets, _ = tables.market_sheets(str(self.root), str(self.result), network(), self.pre, self.post, 0.95, 1.05,
                                         alpha_cost=100.0, beta_cost=1000.0)
        return dict(sheets)

    def test_the_offers_of_the_first_market_stage_give_the_available_flexibility(self):
        available = tables.available_flexibility(str(self.root / 'market_inputs')).set_index(['provider', 'hour'])
        self.assertEqual(list(available.loc[('A1', 18), ['p_up', 'p_down']]), [1.0, 0.5])
        self.assertEqual(list(available.loc[('B1', 19), ['p_up', 'p_down']]), [2.0, 0.5])
        self.assertEqual(sorted(available['type'].unique()), ['Generation', 'Load'])

    def test_the_total_cost_is_the_procurement_cost_plus_the_penalties(self):
        totals = self.sheets()[tables.SHEET_TOTALS].set_index('Quantity')['Value']
        self.assertAlmostEqual(totals['Procurement cost'], 52.0)
        self.assertAlmostEqual(totals['Beta penalty, congestion'], 100.0)
        self.assertAlmostEqual(totals['Alpha penalty, voltage'], 0.0)
        self.assertAlmostEqual(totals['Total cost'], 152.0)
        self.assertAlmostEqual(totals['Available upward flexibility'], 5.5)
        self.assertAlmostEqual(totals['Procured upward flexibility'], 1.2)

    def test_the_congestion_is_the_loading_above_the_limit_times_the_rating(self):
        hourly = self.sheets()[tables.SHEET_HOURLY].set_index('Hour')
        self.assertAlmostEqual(hourly.loc[18, 'Congestion before market [MVAh]'], 2.0)
        self.assertAlmostEqual(hourly.loc['Total', 'Congestion residual [MVAh]'], 0.0)
        self.assertAlmostEqual(hourly.loc[18, 'Overvoltage before market [pu h]'], 0.01)
        self.assertAlmostEqual(hourly.loc[19, 'Undervoltage before market [pu h]'], 0.01)

    def test_the_flexibility_of_each_type_adds_up_to_the_system_flexibility(self):
        sheets = self.sheets()
        hourly, by_type = sheets[tables.SHEET_HOURLY], sheets[tables.SHEET_TYPES]
        for column in ('available upward P [MWh]', 'procured upward P [MWh]'):
            with self.subTest(column=column):
                parts = by_type['Load: ' + column] + by_type['Generation: ' + column] + by_type['Storage: ' + column]
                self.assertEqual(list(parts), list(hourly[column[0].upper() + column[1:]]))

    def test_no_sheet_is_written_without_a_market_result(self):
        sheets, notes = tables.market_sheets(str(self.root / 'missing'), None, network(), self.pre, self.post, 0.95, 1.05)
        self.assertEqual(sheets, [])
        self.assertIn('Market sheets not written', notes[0])

    def test_the_workbook_holds_the_market_sheets_after_the_curves(self):
        post_root = self.root / 'post' / 'res_trafo'
        post_root.mkdir(parents=True)
        self.post['trafo_loading_percent'].to_csv(post_root / 'loading_percent.csv')
        with contextlib.redirect_stdout(io.StringIO()):
            path = ldc.draw_load_duration_curves(network(), self.pre, str(self.root / 'out'), 0.95, 1.05,
                                                 post_ts_root=str(self.root / 'post'), save_pdf=False,
                                                 case_root=str(self.root), market_result_file=str(self.result),
                                                 alpha_cost=100.0, beta_cost=1000.0)
        with pd.ExcelFile(path) as book:
            names = book.sheet_names
        self.assertEqual(names, ['Summary', 'trafo 0', 'bus 1', 'bus 1 deviation', 'Chronological',
                                 tables.SHEET_HOURLY, tables.SHEET_TYPES, tables.SHEET_TOTALS, 'Notes'])


if __name__ == '__main__':
    unittest.main()
