"""Market sheets of the load duration curve workbook: costs, flexibility and residual network problems.

Three sheets, one row per hour the market studied and a last row with the total:

* ``Market by hour``: total cost, procurement cost, alpha and beta penalties; available and procured upward and
  downward flexibility (P, Q, S; each procured column beside its available column); congestion, overvoltage and undervoltage before and after the market;
* ``Available flex by type``: available and procured upward and downward flexibility of loads, generators and
  storage (P, Q, S);
* ``Market totals``: the totals only (no hours), every flexibility value in MVAh.

Sources, all written by every market run: ``<case>/market_inputs/FSP*_init*.xlsx`` (offers of the first market
stage), ``<case>/FinalNetSettlement.csv`` (final net activation and payments of main and corrective market), the
final market result workbook (alpha and beta of the last market stage), the pre-market time series and the final
AC power flow.  Needs only pandas and numpy.
"""

import glob
import os

import numpy as np
import pandas as pd

SHEET_HOURLY = "Market by hour"
SHEET_TYPES = "Available flex by type"
SHEET_TOTALS = "Market totals"
CATEGORY_NAMES = {"load": "Load", "sgen": "Generation", "gen": "Generation", "storage": "Storage"}
TYPE_ORDER = ("Load", "Generation", "Storage")
FLEX = (("p", "P", "MWh"), ("q", "Q", "Mvarh"), ("s", "S", "MVAh"))
DIRECTIONS = (("up", "upward"), ("down", "downward"))
LOADING = (("line_loading_percent", "line"), ("trafo_loading_percent", "trafo"),
           ("trafo3w_loading_percent", "trafo3w"))

NOTES = [
    f"{SHEET_HOURLY}, {SHEET_TYPES}: one row per hour the market studied; the last row is the total of these hours.",
    f"{SHEET_TOTALS}: the totals of the same hours, every flexibility value as apparent power in MVAh.",
    "Total cost = procurement cost + alpha penalty + beta penalty (the market objective).",
    "Procurement cost: final net settlement of every FSP (FinalNetSettlement.csv), main and corrective market "
    "together, each FSP paid its own bid price.",
    "Alpha penalty: |alpha| x alpha cost, flexibility not served for the voltage constraints; beta penalty: "
    "beta x beta cost, flexibility not served for the congestion constraints; both from the last market stage, "
    "part of the objective but not payments.",
    "Available flexibility: offered upward and downward power of every FSP (offer bounds of the first market "
    "stage, from the pre-market operating point); storage energy limits (state of charge) are not applied.",
    "Procured flexibility: final net activation of every FSP in its final direction.",
    "Upward: more net injection into the network (less consumption, more generation, more discharge); "
    "downward: the opposite.",
    "S of one FSP = sqrt(P^2 + Q^2) of the same direction; type and system values are sums over the FSPs.",
    "One-hour time steps: an hourly value in MW, Mvar or MVA equals the energy in MWh, Mvarh or MVAh.",
    "Congestion: sum over lines and transformers of the loading above the overload limit, as apparent power "
    "[MVA] of the rating; overvoltage / undervoltage: sum over buses of the voltage magnitude above the upper / "
    "below the lower limit [pu], per hour [pu h]; before market = pre-market power flow, residual = final AC power flow.",
]


def _hourly(frame, like=None):
    """A providers x hours sheet with integer hour columns (non-hour columns dropped), or None."""
    if frame is None:
        return None
    frame = frame.copy()
    keep = {}
    for column in frame.columns:
        try:
            keep[column] = int(column)
        except (TypeError, ValueError):
            continue
    frame = frame[list(keep)].rename(columns=keep).apply(pd.to_numeric, errors="coerce")
    frame.index = frame.index.astype(str)
    if like is not None:
        frame = frame.reindex(index=like.index, columns=like.columns)
    return frame


