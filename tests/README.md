# tests — pytest suite

## Role

A lightweight regression test suite (about 265 cases, about 55 seconds) that protects the core KPI
calculations, the result-saving conventions, the input parsers and the behaviour of the queue
(blocking) model. Instead of heavy simulations it is designed to run quickly with
`SimpleNamespace` dummy objects and zero-day or very short (under an hour) runs.
GitHub Actions (`.github/workflows/tests.yml`) runs it on every push/PR on the ubuntu·macOS ×
Python 3.10·3.13 matrix.

## Files

| File | What it verifies |
|---|---|
| `test_equipment_kpi.py` | Measurement-window semantics of `common/equipment_kpi` — clipping of starvation at measurement_start, union of breakdown+PM, separation of censored (unfinished) starvation, the `run_to` upper bound |
| `test_logistics_kpi.py` | OHT time allocation of `SimulationLogger` — idempotence of repeated `finalize_oht_times` calls after state transitions, idle/assigned/loaded allocation and utilisation calculation |
| `test_result_paths.py` | File-name and directory conventions of `cosim/results` — grouping under `results/<run_id>/`, the `HVLM_60d_100oht_a0.05_fifo_fifo_sl_s0.json` format, preservation of `meta.run_id` |
| `test_ufast_smoke.py` | (1) `requirements.txt` is UTF-8 and includes numpy/scipy (2) `run_ufast` zero-day smoke run — machine loading, comparison table output (3) `strategy_loader` return-value normalisation |
| `test_queue_model.py` | Capacity-constrained queue model — section capacity calculation, FIFO entry blocking/wake-up, wait-for cycle deadlock detection (victim independent of `PYTHONHASHSEED`) and forced-entry accounting |
| `test_idle_circulation.py` | Idle circulation — the outer ring is found from coordinates and links only (one-way loop round the whole layout, no inner rails or dead-end branches, none when the outermost rails are not a one-way loop); every circulation leg starts where the vehicle is and follows the ring's own rails, also where a shorter route would cut through the fab; circulating vehicles wait for room like any other vehicle and no more of them circulate than the ring may hold; a circulating vehicle takes a job and returns to the ring; the runners circulate by default and park with a notice on a layout without a ring |
| `test_dispatching.py` | Production dispatching rules — `edd`, `spt`, `lpt` order lots by due date and by the processing time of the waiting step, behind the leading criteria shared with `fifo` and `cr` (minimum-run setup, queue-time flag, setup time, priority class); the sort keys of the earlier rules are unchanged; single-lot and batch selection at a tool; rule files (`priority_key` as function, lambda, factory, variable, class or pickle; the bundled example; files with errors or without a rule; a rule returning `None`); `run_ufast` gives a different run per rule, the same run for a rule file as for the built-in rule it copies, and stops on an unknown rule or an unloadable file |
| `test_load_factor.py` | `--load-factor` — the interval between releases of every order is divided by the factor, lots in the fab at the start and the release-to-due-date allowance are unchanged, the default leaves the release times of the dataset exactly as they are, values that are not positive numbers or too small for a finite release interval are rejected, the command line hands the factor to the run, `run_ufast` records the factor in `meta` and in the result name |
| `test_lot_class_kpis.py` | Transport KPIs per lot class — the class is read from the lot name (`Lot_*`, `HotLot_*`, `SuperHotLot_*`); a wait for room in a section is booked on the transport that waited (for a circulating vehicle: on the job it was given); the classes add up to the totals of the run, with parked and with circulating idle vehicles; `_trips.csv` names the lot, its class and its wait; from-to jobs have no class |
| `test_cosim_sync.py` | Synchronisation of the production layer and the AMHS layer — a short co-simulation is watched from the outside (requests, deliveries, dispatch decisions, processing starts, every event taken off the queue), with the relocation move on and off and with a static warm-up: the events of both layers come off one queue in time order and none is scheduled in the past; a transport is requested and delivered at the time on the clock, once; a lot on its way is not offered to a machine; processing starts only once the lot is at the machine; a transport starts where the lot is; the transport time of a lot is the time of its transports |
| `test_compare.py` | Statistics over replicated runs — `ufast-aggregate`: the 95% confidence interval is the t interval of the mean (none below two runs), is written to `aggregate.{json,csv}` with `n`, the runs that have the KPI; runs of one experiment are one group wherever they were run (input files count by name, with a note when files of one name came from different folders; what a run counts is a result, not a setting); the groups are labelled by the settings they differ in. `ufast-compare`: Holm correction and its family size; paired t / Wilcoxon signed-rank for groups with the same seeds, Welch t / Mann-Whitney U otherwise or with `--unpaired`; the rank tests are exact (checked by counting, ties and zero differences included, values equal but for rounding tied) and approximate beyond 50 runs; groups without spread or with one run; TOST equivalence with a relative margin, also for identical runs; every group against the baseline, Friedman or Kruskal-Wallis over all groups (none where a group has too few runs), seeds lined up whatever the file order; comparison within each combination of the other settings, in numeric order, dotted setting names, a block of settings refused; `--ignore` (note when the groups, the pairs or the shares differ in an ignored setting; pooling keeps the seed as the unit and needs the same runs in every seed); the baseline is the same in every comparison; number groups; runs, seeds or groups without a KPI are left out and named; what cannot be compared is refused; from-to results; the command: table, console lines, where the tables of both commands go, a table that cannot be written |
| `test_assign.py` | `AMHSExecutor._assign` leg concatenation — an empty leg that ends in the section next to the pickup section is joined to the loaded leg (both legs travelled, pickup at the empty leg's last section); case1 short run has no 0 s delivery between different nodes |
| `test_fromto.py` | `common/fromto_parser` — interpretation of the 3rd column as an hourly rate, fixed-interval event generation at `3600/rate`, cycling of rates over time periods; `run_fromto` 1-hour smoke run (case1, blocking engine, mode/engine/vehicle/blocking keys in the result JSON); identical result JSON for the same seed under `PYTHONHASHSEED` 0/1/2 |
| `test_vehicle_spec.py` | `cosim/vehicle` — default file = SMAT2022 OHTV0, CSV↔JSON agreement, flag overrides and unit conversion (m/s→mm/s), partial user JSON, meta and kinematics conversion |
| `test_consistency.py` | `common/consistency` — FromTo equipment names ↔ `.rail` EQ list, dataset tool family ↔ rail destination consistency checks and `--strict` behaviour |

## Running

```bash
python -m pytest tests/ -q
```

`test_ufast_smoke.py` uses the real `dataset/HVLM` + `dataset/SMAT2022.rail` data, so a broken
dataset/.rail format is caught here first. The routing/AMHS logic itself is verified separately by
`scripts/verify_fast_route.py`.
