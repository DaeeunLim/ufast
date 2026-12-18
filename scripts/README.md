# scripts — benchmark and experiment scripts

## Role

Automation scripts around the runners: the experiments of the paper (a grid of co-simulations
with seeds, the baseline simulators as references, the figures), the 3-way simulator comparison, a
regression check of the C-accelerated path-search engine, heatmap figures of the queue (blocking)
model, and a scenario that makes deadlocks occur and checks how they are handled. None of them is
needed to run U-FAST itself.

## Files

| File | Role |
|---|---|
| `run_sweep.py` | **Experiment runner.** Runs every combination of `--grid KEY=V1,V2,...` (options of `ufast-run`, e.g. `oht`, `dispatcher`, `load-factor`) with the options of `--fixed KEY=V ...` and every seed (`--seeds N` = seeds 0 .. N-1; default 1), `--jobs` runs at a time, all into one results folder (`--out`, passed to `ufast-run` as `--results-dir`). The idle mode is always written in the command: `circulate` unless `idle` is set. Writes `sweep_runs.csv` (one row per run), `logs/<name>.log`, `aggregate/` (as `ufast-aggregate`) and, from two seeds and two grid values on, `compare/stats.csv` (as `ufast-compare`). The values of one option are tested against each other: of `--compare-by`, else of the first `--grid` option that has two or more values in the folder (`--baseline` names the value the others are compared with, written as in `--grid`; without it, the smallest number or the first value in alphabetical order). Options whose value is not one setting of a result (`load-time`, `unload-time`, `vehicle-spec`, the `custom-*` options) have no test here: compare such runs with `ufast-compare`. Runs that are done are not run again, so a stopped sweep (Ctrl-C, `kill` or a closed terminal end the runs under way and keep the finished ones; under `nohup` a closed terminal stops nothing) is continued by the same command and seeds or grid values can be added; a run is known by its settings and seed, not by its name, and a path given relative to the folder the script is started in is kept as an absolute path (in the name of a run a file is given by its file name). The runs get no input from the terminal. A folder holds one experiment, and one sweep at a time writes to it (`sweep.lock`). `--dry-run` prints the commands |
| `baseline_reference.py` | **Reference runs of the baseline simulators.** Runs PySCFabSim and/or LogiFabSim (`--simulators pysc logi`) for `--seeds N` seeds on a dataset, production rule and length, and writes one file per run in the layout of a U-FAST result (`meta` with `mode: baseline`, `production` with the measurement window from `--warmup-days` to the end of the run), readable by `ufast-aggregate` and `make_paper_figures.py`. A file that is there and was made with the settings asked for is not made again. A reference that does not come from U-FAST: these simulators have no vehicles |
| `make_paper_figures.py` | **Figures of the paper.** `--validation PATH ...` draws `validation.{pdf,png}` (lots completed, cycle time and on-time rate by lot class for PySCFabSim, LogiFabSim and U-FAST, whichever have results); `--fleet PATH ...` draws `fleet_sweep.{pdf,png}` (lots completed in the measurement window, transport-blocked share of equipment starvation and fleet utilization against the fleet size, with the PySCFabSim runs as the reference line; the difference of the smallest fleet from it is written beside its point where no curve or line passes, with a thin line to the point when it is moved away from it; when there is no such place the command prints it instead). One run per setting gives the values; from two on, means with 95% confidence intervals, and Welch t-tests against the baselines in `figures_summary.json`. Refuses runs whose dataset, rule, length or measurement window differ |
| `compare_baselines.py` | **Benchmark runner.** Runs PySCFabSim, LogiFabSim and U-FAST (one seed) as subprocesses under identical conditions and normalises, summarises and plots the results as common KPIs (`summary_by_category.csv`, one bar figure per dataset in `<out-dir>/graphs/`, with wall times; when two results of one simulator are drawn, the legend names their settings and stands below the panels). Warm-up exclusion is based on the lot completion time (`done_at`). `--baseline-python` selects a separate interpreter (e.g. PyPy) for the baselines; `--ufast-congestion` picks the U-FAST congestion model (default `queue`) and `--ufast-idle` the idle mode (default `circulate`), which is always written in the U-FAST command. Baseline results are cached in `results/baseline/`; the U-FAST runs go to `<out-dir>/ufast/`, the result files and the table to `--out-dir` (default `results/baseline_compare/`) and the figures to its `graphs/` folder. Options are listed in [docs/cli_guide.md](../docs/cli_guide.md) §3 |
| `verify_fast_route.py` | Equivalence check between the scipy C Dijkstra (`route/fast_pathfinder`) and the pure-Python `cost_search` — confirms that the costs of random congestion-state queries agree to a relative error of 1e-9 (tied routes may differ, so costs are compared). Exits with 1 on mismatch |
| `deadlock_stress.py` | **Deadlock scenario.** Logistics-only runs on the bundled `case1` layout with the bundled From-To demand multiplied (`--scales`, default 1 and 2), for every fleet size (`--oht`, default 160), deadlock check interval (`--intervals`, default 0 = no check, 10, 60, 300 s) and seed (`--seeds`, default 0 1 2), with the event log on; 24 runs, about a minute. Writes the multiplied demand files (about 26 MB each) and `deadlock_stress.csv` (emptied at the start) to `--out` (default `results/deadlock_stress/`): one row per run with the transports requested and completed, the forced entries, the waits of transports at full sections and, read from the event log, the vehicles waiting at the end, the longest wait still open, the longest wait that ended, the times of the last delivery, the last movement and the first forced entry, and whether that entry was needed. The result files and event logs of the runs go to `results/<run_id>/` as with `ufast-fromto` (about 85 MB for the default runs); the `result` column names them, relative to the repository. Seven checks, exit code 1 if one fails: a run without a check forces no entry; the runs give the same numbers for every interval where no entry was forced; no wait in an event log is opened twice or ended without having been opened; a run with a check is the run without one, row for row, up to its first forced entry; where the run without a check comes to a standstill, the first entry is forced within one interval; every forced entry has a waiting vehicle ahead of it and one behind it; forced entries are at least one interval apart. The closing lines say how many runs each check covered, and name the runs that delivered less with a check than without. Scenarios that run at the same time need an `--out` of their own |
| `make_queue_blocking_heatmap.py` | Draws `amhs.blocked_time_by_section` from a result JSON on top of the rail layout (`python scripts/make_queue_blocking_heatmap.py <result.json> [rail_file] [out.png]`) |
| `make_queue_occupancy_heatmap.py` | Runs an instrumented short co-simulation with the queue model and draws the time-averaged per-section occupancy on the rail layout (PNG + PDF). Controlled by the `UFAST_HEATMAP_DAYS` / `UFAST_HEATMAP_OHT` / `UFAST_HEATMAP_CONGESTION` environment variables |

