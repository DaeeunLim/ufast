# Checking a model before running experiments

A run that ends without an error can still be a run of the wrong model: a tool group that is not
on the rail, a fleet that never catches up with the demand, a junction where the vehicles stand
in each other's way. This guide goes through the checks U-FAST offers for a newly configured
model (a new layout, dataset, fleet size, vehicle or strategy file), from the cheapest to the
most detailed. The first six use one short run and the files it writes; the last four take
several runs.

| Question | Where to look | Section |
|---|---|---|
| Do the dataset and the layout fit together? | the `consistency[...]` line, `--strict` | 1 |
| Does the model run, and are its numbers plausible? | the result JSON, `ufast-analyze` | 2 |
| In which order do things happen? | `--event-log` | 3 |
| Where do vehicles block each other? | `blocked_by_section`, the `block` rows of the event log | 4 |
| What are the vehicles and the tools doing over time? | `--viz` files, Rerun replay | 5 |
| Why does a tool wait for material? | the starvation numbers of the `equipment` block | 6 |
| Are deadlocks found and handled? | `scripts/deadlock_stress.py`, `deadlock_forced` | 7 |
| Is a difference more than chance? | seeds, `ufast-aggregate`, `ufast-compare` | 8 |
| Does the production side agree with a simulator without vehicles? | `scripts/baseline_reference.py` | 9 |
| Does the code itself still behave as tested? | `pytest` | 10 |

The examples use the bundled SMT2020 high-volume dataset and the SMAT2022 layout with 100
vehicles; the numbers quoted are those of this one-day run (seed 0) and are there for orientation
only. The commands are written for an installed package; from a checkout without installation
use `PYTHONPATH=src python -m ufast.cosim.run` for `ufast-run`, and likewise
`ufast.cosim.run_fromto`, `ufast.cosim.analyze`, `ufast.cosim.aggregate` and
`ufast.cosim.compare`.

## 1. Do the inputs fit together?

Before the simulation starts, both runners compare the names in their inputs and print one line:

```
[U-FAST] consistency[production]: 105/105 families matched — OK
```

For `ufast-run` this is every tool family of the dataset, apart from its delay stations
(`STNFAMLOC` = `Delay`, which have no place on the rail by design), against the places of the
layout; for
`ufast-fromto` it is the equipment names of the demand table against the layout. A name without
a match is skipped with a warning, and the run goes on with a model that lacks it. Add `--strict`
while setting a model up: the run then stops with exit code 1 and the warning names what is
missing.

## 2. A short run and the first numbers

```bash
ufast-run dataset/HVLM dataset/SMAT2022.rail --days 1 --oht 100 --strict
ufast-analyze            # prints a report of the most recent result
```

One simulated day of the full fab takes well under a minute. The line `[U-FAST] results saved:`
names the result file; its fields are described in [output_files.md](output_files.md) §3. The
ones to read first:

