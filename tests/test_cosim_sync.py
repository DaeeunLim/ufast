"""Synchronisation of the production layer and the AMHS layer in a co-simulation.

The two layers share one event queue and one clock. The production layer asks for a
transport when a lot has to move; the lot comes back to the production layer only when
the AMHS layer delivers it. The tests watch a short run from the outside (requests,
deliveries, dispatch decisions, processing starts, every event taken off the queue) and
check that the two layers never disagree about the time or about where a lot is.

Three runs: the default (a lot is moved to the machine that will process it), the
relocation move switched off, and a run that starts with a static warm-up (transport
times drawn from the dataset, no vehicles) before the vehicles take over.
"""
import contextlib
import io
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import ufast.cosim.results as results_module  # noqa: E402
from ufast.cosim.amhs import AMHSExecutor  # noqa: E402
from ufast.cosim.instance import UFastInstance  # noqa: E402
from ufast.production.event_queue import EventQueue  # noqa: E402
from ufast.production.instance import Instance  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
DATASET = str(REPO / 'dataset' / 'HVLM')
RAIL = str(REPO / 'dataset' / 'SMAT2022.rail')

AMHS_EVENTS = {'SectionEnterEvent', 'ArriveEvent'}
PRODUCTION_EVENTS = {'MachineDoneEvent', 'LotDoneEvent'}

RUNS = {
    'relocation move': dict(days=0.04, num_oht=100),
    'no relocation move': dict(days=0.02, num_oht=100, relocate_move=False),
    'static warm-up first': dict(days=0.03, num_oht=100, static_warmup_days=0.01),
}


def _watch(patch):
    """Record what crosses between the two layers; returns the record."""
    seen = SimpleNamespace(taken=[], scheduled=[], requests=[], decisions=[], starts=[],
                           static=[], under_way={})

    take = EventQueue.pop_first

    def pop_first(queue):
        event = take(queue)
        seen.taken.append((event.timestamp, type(event).__name__))
        return event

    schedule = UFastInstance.add_event

    def add_event(instance, event):
        seen.scheduled.append((getattr(instance, 'current_time', 0), event.timestamp,
                               type(event).__name__))
        return schedule(instance, event)

    request = AMHSExecutor.request_transport

    def request_transport(amhs, lot, from_node, to_node, request_time, on_deliver):
        transport = SimpleNamespace(
            lot=lot, from_node=from_node, to_node=to_node, requested=request_time,
            clock_at_request=amhs.instance.current_time,
            lot_node=getattr(lot, 'current_node', None),
            already_under_way=lot.idx in seen.under_way,
            delivered=None, duration=None, clock_at_delivery=None, deliveries=0)
        seen.requests.append(transport)
        seen.under_way[lot.idx] = transport

        def delivered(deliver_time, duration):
            transport.delivered, transport.duration = deliver_time, duration
            transport.clock_at_delivery = amhs.instance.current_time
            transport.deliveries += 1
            seen.under_way.pop(lot.idx, None)
            return on_deliver(deliver_time, duration)

        return request(amhs, lot, from_node, to_node, request_time, delivered)

    decide = UFastInstance.dispatch

    def dispatch(instance, machine, lots):
        if not instance._starting_held:              # a decision of the dispatching rule
            seen.decisions.append(SimpleNamespace(
                time=instance.current_time,
                chosen_under_way=[lot.name for lot in lots if lot.idx in seen.under_way],
                waiting_under_way=[lot.name for lot in machine.waiting_lots
                                   if lot.idx in seen.under_way]))
        return decide(instance, machine, lots)

    start = Instance.dispatch

    def start_processing(instance, machine, lots):
        for lot in lots:
            seen.starts.append(SimpleNamespace(
                time=instance.current_time, lot=lot, under_way=lot.idx in seen.under_way,
                lot_node=getattr(lot, 'current_node', None),
                machine_node=instance.machine_node(machine)))
        return start(instance, machine, lots)

    static = UFastInstance._on_static_delivered

    def on_static_delivered(instance, lot, dest, deliver_time, duration):
        seen.static.append(SimpleNamespace(lot=lot, delivered=deliver_time, duration=duration,
                                           clock=instance.current_time,
                                           started=lot.last_transit_start))
        return static(instance, lot, dest, deliver_time, duration)

    patch.setattr(EventQueue, 'pop_first', pop_first)
    patch.setattr(UFastInstance, 'add_event', add_event)
    patch.setattr(AMHSExecutor, 'request_transport', request_transport)
    patch.setattr(UFastInstance, 'dispatch', dispatch)
    patch.setattr(Instance, 'dispatch', start_processing)
    patch.setattr(UFastInstance, '_on_static_delivered', on_static_delivered)
    return seen


