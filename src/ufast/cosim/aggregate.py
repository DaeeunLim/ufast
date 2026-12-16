"""
aggregate.py — KPI aggregation over seed-replication results.

Collects the result JSONs of runs that share the same configuration (config) and
differ only in seed, and computes mean / std / min / max and the 95% confidence
interval of the mean of each KPI per configuration. To test the difference between
configurations, use ufast-compare (compare.py).

Usage:
  ufast-aggregate                                       # collect all of results/ automatically
  ufast-aggregate results/HVLM*                         # explicit paths/globs
  ufast-aggregate --out results/agg                     # output folder
  ufast-aggregate --metrics amhs.avg_transport_s production.by_category.Regular.avg_cycle_days
  (or: python3 -m ufast.cosim.aggregate ...)

Behaviour:
  - Groups runs by a "configuration key": the meta of each result JSON minus
    volatile fields such as seed and wall time (same dataset/days/oht/dispatcher/
    strategies... = same experiment). The dataset, rail and from-to files count by
    their names, not by the path they were given with (a note says when files of
    the same name came from different folders).
  - Flattens the numeric leaves of the production / amhs / equipment / transport
    trees into dotted paths and treats them as KPIs.
  - Saves aggregate.csv (metric, n, mean, std, min, max, 95% confidence interval;
    rounded to four decimals) and aggregate.json (the full values) per group, and
    prints a summary of the key KPIs to the console. The settings in which the
    groups differ are named in the console labels and in the `config` column of
    aggregate.csv.

The confidence interval is the two-sided t interval of the mean over the seeds
(scipy); it needs the KPI in at least two runs of the group (`n`, which is smaller
than `n_runs` for a KPI that some runs do not have).
"""
from __future__ import annotations

import argparse
import csv
import functools
import glob
import json
import math
import os
import statistics
import sys
from typing import Any, Dict, List, Optional, Tuple

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # src
if _BASE not in sys.path:
    sys.path.insert(0, _BASE)

from ufast.paths import RESULTS_DIR

# meta fields that hold a result of the run, reported as KPIs (meta.<name>)
_RESULT_META = ("wall_time_s", "sim_time_days", "dispatch_steps", "sim_time_s", "events_processed")

# meta fields excluded from the configuration key — seed and per-run result values
_VOLATILE_META = {"seed", "run_id", *_RESULT_META}

# input paths as they were typed, and the name each is known by: with the name in the
# meta, the path is not part of the configuration (the same experiment run from
# another folder, or typed with a trailing slash, is the same experiment)
_PATH_META = {"dataset_dir": "dataset_short", "rail_file": "rail_short",
              "fromto_file": "fromto_short"}

# configuration fields that have a column of their own in aggregate.csv
_OWN_COLUMNS = ("dataset_short", "days", "num_oht", "dispatcher")


def ci95(vals: List[float]) -> Tuple[Optional[float], Optional[float]]:
    """Two-sided 95% t confidence interval of the mean; (None, None) for fewer than two values."""
    n = len(vals)
    if n < 2:
        return None, None
    mean = statistics.mean(vals)
    half = t975(n - 1) * statistics.stdev(vals) / n ** 0.5
    return mean - half, mean + half


@functools.lru_cache(maxsize=None)
def t975(df: float) -> float:
    """The 97.5% point of the t distribution."""
    from scipy import stats
    return float(stats.t.ppf(0.975, df))


# key KPIs shown in the console summary (only those present are printed)
_WHOLE_RUN_METRICS = ("production.completed",
                      "production.by_category.Regular.avg_cycle_days",
                      "production.by_category.Regular.on_time_pct",
                      "production.by_category.Hot.avg_cycle_days")