| Field | What to look for |
|---|---|
| `production.transport_count`, `amhs.total_requested_jobs` | Transports were asked for at all. The second is larger: it also counts the moves that bring a lot to another machine of its tool group (`production.relocate_transport_count`, with `--relocate-move on`) |
| `production.skipped_transport` | Steps for which no transport was made because the tool group has no place on the rail. In the SMT2020 data these are the steps at the delay station (`Delay_32`), which the consistency line leaves out; 1,010 in the example. The number follows how many such steps the lots reach, so it differs a little from run to run and is lower when a small fleet slows the lots down (799 with 50 vehicles). To check it, look at the `process_start` rows of the event log with an empty `to_node`: all of them should belong to tool groups that are meant to be off the rail |
| `amhs.completion_rate`, `amhs.undelivered_end`, `amhs.pending_end` | Of the transports requested in the measurement window: the share delivered by the end of the run, the number not delivered, and how many of those had no vehicle yet. A fleet that keeps up has a rate near 1, `undelivered_end` of the size of the fleet at most (transports under way) and `pending_end` 0. A low rate or a large `pending_end` means requests pile up: the averages of the delivered transports then describe only part of the demand. A short window lowers the rate by itself, because the transports under way at the end weigh more |
| `amhs.total_requested_jobs` − `amhs.total_jobs` | The same count over the whole run. In a run without `--amhs-settling-days`: transports asked for and not delivered when the run ended (94 of 41,605 in the example: under way at that moment, see `amhs.oht_busy_end`). A difference that grows with the length of the run means the fleet does not keep up. With a settling period the difference also holds every transport requested before the measurement started, because `total_jobs` counts the measured ones only |
| `amhs.avg_oht_wait_s`, `amhs.avg_utilization`, `amhs.max_queue` | How long a transport waits for a vehicle, the share of the fleet that is busy, and the largest number of transports waiting at once. A run without warm-up starts with every lot in the fab asking at the same moment, so `max_queue` is large on the first day (836 in the example) |
| `amhs.avg_delivery_s`, `amhs.avg_free_flow_s`, `amhs.avg_congestion_factor` | The time from request to delivery; the time the same transports would take on an empty rail (driving and handling); and the time from assignment to delivery over that empty-rail time. The wait for a vehicle is in the first and not in the factor |
| `amhs.blocked_events`, `amhs.blocked_time_s` | How often and how long vehicles with a transport stood before a full section (queue model; 28,487 waits and 37,771 s in the example, most of the time from the first minutes of this run without warm-up, see section 4). The waits of idle vehicles that circulate are counted apart, in `amhs.cruise_blocked_events` and `amhs.cruise_blocked_time_s` |
| `amhs.deadlock_forced` | Vehicles let into a full section to break a circle of waiting vehicles. 0 in the example; a count above 0 is a sign of an overloaded rail, see section 7 |
| `equipment.transport_blocked_starvation_pct` | The share of tool starvation that falls into transport; see section 6 |
| `meta` | Every setting of the run, the vehicle included: check that the run was the one intended |

Change the fleet or the load and read the same fields again: a model that is set up correctly
answers in the expected direction. With more vehicles a transport waits less for a vehicle
(`avg_oht_wait_s`: 631 s with 50 vehicles, 13 s with 100, 7 s with 200 in the example) and
vehicles wait more often before a full section (`blocked_events`: 12,867, 28,487, 34,096); the
blocked time need not rise with it. Small differences between two single runs can be chance; see
section 8.

## 3. The sequence of events

```bash
ufast-run dataset/HVLM dataset/SMAT2022.rail --days 1 --oht 100 \
    --event-log --event-log-window 0.5 0.6
```

`--event-log` writes `<result>_events.csv`: one row per event of both layers, in the order the
simulation handled them (a transport is requested, a vehicle is assigned, blocks before a full
section, resumes, delivers; a lot is released, goes to its next step, starts on a machine; a
machine becomes free, breaks down). The window (here from day 0.5 to day 0.6) keeps the file
small: a whole day of this model is about 340,000 rows. The events and columns, and what to
expect when reading them, are in [output_files.md](output_files.md) §5. Recording does not change
the results.

The file is made to be filtered:

```python
import pandas as pd
ev = pd.read_csv("results/<run_id>/<name>_events.csv")

ev[ev.lot_idx == 2180]                  # the story of one lot
ev[ev.oht == "OHT_0013"]                # of one vehicle
ev[ev.machine == "Implant_132#928"]     # of one machine
ev[ev.section == 953]                   # of one place on the rail
```

A lot reads `next_step` → `request` → (`claim`) → `assign` → (`block` / `resume` …) → `deliver` →
`process_start`; when another machine of the tool group takes the lot, a `machine_hold` row and a
second transport come before `process_start`. Things to check on a new model: every `request` is
followed by a `deliver` of the same lot (except the transports cut by the ends of the window and
those under way when the run ends); no `process_start` of a lot lies between its `request`
and its `deliver`; the `from_node` and `to_node` of the transports are the places of the tools you
expect. `--event-log-sections` adds a row for every section a vehicle enters, so that each vehicle
can be followed along the rail.

## 4. Where do vehicles block each other?

The result JSON has the waits per section (queue model):

```python
import json
amhs = json.load(open("results/<run_id>/<name>.json"))["amhs"]
worst = sorted(amhs["blocked_time_by_section"].items(), key=lambda kv: -kv[1])[:10]
```

