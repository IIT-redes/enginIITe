"""Load duration curves before and after the market, with the Excel data.

Elements (setting ``elements``):

* ``violated`` (default): every line, transformer and bus outside its detection limit in at least one time step of
  the pre-market power flow of the simulation window (loading above the overload limit, voltage magnitude below
  the lower or above the upper limit);
* ``all``: every line, transformer and bus.

Figures per element:

* lines and transformers: load duration curve of the loading;
* buses: voltage duration curve and, with ``voltage_deviation``, voltage deviation duration curve
  (absolute deviation from 1 pu, in % of the nominal voltage).

Each figure holds the curve before the market (pre-market power flow) and the curve after the market (final
AC power flow; the market only changes the time steps it clears, so the other time steps keep their pre-market
value); ``before_market`` and ``after_market`` switch each curve on or off.  The time outside the limits is
shaded.  All curves are also written to one Excel workbook (load_duration_curves.xlsx): a summary, one sheet per
figure with the sorted values and the time step each value comes from, the chronological series and notes.  When
the case folder and the market result file are given, the workbook also holds the market sheets of
ldc_market_tables (costs, available and procured flexibility, residual network problems).

Settings (YAML, visualization -> load_duration_curves): enabled, elements, before_market, after_market,
voltage_deviation; all optional.  The module needs only pandas, numpy, matplotlib and the sibling module
ldc_market_tables, so both can be copied between code bases unchanged.
"""

import os
import re

import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from . import ldc_market_tables  # noqa: E402

WORKBOOK = "load_duration_curves.xlsx"
FIG_WIDTH_IN = 140 / 25.4
FIG_HEIGHT_IN = 85 / 25.4
FONT = "Times New Roman"
FONT_PT = 8.0
INK = "#0b0b0b"
GRID = "#e1e0d9"
PRE_COLOR = "#52514e"
POST_COLOR = "#3D66A8"
LIMIT_COLOR = "#C0504D"
OUTSIDE_FILL = "#F6E0DC"
STAGES = {
    "before": ("Before market", "Before market (pre-market power flow)", PRE_COLOR, "-", 1.5),
    "after": ("After market", "After market (final AC power flow)", POST_COLOR, "--", 1.3),
}
DEFAULTS = {"enabled": True, "elements": "violated", "before_market": True, "after_market": True,
            "voltage_deviation": True}

# key of the time-series dictionary, pandapower table, element label, quantity, unit, result folder, result file
QUANTITIES = (
    ("trafo_loading_percent", "trafo", "Transformer", "Loading", "%", "res_trafo", "loading_percent"),
    ("trafo3w_loading_percent", "trafo3w", "Three-winding transformer", "Loading", "%", "res_trafo3w",
     "loading_percent"),
    ("line_loading_percent", "line", "Line", "Loading", "%", "res_line", "loading_percent"),
    ("bus_vm_pu", "bus", "Bus", "Voltage magnitude", "pu", "res_bus", "vm_pu"),
)


def _settings(settings):
    """The settings with their defaults; text values of the switches are read strictly ('False' is False)."""
    merged = dict(DEFAULTS, **(settings or {}))
    for key in ("enabled", "before_market", "after_market", "voltage_deviation"):
        value = merged[key]
        if isinstance(value, str):
            if value.strip().lower() not in ("true", "false"):
                raise ValueError(f"load_duration_curves.{key} must be True or False, not {value!r}")
            value = value.strip().lower() == "true"
        merged[key] = bool(value)
    merged["elements"] = str(merged["elements"]).strip().lower()
    if merged["elements"] not in ("violated", "all"):
        raise ValueError(f"load_duration_curves.elements must be 'violated' or 'all', not {merged['elements']!r}")
    return merged


def _read_result(root, folder, name):
    """One post-market result table (time steps x elements), or None."""
    if not root:
        return None
    for ext in (".csv", ".xlsx"):
        path = os.path.join(root, folder, name + ext)
        if os.path.isfile(path):
            frame = pd.read_csv(path, index_col=0) if ext == ".csv" else pd.read_excel(path, index_col=0)
            frame.index = frame.index.astype(int)
            frame.columns = frame.columns.astype(int)
            return frame
    return None


def _element_name(net, table, idx, label):
    try:
        name = net[table].at[idx, "name"]
        if isinstance(name, str) and name.strip():
            return name.strip()
    except (KeyError, AttributeError, TypeError):
        pass
    return f"{label} {idx}"


def _outside(series, lower, upper):
    """Boolean series: True where the value is outside the limits (equality is compliant)."""
    mask = pd.Series(False, index=series.index)
    if lower is not None:
        mask |= series < lower
    if upper is not None:
        mask |= series > upper
    return mask