_SUMMARY_METRICS = [
    "production.window.completed",
    "production.window.by_category.Regular.avg_cycle_days",
    "production.window.by_category.Regular.on_time_pct",
    "production.window.by_category.Hot.avg_cycle_days",
    "production.completed",
    "production.by_category.Regular.avg_cycle_days",
    "production.by_category.Regular.on_time_pct",
    "production.by_category.Hot.avg_cycle_days",
    "amhs.avg_transport_s",
    "amhs.avg_delivery_s",
    "amhs.avg_oht_wait_s",
    "amhs.avg_congestion_factor",
    "amhs.avg_utilization",
    "meta.wall_time_s",
    "transport.completion_rate",
    "transport.avg_transport_s",
]


def _flatten(prefix: str, node: Any, out: Dict[str, float]):
    """Flatten the numeric leaves of a nested dict into 'a.b.c' paths. A value that
    is not a finite number is no KPI: the run counts as not having it."""
    if isinstance(node, bool):
        return
    if isinstance(node, (int, float)):
        if math.isfinite(node):
            out[prefix] = float(node)
        return
    if isinstance(node, dict):
        for k, v in node.items():
            _flatten(f"{prefix}.{k}" if prefix else str(k), v, out)


def config_of(meta: Dict[str, Any]) -> Dict[str, Any]:
    """The settings of a run: its meta without the seed, the result values and the
    paths of inputs that are named."""
    return {k: v for k, v in sorted(meta.items())
            if k not in _VOLATILE_META and not (k in _PATH_META and _PATH_META[k] in meta)}


def _config_key(meta: Dict[str, Any]) -> str:
    return json.dumps(config_of(meta), ensure_ascii=False, sort_keys=True)


def _flatten_config(prefix: str, node: Any, out: Dict[str, Any]):
    """Flatten a configuration into 'a.b' paths; unlike _flatten, values of any type are kept."""
    if isinstance(node, dict) and node:
        for k, v in node.items():
            _flatten_config(f"{prefix}.{k}" if prefix else str(k), v, out)
    else:
        out[prefix] = node


