"""
amhs.py — co-simulation logistics (AMHS) runner (section-aware, transition events).

Receives the transport jobs (TransportJob) issued by the production layer, assigns
OHTs to them, and notifies the production layer via callback when a transport
completes.

U-FAST novelty:
  - **Section-level transition events** — every time an OHT crosses from section A
    to section B, a SectionEnterEvent occurs explicitly on the time axis.
    Node-by-node movement inside a section is not simulated; only the section
    traversal time is computed as free-flow (acceleration/deceleration kinematics).
  - **Congestion propagation (slowdown)** — the traversal time of each section is
    determined by the section_inflight occupancy *at the moment of entering that
    section*: a dynamic state, not a static snapshot taken at issue time. If
    another OHT has just entered and incremented the occupancy, the OHT entering
    right after sees a larger inflight and traverses more slowly — congestion
    propagates naturally in the time domain.

Assignment:
  - Delegated to route.Dispatcher (NearestIdle / SameSectionFirst / CongestionAware).
  - 'fifo' bypasses the dispatcher (the fastest, simplest baseline).

Transport-time model:
  - Base traversal time of each section: the free-flow sum of the
    acceleration/deceleration kinematics over the node_path segment occupying
    that section.
  - Actual traversal time = base * (1 + alpha * section_inflight[sec] at entry).

Event-queue flow (per transport):
  issue at t₀
  → SectionEnterEvent(S₁) at t₁ = t₀ + travel(S₀ → S₁)
  → SectionEnterEvent(S₂) at t₂ = t₁ + travel(S₁ → S₂, inflight at t₁)
  → ...
  → SectionEnterEvent(pickup_section) at t_p  — status: ASSIGNED → LOADED
  → ...
  → ArriveEvent(dest_section) at t_d  — on_deliver callback, OHT idle
"""
from __future__ import annotations
import math
import random
from collections import deque, defaultdict
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple

from ufast.route import (
    Dispatcher, SectionNodeBridge,
    NearestIdleStrategy, SameSectionFirstStrategy, CongestionAwareStrategy,
)
from ufast.cosim.idle_circulation import ring_stops
from ufast.common.strategy_loader import (
    invoke_assignment_strategy,
    invoke_idle_positioning_strategy,
    invoke_node_routing_strategy,
    invoke_routing_strategy,
    normalize_node_path,
    normalize_oht_selection,
    normalize_section_path,
)


# Same strategy names as legacy + 'fifo' (dispatcher bypass).
_STRATEGY_FACTORIES = {
    'nearest':      NearestIdleStrategy,
    'same_section': SameSectionFirstStrategy,
    'congestion':   CongestionAwareStrategy,
}


class OHT:
    """Transport vehicle — section-level position/state (satisfies the Dispatcher OHTInfo Protocol)."""

    def __init__(self, name: str, node: str, section_id: int):
        self.name = name
        self.current_node = node
        self.current_section_id = section_id
        self.time_enter_current_section: float = 0.0  # for viewer position interpolation
        self.status = "IDLE"     # IDLE / ASSIGNED / LOADED — compatible with Dispatcher
        self.busy = False        # internal compatibility flag
        # idle circulation — stays "IDLE" for the Dispatcher while driving the loop
        self.cruising = False
        self.deferred_job: Optional["TransportJob"] = None   # taken at the next section boundary
        self.circ_pos: Optional[int] = None    # ring position at the end of the cruise leg

    def __repr__(self):
        return f"OHT({self.name}@sec{self.current_section_id}/{self.current_node})"


class TransportJob:
    """
    Transport job — the production layer only knows the node arguments; internally
    it is expanded into a section sequence.

    The cursor (section_idx) advances as transition events are processed.
    """

    def __init__(self, lot, from_node: str, to_node: str,
                 request_time: float, on_deliver: Callable):
        self.lot = lot
        self.from_node = from_node
        self.to_node = to_node
        self.request_time = request_time
        self.on_deliver = on_deliver

        # route (filled at assign)
        self.section_path: List[int] = []          # full section sequence (incl. start sec)
        self.section_durations: List[float] = []   # base free-flow traversal time of each section (traversing sec[i])
        self.pickup_idx: int = -1                  # index in section_path where pickup happens
        self.node_path: List[str] = []             # for debug/trajectory

        # progress state
        self.current_idx: int = 0                  # index of the currently occupied section (= section_path[current_idx])
        self.assignment_time: float = 0.0          # time of _assign

        # statistics
        self.dur = 0.0                  # actual total transport duration (computed at delivery)
        self.free_flow = 0.0            # sum(section_durations)
        self.empty_t = 0.0               # free-flow up to pickup
        self.loaded_t = 0.0              # free-flow after pickup
        self.empty_actual = 0.0          # actual up to pickup (with congestion)
        self.loaded_actual = 0.0         # actual after pickup (with congestion)
        self.wait = 0.0
        self.blocked_s = 0.0             # time its OHT stood waiting for room in a section
        self.count_for_stats = True
        self.cruise = False              # idle-circulation leg (lot is None, not a transport)
        # trajectory compatibility — the two legs' node_paths, kept separate since the atomic era
        self.empty_path: List[str] = []
        self.loaded_path: List[str] = []
        # OHT load/unload handling time [s] (0 when handling time is off) and the
        # extra dwell it adds to section_path indices (pickup / destination section)
        self.handling_t = 0.0
        self.section_extra: Dict[int, float] = {}


class SectionEnterEvent:
    """Event at the moment an OHT enters section_path[next_idx]."""

    __slots__ = ('timestamp', 'executor', 'oht', 'job', 'next_idx',
                 'machines', 'lots')

    def __init__(self, timestamp: float, executor: "AMHSExecutor",
                 oht: OHT, job: TransportJob, next_idx: int):
        self.timestamp = timestamp
        self.executor = executor
        self.oht = oht
        self.job = job
        self.next_idx = next_idx
        # PySCFabSim event interface compatibility
        self.machines: List = []
        self.lots: List = []

    def handle(self, instance):
        self.executor.on_section_enter(instance, self.oht, self.job,
                                       self.next_idx, self.timestamp)


class ArriveEvent:
    """Event at the moment an OHT reaches the destination section and completes delivery."""

    __slots__ = ('timestamp', 'executor', 'oht', 'job',
                 'machines', 'lots')

    def __init__(self, timestamp: float, executor: "AMHSExecutor",
                 oht: OHT, job: TransportJob):
        self.timestamp = timestamp
        self.executor = executor
        self.oht = oht
        self.job = job
        self.machines: List = []
        self.lots: List = []

    def handle(self, instance):
        self.executor.on_arrive(instance, self.oht, self.job, self.timestamp)


class RepositionTickEvent:
    """Periodic idle reposition trigger — fired at a fixed sim interval."""

    __slots__ = ('timestamp', 'executor', 'machines', 'lots')

    def __init__(self, timestamp: float, executor: "AMHSExecutor"):
        self.timestamp = timestamp
        self.executor = executor
        self.machines: List = []
        self.lots: List = []

    def handle(self, instance):
        self.executor.tick_reposition(self.timestamp)


class CirculationStartEvent:
    """Sends every idle OHT to the outer ring."""

    __slots__ = ('timestamp', 'executor', 'machines', 'lots')

    def __init__(self, timestamp: float, executor: "AMHSExecutor"):
        self.timestamp = timestamp
        self.executor = executor
        self.machines: List = []
        self.lots: List = []

    def handle(self, instance):
        self.executor.start_circulation(self.timestamp)


# Seconds between two deadlock checks while a vehicle waits at a full section, unless
# another interval is given (AMHSExecutor(deadlock_check_interval_s=...)).
DEADLOCK_CHECK_INTERVAL_S = 60.0


def check_deadlock_interval(seconds) -> float:
    """The time between two deadlock checks: 0 (no check) or at least one second."""
    try:
        value = float(seconds)
    except (TypeError, ValueError, OverflowError):
        value = math.nan
    if not (math.isfinite(value) and (value == 0 or value >= 1)):
        raise ValueError("the deadlock check interval must be 0 (no check) or at least "
                         f"1 second, not {seconds!r}")
    return abs(value)        # "-0" is 0


def _deadlock_interval_arg(text: str) -> float:
    import argparse
    try:
        return check_deadlock_interval(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"must be 0 (no check) or at least 1 second, not {text!r}")


def add_deadlock_check_arg(group):
    """--deadlock-check-interval, the same for ufast-run and ufast-fromto."""
    group.add_argument('--deadlock-check-interval', type=_deadlock_interval_arg,
                       default=DEADLOCK_CHECK_INTERVAL_S, metavar='SECONDS',
                       help='queue congestion model: simulated seconds (0, or 1 or more) '
                            'between two checks for a deadlock (vehicles waiting for each '
                            'other in a circle) while any vehicle waits at a full section; one '
                            'vehicle of a circle that is found is let into the full '
                            'section. 0 = no check: a circle that cannot open by '
                            'itself stays, and its vehicles wait to the end of the run')