The figure and heatmap scripts need matplotlib (`pip install -e ".[viz]"`). The head of each
script says what it writes and checks.

### The experiments of the paper

Three steps: the U-FAST runs, the baseline runs, the figures. `--seeds N` sets the number of
replications (seeds 0 .. N-1) in the first two; with the option left out one run is made, and the
figures then show values without confidence intervals.

```bash
# Validation against the production simulators: HVLM, 60 days, lots completed from day 14 on,
# 200 OHTs
python scripts/run_sweep.py --out results/validation --seeds 3 --jobs 3 \
    --fixed days=60 amhs-settling-days=14 oht=200
python scripts/baseline_reference.py --out results/validation_ref --simulators pysc logi \
    --days 60 --warmup-days 14 --seeds 3

# Fleet sweep: HVLM, 180 days = 120 static warm-up + 10 AMHS settling + 50 measured
python scripts/run_sweep.py --out results/fleet --seeds 3 --jobs 4 \
    --grid oht=5,10,15,20,25,50,100,200,300 \
    --fixed days=180 static-warmup-days=120 amhs-settling-days=10
python scripts/baseline_reference.py --out results/fleet_ref --days 180 --warmup-days 130 --seeds 3

# The figures and the numbers quoted with them
python scripts/make_paper_figures.py --out figs \
    --validation results/validation results/validation_ref \
    --fleet results/fleet results/fleet_ref
```

- **Idle vehicles.** `run_sweep.py` writes the idle mode in every command it runs. The runs above
  use `--idle circulate` (idle vehicles circulate on the outermost rail loop), the default since
  1.1.0; `--fixed ... idle=off` parks them where they become idle, as version 1.0.0 did.
- **The measurement window.** The figures count the lots completed in the measurement window
  (`production.window` of a result): from the end of the static warm-up and the AMHS settling in
  the U-FAST runs, from `--warmup-days` in the baseline runs. The two must be the same day, and
  the runs the same length; `make_paper_figures.py` checks it.
- **Seeds and tests.** From two seeds on, the scripts give 95% confidence intervals of the mean
  (t distribution) and tests: paired t-test and Wilcoxon signed-rank test between the settings of a
  sweep (Holm-corrected), Welch t-test between U-FAST and a baseline simulator (their random streams
  are not the same, so the runs are not paired). The Wilcoxon test needs six or more seeds to reach
  p < 0.05, and more when several settings are compared with the baseline: its smallest
  Holm-corrected p-value is (number of comparisons) x 2 / 2^seeds, so the eight comparisons of
  the fleet sweep above take nine seeds. `run_sweep.py` says so at the end of a sweep.
