"""On-load tap changer (OLTC) of two-winding transformers.

The module reads the OLTC settings of the YAML file, controls the tap positions in the pre-market power flow, hands
the tap position of every time step to the rest of the run and writes the record of the OLTC operation.

YAML: block ``oltc`` (section 3) and key ``run_market`` (section 2).  The four combinations of the two keys:

    OLTC regulation                       market   oltc.enabled   oltc.control    run_market
    no (taps of the network file)         no       False          -               False
    yes                                   no       True           'rule_based'    False
    no (taps of the network file)         yes      False          -               True
    yes, then the market                  yes      True           'rule_based'    True

With ``oltc.enabled`` False (or no ``oltc`` block) nothing of this module acts and every transformer keeps the tap
position of the network file, so the run is the run of the platform without OLTC.

How the tap positions enter a run with ``oltc.enabled`` True:

1. ``prepare_network`` writes the tap range, the voltage step and the initial tap of every OLTC transformer into the
   network before any copy of it is made, so every later power flow starts from the same transformer data.
2. ``attach_controllers`` adds one ``RuleBasedTapControl`` per OLTC transformer to the pre-market time series
   (control 'rule_based'); parallel transformers (same high-voltage and same low-voltage busbar, bus couplers
   closed) share one controller, so their taps are always equal and no circulating current flows between them
   (``parallel_groups``; key parallel_transformers).  At every time step the controller starts from the tap position the previous time step
   ended with (consecutive time steps) or from the initial tap (independent scenarios), and moves the tap one
   position at a time while the voltage of the controlled bus is outside vm_set_pu +/- deadband_pu / 2.  It stops
   when the voltage is inside the deadband, the tap is at its limit, the operation limit of the time step is
   reached, or the next move would reverse the direction of a move made in the same time step (no hunting).  With
   control 'fixed' the tap stays at the initial tap in every time step.  The tap position of every time step is
   logged by the time series (result trafo/tap_pos, key trafo_tap_pos).
3. The logged tap positions are then held fixed for the rest of the run: the sensitivity matrices of a time step
   are computed at its tap position (sensitivity_factors reads trafo_tap_pos from the time series), and every
   post-clearing AC power flow applies them as a profile (``tap_profile``; run_pf_timeseries key 'trafo_tap').
   The OLTC does not act again after the market.
4. ``reference_time_series`` runs the same pre-market power flow without regulation, and ``write_record`` compares
   both: tap positions and operations, time at the tap limits, and the network criticalities that the OLTC
   resolves, leaves (residual) or introduces (new), in OLTC_Operation.xlsx of every case folder.
"""

import os
import copy as cp
from types import SimpleNamespace

import numpy as np
import pandas as pd
from pandapower.control.basic_controller import Controller

WORKBOOK = 'OLTC_Operation.xlsx'
REFERENCE_FOLDER = 'without_oltc_regulation'
CONTROLS = ('rule_based', 'fixed')
PARALLEL_LEVELS = ('error', 'warn')
PER_TRAFO_KEYS = ('initial_tap', 'tap_min', 'tap_max', 'tap_step_percent', 'controlled_bus')
DEFAULTS = {
    'enabled': False,
    'transformers': None,
    'control': 'rule_based',
    'initial_tap': None,
    'tap_min': None,
    'tap_max': None,
    'tap_step_percent': None,
    'controlled_bus': None,
    'vm_set_pu': 1.0,
    'deadband_pu': 0.03,
    'max_tap_operations_per_step': None,
    'parallel_transformers': 'error',
}


