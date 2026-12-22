"""OLTC figure of one case: tap position and controlled-bus voltage per time step, with and without OLTC regulation.

One figure per OLTC transformer, in <case>/visualization/network_technical_analytics/oltc/ (switch
network_technical_analytics).  The data are the sheet 'Tap by time step' of OLTC_Operation.xlsx
(enginiite/network/oltc.py, tap_table), so the figure and the workbook always show the same values.
"""

import os

import numpy as np
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from .load_duration_curves import (FONT, FONT_PT, INK, GRID, PRE_COLOR, POST_COLOR, LIMIT_COLOR,  # noqa: E402
                                   _style_axes, _safe)

FIG_WIDTH_IN = 140 / 25.4
FIG_HEIGHT_IN = 115 / 25.4


def draw_oltc_figures(output_folder, taps, s, as_timesteps=True, formats=("png", "pdf")):
    """Draw one figure per OLTC transformer; taps: oltc.tap_table(); s: oltc.read_settings(). Returns the paths."""
    if taps is None or taps.empty:
        return []
    os.makedirs(output_folder, exist_ok=True)
    saved = []
    v_low, v_high = s.vm_set - s.deadband / 2.0, s.vm_set + s.deadband / 2.0
    for t in s.trafos:
        part = taps[taps["Transformer"] == s.name[t]].sort_values("Time step")
        if part.empty:
            continue
        steps = part["Time step"].tolist()
        x = np.array(steps, dtype=float) if as_timesteps else np.arange(len(steps), dtype=float)
        x_label = "Time step [h]" if as_timesteps else "Scenario"
        with plt.rc_context({"font.family": "serif", "font.serif": [FONT, "Times", "DejaVu Serif"],
                             "font.size": FONT_PT, "pdf.fonttype": 42, "svg.fonttype": "none"}):
            fig, (ax_tap, ax_v) = plt.subplots(2, 1, figsize=(FIG_WIDTH_IN, FIG_HEIGHT_IN), sharex=True)

            ax_tap.step(x, part["Tap position"], where="mid", color=POST_COLOR, linewidth=1.5, zorder=3,
                        label=f"Tap position with OLTC ({int(part['Tap operations'].sum())} tap operations)")
            ax_tap.plot(x, part["Tap position"], linestyle="none", marker="o", markersize=2.6, color=POST_COLOR,
                        zorder=4)
            for value, label in ((s.tap_min[t], "tap_min"), (s.tap_max[t], "tap_max")):
                ax_tap.axhline(value, color=LIMIT_COLOR, linestyle=(0, (1, 1.5)), linewidth=1.0, zorder=2)
                ax_tap.annotate(f"{label} {value}", xy=(1.0, value), xycoords=("axes fraction", "data"),
                                xytext=(2, 0), textcoords="offset points", va="center", fontsize=FONT_PT - 1,
                                color=LIMIT_COLOR)
            ax_tap.set_ylabel("Tap position [-]", fontsize=FONT_PT)
            ax_tap.set_title(f"(a) Tap position of {s.name[t]}", fontsize=FONT_PT + 1, color=INK)
            ax_tap.yaxis.get_major_locator().set_params(integer=True)

            ax_v.axhspan(v_low, v_high, color=GRID, alpha=0.6, linewidth=0, zorder=1,
                         label=f"Deadband {v_low:.3f}-{v_high:.3f} pu (set-point {s.vm_set:.3f} pu)")
            ax_v.plot(x, part["Controlled-bus voltage without OLTC regulation [pu]"], color=PRE_COLOR,
                      linestyle="-", linewidth=1.3, marker="o", markersize=2.4, zorder=3,
                      label="Without OLTC regulation")
            ax_v.plot(x, part["Controlled-bus voltage after the control action [pu]"], color=POST_COLOR,
                      linestyle="-", linewidth=1.5, marker="o", markersize=2.6, zorder=4, label="With OLTC")
            ax_v.set_ylabel("Voltage [pu]", fontsize=FONT_PT)
            ax_v.set_xlabel(x_label, fontsize=FONT_PT)
            ax_v.set_title(f"(b) Voltage of the controlled bus {s.bus[t]}", fontsize=FONT_PT + 1, color=INK)
            if not as_timesteps:
                ax_v.set_xticks(x)
                ax_v.set_xticklabels([str(v) for v in steps])
            elif len(x) <= 48:
                ax_v.set_xticks(np.arange(int(x.min()), int(x.max()) + 1, 2 if len(x) <= 24 else 4))
            for ax in (ax_tap, ax_v):
                _style_axes(ax)
            handles = ax_tap.get_legend_handles_labels()
            more = ax_v.get_legend_handles_labels()
            fig.legend(handles[0] + more[0], handles[1] + more[1], loc="upper center", bbox_to_anchor=(0.5, 0.0),
                       ncol=2, frameon=False, fontsize=FONT_PT)
            fig.tight_layout()
            stem = os.path.join(output_folder, f"OLTC_trafo_{t}_{_safe(s.name[t])}")
            for ext in formats:
                path = f"{stem}.{ext}"
                fig.savefig(path, dpi=300 if ext == "png" else None, bbox_inches="tight")
                saved.append(path)
            plt.close(fig)
    if saved:
        print(f"[OLTC] {len(saved)} figure file(s): {output_folder}")
    return saved
