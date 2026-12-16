"""Run the baseline simulators (PySCFabSim, LogiFabSim) for several seeds as references.

    python scripts/baseline_reference.py --out results/fleet_ref --simulators pysc \\
        --dataset HVLM --days 180 --warmup-days 130 --seeds 3
    python scripts/baseline_reference.py --out results/validation_ref \\
        --simulators pysc logi --dataset HVLM --days 60 --warmup-days 14 --seeds 6

PySCFabSim and LogiFabSim are production simulators without vehicles: a transport takes
the time the SMT2020 dataset gives it, whatever the fleet. Run on the dataset, the
dispatching rule, the length and the seeds of a U-FAST experiment, they are a reference
that does not come from U-FAST. Both are external checkouts and are not part of this
repository (see "Baseline simulators" in scripts/README.md: external/PySCFabSim-release
or UFAST_PYSC_DIR, external/j3c-fork or UFAST_LOGI_DIR); a simulator that is not there
ends the script with a message that says where it is looked for.

--seeds N runs the seeds 0 .. N-1 (default 1). --warmup-days is the day the measurement
window begins: give it the measurement start of the U-FAST runs (static warm-up +
AMHS settling). LogiFabSim is run without its transport-time correction unless
--logi-cf names one.

Written to --out, one file per simulator and seed, in the layout of a U-FAST result as
far as the baselines have the numbers:
    <simulator>_<dataset>_<days>d_w<warmup>_<dispatcher>[_<alg>][_cf<correction>]_s<seed>.json
        meta        mode "baseline", simulator, dataset_short, days, dispatcher, alg, seed,
                    measurement_start_days, wall_time_s, (LogiFabSim) congestion_factor
        production  completed, by_category (whole run) and window (start_days, end_days,
                    length_days, completed, by_category: the lots completed from
                    --warmup-days to the end of the run, as in a U-FAST result), with
                    the keys of the U-FAST production block
A file that is there and was made with the settings asked for is not made again, so a
stopped or failed call can be repeated; a file of that name with other settings is made
again. (<alg> is in the name when it is not l4m.)
The files can be read by ufast-aggregate (`ufast-aggregate results/fleet_ref`) and by
scripts/make_paper_figures.py. Keep them in a folder of their own, not in the results
folder of a U-FAST sweep. The script exits with 0 if every run ended well, with 1 if a
run failed (the other runs are still made and written) and with 2 if it cannot write
to --out or the arguments cannot be used.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import compare_baselines  # noqa: E402

SIMULATORS = {"pysc": "PySCFabSim", "logi": "LogiFabSim"}
# LogiFabSim transport-time corrections: name → (congestion factor, its maximum)
LOGI_CF = {"none": (None, None), "flat": ("flat", 2), "linear": ("linear", 1), "exp": ("exp", 2)}
LOGI_MAX_TRANSPORT_LOAD = 300


def file_name(simulator: str, dataset: str, days: int, warmup_days: float, dispatcher: str,
              seed: int, logi_cf: str = "none", alg: str = "l4m") -> str:
    cf = f"_cf{logi_cf}" if simulator == "logi" and logi_cf != "none" else ""
    variant = f"_{alg}" if alg != "l4m" else ""
    return (f"{SIMULATORS[simulator].lower()}_{dataset}_{days}d_w{warmup_days:g}"
            f"_{dispatcher}{variant}{cf}_s{seed}.json")


def settings(simulator: str, dataset: str, days: int, warmup_days: float, dispatcher: str,
             alg: str, seed: int, logi_cf: str = "none") -> dict:
    """The entries of the meta block that say how a reference run was made."""
    meta = {"mode": "baseline", "simulator": SIMULATORS[simulator], "dataset_short": dataset,
            "days": days, "dispatcher": dispatcher, "alg": alg, "seed": seed,
            "measurement_start_days": float(warmup_days)}
    if simulator == "logi":
        meta["congestion_factor"] = logi_cf
    return meta


def reference(raw: dict, simulator: str, dataset: str, days: int, warmup_days: float,
              dispatcher: str, alg: str, seed: int, logi_cf: str = "none") -> dict:
    """The result of a baseline run (as compare_baselines returns it) in U-FAST layout."""
    rows = raw["lot_rows"]
    whole = compare_baselines._aggregate_lots(rows, 0.0)
    # the window ends with the run, as that of a U-FAST result does
    in_time = {name: row for name, row in rows.items()
               if float(row.get("done_at", float("-inf"))) <= days * 86400.0}
    window = compare_baselines._aggregate_lots(in_time, warmup_days)
    meta = settings(simulator, dataset, days, warmup_days, dispatcher, alg, seed, logi_cf)
    meta["wall_time_s"] = raw.get("meta", {}).get("wall_time_s")
    return {"meta": meta,
            "production": {"completed": whole["completed"], "by_category": whole["by_category"],
                           "window": {"start_days": float(warmup_days), "end_days": float(days),
                                      "length_days": float(days) - float(warmup_days),
                                      "completed": window["completed"],
                                      "by_category": window["by_category"]}}}


def run_reference(simulator: str, a, seed: int) -> dict:
    if simulator == "pysc":
        raw = compare_baselines.run_pysc(a.dataset, a.days, a.dispatcher, seed, a.alg,
                                         python=a.baseline_python, warmup_days=a.warmup_days)
    else:
        cf, cf_max = LOGI_CF[a.logi_cf]
        raw = compare_baselines.run_logi(a.dataset, a.days, a.dispatcher, seed, a.alg, cf, cf_max,
                                         max_transport_load=LOGI_MAX_TRANSPORT_LOAD,
                                         python=a.baseline_python, warmup_days=a.warmup_days)
    return reference(raw, simulator, a.dataset, a.days, a.warmup_days, a.dispatcher, a.alg, seed,
                     a.logi_cf)


def _is_reference(path: Path, wanted: dict) -> bool:
    """Is the file a reference that was made with the settings `wanted`?"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        meta = data["meta"]
        return "window" in data["production"] and all(meta[k] == v for k, v in wanted.items())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _one(simulator: str, a, seed: int, out_dir: Path) -> tuple:
    """Make one reference file. Returns (line to print, True if the file is there)."""
    path = out_dir / file_name(simulator, a.dataset, a.days, a.warmup_days, a.dispatcher, seed,
                               a.logi_cf, a.alg)
    wanted = settings(simulator, a.dataset, a.days, a.warmup_days, a.dispatcher, a.alg, seed,
                      a.logi_cf)
    if _is_reference(path, wanted):
        return f"[reference] {path.name}: there already", True
    try:
        result = run_reference(simulator, a, seed)
    except (RuntimeError, OSError, ValueError, KeyError) as e:
        why = [line for line in str(e).splitlines() if line.strip()] or [type(e).__name__]
        return (f"[reference] {path.name}: FAILED — {why[0].strip()}"
                + (f" ... {why[-1].strip()}" if len(why) > 1 else "")), False
    part = path.with_name(f"{path.name}.{os.getpid()}.partial")
    try:
        with open(part, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)
        os.replace(part, path)
    except OSError as e:
        return f"[reference] {path.name}: FAILED — the file cannot be written: {e}", False
    window = result["production"]["window"]
    wall = result["meta"]["wall_time_s"]
    return (f"[reference] {path.name}: {window['completed']:,} lots completed from day "
            f"{window['start_days']:g} on"
            + (f", {wall:.0f} s" if wall is not None else "")), True


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run PySCFabSim and LogiFabSim for several seeds and write their production "
                    "KPIs in the layout of a U-FAST result.")
    p.add_argument("--out", required=True, metavar="DIR", help="folder of the reference files")
    p.add_argument("--simulators", nargs="+", choices=sorted(SIMULATORS), default=["pysc"],
                   help="pysc = PySCFabSim, logi = LogiFabSim (default: pysc)")
    p.add_argument("--dataset", default="HVLM", help="HVLM, LVHM or LVLM (default HVLM)")
    p.add_argument("--days", type=int, default=30, help="simulated days (default 30)")
    p.add_argument("--warmup-days", type=float, default=0.0, metavar="D",
                   help="start of the measurement window in days (default 0: the whole run)")
    p.add_argument("--seeds", type=int, default=1, metavar="N",
                   help="runs per simulator, seeds 0 .. N-1 (default 1)")
    p.add_argument("--dispatcher", default="fifo", help="production rule (default fifo)")
    p.add_argument("--alg", default="l4m", choices=["l4m", "m4l"],
                   help="greedy variant of the baselines (default l4m)")
    p.add_argument("--logi-cf", default="none", choices=sorted(LOGI_CF),
                   help="transport-time correction of LogiFabSim (default none)")
    p.add_argument("--baseline-python", default=None, metavar="PYTHON",
                   help="interpreter that runs the baselines (default: this one)")
    p.add_argument("--jobs", type=int, default=1, metavar="N",
                   help="runs at the same time (default 1)")
    return p


