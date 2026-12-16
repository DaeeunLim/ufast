"""Draw the validation figure and the fleet-sweep figure of the paper from result files.

    python scripts/make_paper_figures.py --out figs \\
        --validation results/validation results/validation_ref \\
        --fleet results/fleet results/fleet_ref

Each of --validation and --fleet names the folders (or result files) of one experiment:
the U-FAST runs (scripts/run_sweep.py, or ufast-run --results-dir) and, where there are
any, the runs of the baseline simulators (scripts/baseline_reference.py). A figure is
drawn for each of the two options that is given. Needs matplotlib.

validation.{pdf,png} -- U-FAST against the production simulators it is compared with.
    Three panels by lot class (Regular, Hot, SuperHot): lots completed, average cycle
    time and on-time rate in the measurement window. One bar per simulator that has
    results (PySCFabSim, LogiFabSim, U-FAST); the runs of a simulator must be runs of
    one setting. The number above the bars of a lot class is the difference of U-FAST
    from PySCFabSim (in % of the PySCFabSim value; in percentage points for the
    on-time rate). The axis of the lots completed is logarithmic.
fleet_sweep.{pdf,png} -- U-FAST runs that differ in the fleet size only.
    (a) lots completed in the measurement window against the fleet size. Horizontal
        lines: the PySCFabSim runs (a reference that does not come from U-FAST), and
        the mean of all U-FAST runs with --plateau-from vehicles or more (default 50;
        0 leaves this line out). The number at the smallest fleet is its difference
        from PySCFabSim (from the second line if there is no PySCFabSim run); it is
        written beside the point where no curve or line passes (with a thin line to
        the point when it is moved away from it), and left out of the figure when
        there is no such place: the command then prints it.
    (b) the share of equipment starvation that is blocked by transport, and the fleet
        utilization, both in percent.
    Every fleet size has a tick; the label of a tick that would touch the one before
    it (25 beside 20) is left out.

Seeds. With one run per setting the figures show the values. From two runs on they show
the mean, with the 95% confidence interval of the mean (t distribution) as an error bar
or a band, and figures_summary.json has the Welch t-test of every U-FAST value against
the baselines. A fleet size with one run among others with several has no interval:
the band is interrupted there and the script says so.

What must agree. The runs of a figure must have the same dataset, production rule,
length and measurement window (U-FAST: static warm-up + AMHS settling; baselines:
--warmup-days); the script names the first run that differs and draws nothing. A
result without production.window was written by an older version and is refused.

Written to --out, besides the figures (fonts embedded, 300 dpi PNG):
    figures_summary.json    every number that is drawn or printed: per simulator, lot
                            class and fleet size the number of runs, the seeds, the mean
                            and the confidence interval, the differences from the
                            baselines with their tests, and the result files read
The script exits with 0, or with 2 if the results cannot be used for a figure.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ufast.cosim import aggregate, compare  # noqa: E402

UFAST = "U-FAST"
SIMULATORS = ("PySCFabSim", "LogiFabSim", UFAST)
CLASSES = ("Regular", "Hot", "SuperHot")
# grey for the reference, blue and red for the other two: told apart with and without
# colour vision (checked: the blue is stronger than in version 1.0.0 of the figure)
COLORS = {"PySCFabSim": "#9a9a9a", "LogiFabSim": "#2E6DB4", UFAST: "#D9483B"}
INK = "#222222"
SOFT_INK = "#555555"
FULL_WIDTH_IN = 6.6
WINDOW = "production.window"
VALIDATION_KPIS = (("throughput", "Lots completed", "%"),
                   ("avg_cycle_days", "Average cycle time (days)", "%"),
                   ("on_time_pct", "On-time rate (%)", "pp"))
FLEET_KPIS = {"completed": f"{WINDOW}.completed",
              "transport_blocked_starvation_pct": "equipment.transport_blocked_starvation_pct",
              "utilization_pct": "amhs.avg_utilization"}
SAME_IN_A_FIGURE = ("dataset_short", "dispatcher", "days", "measurement_start_days")
TOLERANCE = 1e-6


class FigureError(Exception):
    """Results that cannot be used for a figure."""


# ----------------------------------------------------------------------------- reading

def simulator_of(run: dict) -> str:
    meta = run["meta"]
    if meta.get("mode") == "baseline":
        return str(meta.get("simulator"))
    if meta.get("mode") == "production":
        return UFAST
    return ""


def read_runs(inputs, what: str) -> dict:
    """{simulator: [runs]} of the result files under the inputs."""
    missing = [p for p in inputs if not os.path.exists(p)]
    if missing:
        raise FigureError(f"{what}: {missing[0]} is not there")
    runs = {}
    for run in aggregate.load_runs(list(inputs), tag="figures"):
        name = simulator_of(run)
        if name in SIMULATORS:
            runs.setdefault(name, []).append(run)
    if UFAST not in runs:
        raise FigureError(f"{what}: no U-FAST co-simulation result under "
                          + ", ".join(map(str, inputs)))
    for members in runs.values():
        for run in members:
            window = run.get("production", {}).get("window")
            if not isinstance(window, dict) or "completed" not in window:
                raise FigureError(f"{what}: {run['_path']} has no production.window; it was "
                                  f"written by an older version, run it again")
    return runs


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), abs_tol=TOLERANCE)
    return a == b


def check_comparable(runs: dict, what: str) -> dict:
    """The dataset, rule, length and window that every run of a figure has."""
    first = runs[UFAST][0]
    common = {key: first["meta"].get(key) for key in SAME_IN_A_FIGURE}
    for members in runs.values():
        for run in members:
            for key in SAME_IN_A_FIGURE:
                if not _same(run["meta"].get(key), common[key]):
                    raise FigureError(
                        f"{what}: the runs do not have the same {key}: {common[key]} in "
                        f"{first['_path']}, {run['meta'].get(key)} in {run['_path']}")
            start = run["production"]["window"].get("start_days")
            if not _same(start, common["measurement_start_days"]):
                raise FigureError(f"{what}: {run['_path']} counts lots from day {start}, its "
                                  f"measurement starts on day {common['measurement_start_days']}")
    return common


def check_one_setting(members: list, what: str, apart=()) -> None:
    """Refuse runs of one simulator that differ in a setting other than the seed and
    those in `apart`."""
    configs = [aggregate.config_of(run["meta"]) for run in members]
    notes = aggregate.varying_settings(configs, skip=apart)
    differing = [(run["_path"], note) for run, note in zip(members, notes) if note]
    if differing:
        raise FigureError(f"{what}: the {simulator_of(members[0])} runs differ in more than "
                          f"{' and '.join(('the seed',) + tuple(apart))}:\n"
                          + "\n".join(f"  {path}: {note}" for path, note in differing[:6]))


def by_seed(members: list, path: str, what: str, scale: float = 1.0) -> dict:
    """{seed: KPI} of the runs that have the KPI at the dotted path."""
    values = {}
    for run in members:
        seed = run["meta"].get("seed")
        if seed in values:
            raise FigureError(f"{what}: two runs of {simulator_of(run)} with seed {seed} and "
                              f"the same settings ({run['_path']})")
        values[seed] = compare.metric_value(run, path)
    return {seed: v * scale for seed, v in values.items() if v is not None}


def stat(values: dict) -> dict:
    """Number of runs, seeds, mean and 95% confidence interval of {seed: value}."""
    if not values:
        return {"n": 0, "seeds": [], "mean": None, "ci95_low": None, "ci95_high": None}
    ordered = [values[s] for s in sorted(values, key=str)]
    low, high = aggregate.ci95(ordered)
    return {"n": len(ordered), "seeds": sorted(values, key=str),
            "mean": statistics.mean(ordered), "ci95_low": low, "ci95_high": high}


def difference(values: dict, reference: dict, unit: str = "%") -> dict | None:
    """The difference of two groups of runs, with Welch's t-test from two runs each on."""
    if not values or not reference:
        return None
    test = compare.two_group(values, reference, unpaired=True)
    base = statistics.mean(reference.values())
    relative = 100.0 * test["mean_diff"] / base if abs(base) > 1e-12 else None
    p = test["p_t"]
    return {"diff": test["mean_diff"], "rel_diff_pct": relative,
            "shown": test["mean_diff"] if unit == "pp" else relative, "unit": unit,
            "diff_ci95_low": test["diff_ci95_low"], "diff_ci95_high": test["diff_ci95_high"],
            "test": "Welch t" if test["n_group"] > 1 and test["n_baseline"] > 1 else None,
            "p": None if p is None or math.isnan(p) else p,
            "n": test["n_group"], "n_reference": test["n_baseline"]}


