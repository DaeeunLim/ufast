"""Section split of a node route: each edge is timed in the section that contains it.

On a real layout the sections share their boundary nodes (a node is listed in two or
three sections), and the node → section map keeps only one of them. Timing an edge by
its start node's section put travel time in a neighbouring section, skipped short
sections, and entered sections the route does not use.
"""
import contextlib
import io
import random
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ufast.cosim.amhs import AMHSExecutor  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class _SharedBridge:
    """N0→…→N5; sections share boundary nodes N2 and N3. Section 20 is built first,
    so N2 maps to 10 and N3 to 30, and section 20 owns no node in the map."""

    def __init__(self):
        self.section_to_nodes = {20: ['N2', 'N3'], 10: ['N0', 'N1', 'N2'],
                                 30: ['N3', 'N4', 'N5']}
        self.node_to_section = {}
        for s, ns in self.section_to_nodes.items():
            for n in ns:
                self.node_to_section[n] = s

    def get_section_for_node(self, node):
        return self.node_to_section.get(node)

    def on_oht_enter_section(self, sec, update_penalty=False):
        pass

    def on_oht_leave_section(self, sec, update_penalty=False):
        pass


def _executor():
    links = [SimpleNamespace(from_node=f'N{i}', to_node=f'N{i + 1}',
                             distance=5000.0, link_type='LINE') for i in range(5)]
    rm = SimpleNamespace(network=SimpleNamespace(links=links), pathfinder=None)
    kin = SimpleNamespace(edge_times=lambda edges: [d / v for d, v in edges])
    return AMHSExecutor(rm, kin, num_oht=1, oht_start_nodes=['N0'],
                        bridge=_SharedBridge(), dispatch_strategy='fifo',
                        congestion_model='queue')


def test_edges_are_timed_in_the_section_that_contains_them():
    ex = _executor()
    secs, durs = ex._split_node_path_by_section(['N0', 'N1', 'N2', 'N3', 'N4', 'N5'])
    assert secs == [10, 20, 30]
    assert durs == [2.0, 1.0, 2.0]


def test_route_starting_on_a_boundary_node_starts_in_the_next_section():
    ex = _executor()
    secs, durs = ex._split_node_path_by_section(['N2', 'N3', 'N4'])
    assert secs == [20, 30]
    assert durs == [1.0, 1.0]


def test_smat2022_routes_only_enter_sections_that_hold_their_edges():
    from ufast.route import RouteManager, SectionNodeBridge
    from ufast.cosim.vehicle import load_vehicle_spec
    with contextlib.redirect_stdout(io.StringIO()):
        rm = RouteManager()
        rm.load_from_rail(str(ROOT / 'dataset' / 'SMAT2022.rail'))
        rm.initialize(line_speed=1.0, curve_speed=1.0)
        bridge = SectionNodeBridge(rm)
        bridge.build_mapping()
        nodes = list(rm.network.nodes.keys())
        ex = AMHSExecutor(rm, load_vehicle_spec().kinematics(), 1, nodes[:1],
                          bridge=bridge, dispatch_strategy='fifo',
                          congestion_model='queue')
    edge_sec = ex._edge_sections()
    rng = random.Random(0)
    checked = 0
    while checked < 200:
        a, b = rng.sample(nodes, 2)
        path, secs, durs = ex._route(a, b)
        if len(path) < 2:
            continue
        checked += 1
        owners = [edge_sec[(u, v)] for u, v in zip(path, path[1:])]
        expected = [s for i, s in enumerate(owners) if i == 0 or owners[i - 1] != s]
        assert secs == expected
        assert abs(sum(durs) - ex.kin.path_time(
            [ex._edge[(u, v)] for u, v in zip(path, path[1:])])) < 1e-6


def test_arrived_oht_stays_in_the_last_section_of_its_route():
    from ufast.cosim.amhs import TransportJob
    from ufast.cosim.heap_instance import HeapInstance
    ex = _executor()
    ex.instance = HeapInstance()
    oht = ex.ohts[0]
    # The route N2 → N3 runs in section 20; the node map gives N3 to section 30.
    job = TransportJob(None, 'N2', 'N3', 0.0, lambda *a: None)
    job.node_path = ['N2', 'N3']
    job.section_path, job.section_durations = ex._split_node_path_by_section(job.node_path)
    job.current_idx = len(job.section_path) - 1
    ex._add_inflight(job.section_path[-1], oht_name=oht.name)
    ex.on_arrive(ex.instance, oht, job, 1.0)
    assert job.section_path == [20]
    assert oht.current_section_id == 20
