"""On-load tap changer (block oltc) and network-only runs (run_market) on the CIGRE MV network of pandapower."""
import contextlib
import io
import tempfile
import unittest

import pandas as pd
import pandapower as pp
import pandapower.networks as pn
from pandapower.control import run_control

from enginiite.network import oltc
from enginiite.network import run_network as rnet


def cigre():
    """CIGRE MV network with the tap data of the shipped CIGRE examples (pandapower leaves them empty)."""
    net = pn.create_cigre_network_mv(with_der=False)
    for column, value in (('tap_side', 'hv'), ('tap_neutral', 0), ('tap_min', -10), ('tap_max', 10),
                          ('tap_step_percent', 1.5), ('tap_pos', 0), ('tap_phase_shifter', False)):
        net.trafo[column] = value
    return net


def settings(net, **block):
    return oltc.read_settings({'oltc': {'enabled': True, 'transformers': ['Trafo 0-1'], **block}}, net)


def control_once(net, s):
    """Prepare the network, attach the controller and run one controlled power flow; returns the controller."""
    oltc.prepare_network(net, s)
    (ctrl,) = oltc.attach_controllers(net, s, carry=False)
    with contextlib.redirect_stdout(io.StringIO()):
        run_control(net)
    return ctrl


class SettingsTests(unittest.TestCase):
    def test_missing_or_disabled_block_gives_no_oltc(self):
        net = cigre()
        self.assertIsNone(oltc.read_settings({}, net))
        self.assertIsNone(oltc.read_settings({'oltc': {'enabled': False, 'transformers': ['Trafo 0-1']}}, net))

    def test_unknown_key_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'unknown key'):
            settings(cigre(), set_point=1.0)

    def test_unknown_transformer_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'not a two-winding transformer'):
            oltc.read_settings({'oltc': {'enabled': True, 'transformers': ['Trafo 9-9']}}, cigre())

    def test_initial_tap_outside_the_range_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'initial tap'):
            settings(cigre(), initial_tap=12)

    def test_defaults_come_from_the_network_file(self):
        net = cigre()
        s = settings(net)
        t = s.trafos[0]
        self.assertEqual(s.control, 'rule_based')
        self.assertEqual((s.tap_min[t], s.tap_max[t]), (int(net.trafo.at[t, 'tap_min']), int(net.trafo.at[t, 'tap_max'])))
        self.assertEqual(s.bus[t], int(net.trafo.at[t, 'lv_bus']))
        # tap on the high-voltage side with a positive step: a lower tap raises the low-voltage side
        self.assertEqual(s.raise_sign[t], -1)

    def test_controlled_bus_by_index_or_name(self):
        net = cigre()
        name = str(net.bus.at[7, 'name'])
        self.assertEqual(settings(net, controlled_bus=7).bus[0], 7)
        self.assertEqual(settings(net, controlled_bus=name).bus[0], 7)
        self.assertEqual(settings(net, controlled_bus={'Trafo 0-1': name}).bus[0], 7)

    def test_run_market_defaults_to_true_and_is_read_strictly(self):
        self.assertTrue(oltc.run_market({}))
        self.assertFalse(oltc.run_market({'run_market': False}))
        with self.assertRaises(ValueError):
            oltc.run_market({'run_market': 'no'})


class ControllerTests(unittest.TestCase):
    def test_rule_based_control_brings_the_voltage_into_the_deadband(self):
        net = cigre()
        pp.runpp(net)
        start = float(net.res_bus.at[1, 'vm_pu'])
        s = settings(net, vm_set_pu=round(start + 0.03, 3), deadband_pu=0.02)
        ctrl = control_once(net, s)
        vm = float(net.res_bus.at[1, 'vm_pu'])
        self.assertLessEqual(abs(vm - s.vm_set), s.deadband / 2 + 1e-9)
        self.assertLess(int(net.trafo.at[0, 'tap_pos']), 0)
        self.assertEqual(ctrl.stop, 'inside the deadband')

    def test_tap_limit_stops_the_controller(self):
        net = cigre()
        s = settings(net, vm_set_pu=1.14, deadband_pu=0.02, tap_min=-1, tap_max=1)
        ctrl = control_once(net, s)
        self.assertEqual(int(net.trafo.at[0, 'tap_pos']), -1)
        self.assertEqual(ctrl.stop, 'at the tap limit')

    def test_operation_limit_stops_the_controller(self):
        net = cigre()
        s = settings(net, vm_set_pu=1.14, deadband_pu=0.02, max_tap_operations_per_step=2)
        ctrl = control_once(net, s)
        self.assertEqual(int(net.trafo.at[0, 'tap_pos']), -2)
        self.assertEqual(ctrl.stop, 'operation limit of the time step')

    def test_a_deadband_narrower_than_one_step_never_reverses(self):
        net = cigre()
        pp.runpp(net)
        start = float(net.res_bus.at[1, 'vm_pu'])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            s = settings(net, vm_set_pu=round(start + 0.024, 3), deadband_pu=0.002)
        self.assertIn('WARNING oltc', out.getvalue())
        ctrl = control_once(net, s)
        self.assertEqual(ctrl.stop, 'deadband crossed (no reversal within a time step)')
        self.assertLessEqual(ctrl.moves, 2)

    def test_fixed_control_attaches_no_controller(self):
        net = cigre()
        s = settings(net, control='fixed', initial_tap=-2)
        oltc.prepare_network(net, s)
        self.assertEqual(oltc.attach_controllers(net, s, carry=True), [])
        self.assertEqual(int(net.trafo.at[0, 'tap_pos']), -2)


