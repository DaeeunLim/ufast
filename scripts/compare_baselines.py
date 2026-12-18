"""Compare U-FAST with the baseline simulators PySCFabSim and LogiFabSim.

Runs the three simulators under the same conditions (dataset, days, seed, dispatcher),
brings their lot results to the same KPIs and writes to --out-dir one JSON file per run,
the table summary_by_category.csv and one bar figure per dataset
(graphs/<dataset>_baseline_comparison.png).

- The baselines are not part of this repository: they run as subprocesses inside their
  own checkouts (PYSC_DIR and LOGI_DIR below). Their results are cached in
  results/baseline/ and reused by later calls with the same settings.
- U-FAST runs as the subprocess `python -m ufast.cosim.run` and writes its run folders
  to <out-dir>/ufast/. With --fills-source load no run is made: the newest existing
  result with the same settings is taken (searched in results/ and <out-dir>/ufast/).

The sweep over the OHT fleet size that used to be `--mode sweep` of this script is now
the script scripts/run_sweep.py.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
OUT_DIR = ROOT / "results" / "baseline_compare"
# Results of the baseline simulators are kept here and reused (see cached_baseline).
BASELINE_CACHE_DIR = ROOT / "results" / "baseline"
# Where U-FAST runs write by default; searched by --fills-source load.
UFAST_RESULTS_ROOT = ROOT / "results"
# Baseline simulators are NOT part of this repository: they run as subprocesses
# inside their own checkouts. Point these at your clones (env vars override).
#   PySCFabSim : https://github.com/prosysscience/PySCFabSim-release  (MIT)
#   LogiFabSim : Rank & Betker (2025) — from the repository named in the paper,
#                https://tlscm.mw.tu-dresden.de/scm/repo/git/LogiFabSim/code/sources/j3c ;
#                keep as a sibling checkout named external/j3c-fork or set UFAST_LOGI_DIR.
PYSC_DIR = Path(os.environ.get("UFAST_PYSC_DIR", ROOT / "external" / "PySCFabSim-release"))
LOGI_DIR = Path(os.environ.get("UFAST_LOGI_DIR", ROOT / "external" / "j3c-fork"))


def _require_baseline(path: Path, name: str, hint: str) -> None:
    if not path.exists():
        sys.exit(f"[compare_baselines] {name} checkout not found at {path}\n"
                 f"  {hint}")


def _run_python(cwd: Path, code: str, python: str | None = None) -> dict[str, Any]:
    proc = subprocess.run(
        [python or sys.executable, "-c", code],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed in {cwd}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )

    marker = "JSON_RESULT="
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(marker):
            return json.loads(line[len(marker):])
    raise RuntimeError(f"No JSON_RESULT marker found.\nSTDOUT:\n{proc.stdout}")


def _interpreter_label(python: str | None) -> str:
    """Short, self-documenting label for the interpreter a run used.

    Runtime numbers are only comparable across simulators when the
    interpreter matches; recording it makes the comparison honest (CPython
    vs PyPy can differ by an order of magnitude on these baselines)."""
    return os.path.basename(python or sys.executable)


def _fmt_suffix_number(value: float) -> str:
    text = f"{float(value):g}"
    return text.replace(".", "p").replace("-", "m")


def _warmup_suffix(static_warmup_days: float = 0.0,
                   amhs_settling_days: float = 0.0) -> str:
    suffix = ""
    if static_warmup_days:
        suffix += f"_sw{_fmt_suffix_number(static_warmup_days)}"
    if amhs_settling_days:
        suffix += f"_as{_fmt_suffix_number(amhs_settling_days)}"
    return suffix


def _aggregate_lots(rows: dict[str, dict[str, Any]],
                    warmup_days: float = 0.0) -> dict[str, Any]:
    # Warm-up exclusion uses a completion window: keep lots whose done_at is at
    # or after the cutoff.  Completion-based (not release-based) because initial
    # WIP carries release_at < 0, which would distort a release-based filter.
    if warmup_days and warmup_days > 0:
        cutoff = warmup_days * 86400
        rows = {
            k: v for k, v in rows.items()
            if v.get("done_at", float("-inf")) >= cutoff
        }

    by_lot: dict[str, list[dict[str, Any]]] = {}
    by_cat: dict[str, list[dict[str, Any]]] = {
        "Regular": [],
        "Hot": [],
        "SuperHot": [],
        "Other": [],
    }

    def category(name: str) -> str:
        if name.startswith("SuperHotLot"):
            return "SuperHot"
        if name.startswith("HotLot"):
            return "Hot"
        if name.startswith("Lot"):
            return "Regular"
        return "Other"

    for row in rows.values():
        lot_type = row["lot_type"]
        by_lot.setdefault(lot_type, []).append(row)
        by_cat[category(lot_type)].append(row)

    def agg(items: list[dict[str, Any]]) -> dict[str, Any] | None:
        # Schema mirrors src/ufast/results._aggregate (U-FAST) so all three
        # simulators land in identical CSV columns. lot_rows are in days;
        # the *_s columns convert back to seconds (*86400).
        if not items:
            return None
        import statistics

        n = len(items)
        cts = [x["CT"] for x in items]
        on_time = sum(x["on_time"] for x in items)
        return {
            "throughput": n,
            "avg_cycle_days": round(statistics.mean(cts), 2),
            "median_cycle_days": round(statistics.median(cts), 2),
            "on_time_count": on_time,
            "on_time_pct": round(100 * on_time / n, 1),
            "avg_tardiness_s": round(sum(x["tardiness"] for x in items) / n * 86400, 1),
            "avg_waiting_s": round(sum(x["waiting_time"] for x in items) / n * 86400, 1),
            "avg_processing_s": round(sum(x["processing_time"] for x in items) / n * 86400, 1),
            "avg_transport_s": round(sum(x["transport_time"] for x in items) / n * 86400, 1),
        }

    return {
        "completed": len(rows),
        "by_lot_type": {k: agg(v) for k, v in sorted(by_lot.items())},
        "by_category": {k: agg(v) for k, v in by_cat.items() if v},
    }


def _fill_template(template: str, **values: Any) -> str:
    code = template
    for key, value in values.items():
        code = code.replace(f"@@{key}@@", repr(value))
    return code


PYSC_CODE = r"""
import json
import time
from collections import defaultdict

