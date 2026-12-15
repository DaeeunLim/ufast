"""Regression tests for AMHSExecutor routing and _assign — joining the empty and loaded legs.

Routes used to run between section endpoints, so they skipped the partial sections
from the pick-up node to its section exit and from the destination section entry to
the drop-off node, and the empty leg often ended in a section next to the one the
loaded leg started in. That case used to fall through to the "both legs empty"
branch and the job was delivered in 0 s without touching the rail. Routes now run
node to node.
"""
import contextlib
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ufast.cosim.amhs import AMHSExecutor  # noqa: E402
from ufast.cosim.heap_instance import HeapInstance  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class _ChainBridge:
    """A straight rail N0→…→N7, two nodes per section (10, 20, 30, 40)."""

    def __init__(self):
        self.section_to_nodes = {10: ['N0', 'N1'], 20: ['N2', 'N3'],
                                 30: ['N4', 'N5'], 40: ['N6', 'N7']}
        self.node_to_section = {n: s for s, ns in self.section_to_nodes.items()
                                for n in ns}

    def get_section_for_node(self, node):
        return self.node_to_section.get(node)

    def on_oht_enter_section(self, sec, update_penalty=False):
        pass

    def on_oht_leave_section(self, sec, update_penalty=False):
        pass


class _ChainPathfinder:
    def cost_search(self, a, targets, context=''):
        i = int(a[1:])
        out = {}
        for b in targets:
            j = int(b[1:])
            path = [f'N{k}' for k in range(i, j + 1)] if i <= j else []
            out[b] = (float(j - i), float(j - i), path)
        return out


def _chain_executor(congestion_model):
    # every link is 5 m at 5 m/s, and the stub kinematics charge dist/speed → 1 s per link
    links = [SimpleNamespace(from_node=f'N{i}', to_node=f'N{i + 1}',
                             distance=5000.0, link_type='LINE')
             for i in range(7)]
    rm = SimpleNamespace(network=SimpleNamespace(links=links),
                         pathfinder=_ChainPathfinder())
    kin = SimpleNamespace(edge_times=lambda edges: [d / v for d, v in edges])
    ex = AMHSExecutor(rm, kin, num_oht=1, oht_start_nodes=['N0'],
                      bridge=_ChainBridge(), dispatch_strategy='fifo',
                      congestion_model=congestion_model)
    ex.instance = HeapInstance()
    return ex


def test_route_runs_node_to_node():
    ex = _chain_executor('queue')
    nodes, secs, durs = ex._route('N1', 'N6')
    assert nodes == ['N1', 'N2', 'N3', 'N4', 'N5', 'N6']
    assert secs == [10, 20, 30, 40]
    # the edge into a new section counts for the section being left
    assert durs == [1.0, 2.0, 2.0, 0.0]


def test_both_legs_travel_from_pickup_node_to_dropoff_node():
    for model in ('queue', 'off'):
        ex = _chain_executor(model)
        delivered = []
        ex.request_transport(object(), 'N3', 'N7', 0.0,
                             lambda t, dur: delivered.append((t, dur)))
        job = ex.instance._events[0][2].job

        assert job.empty_path == ['N0', 'N1', 'N2', 'N3']
        assert job.loaded_path == ['N3', 'N4', 'N5', 'N6', 'N7']
        assert job.section_path == [10, 20, 30, 40]
        assert job.pickup_idx == 1
        assert job.free_flow == 7.0

        ex.instance.pop_until(100.0)
        assert delivered == [(7.0, 7.0)]
        assert ex.total_transitions == 3
        assert all(c == 0 for c in ex.section_inflight.values())
        assert ex.idle and ex.idle[0].status == 'IDLE'


def test_case1_no_instant_delivery_between_different_nodes():
    from ufast.cosim import results as R
    from ufast.cosim.run_fromto import run_fromto

    jobs = []
    orig = AMHSExecutor.on_arrive

    def spy(self, instance, oht, job, t):
        orig(self, instance, oht, job, t)
        jobs.append(job)

    AMHSExecutor.on_arrive = spy
    old = R.DEFAULT_RESULTS_DIR
    try:
        with tempfile.TemporaryDirectory() as d:
            R.DEFAULT_RESULTS_DIR = d
            with contextlib.redirect_stdout(io.StringIO()):
                run_fromto(str(ROOT / 'dataset' / 'case1.rail'),
                           str(ROOT / 'dataset' / 'case1_Fromto.dat'),
                           num_oht=10, sim_duration_s=1800.0, seed=0,
                           verbose=False)
    finally:
        AMHSExecutor.on_arrive = orig
        R.DEFAULT_RESULTS_DIR = old

    # idle-circulation legs also arrive through on_arrive; they are not deliveries
    moved = [j for j in jobs if not j.cruise and j.from_node != j.to_node]
    assert len(moved) > 100
    assert [j for j in moved if j.dur <= 0.0 or j.free_flow <= 0.0] == []
    assert all(j.dur >= j.free_flow - 1e-9 for j in moved)


def test_handling_time_extends_pickup_and_destination_dwell():
    ex = _chain_executor('queue')
    ex.set_handling_time((10.0, 10.0), (20.0, 20.0), seed=0)
    delivered = []
    ex.request_transport(object(), 'N3', 'N7', 0.0,
                         lambda t, dur: delivered.append((t, dur)))
    job = ex.instance._events[0][2].job
    assert job.section_extra == {1: 10.0, 3: 20.0}
    assert job.handling_t == 30.0 and job.free_flow == 37.0
    ex.instance.pop_until(100.0)
    assert delivered == [(37.0, 37.0)]
    # travel statistics stay travel only; handling is counted on its own
    assert job.empty_actual + job.loaded_actual == 7.0
    assert ex.total_handling_time == 30.0


def test_handling_time_is_off_by_default():
    ex = _chain_executor('off')
    ex.request_transport(object(), 'N3', 'N7', 0.0, lambda t, dur: None)
    job = ex.instance._events[0][2].job
    assert job.handling_t == 0.0 and job.section_extra == {}