class DeadlockCheckEvent:
    """'queue' model only — periodic deadlock check while any OHT is blocked."""

    __slots__ = ('timestamp', 'executor', 'machines', 'lots')

    def __init__(self, timestamp: float, executor: "AMHSExecutor"):
        self.timestamp = timestamp
        self.executor = executor
        self.machines: List = []
        self.lots: List = []

    def handle(self, instance):
        self.executor.check_deadlocks(self.timestamp)


class AMHSExecutor:
    """Finite OHT pool + section transition events + dynamic slowdown model."""

    DISPATCH_STRATEGIES = ('fifo', 'nearest', 'same_section', 'congestion')

    total_cruise_legs = 0
    measured_requested_jobs = 0
    # the event log of the run (ufast.cosim.event_log.EventLog), or None
    event_log = None

    # Congestion model — traversal-time correction applied at each section transition.
    #   'off'           : no correction (c=1, free-flow only).
    #   'global_tip'    : LogiFabSim style — c = 1 + α * (current in-flight OHT count / num_oht).
    #                     Proportional to global TIP. Ignores the layout.
    #   'section_local' : U-FAST specific — c = 1 + α * section_inflight[sec].
    #                     Local and dynamic (occupancy at transition time).
    #   'queue'         : capacity-constrained blocking model (after the section buffers of the
    #                     GUI logistics model). Traversal time is free-flow (c=1), but when
    #                     the section capacity (= ⌊section length / OHT footprint⌋) is
    #                     exceeded, entry is *blocked* and vehicles wait FIFO → they
    #                     enter in order as space frees up. Circular waits (deadlocks)
    #                     are detected by a periodic check (every
    #                     deadlock_check_interval_s while a vehicle waits); one vehicle of
    #                     a circle is let in by forced admission (counted as deadlock_forced). Congestion emerges as
    #                     back-pressure queueing rather than as a delay. Slow for long
    #                     full-fab experiments because of the large event count.
    #                     Note: unlike the GUI model, IDLE OHTs are not counted as
    #                     occupancy (same convention as the delay models — +1 when a
    #                     transport starts).
    CONGESTION_MODELS = ('off', 'global_tip', 'section_local', 'queue')

    # Routing model — whether congestion is reflected as *cost* in path search.
    #   'off'    : static. The (a,b)→node_path computed once is kept in _route_cache and reused.
    #   'dynamic': calls bridge.on_oht_enter_section/leave_section to update the per-node
    #              traffic_penalty in proportion to OHT occupancy. On every transport
    #              _route_cache and bridge.route_cost_cache are invalidated → the
    #              pathfinder finds congestion-avoiding routes. Cost explodes (not
    #              recommended at production scale).
    ROUTING_MODELS = ('off', 'dynamic')
    # idle-vehicle positioning: 'on' and 'spread' are the same one-hop spreading
    IDLE_POSITIONING = ('off', 'on', 'spread', 'circulate')
    # Share of the places on the outer ring that circulating idle OHTs may take up.
    # An idle OHT that finds the ring this full parks where it is, as with 'off'.
    CIRCULATION_FILL = 0.5
    # Seconds between two deadlock checks unless the constructor, run_ufast or
    # run_fromto is given another interval (0 = no check: a deadlock stays).
    DEADLOCK_CHECK_INTERVAL_S = DEADLOCK_CHECK_INTERVAL_S
    # the interval of this executor; None (an executor made without __init__) = the
    # constant above
    deadlock_check_interval_s = None

    def __init__(self, route_manager, kinematics, num_oht: int,
                 oht_start_nodes: List[str],
                 bridge: SectionNodeBridge,
                 congestion_alpha: float = 0.05,
                 record_trajectory: bool = False,
                 dispatch_strategy: str = 'fifo',
                 congestion_model: str = 'queue',
                 idle_positioning: str = 'off',
                 reposition_interval_s: float = 30.0,
                 reposition_per_tick: int = 5,
                 routing_model: str = 'off',
                 oht_footprint_mm: float = 909.0,
                 line_speed_mm_s: float = 5000.0,
                 curve_speed_mm_s: float = 1000.0,
                 circulation_ring: Optional[List[str]] = None,
                 deadlock_check_interval_s: Optional[float] = None):
        self.rm = route_manager
        self.deadlock_check_interval_s = check_deadlock_interval(
            self.DEADLOCK_CHECK_INTERVAL_S if deadlock_check_interval_s is None
            else deadlock_check_interval_s)
        self._cruise_routes: Dict[Tuple[str, int], tuple] = {}   # cruise legs, cached
        # Outermost one-way loop of the layout (idle_circulation.outer_ring), the stops
        # where a cruise leg ends, and each ring node's first position on the ring.
        self.circulation_ring: List[str] = list(circulation_ring or [])
        ring = self.circulation_ring
        rails = {(l.from_node, l.to_node) for l in route_manager.network.links}
        for a, b in zip(ring, ring[1:] + ring[:1]):
            if (a, b) not in rails:
                raise ValueError(
                    f"circulation_ring is not a loop of rails: no rail from {a!r} to {b!r}")
        self._circulating = False                 # set by start_circulation
        self._circ_stops = (ring_stops(self.circulation_ring, self.rm.network)
                            if self.circulation_ring else [])
        self._circ_first: Dict[str, int] = {}
        for i, node in enumerate(self.circulation_ring):
            self._circ_first.setdefault(node, i)
        self._circ_entry: Dict[str, Tuple[Optional[int], List[str]]] = {}
        self._circ_limit: Optional[int] = None    # see circulation_limit
        self._cruising_count = 0
        self.bridge = bridge
        self.kin = kinematics
        self.congestion_alpha = congestion_alpha
        self.record_trajectory = record_trajectory
        if dispatch_strategy not in self.DISPATCH_STRATEGIES:
            raise ValueError(
                f"unknown dispatch_strategy: {dispatch_strategy!r} "
                f"(expected one of {self.DISPATCH_STRATEGIES})")
        self.dispatch_strategy = dispatch_strategy
        if congestion_model not in self.CONGESTION_MODELS:
            raise ValueError(
                f"unknown congestion_model: {congestion_model!r} "
                f"(expected one of {self.CONGESTION_MODELS})")
        self.congestion_model = congestion_model
        self._num_oht = num_oht
        # global_tip denominator — number of busy OHTs (in-flight counter)
        self._busy_count = 0
        if routing_model not in self.ROUTING_MODELS:
            raise ValueError(
                f"unknown routing_model: {routing_model!r} "
                f"(expected one of {self.ROUTING_MODELS})")
        self.routing_model = routing_model
        if idle_positioning not in self.IDLE_POSITIONING:
            raise ValueError(
                f"unknown idle_positioning: {idle_positioning!r} "
                f"(expected one of {self.IDLE_POSITIONING})")

        # ── Idle vehicle positioning ──
        # 'off'         : disabled — IDLE OHTs stay in the section they arrived in.
        # 'spread'      : 1-hop move to the adjacent section with fewer inflight OHTs.
        #                 Simplified version of reposition_idle_ohts from fromto-mode legacy.
        # 'circulate'   : IDLE OHTs keep driving the outer ring and occupy the rail.
        self.idle_positioning = idle_positioning
        self.reposition_interval_s = reposition_interval_s
        self.reposition_per_tick = reposition_per_tick
        # per-OHT recently repositioned sections (ping-pong prevention — last 3)
        self._recent_repo_sec: Dict[str, Deque[int]] = defaultdict(
            lambda: deque(maxlen=3))
        # section_id → list of adjacent section_ids. Filled by _build_adjacency.
        self.adjacency: Dict[int, List[int]] = {}

        # everything except fifo delegates to route.Dispatcher
        if dispatch_strategy == 'fifo':
            self.dispatcher: Optional[Dispatcher] = None
        else:
            strat = _STRATEGY_FACTORIES[dispatch_strategy]()
            self.dispatcher = Dispatcher(route_manager, bridge, strat)

        # Edge index: (from, to) → (distance, speed limit mm/s). For the kinematics computation.
        # Speed limits come from VehicleSpec (line/curve_speed_mm_s).
        self.line_speed_mm_s = line_speed_mm_s
        self.curve_speed_mm_s = curve_speed_mm_s
        self._edge: Dict[Tuple[str, str], Tuple[float, float]] = {
            (l.from_node, l.to_node):
                (l.distance, line_speed_mm_s if l.link_type == 'LINE'
                 else curve_speed_mm_s)
            for l in route_manager.network.links
        }

        # ── 'queue' model (capacity-constrained blocking) state ──
        # section_capacity : sec → number of OHTs that fit simultaneously
        #                    (= max(1, ⌊sum of section length / footprint⌋)).
        # _waiting         : sec → FIFO of (oht, job, next_idx) waiting to enter.
        # _blocked_since   : oht.name → (target_sec, time the wait started).
        # _section_vehicles: sec → set of OHT names currently occupying it in flight
        #                    (for building the deadlock wait-for graph; queue mode only).
        self.oht_footprint_mm = oht_footprint_mm
        self.section_capacity: Dict[int, int] = {}
        self._waiting: Dict[int, Deque[Tuple[OHT, "TransportJob", int]]] = \
            defaultdict(deque)
        self._blocked_since: Dict[str, Tuple[int, float]] = {}
        self._section_vehicles: Dict[int, Set[str]] = defaultdict(set)
        self._deadlock_check_pending = False
        self.total_blocked_events = 0
        self.total_blocked_time = 0.0
        # waits of circulating idle OHTs, kept apart from the waits of transports
        self.cruise_blocked_events = 0
        self.cruise_blocked_time = 0.0
        self.deadlock_forced = 0
        # per-section blocking statistics — for the blocking heatmap (filled in queue mode only)
        self.blocked_by_section: Dict[int, int] = {}
        self.blocked_time_by_section: Dict[int, float] = {}
        if congestion_model == 'queue':
            for sec_id, sec_nodes in bridge.section_to_nodes.items():
                length = 0.0
                for i in range(len(sec_nodes) - 1):
                    e = self._edge.get((sec_nodes[i], sec_nodes[i + 1]))
                    if e is not None:
                        length += e[0]
                self.section_capacity[sec_id] = max(
                    1, int(length // oht_footprint_mm))

        # OHT initialisation — also compute and keep the section_id of the start node.
        self.ohts: List[OHT] = []
        for i in range(num_oht):
            node = oht_start_nodes[i % len(oht_start_nodes)]
            sec = bridge.get_section_for_node(node)
            if sec is None:
                sec = next(iter(bridge.section_to_nodes), -1)
            self.ohts.append(OHT(f"OHT_{i:04d}", node, sec))

        # trajectory recording
        self.initial_positions: Dict[str, str] = {o.name: o.current_node for o in self.ohts}
        self.trip_log: List[Dict] = []
        # delivered transports per lot name (measurement window): counts, time sums and
        # delivery-time samples; the results group them into lot classes
        self.lot_stats: Dict[str, Dict] = {}
        # transports requested per lot name (measurement window), delivered or not
        self.lot_requested: Dict[str, int] = {}

        self._oht_by_name: Dict[str, OHT] = {o.name: o for o in self.ohts}
        self.idle: List[OHT] = list(self.ohts)
        self.pending: Deque[TransportJob] = deque()
        self.instance = None  # injected by UFastInstance

        # Route cache: (a_node, b_node) → (node_path, section_path, section_durations)
        # section_durations[i] = free-flow time of the node_path segment occupied by section_path[i].
        self._route_cache: Dict[
            Tuple[str, str],
            Tuple[List[str], List[int], List[float]]
        ] = {}

        # In-flight OHT count per section (occupancy while travelling a route). Dynamic — updated at every transition.
        self.section_inflight: Dict[int, int] = {}

        # statistics
        self.measurement_start_time = 0.0
        self.total_requested_jobs = 0
        self.measured_requested_jobs = 0      # those requested in the measurement window
        self.total_jobs = 0
        self.total_transport_time = 0.0
        self.total_free_flow = 0.0
        self.total_empty_time = 0.0
        self.total_loaded_time = 0.0
        self.total_wait_for_oht = 0.0
        # per-job delivery-time (request→delivery) and transport-time samples in the measurement window — for tail (p95/p99) computation
        self.delivery_samples: List[float] = []
        self.transport_samples: List[float] = []
        self.total_transitions = 0
        self.total_repositions = 0       # number of reposition moves performed
        self.max_queue = 0
        self.max_node_inflight = 0   # name kept for external compatibility (actually max section_inflight)
        self.total_busy_oht_time = 0.0
        self.last_event_time = 0.0

        # KPI time series (only when record_trajectory=True)
        # cumulative completed transports (delivered lot transports)
        self._delivered_count = 0
        # snapshot list: (sim_time, busy_count, sum_section_inflight,
        #                  pending_queue, delivered, max_section_inflight)
        self.kpi_snapshots: List[Tuple[float, int, int, int, int, int]] = []

        # Custom strategy plugin hooks. None means the built-in is used.
        #   custom_assignment.select(target_sec, idle_ohts, rm, bridge) -> oht_name|None
        #   custom_idle.plan_reposition(oht, t, rm, bridge) -> next_section_id|None
        #   custom_routing.get_route(a, b, rm, bridge) -> List[node]
        self.custom_assignment = None
        self.custom_idle = None
        self.custom_routing = None

        # OHT load/unload handling time — off unless set_handling_time() is called.
        # Each delivery draws a load and an unload time from uniform ranges [s]; they
        # extend the dwell in the pickup and destination sections (not scaled by
        # congestion). A separate random stream keeps the production samples unchanged.
        self.load_time_s: Optional[Tuple[float, float]] = None
        self.unload_time_s: Optional[Tuple[float, float]] = None
        self._handling_rng = random.Random(0)
        self.total_handling_time = 0.0

        # Adjacency graph + first reposition tick — scheduling is possible once instance is injected.
        # (instance is still None here — deferred until request_transport is first called.)
        if self.idle_positioning not in ('off', 'circulate'):
            self._build_adjacency()

    def set_handling_time(self, load_time_s: Tuple[float, float],
                          unload_time_s: Tuple[float, float], seed: int = 0):
        """Turn on OHT load/unload handling time: uniform(lo, hi) seconds each."""
        self.load_time_s = (float(load_time_s[0]), float(load_time_s[1]))
        self.unload_time_s = (float(unload_time_s[0]), float(unload_time_s[1]))
        self._handling_rng = random.Random(seed)

    def _update_busy_time(self, now: float):
        dt = now - self.last_event_time
        if dt > 0:
            if now >= self.measurement_start_time:
                active_dt = dt
                if self.last_event_time < self.measurement_start_time:
                    active_dt = now - self.measurement_start_time
                self.total_busy_oht_time += self._busy_count * active_dt
        self.last_event_time = now

    # ── Routes / times ───────────────────────────────────
    def _kinematic_time(self, path: List[str]) -> float:
        edges: List[Tuple[float, float]] = []
        for i in range(len(path) - 1):
            e = self._edge.get((path[i], path[i + 1]))
            if e is not None:
                edges.append(e)
        return self.kin.path_time(edges)

    def _split_node_path_by_section(
        self, node_path: List[str],
    ) -> Tuple[List[int], List[float]]:
        """
        Split node_path at section boundaries and return (section_path, section_durations).

        - section_path[i] : id of the i-th section entered (including the start section)
        - section_durations[i] : sum of node-edge free-flow times while the OHT stays in
          that section (until just before entering the next section). The last item is
          the time inside the last section up to the arrival node.

        The edge times come from one continuous speed profile over the whole node_path
        (rest at both ends), so the durations add up to the free-flow time of the route.
        """
        if not node_path:
            return [], []

        get_sec = self.bridge.get_section_for_node
        # Each edge belongs to the section whose node list holds both of its ends in
        # order. A boundary node is listed in two or three sections, but
        # get_section_for_node keeps only one of them, so it cannot place an edge.
        edge_sec = self._edge_sections()
        owner: List[Optional[int]] = [edge_sec.get((node_path[i], node_path[i + 1]))
                                      for i in range(len(node_path) - 1)]

        # Edge times of the whole route, from one profile. A pair with no rail link
        # (should not happen on a pathfinder route) takes 0 s and splits the profile.
        edge_t: List[float] = [0.0] * (len(node_path) - 1)
        run: List[int] = []
        for i in range(len(node_path) - 1):
            if (node_path[i], node_path[i + 1]) in self._edge:
                run.append(i)
                continue
            self._fill_edge_times(node_path, run, edge_t)
            run = []
        self._fill_edge_times(node_path, run, edge_t)

        # Walk edge by edge. An edge with an owner is timed in that section, and the OHT
        # enters the section at the edge's first node. An edge listed in no section (a
        # layout whose sections share no boundary node) stays in the current section,
        # and the OHT enters the section of the edge's end node on reaching it.
        section_path: List[int] = []
        section_durations: List[float] = []
        cur_sec: Optional[int] = owner[0] if owner and owner[0] is not None \
            else get_sec(node_path[0])
        accum_time = 0.0
        if cur_sec is not None:
            section_path.append(cur_sec)

        def switch(sec: int):
            nonlocal cur_sec, accum_time
            section_path.append(sec)
            if cur_sec is not None:
                section_durations.append(accum_time)
                accum_time = 0.0
            cur_sec = sec

        for i in range(len(node_path) - 1):
            sec = owner[i]
            if sec is not None and sec != cur_sec:
                switch(sec)
            accum_time += edge_t[i]
            if sec is None:
                nxt = get_sec(node_path[i + 1])
                if nxt is not None and nxt != cur_sec:
                    switch(nxt)

        section_durations.append(accum_time)
        return section_path, section_durations

    def _edge_sections(self) -> Dict[Tuple[str, str], int]:
        """(node a, node b) → id of the section that contains the edge a → b. Cached."""
        cache = getattr(self, '_edge_sec_cache', None)
        if cache is None:
            cache = {}
            for sec_id, nodes in self.bridge.section_to_nodes.items():
                for a, b in zip(nodes, nodes[1:]):
                    cache[(a, b)] = sec_id
            self._edge_sec_cache = cache
        return cache

    def _fill_edge_times(self, node_path: List[str], run: List[int],
                         edge_t: List[float]):
        """Time the consecutive edges node_path[run[0]] … node_path[run[-1] + 1] as one profile."""
        if not run:
            return
        times = self.kin.edge_times(
            [self._edge[(node_path[i], node_path[i + 1])] for i in run])
        for i, t in zip(run, times):
            edge_t[i] = t

    def _route(self, a: str, b: str) -> Tuple[List[str], List[int], List[float]]:
        """(node_path, section_path, section_durations). Cached."""
        if a == b:
            return [], [], []
        key = (a, b)
        # With custom routing, bypass the cache (lets congestion changes be reflected every time)
        if self.custom_routing is not None:
            try:
                result = invoke_node_routing_strategy(
                    self.custom_routing, a, b, self.rm, self.bridge)
                node_path = normalize_node_path(result, self.rm)

                if not node_path:
                    from_sec = self.bridge.get_section_for_node(a)
                    to_sec = self.bridge.get_section_for_node(b)
                    if from_sec is not None and to_sec is not None:
                        result = invoke_routing_strategy(
                            self.custom_routing, from_sec, to_sec, None)
                        sec_path = normalize_section_path(result, from_sec)
                        if sec_path:
                            node_path = self.bridge.section_route_to_node_route(
                                sec_path, from_sec_id=from_sec)
                            if node_path and node_path[0] != a:
                                node_path.insert(0, a)
                            if node_path and node_path[-1] != b:
                                node_path.append(b)
            except Exception as e:
                print(f"[amhs] ⚠️  custom_routing error → falling back to default routing: {e}")
                node_path = None
            if node_path:
                sec_path, durs = self._split_node_path_by_section(node_path)
                return (node_path, sec_path, durs)
        r = self._route_cache.get(key)
        if r is not None:
            return r

        # Node-to-node shortest path from a to b; the section sequence and the
        # per-section times are derived from it. (Routing between section endpoints
        # dropped the partial sections from a to its section exit and from the
        # destination section entry to b.) cost_search uses the C Dijkstra engine
        # when available — the same search the section-level routing ran.
        found = self.rm.pathfinder.cost_search(a, [b], context="AMHS_ROUTE")
        node_path = found.get(b, (0.0, 0.0, []))[2]

        if not node_path or len(node_path) < 2:
            r = ([], [], [])
        else:
            sec_path, durations = self._split_node_path_by_section(node_path)
            r = (node_path, sec_path, durations)

        self._route_cache[key] = r
        return r

    # ── Assignment ───────────────────────────────────────
    def _pop_idle(self, job: TransportJob) -> Optional[OHT]:
        """Take one OHT from the idle pool according to the strategy (None if none available)."""
        if not self.idle:
            return None
        target_sec = self.bridge.get_section_for_node(job.from_node)
        # Custom assignment takes precedence when present
        if self.custom_assignment is not None and target_sec is not None:
            idle_dict = {o.name: o for o in self.idle}
            try:
                selected = invoke_assignment_strategy(
                    self.custom_assignment, target_sec, list(self.idle),
                    self.rm, self.bridge, None)
                name = normalize_oht_selection(selected, idle_dict)
            except Exception as e:
                print(f"[amhs] ⚠️  custom_assignment error → falling back to fifo: {e}")
                name = None
            if name is not None:
                oht = idle_dict.get(name)
                if oht is not None:
                    try:
                        self.idle.remove(oht)
                        return oht
                    except ValueError:
                        pass
            # fallback
        if self.dispatch_strategy == 'fifo':
            return self.idle.pop(0)

        if target_sec is None:
            return self.idle.pop(0)
        idle_dict = {o.name: o for o in self.idle}
        name = self.dispatcher.dispatch(target_sec, idle_dict)
        if name is None:
            return None
        oht = self._oht_by_name.get(name)
        if oht is None:
            return None
        try:
            self.idle.remove(oht)
        except ValueError:
            return None
        return oht

    def request_transport(self, lot, from_node: str, to_node: str,
                          request_time: float, on_deliver: Callable):
        """The production layer issues a transport job."""
        job = TransportJob(lot, from_node, to_node, request_time, on_deliver)
        self.total_requested_jobs += 1
        job.count_for_stats = request_time >= self.measurement_start_time
        if job.count_for_stats and lot is not None:
            # total_jobs counts these once they are delivered
            self.measured_requested_jobs += 1
            name = getattr(lot, 'name', None)
            if isinstance(name, str):
                self.lot_requested[name] = self.lot_requested.get(name, 0) + 1
        if self.event_log is not None:
            self._log(request_time, 'request', None, job)
        if self.idle:
            oht = self._pop_idle(job)
            if oht is not None:
                if oht.cruising:
                    oht.deferred_job = job
                    if self.event_log is not None:
                        self._log(request_time, 'claim', oht, job)
                    if oht.name in self._blocked_since:
                        self._turn_waiting_cruiser(oht, request_time)
                    return
                self._assign(oht, job, request_time)
                if self.event_log is not None:
                    self._log_assign(request_time, oht, job)
                return
        self.pending.append(job)
        if job.count_for_stats:
            self.max_queue = max(self.max_queue, len(self.pending))

    def _log(self, t: float, event: str, oht: Optional[OHT], job: Optional[TransportJob],
             sec: Optional[int] = None, seconds: Optional[float] = None,
             held: Optional[int] = None):
        """Write a row of the event log. For a circulating OHT that has been given a
        transport, the row names that transport; the rows of a vehicle that moves
        without a lot (idle circulation, repositioning) name no transport."""
        if job is not None and getattr(job, 'cruise', False):
            job = oht.deferred_job if oht is not None else None
        if job is not None and job.lot is None:
            job = None
        self.event_log.write(
            t, 'amhs', event, oht=oht.name if oht is not None else '',
            lot=getattr(job, 'lot', None),
            from_node=job.from_node if job is not None else '',
            to_node=job.to_node if job is not None else '',
            section=sec,
            section_inflight=self.section_inflight.get(sec, 0) if sec is not None else None,
            section_waiting=len(self._waiting.get(sec, ())) if sec is not None else None,
            held_section=held, pending=len(self.pending), seconds=seconds)

    def _log_assign(self, t: float, oht: OHT, job: TransportJob):
        """The row of a vehicle that has just started on a transport (after _assign):
        the section is the first of its route, the one it starts in."""
        self._log(t, 'assign', oht, job, job.section_path[0], seconds=t - job.request_time)

    # ── Schedule the first transition after assignment ───
    def _assign(self, oht: OHT, job: TransportJob, now: float):
        """
        Assign job to oht. Concatenate the section paths of the empty leg and the loaded
        leg and schedule the first transition event. Subsequent transitions are chained
        by on_section_enter.
        """
        self._update_busy_time(now)
        oht.busy = True
        oht.status = "ASSIGNED"
        self._busy_count += 1
        job.assignment_time = now
        job.wait = now - job.request_time

        # empty leg (OHT→pickup) + loaded leg (pickup→destination)
        empty_nodes, empty_secs, empty_durs = self._route(oht.current_node, job.from_node)
        loaded_nodes, loaded_secs, loaded_durs = self._route(job.from_node, job.to_node)

        # Concatenate the two legs, removing the duplicated pickup section.
        # If the empty leg is empty (OHT already at the pickup position): pickup section = OHT current.
        if empty_secs and loaded_secs and empty_secs[-1] == loaded_secs[0]:
            # same section — its traversal time is the sum of empty + loaded
            merged_secs = empty_secs + loaded_secs[1:]
            merged_durs = empty_durs[:-1] + [empty_durs[-1] + loaded_durs[0]] + loaded_durs[1:]
            pickup_idx = len(empty_secs) - 1
        elif empty_secs and loaded_secs:
            # Section-level routes run between section endpoints, so the empty leg
            # often ends in a section adjacent to the one the loaded leg starts in.
            # Append the loaded leg as is; pickup = last section of the empty leg.
            merged_secs = empty_secs + loaded_secs
            merged_durs = empty_durs + loaded_durs
            pickup_idx = len(empty_secs) - 1
        elif not empty_secs and loaded_secs:
            merged_secs = list(loaded_secs)
            merged_durs = list(loaded_durs)
            pickup_idx = 0
        elif empty_secs and not loaded_secs:
            merged_secs = list(empty_secs)
            merged_durs = list(empty_durs)
            pickup_idx = len(empty_secs) - 1
        else:
            # both legs empty (OHT at the pickup and pickup == destination, or no
            # route) — immediate delivery
            merged_secs = [oht.current_section_id]
            merged_durs = [0.0]
            pickup_idx = 0

        job.section_path = merged_secs
        job.section_durations = merged_durs
        job.pickup_idx = pickup_idx
        if empty_nodes and loaded_nodes and empty_nodes[-1] == loaded_nodes[0]:
            job.node_path = empty_nodes + loaded_nodes[1:]
        else:
            job.node_path = empty_nodes + loaded_nodes
        job.empty_path = empty_nodes
        job.loaded_path = loaded_nodes
        # Per-leg free-flow times — split merged_durs at pickup_idx.
        # (An earlier version summed empty_durs+loaded_durs and double-counted the
        # pickup section's traversal time.)
        job.empty_t = sum(merged_durs[: pickup_idx + 1])
        job.loaded_t = sum(merged_durs[pickup_idx + 1:])
        job.free_flow = sum(merged_durs)
        # OHT load/unload handling — dwell in the pickup and destination sections
        if self.load_time_s is not None and job.lot is not None:
            load = self._handling_rng.uniform(*self.load_time_s)
            unload = self._handling_rng.uniform(*self.unload_time_s)
            last_idx = len(merged_secs) - 1
            job.section_extra = {pickup_idx: load}
            job.section_extra[last_idx] = job.section_extra.get(last_idx, 0.0) + unload
            job.handling_t = load + unload
            job.free_flow += job.handling_t

        # The OHT is considered to be in section_path[0] already (it stayed there while idle).
        # Keep the convention that idle OHTs are not counted in the section occupancy —
        # +1 only when a transport *starts*. So section_path[0] (start section) gets +1 too.
        first_sec = merged_secs[0]
        self._add_inflight(first_sec, oht_name=oht.name)
        job.current_idx = 0
        # pickup_idx == 0 (OHT already in the pickup section) → LOADED on entry.
        if pickup_idx == 0:
            oht.status = "LOADED"

        # traversal time of the start section (inside it, up to the next section boundary)
        first_dur = merged_durs[0] * self._congestion_multiplier(first_sec)
        # the first section's traversal time must also go into the per-leg actual statistics.
        if 0 <= pickup_idx:
            job.empty_actual += first_dur
        else:
            job.loaded_actual += first_dur
        next_t = now + first_dur + job.section_extra.get(0, 0.0)

        # schedule the first transition — with a single-section path, arrive directly
        if len(merged_secs) == 1:
            self.instance.add_event(ArriveEvent(next_t, self, oht, job))
        else:
            self.instance.add_event(
                SectionEnterEvent(next_t, self, oht, job, next_idx=1))

    # ── Transition handling ──────────────────────────────
    def _add_inflight(self, sec: int, oht_name: Optional[str] = None):
        c = self.section_inflight.get(sec, 0) + 1
        self.section_inflight[sec] = c
        if self.congestion_model == 'queue' and oht_name is not None:
            self._section_vehicles[sec].add(oht_name)
        if c > self.max_node_inflight:
            self.max_node_inflight = c
        # Always synchronise the shared bridge congestion counter.
        # CongestionAwareStrategy (the strategy used by route.Dispatcher) reads
        # bridge.get_section_congestion(), so the actual in-flight occupancy must be
        # reflected even with routing_model='off' — otherwise '--strategy congestion'
        # degenerates to nearest.
        # node.traffic_penalty is updated only when dynamic (preserves static-routing semantics).
        self.bridge.on_oht_enter_section(
            sec, update_penalty=(self.routing_model == 'dynamic'))
        # Cache invalidation under dynamic routing
        self._on_enter_section_dynamic(sec)

    def _remove_inflight(self, sec: int, now: Optional[float] = None,
                         oht_name: Optional[str] = None):
        c = self.section_inflight.get(sec, 0)
        if c > 0:
            self.section_inflight[sec] = c - 1
        if self.congestion_model == 'queue' and oht_name is not None:
            self._section_vehicles[sec].discard(oht_name)
        # Always synchronise the bridge congestion counter (see _add_inflight above)
        self.bridge.on_oht_leave_section(
            sec, update_penalty=(self.routing_model == 'dynamic'))
        # Cache invalidation under dynamic routing
        self._on_leave_section_dynamic(sec)
        # 'queue' — space freed up, so wake the head of this section's entry queue.
        if self.congestion_model == 'queue' and now is not None:
            self._wake_waiters(sec, now)

    def _congestion_multiplier(self, sec: int) -> float:
        """Traversal-time multiplier at entry — branches on congestion_model."""
        model = self.congestion_model
        if model == 'off' or model == 'queue':
            # the queue model has no delay correction — congestion is expressed by blocking only.
            return 1.0
        if model == 'section_local':
            return 1.0 + self.congestion_alpha * self.section_inflight.get(sec, 0)
        if model == 'global_tip':
            # LogiFabSim B — global TIP/TIP_max form. TIP_max = num_oht (all OHTs in flight).
            tip_ratio = self._busy_count / self._num_oht if self._num_oht else 0.0
            return 1.0 + self.congestion_alpha * tip_ratio
        return 1.0

    # KPI snapshot interval (in transition counts)
    _KPI_SNAPSHOT_EVERY = 200

    def _snapshot_kpi(self, t: float):
        """Append a KPI snapshot at the current sim time to the time series."""
        inflight_sum = sum(self.section_inflight.values())
        self.kpi_snapshots.append((
            t,
            self._busy_count,
            inflight_sum,
            len(self.pending),
            self._delivered_count,
            self.max_node_inflight,
        ))

    def on_section_enter(self, instance, oht: OHT, job: TransportJob,
                          next_idx: int, t: float, force: bool = False):
        """OHT transitions into the next section. Update occupancy + determine traversal time.

        In the 'queue' model, if the target section is full the OHT cannot enter and is
        put on the FIFO wait queue (keeping its previous section occupancy). force=True is
        the forced admission of a deadlock check — it skips the capacity check.
        """
        self._update_busy_time(t)

        # A circulating OHT that has been given a job turns into the first section of
        # the job's route here, so that it enters it through the capacity check below
        # (or by force, when a deadlock check lets it through).
        if oht.deferred_job is not None and getattr(job, 'cruise', False):
            node = self.bridge.get_entry_node(job.section_path[next_idx])
            first = self._job_first_section(node, oht.deferred_job) if node else None
            if first is not None and first == job.section_path[next_idx - 1]:
                # the route starts in the section the OHT is in: take the job here
                oht.current_node = node
                self._remove_inflight(first, oht_name=oht.name)
                self._take_deferred_job(oht, t)
                self._wake_waiters(first, t)
                return
            if first is not None and first != job.section_path[next_idx]:
                job.section_path = job.section_path[:next_idx] + [first]
                job.section_durations = job.section_durations[:next_idx] + [0.0]

        prev_sec = job.section_path[next_idx - 1]
        new_sec = job.section_path[next_idx]

        # ── 'queue' — capacity check. If full, block entry + wait FIFO ──
        if self.congestion_model == 'queue' and not force:
            cap = self.section_capacity.get(new_sec, 1)
            if self.section_inflight.get(new_sec, 0) >= cap:
                self._waiting[new_sec].append((oht, job, next_idx))
                self._blocked_since[oht.name] = (new_sec, t)
                if t >= self.measurement_start_time:
                    if getattr(job, 'cruise', False) and oht.deferred_job is None:
                        self.cruise_blocked_events += 1
                    else:
                        self.total_blocked_events += 1
                        self.blocked_by_section[new_sec] = \
                            self.blocked_by_section.get(new_sec, 0) + 1
                if self.event_log is not None:
                    self._log(t, 'block', oht, job, new_sec, held=prev_sec)
                self._schedule_deadlock_check(t)
                return

        self.total_transitions += 1
        # Periodic KPI snapshot (only when record_trajectory is ON)
        if (self.record_trajectory
                and self.total_transitions % self._KPI_SNAPSHOT_EVERY == 0):
            self._snapshot_kpi(t)

        # Occupancy update — the new +1 comes *first* (in queue mode releasing prev
        # triggers a wake cascade, so claim the new_sec slot we just capacity-checked
        # before another vehicle can grab it). prev != new, so the delay-model
        # computation is unaffected.
        self._add_inflight(new_sec, oht_name=oht.name)
        if self.event_log is not None and self.event_log.sections:
            # before the section left is released: the vehicles that lets in come after
            self._log(t, 'enter', oht, job, new_sec)
        self._remove_inflight(prev_sec, now=t, oht_name=oht.name)

        oht.current_section_id = new_sec
        oht.time_enter_current_section = t  # for viewer interpolation
        job.current_idx = next_idx

        # A circulating OHT takes its assigned job here, starting from this section.
        if getattr(job, 'cruise', False):
            entry = self.bridge.get_entry_node(new_sec)
            if entry:
                oht.current_node = entry
            if oht.deferred_job is not None:
                # _assign counts the OHT into the first section of its route again
                self._remove_inflight(new_sec, oht_name=oht.name)
                self._take_deferred_job(oht, t)
                self._wake_waiters(new_sec, t)    # in case that route starts elsewhere
                return

        # state transition on entering the pickup section
        if next_idx == job.pickup_idx and oht.status == "ASSIGNED":
            oht.status = "LOADED"

        # traversal time of the new section — reflects occupancy *at entry* (including the +1 just made)
        base_dur = job.section_durations[next_idx]
        actual_dur = base_dur * self._congestion_multiplier(new_sec)
        # accumulate actual time per leg (statistics)
        if next_idx <= job.pickup_idx:
            job.empty_actual += actual_dur
        else:
            job.loaded_actual += actual_dur

        next_t = t + actual_dur + job.section_extra.get(next_idx, 0.0)
        last_idx = len(job.section_path) - 1
        if next_idx == last_idx:
            self.instance.add_event(ArriveEvent(next_t, self, oht, job))
        else:
            self.instance.add_event(
                SectionEnterEvent(next_t, self, oht, job, next_idx + 1))

    def on_arrive(self, instance, oht: OHT, job: TransportJob, t: float):
        """Traversal of the last section finished — delivery complete + OHT recycled."""
        self._update_busy_time(t)
        if getattr(job, 'cruise', False):
            self._on_cruise_arrive(oht, job, t)
            return
        # Release the last section's occupancy (an OHT that goes idle after arrival is
        # assumed to occupy nothing — consistent with the +1 again at _assign). Under
        # idle circulation the OHT drives on from here, so it keeps its place.
        last_sec = job.section_path[job.current_idx]
        stays = self.idle_positioning == 'circulate' and self._circulating
        if self.event_log is not None:
            # before the section is released: the vehicles that lets in come after
            if job.lot is not None:
                self._log(t, 'deliver', oht, job, last_sec, seconds=t - job.assignment_time)
            elif self.event_log.sections and not stays:
                self._log(t, 'park', oht, job, last_sec)     # end of a repositioning move
        if not stays:
            self._remove_inflight(last_sec, now=t, oht_name=oht.name)

        job.dur = t - job.assignment_time
        if job.count_for_stats and job.lot is not None:
            self.total_jobs += 1
            self.total_transport_time += job.dur
            self.total_free_flow += job.free_flow
            self.total_handling_time += job.handling_t
            self.total_wait_for_oht += job.wait
            self.delivery_samples.append(job.wait + job.dur)
            self.transport_samples.append(job.dur)
            self._count_for_lot(job, self.delivery_samples[-1])
            if job.empty_actual > 0 or job.loaded_actual > 0:
                self.total_empty_time += job.empty_actual
                self.total_loaded_time += job.loaded_actual
            elif job.free_flow:
                empty_ratio = job.empty_t / job.free_flow
                self.total_empty_time += job.dur * empty_ratio
                self.total_loaded_time += job.dur * (1.0 - empty_ratio)

        # Trajectory recording — repositions (lot=None) are not added to the trajectory.
        if self.record_trajectory and job.lot is not None:
            # Actual time split: the accumulation up to the end of the empty leg is in job.empty_actual (else free-flow ratio)
            if job.empty_actual > 0 or job.loaded_actual > 0:
                empty_dur = job.empty_actual
                loaded_dur = job.loaded_actual
            else:
                # fallback — short single-section trip
                empty_dur = job.dur * (job.empty_t / job.free_flow if job.free_flow else 0.5)
                loaded_dur = job.dur - empty_dur
            self.trip_log.append({
                'oht_id': oht.name,
                'request_time': job.request_time,
                'assignment_time': job.assignment_time,
                'delivery_time': t,
                'empty_path': list(job.empty_path),
                'loaded_path': list(job.loaded_path),
                'empty_duration': empty_dur,
                'loaded_duration': loaded_dur,
                'congestion': (job.dur / job.free_flow) if job.free_flow else 1.0,
                'lot_name': getattr(job.lot, 'name', '') or '',
                'blocked_s': job.blocked_s,
            })

        # Increment the delivered count (excluding repositions)
        if job.lot is not None:
            self._delivered_count += 1

        # production-layer callback
        job.on_deliver(t, job.dur)

        # the OHT idles at the destination node/section
        oht.current_node = job.to_node
        # the section the OHT drove last; to_node can be a boundary node listed in
        # several sections, and the node map may name one the route never entered
        new_sec = job.section_path[-1] if job.section_path \
            else self.bridge.get_section_for_node(job.to_node)
        if new_sec is not None:
            oht.current_section_id = new_sec
        oht.time_enter_current_section = t  # for viewer interpolation (arrival = section entry)
        oht.busy = False
        oht.status = "IDLE"
        self._busy_count -= 1

        # if jobs are pending, assign the next one immediately
        if self.pending:
            if stays:
                # _assign counts the OHT into the first section of its route again
                self._remove_inflight(last_sec, oht_name=oht.name)
            waiting_job = self.pending.popleft()
            self._assign(oht, waiting_job, t)
            if self.event_log is not None:
                self._log_assign(t, oht, waiting_job)
            if stays:
                self._wake_waiters(last_sec, t)   # in case that route starts elsewhere
        else:
            self.idle.append(oht)
            if stays:
                oht.circ_pos = None   # back to the ring by the shortest route
                self._start_cruise(oht, t, held=last_sec)

    # ── Custom strategy plugin registration ─────────
    def set_custom_strategies(self, *,
                              assignment=None, idle_positioning=None,
                              routing=None):
        """
        Inject objects loaded by strategy_loader into the amhs hooks.

        - assignment       : replaces the dispatcher delegation in _pop_idle. select(...)
        - idle_positioning : replaces the sparse selection in _start_reposition. plan_reposition(...)
        - routing          : bypasses the pathfinder in _route. get_route(...)
        None leaves the hook unchanged.
        """
        if assignment is not None:
            self.custom_assignment = assignment
        if idle_positioning is not None:
            self.custom_idle = idle_positioning
        if routing is not None:
            self.custom_routing = routing
            # invalidate the caches when routing changes
            self._route_cache.clear()
            self.bridge.clear_route_cost_cache()

    # ── Dynamic routing — traffic_penalty update + cache invalidation ──
    def _on_enter_section_dynamic(self, sec: int):
        """Only when routing_model='dynamic' — invalidate the routing caches.

        The congestion counter/penalty were already updated in _add_inflight. Here we
        only clear the caches so that node.traffic_penalty changes reach the pathfinder cost.
        """
        if self.routing_model != 'dynamic':
            return
        self._route_cache.clear()
        self.bridge.clear_route_cost_cache()

    def _on_leave_section_dynamic(self, sec: int):
        if self.routing_model != 'dynamic':
            return
        self._route_cache.clear()
        self.bridge.clear_route_cost_cache()

    # ── 'queue' model: wait-queue wake + deadlock handling ───
    def _wake_waiters(self, sec: int, now: float):
        """Admit vehicles from the head of the FIFO queue when space frees up in sec.

        The admitted vehicle's on_section_enter releases its previous section and calls
        _wake_waiters again, so the release of blocking cascades upstream.
        """
        q = self._waiting.get(sec)
        if not q:
            return
        cap = self.section_capacity.get(sec, 1)
        while q and self.section_inflight.get(sec, 0) < cap:
            oht, job, next_idx = q.popleft()
            _, since = self._blocked_since.pop(oht.name, (sec, now))
            self._count_blocked_time(oht, job, sec, since, now)
            if self.event_log is not None:
                self._log(now, 'resume', oht, job, sec, seconds=now - since,
                          held=job.section_path[next_idx - 1])
            self.on_section_enter(self.instance, oht, job, next_idx, now)

    def _count_blocked_time(self, oht: OHT, job: TransportJob, sec: int,
                            since: float, now: float):
        """Book a finished wait. A circulating OHT waits as an idle vehicle until it
        is given a job; from then on its waits are those of a transport."""
        if now < self.measurement_start_time:
            return
        waited = now - since
        given = oht.deferred_job if getattr(job, 'cruise', False) else job
        if given is None:
            self.cruise_blocked_time += waited
            return
        # a circulating OHT that was given its job while it stood waiting: the part of
        # the wait before that was the wait of an idle vehicle
        idle = 0.0
        if given is not job:
            idle = min(max(given.request_time - since, 0.0), waited)
            self.cruise_blocked_time += idle
        self.total_blocked_time += waited - idle
        self.blocked_time_by_section[sec] = \
            self.blocked_time_by_section.get(sec, 0.0) + (waited - idle)
        given.blocked_s += waited - idle      # and on the transport that waited

    def _count_for_lot(self, job: TransportJob, delivery: float):
        """Add a delivered transport to the statistics of its lot name (co-simulation)."""
        name = getattr(job.lot, 'name', None)
        if not isinstance(name, str):
            return
        stats = self.lot_stats.get(name)
        if stats is None:
            stats = self.lot_stats[name] = {'jobs': 0, 'transport': 0.0, 'wait': 0.0,
                                            'blocked': 0.0, 'blocked_jobs': 0, 'delivery': []}
        stats['jobs'] += 1
        stats['transport'] += job.dur
        stats['wait'] += job.wait
        stats['blocked'] += job.blocked_s
        stats['blocked_jobs'] += job.blocked_s > 0
        stats['delivery'].append(delivery)

    def _schedule_deadlock_check(self, now: float):
        """Plan the next deadlock check, deadlock_check_interval_s from now, unless one
        is planned already. With an interval of 0 there is none: a circle of waiting
        vehicles that cannot open by itself then stays to the end of the run."""
        if self._deadlock_check_pending or self.instance is None:
            return
        interval = self.deadlock_check_interval_s
        if interval is None:
            interval = self.DEADLOCK_CHECK_INTERVAL_S
        if interval <= 0:
            return
        self._deadlock_check_pending = True
        self.instance.add_event(DeadlockCheckEvent(now + interval, self))

    def check_deadlocks(self, t: float):
        """Find wait-for cycles among blocked vehicles and let one vehicle of each in by forced admission.

        A blocked vehicle w (occupying P, waiting to enter T) can be blocked forever only
        when *all* occupants of T are blocked vehicles (a moving vehicle has an exit event
        scheduled and will eventually free its slot). Under that condition, build edges
        w → (occupants of T); if a cycle is found, force the longest-waiting vehicle in
        the cycle to enter regardless of capacity (counted as deadlock_forced).
        """
        self._deadlock_check_pending = False
        if not self._blocked_since:
            return

        # Forced admission changes _blocked_since through the wake cascade, so repeat
        # until no cycle remains (bounded by the number of blocked vehicles).
        for _ in range(len(self._blocked_since) + 1):
            victim = self._find_deadlock_victim()
            if victim is None:
                break
            self._force_admit(victim, t)

        if self._blocked_since:
            self._schedule_deadlock_check(t)

    def _find_deadlock_victim(self) -> Optional[str]:
        """Find one wait-for cycle and return the name of the longest-waiting OHT in it.

        Which cycle is found first decides the victim, so the search must not depend
        on set iteration order (str hashes change with PYTHONHASHSEED): start nodes
        follow _blocked_since insertion order and edges are sorted by name.
        """
        blocked = set(self._blocked_since)
        adj: Dict[str, List[str]] = {}
        for name, (target, _since) in self._blocked_since.items():
            occupants = self._section_vehicles.get(target, set())
            # if any occupant is moving (not blocked), it can resolve naturally — no edge
            if occupants and occupants <= blocked:
                adj[name] = sorted(occupants)
            else:
                adj[name] = []

        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n: WHITE for n in self._blocked_since}
        for start in self._blocked_since:
            if color[start] != WHITE:
                continue
            stack: List[Tuple[str, int]] = [(start, 0)]
            path: List[str] = []
            while stack:
                node, ei = stack.pop()
                if ei == 0:
                    color[node] = GRAY
                    path.append(node)
                edges = adj.get(node, [])
                advanced = False
                for i in range(ei, len(edges)):
                    nxt = edges[i]
                    if color.get(nxt, BLACK) == GRAY:
                        # cycle found — the members are the path entries from nxt onwards
                        cycle = path[path.index(nxt):]
                        return min(
                            cycle, key=lambda n: self._blocked_since[n][1])
                    if color.get(nxt, BLACK) == WHITE:
                        stack.append((node, i + 1))
                        stack.append((nxt, 0))
                        advanced = True
                        break
                if not advanced:
                    color[node] = BLACK
                    path.pop()
        return None

    def _force_admit(self, name: str, t: float):
        """Forced entry of a deadlock check — take vehicle name off the wait queue and admit it regardless of capacity."""
        target, since = self._blocked_since.pop(name, (None, t))
        if target is None:
            return
        q = self._waiting.get(target)
        entry = None
        if q:
            for item in q:
                if item[0].name == name:
                    entry = item
                    break
            if entry is not None:
                q.remove(entry)
        if entry is None:
            return
        oht, job, next_idx = entry
        self._count_blocked_time(oht, job, target, since, t)
        self.deadlock_forced += 1
        if self.event_log is not None:
            self._log(t, 'force', oht, job, target, seconds=t - since,
                      held=job.section_path[next_idx - 1])
        self.on_section_enter(self.instance, oht, job, next_idx, t, force=True)

    # ── Idle circulation ─────────────────────────────
    def schedule_circulation_start(self, at_time: float):
        if self.idle_positioning != 'circulate' or self.instance is None:
            return
        self.instance.add_event(CirculationStartEvent(at_time, self))

    def start_circulation(self, now: float):
        """Send the idle OHTs to the outer ring, as many as circulation_limit allows."""
        self._update_busy_time(now)
        self._circulating = True
        for oht in list(self.idle):
            if not oht.cruising:
                self._start_cruise(oht, now)

    def circulation_limit(self) -> int:
        """How many OHTs may circulate at once: a share of the places on the ring.

        More circulating OHTs than the ring has places would bring the whole layout to
        a standstill, so the rest stay parked. Only the queue model has places.
        """
        if self._circ_limit is None:
            self._circ_limit = self._num_oht
            if self.congestion_model == 'queue':
                ring = self.circulation_ring
                on_ring = set(self._split_node_path_by_section(ring + ring[:1])[0])
                places = sum(self.section_capacity.get(sec, 1) for sec in on_ring)
                self._circ_limit = max(1, int(self.CIRCULATION_FILL * places))
        return self._circ_limit

    def _ring_entry(self, node: str) -> Tuple[Optional[int], List[str]]:
        """(ring position, node path to it) of the ring node that is nearest by route."""
        at = self._circ_first.get(node)
        if at is not None:
            return at, []
        entry = self._circ_entry.get(node)
        if entry is None:
            found = self.rm.pathfinder.cost_search(node, list(self._circ_first),
                                                   context="AMHS_ROUTE")
            entry, best = (None, []), float('inf')
            for target, idx in self._circ_first.items():
                cost, _dist, path = found.get(target, (best, 0.0, []))
                if len(path) >= 2 and cost < best:
                    entry, best = (idx, path), cost
            self._circ_entry[node] = entry
        return entry

    def _cruise_leg(self, oht: OHT):
        """(nodes, sections, durations, end position) of the OHT's next cruise leg.

        On the ring a leg follows the ring's own rails to the next stop, so a cruising
        OHT never cuts through the inside of the fab. An OHT that is off the ring (at
        the start, or after a delivery) first takes the shortest route onto it.
        """
        ring = self.circulation_ring
        start, approach = oht.circ_pos, []
        if start is None:
            start, approach = self._ring_entry(oht.current_node)
            if start is None:
                return None
        key = (oht.current_node, start)
        leg = self._cruise_routes.get(key)
        if leg is None:
            end = next((s for s in self._circ_stops if s > start), self._circ_stops[0])
            span = (end - start) % len(ring) or len(ring)
            nodes = approach[:-1] + [ring[(start + k) % len(ring)] for k in range(span + 1)]
            leg = (nodes, *self._split_node_path_by_section(nodes), end)
            self._cruise_routes[key] = leg
        return leg

    def _start_cruise(self, oht: OHT, now: float, held: Optional[int] = None):
        """Drive to the next stop on the ring. The OHT stays in the idle pool and can be assigned.

        ``held`` is the section the OHT still occupies when one cruise leg follows
        another. It keeps that place and enters the next section through the normal
        capacity check, like any moving OHT. A parked OHT (held is None) occupies
        nothing and joins its section the way a newly assigned OHT does.
        """
        leg = self._cruise_leg(oht) if self.circulation_ring else None
        if not oht.cruising and self._cruising_count >= self.circulation_limit():
            leg = None
        if not leg or not leg[1]:
            # the ring is as full as it may get, or there is no route to it from here:
            # remain parked, like idle_positioning='off'
            if oht.cruising:
                self._cruising_count -= 1
            oht.cruising = False
            if held is not None:
                if self.event_log is not None and self.event_log.sections:
                    self._log(now, 'park', oht, None, held)
                self._remove_inflight(held, now=now, oht_name=oht.name)
            return
        nodes, secs, durs, oht.circ_pos = leg
        job = TransportJob(None, oht.current_node, nodes[-1], now, lambda dt, dur: None)
        job.cruise = True
        job.count_for_stats = False
        job.assignment_time = now
        job.section_path = secs
        job.section_durations = durs
        job.node_path = nodes
        job.free_flow = sum(durs)
        job.current_idx = 0
        if not oht.cruising:
            self._cruising_count += 1
        oht.cruising = True
        self.total_cruise_legs += 1
        if held is not None and held != secs[0]:
            # the leg starts in the next section: wait for room there, holding this one
            job.section_path = [held] + secs
            job.section_durations = [0.0] + durs
            self.on_section_enter(self.instance, oht, job, 1, now)
            return
        if held is None:
            self._add_inflight(secs[0], oht_name=oht.name)
            if self.event_log is not None and self.event_log.sections:
                self._log(now, 'enter', oht, job, secs[0])   # a parked vehicle sets out
        next_t = now + durs[0] * self._congestion_multiplier(secs[0])
        if len(secs) == 1:
            self.instance.add_event(ArriveEvent(next_t, self, oht, job))
        else:
            self.instance.add_event(
                SectionEnterEvent(next_t, self, oht, job, next_idx=1))

    def _job_first_section(self, node: str, job: TransportJob) -> Optional[int]:
        """First section of the route that _assign builds for ``job`` from ``node``."""
        secs = self._route(node, job.from_node)[1] or self._route(job.from_node, job.to_node)[1]
        return secs[0] if secs else None

    def _take_deferred_job(self, oht: OHT, t: float):
        job = oht.deferred_job
        oht.deferred_job = None
        oht.cruising = False
        self._cruising_count -= 1
        oht.circ_pos = None
        self._assign(oht, job, t)
        if self.event_log is not None:
            self._log_assign(t, oht, job)

    def _turn_waiting_cruiser(self, oht: OHT, t: float):
        """A circulating OHT that is given a job while it waits for room on the ring
        waits for the first section of the job's route instead."""
        target, since = self._blocked_since[oht.name]
        entry = next((e for e in self._waiting[target] if e[0] is oht), None)
        if entry is None:
            return
        node = self.bridge.get_entry_node(target)
        first = self._job_first_section(node, oht.deferred_job) if node else None
        if first is None or first == target:
            return
        self._waiting[target].remove(entry)
        del self._blocked_since[oht.name]
        if t >= self.measurement_start_time:
            self.cruise_blocked_time += t - since      # waited as an idle vehicle so far
        if self.event_log is not None:
            # this wait was that of an idle vehicle, and is booked so: the row names no lot
            self._log(t, 'resume', oht, None, target, seconds=t - since,
                      held=entry[1].section_path[entry[2] - 1])
        self.on_section_enter(self.instance, oht, entry[1], entry[2], t)

    def _on_cruise_arrive(self, oht: OHT, job: TransportJob, t: float):
        """End of a cruise leg: the OHT keeps its section and goes on, or takes its job."""
        held = job.section_path[job.current_idx]
        oht.current_node = job.to_node
        oht.current_section_id = held
        oht.time_enter_current_section = t
        if oht.deferred_job is None:
            self._start_cruise(oht, t, held=held)
            return
        first = self._job_first_section(oht.current_node, oht.deferred_job)
        if first is None or first == held:
            # _assign counts the OHT into the first section of its route again
            self._remove_inflight(held, oht_name=oht.name)
            self._take_deferred_job(oht, t)
            self._wake_waiters(held, t)
        else:
            # the job's route starts in the next section: enter it like any moving OHT,
            # holding this one meanwhile; the job is taken on entry
            hop = TransportJob(None, oht.current_node, oht.current_node, t,
                               lambda dt, dur: None)
            hop.cruise = True
            hop.count_for_stats = False
            hop.section_path = [held, first]
            hop.section_durations = [0.0, 0.0]
            self.on_section_enter(self.instance, oht, hop, 1, t)

    # ── Idle vehicle positioning ─────────────────────
    def _build_adjacency(self):
        """section_id → list of adjacent section_ids, inferred from the graph edges of the nodes in each section."""
        self.adjacency.clear()
        get_sec = self.bridge.get_section_for_node
        for sec_id, node_names in self.bridge.section_to_nodes.items():
            neighbors: Set[int] = set()
            for nname in node_names:
                n = self.rm.network.nodes.get(nname)
                if n is None:
                    continue
                for next_name in n.move_in_times.keys():
                    next_sec = get_sec(next_name)
                    if next_sec is not None and next_sec != sec_id:
                        neighbors.add(next_sec)
            self.adjacency[sec_id] = list(neighbors)

    def schedule_first_reposition(self, now: float):
        """First call after instance injection. Registers the first RepositionTickEvent on the queue."""
        if self.idle_positioning in ('off', 'circulate') or self.instance is None:
            return
        self.instance.add_event(RepositionTickEvent(
            now + self.reposition_interval_s, self))

    def tick_reposition(self, now: float):
        """Periodic reposition tick — move some IDLE OHTs to sparse adjacent sections."""
        self._update_busy_time(now)
        if self.idle_positioning == 'off':
            return
        if not self.idle:
            self._schedule_next_repo_tick(now)
            return

        # try to move idle OHTs in sections with high section_inflight first
        candidates = sorted(
            self.idle,
            key=lambda o: -self.section_inflight.get(o.current_section_id, 0))
        moved = 0
        # consider a wider candidate set but cap by the number of successful repositions
        for oht in candidates[: self.reposition_per_tick * 3]:
            if moved >= self.reposition_per_tick:
                break
            if self._start_reposition(oht, now):
                moved += 1

        self._schedule_next_repo_tick(now)

    def _schedule_next_repo_tick(self, now: float):
        self.instance.add_event(RepositionTickEvent(
            now + self.reposition_interval_s, self))

    def _normalize_reposition_target(self, result) -> Optional[int]:
        if result is None:
            return None
        if isinstance(result, int):
            return result
        if isinstance(result, str):
            node_sec = self.bridge.get_section_for_node(result)
            if node_sec is not None:
                return node_sec
            text = result.strip()
            if text.lower().startswith("sec"):
                text = text[3:]
            try:
                return int(text)
            except ValueError:
                return None

        path = normalize_section_path(result, None)
        return path[0] if path else None

    def _start_reposition(self, oht: OHT, now: float) -> bool:
        """Move the OHT 1 hop to an adjacent sparse section (True on success)."""
        cur = oht.current_section_id
        # Custom idle_positioning takes precedence
        best_sec: Optional[int] = None
        if self.custom_idle is not None:
            try:
                result = invoke_idle_positioning_strategy(
                    self.custom_idle, oht, now, oht.current_node,
                    self.rm, self.bridge, None, None)
                best_sec = self._normalize_reposition_target(result)
            except Exception as e:
                print(f"[amhs] ⚠️  custom_idle error → falling back to spread: {e}")
                best_sec = None

        if best_sec is None:
            neighbors = self.adjacency.get(cur, ())
            if not neighbors:
                return False
            recent = self._recent_repo_sec.get(oht.name)
            cur_cong = self.section_inflight.get(cur, 0)
            # adjacent candidates — fewer inflight than the own section and not visited recently
            best_cong = cur_cong  # only equal or fewer
            for s in neighbors:
                if recent is not None and s in recent:
                    continue
                c = self.section_inflight.get(s, 0)
                if c < best_cong:
                    best_cong = c
                    best_sec = s
        if best_sec is None:
            return False

        target_node = (self.bridge.get_entry_node(best_sec)
                       or self.bridge.get_exit_node(best_sec))
        if not target_node:
            return False

        # remove from the idle pool
        try:
            self.idle.remove(oht)
        except ValueError:
            return False

        # mini reposition job — lot=None, on_deliver = no-op
        rjob = TransportJob(
            lot=None, from_node=oht.current_node, to_node=target_node,
            request_time=now, on_deliver=lambda dt, dur: None)
        rjob.count_for_stats = False
        self._recent_repo_sec[oht.name].append(best_sec)
        self._assign_reposition(oht, rjob, now)
        return True

    def _assign_reposition(self, oht: OHT, job: TransportJob, now: float):
        """Simplified _assign for repositioning only — empty leg only, no pickup."""
        self._update_busy_time(now)
        oht.busy = True
        oht.status = "REPOSITIONING"
        self._busy_count += 1
        job.assignment_time = now
        job.wait = 0.0

        nodes, secs, durs = self._route(oht.current_node, job.to_node)
        if not secs:
            # cannot move — return to idle immediately
            oht.busy = False
            oht.status = "IDLE"
            self._busy_count -= 1
            self.idle.append(oht)
            return

        job.section_path = secs
        job.section_durations = durs
        job.pickup_idx = -1            # no pickup event occurs
        job.node_path = nodes
        job.empty_path = nodes
        job.loaded_path = []
        job.empty_t = sum(durs)
        job.loaded_t = 0.0
        job.free_flow = job.empty_t

        first_sec = secs[0]
        self._add_inflight(first_sec, oht_name=oht.name)
        if self.event_log is not None and self.event_log.sections:
            self._log(now, 'enter', oht, job, first_sec)     # a parked vehicle sets out
        job.current_idx = 0

        first_dur = durs[0] * self._congestion_multiplier(first_sec)
        job.empty_actual += first_dur
        next_t = now + first_dur

        self.total_repositions += 1
        if len(secs) == 1:
            self.instance.add_event(ArriveEvent(next_t, self, oht, job))
        else:
            self.instance.add_event(
                SectionEnterEvent(next_t, self, oht, job, next_idx=1))
