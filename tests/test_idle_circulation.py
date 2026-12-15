"""Tests for idle circulation of AMHSExecutor, the default idle behaviour of the runners.

Idle OHTs circulate on the outermost rails of the layout, found from node coordinates
and links only. The executor tests use the real SMAT2022 rail with no from-to demand,
so the transports in each test are the ones it requests.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ufast.cosim.fromto_amhs import setup_fromto_amhs  # noqa: E402
from ufast.common.fromto_parser import load_fromto  # noqa: E402
from ufast.cosim.idle_circulation import outer_ring, ring_stops  # noqa: E402
from ufast.cosim.vehicle import load_vehicle_spec  # noqa: E402
from ufast.route import RouteManager, SectionNodeBridge  # noqa: E402

DATASET = Path(__file__).resolve().parent.parent / "dataset"
RAIL = DATASET / "SMAT2022.rail"


def _network(rail):
    rm = RouteManager()
    rm.load_from_rail(str(rail))
    rm.initialize(line_speed=1.0, curve_speed=1.0)
    return rm


def _setup(num_oht=8, strategy='nearest', rail=RAIL, demand=(), **kw):
    rm = _network(rail)
    bridge = SectionNodeBridge(rm)
    bridge.build_mapping()
    spec = load_vehicle_spec()
    return setup_fromto_amhs(
        rm, bridge, spec.kinematics(), list(demand), num_oht, 3600.0, amhs_strategy=strategy,
        oht_footprint_mm=spec.footprint_mm, line_speed_mm_s=spec.line_speed_mm_s,
        curve_speed_mm_s=spec.curve_speed_mm_s, **kw)


def _circulating(num_oht=8, **kw):
    amhs, heap = _setup(num_oht, idle_positioning='circulate', **kw)
    return amhs, heap


def _moving_count(amhs):
    return sum(amhs.section_inflight.values())


def _sketch(points, links, two_way=()):
    """A rail network with only what outer_ring reads: coordinates and directed links."""
    nodes = {name: SimpleNamespace(x=x, y=y, use=True) for name, (x, y) in points.items()}
    return SimpleNamespace(
        nodes=nodes, disabled_nodes=[],
        links=[SimpleNamespace(from_node=a, to_node=b, two_way=(a, b) in two_way)
               for a, b in links])


SQUARE = {'a': (0, 0), 'b': (10, 0), 'c': (10, 10), 'd': (0, 10)}
LOOP = [('a', 'b'), ('b', 'c'), ('c', 'd'), ('d', 'a')]


@pytest.mark.parametrize('rail', ['SMAT2022.rail', 'case1.rail'])
def test_outer_ring_is_a_one_way_loop_around_the_whole_layout(rail):
    net = _network(DATASET / rail).network
    ring = outer_ring(net)
    links = {(link.from_node, link.to_node) for link in net.links}
    assert len(set(ring)) == len(ring)
    assert all((ring[i], ring[(i + 1) % len(ring)]) in links for i in range(len(ring)))
    for axis in ('x', 'y'):
        every = [getattr(n, axis) for n in net.nodes.values()]
        on_ring = [getattr(net.nodes[n], axis) for n in ring]
        assert (min(on_ring), max(on_ring)) == (min(every), max(every))


def test_outer_ring_leaves_out_inner_rails_and_dead_end_branches():
    points = dict(SQUARE, m=(5, 0), n=(5, 10), stub=(15, 12))
    links = [('a', 'm'), ('m', 'b'), ('b', 'c'), ('c', 'n'), ('n', 'd'), ('d', 'a'),
             ('m', 'n'),                      # shortcut through the middle
             ('c', 'stub')]                   # fab-out stub: a dead end
    assert outer_ring(_sketch(points, links)) == ['a', 'm', 'b', 'c', 'n', 'd']


def test_outer_ring_follows_the_direction_of_travel():
    clockwise = [('a', 'd'), ('d', 'c'), ('c', 'b'), ('b', 'a')]
    assert outer_ring(_sketch(SQUARE, clockwise)) == ['a', 'd', 'c', 'b']


def test_outer_ring_may_use_a_two_way_rail_against_its_listed_direction():
    links = [('a', 'b'), ('b', 'c'), ('c', 'd'), ('a', 'd')]
    assert outer_ring(_sketch(SQUARE, links, two_way=[('a', 'd')])) == ['a', 'b', 'c', 'd']


def test_outer_ring_leaves_out_a_two_way_dead_end():
    net = _sketch(dict(SQUARE, stub=(15, 12)), LOOP + [('c', 'stub')], two_way=[('c', 'stub')])
    assert outer_ring(net) == ['a', 'b', 'c', 'd']


def test_outer_ring_leaves_out_an_outer_passage_that_is_not_one_way():
    # a fab-in / fab-out passage c-p-q outside the loop whose rails do not run one way round
    points = dict(SQUARE, p=(16, 10), q=(13, 16))
    net = _sketch(points, LOOP + [('c', 'p'), ('q', 'p'), ('q', 'c')])
    assert outer_ring(net) == ['a', 'b', 'c', 'd']


def test_outer_ring_ignores_disabled_and_unused_nodes():
    points = dict(SQUARE, e=(20, 5))
    links = LOOP + [('b', 'e'), ('e', 'c')]
    assert outer_ring(_sketch(points, links)) == ['a', 'b', 'e', 'c', 'd']
    net = _sketch(points, links)
    net.disabled_nodes = ['e']
    assert outer_ring(net) == ['a', 'b', 'c', 'd']
    net = _sketch(points, links)
    net.nodes['e'].use = False
    assert outer_ring(net) == ['a', 'b', 'c', 'd']


def test_outer_ring_is_taken_from_the_largest_connected_part():
    points = dict(SQUARE, p=(-30, -5), q=(-28, -5), r=(-29, -3))
    net = _sketch(points, LOOP + [('p', 'q'), ('q', 'r'), ('r', 'p')])
    assert outer_ring(net) == ['a', 'b', 'c', 'd']


def test_ring_stops_are_the_four_corners():
    net = _sketch(dict(SQUARE, m=(5, 0), n=(5, 10)), [])
    assert ring_stops(['a', 'm', 'b', 'c', 'n', 'd'], net) == [0, 2, 3, 5]


@pytest.mark.parametrize('rail, nodes, stops', [
    ('SMAT2022.rail', 280, [1, 50, 141, 190]),
    ('case1.rail', 32, [0, 8, 16, 25]),
    ('case1_SMT2020_106_nospur.rail', 32, [0, 8, 16, 25]),
])
def test_outer_ring_of_the_bundled_layouts(rail, nodes, stops):
    net = _network(DATASET / rail).network
    ring = outer_ring(net)
    assert len(ring) == nodes
    assert ring_stops(ring, net) == stops


def test_outer_ring_ignores_a_branch_drawn_on_top_of_a_rail():
    points = dict(SQUARE, a2=(4, 0))
    links = [('a', 'b'), ('b', 'c'), ('c', 'd'), ('d', 'a'), ('a', 'a2')]
    assert outer_ring(_sketch(points, links)) == ['a', 'b', 'c', 'd']


def test_no_ring_when_the_outermost_rails_are_not_a_one_way_loop():
    opposed = [('a', 'b'), ('b', 'c'), ('d', 'c'), ('d', 'a')]
    assert outer_ring(_sketch(SQUARE, opposed)) is None


def test_executor_without_ring_leaves_vehicles_parked():
    amhs, heap = _setup(idle_positioning='circulate')
    heap.pop_until(600.0)
    assert _moving_count(amhs) == 0
    assert amhs.total_cruise_legs == 0


def test_circulating_vehicles_stay_on_the_outer_ring_without_jobs():
    ring = outer_ring(_network(RAIL).network)
    amhs, heap = _circulating(circulation_ring=ring)
    heap.pop_until(900.0)
    assert amhs.total_cruise_legs > 8
    assert _moving_count(amhs) == 8
    assert len(amhs.idle) == 8
    assert amhs._busy_count == 0
    assert amhs.total_jobs == 0
    # every vehicle has reached the ring by now and drives on its sections only
    edges = amhs._edge_sections()
    ring_sections = {edges[(ring[i], ring[(i + 1) % len(ring)])] for i in range(len(ring))}
    occupied = {sec for sec, count in amhs.section_inflight.items() if count}
    assert occupied <= ring_sections


def test_circulating_vehicles_wait_for_room_like_any_other_vehicle():
    # case1 has one-vehicle sections on its ring; 30 vehicles and three transports
    rm = _network(DATASET / "case1.rail")
    bridge = SectionNodeBridge(rm)
    bridge.build_mapping()
    spec = load_vehicle_spec()
    ring = outer_ring(rm.network)
    amhs, heap = setup_fromto_amhs(
        rm, bridge, spec.kinematics(), [], 30, 3600.0, amhs_strategy='nearest',
        oht_footprint_mm=spec.footprint_mm, line_speed_mm_s=spec.line_speed_mm_s,
        curve_speed_mm_s=spec.curve_speed_mm_s, idle_positioning='circulate',
        circulation_ring=ring)
    heap.pop_until(1.0)                   # parked vehicles have joined their sections
    over = []
    add = amhs._add_inflight

    def checked_add(sec, oht_name=None):
        add(sec, oht_name=oht_name)
        if amhs.section_inflight[sec] > amhs.section_capacity.get(sec, 1):
            over.append(sec)

    amhs._add_inflight = checked_add
    inside = [n for n in rm.network.nodes if n not in set(ring)]
    done = []
    for k, t in enumerate((100.0, 200.0, 300.0)):
        heap.pop_until(t)
        amhs.request_transport(object(), ring[5 * k], inside[40 * k], t,
                               lambda at, dur: done.append(at))
    heap.pop_until(1800.0)
    assert len(done) == 3
    assert amhs.total_cruise_legs > 1000
    assert amhs.deadlock_forced == 0
    assert over == []
    assert amhs.cruise_blocked_events > 0             # and vehicles did wait


def test_unknown_idle_positioning_is_rejected():
    with pytest.raises(ValueError, match='unknown idle_positioning'):
        _setup(idle_positioning='circulat')


def test_a_ring_that_is_not_a_loop_of_rails_is_rejected():
    ring = outer_ring(_network(RAIL).network)
    for not_a_loop in (ring[::-1], ring[:10], ring[:5] + ring[6:], ring[:5] + ['no such node']):
        with pytest.raises(ValueError, match='not a loop of rails'):
            _circulating(circulation_ring=not_a_loop)


def _ring_setup(num_oht=8):
    ring = outer_ring(_network(RAIL).network)
    amhs, heap = _circulating(num_oht, circulation_ring=ring)
    return ring, amhs, heap


def test_every_cruise_leg_starts_where_the_vehicle_is_and_follows_the_ring():
    ring, amhs, heap = _ring_setup()
    on_ring = {(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))}
    links = {(link.from_node, link.to_node) for link in amhs.rm.network.links}
    stops = {ring[i] for i in ring_stops(ring, amhs.rm.network)}
    legs = []
    orig = amhs._cruise_leg

    def spy(oht):
        leg = orig(oht)
        if leg:
            legs.append((oht.current_node, leg[0]))
        return leg
    amhs._cruise_leg = spy
    heap.pop_until(300.0)
    inside = next(n for n in amhs.rm.network.nodes if n not in set(ring))
    for k in range(6):
        amhs.request_transport(object(), ring[10 * k], inside, 300.0, lambda t, dur: None)
    heap.pop_until(1500.0)
    assert amhs.total_jobs == 6
    assert len(legs) > 50
    for at, nodes in legs:
        assert nodes[0] == at                       # no jump to another place
        assert nodes[-1] in stops                   # a leg ends at a corner
        assert all(step in links for step in zip(nodes, nodes[1:]))
        first = next(i for i, n in enumerate(nodes) if n in set(ring))
        assert all(step in on_ring for step in zip(nodes[first:], nodes[first + 1:]))


def test_a_leg_from_one_stop_ends_at_the_next_stop():
    ring, amhs, _heap = _ring_setup(1)
    stops = ring_stops(ring, amhs.rm.network)
    oht = amhs.ohts[0]
    for here, there in zip(stops, stops[1:] + stops[:1]):
        oht.current_node, oht.circ_pos = ring[here], here
        nodes, _secs, _durs, end = amhs._cruise_leg(oht)
        assert (nodes[0], nodes[-1], end) == (ring[here], ring[there], there)


def test_a_leg_follows_the_ring_where_a_shorter_route_leaves_it():
    ring, amhs, _heap = _ring_setup(1)
    half = len(ring) // 2
    shortest = amhs.rm.pathfinder.cost_search(
        ring[0], [ring[half]], context="AMHS_ROUTE")[ring[half]][2]
    assert set(shortest) - set(ring)                # the shortest route cuts through the fab
    amhs._circ_stops = [0, half]                    # stops half a lap apart
    oht = amhs.ohts[0]
    oht.current_node, oht.circ_pos = ring[0], 0
    assert amhs._cruise_leg(oht)[0] == ring[:half + 1]


def test_ring_entry_is_the_nearest_ring_node_by_route():
    ring, amhs, _heap = _ring_setup(1)
    for node in [n for n in amhs.rm.network.nodes if n not in set(ring)][::97]:
        idx, path = amhs._ring_entry(node)
        found = amhs.rm.pathfinder.cost_search(node, ring, context="AMHS_ROUTE")
        assert path[0] == node and path[-1] == ring[idx]
        assert found[ring[idx]][0] == min(c for c, _d, p in found.values() if len(p) >= 2)


def test_cruising_vehicle_is_counted_in_the_section_it_is_in():
    _ring, amhs, heap = _ring_setup()
    for t in (0.5, 61.7, 300.0, 907.3):
        heap.pop_until(t)
        assert _moving_count(amhs) == 8
        for o in amhs.ohts:
            assert o.current_node in amhs.bridge.section_to_nodes[o.current_section_id]
            if t > 60.0:                            # past its first section boundary
                assert amhs.section_inflight[o.current_section_id] >= 1


def test_a_job_given_in_the_last_section_of_a_leg_is_taken_at_the_stop():
    # the stops of SMAT2022 lie inside a section, so the job's route starts in the
    # section the vehicle is in when its leg ends
    ring, amhs, heap = _ring_setup(1)
    oht = amhs.ohts[0]
    last_section = []
    enter = amhs.on_section_enter

    def watch(instance, o, job, next_idx, t, force=False):
        enter(instance, o, job, next_idx, t, force=force)
        last_section[:] = [o.cruising and job.cruise and next_idx == len(job.section_path) - 1]
    amhs.on_section_enter = watch
    takers = []
    take = amhs._take_deferred_job
    amhs._take_deferred_job = lambda o, t: (takers.append(sys._getframe(1).f_code.co_name),
                                            take(o, t))
    now = 300.0
    heap.pop_until(now)
    for _ in range(4000):
        if last_section == [True]:
            break
        now += 0.25
        heap.pop_until(now)
    assert last_section == [True]
    done = []
    amhs.request_transport(object(), ring[(oht.circ_pos + 40) % len(ring)], ring[0], now,
                           lambda t, dur: done.append(t))
    assert oht.deferred_job is not None
    heap.pop_until(now + 1500.0)
    assert done and takers == ['_on_cruise_arrive']
    assert _moving_count(amhs) == 1 and max(amhs.section_inflight.values()) == 1
    assert oht.deferred_job is None and oht.cruising


def _case1(num_oht, demand=True, **kw):
    """case1 has one-vehicle sections on its ring and a from-to demand table."""
    rail = DATASET / "case1.rail"
    return _setup(num_oht, rail=rail, idle_positioning='circulate',
                  demand=load_fromto(str(DATASET / "case1_Fromto.dat")) if demand else (),
                  circulation_ring=outer_ring(_network(rail).network), **kw)


def _watch_places(amhs):
    """Record entries that put a section over its capacity, with the functions that made them."""
    over = []
    add = amhs._add_inflight

    def checked_add(sec, oht_name=None):
        add(sec, oht_name=oht_name)
        if amhs.section_inflight[sec] > amhs.section_capacity.get(sec, 1):
            over.append((sys._getframe(1).f_code.co_name, sys._getframe(2).f_code.co_name))
    amhs._add_inflight = checked_add
    return over


def test_circulation_adds_no_entry_into_a_full_section_under_demand():
    amhs, heap = _case1(60)
    heap.pop_until(1.0)                   # parked vehicles have joined their sections
    over = _watch_places(amhs)
    for t in range(5, 1500, 5):
        heap.pop_until(float(t))
        for sec, queue in amhs._waiting.items():      # nobody waits for a section with room
            assert not queue or amhs.section_inflight[sec] >= amhs.section_capacity[sec]
    assert amhs.total_jobs > 300
    assert amhs.total_cruise_legs > 1000
    assert amhs.deadlock_forced == 0
    # what remains is the engine's own start of a transport by a vehicle that has just
    # delivered or was parked (_assign), as with idle_positioning='off'
    assert set(over) <= {('_assign', 'on_arrive'), ('_assign', 'request_transport')}
    assert sum(o.cruising for o in amhs.ohts) == amhs._cruising_count


def _ring_places(amhs):
    ring = amhs.circulation_ring
    edges = amhs._edge_sections()
    sections = {edges[(a, b)] for a, b in zip(ring, ring[1:] + ring[:1])}
    return sum(amhs.section_capacity[sec] for sec in sections)


@pytest.mark.parametrize('share', [0.5, 0.25])
def test_the_circulation_limit_is_a_share_of_the_places_on_the_ring(monkeypatch, share):
    from ufast.cosim.amhs import AMHSExecutor
    assert AMHSExecutor.CIRCULATION_FILL == 0.5
    monkeypatch.setattr(AMHSExecutor, 'CIRCULATION_FILL', share)
    amhs, _heap = _case1(300, demand=False)
    assert amhs.circulation_limit() == int(share * _ring_places(amhs)) > 0


def test_without_places_every_idle_vehicle_circulates():
    # only the queue model has places; the other congestion models cannot block
    amhs, heap = _case1(300, demand=False, congestion_model='section_local')
    assert amhs.circulation_limit() == 300
    heap.pop_until(60.0)
    assert sum(o.cruising for o in amhs.ohts) == 300


def test_no_more_vehicles_circulate_than_the_ring_may_hold():
    amhs, heap = _case1(300, demand=False)
    limit = amhs.circulation_limit()
    assert 0 < limit < 300
    for t in (1.0, 300.0, 900.0):
        heap.pop_until(t)
        assert sum(o.cruising for o in amhs.ohts) == limit
        assert _moving_count(amhs) == limit          # the others are parked, off the rail
    assert amhs.deadlock_forced == 0
    assert amhs.total_cruise_legs > 10 * limit       # and the ring keeps flowing


def test_a_fleet_larger_than_the_ring_still_delivers():
    amhs, heap = _case1(300)
    heap.pop_until(1200.0)
    assert amhs.deadlock_forced == 0
    assert amhs.total_jobs > 0.9 * amhs.total_requested_jobs


def test_waits_of_circulating_vehicles_are_counted_apart_from_transports():
    amhs, heap = _case1(100, demand=False)
    heap.pop_until(900.0)
    assert amhs.cruise_blocked_events > 0 and amhs.cruise_blocked_time > 0
    assert amhs.total_blocked_events == 0 and amhs.total_blocked_time == 0
    assert amhs.blocked_by_section == {} and amhs.blocked_time_by_section == {}


def test_waits_of_transports_are_counted_per_section():
    amhs, heap = _case1(60)
    heap.pop_until(1500.0)
    assert amhs.total_blocked_events == sum(amhs.blocked_by_section.values()) > 0
    assert amhs.total_blocked_time == pytest.approx(sum(amhs.blocked_time_by_section.values()))
    assert amhs.total_blocked_time > 0 and amhs.cruise_blocked_time > 0
    finished = amhs.total_blocked_time + amhs.cruise_blocked_time
    # every wait is booked once: the time lies between the waits that have ended ...
    assert finished <= 60 * 1500.0


def test_no_wait_is_counted_before_the_measurement_starts():
    amhs, heap = _case1(60)
    amhs.measurement_start_time = 1e9
    heap.pop_until(900.0)
    assert amhs._waiting and amhs.deadlock_forced == 0      # there were waits
    assert (amhs.total_blocked_events, amhs.total_blocked_time) == (0, 0.0)
    assert (amhs.cruise_blocked_events, amhs.cruise_blocked_time) == (0, 0.0)
    assert amhs.blocked_by_section == {} and amhs.blocked_time_by_section == {}


def test_a_waiting_circulating_vehicle_turns_to_its_job():
    # a vehicle held up on the ring is given a job whose route starts in another section
    amhs, heap = _case1(100, demand=False)
    heap.pop_until(600.0)
    oht, dest, first = _waiting_cruiser_and_another_way(amhs)
    amhs.idle.remove(oht)
    amhs.idle.insert(0, oht)
    amhs.dispatch_strategy = 'fifo'                  # the next request goes to this vehicle
    events = amhs.cruise_blocked_events, amhs.total_blocked_events
    waited = amhs.cruise_blocked_time + 600.0 - amhs._blocked_since[oht.name][1]
    amhs.request_transport(object(), dest, dest, 600.0, lambda t, dur: None)
    assert oht.name not in amhs._blocked_since       # it no longer waits for the ring section
    assert oht.busy and oht.deferred_job is None
    assert amhs.section_inflight[first] == 1
    # its wait so far was that of an idle vehicle, and it is one wait, not two
    assert (amhs.cruise_blocked_events, amhs.total_blocked_events) == events
    assert amhs.cruise_blocked_time == pytest.approx(waited)


def _waiting_cruiser_and_another_way(amhs):
    """A circulating vehicle held up on the ring, and a job that starts in another, empty section.

    With 100 vehicles on the 118-place limit of case1 there are always some waiting.
    """
    for oht in amhs.ohts:
        if oht.name in amhs._blocked_since and oht.deferred_job is None:
            target = amhs._blocked_since[oht.name][0]
            node = amhs.bridge.get_entry_node(target)
            for dest in amhs.rm.network.nodes:
                job = SimpleNamespace(from_node=dest, to_node=dest)
                first = amhs._job_first_section(node, job)
                if first not in (None, target) and amhs.section_inflight.get(first, 0) == 0:
                    return oht, dest, first
    raise AssertionError('no such vehicle')


def test_a_circulating_vehicle_with_a_job_waits_as_a_transport():
    # the first section of the job's route is full as well: the vehicle queues for it
    amhs, heap = _case1(100, demand=False)
    heap.pop_until(600.0)
    oht, dest, first = _waiting_cruiser_and_another_way(amhs)
    amhs.idle.remove(oht)
    amhs.idle.insert(0, oht)
    amhs.dispatch_strategy = 'fifo'
    events = amhs.cruise_blocked_events
    amhs.section_inflight[first] = amhs.section_capacity[first]      # no room there for now
    amhs.request_transport(object(), dest, dest, 600.0, lambda t, dur: None)
    assert amhs._blocked_since[oht.name][0] == first and oht.deferred_job is not None
    assert amhs.cruise_blocked_events == events
    assert (amhs.total_blocked_events, amhs.blocked_by_section) == (1, {first: 1})
    amhs.section_inflight[first] = 0
    amhs._wake_waiters(first, 640.0)
    assert oht.busy and oht.deferred_job is None
    assert amhs.total_blocked_time == pytest.approx(40.0)
    assert amhs.blocked_time_by_section == {first: pytest.approx(40.0)}


def test_a_wait_is_split_at_the_moment_the_circulating_vehicle_is_given_its_job():
    # the job's route starts in the section the vehicle already waits for, so it keeps
    # its place in that queue: idle wait up to the request, transport wait after it
    from ufast.cosim.amhs import AMHSExecutor, TransportJob
    amhs = object.__new__(AMHSExecutor)
    amhs.measurement_start_time = 0.0
    amhs.total_blocked_time = amhs.cruise_blocked_time = 0.0
    amhs.blocked_time_by_section = {}
    leg = TransportJob(None, 'a', 'b', 0.0, lambda dt, dur: None)
    leg.cruise = True
    job = TransportJob(object(), 'c', 'd', 20.0, lambda dt, dur: None)       # requested at 20
    amhs._count_blocked_time(SimpleNamespace(deferred_job=job), leg, 7, 5.0, 45.0)
    assert (amhs.cruise_blocked_time, amhs.total_blocked_time) == (15.0, 25.0)
    assert amhs.blocked_time_by_section == {7: 25.0}
    # a wait that began after the request is a transport wait from its start
    amhs._count_blocked_time(SimpleNamespace(deferred_job=job), leg, 8, 50.0, 60.0)
    assert (amhs.cruise_blocked_time, amhs.total_blocked_time) == (15.0, 35.0)
    assert amhs.blocked_time_by_section == {7: 25.0, 8: 10.0}
    # a transport that is not a circulation leg is never split
    amhs._count_blocked_time(SimpleNamespace(deferred_job=None), job, 7, 0.0, 30.0)
    assert (amhs.cruise_blocked_time, amhs.total_blocked_time) == (15.0, 65.0)


def test_no_transport_wait_starts_before_the_transport_was_requested():
    # a busy run with circulation: every wait booked as a transport wait lies between
    # the request of that transport and now
    from ufast.cosim.amhs import AMHSExecutor
    amhs, heap = _case1(200)
    booked = []
    count = AMHSExecutor._count_blocked_time

    def watching(self, oht, job, sec, since, now):
        before = self.total_blocked_time
        given = oht.deferred_job if job.cruise else job
        count(self, oht, job, sec, since, now)
        if given is not None:
            booked.append((self.total_blocked_time - before, now - max(since, given.request_time)))

    amhs._count_blocked_time = watching.__get__(amhs)
    heap.pop_until(1800.0)
    assert len(booked) > 100 and amhs.cruise_blocked_time > 0
    assert all(time == pytest.approx(allowed, abs=1e-9) for time, allowed in booked)


def test_the_results_report_no_circulation_limit_for_parked_vehicles():
    from ufast.cosim.results import _amhs_kpis
    ring = outer_ring(_network(RAIL).network)
    parked, _heap = _setup(idle_positioning='off', circulation_ring=ring)
    assert _amhs_kpis(parked, 0.0)['circulation_limit'] == 0
    circulating, _heap = _circulating(circulation_ring=ring)
    assert _amhs_kpis(circulating, 0.0)['circulation_limit'] == circulating.circulation_limit() > 0


def test_a_circulating_vehicle_let_through_by_force_goes_into_its_job_route():
    from ufast.cosim.amhs import TransportJob
    amhs, heap = _case1(100, demand=False)
    heap.pop_until(600.0)
    oht, dest, first = _waiting_cruiser_and_another_way(amhs)
    amhs.idle.remove(oht)
    oht.deferred_job = TransportJob(object(), dest, dest, 600.0, lambda t, dur: None)
    over = _watch_places(amhs)
    amhs._force_admit(oht.name, 600.0)
    assert oht.busy and oht.deferred_job is None
    assert amhs.section_inflight[first] == 1         # it went into the job's first section,
    assert over == []                                # not into the full ring section


def test_a_job_that_starts_in_the_vehicle_s_own_section_is_taken_there():
    amhs, heap = _case1(1, demand=False)
    oht = amhs.ohts[0]
    # the layouts in the repository have no such place, so the test makes one up
    now = 30.0
    heap.pop_until(now)
    for _ in range(600):
        if amhs.section_capacity[oht.current_section_id] == 1:   # a one-vehicle section
            break
        now += 1.0
        heap.pop_until(now)
    assert amhs.section_capacity[oht.current_section_id] == 1
    ring = amhs.circulation_ring
    amhs._job_first_section = lambda node, job: oht.current_section_id
    done = []
    amhs.request_transport(object(), ring[3], ring[20], now, lambda t, dur: done.append(t))
    heap.pop_until(now + 400.0)
    assert done and amhs.total_jobs == 1
    assert amhs.deadlock_forced == 0 and not amhs._blocked_since
    assert _moving_count(amhs) == 1


def test_circulating_vehicle_delivers_and_returns_to_the_ring():
    ring = outer_ring(_network(RAIL).network)
    amhs, heap = _circulating(circulation_ring=ring)
    heap.pop_until(300.0)
    done = []
    inside = next(n for n in amhs.rm.network.nodes if n not in set(ring))
    amhs.request_transport(object(), ring[0], inside, 300.0,
                           lambda t, dur: done.append(t))
    assert len(amhs.idle) == 7                        # selected, still driving its leg
    heap.pop_until(1500.0)
    assert done
    assert amhs.total_jobs == 1
    assert _moving_count(amhs) == 8
    assert len(amhs.idle) == 8
    assert amhs._busy_count == 0
    assert all(o.deferred_job is None for o in amhs.ohts)
    assert all(o.current_node in set(ring) for o in amhs.ohts)


def test_runners_circulate_by_default():
    from ufast.cosim import run, run_fromto
    assert run._build_arg_parser().parse_args([]).idle == 'circulate'
    assert run_fromto._build_arg_parser().parse_args([]).idle == 'circulate'


def _run_fromto(**kw):
    from ufast.cosim import results, run_fromto
    out = io.StringIO()
    old = results.DEFAULT_RESULTS_DIR, run_fromto.DEFAULT_RESULTS_DIR
    try:
        with tempfile.TemporaryDirectory() as d:
            results.DEFAULT_RESULTS_DIR = run_fromto.DEFAULT_RESULTS_DIR = d
            with contextlib.redirect_stdout(out):
                res = run_fromto.run_fromto(
                    str(DATASET / 'case1.rail'), str(DATASET / 'case1_Fromto.dat'),
                    num_oht=10, sim_duration_s=600.0, seed=0, **kw)
            with open(res['result_path'], encoding='utf-8') as f:
                return json.load(f), os.path.basename(res['result_path']), out.getvalue()
    finally:
        results.DEFAULT_RESULTS_DIR, run_fromto.DEFAULT_RESULTS_DIR = old


def test_run_fromto_circulates_by_default():
    res, name, out = _run_fromto()
    assert res['meta']['idle_positioning'] == 'circulate'
    assert res['amhs']['cruise_legs'] > 0
    limit = res['amhs']['circulation_limit']
    assert limit > 10
    assert {'cruise_blocked_events', 'cruise_blocked_time_s'} <= set(res['amhs'])
    assert '_idle' not in name
    assert f'up to {limit} OHTs circulate at once' in out


def test_run_fromto_parks_when_asked_and_says_so_in_the_file_name():
    res, name, _out = _run_fromto(idle_positioning='off')
    assert res['amhs']['cruise_legs'] == 0
    assert res['amhs']['circulation_limit'] == 0
    assert '_idleoff_' in name


def test_run_fromto_parks_with_a_notice_when_there_is_no_ring(monkeypatch):
    from ufast.cosim import run_fromto
    monkeypatch.setattr(run_fromto, 'outer_ring', lambda network: None)
    res, name, out = _run_fromto()
    assert res['meta']['idle_positioning'] == 'off'
    assert res['amhs']['cruise_legs'] == 0
    assert 'do not form a one-way loop' in out
    assert '_idleoff_' in name


def test_a_custom_idle_strategy_without_idle_on_gives_a_notice():
    example = str(DATASET.parent / 'examples' / 'custom_idle_positioning_example.py')
    assert '--custom-idle is called only with --idle on' in _run_fromto(custom_idle_path=example)[2]
    assert '--custom-idle is called only' not in _run_fromto(
        custom_idle_path=example, idle_positioning='on')[2]


def _run_cosim(**kw):
    from ufast.cosim import results
    from ufast.cosim.run import run_ufast
    out = io.StringIO()
    old = results.DEFAULT_RESULTS_DIR
    try:
        with tempfile.TemporaryDirectory() as d:
            results.DEFAULT_RESULTS_DIR = d
            with contextlib.redirect_stdout(out):
                instance, amhs, _ = run_ufast(str(DATASET / 'HVLM'), str(RAIL),
                                              **dict(dict(days=0, num_oht=5), **kw))
            names = [f for _root, _dirs, files in os.walk(d) for f in files if f.endswith('.json')]
        return instance, amhs, names, out.getvalue()
    finally:
        results.DEFAULT_RESULTS_DIR = old


def test_run_ufast_circulates_by_default_from_the_end_of_the_static_warmup():
    from ufast.cosim.amhs import CirculationStartEvent
    instance, amhs, names, _out = _run_cosim(static_warmup_days=0.25)
    assert amhs.idle_positioning == 'circulate'
    assert len(amhs.circulation_ring) == 280
    starts = [e.timestamp for e in instance.events.arr if isinstance(e, CirculationStartEvent)]
    assert starts == [0.25 * 86400]
    assert names and all('_idle' not in n for n in names)


def test_run_ufast_drives_cruise_legs_and_says_how_many_vehicles_may_circulate():
    example = str(DATASET.parent / 'examples' / 'custom_idle_positioning_example.py')
    _instance, amhs, _names, out = _run_cosim(days=0.005, num_oht=400, custom_idle_path=example)
    assert amhs.total_cruise_legs > 0
    assert f'outer ring of 280 nodes, up to {amhs.circulation_limit()} OHTs circulate at once' in out
    assert '--custom-idle is called only with --idle on' in out


def test_run_ufast_parks_with_a_notice_when_there_is_no_ring(monkeypatch):
    from ufast.cosim import run
    monkeypatch.setattr(run, 'outer_ring', lambda network: None)
    _instance, amhs, names, out = _run_cosim()
    assert amhs.idle_positioning == 'off'
    assert 'do not form a one-way loop' in out
    assert names and all('_idleoff_' in n for n in names)

