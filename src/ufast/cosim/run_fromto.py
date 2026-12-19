"""
ufast/cosim/run_fromto.py — logistics-only mode runner (`ufast-fromto`).

Drives the AMHS layer from a rail layout (.rail) + FromTo demand table (.dat) alone,
without production data. It uses the **same AMHSExecutor** as co-simulation mode
(run.py), so the kinematic free-flow times, capacity-constrained blocking (queue) +
deadlock check with forced entry, delay variants, assignment/routing/idle strategies, custom
plugins, KPI JSON/CSV and Rerun replay are identical. The event queue is handled
by HeapInstance (a lightweight shim) instead of UFastInstance.

`--engine legacy` invokes the former GUI-controller-based runner (run_legacy.py:
constant speed 1 m/s, no blocking) — kept only for comparison and regression.
"""
from __future__ import annotations
import os
import sys
import time
from typing import Optional

from ufast.paths import DATASET_DIR
from ufast.route import RouteManager, SectionNodeBridge
from ufast.route.logistics_logger import get_logistics_logger
from ufast.common.fromto_parser import load_fromto
from ufast.cosim.amhs import (AMHSExecutor, add_deadlock_check_arg,
                              check_deadlock_interval)
from ufast.cosim.fromto_amhs import setup_fromto_amhs
from ufast.cosim.idle_circulation import outer_ring
from ufast.cosim.results import (claim_result_run_id, new_result_run_id, resolve_results_dir,
                                 add_results_dir_arg, DEFAULT_RESULTS_DIR)
from ufast.cosim.event_log import (add_event_log_args, check_event_log_args, check_window,
                                   open_event_log)
from ufast.cosim.vehicle import (VehicleSpec, load_vehicle_spec,
                                 add_vehicle_args, spec_from_args)


