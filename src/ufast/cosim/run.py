"""
run.py — co-simulation runner.

Runs the integrated production (PySCFabSim) + logistics (U-FAST AMHS) simulation.

Usage (from the repository root):
  python3 -m ufast.cosim.run [dataset_dir] [rail_file] [--days N] [--oht N] [--seed N]
Defaults: dataset/HVLM, dataset/SMAT2022.rail, days=1, oht=200, seed=0
"""
from __future__ import annotations
import os
import re
import statistics
import sys
import time
from typing import Optional

# Support running the file directly (python src/ufast/cosim/run.py) — add src to sys.path
_SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from ufast.paths import DATASET_DIR
from ufast.production.read import read_all
from ufast.production.plugins.cost_plugin import CostPlugin
from ufast.production.dispatching.dispatcher import dispatcher_map, load_custom_dispatcher
from ufast.production.greedy import get_lots_to_dispatch_by_machine
from ufast.production.randomizer import Randomizer
from ufast.route import RouteManager, SectionNodeBridge
from ufast.cosim.idle_circulation import outer_ring
from ufast.route.logistics_logger import get_logistics_logger
from ufast.cosim.instance import UFastInstance
from ufast.production.file_instance import check_load_factor
from ufast.cosim.amhs import (AMHSExecutor, add_deadlock_check_arg,
                              check_deadlock_interval)
from ufast.cosim.equipment_mapping import infer_layout_dir, load_machine_equipment
from ufast.cosim.results import (claim_result_run_id, new_result_run_id, resolve_results_dir,
                                 add_results_dir_arg)
from ufast.cosim.event_log import (EventLogPlugin, add_event_log_args, check_event_log_args,
                                   check_window, open_event_log)
from ufast.cosim.warmup import WarmupPolicy
from ufast.cosim.vehicle import VehicleSpec, load_vehicle_spec, add_vehicle_args, spec_from_args


def _inject_custom_strategies(amhs, rm, bridge, *, routing='', assignment='',
                              idle_positioning='', routing_cost='', tag='U-FAST'):
    """Load user strategy files (.py/.pkl) and inject them into the AMHS/route layers.

    routing / assignment / idle_positioning go into AMHSExecutor hooks; routing_cost
    becomes the pathfinder edge-cost function of RouteManager (when set, the
    C-accelerated path search is disabled and falls back to the pure-Python path —
    slower by design). Returns the actually applied {kind: file name} (for the
    result meta).
    """
    used = {}
    if not (routing or assignment or idle_positioning or routing_cost):
        return used
    from ufast.common.strategy_loader import load_strategy, StrategyLoadError
    kwargs = {}
    for kind, path in (('routing', routing), ('assignment', assignment),
                       ('idle_positioning', idle_positioning),
                       ('routing_cost', routing_cost)):
        if not path:
            continue
        try:
            obj = load_strategy(path, kind)
        except StrategyLoadError as e:
            print(f"[{tag}] ⚠️  failed to load custom {kind} ({path}): {e}")
            continue
        if kind == 'routing_cost':
            rm.set_custom_cost_function(obj)
            amhs._route_cache.clear()
            bridge.clear_route_cost_cache()
        else:
            kwargs[kind] = obj
        used[kind] = os.path.basename(path)
        print(f"[{tag}] custom {kind}: {os.path.basename(path)}")
    if kwargs:
        amhs.set_custom_strategies(**kwargs)
    return used


def _production_rule(dispatcher: str, custom_dispatcher_path: str = ''):
    """(name for the results, rule function, file name of a custom rule or '')."""
    if custom_dispatcher_path:
        rule = load_custom_dispatcher(custom_dispatcher_path)
        file_name = os.path.basename(custom_dispatcher_path)
        # the name goes into the result file name: letters, digits, '_' and '-' only
        stem = re.sub(r'[^\w-]+', '-', os.path.splitext(file_name)[0])
        return f'custom-{stem}', rule, file_name
    if dispatcher not in dispatcher_map:
        raise ValueError(f"unknown dispatcher {dispatcher!r}: expected one of "
                         f"{', '.join(dispatcher_map)}")
    return dispatcher, dispatcher_map[dispatcher], ''