def flat_settings(configs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The configurations as {'a.b': value}. A block that is empty in one configuration
    and has entries in another ('custom_strategies': {}) is left out: its entries
    are then simply absent."""
    flats = []
    for cfg in configs:
        flat: Dict[str, Any] = {}
        _flatten_config("", cfg, flat)
        flats.append(flat)
    names = {k for f in flats for k in f}
    for flat in flats:
        for k in [k for k, v in flat.items() if isinstance(v, dict) and not v]:
            if any(other.startswith(k + ".") for other in names):
                del flat[k]
    return flats


def path_notes(runs: List[Dict[str, Any]]) -> List[str]:
    """Notes on input files that have the same name but were given with different
    paths: they count as the same input."""
    notes = []
    for key, short in _PATH_META.items():
        given: Dict[str, set] = {}
        for r in runs:
            meta = r["meta"]
            if isinstance(meta.get(key), str) and short in meta:
                given.setdefault(str(meta[short]), set()).add(os.path.normpath(meta[key]))
        for name, paths in sorted(given.items()):
            if len(paths) > 1:
                notes.append(f"note: {name} was given as {', '.join(sorted(paths))}: taken as the "
                             "same input (files count by their name)")
    return notes


def default_folder(inputs: List[str], runs: List[Dict[str, Any]]) -> str:
    """Where the outputs go by default: the folder given; with several folders, or
    with files, the folder that holds them all."""
    if len(inputs) == 1 and os.path.isdir(inputs[0]):
        return inputs[0]
    if all(os.path.isdir(i) for i in inputs):
        folders = [os.path.abspath(i) for i in inputs]
    else:
        folders = [os.path.dirname(os.path.abspath(r["_path"])) for r in runs]
    try:
        return os.path.commonpath(folders)
    except ValueError:                  # on different drives
        return folders[0]


def varying_settings(configs: List[Dict[str, Any]], skip=()) -> List[str]:
    """For each configuration, the settings in which the configurations differ, as
    'key=value; key=value' ('' when they differ in nothing outside skip)."""
    flats = flat_settings(configs)
    keys = sorted({k for f in flats for k in f} - set(skip))
    differing = [k for k in keys
                 if len({json.dumps(f[k], sort_keys=True) if k in f else "" for f in flats}) > 1]
    return ["; ".join(f"{k}={f[k]}" if k in f else f"{k}=<absent>" for k in differing)
            for f in flats]


def _collect_json_paths(inputs: List[str]) -> List[str]:
    paths: List[str] = []
    for item in inputs:
        if os.path.isdir(item):
            paths.extend(glob.glob(os.path.join(item, "**", "*.json"),
                                   recursive=True))
        else:
            paths.extend(glob.glob(item))
    # exclude aggregation outputs and trajectory files
    return sorted({
        p for p in paths
        if p.endswith(".json")
        and "aggregate" not in os.path.basename(p)
        and not p.endswith("_trajectories.json")
    })


def load_runs(inputs: List[str], tag: str = "aggregate") -> List[Dict[str, Any]]:
    runs = []
    for p in _collect_json_paths(inputs):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:  # noqa: BLE001
            print(f"[{tag}] skip (read failed): {p} — {e}")
            continue
        if not isinstance(data, dict) or not isinstance(data.get("meta"), dict):
            continue                    # not a result file
        data["_path"] = p
        runs.append(data)
    return runs


def aggregate_runs(runs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group by configuration → KPI statistics. Returns: [{config, seeds, n, metrics:{path:{...}}}]"""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in runs:
        groups.setdefault(_config_key(r["meta"]), []).append(r)
    for note in path_notes(runs):
        print(f"[aggregate] {note}")

    out = []
    for cfg_json, members in sorted(groups.items()):
        # flatten KPIs per run (result-type meta values are included as metrics too)
        per_run: List[Dict[str, float]] = []
        for r in members:
            flat: Dict[str, float] = {}
            for section in ("production", "amhs", "equipment", "transport"):
                if section in r:
                    _flatten(section, r[section], flat)
            for k in _RESULT_META:
                _flatten(f"meta.{k}", r["meta"].get(k), flat)
            per_run.append(flat)

        all_keys = sorted({k for f in per_run for k in f})
        metrics: Dict[str, Dict[str, float]] = {}
        for key in all_keys:
            vals = [f[key] for f in per_run if key in f]
            if not vals:
                continue
            mean = statistics.mean(vals)
            low, high = ci95(vals)
            metrics[key] = {
                "n": len(vals),
                "mean": mean,
                "std": statistics.stdev(vals) if len(vals) > 1 else 0.0,
                "min": min(vals),
                "max": max(vals),
                # 95% confidence interval of the mean, and its half-width relative to the mean
                "ci95_low": low,
                "ci95_high": high,
                "rel_halfwidth": (high - low) / 2 / abs(mean) if low is not None and mean else None,
            }

        seeds = sorted(r["meta"].get("seed", -1) for r in members)
        if len(set(seeds)) != len(seeds):
            print(f"[aggregate] ⚠️ duplicate seeds in the same configuration: {seeds} "
                  "(the same experiment may have been saved twice)")
        out.append({
            "config": json.loads(cfg_json),
            "seeds": seeds,
            "n_runs": len(members),
            "paths": [r["_path"] for r in members],
            "metrics": metrics,
        })
    # what tells the groups apart, besides the settings aggregate.csv has columns for
    for group, varying in zip(out, varying_settings([g["config"] for g in out], _OWN_COLUMNS)):
        group["varying"] = varying
    return out


def save_aggregates(groups: List[Dict[str, Any]], out_dir: str) -> List[str]:
    os.makedirs(out_dir, exist_ok=True)
    saved = []

    json_path = os.path.join(out_dir, "aggregate.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(groups, f, indent=2, ensure_ascii=False)
    saved.append(json_path)

    csv_path = os.path.join(out_dir, "aggregate.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["group", "dataset", "days", "num_oht", "dispatcher",
                    "n_runs", "seeds", "metric", "mean", "std", "min", "max",
                    "ci95_low", "ci95_high", "rel_halfwidth", "config", "n"])
        for gi, g in enumerate(groups):
            cfg = g["config"]
            for metric, s in g["metrics"].items():
                w.writerow([
                    gi,
                    cfg.get("dataset_short", cfg.get("dataset", "")),
                    cfg.get("days", ""), cfg.get("num_oht", ""),
                    cfg.get("dispatcher", ""),
                    g["n_runs"], " ".join(map(str, g["seeds"])),
                    metric,
                    round(s["mean"], 4), round(s["std"], 4),
                    round(s["min"], 4), round(s["max"], 4),
                    *("" if s[k] is None else round(s[k], 4) for k in ("ci95_low", "ci95_high")),
                    "" if s["rel_halfwidth"] is None else float(f"{s['rel_halfwidth']:.4g}"),
                    g.get("varying", ""),
                    s["n"],             # the runs that have the KPI (n_runs: all runs)
                ])
    saved.append(csv_path)
    return saved


def print_summary(groups: List[Dict[str, Any]], metrics_filter: List[str]):
    for gi, g in enumerate(groups):
        wanted = metrics_filter or [
            m for m in _SUMMARY_METRICS
            # the whole-run production rows only for results without a measurement window
            # (written before version 1.1.0)
            if not (m in _WHOLE_RUN_METRICS and "production.window.completed" in g["metrics"])]
        cfg = g["config"]
        # the parts the configuration has (a from-to run has no dataset, days or dispatcher)
        parts = [str(cfg.get("dataset_short") or cfg.get("dataset") or cfg.get("fromto_short")
                     or cfg.get("rail_short") or "?")]
        varying = g.get("varying", "")
        named = {part.split("=", 1)[0] for part in varying.split("; ")}
        for name, key in (("days", "days"), ("OHT", "num_oht"), ("dispatcher", "dispatcher"),
                          ("strategy", "amhs_strategy")):
            if key in cfg and key not in named:
                parts.append(f"{name}={cfg[key]}")
        if varying:
            parts.append(varying)
        label = " | ".join(parts)
        print(f"\n[group {gi}] {label}")
        print(f"  seeds={g['seeds']} (n={g['n_runs']})")
        shown = 0
        for m in wanted:
            s = g["metrics"].get(m)
            if s is None:
                continue
            ci = (f"  95% CI [{s['ci95_low']:.3f}, {s['ci95_high']:.3f}]"
                  if s.get("ci95_low") is not None else "")
            few = f"  (in {s['n']} of {g['n_runs']} runs)" if s["n"] != g["n_runs"] else ""
            print(f"  {m:<52} {s['mean']:>10.3f} ± {s['std']:<8.3f} "
                  f"[{s['min']:.3f}, {s['max']:.3f}]{ci}{few}")
            shown += 1
        if shown == 0:
            print("  (no KPI to summarise — specify paths with --metrics)")


def main():
    p = argparse.ArgumentParser(
        description="Group seed-replication result JSONs by configuration and aggregate each KPI "
                    "(mean, std, min, max, 95% confidence interval of the mean)")
    p.add_argument("inputs", nargs="*",
                   default=[RESULTS_DIR],
                   help="result JSON files/folders/globs (default: results/)")
    p.add_argument("--out", default=None,
                   help="output folder for aggregates (default: <input folder>/aggregate; with "
                        "several inputs, in the folder that holds them all)")
    p.add_argument("--metrics", nargs="*", default=None,
                   help="dotted KPI paths to show in the console summary")
    a = p.parse_args()

    runs = load_runs(a.inputs)
    if not runs:
        print("[aggregate] no result JSON found. "
              "Run ufast/cosim/run.py first.")
        sys.exit(1)
    print(f"[aggregate] loaded {len(runs)} results")

    groups = aggregate_runs(runs)
    print(f"[aggregate] {len(groups)} configuration groups")

    out_dir = a.out or os.path.join(default_folder(a.inputs, runs), "aggregate")
    try:
        saved = save_aggregates(groups, out_dir)
    except OSError as e:
        sys.exit(f"[aggregate] cannot write to {out_dir}: {e}")
    print_summary(groups, a.metrics)
    print()
    for s in saved:
        print(f"[aggregate] saved: {s}")


if __name__ == "__main__":
    main()
