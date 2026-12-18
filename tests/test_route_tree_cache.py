"""The searches FastCostEngine keeps per origin node: same answers as a search made anew,
one search per origin while no weight changes, dropped when a weight changes."""
import contextlib
import io
import random
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from ufast.route import fast_pathfinder  # noqa: E402
from ufast.route.route_manager import RouteManager  # noqa: E402

RAIL = str(REPO / "dataset" / "case1.rail")


def _manager():
    rm = RouteManager()
    with contextlib.redirect_stdout(io.StringIO()):
        rm.load_from_rail(RAIL)
    return rm


def _engine(rm):
    engine = rm.pathfinder._get_fast_engine()
    assert isinstance(engine, fast_pathfinder.FastCostEngine)
    return engine


def _queries(rm, n=60, seed=1):
    names = sorted(rm.network.nodes)
    rng = random.Random(seed)
    origins = rng.sample(names, 8)
    return [(rng.choice(origins), rng.sample(names, 5)) for _ in range(n)]


def _anew(rm, origin, targets):
    """The answer of a search that keeps nothing: an engine built for this one question."""
    return fast_pathfinder.FastCostEngine(rm.pathfinder).cost_search(origin, targets)


def test_one_search_per_origin_and_the_answers_of_a_search_made_anew():
    rm = _manager()
    engine = _engine(rm)
    queries = _queries(rm)
    for origin, targets in queries:
        assert engine.cost_search(origin, targets) == _anew(rm, origin, targets)
    origins = {origin for origin, _ in queries}
    assert engine.searches == len(origins) == len(engine._trees) < len(queries)
    # the same questions again: no search at all
    for origin, targets in queries:
        engine.cost_search(origin, targets)
    assert engine.searches == len(origins)


def test_a_changed_weight_drops_what_was_kept():
    rm = _manager()
    engine = _engine(rm)
    names = sorted(rm.network.nodes)
    origin = names[0]
    before = engine.cost_search(origin, names)
    assert engine.searches == 1
    # make one node on a route expensive, the way the bridge reports it
    far = max((n for n in names if len(before[n][2]) > 3), key=lambda n: before[n][0])
    middle = before[far][2][len(before[far][2]) // 2]
    rm.network.nodes[middle].traffic_penalty = 50.0
    rm.pathfinder.notify_penalty_changed([middle])
    after = engine.cost_search(origin, names)
    assert engine.searches == 2 and len(engine._trees) == 1
    assert after == _anew(rm, origin, names)
    assert after[far][0] > before[far][0]
    # and back: the first answers again, by a new search
    rm.network.nodes[middle].traffic_penalty = 1.0
    rm.pathfinder.notify_penalty_changed([middle])
    assert engine.cost_search(origin, names) == before
    assert engine.searches == 3


def test_recomputing_all_weights_to_the_same_values_keeps_the_searches():
    rm = _manager()
    engine = _engine(rm)
    names = sorted(rm.network.nodes)
    engine.cost_search(names[0], names[:5])
    engine.mark_all_dirty()                       # nothing changed in fact
    engine.cost_search(names[0], names[5:10])
    assert engine.searches == 1
    rm.network.nodes[names[3]].traffic_penalty = 9.0
    engine.mark_all_dirty()                       # now one did
    engine.cost_search(names[0], names[5:10])
    assert engine.searches == 2


def test_the_number_kept_is_limited_and_the_oldest_goes_first():
    rm = _manager()
    engine = _engine(rm)
    assert engine.tree_limit == engine.TREE_CACHE_BYTES // (12 * len(engine.node_names))
    engine.tree_limit = 3
    names = sorted(rm.network.nodes)
    for origin in names[:5]:
        assert engine.cost_search(origin, names[10:15]) == _anew(rm, origin, names[10:15])
    assert list(engine._trees) == [engine.idx[n] for n in names[2:5]]
    assert engine.searches == 5
    engine.cost_search(names[4], names[20:25])    # kept
    assert engine.searches == 5
    assert engine.cost_search(names[0], names[10:15]) == _anew(rm, names[0], names[10:15])
    assert engine.searches == 6                   # had gone, searched again


def test_a_kept_search_is_not_changed_by_its_readers():
    rm = _manager()
    engine = _engine(rm)
    names = sorted(rm.network.nodes)
    first = engine.cost_search(names[0], names)
    first[names[5]][2].append("changed by the caller")
    again = engine.cost_search(names[0], names)
    assert again[names[5]][2][-1] == names[5]
    assert engine.searches == 1


@pytest.mark.parametrize("routing", ["off", "dynamic"])
def test_a_run_searches_once_per_origin_only_with_static_routing(routing, tmp_path):
    from ufast.cosim import run_fromto as fromto_module
    calls = []
    engines = []
    search = fast_pathfinder.FastCostEngine.cost_search

    def counted(self, origin, targets):
        calls.append(origin)
        engines.append(self)
        return search(self, origin, targets)

    fast_pathfinder.FastCostEngine.cost_search = counted
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            fromto_module.run_fromto(RAIL, str(REPO / "dataset" / "case1_Fromto.dat"), num_oht=20,
                                     sim_duration_s=1800.0, seed=0, routing_model=routing,
                                     results_dir=str(tmp_path))
    finally:
        fast_pathfinder.FastCostEngine.cost_search = search
    engine = engines[0]
    assert all(e is engine for e in engines) and len(calls) > 100
    if routing == "off":
        assert engine.searches == len(set(calls)) < len(calls)
    else:
        assert len(set(calls)) < engine.searches <= len(calls)
