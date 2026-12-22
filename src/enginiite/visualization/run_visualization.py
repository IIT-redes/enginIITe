"""Every figure of a platform run, in one module called by main.py.

The visualization blocks of main.py were moved here
without changing what they draw, the order in which they draw it, or the folders they write to.  main.py calls:

    import enginiite.visualization.run_visualization as viz

    viz.set_window_mode(params_dict)        # once, after the parameters are read
    viz.case_figures(...)                   # after each case (product, voltage level, bid depth)
    viz.bundle_figures(...)                 # after all cases, before the KPI workbook
    viz.after_kpis(...)                     # after the KPI workbook
    viz.report_stage_times()                # at the very end

Which figure folders are drawn is decided by plan(cfg_file), from the visualization section of the YAML file
(figure_switches.py).
"""
import os
import time
from contextlib import contextmanager

import enginiite.visualization.plot_network as plot_net
import enginiite.visualization.market_analytics as mkt_viz
import enginiite.visualization.load_duration_curves as ldc_viz
import enginiite.visualization.oltc_figures as oltc_viz
import enginiite.visualization.network_consistency_audit as consistency_viz
import enginiite.visualization.consistency_check as kpi_consistency_viz
from enginiite.visualization import technical_accuracy as tech_viz
from enginiite.visualization import window_mode
from enginiite.visualization import figure_switches
from enginiite.visualization.showcase import generate_showcase


# ------------------------------------------------------------------------------------------------ plan
# The visualization YAML is read here and in figure_switches.py, nowhere else.
#   figures                 master switch: False draws no figure at all, True lets the folder keys decide
#   <folder key>            one key per output folder, named after the folder (see figure_switches.FOLDERS);
#                           False never draws that folder, an absent key follows the master switch
#   load_duration_curves    its own block; with figures False only its workbook (data) is written
def plan(cfg_file):
    """Return which figure folders this run draws, as a dict of booleans (and set them for the figure modules)."""
    viz_cfg = cfg_file.get('visualization', {}) or {}
    switches = figure_switches.configure(viz_cfg)
    result = dict(switches['folders'])
    result['figures'] = switches['figures']
    return result


# ------------------------------------------------------------------------------------------------ stage timer
# A run ends with several hundred figures; the timer records how long each figure stage takes and prints a
# ranked summary at the end, so that tuning targets the stage that is really slow.
class StageTimer:
    def __init__(self):
        self.marks = []
        self.t0 = time.time()

    @contextmanager
    def stage(self, name):
        start = time.time()
        try:
            yield
        finally:
            self.marks.append((name, time.time() - start))

    def report(self):
        if not self.marks:
            return
        total = time.time() - self.t0
        width = max(len(n) for n, _ in self.marks)
        print()
        print("=" * (width + 26))
        print("STAGE TIMING (slowest first)".center(width + 26))
        print("=" * (width + 26))
        for name, seconds in sorted(self.marks, key=lambda x: -x[1]):
            share = 100.0 * seconds / total if total > 0 else 0.0
            print("  {name:<{w}s} {sec:8.1f} s  {share:5.1f}%".format(name=name, w=width, sec=seconds, share=share))
        print("  {name:<{w}s} {sec:8.1f} s".format(name="TOTAL RUN".ljust(width), w=width, sec=total))
        print("=" * (width + 26))


STAGE_TIMER = StageTimer()


def report_stage_times():
    STAGE_TIMER.report()


# ------------------------------------------------------------------------------------------------ window mode
def set_window_mode(params_dict):
    """Declare once whether the simulation windows are consecutive time steps or independent scenarios.

    Every figure reads this to decide whether a market index may pool the windows or must stay inside one.
    """
    window_mode.set_window_mode(params_dict['window_as_timesteps'])
    print('Simulation windows are interpreted as: {mode}'.format(
        mode='consecutive time steps of one scenario'
        if params_dict['window_as_timesteps'] else 'independent scenarios'))