def _files(runs: dict) -> dict:
    return {name: sorted(run["_path"] for run in members) for name, members in runs.items()}


# -------------------------------------------------------------------------- the numbers

def validation_numbers(inputs) -> dict:
    what = "--validation"
    runs = read_runs(inputs, what)
    common = check_comparable(runs, what)
    check_one_setting(runs[UFAST], what)
    for name in runs:
        if name != UFAST:
            check_one_setting(runs[name], what)
    present = [name for name in SIMULATORS if name in runs]
    classes, numbers = [], {}
    for lot_class in CLASSES:
        rows = {}
        for key, _, unit in VALIDATION_KPIS:
            path = f"{WINDOW}.by_category.{lot_class}.{key}"
            values = {name: by_seed(runs[name], path, what) for name in present}
            if key == "throughput":            # a run without a lot of the class completed 0
                for name in present:
                    for run in runs[name]:
                        values[name].setdefault(run["meta"].get("seed"), 0.0)
            row = {name: stat(values[name]) for name in present}
            row["ufast_vs"] = {name: difference(values[UFAST], values[name], unit)
                               for name in present if name != UFAST}
            rows[key] = row
        if any(rows["throughput"][name]["mean"] for name in present):
            classes.append(lot_class)
            numbers[lot_class] = rows
    if not classes:
        raise FigureError(f"{what}: no lot was completed in the measurement window")
    first = runs[UFAST][0]
    return {"dataset": common["dataset_short"], "dispatcher": common["dispatcher"],
            "days": common["days"], "window_start_days": common["measurement_start_days"],
            "num_oht": first["meta"].get("num_oht"),
            "idle_positioning": first["meta"].get("idle_positioning"),
            "simulators": present, "runs": {name: len(runs[name]) for name in present},
            "lot_classes": classes, "by_lot_class": numbers, "files": _files(runs)}


