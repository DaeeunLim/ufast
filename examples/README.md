# examples/ — custom strategy plugin examples

## Role

**Six reference implementations** of user-written strategy plugins: four for the logistics
slots, one for the production dispatching rule and one for the choice of the machine a lot is
transported to. Each file states in
its docstring the minimal convention per kind recognised by `common/strategy_loader.py` (method
name, arguments, return format, fallback condition) and provides a working example. Every logistics
example falls back to the default strategy when it returns `None` (or an empty list / a negative
value / raises an exception); the dispatching rule has no fall-back, and the machine selection
rule falls back to the built-in mode only when it returns `None`. Copying and modifying these files is the standard workflow for trying out a
new assignment/routing algorithm.

## Files

| File | Convention (kind) | Example content |
|---|---|---|
| `custom_assignment_example.py` | `AssignmentStrategy.select(target_section_id, idle_ohts, route_manager, bridge, vehicle_controller)` — assignment | OHT in the same section first → OHT with the lowest `bridge.estimate_section_route_cost()` → smallest section-id difference |
| `custom_routing_example.py` | `RoutingStrategy.get_route(from_sec_id, to_sec_id, vehicle_controller)` — routing | BFS section route search over `next_sections` |
| `custom_idle_positioning_example.py` | `IdlePositioningStrategy.plan_reposition(oht, current_time, current_node, ...)` — idle repositioning (called only with `--idle on`) | 1-hop move to the least congested adjacent section that has a free buffer |
| `custom_dispatching_example.py` | `priority_key(lot, time)` — production dispatching rule (`ufast-run --custom-dispatcher`) | Minimum slack: the lot with the least time to its due date after the processing time still to come goes first |
| `custom_machine_selection_example.py` | `MachineSelectionStrategy.select_machine(lot, candidates, current_node, instance)` — destination machine of a lot (`ufast-run --custom-machine-selection`) | The free machine with the shortest driving time, whether it needs a setup or not; `None` (built-in mode) when no candidate is free or the lot has no position yet (just released) |
| `custom_routing_cost_example.py` | `compute_cost(move_time, raw_penalty, effective_penalty, section, from_node, to_node, default_cost, context)` — edge cost (called with keyword arguments) | Default formula with a 1.15x weight on CURVE plus an extra penalty for highly congested nodes |

## Usage context

- Put your own strategy in the `strategies/` folder and pass only the file name
  (`strategies/README.md`). When a strategy file is specified in the GUI settings or on the CLI
  (`--custom-assignment` / `--custom-routing` / `--custom-idle` / `--custom-routing-cost`),
  `strategy_loader.load_strategy()` loads it and `control/controllers.py`·`cosim/amhs.py` call it
  during the run.
- A dispatching rule file (`--custom-dispatcher`, `ufast-run` only) is loaded by
  `production/dispatching/dispatcher.load_custom_dispatcher()` and replaces `--dispatcher`.
- A machine selection file (`--custom-machine-selection`, `ufast-run` only) is loaded by
  `strategy_loader.load_strategy()` and called by `cosim/instance.py` for every lot that is ready
  for its next step; `--machine-selection` chooses when it returns `None`.
- Note: when a custom routing_cost function is set, the C-accelerated path-search engine
  (`route/fast_pathfinder`) is disabled and the pure-Python path is used — a slower run during
  strategy experiments is expected.