class TimeSeriesTests(unittest.TestCase):
    def test_tap_profile_is_applied_and_logged(self):
        net = cigre()
        profile = pd.DataFrame({0: [0, -1, -2]}, index=[0, 1, 2])
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()):
            res = rnet.run_pf_timeseries(_pp_net=net, _dict_profiles={'trafo_tap': profile}, _time_steps=[0, 3],
                                         _out_root=root, _out_filetype='.xlsx', _all_steps=True, _force_ts=True,
                                         res_bus=['vm_pu'], trafo=['tap_pos'])
        self.assertEqual([int(v) for v in res['trafo_tap_pos'][0]], [0, -1, -2])
        vm = [float(v) for v in res['bus_vm_pu'][1]]
        self.assertLess(vm[0], vm[1])
        self.assertLess(vm[1], vm[2])

    def test_criticality_tables_classify_resolved_residual_and_new(self):
        net = cigre()
        index = [0, 1]
        bus = {b: [1.0, 1.0] for b in net.bus.index}
        with_oltc, without = dict(bus), dict(bus)
        without[5] = [0.93, 0.93]          # undervoltage in both time steps without regulation
        with_oltc[5] = [1.0, 0.94]         # resolved in step 0, residual in step 1
        with_oltc[6] = [1.06, 1.0]         # new overvoltage in step 0
        zero = {i: [0.0, 0.0] for i in net.line.index}
        trafo = {i: [50.0, 50.0] for i in net.trafo.index}
        ts = lambda vm: {'bus_vm_pu': pd.DataFrame(vm, index=index), 'line_loading_percent': pd.DataFrame(zero, index=index),
                         'trafo_loading_percent': pd.DataFrame(trafo, index=index)}
        _, cells, totals = oltc.criticality_tables(ts(with_oltc), ts(without), net,
                                                   {'v_min': 0.95, 'v_max': 1.05, 'line': 100.0, 'trafo': 100.0})
        self.assertEqual(sorted(cells['Status']), ['new', 'residual', 'resolved'])
        voltage = totals.set_index('Criticality')
        self.assertEqual(int(voltage.at['Undervoltage (bus)', 'Resolved']), 1)
        self.assertEqual(int(voltage.at['Overvoltage (bus)', 'New']), 1)
        self.assertFalse(totals.empty)



def cigre_parallel():
    """CIGRE MV network with a second transformer parallel to Trafo 0-1 (same buses, same tap data)."""
    net = cigre()
    net.trafo.loc[2] = net.trafo.loc[0]
    net.trafo.at[2, 'name'] = 'Trafo 0-1b'
    return net


class ParallelAndFeederTests(unittest.TestCase):
    def test_parallel_groups_are_found(self):
        self.assertEqual(oltc.parallel_groups(cigre_parallel()), [[0, 2]])
        self.assertEqual(oltc.parallel_groups(cigre()), [])

    def test_a_parallel_transformer_left_out_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'are parallel.*Trafo 0-1b is not in oltc.transformers'):
            settings(cigre_parallel())

    def test_different_settings_of_parallel_transformers_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'different initial tap'):
            settings(cigre_parallel(), transformers=['Trafo 0-1', 'Trafo 0-1b'],
                     initial_tap={'Trafo 0-1': -1, 'Trafo 0-1b': 0})

    def test_warn_gives_separate_controllers(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            s = settings(cigre_parallel(), parallel_transformers='warn')
        self.assertIn('WARNING oltc', out.getvalue())
        self.assertEqual(s.groups, [[0]])
        with self.assertRaisesRegex(ValueError, 'parallel_transformers must be'):
            settings(cigre(), parallel_transformers='stop')

    def test_parallel_pair_shares_one_controller_and_keeps_equal_taps(self):
        net = cigre_parallel()
        pp.runpp(net)
        start = float(net.res_bus.at[1, 'vm_pu'])
        s = settings(net, transformers=['Trafo 0-1', 'Trafo 0-1b'], vm_set_pu=round(start + 0.03, 3),
                     deadband_pu=0.02)
        self.assertEqual(s.groups, [[0, 2]])
        ctrl = control_once(net, s)
        self.assertEqual(ctrl.trafos, [0, 2])
        self.assertLess(int(net.trafo.at[0, 'tap_pos']), 0)
        self.assertEqual(int(net.trafo.at[0, 'tap_pos']), int(net.trafo.at[2, 'tap_pos']))
        table = oltc.parallel_table(s, oltc.tap_table(pd.DataFrame(ctrl.records), s, None), net)
        self.assertEqual(int(table.at[0, 'Largest tap difference']), 0)

    def test_controlled_bus_must_be_in_the_feeder_of_its_transformer(self):
        net = cigre()
        both = ['Trafo 0-1', 'Trafo 0-12']
        s = settings(net, transformers=both, controlled_bus={'Trafo 0-1': 7, 'Trafo 0-12': None})
        self.assertEqual((s.bus[0], s.bus[1]), (7, int(net.trafo.at[1, 'lv_bus'])))
        with self.assertRaisesRegex(ValueError, 'not supplied by transformer Trafo 0-12'):
            settings(net, transformers=both, controlled_bus={'Trafo 0-1': None, 'Trafo 0-12': 7})

    def test_every_name_of_a_mapping_must_be_listed(self):
        with self.assertRaisesRegex(ValueError, 'not one of the transformers of oltc.transformers'):
            settings(cigre(), initial_tap={'Trafo 0-12': -1})


if __name__ == '__main__':
    unittest.main()