def available_flexibility(market_inputs):
    """Offered upward and downward P and Q of every FSP and hour: columns type, provider, hour, p_up ... q_down."""
    first_stage = {}
    for path in sorted(glob.glob(os.path.join(market_inputs, "FSP*_init*.xlsx"))):
        # Corrective stages add FSP<type>_init<tag>_ACOP<k>.xlsx (remaining capacity): keep the shortest name.
        stem = os.path.splitext(os.path.basename(path))[0]
        key = stem.split("_init", 1)[0]
        if key not in first_stage or len(stem) < len(os.path.splitext(os.path.basename(first_stage[key]))[0]):
            first_stage[key] = path
    parts = []
    for key, path in sorted(first_stage.items()):
        book = pd.read_excel(path, sheet_name=None, index_col=0)
        info_name = next((name for name in book if name.startswith("FSPinfo")), None)
        if info_name is None:
            continue
        suffix = info_name[len("FSPinfo"):]
        w0 = _hourly(book.get("Winit" + suffix))
        if w0 is None:
            continue
        w0 = w0.fillna(0.0)
        r0 = _hourly(book.get("Rinit" + suffix), w0)
        r0 = w0 * 0.0 if r0 is None else r0.fillna(0.0)

        def bound(name, init):
            frame = _hourly(book.get(name + suffix), init)
            return init if frame is None else frame.fillna(init)

        if "WLB_ULim" + suffix in book:
            # Load convention (W is consumption): upward lowers W to its lower bound.
            wub, rub = bound("WUB_DLim", w0), bound("RUB_DLim", r0)
            wlb, rlb = bound("WLB_ULim", w0), bound("RUB_ULim", r0)
            wlb, rlb = wlb.where(wlb <= wub, wub), rlb.where(rlb <= rub, rub)
            flex = {"p_up": w0 - wlb, "p_down": wub - w0, "q_up": r0 - rlb, "q_down": rub - r0}
        else:
            # Generation convention (W is injection): upward raises W to its upper bound.
            wub, wlb = bound("WUB_ULim", w0), bound("WLB_DLim", w0)
            rub, rlb = bound("RUB_ULim", r0), bound("RUB_DLim", r0)
            flex = {"p_up": wub - w0, "p_down": w0 - wlb, "q_up": rub - r0, "q_down": r0 - rlb}

        info = book[info_name]
        info.index = info.index.astype(str)
        raw = info["res_category"] if "res_category" in info.columns else pd.Series("", index=info.index)
        names = raw.reindex(w0.index).fillna("").astype(str).str.strip().str.lower()
        category = names.map(lambda c: CATEGORY_NAMES.get(c, c.capitalize() or "Other"))
        long = pd.DataFrame({key: frame.clip(lower=0.0).stack() for key, frame in flex.items()})
        long.index.names = ["provider", "hour"]
        long = long.reset_index()
        long.insert(0, "type", long["provider"].map(category))
        long.insert(1, "fsp_type", key[len("FSP"):] if key.startswith("FSP") else key)
        parts.append(long)
    if not parts:
        return pd.DataFrame(columns=["type", "fsp_type", "provider", "hour", "p_up", "p_down", "q_up", "q_down"])
    return pd.concat(parts, ignore_index=True)


def procured_flexibility(settlement):
    """Final net upward and downward P and Q of every FSP and hour, and the payments of every hour."""
    table = settlement.copy()
    table["hour"] = pd.to_numeric(table["hour"], errors="coerce")
    table = table[table["hour"].notna()]
    table["hour"] = table["hour"].astype(int)
    final = pd.to_numeric(table["final_net_activation"], errors="coerce").fillna(0.0)
    volume = (pd.to_numeric(table["settled_volume"], errors="coerce").fillna(0.0)
              if "settled_volume" in table.columns else final.abs())
    direction = (table["final_direction"].astype(str) if "final_direction" in table.columns
                 else pd.Series(np.where(final > 0, "upward", np.where(final < 0, "downward", "none")),
                                index=table.index))
    fsp_type = table["fsp_type"].astype(str) if "fsp_type" in table.columns else pd.Series("", index=table.index)
    long = pd.DataFrame({"fsp_type": fsp_type, "provider": table["provider"].astype(str), "hour": table["hour"]})
    for product, letter in (("P", "p"), ("Q", "q")):
        for short, word in DIRECTIONS:
            selected = (table["product"].astype(str) == product) & (direction == word)
            long[f"{letter}_{short}"] = np.where(selected, volume, 0.0)
    long = long.groupby(["fsp_type", "provider", "hour"], as_index=False).sum()
    payments = pd.to_numeric(table["final_net_settlement_cost_eur"], errors="coerce").fillna(0.0)
    return long, payments.groupby(table["hour"]).sum()


def penalties(market_result_file, alpha_cost, beta_cost):
    """Alpha and beta penalty [EUR] of every hour from the final market result workbook."""
    out = {}
    with pd.ExcelFile(market_result_file) as book:
        for key, sheet, cost in (("alpha", "ABS_alpha_primo", alpha_cost), ("beta", "ABS_beta", beta_cost)):
            if sheet not in book.sheet_names:
                out[key] = pd.Series(dtype=float)
                continue
            frame = _hourly(pd.read_excel(book, sheet, index_col=0)).fillna(0.0)
            price = float(cost) if cost is not None else np.nan
            out[key] = frame.abs().sum(axis=0) * price
    return out["alpha"], out["beta"]