`blocked_time_by_section` and `blocked_by_section` give, for every section that vehicles with a
transport waited for, the summed waiting time and the number of waits. A few sections that carry
most of the waiting are the bottlenecks of the layout. Read them from a run with a settling period
(`--amhs-settling-days`, after which the counting starts): a run without warm-up, as the example,
begins with every lot asking for a vehicle at once, and 80% of its blocked time is from the first
half hour. Its three worst sections by time (722, 610, 628) have next to no waiting afterwards,
while the ranking by the number of waits (795, 953, 1032) is the one that stays. (The keys of the
two dictionaries are section names as text; in the event log pandas reads the `section` column as
numbers.) The event log shows the waits one by one: a `block` row names the full `section`, the
section the waiting vehicle stands in (`held_section`), and how many vehicles are in the section
and in its queue (`section_inflight`, `section_waiting`); the `resume` row gives the length of the
wait in `seconds`.

```python
blocks = ev[(ev.event == "block") & ev.lot.notna()]        # vehicles with a transport
blocks.groupby("section").size().sort_values(ascending=False).head(10)
waits = ev[ev.event.isin(["resume", "force"])]
waits.sort_values("seconds", ascending=False).head(10)     # the longest waits
```

The log also has the waits of idle vehicles that circulate (`--idle circulate`, the default):
these are the `block` rows without a lot, counted in `amhs.cruise_blocked_events`. With the
filter above, and a log of the whole measured run (no `--event-log-window`), the counts per
section are those of `blocked_by_section`; without the filter the ranking is another one, because
idle vehicles wait at other places.

A vehicle that waits for section S while standing in section H keeps H occupied, so the vehicles
that wait for H wait for it: following `held_section` → `section` from row to row shows a chain
of waiting vehicles.

## 5. Vehicles and tools over time

```bash
ufast-run dataset/HVLM dataset/SMAT2022.rail --days 1 --oht 100 --viz
```

`--viz` writes, next to the result ([output_files.md](output_files.md) §4 and §5):

| File | Use |
|---|---|
| `_trips.csv` | One row per transport: request, assignment and delivery time, empty and loaded driving time, the lot and its class, and the time the vehicle stood blocked |
| `_kpi_timeseries.csv` | Busy vehicles, transports waiting for a vehicle and deliveries over time: a queue that keeps growing shows here first |
| `_machines.csv` | The busy intervals of the tools, named by tool family (for a single machine use the `machine` column of the event log) |
| `_trajectories.json` | The transports of every vehicle and the busy intervals of the tool families, for replay |

