# scripts — benchmark and experiment scripts

## Role

Automation scripts around the runners: the 3-way simulator comparison and OHT fleet sweep
benchmark, a regression check of the C-accelerated path-search engine, heatmap figures of the queue
(blocking) model, a scenario that makes deadlocks occur and checks how they are handled, and an
example batch script for multi-seed experiments. None of them is needed to run U-FAST itself.

## Files

| File | Role |
|---|---|
| `compare_baselines.py` | **Benchmark runner.** Runs PySCFabSim, LogiFabSim and U-FAST as subprocesses under identical conditions and normalises, summarises and plots the results as common KPIs. `--mode compare` (3-way KPI comparison) / `--mode sweep` (OHT fleet-size sweep with LogiFabSim congestion-factor overlay). Warm-up exclusion is based on the lot completion time (`done_at`). `--baseline-python` selects a separate interpreter (e.g. PyPy) for the baselines; `--ufast-congestion` picks the U-FAST congestion model (default `queue`). Baseline results are cached in `results/baseline/`, figures go to `results/baseline_compare/`. Options are listed in [docs/cli_guide.md](../docs/cli_guide.md) §3 |
| `verify_fast_route.py` | Equivalence check between the scipy C Dijkstra (`route/fast_pathfinder`) and the pure-Python `cost_search` — confirms that the costs of random congestion-state queries agree to a relative error of 1e-9 (tied routes may differ, so costs are compared). Exits with 1 on mismatch |
| `deadlock_stress.py` | **Deadlock scenario.** Logistics-only runs on the bundled `case1` layout with the bundled From-To demand multiplied (`--scales`, default 1 and 2), for every fleet size (`--oht`, default 160), deadlock check interval (`--intervals`, default 0 = no check, 10, 60, 300 s) and seed (`--seeds`, default 0 1 2), with the event log on; 24 runs, about a minute. Writes the multiplied demand files (about 26 MB each) and `deadlock_stress.csv` (emptied at the start) to `--out` (default `results/deadlock_stress/`): one row per run with the transports requested and completed, the forced entries, the waits of transports at full sections and, read from the event log, the vehicles waiting at the end, the longest wait still open, the longest wait that ended, the times of the last delivery, the last movement and the first forced entry, and whether that entry was needed. The result files and event logs of the runs go to `results/<run_id>/` as with `ufast-fromto` (about 85 MB for the default runs); the `result` column names them, relative to the repository. Seven checks, exit code 1 if one fails: a run without a check forces no entry; the runs give the same numbers for every interval where no entry was forced; no wait in an event log is opened twice or ended without having been opened; a run with a check is the run without one, row for row, up to its first forced entry; where the run without a check comes to a standstill, the first entry is forced within one interval; every forced entry has a waiting vehicle ahead of it and one behind it; forced entries are at least one interval apart. The closing lines say how many runs each check covered, and name the runs that delivered less with a check than without. Scenarios that run at the same time need an `--out` of their own |
| `make_queue_blocking_heatmap.py` | Draws `amhs.blocked_time_by_section` from a result JSON on top of the rail layout (`python scripts/make_queue_blocking_heatmap.py <result.json> [rail_file] [out.png]`) |
| `make_queue_occupancy_heatmap.py` | Runs an instrumented short co-simulation with the queue model and draws the time-averaged per-section occupancy on the rail layout (PNG + PDF). Controlled by the `UFAST_HEATMAP_DAYS` / `UFAST_HEATMAP_OHT` / `UFAST_HEATMAP_CONGESTION` environment variables |
| `exp5_queue_fleet_sweep.sh` | Example experiment batch: HVLM fleet sweep (5–300 OHTs) × 3 seeds with the queue model. Writes one command per run to `logs/exp5_queue/commands.txt` and executes them in parallel |

The heatmap scripts need matplotlib (`pip install -e ".[viz]"`).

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

`compare_baselines.py` expects the baseline simulators as separate checkouts:

- **PySCFabSim** — `git clone https://github.com/prosysscience/PySCFabSim-release external/PySCFabSim-release`
  (or set `UFAST_PYSC_DIR`).
- **LogiFabSim** — obtain from the authors (Rank & Betker, 2025) and place it at `external/j3c-fork`
  (or set `UFAST_LOGI_DIR`).

The `external/` folder is git-ignored.

## Usage examples

```bash
# Build a 365-day baseline cache (PySCFabSim + LogiFabSim only)
python scripts/compare_baselines.py --days 365 --simulators pysc logi --datasets HVLM LVHM LVLM

# 3-way comparison against the cache, U-FAST run for 60 days with a 50-day warm-up
python scripts/compare_baselines.py --days 60 --static-warmup-days 50 --warmup-days 50 --simulators pysc logi fills

# C engine regression check
python scripts/verify_fast_route.py

# Deadlock scenario: with the bundled demand (no deadlock) and twice the demand (deadlocks)
python scripts/deadlock_stress.py
python scripts/deadlock_stress.py --scales 2 5 --oht 140 160 --intervals 0 10 60 --seeds 0 1 2 3 4

# Blocking heatmap of an existing run
python scripts/make_queue_blocking_heatmap.py results/<run_id>/<name>.json
```
