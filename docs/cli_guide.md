# U-FAST (Unified Fab-AMHS Simulation Toolkit) CLI Execution Guide

This document is a detailed guide to running the U-FAST semiconductor co-simulation simulator in
CLI (Command Line Interface) mode and to its main options.

U-FAST is a co-simulation engine that couples a production simulator (PySCFabSim) with a physical
logistics simulator (AMHS). It provides the following three main CLI scripts, plus the three
post-processing commands `ufast-analyze`, `ufast-aggregate` and `ufast-compare` (see [output_files.md](output_files.md)).
How to use them to check a newly configured model step by step is in [verification_guide.md](verification_guide.md).

1. **Integrated co-simulation runner (`python -m ufast.cosim.run` / `ufast-run`):** runs a coupled
   production + logistics (AMHS) simulation on a single production dataset and rail layout and
   writes the analysis output.
2. **Fromto (logistics-only) runner (`python -m ufast.cosim.run_fromto` / `ufast-fromto`):** runs
   the **same AMHS layer** as the co-simulation (blocking model, kinematics, strategies, KPIs) from a
   rail layout + fromto.dat (transport demand table) only, without production data.
3. **Baseline comparison and caching script (`scripts/compare_baselines.py`):** compares the
   production KPIs (cycle time, throughput, on-time delivery rate, etc.) of the three simulators
   PySCFabSim, LogiFabSim and U-FAST, and caches results automatically to make large-scale
   simulation campaigns efficient.

---

## 1. Co-simulation runner (`python -m ufast.cosim.run`)

The main script: it integrates the production process with physical AMHS logistics and simulates
the actual vehicle trajectories and control strategies.

### Command structure
```bash
PYTHONPATH=src python -m ufast.cosim.run [dataset_dir] [rail_file] [options]
```

### Positional Arguments
* **`dataset_dir`**: path to the production dataset folder (default: `dataset/HVLM`)
  * Examples: `dataset/HVLM`, `dataset/LVHM`, `dataset/LVLM`
* **`rail_file`**: path to the logistics rail layout file (default: `dataset/SMAT2022.rail`)
  * Examples: `dataset/SMAT2022.rail`, `case1_SMT2020_106_nospur.rail`

### Detailed CLI Options