from simulation.dispatching.dispatcher import dispatcher_map
from simulation.file_instance import FileInstance
from simulation.greedy import get_lots_to_dispatch_by_machine, get_lots_to_dispatch_by_lot
from simulation.plugins.cost_plugin import CostPlugin
from simulation.randomizer import Randomizer
from simulation.read import read_all

dataset = @@dataset@@
days = @@days@@
dispatcher_name = @@dispatcher@@
seed = @@seed@@
alg = @@alg@@

files = read_all('datasets/' + dataset)
run_to = 3600 * 24 * days
Randomizer().random.seed(seed)
l4m = alg == 'l4m'
instance = FileInstance(files, run_to, l4m, [CostPlugin()])
dispatcher = dispatcher_map[dispatcher_name]

t0 = time.time()
while not instance.done:
    done = instance.next_decision_point()
    if done or instance.current_time > run_to:
        break
    if l4m:
        machine, lots = get_lots_to_dispatch_by_machine(instance, dispatcher)
        if lots is None:
            instance.usable_machines.remove(machine)
        else:
            instance.dispatch(machine, lots)
    else:
        machine, lots = get_lots_to_dispatch_by_lot(instance, instance.current_time, dispatcher)
        if lots is None:
            instance.usable_lots.clear()
            instance.lot_in_usable.clear()
            instance.next_step()
        else:
            instance.dispatch(machine, lots)
instance.finalize()

rows = {}
for lot in instance.done_lots:
    rows[f'{lot.name}_{lot.idx}'] = {
        'lot_type': lot.name,
        'CT': (lot.done_at - lot.release_at) / 86400,
        'on_time': 1 if lot.done_at <= lot.deadline_at else 0,
        'tardiness': max(0, lot.done_at - lot.deadline_at) / 86400,
        'waiting_time': lot.waiting_time / 86400,
        'processing_time': lot.processing_time / 86400,
        'transport_time': lot.transport_time / 86400,
        'waiting_time_batching': lot.waiting_time_batching / 86400,
        'release_at': lot.release_at,
        'done_at': lot.done_at,
    }

print('JSON_RESULT=' + json.dumps({
    'meta': {
        'simulator': 'PySCFabSim',
        'dataset': dataset,
        'days': days,
        'dispatcher': dispatcher_name,
        'seed': seed,
        'alg': alg,
        'wall_time_s': time.time() - t0,
        'sim_time_days': instance.current_time_days,
        'active_lots': len(instance.active_lots),
    },
    'lot_rows': rows,
}))
"""


LOGI_CODE = r"""
import json
import simulation.stats as _stats

# Non-invasive: attach release_at/done_at so the harness can apply a warm-up
# window.  greedy.py calls simulation.stats.get_lot_statistics via the module,
# so patching the module attribute is picked up inside run_greedy_core.
_orig_lot_stats = _stats.get_lot_statistics
def _lot_stats_with_times(instance):
    rows = _orig_lot_stats(instance)
    for lot in instance.done_lots:
        lot_id = f'{lot.name}_{lot.idx}'
        if lot_id in rows:
            rows[lot_id]['release_at'] = lot.release_at
            rows[lot_id]['done_at'] = lot.done_at
    return rows
_stats.get_lot_statistics = _lot_stats_with_times

from simulation.greedy import run_greedy_core

class P:
    dataset = @@dataset@@
    days = @@days@@
    dispatcher = @@dispatcher@@
    congestion_factor = @@cf@@
    max_transport_load = @@max_transport_load@@
    max_congestion_factor = @@cf_max@@
    alg = @@alg@@
    wandb = False
    chart = False