def run_fromto(rail_file: str, fromto_file: str, *,
               num_oht: int = 50, sim_duration_s: float = 3600.0,
               seed: int = 0, amhs_strategy: str = 'nearest',
               congestion_model: str = 'queue', congestion_alpha: float = 0.05,
               deadlock_check_interval_s: Optional[float] = None,
               idle_positioning: str = 'circulate', routing_model: str = 'off',
               custom_routing_path: str = '', custom_assignment_path: str = '',
               custom_idle_path: str = '', custom_routing_cost_path: str = '',
               vehicle_spec: VehicleSpec = None,
               handling: bool = True,
               viz: bool = False, strict: bool = False,
               verbose: bool = True,
               event_log: bool = False, event_log_window=None,
               event_log_sections: bool = False,
               results_dir: Optional[str] = None) -> dict:
    """Run FromTo demand headlessly with AMHSExecutor (blocking engine).

    Returns: result summary dict (including result_path). The result JSON is saved
    under <results_dir>/<run_id>/; results_dir = None is results/ of the repository
    (DEFAULT_RESULTS_DIR of this module). event_log writes <result>_events.csv (see
    ufast.cosim.event_log); event_log_window = (start, end) in seconds limits it to
    a part of the run and event_log_sections adds every section entry.
    deadlock_check_interval_s (queue congestion model): seconds between two deadlock
    checks while a vehicle waits; 0 = no check, None = AMHSExecutor.DEADLOCK_CHECK_INTERVAL_S.
    """
    started = new_result_run_id()       # the folder of the run is made when it is first used
    run_id = None
    results_dir = resolve_results_dir(results_dir, DEFAULT_RESULTS_DIR)
    check_window(event_log_window, sim_duration_s, 'seconds')
    deadlock_check_interval_s = check_deadlock_interval(
        AMHSExecutor.DEADLOCK_CHECK_INTERVAL_S if deadlock_check_interval_s is None
        else deadlock_check_interval_s)
    if vehicle_spec is None:
        vehicle_spec = load_vehicle_spec()
    log = print if verbose else (lambda *a, **k: None)
    log(f"[fromto] rail={rail_file}")
    log(f"[fromto] fromto={fromto_file}")
    log(f"[fromto] duration={sim_duration_s:.0f}s | OHT={num_oht} | seed={seed}")

    # ── Layout + routing (same as run.py: distance-based shortest path, times from kinematics) ──
    rm = RouteManager()
    rm.load_from_rail(rail_file)
    rm.initialize(line_speed=1.0, curve_speed=1.0)
    bridge = SectionNodeBridge(rm)
    bridge.build_mapping()
    bridge.enable_route_cost_cache(
        True, ttl=5.0 if routing_model == 'dynamic' else float('inf'))
    get_logistics_logger().enabled = False
    log(f"[fromto] rail: nodes {rm.network.node_count:,} / links "
        f"{rm.network.link_count:,} / EQ {len(rm.network.eq_to_node):,} / "
        f"sections {len(bridge.section_to_nodes):,}")

    # ── FromTo demand + consistency check ──
    fromto_data = load_fromto(fromto_file)
    from ufast.common.consistency import check_fromto
    report = check_fromto(fromto_data, rm.network.eq_to_node.keys())
    if verbose or not report.ok:
        print(f"[fromto] {report.summary()}")
    if not report.ok and not strict:
        print("[fromto] ⚠️  unmatched records are excluded from event generation. "
              "Use --strict to abort instead.")
    if strict:
        report.raise_if_invalid()

    # Idle OHTs circulate by default on the outermost rails of the layout. Where those
    # rails do not form a one-way loop, idle OHTs stay parked.
    circulation_ring = None
    if idle_positioning == 'circulate':
        circulation_ring = outer_ring(rm.network)
        if circulation_ring is None:
            log("[fromto] Idle circulation: the outermost rails of this layout do not "
                "form a one-way loop, so idle OHTs stay parked (--idle off)")
            idle_positioning = 'off'

    # ── AMHS layer (same engine as co-simulation) ──
    amhs, heap = setup_fromto_amhs(
        rm, bridge, vehicle_spec.kinematics(), fromto_data, num_oht,
        sim_duration_s, seed=seed, congestion_alpha=congestion_alpha,
        amhs_strategy=amhs_strategy, congestion_model=congestion_model,
        idle_positioning=idle_positioning, routing_model=routing_model,
        record_trajectory=viz, oht_footprint_mm=vehicle_spec.footprint_mm,
        line_speed_mm_s=vehicle_spec.line_speed_mm_s,
        curve_speed_mm_s=vehicle_spec.curve_speed_mm_s,
        circulation_ring=circulation_ring,
        deadlock_check_interval_s=deadlock_check_interval_s)
    if handling:
        amhs.set_handling_time(vehicle_spec.load_time_s,
                               vehicle_spec.unload_time_s, seed=seed)
    log(f"[fromto] vehicle: {vehicle_spec.describe()}")
    log(f"[fromto] OHT handling time: " + (
        f"load U{vehicle_spec.load_time_s} s, unload U{vehicle_spec.unload_time_s} s"
        if handling else "off"))
    log(f"[fromto] AMHS dispatch strategy: {amhs_strategy}")
    if congestion_model == 'queue':
        caps = amhs.section_capacity.values()
        log(f"[fromto] congestion model: queue (blocking) — section capacity "
            f"min {min(caps)} / max {max(caps)}")
        log("[fromto] deadlock check: " + (
            f"every {amhs.deadlock_check_interval_s:g} s while a vehicle waits"
            if amhs.deadlock_check_interval_s else "off (a deadlock is not resolved)"))
    else:
        log(f"[fromto] congestion model: {congestion_model} (α={congestion_alpha})")
    log(f"[fromto] Idle positioning: {idle_positioning}" + (
        f" (outer ring of {len(circulation_ring)} nodes, up to "
        f"{amhs.circulation_limit()} OHTs circulate at once)"
        if circulation_ring else ""))
    log(f"[fromto] transport requests scheduled: {heap.pending_count():,}")

    from ufast.cosim.run import _inject_custom_strategies
    custom_used = _inject_custom_strategies(
        amhs, rm, bridge, routing=custom_routing_path,
        assignment=custom_assignment_path, idle_positioning=custom_idle_path,
        routing_cost=custom_routing_cost_path, tag='fromto')
    if custom_idle_path and idle_positioning != 'on':
        log("[fromto] --custom-idle is called only with --idle on; with --idle "
            f"{idle_positioning} the file is loaded but not used")

    # ── next-event loop ──
    if event_log:
        run_id = claim_result_run_id(results_dir, started)
        amhs.event_log = open_event_log(results_dir, run_id, event_log_window,
                                        event_log_sections)
    t0 = time.time()
    try:
        heap.pop_until(sim_duration_s)
    finally:
        if amhs.event_log is not None:
            amhs.event_log.close()      # a run that stops early leaves events.partial.csv
    elapsed = time.time() - t0
    log(f"\n[fromto] simulation finished — wall {elapsed:.1f}s, "
        f"sim {heap.current_time:.1f}s, transports completed {amhs.total_jobs:,} / "
        f"requested {amhs.total_requested_jobs:,}")

    # ── Save results + analysis (same flow as production) ──
    from ufast.cosim.results import (collect_fromto_amhs_results, save_results,
                                     auto_result_path, save_csv_exports)
    from ufast.cosim.analyze import analyze_one
    if run_id is None:
        run_id = claim_result_run_id(results_dir, started)
    meta = {
        'mode': 'fromto',
        'engine': 'amhs',
        'run_id': run_id,
        'rail_file': rail_file,
        'fromto_file': fromto_file,
        'rail_short': os.path.basename(rail_file),
        'fromto_short': os.path.basename(fromto_file),
        'num_oht': num_oht,
        'sim_duration_s': sim_duration_s,
        'seed': seed,
        'strategy': amhs_strategy,
        'congestion_model': congestion_model,
        'alpha': congestion_alpha,
        'deadlock_check_interval_s': deadlock_check_interval_s,
        'idle_positioning': idle_positioning,
        'routing_model': routing_model,
        'handling': 'on' if handling else 'off',
        'custom_strategies': custom_used,
        'vehicle': vehicle_spec.as_meta(),
        'wall_time_s': round(elapsed, 2),
        'sim_time_s': heap.current_time,
        'events_processed': heap.processed,
    }
    results = collect_fromto_amhs_results(meta, amhs, sim_duration_s)
    out_path = save_results(results, auto_result_path(results_dir, meta))
    csv_paths = save_csv_exports(out_path, trip_log=amhs.trip_log,
                                 kpi_snapshots=amhs.kpi_snapshots)
    log(f"[fromto] results saved: {out_path}")
    events_path = ''
    if amhs.event_log is not None:
        events_path = amhs.event_log.close(out_path[:-len('.json')] + '_events.csv')
        log(f"[fromto] event log: {os.path.basename(events_path)} "
            f"{amhs.event_log.count('seconds')}")
    if csv_paths:
        log(f"[fromto] CSV export: {len(csv_paths)} files — "
            f"{', '.join(os.path.basename(p) for p in csv_paths)}")
    if verbose:
        analyze_one(out_path)

    traj_path = ''
    if viz:
        traj_path = out_path[:-len('.json')] + '_trajectories.json'
        try:
            from ufast.viz.trajectory import TrajectoryLog
            traj_log = TrajectoryLog.from_amhs_log(
                amhs.trip_log, amhs.initial_positions,
                kpi_snapshots=amhs.kpi_snapshots, oht_total=len(amhs.ohts))
            traj_log.save(traj_path)
            log(f"[fromto] trajectories saved: {traj_path} (trips {len(traj_log.trips):,})")
            from ufast.viz.rerun_replay import show_run
            log("[fromto] starting Rerun visualisation...")
            show_run(rail_file, traj_path)
        except Exception as e:
            print(f"[fromto] ⚠️  visualisation failed: {e}")

    return {**meta, 'jobs_requested': amhs.total_requested_jobs,
            'jobs_completed': amhs.total_jobs, 'result_path': out_path,
            'trajectory_path': traj_path, 'event_log_path': events_path}