| Option | Type | Choices / format | Default | Description and effect |
| :--- | :--- | :--- | :--- | :--- |
| `--days` | `int` | positive integer | `1` | **Simulation horizon** (days). Longer horizons let the WIP state settle but increase computation time. |
| `--oht` | `int` | positive integer | `200` | **Number of OHT vehicles in the AMHS** (fleet size). Too few vehicles create a logistics bottleneck; too many sharply increase rail congestion. |
| `--seed` | `int` | integer | `0` | **Random seed**. Ensures reproducibility so that the same conditions always produce the same simulation result. |
| `--alpha` | `float` | `0.0` ~ `1.0` | `0.05` | **Congestion weight ($\alpha$)**. Penalty coefficient added to the edge weight per vehicle ahead during congestion-aware shortest-path search. |
| `--dispatcher` | `str` | `fifo`<br>`cr`<br>`random`<br>`edd`<br>`spt`<br>`lpt` | `fifo` | **Production dispatching rule**. Decision rule that picks the next lot to process from a tool queue.<br>• `fifo`: first-in first-out<br>• `cr`: Critical Ratio (urgency first)<br>• `random`: random order (baseline)<br>• `edd`: earliest due date of the lot<br>• `spt` / `lpt`: shortest / longest expected processing time of the step the lot is waiting for<br>All rules except `random` decide only among lots that are equal in the following, in this order: keeping a running minimum-run setup, the queue-time flag, setup time, priority class. The queue-time flag is the one of the PySCFabSim core (`cqt_waiting`): with the bundled datasets a lot's first dispatch in a run sets it and it stays set, so it puts lots that have already been processed once before lots still waiting for their first step. Lots that are equal under `edd`, `spt` or `lpt` go in the order they started to wait. |
| `--custom-dispatcher` | `path` | `.py` / `.pkl` | none | **Custom production dispatching rule**, used instead of `--dispatcher`. The file defines `priority_key(lot, time)`, which returns a number or a tuple; the waiting lot with the smallest key goes first, behind the same leading criteria as the built-in rules. A file that cannot be loaded, or a rule that returns `None`, stops the run: there is no fall-back to a built-in rule. The result records `meta.dispatcher = "custom-<file name>"` (also in the result name) and the file name in `meta.custom_strategies.dispatching`. A bare file name is also looked up in the `strategies/` folder. Example: `examples/custom_dispatching_example.py` (minimum slack) |
| `--load-factor` | `float` | > 0 | `1.0` | **Production load**: release rate of new lots relative to the dataset. The interval between releases of every order is divided by this value (`1.2` = 20% more lots per day, `0.8` = 20% fewer). Lots already in the fab at the start (WIP) are not changed, so a new load takes effect gradually; each lot keeps the time the dataset gives it from release to due date. Recorded as `meta.load_factor`; a value other than 1 adds `_lf<value>` to the result name (six significant digits; `meta.load_factor` holds the exact value). An order stops after the number of releases given in the dataset (`RPT#`, 200,000 for the regular products of HVLM), which only very large factors reach. |
| `--strategy` | `str` | `fifo`<br>`nearest`<br>`same_section`<br>`congestion` | `fifo` | **AMHS OHT assignment strategy**. Decides how idle OHTs are matched to lots that issued a loading request.<br>• `fifo`: match in request order<br>• `nearest`: idle vehicle in the pickup section first, otherwise the lowest route cost<br>• `same_section`: idle vehicle in the pickup section first, otherwise any idle vehicle<br>• `congestion`: route cost plus a weighted congestion score of the sections along the route |
| `--congestion` | `str` | `queue`<br>`section_local`<br>`global_tip`<br>`off` | `queue` | **Logistics congestion model**.<br>• `queue` (**default**): **capacity-constrained blocking model** — each section has a finite number of FIFO slots (⌊section length / vehicle footprint⌋); entry into a full section is blocked and the vehicle waits. Deadlocks are handled by wait-for cycle detection followed by forced entry (see `--deadlock-check-interval`), and the `blocked_events`/`blocked_time_s`/`deadlock_forced` metrics are added to the result (α unused).<br>• `section_local`: delay-based alternative — when several OHTs travel in the same section the travel time is inflated in proportion to occupancy (uses α).<br>• `global_tip`: LogiFabSim-style global TIP-proportional slowdown (kept for comparison).<br>• `off`: no congestion (free-flow). |
| `--deadlock-check-interval` | `float` | `0` or ≥ `1` (simulated seconds) | `60` | **Deadlock check** of the `queue` model. A check looks for a circle of waiting vehicles in which every vehicle waits for a section whose vehicles all wait too, and treats it as a deadlock. A check is planned one interval after a vehicle begins to wait at a full section (unless one is planned already) and again one interval later for as long as any vehicle waits. It lets one vehicle of a circle it finds — the one of that circle that has waited longest — into the full section (counted in `deadlock_forced`) and searches again until it finds no further circle.<br>• `0`: no check — a circle that cannot open by itself stays, and its vehicles and those that queue up behind them wait to the end of the run.<br>• In a section that holds several vehicles a circle can open by itself, so a check can force an entry shortly before the wait would have ended anyway. Such an entry is not always harmless: in a few cases it starts a jam that the run without a check does not have, and the run delivers less than without a check.<br>• A forced entry moves one vehicle on, and usually a few others follow; the jam mostly stays. Once a deadlock has formed, vehicles move after each check that finds a circle, where the run without a check stands still; whether the flow comes back depends on the case, and a shorter interval does not always deliver more (`scripts/deadlock_stress.py` runs such cases; see `scripts/README.md`).<br>• Where no entry is forced, the interval does not change the results (in a logistics-only run only `events_processed` differs, as the checks are events).<br>• A wait counts in `blocked_time_s` when it ends, and a transport in the transport and delivery times and the congestion factor when it is delivered. Vehicles that still wait when the run ends are in none of these, so a run in which a deadlock stays reports *less* blocking than a run in which a check lets its vehicles move on: compare such runs by `total_jobs` against `total_requested_jobs`, and by the event log.<br>• The other congestion models do not block, so they have no deadlocks and do not use it (the interval is still written to `meta`). |
| `--idle` | `str` | `circulate`<br>`off`<br>`on` | `circulate` | **Idle OHT positioning**.<br>• `circulate`: idle vehicles keep driving round the **outer ring** — the outermost rails of the layout — and occupy the rail like any other vehicle. With the `queue` congestion model, circulating vehicles take up at most half of the places on the ring (`AMHSExecutor.CIRCULATION_FILL`): an idle vehicle that finds that many vehicles circulating parks where it is, as with `off`, and stays parked until its next transport, so a fleet larger than the ring does not bring the layout to a standstill (the other congestion models have no places, and all idle vehicles circulate). A vehicle that has delivered keeps its place on the rail while it drives on. The ring is found from the node coordinates and links of the rail file alone (no bay names): it is the boundary of the rail drawing, without dead-end branches such as a fab-in or fab-out stub. An idle vehicle takes the shortest route to the ring and then follows the ring's own rails, so it does not cut through the inside of the fab; a vehicle that receives a job leaves at the next section boundary and returns to the ring after the delivery. In co-simulation the circulation starts when the static warm-up ends. A layout whose outermost rails do not form a one-way loop prints a notice and runs with `off`<br>• `off`: idle vehicles park where they delivered and occupy no rail capacity<br>• `on`: idle vehicles move one section at a time towards less occupied sections |
| `--routing` | `str` | `off`<br>`dynamic` | `off` | **OHT route search mode**.<br>• `off`: drive along the static shortest (free-flow) route<br>• `dynamic`: dynamic Dijkstra re-routing that reflects real-time rail congestion (including the α penalty) |
| `--machine-selection` | `str` | `exact`<br>`nearest` | `exact` | **Candidate matching mode for the next processing tool**.<br>• `exact` (default): computes a precise physical Dijkstra logistics route for the top 8 candidate tools and selects the one reachable in the shortest time.<br>• `nearest`: approximates the selection with the Euclidean (straight-line) distance instead of a physical route search — much faster; the transport itself is still simulated physically. |
| `--custom-machine-selection` | `path` | `.py` / `.pkl` | none | **Custom rule for the machine a lot is transported to.** The file defines `select_machine(lot, candidates, current_node, instance)`, called for every lot that is ready for its next step; it returns one of the candidate machines (or its idx). When it returns `None`, `--machine-selection` chooses for that lot. A file that cannot be loaded, a rule that raises an error, or a return value that is not a candidate stops the run. The file name is recorded under `meta.custom_strategies`; `meta.machine_selection` and the result name keep the built-in mode. A bare file name is looked up in the `strategies/` folder. Convention and example: [strategies/README.md](../strategies/README.md), `examples/custom_machine_selection_example.py` |
| `--relocate-move` | `str` | `on`<br>`off` | `on` | **Relocation move**. A lot is transported to the machine chosen as its destination, but any machine of the family may process it. `on`: when a machine at another node takes the lot, the machine is held, an OHT moves the lot there, and processing starts on arrival. `off`: the move takes no time, but the lot is placed at the processing machine, so its next transport starts there. |
| `--static-warmup-days` | `float` | positive real | `0.0` | **Static warm-up days**. During the initial backlog and warm-up period the physical AMHS model is skipped and a static transport-time constant is applied, so the heavily loaded warm-up phase passes almost instantly. |
| `--amhs-settling-days` | `float` | positive real | `0.0` | **AMHS adaptation/settling days**. Grace period after the static warm-up and before statistics collection starts, during which the real AMHS (OHT driving) runs so that the logistics flow settles. |
| `--custom-assignment` / `--custom-routing` / `--custom-idle` | `path` | `.py` / `.pkl` | none | **Custom strategy plugins** — replace the OHT assignment / routing / idle repositioning slot with a user file. Returning `None` falls back to the built-in rule. A custom idle strategy is called only with `--idle on`. A bare file name is looked up in the `strategies/` folder. Conventions and examples: [strategies/README.md](../strategies/README.md), `examples/` |
| `--custom-routing-cost` | `path` | `.py` / `.pkl` | none | **Route-search edge cost function** plugin (`compute_cost(...)`). When set, the C-accelerated path search is disabled and the pure-Python path is used. The file names of the applied plugins (these four, a `--custom-dispatcher` rule and a `--custom-machine-selection` rule) are recorded in the result JSON under `meta.custom_strategies` |
| `--viz` | `flag` | enabled when `--viz` is given | `False` | **Rerun visualisation data flag**. When enabled, generates the simulation driving and machine-state trajectory data (`_trajectories.json`) that can be replayed in the Rerun viewer, and automatically opens the Rerun browser for visualisation when the simulation ends. |
| `--results-dir` | `path` | folder | `results/` of the repository | **Results folder.** The run folder `<run_id>/` is written in this folder instead of `results/` (the folder is made if missing; a relative name is taken from the folder the command is run in). Give every experiment a folder of its own, e.g. `--results-dir results/fleet`, and pass that folder to `ufast-aggregate` / `ufast-compare`. The folder is not a setting of the run: it is not written to `meta` and does not change a result |
| `--event-log` | `flag` | enabled when given | `False` | **Event log.** Writes `<name>_events.csv`, one row per event in the order the simulation handled them (see [output_files.md](output_files.md) §5): transport requested, vehicle assigned, blocked at a full section, resumed, forced through a deadlock, delivered; lot released, next step, machine held for a lot, processing started, machine free, breakdown, maintenance. For checking a new layout or configuration; the run itself is not changed by it |
| `--event-log-window` | `float float` | `START END` in days of simulated time | whole run | Log only the events from `START` to `END`. A window that starts at or after the end of the run is refused. Needs `--event-log` |
| `--event-log-sections` | `flag` | enabled when given | `False` | Also log every entry of a vehicle into a section, idle circulation included, and when a vehicle parks, so that every vehicle can be followed along the rail. These rows outnumber all others many times over (millions per simulated day at full-fab scale), so combine with `--event-log-window`. Needs `--event-log` |
| `--strict` | `flag` | enabled when `--strict` is given | `False` | **Strict input consistency mode**. Aborts the run if a tool family (STNFAM) in the dataset cannot be resolved to a rail destination (eq_to_node or Equipment.csv). The default behaviour prints a warning and skips transports of that family (counted in `skipped_transport`). Delay virtual stations (STNFAMLOC=Delay) are excluded from the check. |
| `--vehicle-spec` | `path` | `.json` or SMAT2022 `VehicleType.csv` | `dataset/vehicle_spec.json` | **OHT vehicle specification file**. Speed, acceleration/deceleration, vehicle length, minimum headway, straight/curve speed limits. Default file values = SMAT2022 OHTV0. The flags below override the file values. |
| `--oht-speed` / `--oht-accel` / `--oht-decel` | `float` | m/s, m/s², m/s² | file values (5 / 2 / 3.5) | Maximum speed, acceleration, deceleration (used in the trapezoidal-kinematics free-flow time) |
| `--oht-length` / `--oht-headway` | `float` | mm | file values (784 / 125) | Vehicle length and minimum headway. Their sum (footprint, default 909 mm) determines the section capacity of the `queue` model = max(1, ⌊section length / footprint⌋) |
| `--line-speed` / `--curve-speed` | `float` | m/s | file values (5 / 1) | Speed limits on straight/curved links |
| `--handling` | `str` | `on`<br>`off` | `on` | **OHT load/unload handling time**. Each delivery draws a load time and an unload time from uniform ranges and spends them in the pickup and destination sections (not scaled by congestion). Drawn from a separate random stream, so production samples do not change. Empty repositioning moves have none. |
| `--load-time` / `--unload-time` | `float float` | seconds `MIN MAX` | file values (10 25 / 10 25) | Handling-time ranges (`load_time_s` / `unload_time_s` in the spec file) |