def fleet_numbers(inputs, plateau_from: int) -> dict:
    what = "--fleet"
    runs = read_runs(inputs, what)
    common = check_comparable(runs, what)
    check_one_setting(runs[UFAST], what, apart=("num_oht",))
    for name in runs:
        if name != UFAST:
            check_one_setting(runs[name], what)
    fleets = {}
    for run in runs[UFAST]:
        fleets.setdefault(int(run["meta"]["num_oht"]), []).append(run)
    if len(fleets) < 2:
        raise FigureError(f"{what}: it takes U-FAST runs of two or more fleet sizes")
    values = {size: {key: by_seed(members, path, what,
                                  100.0 if key == "utilization_pct" else 1.0)
                     for key, path in FLEET_KPIS.items()}
              for size, members in sorted(fleets.items())}
    reference_values = (by_seed(runs["PySCFabSim"], FLEET_KPIS["completed"], what)
                        if "PySCFabSim" in runs else {})
    plateau_sizes = [size for size in values if plateau_from > 0 and size >= plateau_from]
    plateau_runs = [v for size in plateau_sizes for v in values[size]["completed"].values()]
    plateau = statistics.mean(plateau_runs) if plateau_runs else None      # of the runs
    by_fleet = []
    for size, kpis in values.items():
        row = {"num_oht": size, **{key: stat(kpis[key]) for key in FLEET_KPIS}}
        row["completed_vs_pyscfabsim"] = difference(kpis["completed"], reference_values)
        mean = row["completed"]["mean"]
        row["completed_vs_plateau_pct"] = (100.0 * (mean - plateau) / plateau
                                           if plateau and mean is not None else None)
        row["in_plateau"] = size in plateau_sizes
        by_fleet.append(row)
    window = runs[UFAST][0]["production"]["window"]
    first = runs[UFAST][0]
    return {"dataset": common["dataset_short"], "dispatcher": common["dispatcher"],
            "days": common["days"], "window_start_days": common["measurement_start_days"],
            "window_length_days": window.get("length_days"),
            "idle_positioning": first["meta"].get("idle_positioning"),
            "runs": {name: len(members) for name, members in runs.items()},
            "by_fleet": by_fleet,
            "pyscfabsim": stat(reference_values) if reference_values else None,
            "plateau": ({"from_num_oht": plateau_from, "fleets": plateau_sizes,
                         "runs": len(plateau_runs), "mean": plateau}
                        if plateau is not None else None),
            "files": _files(runs)}