# ------------------------------------------------------------------------------------------------ settings
def flag(value, key):
    """A YAML switch read strictly: True/False, or the text 'True'/'False' (any case)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ('true', 'false'):
        return value.strip().lower() == 'true'
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    raise ValueError(f'{key} must be True or False, not {value!r}')


def run_market(cfg_file):
    """True: the full study with the market; False: the network only (run_market, section 2)."""
    return flag(cfg_file.get('run_market', True), 'run_market')


def read_settings(cfg_file, net):
    """The OLTC settings of the YAML block ``oltc``, checked against the network, or None when it is disabled."""
    block = cfg_file.get('oltc')
    if block is None:
        return None
    if not isinstance(block, dict):
        raise ValueError('oltc must be a mapping (section 3 of the configuration file).')
    unknown = sorted(set(block) - set(DEFAULTS))
    if unknown:
        raise ValueError(f'oltc: unknown key(s) {unknown}; the keys are {sorted(DEFAULTS)}.')
    cfg = {**DEFAULTS, **block}
    if not flag(cfg['enabled'], 'oltc.enabled'):
        return None

    control = str(cfg['control']).strip().lower()
    if control not in CONTROLS:
        raise ValueError(f"oltc.control must be one of {CONTROLS}, not {cfg['control']!r}.")
    refs = cfg['transformers']
    if refs is None or (isinstance(refs, (list, tuple)) and len(refs) == 0):
        raise ValueError('oltc.transformers: name at least one two-winding transformer of the network file.')
    if not isinstance(refs, (list, tuple)):
        refs = [refs]
    trafos = [_trafo_index(net, ref) for ref in refs]
    if len(set(trafos)) != len(trafos):
        raise ValueError(f'oltc.transformers names a transformer twice: {refs}.')
    level = str(cfg['parallel_transformers']).strip().lower()
    if level not in PARALLEL_LEVELS:
        raise ValueError(f"oltc.parallel_transformers must be one of {PARALLEL_LEVELS}, "
                         f"not {cfg['parallel_transformers']!r}.")
    for key in PER_TRAFO_KEYS:
        if isinstance(cfg[key], dict):
            listed = {r for t in trafos for r in (str(net.trafo.at[t, 'name']), t, str(t))}
            stray = [k for k in cfg[key] if k not in listed]
            if stray:
                names = ', '.join(str(net.trafo.at[t, 'name']) for t in trafos)
                raise ValueError(f'oltc.{key}: {stray} is not one of the transformers of oltc.transformers '
                                 f'({names}).')

    vm_set = float(cfg['vm_set_pu'])
    deadband = float(cfg['deadband_pu'])
    if not 0.85 <= vm_set <= 1.15:
        raise ValueError(f'oltc.vm_set_pu must be between 0.85 and 1.15 pu, not {vm_set}.')
    if not 0.0 < deadband < 0.2:
        raise ValueError(f'oltc.deadband_pu must be above 0 and below 0.2 pu, not {deadband}.')
    max_ops = cfg['max_tap_operations_per_step']
    if max_ops is not None:
        if not _whole(max_ops) or int(max_ops) < 1:
            raise ValueError(f'oltc.max_tap_operations_per_step must be a whole number >= 1 or null, not {max_ops!r}.')
        max_ops = int(max_ops)

    s = SimpleNamespace(control=control, trafos=trafos, vm_set=vm_set, deadband=deadband, max_ops=max_ops,
                        parallel_level=level, name={}, side={}, step={}, tap_min={}, tap_max={}, neutral={},
                        file_tap={}, initial={}, bus={}, raise_sign={}, groups=[], parallel=[])
    graph = None
    for t in trafos:
        name = str(net.trafo.at[t, 'name'])
        if 'tap_phase_shifter' in net.trafo.columns and bool(net.trafo.at[t, 'tap_phase_shifter']):
            raise ValueError(f'oltc: transformer {name} is a phase shifter; only voltage-ratio taps are supported.')
        side = net.trafo.at[t, 'tap_side']
        if side not in ('hv', 'lv'):
            raise ValueError(f"oltc: transformer {name} has no tap side (tap_side {side!r}); set 'hv' or 'lv' "
                             'in the network file.')
        neutral = net.trafo.at[t, 'tap_neutral']
        if not _finite(neutral):
            raise ValueError(f'oltc: transformer {name} has no tap_neutral in the network file.')
        step = _per_trafo(cfg['tap_step_percent'], net, t, 'tap_step_percent', net.trafo.at[t, 'tap_step_percent'])
        if not _finite(step) or float(step) == 0.0:
            raise ValueError(f'oltc: transformer {name} needs a non-zero tap_step_percent '
                             '(network file or oltc.tap_step_percent).')
        t_min = _per_trafo(cfg['tap_min'], net, t, 'tap_min', net.trafo.at[t, 'tap_min'])
        t_max = _per_trafo(cfg['tap_max'], net, t, 'tap_max', net.trafo.at[t, 'tap_max'])
        if not (_whole(t_min) and _whole(t_max)) or int(t_min) >= int(t_max):
            raise ValueError(f'oltc: transformer {name} needs whole tap_min < tap_max, not {t_min} and {t_max}.')
        file_tap = net.trafo.at[t, 'tap_pos']
        file_tap = int(round(float(file_tap))) if _finite(file_tap) else int(round(float(neutral)))
        initial = _per_trafo(cfg['initial_tap'], net, t, 'initial_tap', file_tap)
        if not _whole(initial) or not int(t_min) <= int(initial) <= int(t_max):
            raise ValueError(f'oltc: initial tap {initial!r} of transformer {name} must be a whole number between '
                             f'{int(t_min)} and {int(t_max)}.')
        bus_ref = _per_trafo(cfg['controlled_bus'], net, t, 'controlled_bus', None)
        bus = int(net.trafo.at[t, 'lv_bus']) if bus_ref is None else _bus_index(net, bus_ref)
        if bus_ref is not None:
            graph = graph if graph is not None else _graph(net)
            feeder = _feeder(net, t, graph)
            if bus not in feeder:
                shown = ', '.join(str(b) for b in sorted(feeder)[:12]) + (', ...' if len(feeder) > 12 else '')
                raise ValueError(f'oltc.controlled_bus: bus {bus} ({net.bus.at[bus, "name"]}) is not supplied by '
                                 f'transformer {name}, so its tap hardly moves the voltage there. Choose a bus of '
                                 f'its feeder (buses {shown}), or null for its low-voltage bus '
                                 f"{int(net.trafo.at[t, 'lv_bus'])}.")
        s.name[t], s.side[t], s.step[t], s.neutral[t] = name, side, float(step), float(neutral)
        s.tap_min[t], s.tap_max[t], s.file_tap[t], s.initial[t], s.bus[t] = (int(t_min), int(t_max), file_tap,
                                                                              int(initial), bus)
        # +1 when a higher tap position raises the voltage on the low-voltage side, -1 when it lowers it
        s.raise_sign[t] = (1 if side == 'lv' else -1) * (1 if float(step) > 0 else -1)
        if control == 'rule_based' and deadband < abs(float(step)) / 100.0:
            print(f'WARNING oltc: the deadband ({deadband:g} pu) is narrower than one tap step of {name} '
                  f'({abs(float(step)):g} %); the voltage may jump across the deadband (the controller then stops '
                  'instead of reversing).')
    _parallel_check(net, s)
    return s


def _whole(value):
    try:
        return float(value).is_integer()
    except (TypeError, ValueError):
        return False


def _finite(value):
    try:
        return np.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _per_trafo(value, net, t, key, default):
    """A setting that is null (network file), one value for every transformer, or a mapping name/index -> value."""
    if value is None:
        return default
    if isinstance(value, dict):
        for ref in (str(net.trafo.at[t, 'name']), t, str(t)):
            if ref in value:
                return default if value[ref] is None else value[ref]
        return default
    return value


def _trafo_index(net, ref):
    if _whole(ref) and not isinstance(ref, str) and int(ref) in net.trafo.index:
        return int(ref)
    matches = net.trafo.index[net.trafo['name'].astype(str) == str(ref)].tolist()
    if len(matches) == 1:
        return int(matches[0])
    names = ', '.join(net.trafo['name'].astype(str).tolist())
    reason = 'is not unique' if matches else 'is not a two-winding transformer of the network file'
    raise ValueError(f'oltc.transformers: {ref!r} {reason} (transformers: {names}).')


def _bus_index(net, ref):
    if _whole(ref) and not isinstance(ref, str) and int(ref) in net.bus.index:
        return int(ref)
    matches = net.bus.index[net.bus['name'].astype(str) == str(ref)].tolist()
    if len(matches) == 1:
        return int(matches[0])
    reason = 'is not unique' if matches else 'is not a bus of the network file'
    raise ValueError(f'oltc.controlled_bus: {ref!r} {reason}.')


# ------------------------------------------------------------------------------------------------ topology
def _busbars(net):
    """Busbar of every bus: buses joined by closed bus-bus switches (bus couplers) form one busbar."""
    parent = {int(b): int(b) for b in net.bus.index}

    def find(b):
        while parent[b] != b:
            parent[b] = parent[parent[b]]
            b = parent[b]
        return b

    sw = net.switch
    if not sw.empty:
        for _, r in sw[(sw['et'] == 'b') & sw['closed'].astype(bool)].iterrows():
            parent[find(int(r['bus']))] = find(int(r['element']))
    return {b: find(b) for b in parent}


def parallel_groups(net):
    """Groups of parallel two-winding transformers: in service, switches closed, same high-voltage busbar and same
    low-voltage busbar.  Different tap positions within a group drive a circulating current between them."""
    busbar = _busbars(net)
    sw = net.switch
    open_t = set() if sw.empty else set(sw[(sw['et'] == 't') & ~sw['closed'].astype(bool)]['element'].astype(int))
    groups = {}
    for t in net.trafo.index:
        if not bool(net.trafo.at[t, 'in_service']) or int(t) in open_t:
            continue
        key = (busbar[int(net.trafo.at[t, 'hv_bus'])], busbar[int(net.trafo.at[t, 'lv_bus'])])
        groups.setdefault(key, []).append(int(t))
    return [sorted(g) for g in groups.values() if len(g) > 1]


def _graph(net):
    import pandapower.topology as top
    return top.create_nxgraph(net, respect_switches=True, include_trafos=True, include_trafo3ws=True)


def _feeder(net, t, graph):
    """Buses supplied by transformer t: reachable from its low-voltage bus without its high-voltage busbar."""
    import networkx as nx
    busbar = _busbars(net)
    hv = busbar[int(net.trafo.at[t, 'hv_bus'])]
    lv = int(net.trafo.at[t, 'lv_bus'])
    sub = graph.subgraph([b for b in graph.nodes if busbar.get(int(b)) != hv])
    return {int(b) for b in nx.node_connected_component(sub, lv)} if lv in sub else {lv}


def _file_tap(net, t):
    tap = net.trafo.at[t, 'tap_pos']
    return int(round(float(tap))) if _finite(tap) else tap


def _busbar_text(net, buses):
    names = [str(net.bus.at[b, 'name']) if str(net.bus.at[b, 'name']) not in ('', 'nan', 'None') else f'bus {b}'
             for b in sorted(buses)]
    return '/'.join(names[:4]) + ('/...' if len(names) > 4 else '')


def _parallel_check(net, s):
    """Parallel transformers must have equal taps (no circulating current): every member listed with the same tap
    settings and controlled bus; such a group then gets one controller (s.groups).  Otherwise stop the run
    (parallel_transformers 'error') or warn and control each transformer separately ('warn')."""
    busbar = _busbars(net)
    listed = set(s.trafos)
    grouped = set()
    for group in parallel_groups(net):
        inside = [t for t in s.trafos if t in group]
        if not inside:
            continue
        names = [str(net.trafo.at[t, 'name']) for t in group]
        hv = [b for b, k in busbar.items() if k == busbar[int(net.trafo.at[group[0], 'hv_bus'])]]
        lv = [b for b, k in busbar.items() if k == busbar[int(net.trafo.at[group[0], 'lv_bus'])]]
        problems = []
        missing = [t for t in group if t not in listed]
        if missing:
            problems.append(', '.join(f"{net.trafo.at[t, 'name']} is not in oltc.transformers (it would keep tap "
                                      f"{_file_tap(net, t)} of the network file)" for t in missing))
        for attr, label in (('initial', 'initial tap'), ('tap_min', 'tap_min'), ('tap_max', 'tap_max'),
                            ('step', 'tap_step_percent'), ('side', 'tap_side'), ('neutral', 'tap_neutral'),
                            ('bus', 'controlled bus')):
            values = {t: getattr(s, attr)[t] for t in inside}
            # buses joined by closed bus couplers have one voltage: compare the controlled buses by busbar
            compare = {busbar[v] for v in values.values()} if attr == 'bus' else set(values.values())
            if len(compare) > 1:
                problems.append(f'different {label}: ' + ', '.join(f'{s.name[t]} {v}' for t, v in values.items()))
        text = (f"{' and '.join(names)} are parallel (same high-voltage busbar {_busbar_text(net, hv)} and same "
                f"low-voltage busbar {_busbar_text(net, lv)}), so different tap positions drive a circulating "
                f"current between them: {'; '.join(problems)}.")
        if problems and s.parallel_level == 'error':
            raise ValueError('oltc: ' + text + ' List every transformer of the group with the same tap settings '
                             'and controlled bus (they then share one controller and always have the same tap), or '
                             "set oltc.parallel_transformers: 'warn' to run with different taps.")
        if problems:
            print('WARNING oltc: ' + text + ' Each listed transformer gets its own controller '
                  "(parallel_transformers: 'warn').")
            handling = "separate controllers, taps may differ (parallel_transformers: 'warn')"
        else:
            s.groups.append(inside)
            grouped.update(inside)
            handling = 'one controller, equal taps'
        s.parallel.append({'members': group, 'names': names, 'hv': _busbar_text(net, hv),
                           'lv': _busbar_text(net, lv), 'handling': handling,
                           'differences': '; '.join(problems) if problems else 'none'})
    s.groups += [[t] for t in s.trafos if t not in grouped]
    s.groups.sort(key=lambda g: s.trafos.index(g[0]))


# ------------------------------------------------------------------------------------------------ network
def prepare_network(net, s):
    """Write the tap range, the voltage step and the initial tap of every OLTC transformer into the network."""
    for t in s.trafos:
        net.trafo.at[t, 'tap_min'] = s.tap_min[t]
        net.trafo.at[t, 'tap_max'] = s.tap_max[t]
        net.trafo.at[t, 'tap_step_percent'] = s.step[t]
    set_taps(net, s.initial)


def set_taps(net, taps):
    """Set tap positions: taps is a mapping transformer index -> tap position."""
    for t, tap in taps.items():
        net.trafo.at[t, 'tap_pos'] = tap


def tap_profile(ts_results, s, hours):
    """Tap position of every OLTC transformer at the given time steps (rows) as logged by the pre-market time series."""
    taps = ts_results['trafo_tap_pos']
    columns = {str(c): c for c in taps.columns}
    profile = taps.loc[list(hours), [columns[str(t)] for t in s.trafos]].copy()
    profile.columns = list(s.trafos)
    return profile.round().astype(int)


def reference_time_series(net_initial, dict_profiles, s, time_steps, out_root, out_filetype, outputs):
    """The pre-market power flow without OLTC regulation: initial taps ('rule_based') or network-file taps ('fixed')."""
    from enginiite.network import run_network as rnet
    net_ref = cp.deepcopy(net_initial)
    set_taps(net_ref, s.file_tap if s.control == 'fixed' else s.initial)
    print('\n----- Reference power flow without OLTC regulation -----')
    return rnet.run_pf_timeseries(_pp_net=net_ref, _dict_profiles=dict_profiles, _time_steps=time_steps,
                                  _out_root=out_root, _out_filetype=out_filetype, _all_steps=True, _force_ts=True,
                                  **outputs)


# ------------------------------------------------------------------------------------------------ controller
class RuleBasedTapControl(Controller):
    """Conventional OLTC voltage controller for a quasi-static time series (see the module description)."""

    def __init__(self, net, trafos, s, carry, level=1):
        super().__init__(net, in_service=True, order=0, level=level, recycle=False, initial_run=True)
        # one transformer, or a group of parallel transformers moved together (equal taps)
        self.trafos = [int(t) for t in (trafos if isinstance(trafos, (list, tuple)) else [trafos])]
        trafo = self.trafo = self.trafos[0]
        self.bus = s.bus[trafo]
        self.v_high = s.vm_set + s.deadband / 2.0
        self.v_low = s.vm_set - s.deadband / 2.0
        self.tap_min, self.tap_max = s.tap_min[trafo], s.tap_max[trafo]
        self.raise_sign = s.raise_sign[trafo]
        self.initial = s.initial[trafo]
        self.max_ops = s.max_ops
        self.carry = bool(carry)
        self.last_tap = self.initial
        self.records = []
        self._reset(None, self.initial)

    def _reset(self, time, start):
        self.time, self.start_tap, self.moves, self.direction = time, start, 0, 0
        self.v_start, self.stop, self._next, self._need = None, None, None, 0

    def _tap(self, net):
        return int(round(float(net.trafo.at[self.trafo, 'tap_pos'])))

    def _set(self, net, tap):
        for t in self.trafos:
            net.trafo.at[t, 'tap_pos'] = tap

    def time_step(self, net, time):
        start = self.last_tap if (self.carry and self.records) else self.initial
        self._set(net, start)
        self._reset(time, start)

    def is_converged(self, net):
        vm = float(net.res_bus.at[self.bus, 'vm_pu'])
        if self.v_start is None:
            self.v_start = vm
        if vm > self.v_high:
            need = -1
        elif vm < self.v_low:
            need = 1
        else:
            self.stop = 'inside the deadband'
            return True
        if self.direction and need != self.direction:
            self.stop = 'deadband crossed (no reversal within a time step)'
            return True
        new_tap = self._tap(net) + need * self.raise_sign
        if new_tap < self.tap_min or new_tap > self.tap_max:
            self.stop = 'at the tap limit'
            return True
        if self.max_ops is not None and self.moves >= self.max_ops:
            self.stop = 'operation limit of the time step'
            return True
        self._next, self._need = new_tap, need
        return False

    def control_step(self, net):
        self._set(net, self._next)
        self.moves += 1
        self.direction = self._need

    def finalize_step(self, net, time):
        tap = self._tap(net)
        vm = float(net.res_bus.at[self.bus, 'vm_pu'])
        for t in self.trafos:
            self.records.append({'time step': time, 'transformer': t, 'tap at start': self.start_tap,
                                 'tap': tap, 'operations': self.moves, 'v start': self.v_start, 'v end': vm,
                                 'result': self.stop or 'inside the deadband'})
        self.last_tap = tap


def attach_controllers(net, s, carry):
    """One RuleBasedTapControl per OLTC transformer or group of parallel transformers (control 'rule_based');
    carry: consecutive time steps."""
    if s.control != 'rule_based':
        return []
    return [RuleBasedTapControl(net, group, s, carry) for group in s.groups]


def collect_records(controllers, s, ts_results):
    """Tap record per time step and transformer (rule-based controllers, or the fixed taps of the time series)."""
    if controllers:
        rows = [row for ctrl in controllers for row in ctrl.records]
        return pd.DataFrame(rows)
    taps = tap_profile(ts_results, s, ts_results['trafo_tap_pos'].index)
    vm = ts_results['bus_vm_pu']
    rows = []
    for t in s.trafos:
        v = _bus_series(vm, s.bus[t])
        for time in taps.index:
            rows.append({'time step': time, 'transformer': t, 'tap at start': int(taps.at[time, t]),
                         'tap': int(taps.at[time, t]), 'operations': 0, 'v start': v.get(time, np.nan),
                         'v end': v.get(time, np.nan), 'result': 'fixed tap'})
    return pd.DataFrame(rows)


def _bus_series(vm, bus):
    columns = {str(c): c for c in vm.columns}
    return vm[columns[str(bus)]] if str(bus) in columns else pd.Series(np.nan, index=vm.index)


# ------------------------------------------------------------------------------------------------ record
CATEGORIES = (
    # label, time-series key, which side of the limit is a criticality, which limit
    ('Undervoltage (bus)', 'bus_vm_pu', 'below', 'v_min'),
    ('Overvoltage (bus)', 'bus_vm_pu', 'above', 'v_max'),
    ('Overload (line)', 'line_loading_percent', 'above', 'line'),
    ('Overload (transformer)', 'trafo_loading_percent', 'above', 'trafo'),
    ('Overload (three-winding transformer)', 'trafo3w_loading_percent', 'above', 'trafo'),
)
ELEMENT_TABLE = {'bus_vm_pu': 'bus', 'line_loading_percent': 'line', 'trafo_loading_percent': 'trafo',
                 'trafo3w_loading_percent': 'trafo3w'}


def criticality_tables(ts_with, ts_without, net, limits):
    """Criticality cells (element x time step outside its limit) with and without OLTC regulation.

    Returns (by_step, cells, totals): counts per time step and category, one row per criticality cell with its
    status (resolved, residual, new), and the totals per category.
    """
    by_step, cells, totals = [], [], []
    for label, key, side, limit_key in CATEGORIES:
        with_df, without_df = ts_with.get(key), ts_without.get(key)
        if with_df is None or without_df is None or with_df.empty:
            continue
        limit = limits[limit_key]
        without_df = without_df.reindex(index=with_df.index, columns=with_df.columns)
        out_with = (with_df < limit) if side == 'below' else (with_df > limit)
        out_without = (without_df < limit) if side == 'below' else (without_df > limit)
        resolved = out_without & ~out_with
        residual = out_without & out_with
        new = ~out_without & out_with
        exceed_with = ((limit - with_df) if side == 'below' else (with_df - limit)).where(out_with, 0.0)
        exceed_without = ((limit - without_df) if side == 'below' else (without_df - limit)).where(out_without, 0.0)
        unit = 'pu' if key == 'bus_vm_pu' else '%'
        for time in with_df.index:
            by_step.append({'Time step': time, 'Criticality': label,
                            'Without OLTC regulation': int(out_without.loc[time].sum()),
                            'With OLTC': int(out_with.loc[time].sum()), 'Resolved': int(resolved.loc[time].sum()),
                            'Residual': int(residual.loc[time].sum()), 'New': int(new.loc[time].sum())})
        table = ELEMENT_TABLE[key]
        for time, element in zip(*np.where((out_with | out_without).values)):
            time_label, column = with_df.index[time], with_df.columns[element]
            index = int(column)
            status = 'resolved' if resolved.iat[time, element] else ('residual' if residual.iat[time, element]
                                                                      else 'new')
            cells.append({'Time step': time_label, 'Criticality': label, 'Element type': table, 'Index': index,
                          'Name': _element_name(net, table, index), f'Limit': limit,
                          f'Without OLTC regulation': float(without_df.iat[time, element]),
                          f'With OLTC': float(with_df.iat[time, element]), 'Unit': unit, 'Status': status})
        totals.append({'Criticality': label, 'Unit of the excess': 'pu' if unit == 'pu' else 'percentage points',
                       'Cells without OLTC regulation': int(out_without.values.sum()),
                       'Cells with OLTC': int(out_with.values.sum()), 'Resolved': int(resolved.values.sum()),
                       'Residual': int(residual.values.sum()), 'New': int(new.values.sum()),
                       'Time steps with the criticality, without OLTC regulation': int(out_without.any(axis=1).sum()),
                       'Time steps with the criticality, with OLTC': int(out_with.any(axis=1).sum()),
                       'Summed excess beyond the limit, without OLTC regulation': float(exceed_without.values.sum()),
                       'Summed excess beyond the limit, with OLTC': float(exceed_with.values.sum())})
    return pd.DataFrame(by_step), pd.DataFrame(cells), pd.DataFrame(totals)


def _element_name(net, table, index):
    try:
        return str(net[table].at[index, 'name'])
    except (KeyError, ValueError):
        return str(index)


def tap_table(records, s, ts_without):
    """One row per time step and OLTC transformer: tap, operations, limits and the controlled-bus voltage."""
    if records is None or records.empty:
        return pd.DataFrame()
    vm_without = ts_without.get('bus_vm_pu') if ts_without is not None else None
    rows = []
    for _, r in records.sort_values(['transformer', 'time step']).iterrows():
        t = int(r['transformer'])
        tap = int(r['tap'])
        at_limit = 'tap_min' if tap == s.tap_min[t] else ('tap_max' if tap == s.tap_max[t] else '')
        v_ref = _bus_series(vm_without, s.bus[t]).get(r['time step'], np.nan) if vm_without is not None else np.nan
        rows.append({'Time step': r['time step'], 'Transformer': s.name[t], 'Controlled bus': s.bus[t],
                     'Tap at the start of the time step': int(r['tap at start']), 'Tap position': tap,
                     'Tap operations': int(r['operations']), 'At tap limit': at_limit,
                     'Controlled-bus voltage without OLTC regulation [pu]': v_ref,
                     'Controlled-bus voltage before the control action [pu]': r['v start'],
                     'Controlled-bus voltage after the control action [pu]': r['v end'],
                     'Control result': r['result']})
    return pd.DataFrame(rows)


def summary_table(taps, s):
    rows = []
    for t in s.trafos:
        part = taps[taps['Transformer'] == s.name[t]]
        n = len(part)
        rows.append({'Transformer': s.name[t], 'Controlled bus': s.bus[t], 'Control': s.control,
                     'Initial tap': s.initial[t], 'Network-file tap': s.file_tap[t],
                     'Tap range': f'{s.tap_min[t]} to {s.tap_max[t]}', 'Voltage step per tap [%]': s.step[t],
                     'Lowest tap used': int(part['Tap position'].min()) if n else np.nan,
                     'Highest tap used': int(part['Tap position'].max()) if n else np.nan,
                     'Tap operations in total': int(part['Tap operations'].sum()) if n else 0,
                     'Time steps with tap operations': int((part['Tap operations'] > 0).sum()) if n else 0,
                     'Time steps at tap_min': int((part['At tap limit'] == 'tap_min').sum()) if n else 0,
                     'Time steps at tap_max': int((part['At tap limit'] == 'tap_max').sum()) if n else 0,
                     'Share of time steps at a tap limit [%]': (100.0 * (part['At tap limit'] != '').sum() / n)
                     if n else np.nan,
                     'Time steps in the record': n})
    return pd.DataFrame(rows)


def parallel_table(s, taps, net):
    """One row per group of parallel transformers with an OLTC: handling, differing settings, tap differences."""
    if not s.parallel:
        return pd.DataFrame({'Note': ['No OLTC transformer has a parallel transformer in this network file '
                                      '(same high-voltage and same low-voltage busbar).']})
    rows = []
    for g in s.parallel:
        wide = pd.DataFrame({name: (taps[taps['Transformer'] == name].set_index('Time step')['Tap position']
                                    if name in set(taps['Transformer']) else None)
                             for name in g['names']}) if not taps.empty else pd.DataFrame()
        for t, name in zip(g['members'], g['names']):
            if not wide.empty and wide[name].isna().all():
                wide[name] = _file_tap(net, t)          # not listed: keeps the network-file tap
        spread = (wide.max(axis=1) - wide.min(axis=1)) if not wide.empty else pd.Series(dtype=float)
        rows.append({'Transformers': ', '.join(g['names']), 'High-voltage busbar': g['hv'],
                     'Low-voltage busbar': g['lv'], 'Handling': g['handling'],
                     'Settings that differ': g['differences'],
                     'Time steps with different taps': int((spread > 0).sum()),
                     'Largest tap difference': int(spread.max()) if len(spread) else 0})
    return pd.DataFrame(rows)


def write_record(case_root, s, records, net, ts_with, ts_without, v_min, v_max, line_limit, trafo_limit,
                 as_timesteps):
    """Write OLTC_Operation.xlsx in the case folder; returns its path and the tap table (for the figure)."""
    limits = {'v_min': float(v_min), 'v_max': float(v_max), 'line': float(line_limit), 'trafo': float(trafo_limit)}
    taps = tap_table(records, s, ts_without)
    by_step, cells, totals = criticality_tables(ts_with, ts_without, net, limits)
    summary = summary_table(taps, s)
    step_word = 'time step' if as_timesteps else 'scenario'
    reference = ('the same pre-market power flow with every OLTC transformer at its network-file tap'
                 if s.control == 'fixed' else
                 'the same pre-market power flow with every OLTC transformer held at its initial tap, without '
                 'regulation')
    settings = pd.DataFrame([
        ('Control', s.control),
        ('Voltage set-point vm_set_pu [pu]', s.vm_set),
        ('Deadband deadband_pu [pu] (total width)', s.deadband),
        ('Most tap operations per time step', 'no limit' if s.max_ops is None else s.max_ops),
        ('Parallel transformers with different taps', "stop the run ('error')" if s.parallel_level == 'error'
         else "warn and continue ('warn')"),
        ('Tap position between time steps', 'carried over from the previous time step' if as_timesteps
         else 'every scenario starts from the initial tap'),
        ('Voltage limits for criticalities [pu]', f'{v_min:.3f} to {v_max:.3f}'),
        ('Overload limits for criticalities [%]', f'lines {line_limit:g}, transformers {trafo_limit:g}'),
    ], columns=['Setting', 'Value'])
    notes = pd.DataFrame({'Note': [
        'OLTC = on-load tap changer. With OLTC = the pre-market power flow of this run; without OLTC regulation = '
        + reference + '.',
        f'Tap operations: tap positions moved in the {step_word} (each move is one position, one operation).',
        'Control result: why the controller stopped in that time step: inside the deadband, at the tap limit, '
        'operation limit of the time step, or deadband crossed (the next move would reverse a move of the same '
        'time step).',
        'Criticality cell: one element in one time step outside its limit (detection limits, tolerances '
        'included). Resolved: outside without regulation, inside with OLTC. Residual: outside in both. New: '
        'inside without regulation, outside with OLTC.',
        'Summed excess beyond the limit: the distance beyond the limit summed over the criticality cells '
        '(pu for voltages, percentage points of loading for overloads).',
        'Parallel transformers: same high-voltage and same low-voltage busbar (bus couplers closed). Different '
        'taps drive a circulating current between them, so a group listed with the same settings shares one '
        'controller and always has the same tap (sheet Parallel transformers).',
        'The OLTC acts only in the pre-market power flow. Its tap positions are held fixed in the sensitivity '
        'matrices and in the post-clearing AC power-flow validation of the market (when run_market is True).',
    ]})
    os.makedirs(case_root, exist_ok=True)
    path = os.path.join(case_root, WORKBOOK)
    with pd.ExcelWriter(path, engine='openpyxl') as book:
        summary.to_excel(book, sheet_name='Tap summary', index=False)
        totals.to_excel(book, sheet_name='Criticality totals', index=False)
        taps.to_excel(book, sheet_name='Tap by time step', index=False)
        parallel_table(s, taps, net).to_excel(book, sheet_name='Parallel transformers', index=False)
        by_step.to_excel(book, sheet_name='Criticalities by time step', index=False)
        cells.to_excel(book, sheet_name='Criticality cells', index=False)
        settings.to_excel(book, sheet_name='Settings', index=False)
        notes.to_excel(book, sheet_name='Notes', index=False)
        for sheet in book.sheets.values():
            for column in sheet.columns:
                width = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column)
                sheet.column_dimensions[column[0].column_letter].width = min(max(10, width + 2), 60)
    print(f'[OLTC] Record of the tap operation: {path}')
    return path, taps