def _ratings(net):
    """Rated apparent power [MVA] of the lines, transformers and three-winding transformers."""
    def column(table, name, default=1.0):
        return table[name].astype(float) if name in table.columns else pd.Series(default, index=table.index)

    ratings = {}
    line = net.line
    if len(line):
        vn = net.bus["vn_kv"].reindex(line["from_bus"]).to_numpy(dtype=float)
        ratings["line"] = pd.Series(np.sqrt(3.0) * vn * line["max_i_ka"].to_numpy(dtype=float), index=line.index) \
            * column(line, "df") * column(line, "parallel")
    if len(net.trafo):
        ratings["trafo"] = net.trafo["sn_mva"].astype(float) * column(net.trafo, "df") \
            * column(net.trafo, "parallel")
    if "trafo3w" in net and len(net.trafo3w):
        ratings["trafo3w"] = net.trafo3w["sn_hv_mva"].astype(float)
    return ratings


def network_problems(net, frames, hours, v_min, v_max, line_limit, trafo_limit):
    """Congestion [MVA], overvoltage and undervoltage [pu] of every hour; frames: time steps x elements."""
    ratings = _ratings(net)
    index = pd.Index(hours)
    congestion = pd.Series(0.0, index=index)
    found = False
    for key, table in LOADING:
        frame = frames.get(key)
        if frame is None or table not in ratings:
            continue
        found = True
        frame = frame.reindex(index=index)
        limit = line_limit if table == "line" else trafo_limit
        rating = ratings[table].reindex(frame.columns).fillna(0.0)
        congestion = congestion.add(((frame - limit).clip(lower=0.0) / 100.0 * rating).sum(axis=1), fill_value=0.0)
    if not found:
        congestion = pd.Series(np.nan, index=index)
    vm = frames.get("bus_vm_pu")
    if vm is None:
        nan = pd.Series(np.nan, index=index)
        return congestion, nan, nan
    vm = vm.reindex(index=index)
    over = (vm - float(v_max)).clip(lower=0.0).sum(axis=1, min_count=1)
    under = (float(v_min) - vm).clip(lower=0.0).sum(axis=1, min_count=1)
    return congestion, over, under


def _flex_sums(frame, index):
    """Hourly sums of P, Q and S per direction; S per FSP = sqrt(P^2 + Q^2) of the same direction."""
    frame = frame.copy()
    for short, _ in DIRECTIONS:
        frame[f"s_{short}"] = np.sqrt(frame[f"p_{short}"].astype(float) ** 2 + frame[f"q_{short}"].astype(float) ** 2)
    keys = [f"{letter}_{short}" for letter, _, _ in FLEX for short, _ in DIRECTIONS]
    return frame.groupby("hour")[keys].sum().reindex(index).fillna(0.0)


def _flex_columns(available, procured, index, prefix=""):
    """Available and procured flexibility side by side: per quantity and direction, available then procured."""
    sums = {"available": _flex_sums(available, index), "procured": _flex_sums(procured, index)}
    columns = {}
    for letter, name, unit in FLEX:
        for short, word in DIRECTIONS:
            for stage in ("available", "procured"):
                label = f"{stage} {word} {name} [{unit}]"
                columns[f"{prefix}{label}" if prefix else label[0].upper() + label[1:]] = sums[stage][f"{letter}_{short}"]
    return pd.DataFrame(columns, index=index)


def _with_total(frame, step_label):
    """The hourly table with the hour as first column and a last row 'Total' (sum of the hours)."""
    frame = frame.copy()
    total = frame.sum(axis=0, min_count=1)
    frame.index = frame.index.astype(object)
    frame.loc["Total"] = total
    frame.index.name = step_label
    return frame.reset_index()