def _machine_selection_strategy(path: str = ''):
    """(strategy object or None, file name or '') of --custom-machine-selection.

    A file that cannot be loaded, or that holds no rule, stops the run: no silent
    fall-back to --machine-selection.
    """
    if not path:
        return None, ''
    from ufast.common.strategy_loader import load_strategy, StrategyLoadError
    try:
        rule = load_strategy(path, 'machine_selection')
        if not (callable(getattr(rule, 'select_machine', None)) or callable(rule)):
            raise StrategyLoadError(
                f"{path}: a machine selection file defines select_machine(lot, candidates, "
                "current_node, instance), or a factory, a variable or a class that gives "
                "an object with such a method")
        return rule, os.path.basename(path)
    except StrategyLoadError as e:
        e.option = '--custom-machine-selection'
        raise
    except Exception as e:      # syntax or import error in the file, broken pickle, ...
        err = StrategyLoadError(f"{path}: {type(e).__name__}: {e}")
        err.option = '--custom-machine-selection'
        raise err from e


def run_ufast(dataset_dir: str, rail_file: str, days: int = 1,
              num_oht: int = 200, dispatcher: str = 'fifo', seed: int = 0,
              vehicle_spec: VehicleSpec = None, congestion_alpha: float = 0.05,
              viz: bool = False, amhs_strategy: str = 'fifo',
              congestion_model: str = 'queue',
              idle_positioning: str = 'circulate',
              routing_model: str = 'off',
              custom_routing_path: str = '',
              custom_assignment_path: str = '',
              custom_idle_path: str = '',
              custom_routing_cost_path: str = '',
              machine_selection: str = 'exact',
              static_warmup_days: float = 0.0,
              amhs_settling_days: float = 0.0,
              handling: bool = True,
              relocate_move: bool = True,
              strict: bool = False,
              custom_dispatcher_path: str = '',
              load_factor: float = 1.0,
              event_log: bool = False,
              event_log_window=None,
              event_log_sections: bool = False,
              deadlock_check_interval_s: Optional[float] = None,
              results_dir: Optional[str] = None,
              custom_machine_selection_path: str = ''):
    """The results go to <results_dir>/<run_id>/; results_dir = None is results/ of the
    repository (ufast.cosim.results.DEFAULT_RESULTS_DIR).
    event_log writes <result>_events.csv (see ufast.cosim.event_log);
    event_log_window = (start, end) in days limits it to a part of the run and
    event_log_sections adds every section entry.
    deadlock_check_interval_s (queue congestion model): seconds between two deadlock
    checks while a vehicle waits; 0 = no check, None = AMHSExecutor.DEADLOCK_CHECK_INTERVAL_S."""
    started = new_result_run_id()       # the folder of the run is made when it is first used
    run_id = None
    results_dir = resolve_results_dir(results_dir)
    load_factor = check_load_factor(load_factor)
    deadlock_check_interval_s = check_deadlock_interval(
        AMHSExecutor.DEADLOCK_CHECK_INTERVAL_S if deadlock_check_interval_s is None
        else deadlock_check_interval_s)
    if event_log_window is not None:
        start_day, end_day = check_window(event_log_window, days, 'days')
        event_log_window = (start_day * 86400.0, end_day * 86400.0)
    # a rule file that cannot be loaded stops the run: no silent fall-back to --dispatcher
    dispatcher, disp, custom_dispatcher = _production_rule(dispatcher, custom_dispatcher_path)
    machine_strategy, custom_machine_selection = _machine_selection_strategy(
        custom_machine_selection_path)
    Randomizer().random.seed(seed)
    run_to = 3600 * 24 * days
    warmup_policy = WarmupPolicy(static_warmup_days, amhs_settling_days)
    if vehicle_spec is None:
        vehicle_spec = load_vehicle_spec()

    print(f"[U-FAST] dataset={dataset_dir}")
    print(f"[U-FAST] rail={rail_file} | days={days} | OHT={num_oht} | dispatcher={dispatcher}"
          + (f" | load factor={load_factor:g}" if load_factor != 1.0 else ""))

    files = read_all(dataset_dir)

    # ── AMHS layer ──
    rm = RouteManager()
    rm.load_from_rail(rail_file)
    machine_equipment = load_machine_equipment(infer_layout_dir(rail_file), rm.network)

    # ── Input consistency: dataset families ↔ rail destinations ──
    # Transports of unresolved families are silently skipped as skipped_transport,
    # so check up front.
    # STNFAMLOC='Delay' is a virtual station without physical equipment — not a rail-mapping target.
    from ufast.common.consistency import check_production_families
    families = {d['STNFAM'] for d in files['tool.txt.1l']
                if d.get('STNFAMLOC') != 'Delay'}
    report = check_production_families(families, rm.network.eq_to_node,
                                       machine_equipment)
    print(f"[U-FAST] {report.summary()}")
    if not report.ok:
        print("[U-FAST] ⚠️  transports of the families above will be skipped during the run "
              "(counted as skipped_transport in the results). Use --strict to abort instead.")
    if strict:
        report.raise_if_invalid()
    # Routing is distance-based (line=curve=1 → move_in_time=distance) — same as
    # LogiFabSim's length-shortest path. Travel times are computed separately by the
    # acceleration/deceleration kinematics.
    rm.initialize(line_speed=1.0, curve_speed=1.0)
    # U-FAST novelty — section-level routing. ufast also runs on top of
    # SectionNodeBridge, just like fromto mode. With ds=None the entry/exit inference
    # falls back to node_list[0]/[-1], which does not affect ufast routing accuracy.
    bridge = SectionNodeBridge(rm)
    bridge.build_mapping()
    # Performance optimization: under static ufast routing the result of estimate_section_route_cost
    # does not change (no dynamic traffic_penalty variation), so caching is safe and
    # essential. Compresses the dispatcher cost of the nearest/congestion strategies
    # to single-digit ms.
    # Under static routing (routing_model != 'dynamic') the free-flow route
    # is immutable, so the section route cache is made permanent (TTL=∞) to remove
    # repeated Dijkstra runs. Dynamic routing changes routes with congestion, so it
    # keeps the existing TTL (5 s) plus clear_route_cost_cache() invalidation on
    # section changes. The congestion→transport-time effect is applied separately by
    # _congestion_multiplier while moving, so it is independent of route caching
    # (core model unaffected).
    _route_cache_ttl = 5.0 if routing_model == 'dynamic' else float('inf')
    bridge.enable_route_cost_cache(True, ttl=_route_cache_ttl)
    # ufast runs on the production time scale (days), so the dispatcher is called tens
    # of thousands to hundreds of thousands of times. logistics_logger is for legacy
    # analysis, so it is disabled in ufast.
    get_logistics_logger().enabled = False

    # Idle OHTs circulate by default on the outermost rails of the layout. Where those
    # rails do not form a one-way loop, idle OHTs stay parked.
    circulation_ring = None
    if idle_positioning == 'circulate':
        circulation_ring = outer_ring(rm.network)
        if circulation_ring is None:
            print("[U-FAST] Idle circulation: the outermost rails of this layout do not "
                  "form a one-way loop, so idle OHTs stay parked (--idle off)")
            idle_positioning = 'off'

    nodes = list(rm.network.nodes.keys())
    kin = vehicle_spec.kinematics()
    amhs = AMHSExecutor(rm, kin, num_oht, nodes,
                        bridge=bridge,
                        congestion_alpha=congestion_alpha,
                        record_trajectory=viz,
                        dispatch_strategy=amhs_strategy,
                        congestion_model=congestion_model,
                        idle_positioning=idle_positioning,
                        routing_model=routing_model,
                        oht_footprint_mm=vehicle_spec.footprint_mm,
                        line_speed_mm_s=vehicle_spec.line_speed_mm_s,
                        curve_speed_mm_s=vehicle_spec.curve_speed_mm_s,
                        circulation_ring=circulation_ring,
                        deadlock_check_interval_s=deadlock_check_interval_s)
    amhs.measurement_start_time = warmup_policy.measurement_start_s
    if handling:
        amhs.set_handling_time(vehicle_spec.load_time_s,
                               vehicle_spec.unload_time_s, seed=seed)
    print(f"[U-FAST] rail: nodes {len(nodes)} / links {rm.network.link_count} / "
          f"family {len(rm.network.eq_to_node)} / sections {len(bridge.section_to_nodes)}")
    print(f"[U-FAST] vehicle: {vehicle_spec.describe()}")
    print(f"[U-FAST] AMHS dispatch strategy: {amhs_strategy} (section-aware)")
    if congestion_model == 'queue':
        caps = amhs.section_capacity.values()
        print(f"[U-FAST] congestion model: queue (blocking) — footprint "
              f"{amhs.oht_footprint_mm:.0f}mm, section capacity "
              f"min {min(caps)} / max {max(caps)} (α unused)")
        print("[U-FAST] deadlock check: " + (
            f"every {amhs.deadlock_check_interval_s:g} s while a vehicle waits"
            if amhs.deadlock_check_interval_s else "off (a deadlock is not resolved)"))
    else:
        print(f"[U-FAST] congestion model: {congestion_model} (α={congestion_alpha})")
    print(f"[U-FAST] Idle positioning: {idle_positioning}" + (
        f" (outer ring of {len(circulation_ring)} nodes, up to "
        f"{amhs.circulation_limit()} OHTs circulate at once)"
        if circulation_ring else ""))
    print(f"[U-FAST] OHT handling time: " + (
        f"load U{vehicle_spec.load_time_s} s, unload U{vehicle_spec.unload_time_s} s"
        if handling else "off"))
    print(f"[U-FAST] Relocation move: {'on' if relocate_move else 'off'}")
    print(f"[U-FAST] Routing model: {routing_model}")
    if warmup_policy.measurement_start_s:
        print(f"[U-FAST] Warm-up: static {warmup_policy.static_warmup_days}d, "
              f"AMHS settling {warmup_policy.amhs_settling_days}d, "
              f"KPI from {warmup_policy.measurement_start_days}d")

    # Custom strategy plugins (optional). Loaded and injected when a path is non-empty.
    custom_used = _inject_custom_strategies(
        amhs, rm, bridge, routing=custom_routing_path,
        assignment=custom_assignment_path, idle_positioning=custom_idle_path,
        routing_cost=custom_routing_cost_path, tag='U-FAST')
    if custom_idle_path and idle_positioning != 'on':
        print("[U-FAST] --custom-idle is called only with --idle on; with --idle "
              f"{idle_positioning} the file is loaded but not used")

    # ── Production layer + seam ──
    # Plugins: CostPlugin (KPI) + machine activity recording (when viz)
    plugins = [CostPlugin()]
    if event_log:
        run_id = claim_result_run_id(results_dir, started)
        amhs.event_log = open_event_log(results_dir, run_id,
                                        event_log_window, event_log_sections)
        plugins.append(EventLogPlugin(amhs.event_log))
    machine_plugin = None
    if viz:
        from ufast.cosim.machine_activity import MachineActivityPlugin
        machine_plugin = MachineActivityPlugin()
        plugins.append(machine_plugin)
    # from here on a run that stops with an error leaves its events in events.partial.csv
    try:
        instance = UFastInstance(files, run_to, True, plugins, rm, amhs,
                                 machine_equipment=machine_equipment,
                                 machine_selection=machine_selection,
                                 warmup_policy=warmup_policy,
                                 relocate_move=relocate_move,
                                 load_factor=load_factor,
                                 machine_selection_strategy=machine_strategy)
        # Schedule the first idle reposition tick (no-op unless idle_positioning='on').
        amhs.schedule_first_reposition(0.0)
        amhs.schedule_circulation_start(warmup_policy.static_warmup_s)
        if custom_dispatcher:
            custom_used['dispatching'] = custom_dispatcher
            print(f"[U-FAST] custom dispatching: {custom_dispatcher} (used instead of --dispatcher)")
        if custom_machine_selection:
            custom_used['machine_selection'] = custom_machine_selection
            print(f"[U-FAST] custom machine selection: {custom_machine_selection} "
                  f"(--machine-selection {machine_selection} chooses when it returns None)")
        print(f"[U-FAST] production: machines {len(instance.machines)} / lots {len(instance.dispatchable_lots)}")

        # ── Integrated loop ──
        t0 = time.time()
        steps = 0
        while not instance.done:
            done = instance.next_decision_point()
            if done or instance.current_time > run_to:
                break
            machine, lots = get_lots_to_dispatch_by_machine(instance, disp)
            if lots is None:
                instance.usable_machines.remove(machine)
            else:
                instance.dispatch(machine, lots)
            steps += 1
    finally:
        if amhs.event_log is not None:
            amhs.event_log.close()
    instance.finalize()
    elapsed = time.time() - t0
    if custom_machine_selection:
        print(f"[U-FAST] custom machine selection: {instance.custom_machine_selected} "
              f"destinations chosen by {custom_machine_selection}, "
              f"{instance.custom_machine_fallback} by --machine-selection {machine_selection}")

    # ── Save results + print analysis ──
    from ufast.cosim.results import (collect_results, save_results, auto_result_path,
                                     save_csv_exports)
    from ufast.cosim.analyze import analyze_one
    if run_id is None:
        run_id = claim_result_run_id(results_dir, started)
    meta = {
        'mode': 'production',
        'run_id': run_id,
        'dataset_dir': dataset_dir,
        'rail_file': rail_file,
        'dataset_short': os.path.basename(os.path.normpath(dataset_dir)),
        'rail_short': os.path.basename(rail_file),
        'days': days,
        'num_oht': num_oht,
        'alpha': congestion_alpha,
        'seed': seed,
        'dispatcher': dispatcher,
        'load_factor': load_factor,
        'amhs_strategy': amhs_strategy,
        'congestion_model': congestion_model,
        'deadlock_check_interval_s': deadlock_check_interval_s,
        'idle_positioning': idle_positioning,
        'routing_model': routing_model,
        'machine_selection': machine_selection,
        'handling': 'on' if handling else 'off',
        'relocate_move': 'on' if relocate_move else 'off',
        'custom_strategies': custom_used,
        **warmup_policy.as_meta(),
        'vehicle': vehicle_spec.as_meta(),
        'wall_time_s': elapsed,
        'sim_time_days': instance.current_time_days,
        'dispatch_steps': steps,
    }
    results = collect_results(instance, amhs, meta)
    out_path = save_results(results, auto_result_path(results_dir, meta))
    # Also export the 4 CSVs (skipped automatically when there is no data)
    csv_paths = save_csv_exports(
        out_path,
        trip_log=amhs.trip_log,
        kpi_snapshots=amhs.kpi_snapshots,
        done_lots=instance.done_lots,
        machine_activities=(machine_plugin.activities if machine_plugin else None))
    print(f"\n[U-FAST] results saved: {out_path}")
    if amhs.event_log is not None:
        events_path = amhs.event_log.close(out_path[:-len('.json')] + '_events.csv')
        print(f"[U-FAST] event log: {os.path.basename(events_path)} "
              f"{amhs.event_log.count('days')}")
    if csv_paths:
        print(f"[U-FAST] CSV export: {len(csv_paths)} files — "
              f"{', '.join(os.path.basename(p) for p in csv_paths)}")
    analyze_one(out_path)

    # ── Visualisation (layout + OHT trajectories + machine activity replay) ──
    if viz:
        traj_path = out_path[:-len('.json')] + '_trajectories.json'
        try:
            from ufast.viz.trajectory import TrajectoryLog
            activities = machine_plugin.activities if machine_plugin else []
            # machines per family — used by the replay for the load-ratio colour gradient
            family_sizes = {fam: len(ms) for fam, ms in instance.family_machines.items()}
            traj_log = TrajectoryLog.from_amhs_log(
                amhs.trip_log, amhs.initial_positions,
                machine_activities=activities,
                family_sizes=family_sizes,
                kpi_snapshots=amhs.kpi_snapshots,
                oht_total=len(amhs.ohts),
            )
            traj_log.save(traj_path)
            print(f"\n[U-FAST] trajectories saved: {traj_path} "
                  f"(trip {len(traj_log.trips):,}, "
                  f"machine activities {len(activities):,}, "
                  f"family {len(family_sizes)})")

            from ufast.viz.rerun_replay import show_run
            print("[U-FAST] starting Rerun visualisation...")
            show_run(rail_file, traj_path)
        except Exception as e:
            print(f"[U-FAST] ⚠️  visualisation failed: {e}")

    # traj_path: the saved path when viz=True, otherwise an empty string
    saved_traj = traj_path if viz else ''
    return instance, amhs, saved_traj