# -------------------------------------------------------------------------- the drawing

def _pyplot():
    try:
        import matplotlib
    except ImportError:
        raise FigureError("the figures need matplotlib (pip install matplotlib)") from None
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 7.5, "axes.labelsize": 7.5,
        "axes.titlesize": 7.5, "xtick.labelsize": 7, "ytick.labelsize": 7,
        "legend.fontsize": 7, "pdf.fonttype": 42, "ps.fonttype": 42,
        "axes.spines.top": False, "axes.spines.right": False, "axes.linewidth": 0.6,
        "axes.edgecolor": SOFT_INK, "axes.labelcolor": INK, "text.color": INK,
        "xtick.color": INK, "ytick.color": INK, "xtick.major.width": 0.6,
        "ytick.major.width": 0.6, "legend.frameon": False, "savefig.dpi": 300})
    return plt


def _save(fig, out_dir: Path, name: str, formats) -> list:
    paths = []
    for ext in formats:
        path = out_dir / f"{name}.{ext}"
        fig.savefig(path, bbox_inches="tight", pad_inches=0.03)
        paths.append(str(path))
    return paths


def _error(row: dict) -> float:
    """Half the width of the confidence interval, 0 without one."""
    return 0.0 if row["ci95_low"] is None else row["mean"] - row["ci95_low"]


def _signed(value: float, unit: str) -> str:
    text = f"{value:+.1f}"
    if text in ("+0.0", "-0.0"):
        text = "0.0"
    return text.replace("-", "\N{MINUS SIGN}") + (" pp" if unit == "pp" else "%")


def validation_figure(numbers: dict):
    """The validation figure: one panel per KPI, one group of bars per lot class."""
    plt = _pyplot()
    present, classes = numbers["simulators"], numbers["lot_classes"]
    fig, axes = plt.subplots(1, 3, figsize=(FULL_WIDTH_IN, 2.1))
    width = 0.8 / len(present)
    start, end = numbers["window_start_days"], numbers["days"]
    labelled = set()
    for ax, (key, label, unit) in zip(axes, VALIDATION_KPIS):
        log = key == "throughput"
        top, smallest = 0.0, None
        for j, lot_class in enumerate(classes):
            rows = numbers["by_lot_class"][lot_class][key]
            tops = []
            for i, name in enumerate(present):
                row = rows[name]
                # no bar without a value; a value of 0 is one (but not on the log axis)
                if row["mean"] is None or (log and row["mean"] <= 0):
                    continue
                x = j + (i - (len(present) - 1) / 2) * width
                half = _error(row)
                ax.bar(x, row["mean"], width * 0.92, color=COLORS[name], linewidth=0,
                       label=name if name not in labelled else None, zorder=2)
                labelled.add(name)
                if half > 0:
                    ax.errorbar(x, row["mean"], yerr=half, color=INK, linewidth=0.7,
                                capsize=1.6, capthick=0.7, zorder=3)
                tops.append(row["mean"] + half)
                smallest = row["mean"] if smallest is None else min(smallest, row["mean"])
            if not tops:
                continue
            top = max(top, max(tops))
            versus = rows["ufast_vs"].get("PySCFabSim")
            if rows[UFAST]["mean"] is not None and versus and versus["shown"] is not None:
                # centred on the group and above all of it: the text is narrower than a
                # group, so it reaches neither a whisker of its own nor the next lot class
                ax.annotate(_signed(versus["shown"], unit), (j, max(tops)),
                            xytext=(0, 2), textcoords="offset points", ha="center",
                            va="bottom", fontsize=6.5, color=INK)
        ax.set_xticks(range(len(classes)), classes)
        ax.tick_params(axis="x", length=0)
        ax.set_ylabel(f"{label}, days {start:g}\N{EN DASH}{end:g}" if log else label)
        if log:
            ax.set_yscale("log")
            # below the smallest bar, so that a class with one lot per run has a bar too
            bottom = min(1.0, 10.0 ** math.floor(math.log10(smallest / 2))) if smallest else 1.0
            ax.set_ylim(bottom, 10 ** math.ceil(math.log10(max(top, 10)) + 0.3))
        else:
            ax.set_ylim(0, top * 1.14 if top else 1)
    found = {}
    for ax in axes:
        found.update(zip(*reversed(ax.get_legend_handles_labels())))
    labels = [name for name in present if name in found]
    handles = [found[name] for name in labels]
    fig.legend(handles, labels, loc="upper center", ncol=len(present), handlelength=1.2,
               columnspacing=1.6, bbox_to_anchor=(0.5, 1.07))
    fig.tight_layout(w_pad=1.6)
    return fig