### Output files

See [output_files.md](output_files.md) for the field-level specification. Every run creates a new
`results/<run_id>/` directory (`run_id` = `YYYY-MM-DD_HH-MM-SS_microseconds`, the time the run
began; `_2`, `_3`, … is added if a run that began in the same microsecond has that folder, so runs
started together by several processes never share one). Previous runs are never overwritten, and
all files in one directory share the same base name. With `--results-dir DIR` the run folder is
written in `DIR` instead of `results/`.

**Base name (co-simulation)**

```
<dataset>_<days>d_<OHT>oht_a<alpha>_<production dispatcher>_<AMHS strategy>_<congestion>[extra options]_s<seed>
e.g. HVLM_180d_15oht_a0.05_fifo_fifo_queue_sw120_as10_s0
```

Congestion abbreviations: `queue` as is, `section_local`→`sl`, `global_tip`→`gt`, `off`→`no`. Extra
options are appended only when they differ from the default: `_idleoff` / `_idleon`, `_rdyn` (dynamic routing),
`_ms<machine-selection>`, `_lf<load factor>` (e.g. `_lf1p2`), `_sw<days>` (static warm-up), `_as<days>` (AMHS settling).

**Base name (logistics-only)**: `fromto_<rail>_<FromTo>_<seconds>s_<OHT>oht_<strategy>_<congestion>[_idleoff|_idleon]_s<seed>`
(e.g. `fromto_case1_case1_Fromto_3600s_50oht_nearest_queue_s0`).