def _build_arg_parser():
    import argparse
    p = argparse.ArgumentParser(
        prog='ufast-fromto',
        description='U-FAST logistics-only mode — rail layout + FromTo demand '
                    'table, driven by the same AMHS layer as ufast-run '
                    '(no production layer).',
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument('rail', nargs='?',
                   default=os.path.join(DATASET_DIR, 'case1.rail'),
                   help='.rail layout file')
    p.add_argument('fromto', nargs='?',
                   default=os.path.join(DATASET_DIR, 'case1_Fromto.dat'),
                   help='FromTo .dat (tab-separated: from_eq, to_eq, '
                        'demand rate [jobs/h]; one row per pair and hour)')

    g = p.add_argument_group('simulation')
    g.add_argument('--oht', type=int, default=50, help='OHT fleet size')
    g.add_argument('--duration', type=float, default=3600.0,
                   help='simulated seconds')
    g.add_argument('--seed', type=int, default=0, help='random seed')

    g = p.add_argument_group('logistics (AMHS) — same options as ufast-run')
    g.add_argument('--strategy',
                   choices=('fifo', 'nearest', 'same_section', 'congestion'),
                   default='nearest', help='OHT assignment strategy')
    g.add_argument('--congestion',
                   choices=('off', 'global_tip', 'section_local', 'queue'),
                   default='queue',
                   help='congestion model (queue = capacity-constrained '
                        'blocking with a periodic deadlock check)')
    g.add_argument('--alpha', type=float, default=0.05,
                   help='congestion factor alpha (delay models)')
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

    g = p.add_argument_group('custom strategies (.py / .pkl plugin files; a bare '
                             'file name is also looked up in strategies/)')
    g.add_argument('--custom-routing', metavar='PATH', default='')
    g.add_argument('--custom-assignment', metavar='PATH', default='')
    g.add_argument('--custom-idle', metavar='PATH', default='')
    g.add_argument('--custom-routing-cost', metavar='PATH', default='',
                   help='custom edge-cost function for route search')

    add_vehicle_args(p)

    g = p.add_argument_group('output')
    g.add_argument('--viz', action='store_true',
                   help='record trajectories and open the Rerun viewer')
    add_results_dir_arg(g)
    add_event_log_args(p, 'seconds')
    p.add_argument('--strict', action='store_true',
                   help='abort if the FromTo table references equipment '
                        'missing from the rail layout (default: warn and '
                        'drop those records)')
    p.add_argument('--engine', choices=('amhs', 'legacy'), default='amhs',
                   help='amhs = shared blocking engine (default); legacy = '
                        'former GUI controller (constant 1 m/s, no blocking)')
    return p


def main():
    parser = _build_arg_parser()
    a = parser.parse_args()
    check_event_log_args(parser, a, a.duration, 'seconds')
    if a.event_log and a.engine == 'legacy':
        parser.error("--event-log is not available with --engine legacy")
    from ufast.common.consistency import ConsistencyError
    try:
        if a.engine == 'legacy':
            from ufast.cosim.run_legacy import run_legacy_fromto
            strategy = a.strategy if a.strategy != 'fifo' else 'nearest'
            run_legacy_fromto(a.rail, a.fromto, num_oht=a.oht,
                              sim_duration_s=a.duration, seed=a.seed,
                              viz=a.viz, strategy=strategy, strict=a.strict,
                              results_dir=a.results_dir)
            return
        run_fromto(a.rail, a.fromto, num_oht=a.oht, sim_duration_s=a.duration,
                   seed=a.seed, amhs_strategy=a.strategy,
                   congestion_model=a.congestion, congestion_alpha=a.alpha,
                   deadlock_check_interval_s=a.deadlock_check_interval,
                   idle_positioning=a.idle, routing_model=a.routing,
                   custom_routing_path=a.custom_routing,
                   custom_assignment_path=a.custom_assignment,
                   custom_idle_path=a.custom_idle,
                   custom_routing_cost_path=a.custom_routing_cost,
                   vehicle_spec=spec_from_args(a),
                   handling=(a.handling == 'on'), viz=a.viz, strict=a.strict,
                   event_log=a.event_log, event_log_window=a.event_log_window,
                   event_log_sections=a.event_log_sections,
                   results_dir=a.results_dir)
    except ConsistencyError as e:
        sys.exit(f"[fromto] ❌ --strict: {e}")


if __name__ == '__main__':
    main()