def violated_elements(net, ts_results, v_min, v_max, line_limit=100.0, trafo_limit=100.0, only_violated=True):
    """Elements of the pre-market time series; only those outside their limits in at least one time step when
    only_violated is True."""
    found = []
    for key, table, label, quantity, unit, folder, name in QUANTITIES:
        frame = ts_results.get(key) if ts_results is not None else None
        if frame is None or frame.empty:
            continue
        if table == "bus":
            lower, upper = float(v_min), float(v_max)
        else:
            lower, upper = None, float(line_limit if table == "line" else trafo_limit)
        for idx in frame.columns:
            series = frame[idx].astype(float)
            if not only_violated or _outside(series, lower, upper).any():
                found.append(dict(key=key, table=table, label=label, quantity=quantity, unit=unit,
                                  folder=folder, file=name, index=int(idx), series=series,
                                  name=_element_name(net, table, idx, label), lower=lower, upper=upper))
    return found


def _after_market(element, post_root):
    """The series after the market: the post-market value where the market cleared, the pre-market value elsewhere."""
    post = _read_result(post_root, element["folder"], element["file"])
    if post is None or element["index"] not in post.columns:
        return None
    after = element["series"].copy()
    common = [t for t in post.index if t in after.index]
    if not common:
        return None
    after.loc[common] = post.loc[common, element["index"]].astype(float).values
    return after


def duration_table(series):
    """Values sorted from the highest to the lowest, with the time step each value comes from."""
    ordered = series.sort_values(ascending=False, kind="mergesort")
    n = len(ordered)
    rank = np.arange(1, n + 1)
    return pd.DataFrame({"Rank": rank, "Share of window [%]": np.round(100.0 * rank / n, 4),
                         "Time step": ordered.index.astype(int), "Value": ordered.values})


def _curve(figure, values):
    """Plotted values, the limit each time step violates (NaN when inside the limits) and the extreme value."""
    lower, upper, unit = figure["lower"], figure["upper"], figure["unit"]
    limit = pd.Series(np.nan, index=values.index)
    if upper is not None:
        limit[values > upper] = upper
    if lower is not None:
        limit[values < lower] = lower
    if figure.get("deviation"):
        shown = (values - 1.0).abs() * 100.0
        return shown, (limit - 1.0).abs() * 100.0, f"maximum {shown.max():.2f} %"
    if lower is not None and values.min() < lower:
        return values, limit, f"minimum {_value_text(values.min(), unit)}"
    return values, limit, f"maximum {_value_text(values.max(), unit)}"


def _limit_lines(figure):
    lower, upper = figure["lower"], figure["upper"]
    if figure.get("deviation"):
        below, above = round((1.0 - lower) * 100.0, 6), round((upper - 1.0) * 100.0, 6)
        return [("Limit", above)] if below == above else [("Limit below 1 pu", below), ("Limit above 1 pu", above)]
    if lower is None:
        return [("Limit", upper)]
    return [("Upper limit", upper), ("Lower limit", lower)]


def _style_axes(ax):
    ax.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(labelsize=FONT_PT, colors=INK)


def _limit_text(value, unit):
    return f"{value:g} %" if unit == "%" else f"{value:.3f} pu"


def _value_text(value, unit):
    return f"{value:.1f} %" if unit == "%" else f"{value:.3f} pu"