| File | Created when | Content |
|---|---|---|
| `<name>.json` | always | KPI summary + run metadata (table below) |
| `<name>_lots.csv` | always (co-simulation) | One row per completed lot: `lot_name, release_at, done_at, deadline_at, cycle_time_days, tardiness_s, waiting_s, processing_s, transport_s, on_time`. Times are in sim seconds. Source for measurement-window filtering (e.g. `done_at ≥ 130 d`) and quantile analysis |
| `<name>_trips.csv` | `--viz` | One row per OHT transport: `oht_id, request_time, assignment_time, delivery_time, empty_duration, loaded_duration, total_duration, congestion, empty_path_len, loaded_path_len, lot_name, lot_class, blocked_s` |
| `<name>_kpi_timeseries.csv` | `--viz` | Periodic snapshots: `sim_time, busy_oht, section_inflight_sum, pending_queue, cumulative_delivered, max_section_inflight` |
| `<name>_machines.csv` | `--viz` (co-simulation) | Tool busy intervals: `family, start_time, end_time, duration_s` (for Gantt/load visualisation) |
| `<name>_trajectories.json` | `--viz` | Rerun replay log bundling the trips, snapshots and tool intervals above with the initial OHT positions (`ufast.viz.rerun_replay.show_run`) |
| `<name>_events.csv` | `--event-log` | Event log of the run: `time_s, layer, event, oht, lot, lot_idx, machine, step, from_node, to_node, section, section_inflight, section_waiting, held_section, pending, seconds` (see [output_files.md](output_files.md) §5) |
| `results/aggregate/aggregate.{json,csv}` | `ufast-aggregate results/` | Multi-seed `mean/std/min/max` and 95% confidence interval of the mean, grouped by configuration (the settings recorded in `meta`, apart from the seed and the values a run counts; see [output_files.md](output_files.md) §6) |
| `results/compare/stats.csv` | `ufast-compare results/ --by <setting> --metrics <KPI> …` | Statistical tests of KPI differences between the groups of one setting (see [output_files.md](output_files.md) §6) |