def market_sheets(case_root, market_result_file, net, pre_frames, post_frames, v_min, v_max, line_limit=100.0,
                  trafo_limit=100.0, alpha_cost=None, beta_cost=None, as_timesteps=True):
    """The three market sheets as a list of (sheet name, table), and the notes.  Empty when no market ran."""
    settlement_file = os.path.join(case_root, "FinalNetSettlement.csv")
    if not os.path.isfile(settlement_file) or not market_result_file or not os.path.isfile(market_result_file):
        return [], [f"Market sheets not written: no market result in {case_root}."]
    available = available_flexibility(os.path.join(case_root, "market_inputs"))
    procured, payments = procured_flexibility(pd.read_csv(settlement_file))
    alpha, beta = penalties(market_result_file, alpha_cost, beta_cost)
    hours = sorted(set(available["hour"]) | set(procured["hour"]) | set(alpha.index) | set(beta.index))
    if not hours:
        return [], ["Market sheets not written: the market studied no hour."]
    index = pd.Index(hours)
    step_label = "Hour" if as_timesteps else "Scenario"

    procurement = payments.reindex(index).fillna(0.0)
    alpha = alpha.reindex(index).fillna(0.0)
    beta = beta.reindex(index).fillna(0.0)
    hourly = pd.DataFrame({
        "Total cost [EUR]": procurement + alpha + beta,
        "Procurement cost [EUR]": procurement,
        "Alpha penalty, voltage [EUR]": alpha,
        "Beta penalty, congestion [EUR]": beta,
    }, index=index)
    hourly = hourly.join(_flex_columns(available, procured, index))
    before = network_problems(net, pre_frames, hours, v_min, v_max, line_limit, trafo_limit)
    after_frames = {key: (post_frames.get(key) if post_frames.get(key) is not None else pre_frames.get(key))
                    for key in set(pre_frames) | set(post_frames)}
    residual = network_problems(net, after_frames, hours, v_min, v_max, line_limit, trafo_limit)
    for stage, values in (("before market", before), ("residual", residual)):
        congestion, over, under = values
        hourly[f"Congestion {stage} [MVAh]"] = congestion
        hourly[f"Overvoltage {stage} [pu h]"] = over
        hourly[f"Undervoltage {stage} [pu h]"] = under

    # Technology of each procured FSP: from its offer file (FSP type and name), else from its name alone.
    offers = available.drop_duplicates(["fsp_type", "provider"]).set_index(["fsp_type", "provider"])["type"]
    by_name = available.drop_duplicates("provider").set_index("provider")["type"]
    procured = procured.assign(type=offers.reindex(pd.MultiIndex.from_frame(procured[["fsp_type", "provider"]]))
                               .to_numpy())
    procured["type"] = procured["type"].fillna(procured["provider"].map(by_name)).fillna("Other")
    types = list(TYPE_ORDER) + sorted((set(available["type"]) | set(procured["type"])) - set(TYPE_ORDER))
    by_type = pd.DataFrame(index=index)
    for kind in types:
        by_type = by_type.join(_flex_columns(available[available["type"] == kind],
                                             procured[procured["type"] == kind], index, f"{kind}: "))

    totals = hourly.sum(axis=0, min_count=1)
    rows = [
        ("Total cost", totals["Total cost [EUR]"], "EUR"),
        ("Procurement cost", totals["Procurement cost [EUR]"], "EUR"),
        ("Alpha penalty, voltage", totals["Alpha penalty, voltage [EUR]"], "EUR"),
        ("Beta penalty, congestion", totals["Beta penalty, congestion [EUR]"], "EUR"),
        ("Available upward flexibility", totals["Available upward S [MVAh]"], "MVAh"),
        ("Available downward flexibility", totals["Available downward S [MVAh]"], "MVAh"),
        ("Procured upward flexibility", totals["Procured upward S [MVAh]"], "MVAh"),
        ("Procured downward flexibility", totals["Procured downward S [MVAh]"], "MVAh"),
        ("Congestion before market", totals["Congestion before market [MVAh]"], "MVAh"),
        ("Residual congestion", totals["Congestion residual [MVAh]"], "MVAh"),
        ("Voltage problem before market (overvoltage + undervoltage)",
         totals["Overvoltage before market [pu h]"] + totals["Undervoltage before market [pu h]"], "pu h"),
        ("Residual voltage problem (overvoltage + undervoltage)",
         totals["Overvoltage residual [pu h]"] + totals["Undervoltage residual [pu h]"], "pu h"),
        (f"{step_label}s studied by the market", len(hours), "count"),
    ]
    sheets = [
        (SHEET_HOURLY, _with_total(hourly, step_label)),
        (SHEET_TYPES, _with_total(by_type, step_label)),
        (SHEET_TOTALS, pd.DataFrame(rows, columns=["Quantity", "Value", "Unit"])),
    ]
    notes = list(NOTES)
    if alpha_cost is None or beta_cost is None:
        notes.append("Alpha or beta cost not given: the penalties are left empty.")
    return sheets, notes