rows, duration = run_greedy_core(P(), seed=@@seed@@)
print('JSON_RESULT=' + json.dumps({
    'meta': {
        'simulator': 'LogiFabSim',
        'dataset': P.dataset,
        'days': P.days,
        'dispatcher': P.dispatcher,
        'seed': @@seed@@,
        'alg': P.alg,
        'congestion_factor': P.congestion_factor,
        'max_transport_load': P.max_transport_load,
        'max_congestion_factor': P.max_congestion_factor,
        'wall_time_s': duration.total_seconds(),
    },
    'lot_rows': rows,
}))
"""


def run_pysc(dataset: str, days: int, dispatcher: str, seed: int, alg: str,
             python: str | None = None, warmup_days: float = 0.0) -> dict[str, Any]:
    if dataset == "HVLM":
        external_dataset = "SMT2020_HVLM"
    elif dataset == "LVHM":
        external_dataset = "SMT2020_LVHM"
    elif dataset == "LVLM":
        external_dataset = "SMT2020_LVLM"
    else:
        external_dataset = dataset
    code = _fill_template(
        PYSC_CODE,
        dataset=external_dataset,
        days=days,
        dispatcher=dispatcher,
        seed=seed,
        alg=alg,
    )
    _require_baseline(PYSC_DIR, "PySCFabSim",
                      "git clone https://github.com/prosysscience/PySCFabSim-release "
                      "external/PySCFabSim-release  (or set UFAST_PYSC_DIR)")
    result = _run_python(PYSC_DIR, code, python=python)
    result["meta"]["dataset_short"] = dataset
    result["meta"]["interpreter"] = _interpreter_label(python)
    result["meta"]["warmup_days"] = warmup_days
    result["production"] = _aggregate_lots(result["lot_rows"], warmup_days)
    return result


def run_logi(
    dataset: str,
    days: int,
    dispatcher: str,
    seed: int,
    alg: str,
    cf: str | None,
    cf_max: float | None,
    max_transport_load: int,
    python: str | None = None,
    warmup_days: float = 0.0,
) -> dict[str, Any]:
    code = _fill_template(
        LOGI_CODE,
        dataset=dataset,
        days=days,
        dispatcher=dispatcher,
        seed=seed,
        alg=alg,
        cf=cf,
        cf_max=cf_max,
        max_transport_load=max_transport_load,
    )
    _require_baseline(LOGI_DIR, "LogiFabSim",
                      "place the LogiFabSim checkout at external/j3c-fork "
                      "(or set UFAST_LOGI_DIR); U-FAST itself does not need it")
    result = _run_python(LOGI_DIR, code, python=python)
    result["meta"]["dataset_short"] = dataset
    result["meta"]["interpreter"] = _interpreter_label(python)
    result["meta"]["warmup_days"] = warmup_days
    result["production"] = _aggregate_lots(result["lot_rows"], warmup_days)
    return result


# ─────────────────────────── U-FAST ───────────────────────────

# The line with which `python -m ufast.cosim.run` reports its result file on stdout.
UFAST_SAVED_MARKER = "[U-FAST] results saved: "

# The settings (keys of the result meta) that identify a U-FAST run of this script.
UFAST_SETTING_KEYS = (
    "dataset_short", "days", "num_oht", "seed", "dispatcher", "congestion_model",
    "machine_selection", "static_warmup_days", "amhs_settling_days", "idle_positioning",
)
# What a run of this script leaves at the default of ufast-run (run_fills gives no option
# for it): a result that differs in one of these is another experiment, e.g. one of a
# sweep in the same results folder. (The vehicle block is compared as a whole, see
# default_vehicle_meta.)
UFAST_FIXED_SETTINGS = {
    "rail_short": "SMAT2022.rail",
    "amhs_strategy": "fifo",
    "alpha": 0.05,
    "load_factor": 1.0,
    "routing_model": "off",
    "relocate_move": "on",
    "handling": "on",
    "deadlock_check_interval_s": 60.0,
    "custom_strategies": {},
}


def default_vehicle_meta() -> dict[str, Any]:
    """The vehicle block of the meta of a run without vehicle options: the values of
    dataset/vehicle_spec.json (a result is compared with the values, since another spec
    file can have the same file name)."""
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    from ufast.cosim.vehicle import load_vehicle_spec
    return load_vehicle_spec().as_meta()


def ufast_settings(dataset: str, days: int, oht: int, seed: int,
                   dispatcher: str = "fifo", congestion: str = "queue",
                   idle: str = "circulate", machine_selection: str = "exact",
                   static_warmup_days: float = 0.0,
                   amhs_settling_days: float = 0.0) -> dict[str, Any]:
    """The meta entries a U-FAST result has when it was run with these settings."""
    return {
        "dataset_short": dataset,
        "days": days,
        "num_oht": oht,
        "seed": seed,
        "dispatcher": dispatcher,
        "congestion_model": congestion,
        "machine_selection": machine_selection,
        "static_warmup_days": static_warmup_days,
        "amhs_settling_days": amhs_settling_days,
        "idle_positioning": idle,
        **UFAST_FIXED_SETTINGS,
        "vehicle": default_vehicle_meta(),
    }


def _same_setting(found: Any, wanted: Any) -> bool:
    """Numbers are compared as floats (30 == 30.0), everything else as it is."""
    if isinstance(wanted, bool) or isinstance(found, bool):
        return found is wanted
    if isinstance(wanted, (int, float)):
        try:
            return float(found) == float(wanted)
        except (TypeError, ValueError):
            return False
    return found == wanted


def ufast_meta_matches(meta: dict[str, Any], wanted: dict[str, Any]) -> bool:
    """True if `meta` has every setting of `wanted` with the same value.

    A setting that `meta` does not have at all does not match: it cannot be told how
    that run was made. A dotted name ("vehicle.source") is an entry of a block."""
    def found(key: str):
        node: Any = meta
        for part in ([key] if key in meta else key.split(".")):
            if not isinstance(node, dict) or part not in node:
                return False, None
            node = node[part]
        return True, node

    for key, value in wanted.items():
        there, got = found(key)
        if not there or not _same_setting(got, value):
            return False
    return True


def find_ufast_result(folders: Iterable[Path | str],
                      wanted: dict[str, Any]) -> Path | None:
    """The newest result file of a U-FAST production run with the settings `wanted`.

    Looks at every *.json below `folders` (folders that do not exist are skipped) and
    goes by the meta of the files, not by their names. Skipped are files that are not
    results of the runner: no JSON object, no dict "meta", a mode other than
    "production", or a "simulator" entry in the meta (those are the copies and caches
    this script writes with write_result; they have no _lots.csv next to them).
    Returns None if no file matches. "Newest" is by modification time."""
    best: tuple[float, str] | None = None
    seen: set[str] = set()
    for folder in folders:
        folder = Path(folder)
        if not folder.is_dir():
            continue
        for path in folder.rglob("*.json"):
            key = os.path.realpath(path)
            if key in seen or path.name.startswith(".") or not path.is_file():
                continue
            seen.add(key)
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            meta = data.get("meta") if isinstance(data, dict) else None
            if not isinstance(meta, dict) or meta.get("mode") != "production":
                continue
            if "simulator" in meta or not ufast_meta_matches(meta, wanted):
                continue
            candidate = (path.stat().st_mtime, str(path))
            if best is None or candidate > best:
                best = candidate
    return Path(best[1]) if best else None


def _fills_lot_rows(json_path: Path) -> dict[str, dict[str, Any]] | None:
    """Build lot_rows (same schema as the baselines) from U-FAST's _lots.csv.

    Lets the warm-up window apply uniformly across all three simulators.
    Returns None when the per-lot CSV is absent (older runs)."""
    csv_path = json_path.with_name(json_path.stem + "_lots.csv")
    if not csv_path.exists():
        return None
    import csv as _csv

    rows: dict[str, dict[str, Any]] = {}
    with open(csv_path, encoding="utf-8") as f:
        for i, r in enumerate(_csv.DictReader(f)):
            rows[f"{r['lot_name']}_{i}"] = {
                "lot_type": r["lot_name"],
                "CT": float(r["cycle_time_days"]),
                "on_time": int(r["on_time"]),
                "tardiness": float(r["tardiness_s"]) / 86400,
                "waiting_time": float(r["waiting_s"]) / 86400,
                "processing_time": float(r["processing_s"]) / 86400,
                "transport_time": float(r["transport_s"]) / 86400,
                "release_at": float(r["release_at"]),
                "done_at": float(r["done_at"]),
            }
    return rows


def _load_ufast_result(path: Path, warmup_days: float = 0.0,
                       static_warmup_days: float = 0.0,
                       amhs_settling_days: float = 0.0) -> dict[str, Any]:
    """Read one result file of the U-FAST runner and bring it to the common form."""
    path = Path(path)
    with open(path, encoding="utf-8") as f:
        result = json.load(f)
    result["meta"]["simulator"] = "U-FAST"
    result["meta"].setdefault("interpreter", _interpreter_label(sys.executable))
    result["meta"]["warmup_days"] = warmup_days
    result["meta"].setdefault("static_warmup_days", static_warmup_days)
    result["meta"].setdefault("amhs_settling_days", amhs_settling_days)

    # Re-aggregate from per-lot CSV so warm-up applies the same way as baselines.
    lot_rows = _fills_lot_rows(path)
    if lot_rows is not None:
        result["lot_rows"] = lot_rows
        result["production"] = _aggregate_lots(lot_rows, warmup_days)
    elif warmup_days:
        print(f"[U-FAST] warning: _lots.csv missing; warm-up not applied "
              f"(using all lots): {path.name}")
    return result


def load_fills(dataset: str, days: int, oht: int, seed: int,
               warmup_days: float = 0.0, machine_selection: str = "exact",
               static_warmup_days: float = 0.0,
               amhs_settling_days: float = 0.0,
               congestion: str = "queue", dispatcher: str = "fifo",
               idle: str = "circulate",
               search_dirs: Iterable[Path | str] | None = None) -> dict[str, Any]:
    """Load the newest existing U-FAST result with these settings (no run).

    The result is found by its meta (find_ufast_result) below `search_dirs`; the
    default is the results folder of the repository and the folder this script runs
    U-FAST into by default. FileNotFoundError if no result has these settings.

    `idle` is compared with the idle mode the run really used: a run asked to
    circulate on a layout without a loop is recorded as "off".
    """
    if search_dirs is None:
        search_dirs = [UFAST_RESULTS_ROOT, OUT_DIR / "ufast"]
    folders = [Path(d) for d in search_dirs]
    wanted = ufast_settings(dataset, days, oht, seed, dispatcher=dispatcher,
                            congestion=congestion, idle=idle,
                            machine_selection=machine_selection,
                            static_warmup_days=static_warmup_days,
                            amhs_settling_days=amhs_settling_days)
    path = find_ufast_result(folders, wanted)
    if path is None:
        settings = ", ".join(
            "vehicle=the values of dataset/vehicle_spec.json" if key == "vehicle"
            else f"{key}={value}" for key, value in wanted.items())
        raise FileNotFoundError(
            f"No U-FAST result with these settings: {settings}\n"
            f"  searched: {', '.join(str(d) for d in folders)}\n"
            f"  (idle_positioning is the mode the run really used: 'circulate' on a "
            f"layout without a loop is recorded as 'off')\n"
            f"  → use --fills-source run to run it first"
        )
    print(f"[U-FAST] loading existing result: {path}")
    return _load_ufast_result(path, warmup_days, static_warmup_days, amhs_settling_days)


def _saved_result_path(stdout: str) -> Path | None:
    """The result file a U-FAST run reports on stdout; None if it reports none."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith(UFAST_SAVED_MARKER):
            text = line[len(UFAST_SAVED_MARKER):].strip()
            if not text:
                return None
            path = Path(text)
            # the run is started in ROOT, so a relative path is relative to it
            return path if path.is_absolute() else ROOT / path
    return None