def main(argv=None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    if a.seeds < 1 or a.jobs < 1:
        parser.error("--seeds and --jobs must be 1 or more")
    if a.days < 1 or not 0 <= a.warmup_days < a.days:
        parser.error("--days must be 1 or more and --warmup-days from 0 to less than --days")
    out_dir = Path(a.out)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        probe = out_dir / f".write_test.{os.getpid()}"       # before hours of runs, not after
        probe.touch()
        probe.unlink()
    except OSError as e:
        print(f"[reference] cannot write to {out_dir}: {e}", file=sys.stderr)
        return 2
    for simulator in dict.fromkeys(a.simulators):
        folder = compare_baselines.PYSC_DIR if simulator == "pysc" else compare_baselines.LOGI_DIR
        if not Path(folder).exists():
            env = "UFAST_PYSC_DIR" if simulator == "pysc" else "UFAST_LOGI_DIR"
            print(f"[reference] {SIMULATORS[simulator]} is not at {folder}: put a checkout "
                  f"there or name it with {env} (see scripts/README.md)", file=sys.stderr)
            return 2
    jobs = [(sim, seed) for sim in dict.fromkeys(a.simulators) for seed in range(a.seeds)]
    failed = 0
    with ThreadPoolExecutor(max_workers=a.jobs) as pool:
        for line, there in pool.map(lambda job: _one(job[0], a, job[1], out_dir), jobs):
            print(line, flush=True)
            failed += not there
    if failed:
        print(f"[reference] {failed} of {len(jobs)} runs failed", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