def _draw(figure, curves, path_stem, step_word, formats):
    """One duration-curve figure; curves: list of (stage, chronological values) with stage 'before' or 'after'."""
    unit = figure["unit"]
    n = len(figure["series"])
    x = np.arange(0, n + 1)
    with plt.rc_context({"font.family": "serif", "font.serif": [FONT, "Times", "DejaVu Serif"],
                         "font.size": FONT_PT, "pdf.fonttype": 42, "svg.fonttype": "none"}):
        fig, ax = plt.subplots(figsize=(FIG_WIDTH_IN, FIG_HEIGHT_IN))
        where = "above the limit" if figure["lower"] is None else "outside the limits"
        for number, (stage, values) in enumerate(curves):
            _, text, color, style, width = STAGES[stage]
            shown, limit, extreme = _curve(figure, values)
            order = shown.sort_values(ascending=False, kind="mergesort").index
            y = np.append(shown[order].values, shown[order].values[-1])
            ax.step(x, y, where="post", color=color, linestyle=style, linewidth=width, zorder=3,
                    label=f"{text}: {int(limit.notna().sum())} {step_word} {where}, {extreme}")
            if n <= 48:
                ax.plot(x[:-1] + 0.5, y[:-1], linestyle="none", marker="o", markersize=2.6, color=color, zorder=4)
            if number == 0:
                lim = np.append(limit[order].values, limit[order].values[-1])
                mask = ~np.isnan(lim)
                if mask.any():
                    ax.fill_between(x, y, pd.Series(lim).ffill().bfill().values, where=mask | np.r_[False, mask[:-1]],
                                    step="post", color=OUTSIDE_FILL, zorder=1, linewidth=0)
        for (label, value), dash in zip(_limit_lines(figure), [(0, (4, 2)), (0, (1, 1.5))]):
            ax.axhline(value, color=LIMIT_COLOR, linestyle=dash, linewidth=1.0, zorder=2,
                       label=f"{label} {_limit_text(value, unit)}")
        ax.set_xlim(0, n)
        if n <= 48:
            ax.set_xticks(np.arange(0, n + 1, 2 if n <= 24 else 4))
        ax.set_xlabel(f"Duration [{step_word}]", fontsize=FONT_PT)
        ax.set_ylabel(f"{figure['quantity']} [{unit}]", fontsize=FONT_PT)
        ax.set_title(f"{figure['kind']}: {figure['name']}", fontsize=FONT_PT + 1, color=INK)
        _style_axes(ax)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=1, frameon=False, fontsize=FONT_PT)
        fig.tight_layout()
        saved = []
        for ext in formats:
            path = f"{path_stem}.{ext}"
            fig.savefig(path, dpi=300 if ext == "png" else None, bbox_inches="tight")
            saved.append(path)
        plt.close(fig)
    return saved


def _safe(text):
    return re.sub(r"[^A-Za-z0-9.-]+", "_", str(text)).strip("_")


def _write_workbook(path, rows, sheets, chronological, notes, market_sheets=()):
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        pd.DataFrame(rows).to_excel(writer, sheet_name="Summary", index=False)
        for sheet, table in sheets:
            table.to_excel(writer, sheet_name=sheet, index=False)
        chronological.to_excel(writer, sheet_name="Chronological")
        for sheet, table in market_sheets:
            table.to_excel(writer, sheet_name=sheet, index=False)
        pd.DataFrame({"Note": notes}).to_excel(writer, sheet_name="Notes", index=False)
        for sheet in writer.sheets.values():
            for column in sheet.columns:
                width = max(len(str(cell.value)) if cell.value is not None else 0 for cell in column)
                sheet.column_dimensions[column[0].column_letter].width = min(max(10, width + 2), 70)


def _figures(element, voltage_deviation):
    """The figures of one element: the load or voltage duration curve, and the voltage deviation curve of a bus."""
    if element["table"] != "bus":
        return [dict(element, kind="Load duration curve", suffix="", sheet="")]
    figures = [dict(element, kind="Voltage duration curve", suffix="", sheet="")]
    if voltage_deviation:
        figures.append(dict(element, kind="Voltage deviation duration curve", quantity="Voltage deviation from 1 pu",
                            unit="%", deviation=True, suffix="_deviation", sheet=" deviation"))
    return figures