**JSON blocks** (co-simulation; logistics-only has a `transport` block instead of
`production`/`equipment`)

| Block | Main keys |
|---|---|
| `meta` | `mode` (production/fromto), `run_id`, input paths (`dataset_dir`, `rail_file`), `days`/`sim_duration_s`, `num_oht`, `seed`, all policy slots (`dispatcher`, `load_factor`, `amhs_strategy`, `congestion_model`, `alpha`, `deadlock_check_interval_s`, `idle_positioning`, `routing_model`, `machine_selection`), warm-up (`static_warmup_days`, `amhs_settling_days`, `measurement_start_days`), **`vehicle`** (length, headway, footprint, speed, accel/decel, straight/curve speed limits, source), `wall_time_s`, `dispatch_steps`. This block alone is enough to reproduce the same run |
| `production` | `completed` (**cumulative over the whole run**; the lots completed in the measurement window are in `window`: `window.completed`, `window.by_category`), `active`, transport counts (`transport_count`, `static_transport_count`, `skipped_transport`, `same_node_transport`), `by_lot_type`·`by_category` (throughput, mean/median cycle time, on-time, waiting/processing/transport time per Regular/Hot/SuperHot) |
| `equipment` | measurement window (`measurement_start_s`~`_end_s`), tool count, `busy_time_s`, `setup_time_s`, `utilization_pct`, starvation total/count/quantiles (intervals longer than 0 s only; see `docs/output_files.md`), **`transport_blocked_starvation_s/_pct`** (the part of the starvation that falls into the transport of the lot that ended the wait; definition in `docs/output_files.md` §3.1) vs `upstream_starvation_s`, breakdown/PM time, per-`by_family` breakdown |
| `amhs` | `total_requested_jobs`, `total_jobs`, `measured_requested_jobs`, `completion_rate` (share of the transports requested in the measurement window that were delivered), `undelivered_end`, `pending_end`, `avg_free_flow_s`, `avg_transport_s`, `avg_empty_travel_s`, `avg_loaded_travel_s`, `avg_delivery_s` (request→delivery), `avg_oht_wait_s`, `delivery_/transport_{p50,p95,p99,max}_s`, `avg_congestion_factor`, `avg_utilization`, `max_queue`, `max_node_inflight`, queue-model-only `blocked_events`, `blocked_time_s`, `deadlock_forced`, per-section `blocked_by_section`·`blocked_time_by_section` (blocking heatmap data), `reposition_count`, idle circulation `cruise_legs`, `circulation_limit`, `cruise_blocked_events`, `cruise_blocked_time_s`, `by_lot_class` (`ufast-run` only: transports, transport / waiting / delivery times and blocked time per lot class `Regular` / `Hot` / `SuperHot`; see `docs/output_files.md`) |
| `transport` (logistics-only) | `lots_generated` (number of requests), `lots_completed`, `completion_rate`, `oht_count`, `oht_final_status` |

`ufast-analyze [json]` reads this JSON and prints a console report (including a comparison with
literature reference values). Per-section occupancy and blocking heatmap figures are not runner
outputs; they are produced by `scripts/make_queue_occupancy_heatmap.py` (instrumented run) and
`scripts/make_queue_blocking_heatmap.py` (from `amhs.blocked_time_by_section` of a result JSON).

---

## 2. Fromto (logistics-only) runner (`python -m ufast.cosim.run_fromto` / `ufast-fromto`)

For input scenarios without production data (SMT2020 route/order/tool), runs the AMHS logistics
simulation from the rail layout and fromto.dat (transport demand table) only. It uses the **same
`AMHSExecutor`** as the co-simulation runner, so capacity-constrained blocking (queue), deadlock
check with forced entry, kinematic free-flow, assignment/routing/idle strategies, custom plugins, KPI JSON/CSV and
Rerun replay are identical. Only the event queue is handled by `HeapInstance` instead of the
production layer.

### Command structure
```bash
PYTHONPATH=src python -m ufast.cosim.run_fromto [rail_file] [fromto_file] [options]
```

### Positional Arguments
* **`rail_file`**: `.rail` layout file (default: `dataset/case1.rail`)
* **`fromto_file`**: `fromto.dat` — tab-separated text, each row `from_eq \t to_eq \t rate_per_hour`
  (the 3rd column is the rate per hour [events/hour]; row order is the order of time periods;
  events are generated at a fixed interval of `3600/rate` seconds) (default:
  `dataset/case1_Fromto.dat`)

### Detailed CLI Options

