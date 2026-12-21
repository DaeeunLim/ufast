# U-FAST Output File Specification (results/)

Describes the files produced by `ufast-run` (co-simulation) and `ufast-fromto` (logistics-only)
and the fields they contain. Everything needed for post-hoc analysis (pandas / R) and for
reproducing a run is in these files.

## 1. Folder and file naming rules

- **Folder**: `results/<YYYY-MM-DD_HH-MM-SS_microseconds>/`, named by the time the run began — a new
  folder is created for every run and previous runs are never overwritten. Runs that several
  processes start in the same microsecond get folders of their own: a run that finds the name
  taken has `_2`, `_3`, … added to it. The folder name is `meta.run_id`. All files in one folder
  share the same base name. `--results-dir DIR` (`ufast-run`, `ufast-fromto`) writes the run
  folder in `DIR` instead of `results/`, so that the runs of one experiment are in one folder;
  `DIR` is not written to `meta`.
- **Base name (co-simulation)**

  ```
  <dataset>_<days>d_<OHT count>oht_a<alpha>_<production dispatcher>_<AMHS strategy>_<congestion model>[extra options]_s<seed>
  e.g. HVLM_180d_15oht_a0.05_fifo_fifo_queue_sw120_as10_s0
  ```

  Congestion model abbreviations: `queue` (as is), `section_local`→`sl`, `global_tip`→`gt`,
  `off`→`no`. Extra options are appended only when they differ from the default: `_idleoff` /
  `_idleon` (idle positioning other than circulation), `_rdyn` (dynamic routing), `_ms<machine-selection>` (e.g. `_msnearest`),
  `_lf<load factor>` (release rate other than the dataset's, e.g. `_lf1p2`), `_sw<days>` (static warm-up), `_as<days>` (AMHS settling).
  Fractional values are written like `0p2`.
- **Base name (logistics-only)**

  ```
  fromto_<rail>_<FromTo>_<seconds>s_<OHT count>oht_<strategy>_<congestion model>[_idleoff|_idleon]_s<seed>
  e.g. fromto_case1_case1_Fromto_3600s_50oht_nearest_queue_s0
  ```

## 2. Generated output files

| File | Created when | Content |
|---|---|---|
| `<name>.json` | always | Integrated KPIs + run metadata (§3) |
| `<name>_lots.csv` | always (co-simulation) | Completed lot history (§4) |
| `<name>_trips.csv` | `--viz` | OHT transport (trip) trace (§4) |
| `<name>_kpi_timeseries.csv` | `--viz` | Logistics snapshot time series (§4) |
| `<name>_machines.csv` | `--viz` (co-simulation) | Tool busy intervals (§4) |
| `<name>_trajectories.json` | `--viz` | Integrated trajectory log for Rerun replay (§5) |
| `<name>_events.csv` | `--event-log` | Event log: one row per event of both layers (§5) |
| `results/aggregate/aggregate.{json,csv}` | `ufast-aggregate results/` | Multi-seed aggregation table (§6) |
| `results/compare/stats.csv` | `ufast-compare results/ --by …` | Statistical tests between configurations (§6) |

## 3. Integrated KPI JSON (`<name>.json`)

Holds, hierarchically, the metadata needed to reproduce the run and the KPIs of the fab's three
perspectives (production, equipment, logistics).

| Top-level key | Contents |
|---|---|
| `meta` | • run mode (`mode`: `production` / `fromto`), `run_id`, (fromto) `engine`<br>• input paths: `dataset_dir`, `rail_file`, (fromto) `fromto_file` and their short names<br>• experiment conditions: `days` or `sim_duration_s`, `num_oht`, `seed`, `alpha`, (production) `load_factor`<br>• all policy slots: `dispatcher` (`custom-<file name>` when a rule file was given; the file is also named in `custom_strategies.dispatching`), `amhs_strategy` (`strategy` for fromto), `congestion_model`, `deadlock_check_interval_s` (seconds between two deadlock checks of the queue model; `0` = no check; written for every congestion model, used by `queue` only; results written before the option existed do not have it — the interval was 60 then — and `ufast-aggregate` / `ufast-compare` keep them apart from results that have it unless `ufast-compare --ignore deadlock_check_interval_s` is given), `idle_positioning`, `routing_model`, `machine_selection` (the built-in mode; a rule file given with `--custom-machine-selection` is named in `custom_strategies.machine_selection`)<br>• warm-up: `static_warmup_days`, `amhs_settling_days`, `measurement_start_days`<br>• **`vehicle`**: full vehicle specification — `length_mm`, `headway_mm`, `footprint_mm`, `max_speed_mm_s`, `accel_mm_s2`, `decel_mm_s2`, `line_speed_mm_s`, `curve_speed_mm_s`, `source` (file/flag origin)<br>• `wall_time_s`, `sim_time_days` (or `sim_time_s`), `dispatch_steps` (or `events_processed`)<br>This block alone is enough to reproduce the same run. |
| `production` (co-simulation) | • `completed`: number of completed lots **cumulative over the whole run** (the measurement window is in `window`, below), `active`: lots in progress<br>• transport counts: `transport_count` (actual AMHS transports), `static_transport_count` / `static_transport_time_s` (static warm-up transports), `skipped_transport` (families not mapped to the rail), `same_node_transport`, `relocate_transport_count` / `relocate_transport_time_s` (moves that bring a lot to another machine of its tool group, `--relocate-move on`; they are in `amhs.total_requested_jobs`, not in `transport_count`), `reserved_transport`, `preassigned_machine`<br>• `by_lot_type`: per lot type (`Lot_3`, `HotLot_3` …) throughput, mean/median cycle time, on-time rate, waiting/processing/transport time<br>• `by_category`: the same aggregation per priority category (Regular / Hot / SuperHot)<br>• `window`: **the lots completed in the measurement window** — from the end of the warm-up (`meta.measurement_start_days` = static warm-up + AMHS settling) to the end of the run, the same window as the `equipment` block: `start_days`, `end_days`, `length_days`, `completed`, and `by_category` with the keys of the whole-run `by_category`. A lot counts when its completion (`done_at`) lies in the window, both ends included, whenever it was released (a lot that the last event of the run completes after the end time is in `completed` and in `_lots.csv`, but not in the window); a category without such a lot is left out. Without a warm-up the window is the whole run. `ufast-aggregate` and `ufast-compare` read these as `production.window.completed`, `production.window.by_category.Regular.avg_cycle_days`, … (results written before version 1.1.0 have no `window`) |
| `equipment` (co-simulation) | • measurement window: `measurement_start_s` ~ `measurement_end_s`, tool count<br>• `busy_time_s`, `setup_time_s`, `utilization_pct`<br>• starvation decomposition (an interval runs from the end of processing to the start of the next processing on the same tool and counts only if longer than 0 s; it is 0 s, and not counted, when a lot was already waiting — also possible with `--relocate-move on` when that lot sits at the tool's own node): total time and count, **`transport_blocked_starvation_s` / `_pct`** (the part of the starvation that falls into the transport of the lot that ended the wait), `upstream_starvation_s` (the rest), mean, p95, max; the definition is in §3.1<br>• breakdown/PM: `breakdown_time_s`, `pm_time_s`<br>• `by_family`: busy/starvation/breakdown breakdown per tool family |
| `amhs` | • job counts: `total_requested_jobs` (every transport asked for in the run), `total_jobs` (completed: those requested in the measurement window and delivered by the end of the run), `measured_requested_jobs` (requested in the measurement window), `completion_rate` (`total_jobs` / `measured_requested_jobs`, 0…1; `null` when nothing was requested; relocation moves count like any other transport), `undelivered_end` (requested in the window and not delivered when the run stopped: waiting for a vehicle or under way), `pending_end` (those of them still waiting for a vehicle), `oht_count`, `oht_busy_end` (vehicles on a transport when the run stops)<br>• times: `avg_free_flow_s`, `avg_transport_s`, `avg_empty_travel_s`, `avg_loaded_travel_s`, `avg_delivery_s` (request→delivery), `avg_oht_wait_s` (waiting for assignment)<br>• quantiles: `delivery_{p50,p95,p99,max}_s`, `transport_{p50,p95,p99,max}_s`<br>• `avg_congestion_factor` (transport/free-flow), `avg_utilization` (fleet utilisation), `max_queue`, `max_node_inflight` (maximum simultaneous section occupancy)<br>• queue (blocking) model only: `blocked_events`, `blocked_time_s` (a wait counts in it when it ends: vehicles that still wait when the run ends, for example in a deadlock that is not resolved, are not in it, nor in the transport and delivery times), `deadlock_forced` (entries into a full section forced by a deadlock check); per-section `blocked_by_section`, `blocked_time_by_section` (blocking heatmap data; empty dict for the other models). These count transports only, including a circulating vehicle from the moment it is given a transport; the waits of circulating idle vehicles are in `cruise_blocked_events`, `cruise_blocked_time_s`<br>• `by_lot_class` (`ufast-run` only): the delivered transports by the class of the lot they carried — `Regular` (`Lot_*`), `Hot` (`HotLot_*`), `SuperHot` (`SuperHotLot_*`), `Other`, the lot names of the SMT2020 datasets and the same grouping as `production.by_category`; a class without transports requested in the window is left out. Per class: `requested_jobs`, `completion_rate` (as above, for the lots of the class), `jobs` (delivered; the times that follow are those of the delivered transports and are `null` when there is none), `avg_transport_s`, `avg_oht_wait_s`, `avg_delivery_s`, `delivery_p95_s`, `blocked_time_s` (waiting for room in a section, summed over its transports), `avg_blocked_s` (per transport), `blocked_job_pct` (share of its transports that waited at least once). The `jobs` of the classes add up to `total_jobs`; their `blocked_time_s` add up to the total `blocked_time_s` less the waits of transports not delivered by the end of the run, of transports requested before the measurement start (runs with a warm-up) and of repositioning moves<br>• `reposition_count`, `cruise_legs` (idle-circulation legs started; a leg ends at the next corner of the outer ring, and the first leg of a vehicle and its leg after a delivery include the way onto the ring), `circulation_limit` (how many vehicles may circulate at once: half of the places on the ring with the queue model, the fleet size with the other congestion models; 0 when idle vehicles do not circulate), `oht_count`, `congestion_alpha` |
| `transport` (logistics-only) | `lots_generated` (number of requests), `lots_completed`, `completion_rate`, `oht_count`, `oht_final_status`. Replaces `production`/`equipment`; the `amhs` block is the same as in co-simulation. |

`ufast-analyze [json]` reads this JSON and prints a console report (with no argument it uses the
most recent JSON under `results/`).

### 3.1 Tool starvation and its transport part

The starvation numbers of the `equipment` block are computed from the states recorded during
the run itself. No second run with instantaneous transport is made or needed.

**Interval.** A starvation interval of a machine opens at the time *s* at which the machine
becomes free for its next lots (the end of its processing; for a tool that takes the next lots
while the previous ones are still inside, that is before those lots are done) and closes at the
time *e* at which it starts its next lots. A machine opens no interval before its first lot. An
interval counts only if *e* > *s*. Whether a lot that is already waiting when the machine
becomes free, and that the dispatching rules give to it, makes an interval depends on
`--relocate-move`:

- `on` (the default): a waiting lot at the machine's own node starts at once, and there is no
  interval. A lot that waits at the node of another machine of the tool group is taken by the
  machine and brought over first; processing starts when the last lot taken has arrived, so the
  move (the wait for a vehicle included) is an interval.
- `off`, and during a static warm-up: a waiting lot starts at once wherever in the tool group
  it is, and there is no interval.

A waiting lot that the rules hold back (minimum run, batch not full) does not start, and the
interval goes on; see below.

**Transport part.** Of the lots the machine starts at *e*, one is used: the lot with the latest
ready time. The ready time of a lot is the time it was first delivered for this step (before a
relocation move, if there was one) or, without such a transport, the time it finished its
previous step (or was released); for a lot brought by a relocation move, the length of the move
is added to it. Let [*a*, *b*] be the last transport of
that lot for this step:

| Last transport of the lot | *a* | *b* |
|---|---|---|
| a transport by a vehicle | the request (the wait for a vehicle is included) | the delivery |
| a relocation move | the moment the machine took the lot (= request of the move) | the arrival at the machine |
| a transport of the static warm-up | the end of the previous step | that time plus the sampled transport time |
| none (the lot was at the node already, or the tool group is not on the rail) | | τ = 0 |

The transport part of the interval is the overlap of the two,

    τ = max(0, min(e, b) − max(s, a)),

and the upstream part is the rest, (*e* − *s*) − τ.

**What the two parts mean, and what they do not.** τ is time in which the machine stood idle
while the lot that ended its wait was in transport to it, the wait for a vehicle included: with
a shorter transport of that lot the machine could have started earlier by up to τ. The upstream
part is the remaining idle time: the lot was still at an earlier step, or lots were waiting but
the dispatching rules gave none of them to this machine (minimum run, batch size, another
machine took the lot). The split looks at one lot per interval and at one transport
of that lot; it does not say how the whole fab would have run with another transport system.
Four things follow from the definition:

- With `--relocate-move on`, an interval that consists of a relocation move alone is transport
  part in full, although a lot was waiting in the tool group when the machine became free. In a
  one-day run of the bundled model (HVLM, SMAT2022, 100 vehicles, no warm-up) these are 58% of
  the intervals, 11% of the starvation time and 59% of the transport part. The same run with
  `--relocate-move off` has 9,501 intervals instead of 20,618 and a transport share of 9.0%
  instead of 19.3%.
- For a lot brought by a relocation move, [*a*, *b*] is the move alone. The transport that
  first brought the lot to the tool group is not counted; where it overlaps the interval, that
  time is in the upstream part (in the run above 0.63 million s, 5% of the upstream part). In
  this respect the transport part is a lower bound.
- A batch that waits for its last lot while that lot is being brought counts as transport part.
  In a batch with relocation moves the lot with the latest ready time need not be the one that
  arrives last, so part of the move can fall into the upstream part (77 of the 20,618 intervals
  of the run above).
- A breakdown or maintenance of the machine that falls into an interval does not shorten it.

**Sums.** An interval is counted when its end *e* lies in the measurement window; of an interval
that began before the window only the part inside the window is counted, and its τ is cut to
that length if it is longer. Then

| Field | Value |
|---|---|
| `starvation_count`, `total_starvation_s` | number of intervals and the sum of their lengths |
| `transport_blocked_starvation_s` | the sum of τ |
| `upstream_starvation_s` | `total_starvation_s` − `transport_blocked_starvation_s` |
| `transport_blocked_starvation_pct` | 100 × `transport_blocked_starvation_s` / `total_starvation_s` |
| `transport_blocked_starvation_count` | number of intervals with τ > 0 |
| `avg_starvation_s`, `p95_starvation_s`, `max_starvation_s` | mean, 95th percentile and maximum of the interval lengths |
| `censored_starvation_count`, `censored_starvation_s` | intervals still open when the run stops and their length inside the measurement window; they are not in the sums above, because the lot that will end them is not known. (The run handles the events of a few more seconds after the end time; an interval that a relocation move closes there is in neither group) |

`by_family` gives the same fields per tool family.

**From the event log.** The numbers can be recomputed from a log of the whole run
(`--event-log`). *s* is a `machine_free` row of the machine, other than the one at time 0 (the
initial state, which opens no interval); *e* is the time of the machine's next `process_start`
rows, one per lot started. For each of these lots take its rows from its last `release` or
`next_step` row on. Its ready time is the time of its `deliver` (or `static_deliver`) row, or
of the `release` / `next_step` row if it has none; if a `deliver` row follows the lot's
`machine_hold` row (the lot was moved to the machine), use the rows before the `machine_hold`
row for this, and add the time from the `machine_hold` row to that `deliver` row. [*a*, *b*] of the lot with the latest ready time (the first such
lot, if several are equal) is its last `request` and `deliver` pair among these rows; for a
static warm-up transport, which has no `request` row, it is the `next_step` and
`static_deliver` rows. For the run above this gives the 20,618
intervals and their sums as in the JSON, up to the three decimals of the log.

## 4. Raw data CSVs

A suffix is appended to the same base name as the JSON. All times are simulation seconds (sim s).

| File | Columns | Purpose |
|---|---|---|
| `_lots.csv` (always) | `lot_name, release_at, done_at, deadline_at, cycle_time_days, tardiness_s, waiting_s, processing_s, transport_s, on_time` | Quantile/distribution analysis, windows of your own (e.g. `done_at ≥ 130 d`; the measurement window of the run is already in `production.window`). Initial WIP lots have `release_at < 0` |
| `_trips.csv` (`--viz`) | `oht_id, request_time, assignment_time, delivery_time, empty_duration, loaded_duration, total_duration, congestion, empty_path_len, loaded_path_len, lot_name, lot_class, blocked_s` | Per-trip transport time and empty/loaded ratio analysis. `lot_name`, `lot_class` (`Regular` / `Hot` / `SuperHot` / `Other`, by lot name as in `by_lot_class`) and `blocked_s` (time the vehicle of this transport stood waiting for room in a section; queue model) are filled for `ufast-run`; a from-to job carries no lot, so the two lot columns are empty there |
| `_kpi_timeseries.csv` (`--viz`) | `sim_time, busy_oht, section_inflight_sum, pending_queue, cumulative_delivered, max_section_inflight` | Fleet load and queue trends over time |
| `_machines.csv` (`--viz`, co-simulation) | `family, start_time, end_time, duration_s` | Tool busy Gantt chart, per-family load visualisation |

## 5. Trajectory file (`_trajectories.json`, `--viz`) and event log (`_events.csv`, `--event-log`)

A log bundling per-trip section entry times and coordinates, initial OHT positions, tool busy
intervals and KPI snapshots. `ufast.viz.rerun_replay.show_run(rail, trajectories)` replays the
vehicle movements and KPI time series in the Rerun viewer. Only transports are recorded: the
legs that idle vehicles drive while circulating are not in the log, so the replay shows a vehicle at
its last delivery point until its next transport starts.

### Event log (`_events.csv`, `--event-log`)

`--event-log` writes one row per event, in the order the simulation handled them, so that the
behaviour of a newly configured model can be followed step by step. Both layers write to the same
file: filtered by `lot_idx`, the rows are the story of one lot; filtered by `oht`, of one vehicle;
filtered by `machine`, of one machine; filtered by `section`, of one place on the rail.

| `layer` | `event` | Meaning | `seconds` |
|---|---|---|---|
| `amhs` | `request` | The production layer (or the from-to demand) asks for a transport of `lot` from `from_node` to `to_node` | |
| `amhs` | `claim` | A circulating idle vehicle is chosen for the transport; it takes it at its next section change | |
| `amhs` | `assign` | A vehicle starts on the transport, in `section` | waited for a vehicle since the request |
| `amhs` | `block` | `section`, which the vehicle wants to enter, is full; it waits in that section's queue, standing in `held_section` | |
| `amhs` | `resume` | The wait is over | waited |
| `amhs` | `force` | The vehicle is let into the full section by a deadlock check | waited |
| `amhs` | `deliver` | The lot is at its destination | from assignment to delivery |
| `amhs` | `enter` | A vehicle enters `section`, or sets out in it after standing parked (only with `--event-log-sections`) | |
| `amhs` | `park` | A vehicle without a transport stops and no longer takes up room in `section` (only with `--event-log-sections`) | |
| `production` | `release` | A lot enters the fab; `step` is its first step. Lots in the fab at the start are released at time 0 at the step they are at | |
| `production` | `next_step` | A lot has finished a step and goes on to `step`; it is at `from_node` (empty if it has not been at a tool on the rail yet) | |
| `production` | `machine_hold` | `machine` takes the lot (one row per lot of a batch) but at least one lot of the batch is at another node: the machine is held, and a request to bring each such lot from `from_node` to the machine at `to_node` follows | |
| `production` | `process_start` | `machine`, at `to_node`, starts on the lot (one row per lot of a batch); `to_node` is empty for a tool group that is not on the rail | planned time until the lot is done, setup included |
| `production` | `machine_free` | `machine` can take the next lots; for many tools this is before the lots it started are done (at time 0: one row per machine, the initial state) | |
| `production` | `lot_done` | A lot has finished its last step | |
| `production` | `breakdown` | `machine` breaks down | length of the breakdown |
| `production` | `maintenance` | Maintenance of `machine` that falls due by the calendar; it acts like a breakdown | its length |
| `production` | `maintenance_by_count` | Maintenance of `machine` that falls due after a number of processed pieces, written with the batch that reached the number | its length |
| `production` | `static_deliver` | A transport of the static warm-up ends | its duration |

Columns: `time_s` (simulated seconds, to the millisecond), `layer`, `event`, `oht`, `lot` (the
lot name, shared by the lots of one product; in a from-to run the id of the transport,
`FT_000001` …), `lot_idx` (the number of the lot; empty in a from-to run), `machine`
(`<tool family>#<machine number>`), `step` (the step number in the route of the production
data, which leaves out sampled steps and goes back for rework), `from_node`,
`to_node`, `section`, `section_inflight` and `section_waiting` (vehicles in the section and in
its queue), `held_section`, `pending` (transports waiting for a vehicle) and `seconds`. Columns
that do not apply to an event are empty. The counts are those at the moment the row is written:
a vehicle is counted in the section of its own `assign`, `enter`, `deliver` or `park` row and in
the queue of its own `block` row, but not yet in the section of its `resume` or `force` row; a
`request` row gives the transports that waited before it.

What to expect when reading it:

- **A transport** reads `request` → (`claim`) → `assign` → `deliver`, with any number of `block` /
  `resume` pairs after the claim or the assignment. Rows that name no lot belong to a vehicle
  without a transport: one circulating idle, or on a repositioning move (`--idle on`).
- **A lot** reads `release` or `next_step`, then usually a transport to the tool chosen for the
  step, then `process_start`. With `--relocate-move on` (the default) the machine that takes the
  lot can be another one of the tool group: `machine_hold` names it and a second transport brings
  the lot there, while the machine waits. With `--relocate-move off`, and during a static
  warm-up, the lot is put at that machine without a transport; `to_node` of `process_start` says
  where. A released lot is put at the tool of its first step. A tool group that is not on the
  rail (the delay stations of the dataset) has no node: no transport is made to it, `to_node` of
  its `process_start` is empty, and the lot stays where it was; after the step it is carried
  from there to the tool chosen for its next step. Only a lot that has not been at a tool on the
  rail yet has an empty `from_node` in the `next_step` row after it and is put at that tool
  without a transport. A lot's `process_start` never lies
  between a `request` and the `deliver` of that lot: the production layer waits for the delivery.
- **Waits.** A `block` followed by a `resume` at the same time with `seconds` 0 is a vehicle that
  reached a full section at the very moment the vehicle ahead left it; such waits are counted in
  `blocked_events` as well. Who blocks whom: a vehicle waiting for section S while standing in
  `held_section` H keeps H occupied, so the vehicles waiting for H wait for it. The `seconds` of
  the `resume` and `force` rows add up to `blocked_time_s` + `cruise_blocked_time_s`, and the
  number of `block` rows to `blocked_events` + `cruise_blocked_events`, when the whole run is
  logged and measured (with `--amhs-settling-days`, count the rows from the start of the
  measurement). A circulating vehicle that is claimed while it waits: if its transport starts
  elsewhere it leaves the queue with a `resume` that names no lot; if not, the wait goes on and
  its `resume` names the lot with the whole wait, of which the KPIs count the part before the
  request as the wait of an idle vehicle.
- **Cause before effect.** When a vehicle delivers or moves on, the place it frees can let a
  waiting vehicle in at the same instant: the `deliver` / `enter` row of the first comes before
  the `resume` of the second.
- **Machines.** `process_start` gives the planned time of the lot; its end is the lot's
  `next_step` (or `lot_done`) row. The machine has a time of its own for a batch, for many
  tools a shorter one: `machine_free` then comes before the lots are done (by up to several
  hundred seconds), and the machine can start the next lots, so the `process_start` rows of
  one machine can overlap. A `breakdown`, and likewise a `maintenance` by the calendar,
  postpones the batch the machine is working on (no `machine_free` row for it yet) by its
  length, so the `next_step` of those lots comes that much later than planned; lots whose
  machine has been freed are not postponed, and a machine that is free at that moment is not
  taken out of service and can start lots during that time. `maintenance_by_count` is added
  to the machine's time for the batch that reached the number: `machine_free` comes that much
  later than it would have, and the lots are done as planned.
- **Following every vehicle** takes `--event-log-sections`: a vehicle is in the section of its
  last `assign` or `enter` row until a `park` row, or, when idle vehicles do not circulate
  (`--idle off` / `on`), its `deliver` row takes it off the rail.
- **Limits of the file.** With `--event-log-window` the first rows of a transport, a wait or a lot
  can lie before the window. The run handles the events up to the first decision after the
  nominal end, so a few rows can lie after it.

A full-fab run writes a few hundred thousand rows per simulated day (HVLM with 100 vehicles:
about 340,000 rows, 22 MB) and several million with `--event-log-sections`;
`--event-log-window START END` limits the log to a part of the run (in days for `ufast-run`, in
seconds for `ufast-fromto`; a window that starts at or after the end of the run is refused, and
the message that names the file says so when the log is empty). The file
is written while the run goes on, as `events.partial.csv` in the run's folder, and gets its name
when the result is saved, so a run that stops with an error leaves the events up to that point.

## 6. Multi-seed aggregation and tests (`ufast-aggregate`, `ufast-compare`)

`ufast-aggregate results/` groups the JSON files by configuration (all settings recorded in
`meta`, apart from the seed and the values a run counts, such as its wall time) and writes
`results/aggregate/aggregate.json` and `aggregate.csv` with, for every KPI of every group: `mean`,
`std`, `min`, `max`, the two-sided 95% confidence interval of the mean over the seeds (`ci95_low`,
`ci95_high`; t distribution), `rel_halfwidth` (half the interval width divided by the absolute
mean) and `n`, the number of runs that have the KPI. `n` is smaller than `n_runs` for a KPI that some runs
do not have (the KPIs of a lot class are absent from a run in which no lot of that class was
finished); the interval is empty when `n` is below two. The `config` column and the console
labels name the settings in which the groups differ, beyond the dataset, days, fleet size and
dispatcher columns (for example `load_factor=1.2`). The dataset, the rail and the from-to file
count by their names (`dataset_short`, `rail_short`, `fromto_short`), not by the path they were
given with, so the same experiment run from another folder is the same configuration. Files of
the same name in different folders therefore count as the same input, and a note says when the
results were given such files: give two variants of a layout different file names (or compare
them with `ufast-compare --by rail_file`). The numbers in `aggregate.csv` are rounded to four
decimals; `aggregate.json` has the full values. With several input folders, or with result files
as inputs, the tables go to the folder that holds all inputs.

`ufast-compare` tests whether a KPI differs between configurations:

```bash
ufast-compare results/ --by dispatcher --baseline fifo \
    --metrics production.completed amhs.avg_delivery_s
ufast-compare results/ --by num_oht --baseline 100 --equivalence 0.01 \
    --metrics production.completed --out results/compare/fleet.csv
```

| Option | Meaning |
|---|---|
| `--by KEY` | The setting whose values are the groups: a `meta` key such as `dispatcher`, `num_oht`, `load_factor`, or a dotted name such as `vehicle.max_speed_mm_s` (one setting, not a whole block such as `vehicle`) |
| `--metrics PATH …` | KPIs as dotted paths into the result JSON (`production.completed`, `production.window.completed` for runs with a warm-up, `amhs.avg_delivery_s`, `meta.wall_time_s`) |
| `--baseline VALUE` | The group every other group is compared with (default: the first group of all results, numbers in numeric order) |
| `--equivalence M` | Also test equivalence (TOST) within the margin `M × |baseline mean|`, e.g. `0.01` for ±1% |
| `--ignore KEY …` | Settings that are not to keep runs apart. Without it, runs are compared only with runs that share all their other settings, one comparison per combination |
| `--unpaired` | Do not pair runs by seed |
| `--out FILE` | Output file (a name ending in `.csv`), or a folder to put `stats.csv` in (default `<input folder>/compare/stats.csv`; with several inputs, in the folder that holds them all) |

How the comparison is made:

- **Configurations.** Runs are compared only with runs that have the same other settings. With
  three rules at four fleet sizes, `--by dispatcher` gives one comparison per fleet size, named
  in the `config` column (`num_oht=100`). A combination that lacks the baseline, or has only one
  group, is left out and a message says so. Numbers that are equal are one group, however they
  are written (`100`, `100.0`).
- **Pairs.** Two runs with the same seed, one in a group and one in the baseline, are a pair.
  When a group and the baseline have the same seeds, the paired t-test and the Wilcoxon
  signed-rank test are used; otherwise (or with `--unpaired`) Welch's t-test and the
  Mann-Whitney U test, which take the two groups as independent. A message says when a group is
  not paired because its seeds differ from the baseline's.
- **Several groups.** Every group is tested against the baseline, and `p_t_holm` /
  `p_rank_holm` are the p-values Holm-corrected over those comparisons of one KPI in one
  configuration: all that have two or more runs on both sides, also those in which the t-test
  could not be made. `omnibus` / `p_omnibus` give one test over all groups: Friedman when all
  groups have the same seeds, Kruskal-Wallis otherwise.
- **Equivalence.** `p_tost` is the larger p-value of two one-sided t-tests; a small value says
  the means differ by less than the margin `eq_margin` = `M × |baseline mean|`. Because the
  baseline mean is estimated from the same runs, the two tests are of `x − (1 − M)·y > 0` and
  `x − (1 + M)·y < 0` (x the group, y the baseline; for a negative baseline mean, with `−M` in
  place of `M`). A large `p_t` alone does not show that two configurations are equivalent.
  There is no equivalence test for a KPI whose baseline mean is zero, and the test has to show
  as well that the baseline mean is not zero: a KPI that is zero in most runs, or varies over
  the seeds as much as its mean, cannot be shown equivalent even between identical runs.
- **Effect size.** Cohen's d_z for pairs (mean difference over the standard deviation of the
  differences), Hedges' g otherwise.
- **Ignored settings.** `--ignore` is for a setting that should not keep runs apart (the
  `custom_strategies` entry that comes with a custom rule, say). If a group then has several
  runs of one seed (`--by dispatcher --ignore num_oht` on three rules at four fleet sizes), the
  value of a seed is the mean of its runs and the number of observations stays the number of
  seeds; every seed of every group must have the same runs, or the command stops. If the runs
  compared differ in an ignored setting (the groups as a whole, the two runs of a pair, or the
  shares of the two groups when they are not paired), a note says that the difference includes
  its effect.
- **Missing KPIs.** A run that does not have a KPI is left out of the comparison of that KPI
  (when runs are pooled, the whole seed is), and a message names the group and the seeds. For a
  count that is absent because it was zero (no lot of a class finished), the remaining runs are
  not a fair sample: compare a KPI that every run has. A value that is not a finite number
  counts as absent.

`stats.csv` has one row per combination of the other settings (`config`), metric and group:
`metric, by, config, group, baseline, n_group, n_baseline, paired, mean_group, mean_baseline,
mean_diff, rel_diff_pct, diff_ci95_low, diff_ci95_high, test, p_t, p_t_holm, rank_test, p_rank,
p_rank_holm, effect_name, effect, omnibus, p_omnibus, eq_margin, p_tost`. `mean_diff` is group
minus baseline, `rel_diff_pct` the same in percent of the absolute baseline mean (so it has the
sign of `mean_diff`) and `diff_ci95_*` the 95% confidence interval of `mean_diff`.

What the p-values are:

- The t-tests and the confidence intervals assume that the values (for pairs, the differences)
  are roughly normal over the seeds. Where the values have no spread at all (every pair differs
  by the same amount, or all values of both groups are the same), a t-test cannot be made:
  `p_t` and the effect size are `nan`, the interval is the single value `mean_diff`, and the
  rank test is the one to read. Values that differ by less than 10⁻¹² of the largest value
  count as equal (rounding).
- The Wilcoxon and Mann-Whitney p-values are exact, ties included (up to 50 runs; a normal
  approximation beyond). They need no normality, but with few seeds they cannot be small: five
  pairs give 0.0625 at best, five runs against five unpaired 0.0079. Showing a difference at the
  5% level with the signed-rank test takes at least six seeds. `p_rank` is 1 when every pair is
  equal.
- The Friedman and Kruskal-Wallis p-values are chi-square approximations, rough with fewer than
  about ten runs a group. They are `nan` when a group has a single run.
- `p_tost` and `p_omnibus` are not corrected for the number of comparisons. `p_tost` below 0.05
  says that both one-sided tests reject at the 5% level, which is roughly the 90% (not the 95%)
  confidence interval of the difference lying within the margin.
- A p-value is `nan` where its test cannot be made: all of them for a group of one run, `p_t`
  where there is no spread.

## 7. Output summary by mode and option

| Invocation | Generated files |
|---|---|
| `ufast-run` | `<run>.json`, `<run>_lots.csv` |
| `ufast-run --viz` | above + `_trips.csv`, `_kpi_timeseries.csv`, `_machines.csv`, `_trajectories.json` |
| `ufast-run --event-log` | the files of `ufast-run` + `_events.csv` |
| `ufast-fromto` | `fromto_<…>.json` |
| `ufast-fromto --viz` | above + `_trips.csv`, `_kpi_timeseries.csv`, `_trajectories.json` |
| `ufast-fromto --event-log` | the files of `ufast-fromto` + `_events.csv` |
| `ufast-aggregate results/` | `results/aggregate/aggregate.json`, `aggregate.csv` |
| `ufast-compare results/ --by …` | `results/compare/stats.csv` |

Note: per-section occupancy and blocking heatmaps are figures, not runner outputs. They are produced
by `scripts/make_queue_occupancy_heatmap.py` (instrumented run) and
`scripts/make_queue_blocking_heatmap.py` (drawn from `amhs.blocked_time_by_section` of an existing
result JSON).
