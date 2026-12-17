"""On/off switches of the figure folders, read from the visualization section of the YAML file.

Two levels:

``figures`` (master switch)
    False: no figure is drawn anywhere, including figures that have no switch of their own.  The load-duration
    workbook is data, not a figure, so it still follows load_duration_curves.enabled.
    True: every folder below is drawn unless its own key is False.

One key per output folder, named after the folder (a space becomes an underscore)
    A folder key set to False is never drawn, whatever the master switch says.  A key that is absent follows the
    master switch.

The state is process-wide and set once per entry point by configure(), as window_mode does, so that the figure
modules can ask enabled(<folder key>) without changing their signatures.  Without configure() every folder is on.
"""

MASTER = "figures"

# key: (folder, where it is written, what it holds)
FOLDERS = {
    # <scenario>/visualization/
    "network_topology": ("network_topology", "scenario", "base, pre-market and post-market topology pages"),
    "network_technical_analytics": ("network_technical_analytics", "scenario",
                                    "voltage and congestion maps, cleared flexibility, storage, not served "
                                    "flexibility"),
    "showcase": ("showcase", "scenario", "state of charge, congestion by asset, voltage by bus"),
    # <run>/comparison/
    "technical_comparison": ("technical comparison", "comparison", "the scenarios of the study side by side"),
    "network_consistency_audit": ("network_consistency_audit", "comparison", "network consistency audit"),
    # <run>/
    "consistency_check": ("ConsistencyCheck", "run", "KPI consistency check across scenarios"),
    "kpi_results": ("KPI_results_<...>", "run", "KPI figures (the KPI workbook is always written)"),
}

# Keys of earlier versions: each is refused with the key that replaces it.
LEGACY = {
    "enabled": MASTER,
    "run_analytics": MASTER,
    "consistency_checks": "network_consistency_audit and consistency_check",
    "run_network_consistency_audit": "network_consistency_audit",
    "run_kpi_consistency_check": "consistency_check",
    "kpi_plots": "kpi_results",
    "run_kpi_plots": "kpi_results",
}

_STATE = {"figures": True, "folders": {key: True for key in FOLDERS}}


def flag(value, key):
    """A YAML switch read strictly: true/false, or the text 'True'/'False' (any case)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ValueError(f"visualization.{key} must be True or False, not {value!r}")


def read(viz_cfg):
    """The switches of one visualization section: {'figures': bool, 'folders': {key: bool}}."""
    viz_cfg = viz_cfg or {}
    old = [key for key in LEGACY if key in viz_cfg]
    if old:
        raise ValueError("visualization: key(s) of an earlier version: "
                         + "; ".join(f"{key} -> use {LEGACY[key]}" for key in old)
                         + ". See docs/reference/configuration.md.")
    master = flag(viz_cfg.get(MASTER, True), MASTER)
    folders = {key: master and flag(viz_cfg.get(key, True), key) for key in FOLDERS}
    return {"figures": master, "folders": folders}


def configure(viz_cfg):
    """Set the switches for every figure drawn afterwards in this process; returns them."""
    switches = read(viz_cfg)
    _STATE.update(figures=switches["figures"], folders=dict(switches["folders"]))
    return switches


def figures():
    return bool(_STATE["figures"])


def enabled(key):
    """True when the folder of this key is drawn."""
    if key not in FOLDERS:
        raise KeyError(f"unknown figure folder key {key!r}")
    return bool(_STATE["folders"].get(key, True))