def run_fills(dataset: str, days: int, oht: int, dispatcher: str, seed: int,
              warmup_days: float = 0.0, machine_selection: str = "exact",
              static_warmup_days: float = 0.0,
              amhs_settling_days: float = 0.0,
              congestion: str = "queue", idle: str = "circulate",
              results_dir: Path | str | None = None) -> dict[str, Any]:
    """Run the U-FAST co-sim live via `-m ufast.cosim.run`, then load its result JSON.

    Regenerating per seed means changing --seed just works without a manual
    pre-run.  Uses the fifo AMHS strategy; the congestion model (default queue = the
    representative blocking model; for the earlier delay-based E1 results use
    --ufast-congestion section_local) and the idle mode are always given explicitly,
    so the run does not depend on the defaults of the runner.

    The run writes its folder <run_id>/ into `results_dir` (default: the folder
    ufast/ of the default --out-dir). The result file is the one the run reports on
    stdout; its name is never guessed.
    """
    results_dir = os.path.abspath(results_dir if results_dir else OUT_DIR / "ufast")
    dataset_dir = f"dataset/{dataset}"
    rail_file = "dataset/SMAT2022.rail"
    cmd = [
        sys.executable, "-m", "ufast.cosim.run", dataset_dir, rail_file,
        "--days", str(days), "--oht", str(oht), "--seed", str(seed),
        "--congestion", congestion,
        "--dispatcher", dispatcher,
        "--machine-selection", machine_selection,
        "--static-warmup-days", str(static_warmup_days),
        "--amhs-settling-days", str(amhs_settling_days),
        "--idle", idle,
        "--results-dir", results_dir,
    ]
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    print(f"[U-FAST] live run: {' '.join(cmd)} (cwd={ROOT})")
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env,
                          text=True, capture_output=True, check=False)
    stdout, stderr = proc.stdout or "", proc.stderr or ""
    tail = f"STDOUT:\n{stdout[-2000:]}\nSTDERR:\n{stderr[-2000:]}"
    if proc.returncode != 0:
        raise RuntimeError(f"U-FAST run failed (exit code {proc.returncode}).\n{tail}")
    path = _saved_result_path(stdout)
    if path is None:
        raise RuntimeError(
            f"U-FAST run did not report its result file "
            f"(no line '{UFAST_SAVED_MARKER}<path>' on stdout).\n{tail}")
    if not path.is_file():
        raise RuntimeError(f"U-FAST run reported a result file that does not exist: "
                           f"{path}\n{tail}")
    return _load_ufast_result(path, warmup_days, static_warmup_days, amhs_settling_days)