| Option | Type | Choices / format | Default | Description and effect |
| :--- | :--- | :--- | :--- | :--- |
| `--oht` | `int` | positive integer | `50` | Number of OHT vehicles (fleet size) |
| `--duration` | `float` | positive real | `3600.0` | Simulation end time (sim seconds) |
| `--seed` | `int` | integer | `0` | Random seed |
| `--strategy` | `str` | `fifo`<br>`nearest`<br>`same_section`<br>`congestion` | `nearest` | OHT assignment strategy (same as co-simulation) |
| `--congestion` | `str` | `queue`<br>`section_local`<br>`global_tip`<br>`off` | `queue` | Congestion model — same as §1 |
| `--deadlock-check-interval` | `float` | `0` or ≥ `1` (simulated seconds) | `60` | Deadlock check interval of the `queue` model; `0` = no check — same as §1 |
| `--alpha` | `float` | real | `0.05` | Congestion coefficient α of the delay models |
| `--idle` | `str` | `circulate`/`off`/`on` | `circulate` | Idle OHT positioning — same as §1; the circulation starts at time 0 |
| `--routing` | `str` | `off`/`dynamic` | `off` | Congestion-reactive re-routing — same as §1 |
| `--custom-routing` / `--custom-assignment` / `--custom-idle` / `--custom-routing-cost` | `path` | `.py` / `.pkl` | none | Custom strategy plugins — same as §1. A bare file name is looked up in `strategies/` |
| `--vehicle-spec` | `path` | `.json` or SMAT2022 `VehicleType.csv` | `dataset/vehicle_spec.json` | **OHT vehicle specification file**. Speed, acceleration/deceleration, vehicle length, minimum headway, straight/curve speed limits. Default file values = SMAT2022 OHTV0. The flags below override the file values. |
| `--oht-speed` / `--oht-accel` / `--oht-decel` | `float` | m/s, m/s², m/s² | file values (5 / 2 / 3.5) | Maximum speed, acceleration, deceleration (used in the trapezoidal-kinematics free-flow time) |
| `--oht-length` / `--oht-headway` | `float` | mm | file values (784 / 125) | Vehicle length and minimum headway. Their sum (footprint, default 909 mm) determines the section capacity of the `queue` model = max(1, ⌊section length / footprint⌋) |
| `--line-speed` / `--curve-speed` | `float` | m/s | file values (5 / 1) | Speed limits on straight/curved links |
| `--handling` | `str` | `on`<br>`off` | `on` | **OHT load/unload handling time**. Each delivery draws a load time and an unload time from uniform ranges and spends them in the pickup and destination sections (not scaled by congestion). Drawn from a separate random stream, so production samples do not change. Empty repositioning moves have none. |
| `--load-time` / `--unload-time` | `float float` | seconds `MIN MAX` | file values (10 25 / 10 25) | Handling-time ranges (`load_time_s` / `unload_time_s` in the spec file) |
| `--strict` | `flag` | enabled when `--strict` is given | `False` | **Strict input consistency mode**. Aborts the run if fromto.dat references equipment that is not in the EQ list of the rail layout. The default behaviour prints a summary of unmatched names as a warning and excludes those records from event generation. |
| `--viz` | `flag` | enabled when `--viz` is given | `False` | Generate and replay Rerun visualisation data |
| `--results-dir` | `path` | folder | `results/` of the repository | **Results folder.** The run folder `<run_id>/` is written in this folder instead of `results/` (the folder is made if missing; a relative name is taken from the folder the command is run in). Give every experiment a folder of its own, e.g. `--results-dir results/fleet`, and pass that folder to `ufast-aggregate` / `ufast-compare`. The folder is not a setting of the run: it is not written to `meta` and does not change a result |
| `--event-log` | `flag` | enabled when given | `False` | **Event log.** Writes `<name>_events.csv`, one row per event in the order the simulation handled them (see [output_files.md](output_files.md) §5): transport requested, vehicle assigned, blocked at a full section, resumed, forced through a deadlock, delivered. For checking a new layout or configuration; the run itself is not changed by it. Not available with `--engine legacy` |
| `--event-log-window` | `float float` | `START END` in seconds of simulated time | whole run | Log only the events from `START` to `END`. A window that starts at or after the end of the run is refused. Needs `--event-log` |
| `--event-log-sections` | `flag` | enabled when given | `False` | Also log every entry of a vehicle into a section, idle circulation included, and when a vehicle parks, so that every vehicle can be followed along the rail. These rows outnumber all others many times over (millions per simulated day at full-fab scale), so combine with `--event-log-window`. Needs `--event-log` |
| `--engine` | `str` | `amhs`<br>`legacy` | `amhs` | `legacy` is the previous GUI-controller-based runner (`run_legacy.py`: constant speed 1 m/s, no blocking) — for comparison and regression |

### Input consistency (Data Consistency)
Both runners check name matching between inputs before the simulation starts and print a one-line
`consistency[...]` summary.
* **fromto mode**: from/to equipment names in fromto.dat ↔ EQ list of the `.rail` (exact match)
* **production mode**: STNFAM in tool.txt ↔ eq_to_node of the `.rail` (case-insensitive) or the
  `Equipment.csv` mapping