def draw_validation(numbers: dict, out_dir: Path, formats) -> list:
    fig = validation_figure(numbers)
    paths = _save(fig, out_dir, "validation", formats)
    _pyplot().close(fig)
    return paths


def _band(ax, sizes, rows, color):
    """The confidence band of a line over the stretches of points that have an interval;
    a point with an interval between two without gets a whisker. Returns the whiskers
    as [(x, lower end, upper end)]."""
    stretch, whiskers = [], []
    for size, row in list(zip(sizes, rows)) + [(None, None)]:
        if row is not None and row["ci95_low"] is not None:
            stretch.append((size, row))
            continue
        if len(stretch) > 1:
            ax.fill_between([s for s, _ in stretch], [r["ci95_low"] for _, r in stretch],
                            [r["ci95_high"] for _, r in stretch], color=color, alpha=0.18,
                            linewidth=0, zorder=1)
        elif stretch:
            (at, one), = stretch
            ax.errorbar(at, one["mean"], yerr=[[one["mean"] - one["ci95_low"]],
                                               [one["ci95_high"] - one["mean"]]],
                        color=color, linewidth=0.8, capsize=1.6, capthick=0.8, zorder=2)
            whiskers.append((at, one["ci95_low"], one["ci95_high"]))
        stretch = []
    return whiskers


# the number at the smallest fleet stands to the right of its point, at the height of the
# point or as little above or below it as it takes to be clear of the curve and the lines
NOTE_OFFSET_PT = (9.0, -1.0)     # of the text from the point, when nothing is in the way
NOTE_SHIFT_PT = 24.0             # at most this far up or down from there
NOTE_CLEARANCE_PT = 1.5          # between the text and a curve, a line or the frame
NOTE_LEADER_FROM_PT = 4.0        # moved further than this, a thin line ties it to its point
MARKER_SIZE_PT = 3.6             # of the points of the curves


def _segment_meets_box(p, q, box) -> bool:
    """Does the segment from p to q pass through the box (x0, y0, x1, y1)?"""
    t0, t1 = 0.0, 1.0
    for start, end, low, high in ((p[0], q[0], box[0], box[2]), (p[1], q[1], box[1], box[3])):
        if end == start:
            if not low <= start <= high:
                return False
            continue
        a, b = sorted(((low - start) / (end - start), (high - start) / (end - start)))
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return False
    return True


