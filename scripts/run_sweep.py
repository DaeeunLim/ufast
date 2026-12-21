"""Run a grid of co-simulations (ufast-run), one or more seeds each, in one results folder.

    python scripts/run_sweep.py --out results/fleet --jobs 4 --seeds 3 \\
        --grid oht=5,10,15,20,25,50,100,200,300 \\
        --fixed days=180 static-warmup-days=120 amhs-settling-days=10

Every combination of the --grid values is run with every seed. One run is one command
    ufast-run <dataset> <rail> --<key> <value> ... --idle <mode> --seed <k> --results-dir <out>
The keys of --grid and --fixed are the long options of ufast-run without the leading
dashes (oht, days, dispatcher, load-factor, congestion, ...); `dataset` and `rail` stand
for the two positional arguments (default HVLM and SMAT2022.rail, looked up in dataset/
when they are not paths). An option without a value (strict, event-log) is given as
key=true. The two values of an option that takes two are separated by a blank
(--fixed "load-time=10 25"). --fixed may be given several times, like --grid.

Idle vehicles. The idle mode is always written in the command: `circulate` (idle
vehicles circulate on the outermost rail loop, the default of ufast-run since 1.1.0)
unless `idle` is given in --fixed or --grid (idle=off parks them, as version 1.0.0 did).

Seeds. --seeds N runs the seeds 0 .. N-1; without the option one run per combination
is made (seed 0). With one seed the closing table gives the values; from two seeds on it
gives the mean and the 95% confidence interval, and the values of one option are tested
against each other (paired t-test and Wilcoxon signed-rank test by seed, Holm
correction): of --compare-by, else of the first option that has two or more values in
the folder. The Wilcoxon test cannot reach p < 0.05 with fewer than six seeds, and its
Holm-corrected p-value needs more when three or more values are compared; a closing
note says how many. The others are compared with --baseline, else with the smallest
number or the first value in alphabetical order. A message says so when no test can be
made (the runs must share their other settings; the custom-* options, vehicle-spec,
load-time and unload-time have no test here: compare such runs with ufast-compare).

Written to --out:
    <run_id>/                the result files of a run, as ufast-run writes them
    logs/<name>.log          the command and the console output of a run
    sweep_runs.csv           one row per run: name, seed, status, wall time, result file,
                             settings
    aggregate/aggregate.{csv,json}   every KPI per combination: mean, std, min, max,
                             95% confidence interval (ufast-aggregate)
    compare/stats.csv        the tests (ufast-compare), from two seeds and two combinations on

Runs that are in sweep_runs.csv as done are not run again, so a sweep that was stopped
(Ctrl-C, `kill` or a closed terminal end the runs that are under way and keep the
finished ones; under nohup a closed terminal stops nothing) can be started
again with the same command, and seeds or grid values can be added later (--seeds 6
after --seeds 3 runs the seeds 3, 4 and 5). A run is known by its settings and its seed,
not by its name: one that is in the folder under another name is not run again. A path
that is given relative to the folder the script is started in is kept as an absolute
path (a run name has the file name only). The runs read nothing from the terminal. A folder
holds one experiment: the script refuses a folder whose runs differ from the ones asked
for in a setting that is not in --grid. One sweep at a time writes to a folder (the file
sweep.lock is there while it runs). --dry-run prints the commands and runs nothing.

The script exits with 0 if every run ended well, with 1 if a run failed (its log says
why), with 2 if the arguments cannot be used and with 130 if it was stopped.
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

MANIFEST = "sweep_runs.csv"
COLUMNS = ["name", "seed", "status", "returncode", "wall_s", "result", "settings"]
POSITIONAL = ("dataset", "rail")
DEFAULTS = {"dataset": "HVLM", "rail": "SMAT2022.rail", "idle": "circulate"}
# keys the script sets itself, and what to use instead
RESERVED = {"seed": "the seeds are set with --seeds",
            "results-dir": "the results folder is set with --out",
            "viz": "the viewer cannot be opened from a sweep"}
LOCK = "sweep.lock"
# the name of a setting in the meta block of a result, where it is not the option's name
META_KEY = {"oht": "num_oht", "congestion": "congestion_model", "strategy": "amhs_strategy",
            "idle": "idle_positioning", "routing": "routing_model",
            "deadlock-check-interval": "deadlock_check_interval_s",
            "dataset": "dataset_short", "rail": "rail_short",
            "oht-speed": "vehicle.max_speed_mm_s", "oht-accel": "vehicle.accel_mm_s2",
            "oht-decel": "vehicle.decel_mm_s2", "oht-length": "vehicle.length_mm",
            "oht-headway": "vehicle.headway_mm", "line-speed": "vehicle.line_speed_mm_s",
            "curve-speed": "vehicle.curve_speed_mm_s"}
# options given in m/s or m/s2 whose setting in a result is in mm/s or mm/s2
IN_METRES = ("oht-speed", "oht-accel", "oht-decel", "line-speed", "curve-speed")
# options whose value is not one setting of a result (a file, or two numbers): no test
NO_TEST = ("vehicle-spec", "load-time", "unload-time", "custom-routing", "custom-assignment",
           "custom-idle", "custom-routing-cost", "custom-dispatcher",
           "custom-machine-selection")
NO_TEST_WHY = "its value is not one setting of a result; compare such runs with ufast-compare"
# options whose value can be a path
PATHS = ("dataset", "rail", "vehicle-spec", "custom-routing", "custom-assignment",
         "custom-idle", "custom-routing-cost", "custom-dispatcher",
         "custom-machine-selection")
# settings of the meta block that an option changes besides its own: they do not keep
# the runs of a comparison by that option apart
FOLLOWS = {"static-warmup-days": ["measurement_start_days"],
           "amhs-settling-days": ["measurement_start_days"],
           "oht-length": ["vehicle.footprint_mm"], "oht-headway": ["vehicle.footprint_mm"]}
for _key in ("oht-speed", "oht-accel", "oht-decel", "oht-length", "oht-headway",
             "line-speed", "curve-speed"):
    FOLLOWS.setdefault(_key, []).append("vehicle.source")
# the KPIs of the closing table and of the tests
METRICS = ["production.window.completed",
           "production.window.by_category.Regular.avg_cycle_days",
           "production.window.by_category.Regular.on_time_pct",
           "amhs.avg_delivery_s", "amhs.avg_oht_wait_s", "amhs.avg_utilization",
           "equipment.transport_blocked_starvation_pct", "amhs.deadlock_forced",
           "meta.wall_time_s"]
SAVED_LINE = "[U-FAST] results saved: "
STOPPED = 130                                   # exit code after Ctrl-C

_children = set()                               # the runs under way, as processes
_children_lock = threading.Lock()
_stop = threading.Event()                       # set when the sweep is being stopped


class SweepError(Exception):
    """Arguments that cannot be used."""


def parse_assignments(items, many: bool) -> dict:
    """KEY=V (or KEY=V1,V2,... if many) → {key: value or list of values}, in the order given."""
    out = {}
    for item in items:
        key, sep, text = item.partition("=")
        key = key.strip().lstrip("-")
        if not sep or not key or not text.strip():
            raise SweepError(f"{item!r} is not KEY=VALUE")
        if key in out:
            raise SweepError(f"{key} is given twice")
        if many:
            values = [v.strip() for v in text.split(",")]
            if "" in values or len(set(values)) != len(values):
                raise SweepError(f"{item!r}: the values must be different and not empty")
            out[key] = values
        else:
            out[key] = text.strip()
    return out


def _flags(parser) -> dict:
    """{option name without dashes: number of values it takes} of a runner's parser
    (0: an option without a value; 2: two values, given with a blank between them)."""
    found = {}
    for action in parser._actions:
        for option in action.option_strings:
            if option.startswith("--"):
                found[option[2:]] = (1 if action.nargs is None else
                                     action.nargs if isinstance(action.nargs, int) else 2)
    return found


def _input_path(key: str, value: str) -> str:
    """A dataset or rail name as the path given to ufast-run."""
    if os.path.exists(value):
        return os.path.abspath(value)
    bundled = ROOT / "dataset" / value
    if bundled.exists():
        return str(bundled)
    raise SweepError(f"{key}={value}: no such path, and nothing of that name in {ROOT / 'dataset'}")


def _absolute(key: str, value: str) -> str:
    """A path given relative to the folder the script is started in, as an absolute path:
    sweep_runs.csv then says which input a run used, wherever the script is started
    next. A name that is looked up in dataset/ (HVLM) stays a name."""
    if key not in PATHS or not value or os.path.isabs(value):
        return value
    return os.path.abspath(value) if os.path.exists(value) else value


def run_arguments(settings: dict, seed: int, out_dir: str, flags: dict) -> list:
    """The arguments of ufast-run for one run."""
    args = [_input_path("dataset", settings["dataset"]), _input_path("rail", settings["rail"])]
    for key, value in settings.items():
        if key in POSITIONAL:
            continue
        if flags[key] == 0:
            if value == "true":
                args.append(f"--{key}")
        elif flags[key] == 1:
            args += [f"--{key}", value]
        else:
            args += [f"--{key}", *value.split()]
    return args + ["--seed", str(seed), "--results-dir", out_dir]


def _name_part(key: str, value: str) -> str:
    if key in POSITIONAL:
        value = os.path.splitext(os.path.basename(value.rstrip("/\\")))[0]
    elif key in PATHS:                                   # a file: by its name in the run name
        value = os.path.basename(value)
    return key.replace("-", "") + re.sub(r"[^A-Za-z0-9._+-]+", "-", value.strip())


def plan(grid: dict, fixed: dict, seeds: int, out_dir: str, parser=None) -> list:
    """The runs of a sweep: [{name, seed, settings, args}], settings as {option: value}."""
    if parser is None:
        from ufast.cosim.run import _build_arg_parser
        parser = _build_arg_parser()
    flags = dict(_flags(parser), dataset=1, rail=1)
    both = sorted(set(grid) & set(fixed))
    if both:
        raise SweepError(f"{both[0]} is in --grid and in --fixed")
    for key in list(grid) + list(fixed):
        if key in RESERVED:
            raise SweepError(f"{key} cannot be set here: {RESERVED[key]}")
        if key not in flags:
            raise SweepError(f"ufast-run has no option --{key}")
    for key, values in list(grid.items()) + [(k, [v]) for k, v in fixed.items()]:
        if flags[key] == 0 and set(values) - {"true", "false"}:
            raise SweepError(f"--{key} takes no value: write {key}=true or {key}=false")
    if seeds < 1:
        raise SweepError("--seeds must be 1 or more")
    grid = {key: [_absolute(key, v) for v in values] for key, values in grid.items()}
    fixed = {key: _absolute(key, value) for key, value in fixed.items()}
    base = {**{k: _absolute(k, v) for k, v in DEFAULTS.items() if k not in grid}, **fixed}
    runs, names, same = [], set(), {}
    for combo in itertools.product(*grid.values()):
        point = dict(zip(grid, combo))
        settings = {**base, **point}
        label = "_".join(_name_part(k, v) for k, v in point.items()) or "run"
        for seed in range(seeds):
            name = f"{label}_s{seed}"
            if name in names:
                raise SweepError(f"two combinations of the grid give the run name {name}")
            names.add(name)
            args = run_arguments(settings, seed, out_dir, flags)
            identity = _identity(parser, args, name)
            if identity in same:
                raise SweepError(f"{name} and {same[identity]} are the same run: two values "
                                 f"of the grid mean the same")
            same[identity] = name
            runs.append({"name": name, "seed": seed, "settings": settings, "args": args,
                         "identity": identity})
    return runs


def _identity(parser, args: list, name: str) -> str:
    """What ufast-run reads from the arguments of a run, as text: two runs with the same
    text are the same run, however their values are written (1 and 1.0). Reading the
    arguments here also stops a sweep with a bad value before its first run."""
    try:
        with open(os.devnull, "w") as quiet:
            old = sys.stderr
            sys.stderr = quiet
            try:
                read = vars(parser.parse_args(args))
            finally:
                sys.stderr = old
    except SystemExit:
        usage = shlex.join(["ufast-run", *args])
        raise SweepError(f"ufast-run does not take the arguments of {name}:\n  {usage}\n"
                         f"  (run that command to see what is wrong)") from None
    read.pop("results_dir", None)
    return json.dumps(read, sort_keys=True, default=str)


def known_runs(manifest: dict, out_dir: Path, parser=None) -> dict:
    """{identity: name} of the runs of the folder that are done."""
    if parser is None:
        from ufast.cosim.run import _build_arg_parser
        parser = _build_arg_parser()
    flags = dict(_flags(parser), dataset=1, rail=1)
    known = {}
    for name, row in manifest.items():
        if not result_is_there(out_dir, row):
            continue
        try:
            args = run_arguments(row["settings"], row["seed"], str(out_dir), flags)
            known.setdefault(_identity(parser, args, name), name)
        except (SweepError, KeyError):       # a row whose settings cannot be read any more
            continue
    return known


def read_manifest(out_dir: Path) -> dict:
    """{run name: row} of sweep_runs.csv; settings as a dict."""
    path = out_dir / MANIFEST
    if not path.exists():
        return {}
    rows = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                row["settings"] = json.loads(row["settings"])
                row["seed"] = int(row["seed"])
            except (KeyError, TypeError, ValueError):
                raise SweepError(f"{path} is not a file of this script") from None
            rows[row["name"]] = row
    return rows


def write_manifest(out_dir: Path, rows: dict) -> None:
    path = out_dir / MANIFEST
    part = out_dir / f"{MANIFEST}.{os.getpid()}.partial"
    with open(part, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for name in sorted(rows, key=_name_order):
            row = dict(rows[name])
            row["settings"] = json.dumps(row["settings"], sort_keys=True)
            writer.writerow({k: row.get(k, "") for k in COLUMNS})
    os.replace(part, path)


def _name_order(name: str):
    """Sort run names with their numbers in numeric order (oht5 before oht10)."""
    return [float(t) if i % 2 else t for i, t in enumerate(re.split(r"(\d+(?:\.\d+)?)", name))]


def result_is_there(out_dir: Path, row: dict) -> bool:
    """True if the result file a manifest row names can be read as a result."""
    if row.get("status") != "done" or not row.get("result"):
        return False
    try:
        with open(out_dir / row["result"], encoding="utf-8") as f:
            return isinstance(json.load(f).get("meta"), dict)
    except (OSError, ValueError, AttributeError):
        return False


def check_same_experiment(runs: list, manifest: dict, grid_keys) -> None:
    """Refuse a folder whose runs are not runs of the sweep asked for."""
    if not runs:
        return
    by_name = {run["name"]: run for run in runs}
    for name, row in manifest.items():
        if name in by_name and row["settings"] != by_name[name]["settings"]:
            raise SweepError(_difference(name, row["settings"], by_name[name]["settings"]))
    wanted = {k: v for k, v in runs[0]["settings"].items() if k not in grid_keys}
    for name, row in manifest.items():
        there = {k: v for k, v in row["settings"].items() if k not in grid_keys}
        if there != wanted or set(row["settings"]) != set(runs[0]["settings"]):
            raise SweepError(_difference(name, row["settings"], runs[0]["settings"], grid_keys))


def check_comparison(runs: list, manifest: dict, grid: dict, compare_by, baseline) -> None:
    """Refuse a --compare-by or a --baseline that names nothing in the folder."""
    if compare_by is None and baseline is None:
        return
    rows = dict(manifest, **{run["name"]: run for run in runs})
    varied = varied_options(rows, first=list(grid))
    by = compare_by or (varied[0] if varied else None)
    if by is None or by not in varied:
        raise SweepError(f"--compare-by {by}: the runs do not differ in it" if compare_by else
                         "--baseline: the runs differ in no option, nothing is compared")
    if by in NO_TEST:
        raise SweepError(f"{by} has no test here ({NO_TEST_WHY}): leave out "
                         f"{'--compare-by' if compare_by else '--baseline'}, or name "
                         f"another option with --compare-by")
    if baseline is None:
        return
    # the baseline is named as the values are written in --grid (oht-speed in m/s), or,
    # for a dataset or a rail file, by its name
    values = sorted({row["settings"][by] for row in rows.values() if by in row["settings"]})
    shown = set(values) | ({meta_value(by, v) for v in values} if by in POSITIONAL else set())

    def same(a: str, b: str) -> bool:
        try:
            return float(a) == float(b)
        except ValueError:
            return a == b
    if not any(same(text, v) for v in shown for text in (baseline, _absolute(by, baseline))):
        raise SweepError(f"--baseline {baseline}: not a value of {by} ({', '.join(values)})")


def _difference(name: str, there: dict, wanted: dict, skip=()) -> str:
    keys = [k for k in sorted(set(there) | set(wanted))
            if k not in skip and there.get(k) != wanted.get(k)]
    keys = keys or sorted(set(there) ^ set(wanted))
    what = ", ".join(f"{k}: {there.get(k, 'not set')} there, {wanted.get(k, 'not set')} asked for"
                     for k in keys)
    return (f"the folder holds runs of another experiment (run {name} — {what}); "
            f"use another --out, or the settings the folder was made with")


def take_lock(out_dir: Path) -> Path:
    """Make sweep.lock in the folder, or refuse: one sweep at a time writes to a folder."""
    path = out_dir / LOCK
    mine = f"{os.getpid()} {socket.gethostname()}"
    for _ in range(2):
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(mine + "\n")
            return path
        except FileExistsError:
            try:
                pid, host = path.read_text(encoding="utf-8").split(None, 1)
                pid, host = int(pid), host.strip()
            except (OSError, ValueError):
                pid, host = None, "?"
            if host == socket.gethostname() and pid is not None and not _alive(pid):
                path.unlink(missing_ok=True)     # left behind by a sweep that was killed
                continue
            raise SweepError(f"another sweep is writing to {out_dir} (process {pid} on {host}); "
                             f"if it is not running any more, delete {path}") from None
    raise SweepError(f"cannot take {path}")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def run_one(run: dict, out_dir: Path, python: str) -> dict:
    """Run one co-simulation as a process; returns its manifest row."""
    command = [python, "-m", "ufast.cosim.run", *run["args"]]
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(SRC)] + ([env["PYTHONPATH"]]
                                                      if env.get("PYTHONPATH") else []))
    env.setdefault("PYTHONHASHSEED", "0")
    env["PYTHONIOENCODING"] = "utf-8"            # the log is read as UTF-8 below
    log_path = out_dir / "logs" / f"{run['name']}.log"
    row = {"name": run["name"], "seed": run["seed"], "status": "stopped", "returncode": "",
           "wall_s": 0.0, "result": "", "settings": run["settings"]}
    began = time.time()
    with open(log_path, "w", encoding="utf-8") as log:
        log.write("$ " + shlex.join(command) + "\n\n")
        log.flush()
        with _children_lock:
            if _stop.is_set():
                return row
            # no input: a run must not depend on the terminal the sweep was started in
            # (under nohup it is gone when the terminal is closed)
            process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL)
            _children.add(process)
        try:
            code = process.wait()
        finally:
            with _children_lock:
                _children.discard(process)
    result = ""
    if code == 0:
        with open(log_path, encoding="utf-8", errors="replace") as log:
            for line in log:
                if line.startswith(SAVED_LINE):
                    result = os.path.relpath(line[len(SAVED_LINE):].strip(), out_dir)
    row.update(returncode=code, wall_s=round(time.time() - began, 1), result=result)
    row["status"] = ("done" if code == 0 and result and result_is_there(out_dir, dict(
        row, status="done")) else "stopped" if _stop.is_set() else "failed")
    return row


def execute(todo: list, out_dir: Path, manifest: dict, jobs: int, python: str,
            runner=None) -> int:
    """Run the runs `jobs` at a time and keep sweep_runs.csv up to date. Returns the
    failures. On Ctrl-C, and on an error of the loop itself, the runs under way are ended,
    the runs that were finished are kept in sweep_runs.csv, and the exception goes on to
    the caller."""
    runner = runner or run_one
    failed = count = 0
    _stop.clear()
    pool = ThreadPoolExecutor(max_workers=max(1, jobs))
    futures = [pool.submit(runner, run, out_dir, python) for run in todo]

    def record(row) -> None:
        nonlocal failed, count
        if row["status"] == "stopped":           # ended by Ctrl-C: run again next time
            return
        count += 1
        manifest[row["name"]] = row
        failed += row["status"] != "done"
        note = "" if row["status"] == "done" else f"  FAILED (see logs/{row['name']}.log)"
        print(f"[sweep] {count}/{len(todo)} {row['name']}  {row['wall_s']:.0f} s{note}",
              flush=True)

    seen = set()
    try:
        for future in as_completed(futures):
            seen.add(future)
            record(future.result())
            write_manifest(out_dir, manifest)
    except BaseException as stopped_by:
        # Ctrl-C, or an error of this loop (sweep_runs.csv or the console cannot be
        # written): the runs that wait are not started and those under way are ended,
        # so that no run is made that sweep_runs.csv does not know of
        _stop.set()
        for future in futures:
            future.cancel()
        with _children_lock:
            for process in list(_children):
                process.terminate()
        pool.shutdown(wait=True)
        try:
            for future in futures:               # finished while the loop was being left
                if future not in seen and future.done() and not future.cancelled() \
                        and future.exception() is None:
                    row = future.result()
                    if row["status"] != "stopped":
                        manifest[row["name"]] = row
            write_manifest(out_dir, manifest)
        except OSError:
            if isinstance(stopped_by, KeyboardInterrupt):
                raise
        raise
    finally:
        pool.shutdown(wait=True)
    return failed


def varied_options(manifest: dict, first=()) -> list:
    """The options that have two or more values among the runs of the folder: those of
    `first` (the grid of this call) in their order, then the others by name."""
    values = {}
    for row in manifest.values():
        for key, value in row["settings"].items():
            values.setdefault(key, set()).add(value)
    varied = [key for key, found in values.items() if len(found) > 1]
    return [k for k in first if k in varied] + sorted(k for k in varied if k not in first)


def meta_value(key: str, value: str) -> str:
    """A value of an option as the meta block of a result has it."""
    if key in POSITIONAL:
        return os.path.basename(value.rstrip("/\\"))
    if key in IN_METRES:
        try:
            return repr(float(value) * 1000.0)
        except ValueError:
            return value
    return value


def rank_test_floor(seeds: int, comparisons: int) -> float:
    """The smallest Holm-corrected p-value the Wilcoxon signed-rank test can give."""
    return min(1.0, max(1, comparisons) * 2.0 / 2 ** seeds)


def summarise(out_dir: Path, manifest: dict, grid: dict, metrics, compare_by=None,
              baseline=None) -> None:
    """Write aggregate/ and compare/ for the runs of the folder and print the closing table."""
    from ufast.cosim import aggregate, compare
    runs = []
    for row in manifest.values():
        if not result_is_there(out_dir, row):
            continue
        path = out_dir / row["result"]
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data["_path"] = str(path)
        runs.append(data)
    if not runs:
        return
    groups = aggregate.aggregate_runs(runs)
    saved = aggregate.save_aggregates(groups, str(out_dir / "aggregate"))
    aggregate.print_summary(groups, list(metrics))
    print(f"\n[sweep] aggregate: {', '.join(os.path.relpath(p, out_dir) for p in saved)}")

    most = max(g["n_runs"] for g in groups)
    varied = varied_options(manifest, first=list(grid))
    by = compare_by or (varied[0] if varied else None)
    if by is None or len(groups) < 2:
        return
    if most < 2:
        print("[sweep] one seed per combination: no confidence interval and no test "
              "(run more seeds with --seeds N)")
        return
    if by in NO_TEST:
        print(f"[sweep] no tests of {by}: {NO_TEST_WHY}")
        return
    present = {name for run in runs for name in aggregate.flat_settings([run["meta"]])[0]}
    try:
        rows = compare.compare(runs, META_KEY.get(by, by.replace("-", "_")), list(metrics),
                               baseline=None if baseline is None else meta_value(by, baseline),
                               ignore=[k for k in FOLLOWS.get(by, []) if k in present])
    except ValueError as e:
        print(f"[sweep] no tests of {by}: {e}")
        return
    if not rows:
        print(f"[sweep] no tests of {by}: it takes two or more of its values whose runs share "
              f"their other settings and have the KPIs")
        return
    compare.print_rows(rows)
    path = compare.save_stats(rows, str(out_dir / "compare" / "stats.csv"))
    print(f"\n[sweep] tests of {by}: {os.path.relpath(path, out_dir)}")
    # the Wilcoxon test of a comparison with n pairs of seeds has no p-value below 2 / 2^n
    pairs = [min(row["n_group"], row["n_baseline"]) for row in rows if row["paired"]]
    if not pairs:
        return
    per_family = {}
    for row in rows:
        family = (row["metric"], row["config"])
        per_family[family] = per_family.get(family, 0) + 1
    comparisons, fewest = max(per_family.values()), min(pairs)
    if rank_test_floor(fewest, comparisons) >= 0.05:
        needed = next(n for n in range(fewest + 1, 64) if rank_test_floor(n, comparisons) < 0.05)
        print(f"[sweep] note: with {fewest} seeds"
              + (" (the fewest of a comparison)" if len(set(pairs)) > 1 else "")
              + " the Wilcoxon signed-rank test cannot give p < 0.05: its smallest p-value is "
              + f"{rank_test_floor(fewest, 1):.3g}"
              + (f", {rank_test_floor(fewest, comparisons):.3g} after the Holm correction for "
                 f"{comparisons} comparisons" if comparisons > 1 else "")
              + f"; it takes {needed} seeds or more")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Run a grid of co-simulations (ufast-run), one or more seeds each, in one "
                    "results folder, and aggregate them.",
        epilog="See the head of scripts/run_sweep.py for the files written and the rules.")
    p.add_argument("--out", required=True, metavar="DIR",
                   help="results folder of the experiment (one folder per experiment)")
    p.add_argument("--grid", action="append", default=[], metavar="KEY=V1,V2,...",
                   help="an option of ufast-run and the values to run; may be given several "
                        "times (every combination is run)")
    p.add_argument("--fixed", nargs="*", action="extend", default=[], metavar="KEY=V",
                   help="options of ufast-run that are the same in every run; may be given "
                        "several times; idle=circulate is added if idle is not set")
    p.add_argument("--seeds", type=int, default=1, metavar="N",
                   help="runs per combination, seeds 0 .. N-1 (default 1: values only; from 2 "
                        "on confidence intervals and tests, 6 or more for the Wilcoxon test, "
                        "more when three or more values are compared)")
    p.add_argument("--jobs", type=int, default=1, metavar="N",
                   help="runs at the same time (default 1; one run uses one core)")
    p.add_argument("--metrics", nargs="+", default=METRICS, metavar="KPI",
                   help="KPIs of the closing table and of the tests, as dotted paths into the "
                        "result JSON (the tables in aggregate/ hold every KPI)")
    p.add_argument("--compare-by", default=None, metavar="KEY",
                   help="the option whose values are tested against each other (default: the "
                        "first one of --grid that has two or more values in the folder)")
    p.add_argument("--baseline", default=None, metavar="VALUE",
                   help="the value the others are tested against (default: the smallest number, "
                        "or the first value in alphabetical order)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the commands of the runs still to do and run nothing")
    return p


def _stop_like_ctrl_c(signum, frame):
    raise KeyboardInterrupt


def main(argv=None) -> int:
    # `kill` and a closed terminal stop the sweep as Ctrl-C does: the runs under way are
    # ended with it and do not go on by themselves
    old = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            # a signal that is ignored stays ignored: under nohup a closed terminal
            # does not stop the sweep
            if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                old[number] = signal.signal(number, _stop_like_ctrl_c)
    try:
        return _main(argv)
    except KeyboardInterrupt:                    # before a run was started
        print("\n[sweep] stopped", file=sys.stderr)
        return STOPPED
    finally:
        for number, handler in old.items():
            signal.signal(number, handler)


def _main(argv=None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    out_dir = Path(a.out).resolve()
    compare_by = a.compare_by.lstrip("-") if a.compare_by else None
    try:
        if a.jobs < 1:
            raise SweepError("--jobs must be 1 or more")
        grid = parse_assignments(a.grid, many=True)
        fixed = parse_assignments(a.fixed, many=False)
        if out_dir.exists() and not out_dir.is_dir():
            raise SweepError(f"{out_dir} is not a folder")
        runs = plan(grid, fixed, a.seeds, str(out_dir))
        manifest = read_manifest(out_dir)
        check_same_experiment(runs, manifest, set(grid))
        check_comparison(runs, manifest, grid, compare_by, a.baseline)
        known = known_runs(manifest, out_dir)
    except SweepError as e:
        print(f"[sweep] {e}", file=sys.stderr)
        return 2
    todo = [run for run in runs if run["identity"] not in known]
    other_name = sum(run["identity"] in known and known[run["identity"]] != run["name"]
                     for run in runs)
    print(f"[sweep] {len(runs)} runs in {out_dir}: {len(runs) - len(todo)} done before"
          + (f" ({other_name} of them under another name)" if other_name else "")
          + f", {len(todo)} to do ({a.jobs} at a time)")
    if a.dry_run:
        for run in todo:
            print(shlex.join(["ufast-run", *run["args"]]))
        return 0
    lock = None
    try:
        (out_dir / "logs").mkdir(parents=True, exist_ok=True)
        lock = take_lock(out_dir)
        manifest = read_manifest(out_dir)        # as it is now that the folder is ours
        write_manifest(out_dir, manifest)
        began = time.time()
        failed = execute(todo, out_dir, manifest, a.jobs, sys.executable)
        if todo:
            print(f"[sweep] {len(todo) - failed} of {len(todo)} runs ended well, {failed} "
                  f"failed, {time.time() - began:.0f} s wall time")
        summarise(out_dir, manifest, grid, a.metrics, compare_by, a.baseline)
    except SweepError as e:
        print(f"[sweep] {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"[sweep] cannot write to {out_dir}: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n[sweep] stopped: the runs under way were ended, the finished ones are in "
              f"{MANIFEST}; the same command goes on with the rest", file=sys.stderr)
        return STOPPED
    finally:
        if lock is not None:
            lock.unlink(missing_ok=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