def draw_load_duration_curves(net, ts_results, output_folder, v_min, v_max, line_limit=100.0, trafo_limit=100.0,
                              post_ts_root=None, as_timesteps=True, save_png=True, save_pdf=True, save_svg=False,
                              settings=None, case_root=None, market_result_file=None, alpha_cost=None,
                              beta_cost=None, draw_figures=True):
    """Draw the duration curves before and after the market and save the Excel data.

    net: the pandapower network (element names); ts_results: the pre-market time series of the whole window
    (keys bus_vm_pu, line_loading_percent, trafo_loading_percent, trafo3w_loading_percent); v_min, v_max: voltage
    detection limits [pu]; line_limit, trafo_limit: overload detection limits [%]; post_ts_root: folder of the
    post-market time series (res_bus, res_line, res_trafo, ...), or None; as_timesteps: False when each window
    is an independent scenario; settings: the YAML block visualization -> load_duration_curves (enabled, elements,
    before_market, after_market, voltage_deviation), or None for the defaults; case_root, market_result_file: the
    case folder and its final market result workbook, for the market sheets (left out when None); alpha_cost,
    beta_cost: prices of the not served flexibility [EUR per unit of alpha and beta]; draw_figures: False writes
    the workbook only (visualization.figures False).  Returns the path of the workbook, or None when nothing is
    drawn.
    """
    cfg = _settings(settings)
    if not cfg["enabled"] or not (cfg["before_market"] or cfg["after_market"]):
        print("[Load duration curves] Switched off in the settings; nothing drawn.")
        return None
    elements = violated_elements(net, ts_results, v_min, v_max, line_limit, trafo_limit,
                                 only_violated=cfg["elements"] == "violated")
    if not elements:
        print("[Load duration curves] No element outside its limits before the market; nothing drawn.")
        return None
    os.makedirs(output_folder, exist_ok=True)
    step_word = "h" if as_timesteps else "scenarios"
    count_word = "hours" if as_timesteps else "scenarios"
    formats = [ext for ext, flag in (("png", save_png), ("pdf", save_pdf), ("svg", save_svg)) if flag] or ["png"]

    rows, sheets, chrono = [], [], {}
    for element in elements:
        after = _after_market(element, post_ts_root) if cfg["after_market"] else None
        curves = [("before", element["series"])] if cfg["before_market"] else []
        if after is not None:
            curves.append(("after", after))
        if not curves:
            continue
        for figure in _figures(element, cfg["voltage_deviation"]):
            stem = f"LDC_{element['table']}_{element['index']}_{_safe(element['name'])}{figure['suffix']}"
            if draw_figures:
                _draw(figure, curves, os.path.join(output_folder, stem), step_word, formats)

            quantity = f"{figure['quantity']} [{figure['unit']}]"
            n = len(element["series"])
            table = pd.DataFrame({"Rank": np.arange(1, n + 1), f"Duration [{step_word}]": np.arange(1, n + 1),
                                  "Share of window [%]": np.round(100.0 * np.arange(1, n + 1) / n, 4)})
            sheet = f"{element['table']} {element['index']}{figure['sheet']}"[:31]
            row = {"Figure": figure["kind"], "Element type": element["label"], "Index": element["index"],
                   "Name": element["name"], "Quantity": quantity,
                   "Limits": ", ".join(f"{label} {_limit_text(value, figure['unit'])}"
                                       for label, value in _limit_lines(figure))}
            for stage, values in curves:
                word = STAGES[stage][0]
                shown, limit, _ = _curve(figure, values)
                ordered = duration_table(shown)
                table[f"{word}: time step"] = ordered["Time step"].values
                table[f"{word}: {quantity}"] = ordered["Value"].values
                chrono[f"{element['name']}: {figure['quantity'].lower()}, {word.lower()}"] = shown
                row.update({f"{word}: maximum": shown.max(), f"{word}: minimum": shown.min(),
                            f"{word}: {count_word} outside limits": int(limit.notna().sum())})
            row.update({f"{count_word.capitalize()} in window": n, "Sheet": sheet})
            sheets.append((sheet, table))
            rows.append(row)

    chronological = pd.DataFrame(chrono)
    chronological.index.name = "Time step"
    scope = ("every line, transformer and bus outside its detection limit in at least one time step of the "
             "pre-market power flow of the simulation window" if cfg["elements"] == "violated"
             else "every line, transformer and bus of the network")
    notes = [
        f"Elements: {scope}.",
        "Duration curve: the values of the window sorted from the highest to the lowest; the duration of a value "
        f"is the number of {count_word} with at least that value.",
        "Voltage deviation: absolute deviation of the voltage magnitude from 1 pu, in % of the nominal voltage; "
        "a time step is outside the limits when its voltage magnitude is outside the voltage limits.",
        f"Limits: overload {line_limit:g} % (lines), {trafo_limit:g} % (transformers), voltage "
        f"{float(v_min):.3f} pu to {float(v_max):.3f} pu (detection limits, tolerance included).",
        "Before market: pre-market power flow of the simulation window.",
        "After market: final post-clearing AC power flow at the time steps the market cleared; the other time "
        "steps keep their pre-market value, because no flexibility is activated in them.",
        "Settings: " + ", ".join(f"{key} = {cfg[key]}" for key in DEFAULTS) + ".",
    ]
    market = []
    if case_root:
        try:
            pre_frames = {key: ts_results.get(key) for key, *_ in QUANTITIES}
            post_frames = {key: _read_result(post_ts_root, folder, name)
                           for key, _, _, _, _, folder, name in QUANTITIES}
            market, market_notes = ldc_market_tables.market_sheets(
                case_root, market_result_file, net, pre_frames, post_frames, v_min, v_max, line_limit, trafo_limit,
                alpha_cost, beta_cost, as_timesteps)
            notes += market_notes
        except Exception as exc:
            print(f"[Load duration curves] Market sheets skipped: {exc}")
            notes.append(f"Market sheets not written: {exc}")
    path = os.path.join(output_folder, WORKBOOK)
    _write_workbook(path, rows, sheets, chronological, notes, market)
    if draw_figures:
        print(f"[Load duration curves] {len(rows)} figure(s) of {len(elements)} element(s): {path}")
    else:
        print(f"[Load duration curves] Figures switched off; workbook of {len(elements)} element(s) only: {path}")
    return path