def _load_factor_arg(text: str) -> float:
    import argparse
    try:
        return check_load_factor(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a positive number, not {text!r}")


def _build_arg_parser():
    """CLI argument definition — organised with argparse for the SoftwareX release (provides --help)."""
    import argparse
    p = argparse.ArgumentParser(
        prog='ufast-run',
        description='U-FAST — integrated production (PySCFabSim fork) + '
                    'AMHS logistics simulation.',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument('dataset', nargs='?',
                   default=os.path.join(DATASET_DIR, 'HVLM'),
                   help='SMT2020-format production dataset folder')
    p.add_argument('rail', nargs='?',
                   default=os.path.join(DATASET_DIR, 'SMAT2022.rail'),
                   help='.rail layout file')

    g = p.add_argument_group('simulation')
    g.add_argument('--days', type=int, default=1, help='simulated days')
    g.add_argument('--oht', type=int, default=200, help='OHT fleet size')
    g.add_argument('--seed', type=int, default=0, help='random seed')
    g.add_argument('--dispatcher', choices=tuple(dispatcher_map),
                   default='fifo',
                   help='production lot-dispatch rule: fifo (longest waiting), cr '
                        '(critical ratio), random, edd (earliest due date), spt / lpt '
                        '(shortest / longest processing time of the waiting step)')
    g.add_argument('--load-factor', type=_load_factor_arg, default=1.0, metavar='F',
                   help='release rate of new lots relative to the dataset: the interval '
                        'between releases is divided by F (1.2 = 20%% more lots per day); '
                        'lots in the fab at the start are not changed')
    g.add_argument('--static-warmup-days', type=float, default=0.0,
                   help='static-transport warm-up period before co-simulation')
    g.add_argument('--amhs-settling-days', type=float, default=0.0,
                   help='exclude this initial period from AMHS KPIs')

    g = p.add_argument_group('logistics (AMHS)')
    g.add_argument('--strategy',
                   choices=('fifo', 'nearest', 'same_section', 'congestion'),
                   default='fifo', help='OHT assignment strategy')
    g.add_argument('--congestion',
                   choices=('off', 'global_tip', 'section_local', 'queue'),
                   default='queue',
                   help='congestion model. Default queue = capacity-'
                        'constrained blocking with FIFO section buffers and '
                        'a periodic deadlock check (alpha unused). Delay-based '
                        'alternatives: section_local (occupancy-scaled '
                        'traversal times), global_tip (fab-wide delay '
                        'factor of LogiFabSim), off (free-flow)')
    g.add_argument('--alpha', type=float, default=0.05,
                   help='congestion factor alpha')
    add_deadlock_check_arg(g)
    g.add_argument('--idle', choices=('off', 'on', 'circulate'), default='circulate',
                   help='idle-vehicle positioning: circulate keeps idle OHTs driving '
                        'round the outermost rails of the layout, occupying the rail '
                        '(with the queue congestion model at most half of the places '
                        'on those rails; further idle OHTs park); off parks them where '
                        'they delivered; on moves them one section at a time towards '
                        'less occupied sections')
    g.add_argument('--routing', choices=('off', 'dynamic'), default='off',
                   help='congestion-reactive rerouting')
    g.add_argument('--machine-selection', choices=('exact', 'nearest'),
                   default='exact',
                   help='machine-to-equipment resolution for transport targets')
    g.add_argument('--relocate-move', choices=('off', 'on'), default='on',
                   help='when a family machine at another node takes a delivered '
                        'lot, hold the machine and move the lot there by OHT '
                        'before processing (off: the move takes no time)')

    g = p.add_argument_group('custom strategies (.py / .pkl plugin files; a bare '
                             'file name is also looked up in strategies/)')
    g.add_argument('--custom-routing', metavar='PATH', default='',
                   help='custom routing strategy file')
    g.add_argument('--custom-assignment', metavar='PATH', default='',
                   help='custom OHT assignment strategy file')
    g.add_argument('--custom-idle', metavar='PATH', default='',
                   help='custom idle-positioning strategy file')
    g.add_argument('--custom-routing-cost', metavar='PATH', default='',
                   help='custom edge-cost function for route search '
                        '(disables the C-accelerated pathfinder)')
    g.add_argument('--custom-dispatcher', metavar='PATH', default='',
                   help='custom production lot-dispatch rule file (used instead '
                        'of --dispatcher)')
    g.add_argument('--custom-machine-selection', metavar='PATH', default='',
                   help='custom rule file for the machine a lot is transported to '
                        '(--machine-selection chooses when the rule returns None)')

    add_vehicle_args(p)

    g = p.add_argument_group('output')
    g.add_argument('--viz', action='store_true',
                   help='record trajectories and open the Rerun viewer')
    add_results_dir_arg(g)
    add_event_log_args(p, 'days')

    p.add_argument('--strict', action='store_true',
                   help='abort if dataset families cannot be resolved to rail '
                        'destinations (default: warn and skip their transports)')
    return p


def main():
    parser = _build_arg_parser()
    a = parser.parse_args()
    check_event_log_args(parser, a, a.days, 'days')
    from ufast.common.consistency import ConsistencyError
    from ufast.common.strategy_loader import StrategyLoadError
    try:
        _run_cli(a)
    except ConsistencyError as e:
        sys.exit(f"[U-FAST] ❌ --strict: {e}")
    except StrategyLoadError as e:
        sys.exit(f"[U-FAST] ❌ {getattr(e, 'option', '--custom-dispatcher')}: {e}")


def _run_cli(a):
    run_ufast(a.dataset, a.rail, days=a.days, num_oht=a.oht, seed=a.seed,
              dispatcher=a.dispatcher,
              vehicle_spec=spec_from_args(a),
              congestion_alpha=a.alpha, viz=a.viz, amhs_strategy=a.strategy,
              congestion_model=a.congestion,
              idle_positioning=a.idle,
              routing_model=a.routing,
              custom_routing_path=a.custom_routing,
              custom_assignment_path=a.custom_assignment,
              custom_idle_path=a.custom_idle,
              custom_routing_cost_path=a.custom_routing_cost,
              custom_dispatcher_path=a.custom_dispatcher,
              custom_machine_selection_path=a.custom_machine_selection,
              load_factor=a.load_factor,
              deadlock_check_interval_s=a.deadlock_check_interval,
              machine_selection=a.machine_selection,
              static_warmup_days=a.static_warmup_days,
              amhs_settling_days=a.amhs_settling_days,
              handling=(a.handling == 'on'),
              relocate_move=(a.relocate_move == 'on'),
              strict=a.strict,
              event_log=a.event_log,
              event_log_window=a.event_log_window,
              event_log_sections=a.event_log_sections,
              results_dir=a.results_dir)


if __name__ == '__main__':
    main()