* Unmatched entries are **skipped with a warning** by default (results may be distorted); with
  `--strict` the run aborts immediately with exit code 1.

---

## 3. Baseline comparison and caching script (`scripts/compare_baselines.py`)

Experiment automation script that compares the results of PySCFabSim (production only),
LogiFabSim (production + simple queueing logistics) and U-FAST (production + physical AMHS), and
batch-produces 3-way KPI plots and a performance summary report.

PySCFabSim and LogiFabSim are **not bundled** with U-FAST; see [scripts/README.md](../scripts/README.md)
for where to place the checkouts (`external/`, or the `UFAST_PYSC_DIR` / `UFAST_LOGI_DIR`
environment variables). U-FAST itself does not need them.

### Command structure
```bash
python scripts/compare_baselines.py [options]
```

### Detailed CLI Options

| Option | Type | Choices / format | Default | Description and effect |
| :--- | :--- | :--- | :--- | :--- |
| `--days` | `int` | positive integer | `30` | **Simulation horizon**. Reference horizon for baseline generation and U-FAST runs. |
| `--datasets` | `list` | `HVLM` / `LVHM` / `LVLM`<br>(multiple allowed) | `["HVLM", "LVHM", "LVLM"]` | **Production datasets to experiment on**. Several may be given separated by spaces (e.g. `--datasets HVLM LVLM`). |
| `--seed` | `int` | integer | `0` | Seed for random number generation. |
| `--dispatcher` | `str` | `fifo` / `random` / `cr` etc. | `fifo` | Production dispatching rule applied to the simulators. |
| `--alg` | `str` | `l4m`<br>`m4l` | `l4m` | **Lot allocation algorithm**.<br>• `l4m` (default): tool-based matching (Lot-for-Machine)<br>• `m4l`: lot-based matching (Machine-for-Lot) |
| `--oht` | `int` | positive integer | `100` | Number of OHTs deployed when running the U-FAST co-sim. |
| `--simulators` | `list` | `pysc` / `logi` / `fills`<br>(multiple allowed) | `["pysc", "logi", "fills"]` | **Simulators to evaluate and compare**. When analysing cached data you can select only specific simulators to control the run time. |
| `--logi-cf` | `list` | `none` / `flat` / `linear` / `exp` | `["none"]` | List of LogiFabSim logistics congestion factor (CF) options. |
| `--out-dir` | `str` | folder path | `results/baseline_compare` | Directory where the plots and summary tables (`.csv`, `.png`) are stored. |
| `--summarize-only` | `flag` | enabled when `--summarize-only` is given | `False` | **Report regeneration mode**. Use when you only want to rebuild the plots and summary report from the per-simulator result JSON files already stored in `--out-dir`, without re-running the simulations. Every result file of the folder is read, also those of earlier calls with other settings: the table has the columns `num_oht`, `dispatcher`, `alg` and `idle`, and the figure names the settings of results of the same simulator in its legend (fleet, rule, congestion model, idle mode, machine selection, seed, days, and a warm-up that is not zero). |
| `--baseline-python` | `str` | executable path | `None` | **Python interpreter used for the baseline simulators only**. A separate interpreter (e.g. the path to a `PyPy3` binary) can be given for baseline performance comparison or fast measurement. If not given, the baselines run with the same Python as U-FAST. |
| `--fills-source` | `str` | `run`<br>`load` | `run` | **How U-FAST results are obtained**.<br>• `run`: run a fresh U-FAST simulation and compare; its run folder is written to `<out-dir>/ufast/`.<br>• `load`: no run; the newest result under `results/` or `<out-dir>/ufast/` whose settings (dataset, days, fleet, seed, dispatcher, congestion model, machine selection, warm-up, idle mode) are the ones asked for is taken, and it is an error if there is none. A result made with another value of an option this script does not set (rail layout, AMHS strategy, `--alpha`, `--load-factor`, routing, relocate move, handling, deadlock check interval, custom strategies, vehicle options or another vehicle spec file: the vehicle values are compared with those of `dataset/vehicle_spec.json`) is not taken. |
| `--warmup-days` | `float` | positive real | `0.0` | **Period excluded from statistics** (days). Filters out the unstable lot-completion statistics of the initial warm-up period so that only steady-state data enter the KPIs. |
| `--static-warmup-days` | `float` | positive real | `0.0` | Static warm-up days passed to the U-FAST co-sim run. |
| `--amhs-settling-days` | `float` | positive real | `0.0` | AMHS settling days passed to the U-FAST co-sim run. |
| `--machine-selection` | `str` | `exact`<br>`nearest` | `exact` | Tool selection mode passed to the U-FAST co-sim run. |
| `--ufast-congestion` | `str` | `queue`<br>`section_local`<br>`global_tip`<br>`off` | `queue` | Congestion model passed to the U-FAST co-sim run. |
| `--ufast-idle` | `str` | `off`<br>`on`<br>`circulate` | `circulate` | Idle mode passed to the U-FAST co-sim run. It is always written in the U-FAST command (`--idle <mode>`). |