def _place_note(fig, ax, text, point, curves, levels):
    """Write `text` beside `point` where no curve (lists of x and y, with a marker at
    every point), no horizontal line (`levels`) and no edge of the panel passes through
    it. Returns the text, or None when no place is free: the number is then on the
    console and in the summary only."""
    note = ax.annotate(text, point, xytext=NOTE_OFFSET_PT, textcoords="offset points",
                       fontsize=6.5, color=INK, ha="left", va="center")
    fig.canvas.draw()                                    # the positions of the layout
    renderer = fig.canvas.get_renderer()
    scale = fig.dpi / 72.0
    pad = NOTE_CLEARANCE_PT * scale
    marker = (MARKER_SIZE_PT / 2.0 + 0.5) * scale        # the radius with its edge
    paths = [ax.transData.transform(list(zip(xs, ys))) for xs, ys in curves]
    heights = [ax.transData.transform((point[0], level))[1] for level in levels]
    panel, at = ax.get_window_extent(renderer), note.get_window_extent(renderer)
    steps = int(NOTE_SHIFT_PT * 2)
    for shift in sorted((k / 2.0 for k in range(-steps, steps + 1)), key=abs):
        box = (at.x0 - pad, at.y0 + shift * scale - pad, at.x1 + pad,
               at.y1 + shift * scale + pad)
        if (panel.x0 <= box[0] and box[2] <= panel.x1 and panel.y0 <= box[1]
                and box[3] <= panel.y1
                and not any(box[1] <= height <= box[3] for height in heights)
                and not any(_segment_meets_box(a, b, box)
                            for path in paths for a, b in zip(path, path[1:]))
                and not any(box[0] - marker <= x <= box[2] + marker
                            and box[1] - marker <= y <= box[3] + marker
                            for path in paths for x, y in path)):
            break
    else:
        note.remove()
        return None
    if abs(shift) > NOTE_LEADER_FROM_PT:
        # away from its point the number could be read as that of the next fleet
        note.remove()
        note = ax.annotate(text, point, xytext=NOTE_OFFSET_PT, textcoords="offset points",
                           fontsize=6.5, color=INK, ha="left", va="center",
                           arrowprops={"arrowstyle": "-", "color": INK, "linewidth": 0.5,
                                       "shrinkA": 1.0, "shrinkB": 3.0, "relpos": (0.0, 0.5)})
    note.xyann = (NOTE_OFFSET_PT[0], NOTE_OFFSET_PT[1] + shift)
    return note


TICK_LABEL_GAP_PT = 1.5          # less than this and two labels read as one number