With the `viz` extra installed (`pip install -e ".[viz]"`) the run opens the trajectory file in
the [Rerun](https://rerun.io) viewer, where the run can be played back and stopped at the time an
unexpected number or event-log row points to. The files are written without the extra as well.
The replay shows the vehicles on their transports: the legs that idle vehicles drive while
circulating are not recorded, so an idle vehicle is shown where it delivered last. To follow
every vehicle section by section, use `--event-log --event-log-sections`.
`python -m ufast.main_ui` starts the GUI, which animates a layout with a vehicle controller of
its own (constant speed of 1 m/s, sections that take so many vehicles that they practically never
fill), not with the model of the command-line runs; it is meant for looking at a layout, not for
measuring.

## 6. Why does a tool wait for material?

The `equipment` block of the result splits the time a tool stands idle between two lots into the
part that falls into the transport of the lot that ended the wait
(`transport_blocked_starvation_s`) and the rest (`upstream_starvation_s`). The split is computed
from the states recorded in the run itself; no second run with another transport model is
needed. The definition, and what the two parts do and do not mean, is in
[output_files.md](output_files.md) §3.1; note that with `--relocate-move on` (the default) the
moves that bring a waiting lot to another machine of its tool group are counted as starvation
and as its transport part. On a new model, check that the transport share
(`transport_blocked_starvation_pct`) falls with a larger fleet as long as transports wait for a
vehicle, and then stays about level, because the driving time remains (44.3% with 50 vehicles,
19.3% with 100, 19.1% with 200 in the example). `equipment.by_family` shows which tool groups
carry it.

## 7. Are deadlocks found and handled?

In the queue model a circle of vehicles can form in which each waits for a section that is full
of vehicles that wait as well. A check that runs every `--deadlock-check-interval` simulated
seconds (default 60) finds such a circle and lets one vehicle into its full section; every such
entry is counted in `amhs.deadlock_forced` and written to the event log as a `force` row.
With a fleet and a load that fit the layout the count is 0. To see the mechanism at work on a
model in which deadlocks do occur:

```bash
python scripts/deadlock_stress.py
```

It runs the bundled `case1` layout with its own demand and with twice that demand, with the check
switched off and at three intervals (24 logistics-only runs, about a minute), and writes one row
per run to `results/deadlock_stress/deadlock_stress.csv`. With the bundled demand no deadlock
forms and the check changes nothing. With twice the demand a run without the check comes to a
standstill: all 160 vehicles wait until the end, and 163 to 814 of the 2,841 transports are
delivered, depending on the seed. With the check, entries are forced and vehicles move again
after each check, so more transports are delivered (232 to 1,225, most with the shortest
interval), but the jam mostly stays and 158 to 160 vehicles still wait at the end. The check
keeps a run from freezing for good; it does not make an overloaded layout flow. A
`deadlock_forced` above 0 in a run of your own model therefore says that the rail is overloaded
at some place (section 4 shows where), not that the problem is solved. The script is described in
[scripts/README.md](../scripts/README.md).

## 8. Is a difference more than chance?

The same command with the same `--seed` gives the same result (the result files of two such runs
differ in `meta.wall_time_s` and `meta.run_id` only). Another seed gives another realisation of
the processing times, breakdowns and handling times, so two settings should be compared over
several seeds:

```bash
python scripts/run_sweep.py --out results/fleet_check --grid oht=100,150 \
    --fixed days=10 --seeds 6 --jobs 6
```

The script runs every setting with the seeds 0 … 5 (12 runs of ten days here, some tens of minutes
on six cores), then calls `ufast-aggregate` (mean, standard deviation and 95% confidence interval
of every KPI per setting) and `ufast-compare` (paired differences, t test, Wilcoxon signed-rank
test, Holm correction) on the folder. Both commands can be run on any folder of results; see
[output_files.md](output_files.md) §6 and [scripts/README.md](../scripts/README.md).

## 9. Does the production side agree with a simulator without vehicles?

U-FAST takes its production logic from PySCFabSim, which has no vehicles: a transport takes the
time the dataset gives it. With a fleet large enough that transport is not a bottleneck, the
production KPIs of U-FAST should therefore be close to those of PySCFabSim on the same dataset,
rule and length; a large gap points to the model, not to the fab.

```bash
python scripts/baseline_reference.py --out results/ref --simulators pysc \
    --dataset HVLM --days 60 --warmup-days 14 --seeds 6
```

writes PySCFabSim results in the layout of a U-FAST result. The matching U-FAST runs have the
same length and start measuring on the same day (six runs of 60 days with 200 vehicles take about
an hour on six cores; use fewer days for a first look):

```bash
python scripts/run_sweep.py --out results/ref_ufast --seeds 6 --jobs 6 \
    --fixed days=60 amhs-settling-days=14 oht=200
ufast-aggregate results/ref results/ref_ufast
```

`ufast-aggregate` puts the two groups side by side (mean and confidence interval of
`production.window.completed`, of the cycle times and of the on-time rates by lot class).
`python scripts/make_paper_figures.py --out figs --validation results/ref_ufast results/ref`
draws the comparison, prints the difference of every KPI with its p value and writes them to
`figs/figures_summary.json` (Welch's t test: the runs of two simulators are not paired by seed,
so `ufast-compare` is not the tool here; the script needs matplotlib, which comes with
`pip install -e ".[viz]"`). PySCFabSim is an external checkout and is not
part of this repository; see "Baseline simulators" in [scripts/README.md](../scripts/README.md).

## 10. Does the code still behave as tested?

```bash
python -m pytest tests/ -q
```

runs the test suite in a few minutes ([tests/README.md](../tests/README.md) lists what each file
checks). After a change to the code or to a strategy file, the tests closest to the behaviour of
a model are:

| Test file | What it checks |
|---|---|
| `test_cosim_sync.py` | The production layer and the AMHS layer stay in step: events of both come off one queue in time order, and a lot is not processed before it is delivered |
| `test_event_log.py` | Every transport reads request → assign → deliver with one vehicle; recording does not change the results |
| `test_queue_model.py`, `test_deadlock_check.py` | Section capacity, first-in-first-out entry, waking of waiting vehicles, deadlock detection and forced entry |
| `test_ufast_smoke.py` | A zero-day co-simulation on the bundled dataset and layout |