The script makes one run per simulator (one seed). For a grid of U-FAST runs with several seeds
(the former `--mode sweep` of this script, e.g. over the fleet size), reference runs of the
baselines with several seeds and the figures of the paper, see `scripts/run_sweep.py`,
`scripts/baseline_reference.py` and `scripts/make_paper_figures.py` in
[scripts/README.md](../scripts/README.md).

---

### 💡 How the baseline cache works

`PySCFabSim` and `LogiFabSim` have static logistics flows or a fixed emulation method on every run,
so with the same random seed and horizon they guarantee fully deterministic results.

To avoid wasting simulation time, the following caching policy is therefore applied.
1. Before running a simulation, `compare_baselines.py` scans the `results/baseline/` directory.
2. If a cache file of the form `[simulator]_[dataset]_[days]d_s[seed]_[cf].json` exists (`[cf]`
   for LogiFabSim only; `_[dispatcher]` is added for a rule other than `fifo` and `_[alg]` for
   `m4l`), **the simulator is not run and the cached data are restored immediately**. A cache is
   used for runs of the same length only.
3. On restore, statistics-exclusion periods passed on the CLI such as `--warmup-days` are
   re-aggregated on the fly, so the aggregation window can be adjusted flexibly even with a cache.
4. If no cache exists, the full simulation is run once and written to the cache directory
   automatically for reuse from the next run on.

> [!TIP]
> **Using a large baseline cache:**
> Build the baseline data of the length you compare over once in advance; then, while rapidly
> tuning U-FAST control strategies (`--machine-selection nearest` etc.), the baseline side of the
> comparison plots is restored in about one second each time.

> [!NOTE]
> **Congestion model vs. routing option.** Route selection and the physical driving simulation are
> independent. With the default `--congestion queue`, section capacity and entry blocking are
> enforced while the vehicle drives, whatever the routing option; with `--congestion section_local`
> the traversal time of a section is inflated by `1 + alpha × (vehicles already in the section)`.
> * `--routing off`: the vehicle always drives the static (free-flow) shortest route from origin to
>   destination. Congestion still delays it physically, but it never detours. Fastest to compute.
> * `--routing dynamic`: every route search is a congestion-aware Dijkstra on the current rail state
>   (with the `alpha` penalty and detour limiting, see
>   [src/ufast/route/ROUTE_MANAGER.md](../src/ufast/route/ROUTE_MANAGER.md)), so vehicles can detour
>   around jammed sections. Noticeably slower because routes are recomputed per trip.

---

## 4. Frequently used execution scenarios (Recipes)

### 🚀 Scenario A: 1-day co-simulation demo with Rerun visualisation
The quickest way to see the co-simulation running and replay the OHT movements on the rail in
3D/2D.
```bash
PYTHONPATH=src python -m ufast.cosim.run dataset/HVLM dataset/SMAT2022.rail --days 1 --oht 150 --viz
```

### ⚡ Scenario B: very fast U-FAST simulation (warm-up optimisation + nearest selection)
Runs a 60-day long simulation while accelerating the warm-up phase with static time constants and
combining it with nearest-distance tool selection, which substantially reduces the run time.
```bash
PYTHONPATH=src python -m ufast.cosim.run dataset/HVLM dataset/SMAT2022.rail --days 60 --static-warmup-days 50 --amhs-settling-days 5 --machine-selection nearest
```

### 📊 Scenario C: building a large one-year (365-day) baseline cache
Without running U-FAST, computes the one-year reference performance metrics of the production-only
simulators PySC and Logi and stores them permanently in the `results/baseline/` cache folder.
```bash
python scripts/compare_baselines.py --days 365 --simulators pysc logi --datasets HVLM LVHM LVLM
```

### 📈 Scenario D: 3-way comparison over 60 days
Runs the three simulators for 60 days (the baselines are restored from the cache if they were run
for 60 days before; U-FAST with a 50-day static warm-up), leaves out the lots completed in the
first 50 days, and aggregates the performance of the three engines into a 3-way comparison plot
and CSV.
```bash
python scripts/compare_baselines.py --days 60 --static-warmup-days 50 --warmup-days 50 --machine-selection nearest --simulators pysc logi fills
```

### 🔍 Scenario E: performance sweep over the OHT fleet size
Runs U-FAST with 20 to 200 OHT vehicles, three seeds each and four runs at a time, into one results
folder, and prints the mean and the 95% confidence interval of the main KPIs per fleet size, with
tests between the fleet sizes. `python scripts/make_paper_figures.py --out figs --fleet results/fleet30`
draws the trend. See [scripts/README.md](../scripts/README.md) for the experiments of the paper.
```bash
python scripts/run_sweep.py --out results/fleet30 --seeds 3 --jobs 4 --grid oht=20,50,100,150,200 --fixed days=30 amhs-settling-days=10
```