def _thin_tick_labels(fig, ax, gap_pt: float = TICK_LABEL_GAP_PT) -> list:
    """Hide a tick label that would touch the one before it (20 and 25 on a log axis);
    the tick stays. The first and the last label are kept. Returns the hidden texts."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    gap = gap_pt * fig.dpi / 72.0
    labels = [tick.label1 for tick in ax.xaxis.get_major_ticks() if tick.label1.get_text()]
    boxes = [label.get_window_extent(renderer) for label in labels]
    hidden, kept = [], 0
    for i in range(1, len(labels)):
        last = i == len(labels) - 1
        if boxes[i].x0 - boxes[kept].x1 >= gap:
            kept = i
        elif last and kept != 0:                 # the largest fleet keeps its label
            labels[kept].set_visible(False)
            hidden.append(labels[kept].get_text())
            kept = i
        else:
            labels[i].set_visible(False)
            hidden.append(labels[i].get_text())
    return hidden


def smallest_fleet_note(numbers: dict):
    """The text beside the point of the smallest fleet: its completed lots against
    PySCFabSim, or (without PySCFabSim runs) against the mean of the large fleets."""
    smallest, plateau = numbers["by_fleet"][0], numbers["plateau"]
    versus = smallest["completed_vs_pyscfabsim"]
    if versus and versus["rel_diff_pct"] is not None:
        return f"{_signed(versus['rel_diff_pct'], '%')} vs. PySCFabSim"
    if plateau and smallest["completed_vs_plateau_pct"] is not None \
            and not smallest["in_plateau"]:
        return (f"{_signed(smallest['completed_vs_plateau_pct'], '%')} vs. "
                f"\N{GREATER-THAN OR EQUAL TO}{plateau['from_num_oht']}-OHT mean")
    return None


def fleet_figure(numbers: dict):
    """The fleet-sweep figure: (a) completed lots, (b) transport-blocked share and
    fleet utilization, both over the fleet size."""
    plt = _pyplot()
    from matplotlib.ticker import NullLocator
    rows = numbers["by_fleet"]
    sizes = [row["num_oht"] for row in rows]
    fig, (left, right) = plt.subplots(1, 2, figsize=(FULL_WIDTH_IN, 2.9))

    completed = [row["completed"] for row in rows]
    reference, plateau = numbers["pyscfabsim"], numbers["plateau"]
    if reference:
        if reference["ci95_low"] is not None:
            left.axhspan(reference["ci95_low"], reference["ci95_high"],
                         color=COLORS["PySCFabSim"], alpha=0.25, linewidth=0, zorder=0)
        left.axhline(reference["mean"], color=COLORS["PySCFabSim"], linewidth=1.2,
                     linestyle=(0, (5, 2)), zorder=1, label="PySCFabSim (no vehicles)")
    if plateau:
        left.axhline(plateau["mean"], color=INK, linewidth=0.8, linestyle=(0, (1, 2)),
                     zorder=1, label=f"mean of U-FAST runs with \N{GREATER-THAN OR EQUAL TO}"
                                     f"{plateau['from_num_oht']} OHTs")
    whiskers = _band(left, sizes, completed, COLORS[UFAST])
    left.plot(sizes, [row["mean"] for row in completed], color=COLORS[UFAST], linewidth=1.5,
              marker="o", markersize=MARKER_SIZE_PT, zorder=3, label="U-FAST co-simulation")
    length = numbers["window_length_days"]
    left.set_ylabel(f"Completed lots ({length:g}-day measurement window)"
                    if length is not None else "Completed lots (measurement window)")
    left.set_ylim(bottom=0)

    blocked = [row["transport_blocked_starvation_pct"] for row in rows]
    used = [row["utilization_pct"] for row in rows]
    for series, color, marker, style, label in (
            (blocked, COLORS["LogiFabSim"], "s", "-",
             "transport-blocked share of equipment starvation (%)"),
            (used, INK, "^", (0, (1, 1.5)), "OHT fleet utilization (%)")):
        have = [(size, row) for size, row in zip(sizes, series) if row["mean"] is not None]
        if not have:
            continue
        _band(right, [s for s, _ in have], [r for _, r in have], color)
        right.plot([s for s, _ in have], [r["mean"] for _, r in have], color=color,
                   linewidth=1.5, linestyle=style, marker=marker, markersize=MARKER_SIZE_PT,
                   zorder=3, label=label)
    right.set_ylabel("Percent")
    right.set_ylim(0, 105)

    for ax, letter in ((left, "a"), (right, "b")):
        ax.set_xscale("log")
        ax.set_xticks(sizes, [str(size) for size in sizes])
        ax.xaxis.set_minor_locator(NullLocator())
        ax.set_xlabel(f"({letter}) OHT fleet size (log scale)")
        # above the panel, where no curve can pass
        if ax.get_legend_handles_labels()[0]:
            ax.legend(loc="lower left", bbox_to_anchor=(-0.02, 1.02), borderaxespad=0,
                      handlelength=2.2, labelspacing=0.3)
    fig.tight_layout(w_pad=2.0)
    for ax in (left, right):
        _thin_tick_labels(fig, ax)
    note = smallest_fleet_note(numbers)
    if note:                                             # after the layout: it is measured
        means = [row["mean"] for row in completed]
        _place_note(fig, left, note, (sizes[0], means[0]),
                    [(sizes, means)] + [((x, x), (low, high)) for x, low, high in whiskers],
                    [line["mean"] for line in (reference, plateau) if line])
    return fig


def draw_fleet(numbers: dict, out_dir: Path, formats) -> list:
    fig = fleet_figure(numbers)
    note = smallest_fleet_note(numbers)
    if note and not fig.axes[0].texts:
        print("[figures] fleet_sweep: the number at the smallest fleet ("
              + note.replace("\N{MINUS SIGN}", "-").replace("\N{GREATER-THAN OR EQUAL TO}", ">=")
              + ") is not written in the figure: no free place beside its point")
    paths = _save(fig, out_dir, "fleet_sweep", formats)
    _pyplot().close(fig)
    return paths


# ------------------------------------------------------------------------------ printing

def _text(row: dict, digits: int = 1) -> str:
    if row["mean"] is None:
        return "-"
    text = f"{row['mean']:,.{digits}f}"
    if row["ci95_low"] is not None:
        text += f" [{row['ci95_low']:,.{digits}f}, {row['ci95_high']:,.{digits}f}]"
    return text


def _versus(d: dict | None) -> str:
    if not d or d["shown"] is None:
        return ""
    text = _signed(d["shown"], d["unit"]).replace("\N{MINUS SIGN}", "-")
    return text + (f" (p={d['p']:.3g})" if d["p"] is not None else "")


def print_validation(numbers: dict) -> None:
    runs = ", ".join(f"{name} {n}" for name, n in numbers["runs"].items())
    print(f"[figures] validation: {numbers['dataset']}, {numbers['days']:g} days, lots "
          f"completed from day {numbers['window_start_days']:g} on; runs: {runs}")
    for lot_class in numbers["lot_classes"]:
        for key, label, _ in VALIDATION_KPIS:
            row = numbers["by_lot_class"][lot_class][key]
            cells = "  ".join(f"{name} {_text(row[name], 2 if key != 'throughput' else 1)}"
                              for name in numbers["simulators"])
            versus = _versus(row["ufast_vs"].get("PySCFabSim"))
            print(f"  {lot_class:<9}{label:<27}{cells}"
                  + (f"  U-FAST vs PySCFabSim {versus}" if versus else ""))


def print_fleet(numbers: dict) -> None:
    runs = ", ".join(f"{name} {n}" for name, n in numbers["runs"].items())
    print(f"[figures] fleet sweep: {numbers['dataset']}, {numbers['days']:g} days, lots "
          f"completed from day {numbers['window_start_days']:g} on; runs: {runs}")
    if numbers["pyscfabsim"]:
        print(f"  PySCFabSim completed {_text(numbers['pyscfabsim'])}")
    if numbers["plateau"]:
        print(f"  mean of the {numbers['plateau']['runs']} U-FAST runs with "
              f"{numbers['plateau']['from_num_oht']} OHTs or more "
              f"({', '.join(map(str, numbers['plateau']['fleets']))}): "
              f"{numbers['plateau']['mean']:,.1f}")
    for row in numbers["by_fleet"]:
        versus = _versus(row["completed_vs_pyscfabsim"])
        print(f"  {row['num_oht']:>4} OHTs (n={row['completed']['n']})  completed "
              f"{_text(row['completed'])}" + (f" {versus} vs PySCFabSim" if versus else "")
              + f"  transport-blocked {_text(row['transport_blocked_starvation_pct'])} %"
              + f"  utilization {_text(row['utilization_pct'])} %")
    counts = {row["num_oht"]: row["completed"]["n"] for row in numbers["by_fleet"]}
    single = [str(size) for size, n in counts.items() if n == 1]
    if single and len(single) < len(counts):
        print(f"  note: one run only with {', '.join(single)} OHTs: no confidence interval "
              f"there, and the band of the curves is interrupted")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Draw the validation figure and the fleet-sweep figure of the paper from "
                    "result files.",
        epilog="See the head of scripts/make_paper_figures.py for what is drawn and checked.")
    p.add_argument("--out", required=True, metavar="DIR", help="folder of the figures")
    p.add_argument("--validation", nargs="+", default=[], metavar="PATH",
                   help="results of the validation: U-FAST runs of one setting and the runs "
                        "of the baseline simulators")
    p.add_argument("--fleet", nargs="+", default=[], metavar="PATH",
                   help="results of the fleet sweep: U-FAST runs that differ in the fleet "
                        "size, and PySCFabSim runs as the reference")
    p.add_argument("--plateau-from", type=int, default=50, metavar="N",
                   help="fleet size from which the U-FAST runs are averaged into the second "
                        "horizontal line of the fleet sweep (default 50; 0: no such line)")
    p.add_argument("--formats", nargs="+", default=["pdf", "png"], choices=["pdf", "png", "svg"],
                   help="file types of the figures (default: pdf png)")
    return p


def main(argv=None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    if not a.validation and not a.fleet:
        parser.error("give --validation, --fleet or both")
    if a.plateau_from < 0:
        parser.error("--plateau-from must be 0 or more")
    out_dir = Path(a.out)
    summary, written = {}, []
    try:
        if a.validation:
            summary["validation"] = validation_numbers(a.validation)
        if a.fleet:
            summary["fleet_sweep"] = fleet_numbers(a.fleet, a.plateau_from)
        out_dir.mkdir(parents=True, exist_ok=True)
        if a.validation:
            written += draw_validation(summary["validation"], out_dir, a.formats)
            print_validation(summary["validation"])
        if a.fleet:
            written += draw_fleet(summary["fleet_sweep"], out_dir, a.formats)
            print_fleet(summary["fleet_sweep"])
        path = out_dir / "figures_summary.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2, ensure_ascii=False)
        written.append(str(path))
    except FigureError as e:
        print(f"[figures] {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"[figures] cannot write to {out_dir}: {e}", file=sys.stderr)
        return 2
    for path in written:
        print(f"[figures] saved: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