# ------------------------------------------------------------------------------------------------ one case
def case_figures(cfg_file, file_cfg_name, path_dict, params_dict, net, ts_results, fsp_dict, prod,
                 output_root, output_ts_root, market_file, market_tag, v_min, v_max):
    """Draw the figures of one case into <case>/visualization/.

    net, ts_results: the network and its pre-market time series; output_root, output_ts_root: the case folder and
    its post-market time series; market_file: the market result file (ModelOut[0]); market_tag: the full tag of
    the case, e.g. SB72_CMVC_PQ_VL01_F01_SK01_BIG.
    """
    print("DEBUG full_market_tag for visualization:", market_tag)
    viz_cfg = cfg_file.get('visualization', {}) or {}
    viz_plan = plan(cfg_file)
    visual_root = os.path.join(output_root, 'visualization')      # every family writes its own subfolder here
    os.makedirs(visual_root, exist_ok=True)
    pre_ts_root = path_dict['ts_out_root']
    market_result_file = market_file if os.path.isabs(market_file) else os.path.join(output_root, market_file)

    # 1. Topology: base, pre-market and post-market pages and the comparison dashboard (network_topology).
    if viz_plan['network_topology']:
        prod_for_topology = 'PQ' if 'PQ' in fsp_dict else prod   # PQ holds the complete FSP set
        plot_net.plot_base_pre_post_topology_bundle_html(
            net=net,
            ts_res=ts_results,
            post_market_folder=output_ts_root,
            hour=int(viz_cfg.get('interactive_pf_hour', 0)),
            output_folder=visual_root,
            market_tag=market_tag,
            fsp_data=fsp_dict[prod_for_topology] if viz_cfg.get('plot_fsp_resources', True) else None,
            file_cfg_name=file_cfg_name.replace('.yaml', ''),
            create_base_static_topology=True,
            create_base_topology_html=True,
            create_pre_market_html=True,
            create_post_market_html=True,
            create_comparison_dashboard=True,
            label_mode=viz_cfg.get('topology_label_mode', 'compact'),
            show_bus_labels=viz_cfg.get('show_bus_labels', True),
            show_resource_table=viz_cfg.get('show_resource_table', False),
            save_png=viz_cfg.get('save_png', True),
            save_pdf=viz_cfg.get('save_pdf', True),
            save_svg=viz_cfg.get('save_svg', False),
            dpi=300,
        )

    # 2. Technical analytics: security envelope, voltage/congestion heat maps, activation, storage
    #    (network_technical_analytics; its accuracy maps go to comparison/technical comparison).
    if viz_plan['network_technical_analytics']:
        with STAGE_TIMER.stage('market analytics (phase 1)'):
            mkt_viz.run_market_analytics_phase1(
                pre_ts_root=pre_ts_root,
                post_ts_root=output_ts_root,
                market_result_file=market_result_file,
                output_folder=visual_root,
                market_tag=market_tag,
                common_output_folder=None,
                vmin=v_min,
                vmax=v_max,
                loading_limit=100.0,
                physical_loading_limit=None,
                cm_detection_limit=params_dict['current_detection_limit'],
                opt_loading_target=params_dict['current_optimization_target'])

    # 3. Load duration curves before and after the market, with the Excel data (block load_duration_curves).
    #    With figures False only the workbook is written: it is data, not a figure.
    try:
        with STAGE_TIMER.stage('load duration curves'):
            ldc_viz.draw_load_duration_curves(
                net=net,
                ts_results=ts_results,
                output_folder=os.path.join(visual_root, 'network_technical_analytics', 'load_duration_curves'),
                v_min=v_min,
                v_max=v_max,
                line_limit=params_dict['line_overload_limit'],
                trafo_limit=params_dict['trafo_overload_limit'],
                post_ts_root=output_ts_root,
                as_timesteps=params_dict.get('window_as_timesteps', True),
                save_png=viz_cfg.get('save_png', True),
                save_pdf=viz_cfg.get('save_pdf', True),
                save_svg=viz_cfg.get('save_svg', False),
                settings=viz_cfg.get('load_duration_curves'),
                case_root=output_root,
                market_result_file=market_result_file,
                alpha_cost=params_dict.get('alpha_cost'),
                beta_cost=params_dict.get('beta_cost'),
                draw_figures=viz_plan['figures'])
    except Exception as exc:
        print(f"[Load duration curves] Skipped: {exc}")

    # 4. Technical comparison: the scenarios of the study side by side (technical_comparison). Every case redraws
    #    it with the sibling scenarios that have finished, so the last case leaves the whole comparison.
    if viz_plan['technical_comparison']:
        with STAGE_TIMER.stage('technical comparison figures'):
            tech_viz.technical_comparison(
                pre_ts_root=pre_ts_root,
                post_ts_root=output_ts_root,
                market_result_file=market_result_file,
                output_folder=visual_root,
                market_tag=market_tag,
                vmin=v_min,
                vmax=v_max,
            )

    # 5. Showcase: storage state of charge, congestion by asset and voltage by bus (showcase).
    if viz_plan['showcase']:
        try:
            with STAGE_TIMER.stage('showcase figures'):
                generate_showcase(
                    pre_ts_root=pre_ts_root,
                    post_ts_root=output_ts_root,
                    market_result_file=market_result_file,
                    output_folder=visual_root,
                    market_tag=market_tag,
                    vmin=v_min,
                    vmax=v_max,
                    loading_limit=100.0,
                )
        except Exception as exc:
            print(f"[Showcase] Visualization skipped: {exc}")