@pytest.fixture(scope='module', params=list(RUNS))
def run(request, tmp_path_factory):
    """(what was seen, production instance, AMHS executor, name of the run)."""
    from ufast.cosim.run import run_ufast
    patch = pytest.MonkeyPatch()
    patch.setattr(results_module, 'DEFAULT_RESULTS_DIR', str(tmp_path_factory.mktemp('results')))
    seen = _watch(patch)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            instance, amhs, _ = run_ufast(DATASET, RAIL, **RUNS[request.param])
    finally:
        patch.undo()
    return seen, instance, amhs, request.param


def _delivered(seen):
    return [t for t in seen.requests if t.delivered is not None]


def test_the_run_exercises_both_layers(run):
    seen, instance, amhs, name = run
    kinds = {kind for _time, kind in seen.taken}
    assert AMHS_EVENTS <= kinds and PRODUCTION_EVENTS <= kinds
    assert instance.transport_count > 20                 # transports between two steps
    assert len(_delivered(seen)) > 100 and len(seen.starts) > 1000
    assert (instance.relocate_transport_count > 0) == (name != 'no relocation move')
    assert (len(seen.static) > 0) == (name == 'static warm-up first')


def test_both_layers_run_on_one_clock(run):
    seen, instance, _amhs, _name = run
    times = [time for time, _kind in seen.taken]
    # the events of both layers come off the one queue in time order ...
    assert all(later >= earlier for earlier, later in zip(times, times[1:]))
    # ... and neither layer schedules an event for a time that has already passed
    assert [s for s in seen.scheduled if s[1] < s[0] - 1e-9] == []
    assert instance.current_time >= times[-1]


def test_a_transport_is_requested_and_delivered_at_the_time_on_the_clock(run):
    seen, _instance, _amhs, _name = run
    assert all(t.clock_at_request == t.requested for t in seen.requests)
    for t in _delivered(seen):
        assert t.clock_at_delivery == t.delivered
        # a transport takes time, and not more than there was since the request
        # (the rest of that time the lot waited for a vehicle)
        assert 0.0 < t.duration <= t.delivered - t.requested + 1e-9
    # a transport of the static warm-up ends its drawn duration after it started
    for s in seen.static:
        assert s.clock == s.delivered
        assert s.delivered - s.started == pytest.approx(s.duration, abs=1e-6)


def test_every_request_is_delivered_once_or_still_under_way(run):
    seen, _instance, amhs, _name = run
    assert len(seen.requests) == amhs.total_requested_jobs
    assert all(t.deliveries == 1 for t in _delivered(seen))
    not_delivered = [t for t in seen.requests if t.delivered is None]
    assert sorted(t.lot.idx for t in not_delivered) == sorted(seen.under_way)
    # no second transport is asked for a lot that is still on its way
    assert not any(t.already_under_way for t in seen.requests)


def test_a_lot_on_its_way_is_not_offered_to_a_machine(run):
    seen, _instance, _amhs, _name = run
    assert len(seen.decisions) > 1000
    assert [d for d in seen.decisions if d.waiting_under_way or d.chosen_under_way] == []


def test_processing_starts_only_once_the_lot_is_at_the_machine(run):
    seen, _instance, _amhs, _name = run
    assert not any(s.under_way for s in seen.starts)
    at_a_node = [s for s in seen.starts if s.machine_node is not None]
    assert len(at_a_node) > 1000
    assert all(s.lot_node == s.machine_node for s in at_a_node)
    # and not before the lot's last delivery
    starts = defaultdict(list)
    for s in seen.starts:
        starts[s.lot.idx].append(s.time)
    for t in _delivered(seen):
        assert not any(t.requested <= time < t.delivered for time in starts[t.lot.idx])


def test_a_transport_starts_where_the_lot_is(run):
    seen, _instance, _amhs, name = run
    assert all(t.from_node == t.lot_node and t.from_node != t.to_node for t in seen.requests)
    by_lot = defaultdict(list)
    for t in seen.requests:
        by_lot[t.lot.idx].append(t)
    for transports in by_lot.values():
        for earlier, later in zip(transports, transports[1:]):
            assert later.requested >= earlier.delivered
    if name == 'relocation move':
        # with the relocation move a lot only moves by vehicle, so each transport
        # starts where the one before ended
        pairs = [(earlier, later) for transports in by_lot.values()
                 for earlier, later in zip(transports, transports[1:])]
        assert pairs and all(later.from_node == earlier.to_node for earlier, later in pairs)


def test_the_transport_time_of_a_lot_is_the_time_of_its_transports(run):
    seen, instance, _amhs, _name = run
    moved = defaultdict(float)
    for t in _delivered(seen):
        moved[t.lot.idx] += t.duration
    for s in seen.static:
        moved[s.lot.idx] += s.duration
    lots = instance.active_lots + instance.done_lots + instance.dispatchable_lots
    assert len(moved) > 100
    for lot in lots:
        assert lot.transport_time == pytest.approx(moved.get(lot.idx, 0.0), abs=1e-6)
