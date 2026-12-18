"""Transport completion rate: of the transports requested in the measurement window,
the share delivered by the end of the run, and what was left at the end."""
import contextlib
import io
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import ufast.cosim.amhs as amhs_module  # noqa: E402
from ufast.cosim import aggregate, analyze  # noqa: E402
from ufast.cosim import run as run_module  # noqa: E402
from ufast.cosim import run_fromto as fromto_module  # noqa: E402
from ufast.cosim.results import _completion_rate, _lot_class_kpis, categorize  # noqa: E402

RUNS = {
    "plain": dict(days=0.02, num_oht=100),
    # the measurement starts after a third of the run: transports asked for before it
    # are delivered in the window and belong to neither count
    "measured later": dict(days=0.03, num_oht=100, static_warmup_days=0.005,
                           amhs_settling_days=0.005),
    # three vehicles for a fab: requests pile up
    "too few vehicles": dict(days=0.02, num_oht=3),
    # the same with a window that starts later: requests of before it still wait at the end
    "too few vehicles, measured later": dict(days=0.02, num_oht=3, amhs_settling_days=0.005),
}


@pytest.fixture(scope="module", params=list(RUNS))
def run(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp("rate")
    jobs = []
    init = amhs_module.TransportJob.__init__

    def registering(self, *args, **kwargs):
        init(self, *args, **kwargs)
        jobs.append(self)

    amhs_module.TransportJob.__init__ = registering
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            _instance, amhs, _ = run_module.run_ufast(
                str(REPO / "dataset" / "HVLM"), str(REPO / "dataset" / "SMAT2022.rail"),
                results_dir=str(folder), **RUNS[request.param])
    finally:
        amhs_module.TransportJob.__init__ = init
    (path,) = folder.glob("*/*.json")
    result = json.loads(path.read_text(encoding="utf-8"))
    return {"name": request.param, "path": path, "result": result, "amhs": amhs,
            "of_lots": [job for job in jobs if job.lot is not None]}


def test_the_rate_is_delivered_over_requested_in_the_window(run):
    kpi, amhs = run["result"]["amhs"], run["amhs"]
    start = amhs.measurement_start_time
    in_window = [job for job in run["of_lots"] if job.request_time >= start]
    assert kpi["total_requested_jobs"] == len(run["of_lots"])
    assert kpi["measured_requested_jobs"] == len(in_window) > 0
    # total_jobs counts exactly those of them that were delivered
    delivered = [job for job in in_window if job.dur > 0]
    assert kpi["total_jobs"] == len(delivered)
    assert kpi["completion_rate"] == round(len(delivered) / len(in_window), 6)
    assert 0.0 <= kpi["completion_rate"] <= 1.0
    if run["name"] != "too few vehicles, measured later":
        assert kpi["completion_rate"] > 0.0
    if "measured later" in run["name"]:
        assert start > 0 and len(in_window) < len(run["of_lots"])
        # transports asked for before the window and delivered in it are in no count
        assert any(job.request_time < start and job.dur > 0 for job in run["of_lots"])


def test_what_is_left_at_the_end(run):
    kpi, amhs = run["result"]["amhs"], run["amhs"]
    start = amhs.measurement_start_time
    left = [job for job in run["of_lots"]
            if job.request_time >= start and job.dur == 0]
    assert kpi["undelivered_end"] == len(left) == kpi["measured_requested_jobs"] - kpi["total_jobs"]
    waiting = [job for job in amhs.pending if job.request_time >= start]
    assert kpi["pending_end"] == len(waiting) <= kpi["undelivered_end"]
    assert all(job in left for job in waiting)
    if run["name"] == "too few vehicles":
        assert kpi["pending_end"] > 100 and kpi["completion_rate"] < 0.5
    elif run["name"] == "too few vehicles, measured later":
        # the vehicles are still busy with requests of before the window: those are in the
        # queue at the end and in neither count, and none of the window was delivered
        assert len(amhs.pending) > kpi["pending_end"] > 0
        assert any(job.request_time < start for job in amhs.pending)
        assert kpi["completion_rate"] < 0.5
    else:
        # an ample fleet: what is left is under way, nothing waits for a vehicle
        assert kpi["pending_end"] == 0 and kpi["completion_rate"] > 0.9


def test_the_classes_add_up(run):
    kpi = run["result"]["amhs"]
    classes = kpi["by_lot_class"]
    assert sum(c["requested_jobs"] for c in classes.values()) == kpi["measured_requested_jobs"]
    assert sum(c["jobs"] for c in classes.values()) == kpi["total_jobs"]
    start = run["amhs"].measurement_start_time
    for name, c in classes.items():
        mine = [job for job in run["of_lots"]
                if job.request_time >= start and categorize(job.lot.name) == name]
        assert c["requested_jobs"] == len(mine) > 0
        assert c["completion_rate"] == round(c["jobs"] / len(mine), 6)


def test_the_report_and_the_aggregation_show_it(run, capsys):
    analyze._amhs_summary(run["result"])
    line = next(l for l in capsys.readouterr().out.splitlines() if "requested / delivered" in l)
    kpi = run["result"]["amhs"]
    assert f"{kpi['measured_requested_jobs']:,} requested" in line
    assert f"{100 * kpi['completion_rate']:.2f}% delivered" in line
    assert f"{kpi['undelivered_end']:,} not delivered" in line
    assert f"({kpi['pending_end']:,} waiting for a vehicle)" in line
    (group,) = aggregate.aggregate_runs(aggregate.load_runs([str(run["path"])]))
    for name in ("completion_rate", "measured_requested_jobs", "undelivered_end", "pending_end"):
        assert group["metrics"][f"amhs.{name}"]["mean"] == kpi[name]
    assert "amhs.by_lot_class.Regular.completion_rate" in group["metrics"]


def test_only_transports_of_lots_requested_in_the_window_are_counted():
    from collections import deque
    from types import SimpleNamespace
    ex = object.__new__(amhs_module.AMHSExecutor)
    ex.idle, ex.pending, ex.event_log, ex.max_queue = [], deque(), None, 0
    ex.measurement_start_time, ex.total_requested_jobs = 100.0, 0
    ex.measured_requested_jobs, ex.lot_requested = 0, {}
    lot = SimpleNamespace(name="HotLot_7")
    ex.request_transport(lot, "a", "b", 99.9, lambda dt, dur: None)       # before the window
    assert (ex.total_requested_jobs, ex.measured_requested_jobs, ex.lot_requested) == (1, 0, {})
    ex.request_transport(None, "a", "b", 150.0, lambda dt, dur: None)      # no lot: never counted
    assert (ex.total_requested_jobs, ex.measured_requested_jobs, ex.lot_requested) == (2, 0, {})
    ex.request_transport(lot, "a", "b", 100.0, lambda dt, dur: None)      # the window starts here
    ex.request_transport("job-1", "a", "b", 150.0, lambda dt, dur: None)  # a lot without a name
    assert (ex.total_requested_jobs, ex.measured_requested_jobs) == (4, 2)
    assert ex.lot_requested == {"HotLot_7": 1}
    # the count of the results leaves out what total_jobs can never hold
    in_queue = [job for job in ex.pending if job.count_for_stats and job.lot is not None]
    assert len(ex.pending) == 4 and len(in_queue) == 2


def test_the_report_says_nothing_without_requests(capsys):
    blank = {"amhs": {"total_jobs": 0, "avg_free_flow_s": 0.0, "avg_transport_s": 0.0,
                      "avg_congestion_factor": 0.0, "avg_oht_wait_s": 0.0, "max_queue": 0,
                      "max_node_inflight": 0, "oht_busy_end": 0, "oht_count": 1,
                      "measured_requested_jobs": 0, "completion_rate": None,
                      "undelivered_end": 0, "pending_end": 0}}
    try:
        analyze._amhs_summary(blank)
    except KeyError:
        pass                    # keys the rest of the report wants are not the point here
    assert "requested / delivered" not in capsys.readouterr().out


def test_no_request_no_rate():
    assert _completion_rate(0, 0) is None
    assert _completion_rate(3, 4) == 0.75
    # a class with requests of the window and no delivery yet is listed, without times
    classes = _lot_class_kpis({}, {"HotLot_1": 2, "Lot_1": 0})
    assert set(classes) == {"Hot"}
    assert classes["Hot"]["requested_jobs"] == 2 and classes["Hot"]["jobs"] == 0
    assert classes["Hot"]["completion_rate"] == 0.0 and classes["Hot"]["blocked_time_s"] == 0.0
    for name in ("avg_transport_s", "avg_oht_wait_s", "avg_delivery_s", "delivery_p95_s",
                 "avg_blocked_s", "blocked_job_pct"):
        assert classes["Hot"][name] is None
    # with a delivery the values are those of before
    stats = {"HotLot_1": {"jobs": 1, "transport": 90.0, "wait": 10.0, "blocked": 4.0,
                          "blocked_jobs": 1, "delivery": [100.0]}}
    with_one = _lot_class_kpis(stats, {"HotLot_1": 2})["Hot"]
    assert {k: v for k, v in with_one.items() if k not in ("requested_jobs", "completion_rate")} \
        == _lot_class_kpis(stats)["Hot"]
    assert with_one["completion_rate"] == 0.5 and with_one["avg_delivery_s"] == 100.0
    # without the requests (a caller of before) the block is the one of before
    assert _lot_class_kpis({}) == {}


def test_a_logistics_only_run_has_the_same_rate_twice(tmp_path):
    with contextlib.redirect_stdout(io.StringIO()):
        out = fromto_module.run_fromto(str(REPO / "dataset" / "case1.rail"),
                                       str(REPO / "dataset" / "case1_Fromto.dat"), num_oht=10,
                                       sim_duration_s=7200.0, seed=0, results_dir=str(tmp_path))
    result = json.loads(Path(out["result_path"]).read_text(encoding="utf-8"))
    amhs, transport = result["amhs"], result["transport"]
    assert amhs["measured_requested_jobs"] == amhs["total_requested_jobs"] == transport["lots_generated"] > 0
    assert amhs["completion_rate"] == round(transport["completion_rate"], 6)
    assert amhs["undelivered_end"] == transport["lots_generated"] - transport["lots_completed"]
    assert "by_lot_class" not in amhs