# ─────────────────────────── file names ───────────────────────────

def baseline_file_name(simulator: str, dataset: str, days: int, seed: int,
                       dispatcher: str = "fifo", alg: str = "l4m",
                       cf_name: str | None = None) -> str:
    """File name of a baseline result, in the cache and in --out-dir.

    <simulator>_<dataset>_<days>d_s<seed>[_<cf>][_<dispatcher>][_<alg>].json
    with <cf> for LogiFabSim only ("none" without a congestion factor), <dispatcher>
    only when it is not fifo and <alg> only when it is not l4m, so that the names of
    the default settings are the ones they have always been."""
    sim = simulator.lower()
    suffix = f"_{cf_name or 'none'}" if sim == "logifabsim" else ""
    if dispatcher != "fifo":
        suffix += f"_{dispatcher}"
    if alg != "l4m":
        suffix += f"_{alg}"
    return f"{sim}_{dataset}_{days}d_s{seed}{suffix}.json"


def ufast_file_name(meta: dict[str, Any]) -> str:
    """File name of a U-FAST result in --out-dir, from the meta of the result.

    u-fast_<dataset>_<days>d_s<seed>_<num_oht>oht[_<dispatcher>][_<congestion>]
    [_idle<mode>][_<machine selection>][_sw<days>][_as<days>].json
    A part in brackets is left out for the default (fifo, queue, circulate, exact,
    no warm-up)."""
    dataset = meta.get("dataset_short") or meta.get("dataset")
    suffix = f"_{meta.get('num_oht', 0)}oht"
    if meta.get("dispatcher", "fifo") != "fifo":
        suffix += f"_{meta['dispatcher']}"
    if meta.get("congestion_model", "queue") != "queue":
        suffix += f"_{meta['congestion_model']}"
    if meta.get("idle_positioning", "circulate") != "circulate":
        suffix += f"_idle{meta['idle_positioning']}"
    if meta.get("machine_selection", "exact") != "exact":
        suffix += f"_{meta['machine_selection']}"
    suffix += _warmup_suffix(
        float(meta.get("static_warmup_days", 0.0) or 0.0),
        float(meta.get("amhs_settling_days", 0.0) or 0.0),
    )
    return f"u-fast_{dataset}_{meta['days']}d_s{meta['seed']}{suffix}.json"


def result_file_name(meta: dict[str, Any]) -> str:
    """File name of a result of any of the three simulators, from its meta."""
    sim = meta["simulator"].lower()
    if sim == "u-fast":
        return ufast_file_name(meta)
    dataset = meta.get("dataset_short") or meta.get("dataset")
    if sim in ("pyscfabsim", "logifabsim"):
        return baseline_file_name(sim, dataset, meta["days"], meta["seed"],
                                  dispatcher=meta.get("dispatcher") or "fifo",
                                  alg=meta.get("alg") or "l4m",
                                  cf_name=meta.get("congestion_factor"))
    return f"{sim}_{dataset}_{meta['days']}d_s{meta['seed']}.json"


def _write_json(result: dict[str, Any], path: Path) -> Path:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    return path


def write_result(result: dict[str, Any], out_dir: Path) -> Path:
    return _write_json(result, Path(out_dir) / result_file_name(result["meta"]))