- **The reference line of the fleet sweep** is the mean of the PySCFabSim runs: production with the
  transport times of the dataset and no vehicles. The second, dotted line is the mean of all U-FAST
  runs with 50 vehicles or more (`--plateau-from`) and is labelled as such.

### What the deadlock scenario shows

The numbers are those of the default run (160 vehicles, seeds 0 1 2, 3,600 s, 1,423 transports
asked for with the bundled demand and 2,841 with twice the demand). What other runs change is said
at the end.

- **Bundled demand.** Vehicles often wait at full sections (about 4,900 waits of transports in the
  hour) but never in a circle. No entry is forced, and the runs give the same numbers for every
  check interval.
- **Twice the demand, no check** (`--deadlock-check-interval 0`). A deadlock forms; its vehicles
  wait for good and the others queue up behind them until all 160 stand waiting. Nothing moves
  after 677 to 1,624 s, and 163 to 814 transports are delivered.
- **Twice the demand, with a check.** From the first check after a circle has formed, entries are
  forced. Each check that finds a circle lets one vehicle on, and usually a few others follow
  (dozens after some checks); between checks most of the fleet stands, and with 60 s or 300 s
  nearly every later check finds a circle again. 715 to 1,225 transports are delivered with an
  interval of 10 s, 256 to 891 with 60 s and 232 to 853 with 300 s: in each of these runs more than
  without a check, and more with the shorter interval. 158 to 160 vehicles still wait at the end.
- **The lost flow is not what the rail can carry.** Where 120 vehicles do not deadlock (seeds 0,
  1, 3 and 4), the same rail delivers 2,258 to 2,357 of the 2,841 transports. In the default runs
  the check does not bring that flow back; vehicles move again where the run without a check
  stands still.

What does not carry over to other runs:

- When the first deadlock forms depends on the seed (seed 5: after about 52 minutes, with 1,961
  transports delivered; without a check that run stands still after 56 minutes, with 2,004).
- A shorter interval does not always deliver more (seed 1: 813 with 5 s against 1,096 with 10 s;
  five times the demand, seed 2: 770 with 10 s against 895 with 60 s).
- In some runs the flow does come back after the last forced entry (seed 8 with 60 s: 1,369
  delivered, 112 vehicles waiting at the end; 120 vehicles, seed 2, which deadlocks too: 715
  delivered without a check, 1,753 with 10 s and 1,747 with 60 s).
- In the default runs every first forced entry ended a wait that never ends without a check
  (`first_forced_needed` is yes in 9 of 9 runs). In a section that holds several vehicles a circle
  can open by itself, and a check that comes just before forces an entry that was not needed (seed
  9 with an interval of 1 s; 200 vehicles, seed 1, with 10 s).
- Such an entry can start a jam that the run without a check does not have. With 1.5 times the
  demand, 180 vehicles and seed 14, no entry is forced with 60 or 300 s and 2,062 of 2,105
  transports are delivered, as without a check; with 10 s one entry that was not needed is
  followed by 140 more, 969 are delivered and 179 vehicles wait at the end. The script prints a
  note for every run that delivered less with a check than without.

### Baseline simulators (not bundled)

`compare_baselines.py` and `baseline_reference.py` expect the baseline simulators as separate
checkouts, with the packages they need installed for the interpreter that runs them (this one, or
`--baseline-python`):

- **PySCFabSim** — `git clone https://github.com/prosysscience/PySCFabSim-release external/PySCFabSim-release`
  (or set `UFAST_PYSC_DIR`).
- **LogiFabSim** — take it from the repository named in its paper (Rank & Betker, 2025),
  <https://tlscm.mw.tu-dresden.de/scm/repo/git/LogiFabSim/code/sources/j3c>,
  and place it at `external/j3c-fork`
  (or set `UFAST_LOGI_DIR`).

The `external/` folder is git-ignored.

## Usage examples

```bash
# What a sweep would run, without running it
python scripts/run_sweep.py --out results/dispatch --grid dispatcher=fifo,edd,cr --fixed oht=25 --dry-run

# One-year runs of the baselines only (PySCFabSim + LogiFabSim), kept in the cache results/baseline/
python scripts/compare_baselines.py --days 365 --simulators pysc logi --datasets HVLM LVHM LVLM

# 3-way comparison over 60 days, with lots completed in the first 50 days left out
python scripts/compare_baselines.py --days 60 --static-warmup-days 50 --warmup-days 50 --simulators pysc logi fills

# C engine regression check
python scripts/verify_fast_route.py

# Deadlock scenario: with the bundled demand (no deadlock) and twice the demand (deadlocks)
python scripts/deadlock_stress.py
python scripts/deadlock_stress.py --scales 2 5 --oht 140 160 --intervals 0 10 60 --seeds 0 1 2 3 4

# Blocking heatmap of an existing run
python scripts/make_queue_blocking_heatmap.py results/<run_id>/<name>.json
```