def oltc_figures(cfg_file, params_dict, output_root, oltc_settings, oltc_taps):
    """OLTC figure of one case (tap position and controlled-bus voltage), switch network_technical_analytics."""
    viz_plan = plan(cfg_file)
    if not (viz_plan['figures'] and viz_plan['network_technical_analytics']):
        return
    viz_cfg = cfg_file.get('visualization', {}) or {}
    formats = [ext for ext, flag in (('png', viz_cfg.get('save_png', True)), ('pdf', viz_cfg.get('save_pdf', True)),
                                     ('svg', viz_cfg.get('save_svg', False))) if flag] or ['png']
    try:
        oltc_viz.draw_oltc_figures(
            os.path.join(output_root, 'visualization', 'network_technical_analytics', 'oltc'), oltc_taps,
            oltc_settings, as_timesteps=params_dict.get('window_as_timesteps', True), formats=formats)
    except Exception as exc:
        print(f"[OLTC figures] Skipped: {exc}")


def network_only_figures(cfg_file, params_dict, net, ts_results, output_root, v_min, v_max):
    """Figures of a network-only run (run_market False): the load duration curves of the pre-market power flow."""
    viz_cfg = cfg_file.get('visualization', {}) or {}
    viz_plan = plan(cfg_file)
    try:
        with STAGE_TIMER.stage('load duration curves'):
            ldc_viz.draw_load_duration_curves(
                net=net,
                ts_results=ts_results,
                output_folder=os.path.join(output_root, 'visualization', 'network_technical_analytics',
                                           'load_duration_curves'),
                v_min=v_min,
                v_max=v_max,
                line_limit=params_dict['line_overload_limit'],
                trafo_limit=params_dict['trafo_overload_limit'],
                post_ts_root=None,
                as_timesteps=params_dict.get('window_as_timesteps', True),
                save_png=viz_cfg.get('save_png', True),
                save_pdf=viz_cfg.get('save_pdf', True),
                save_svg=viz_cfg.get('save_svg', False),
                settings=viz_cfg.get('load_duration_curves'),
                draw_figures=viz_plan['figures'])
    except Exception as exc:
        print(f"[Load duration curves] Skipped: {exc}")


# ------------------------------------------------------------------------------------------------ all cases
def bundle_figures(cfg_file, file_cfg_name, path_dict):
    """Figures of the whole run (all cases), drawn before the KPI workbook: the consistency audit."""
    viz_plan = plan(cfg_file)
    if not viz_plan['figures']:
        print('Visualization plan: figures False, no figure is drawn (the load-duration workbook still follows '
              'load_duration_curves.enabled).')
    else:
        print('Visualization plan, folders drawn: ' + (', '.join(
            key for key in figure_switches.FOLDERS if viz_plan[key]) or 'none'))
    config_path = os.path.join('config', file_cfg_name)
    if viz_plan['network_consistency_audit']:
        try:
            consistency_viz.run_network_consistency_audit(scenario_roots=path_dict['net_out_root'],
                                                          config_path=config_path)
        except Exception as exc:
            print(f"[Network Consistency Audit] Visualization skipped: {exc}")


def after_kpis(cfg_file, path_dict):
    """Steps that need the KPI workbook: the KPI consistency check."""
    if plan(cfg_file)['consistency_check']:
        try:
            outputs = kpi_consistency_viz.run_consistency_check(bundle_root=path_dict['net_out_root'])
            print(f"[KPI Consistency Check] Results saved in: {outputs['output_dir']}")
        except Exception as exc:
            print(f"[KPI Consistency Check] Analysis skipped: {exc}")