def cached_baseline(cache_path: Path, label: str, dispatcher: str, alg: str,
                    warmup_days: float, run) -> dict[str, Any]:
    """The baseline result of `cache_path`, made by `run()` if it is not there yet.

    `cache_path` is built with baseline_file_name, the same function that names the
    files write_result writes. A file of that name that was made with another
    dispatcher or alg (caches written before these were part of the name) is not
    used: the baseline is run again and the file replaced."""
    cache_path = Path(cache_path)
    if cache_path.exists():
        with open(cache_path, encoding="utf-8") as f:
            result = json.load(f)
        meta = result["meta"]
        made_with = (meta.get("dispatcher", dispatcher), meta.get("alg", alg))
        if made_with == (dispatcher, alg):
            print(f"[baseline] Loading cached {label} from {cache_path.name}")
            # Re-aggregate: the cache may have been written with another warm-up.
            result["production"] = _aggregate_lots(result["lot_rows"], warmup_days)
            meta["warmup_days"] = warmup_days
            return result
        print(f"[baseline] Cache {cache_path.name} was made with dispatcher/alg "
              f"{'/'.join(made_with)}, not {dispatcher}/{alg}: running again")
    print(f"[baseline] Running {label}")
    result = run()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(result, cache_path)
    return result


def make_summary(results: list[dict[str, Any]], out_dir: Path) -> Path:
    rows = []
    for result in results:
        meta = result["meta"]
        prod = result["production"]
        equipment = result.get("equipment", {}) or {}
        amhs = result.get("amhs", {}) or {}
        by_cat = prod.get("by_category", {})
        days = meta["days"]
        wall_time_s = meta.get("wall_time_s", 0.0)
        completed_total = prod.get("completed", "")
        runtime_min_per_sim_year = (wall_time_s / 60.0) * (365.0 / days) if days else ""
        for category, values in by_cat.items():
            rows.append({
                "simulator": meta["simulator"],
                "dataset": meta.get("dataset_short") or meta.get("dataset"),
                "days": days,
                "seed": meta["seed"],
                "variant": meta.get("congestion_factor", meta.get("congestion_model", "")) or "none",
                "num_oht": meta.get("num_oht", ""),
                "dispatcher": meta.get("dispatcher", ""),
                "alg": meta.get("alg", ""),
                "idle": meta.get("idle_positioning", ""),
                "category": category,
                "completed_total": completed_total,
                **values,
                "starvation_count": equipment.get("starvation_count", ""),
                "total_starvation_s": equipment.get("total_starvation_s", ""),
                "avg_starvation_s": equipment.get("avg_starvation_s", ""),
                "p95_starvation_s": equipment.get("p95_starvation_s", ""),
                "breakdown_count": equipment.get("breakdown_count", ""),
                "breakdown_time_s": equipment.get("breakdown_time_s", ""),
                "pm_count": equipment.get("pm_count", ""),
                "pm_time_s": equipment.get("pm_time_s", ""),
                "total_downtime_s": equipment.get("total_downtime_s", ""),
                "amhs_avg_oht_wait_s": amhs.get("avg_oht_wait_s", ""),
                "amhs_avg_empty_travel_s": amhs.get("avg_empty_travel_s", ""),
                "amhs_avg_loaded_travel_s": amhs.get("avg_loaded_travel_s", ""),
                "amhs_avg_transport_s": amhs.get("avg_transport_s", ""),
                "amhs_avg_delivery_s": amhs.get("avg_delivery_s", ""),
                "amhs_avg_congestion_factor": amhs.get("avg_congestion_factor", ""),
                "amhs_max_queue": amhs.get("max_queue", ""),
                "warmup_days": meta.get("warmup_days", ""),
                "static_warmup_days": meta.get("static_warmup_days", ""),
                "amhs_settling_days": meta.get("amhs_settling_days", ""),
                "interpreter": meta.get("interpreter", ""),
                "wall_time_s": wall_time_s,
                "runtime_min_per_sim_year": runtime_min_per_sim_year,
            })
    path = out_dir / "summary_by_category.csv"
    if not rows:
        return path
    import csv

    preferred = [
        "simulator",
        "dataset",
        "days",
        "seed",
        "variant",
        "num_oht",
        "dispatcher",
        "alg",
        "idle",
        "category",
        "completed_total",
        "throughput",
        "avg_cycle_days",
        "median_cycle_days",
        "on_time_count",
        "on_time_pct",
        "avg_tardiness_s",
        "avg_waiting_s",
        "avg_processing_s",
        "avg_transport_s",
        "starvation_count",
        "total_starvation_s",
        "avg_starvation_s",
        "p95_starvation_s",
        "breakdown_count",
        "breakdown_time_s",
        "pm_count",
        "pm_time_s",
        "total_downtime_s",
        "amhs_avg_oht_wait_s",
        "amhs_avg_empty_travel_s",
        "amhs_avg_loaded_travel_s",
        "amhs_avg_transport_s",
        "amhs_avg_delivery_s",
        "amhs_avg_congestion_factor",
        "amhs_max_queue",
        "warmup_days",
        "static_warmup_days",
        "amhs_settling_days",
        "interpreter",
        "wall_time_s",
        "runtime_min_per_sim_year",
    ]
    extra = sorted({key for row in rows for key in row.keys()} - set(preferred))
    fieldnames = preferred + extra
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def load_existing_results(out_dir: Path) -> list[dict[str, Any]]:
    results = []
    for path in sorted(out_dir.glob("*.json")):
        with open(path, encoding="utf-8") as f:
            results.append(json.load(f))
    return results


def _simulator_label(meta: dict[str, Any]) -> str:
    sim = meta["simulator"]
    if sim == "LogiFabSim":
        return f"LogiFabSim:{meta.get('congestion_factor') or 'none'}"
    return sim


def series_labels(results: list[dict[str, Any]]) -> list[str]:
    """The legend entries of the results of one figure: the simulator, and its settings
    where two results have the same simulator (--summarize-only reads every result of
    the folder, also those of earlier calls with other settings)."""
    names = [_simulator_label(result["meta"]) for result in results]
    labels = []
    for name, result in zip(names, results):
        if names.count(name) > 1:
            meta = result["meta"]
            parts = [f"{meta['num_oht']} OHTs"] if "num_oht" in meta else []
            parts += [str(meta[key]) for key in ("dispatcher", "alg", "congestion_model",
                                                 "idle_positioning", "machine_selection")
                      if meta.get(key) not in (None, "")]
            parts += [f"s{meta['seed']}", f"{meta['days']}d"]
            parts += [f"{text} {meta[key]:g} d" for key, text in (
                ("static_warmup_days", "static warm-up"), ("amhs_settling_days", "settling"))
                if isinstance(meta.get(key), (int, float)) and meta[key] > 0]
            name = f"{name} ({', '.join(parts)})"
        labels.append(name)
    # still the same: number them
    return [f"{name} #{labels[:i].count(name) + 1}" if labels.count(name) > 1 else name
            for i, name in enumerate(labels)]


def make_graphs(results: list[dict[str, Any]], out_dir: Path) -> list[Path]:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
    except Exception as exc:
        print(f"Skipping graphs: {exc}")
        return []

    graph_dir = out_dir / "graphs"
    graph_dir.mkdir(parents=True, exist_ok=True)
    written = []

    by_dataset: dict[str, list[dict[str, Any]]] = {}
    for result in results:
        dataset = result["meta"].get("dataset_short") or result["meta"].get("dataset")
        by_dataset.setdefault(dataset, []).append(result)

    colors = {
        "PySCFabSim": "#6b7280",
        "LogiFabSim:none": "#2563eb",
        "LogiFabSim:linear": "#60a5fa",
        "LogiFabSim:flat": "#93c5fd",
        "LogiFabSim:exp": "#1d4ed8",
        "U-FAST": "#dc2626",
    }

    for dataset, dataset_results in by_dataset.items():
        categories = sorted({
            cat
            for result in dataset_results
            for cat in result.get("production", {}).get("by_category", {})
        })
        if not categories:
            continue

        metrics = [
            ("avg_cycle_days", "Cycle Time", "days"),
            ("throughput", "Throughput", f"lots / {dataset_results[0]['meta']['days']}d"),
            ("on_time_pct", "On-Time Rate", "%"),
        ]

        fig, axes = plt.subplots(1, 3, figsize=(15, 4.8), constrained_layout=True)
        fig.suptitle(f"{dataset}: baseline comparison", fontsize=15, fontweight="bold")

        x = np.arange(len(categories))
        width = min(0.22, 0.75 / max(1, len(dataset_results)))
        offsets = np.linspace(
            -width * (len(dataset_results) - 1) / 2,
            width * (len(dataset_results) - 1) / 2,
            len(dataset_results),
        )

        labels = series_labels(dataset_results)
        for ax, (metric, title, ylabel) in zip(axes, metrics):
            for result, offset, label in zip(dataset_results, offsets, labels):
                by_cat = result["production"]["by_category"]
                values = [
                    (by_cat.get(category) or {}).get(metric, 0.0)
                    for category in categories
                ]
                bars = ax.bar(
                    x + offset,
                    values,
                    width,
                    label=label,
                    color=colors.get(label),
                )
                for bar, value in zip(bars, values):
                    text = f"{value:,.0f}" if value >= 100 else f"{value:.1f}"
                    ax.annotate(
                        text,
                        (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                        xytext=(0, 3),
                        textcoords="offset points",
                        ha="center",
                        va="bottom",
                        fontsize=7,
                    )
            ax.set_title(title)
            ax.set_ylabel(ylabel)
            ax.set_xticks(x)
            ax.set_xticklabels(categories, rotation=25, ha="right")
            ax.grid(axis="y", color="#e5e7eb")
            ax.spines[["top", "right"]].set_visible(False)
            if metric == "on_time_pct":
                ax.set_ylim(0, 110)
        handles, names = axes[-1].get_legend_handles_labels()
        if any("(" in name for name in names):
            # entries that name their settings are wider than a panel: below the panels
            fig.legend(handles, names, frameon=False, loc="outside lower center", ncol=1)
        else:
            axes[-1].legend(frameon=False, loc="best")

        path = graph_dir / f"{dataset.lower()}_baseline_comparison.png"
        fig.savefig(path, dpi=180, bbox_inches="tight")
        plt.close(fig)
        written.append(path)

    return written


# LogiFabSim congestion-factor variants of --logi-cf: name -> (cf, cf_max).
LOGI_CF_OPTIONS = {
    "none": (None, None),
    "flat": ("flat", 2),
    "linear": ("linear", 1),
    "exp": ("exp", 2),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run PySCFabSim, LogiFabSim and U-FAST under the same conditions and "
                    "compare their KPIs (summary_by_category.csv in --out-dir and one "
                    "figure per dataset in its graphs/ folder).",
        epilog="For a sweep over the OHT fleet size (the former --mode sweep) use "
               "scripts/run_sweep.py.",
    )
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--datasets", nargs="+", default=["HVLM", "LVHM", "LVLM"])
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--dispatcher", default="fifo")
    parser.add_argument("--alg", default="l4m", choices=["l4m", "m4l"])
    parser.add_argument("--oht", type=int, default=100,
                        help="U-FAST OHT fleet size (for several fleet sizes see "
                             "scripts/run_sweep.py).")
    parser.add_argument("--simulators", nargs="+", default=["pysc", "logi", "fills"])
    parser.add_argument("--logi-cf", nargs="+", default=["none"])
    parser.add_argument(
        "--out-dir", default=str(OUT_DIR),
        help="Folder for the result files, the summary and the figures. U-FAST runs "
             "write their run folders to <out-dir>/ufast/.",
    )
    parser.add_argument("--summarize-only", action="store_true")
    parser.add_argument(
        "--baseline-python", default=None,
        help="Interpreter for running PySCFabSim/LogiFabSim (e.g. path to pypy3). "
             "Default = current python (same as U-FAST). Recommended to set explicitly "
             "for a fair runtime comparison.",
    )
    parser.add_argument(
        "--ufast-congestion", default="queue",
        choices=["queue", "section_local", "global_tip", "off"],
        help="U-FAST congestion model (default queue = representative blocking model; "
             "use section_local for the delay-based comparison).",
    )
    parser.add_argument(
        "--ufast-idle", default="circulate", choices=["off", "on", "circulate"],
        help="U-FAST idle mode, passed to the run as --idle (default circulate).",
    )
    parser.add_argument(
        "--fills-source", default="run", choices=["run", "load"],
        help="run = live run via -m ufast.cosim.run (regenerated per seed), load = take "
             "the newest existing result with the same settings (found by its meta in "
             "results/ and <out-dir>/ufast/).",
    )
    parser.add_argument(
        "--warmup-days", type=float, default=0.0,
        help="Warm-up period before steady state (days). Only lots whose done_at is "
             "after this time are aggregated.",
    )
    parser.add_argument(
        "--static-warmup-days", type=float, default=0.0,
        help="U-FAST only: use static transport during this initial period.",
    )
    parser.add_argument(
        "--amhs-settling-days", type=float, default=0.0,
        help="U-FAST only: run AMHS after static warm-up before KPI aggregation.",
    )
    parser.add_argument(
        "--machine-selection", default="exact", choices=["exact", "nearest"],
        help="U-FAST machine selection: exact (exact route, default) / nearest (rough, "
             "fast, approximate transport).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    effective_warmup_days = max(
        args.warmup_days,
        args.static_warmup_days + args.amhs_settling_days,
    )

    baseline_py = args.baseline_python
    fills_py = sys.executable
    if baseline_py and os.path.basename(baseline_py) != os.path.basename(fills_py):
        print(
            f"[fairness] baseline={_interpreter_label(baseline_py)} vs "
            f"U-FAST={_interpreter_label(fills_py)} — interpreters differ. "
            f"State this difference in the paper when comparing runtimes."
        )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ufast_dir = out_dir / "ufast"
    results = []
    written = []

    if args.summarize_only:
        results = load_existing_results(out_dir)
    else:
        for dataset in args.datasets:
            if "pysc" in args.simulators:
                result = cached_baseline(
                    BASELINE_CACHE_DIR / baseline_file_name(
                        "PySCFabSim", dataset, args.days, args.seed,
                        dispatcher=args.dispatcher, alg=args.alg),
                    f"PySCFabSim for {dataset} ({args.days}d)",
                    args.dispatcher, args.alg, effective_warmup_days,
                    lambda: run_pysc(dataset, args.days, args.dispatcher, args.seed,
                                     args.alg, python=baseline_py,
                                     warmup_days=effective_warmup_days),
                )
                results.append(result)
                written.append(write_result(result, out_dir))

            if "logi" in args.simulators:
                for cf_name in args.logi_cf:
                    cf, cf_max = LOGI_CF_OPTIONS[cf_name]
                    result = cached_baseline(
                        BASELINE_CACHE_DIR / baseline_file_name(
                            "LogiFabSim", dataset, args.days, args.seed,
                            dispatcher=args.dispatcher, alg=args.alg, cf_name=cf_name),
                        f"LogiFabSim ({cf_name}) for {dataset} ({args.days}d)",
                        args.dispatcher, args.alg, effective_warmup_days,
                        lambda: run_logi(
                            dataset, args.days, args.dispatcher, args.seed, args.alg,
                            cf, cf_max, max_transport_load=300, python=baseline_py,
                            warmup_days=effective_warmup_days),
                    )
                    results.append(result)
                    written.append(write_result(result, out_dir))

            if "fills" in args.simulators:
                if args.fills_source == "run":
                    result = run_fills(dataset, args.days, args.oht,
                                       args.dispatcher, args.seed,
                                       warmup_days=effective_warmup_days,
                                       machine_selection=args.machine_selection,
                                       static_warmup_days=args.static_warmup_days,
                                       amhs_settling_days=args.amhs_settling_days,
                                       congestion=args.ufast_congestion,
                                       idle=args.ufast_idle,
                                       results_dir=ufast_dir)
                else:
                    result = load_fills(dataset, args.days, args.oht, args.seed,
                                        warmup_days=effective_warmup_days,
                                        machine_selection=args.machine_selection,
                                        static_warmup_days=args.static_warmup_days,
                                        amhs_settling_days=args.amhs_settling_days,
                                        congestion=args.ufast_congestion,
                                        dispatcher=args.dispatcher,
                                        idle=args.ufast_idle,
                                        search_dirs=[UFAST_RESULTS_ROOT, ufast_dir])
                results.append(result)
                written.append(write_result(result, out_dir))

    summary = make_summary(results, out_dir)
    graphs = make_graphs(results, out_dir)
    print("Wrote:")
    for path in written:
        print(f"  {path}")
    print(f"  {summary}")
    for path in graphs:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
