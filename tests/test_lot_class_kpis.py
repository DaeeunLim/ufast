"""Transport KPIs per lot class (Regular / Hot / SuperHot) in the co-simulation results.

The class of a transport is the class of the lot it carries, by the lot name of the
SMT2020 datasets (Lot_*, HotLot_*, SuperHotLot_*), the same grouping as for the
production KPIs.
"""
import contextlib
import csv
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import ufast.cosim.amhs as amhs_module  # noqa: E402
import ufast.cosim.results as results_module  # noqa: E402
from ufast.cosim.amhs import AMHSExecutor, TransportJob  # noqa: E402
from ufast.cosim.results import (  # noqa: E402
    _lot_class_kpis, _percentile, categorize, save_csv_exports)

REPO = Path(__file__).resolve().parent.parent
DATASET = str(REPO / 'dataset' / 'HVLM')
RAIL = str(REPO / 'dataset' / 'SMAT2022.rail')
CLASSES = ('Regular', 'Hot', 'SuperHot', 'Other')


def _job(lot_name, dur=0.0, wait=0.0, blocked=0.0):
    job = TransportJob(SimpleNamespace(name=lot_name), 'a', 'b', 0.0, lambda dt, dur: None)
    job.dur, job.wait, job.blocked_s = dur, wait, blocked
    return job


def _executor():
    ex = object.__new__(AMHSExecutor)
    ex.lot_stats = {}
    ex.measurement_start_time = 0.0
    ex.total_blocked_time = ex.cruise_blocked_time = 0.0
    ex.blocked_time_by_section = {}
    return ex


def test_the_class_of_a_lot_is_read_from_its_name():
    assert [categorize(name) for name in ('Lot_3', 'HotLot_4', 'SuperHotLot_3', 'Wafer_1')] \
        == ['Regular', 'Hot', 'SuperHot', 'Other']


def test_delivered_transports_are_summed_per_lot_name():
    ex = _executor()
    ex._count_for_lot(_job('Lot_3', dur=100.0, wait=20.0), 120.0)
    ex._count_for_lot(_job('Lot_3', dur=300.0, wait=0.0, blocked=50.0), 300.0)
    ex._count_for_lot(_job('HotLot_3', dur=80.0, wait=10.0), 90.0)
    assert ex.lot_stats['Lot_3'] == {'jobs': 2, 'transport': 400.0, 'wait': 20.0, 'blocked': 50.0,
                                     'blocked_jobs': 1, 'delivery': [120.0, 300.0]}
    assert ex.lot_stats['HotLot_3']['jobs'] == 1


def test_a_from_to_job_has_no_lot_and_is_left_out():
    ex = _executor()
    job = _job('x')
    job.lot = 'job_17'                       # from-to runs carry a job id, not a lot
    ex._count_for_lot(job, 10.0)
    assert ex.lot_stats == {}


def test_the_kpis_of_a_class_cover_all_its_lot_names():
    stats = {
        'Lot_3': {'jobs': 3, 'transport': 300.0, 'wait': 30.0, 'blocked': 60.0, 'blocked_jobs': 1,
                  'delivery': [100.0, 110.0, 120.0]},
        'Lot_4': {'jobs': 1, 'transport': 500.0, 'wait': 70.0, 'blocked': 0.0, 'blocked_jobs': 0,
                  'delivery': [570.0]},
        'HotLot_3': {'jobs': 2, 'transport': 100.0, 'wait': 0.0, 'blocked': 10.0, 'blocked_jobs': 2,
                     'delivery': [60.0, 40.0]},
        'SuperHotLot_3': {'jobs': 5, 'transport': 150.0, 'wait': 0.0, 'blocked': 0.0,
                          'blocked_jobs': 0, 'delivery': [50.0, 10.0, 30.0, 20.0, 40.0]},
    }
    kpis = _lot_class_kpis(stats)
    assert list(kpis) == ['Regular', 'Hot', 'SuperHot']      # a class without transports is left out
    # the 95th percentile of the delivery times, as for the whole run: 10..50 -> 48
    assert kpis['SuperHot']['delivery_p95_s'] == 48.0 and kpis['SuperHot']['jobs'] == 5
    assert kpis['Hot']['delivery_p95_s'] == 59.0 and kpis['Hot']['jobs'] == 2
    assert kpis['Regular'] == {
        'jobs': 4, 'avg_transport_s': 200.0, 'avg_oht_wait_s': 25.0, 'avg_delivery_s': 225.0,
        'delivery_p95_s': 502.5,
        'blocked_time_s': 60.0, 'avg_blocked_s': 15.0, 'blocked_job_pct': 25.0}
    assert kpis['Hot']['blocked_job_pct'] == 100.0 and kpis['Hot']['avg_blocked_s'] == 5.0
    assert _lot_class_kpis({}) == {}


def test_a_wait_is_booked_on_the_transport_that_waited():
    ex = _executor()
    job = _job('Lot_3')
    ex._count_blocked_time(SimpleNamespace(deferred_job=None), job, 7, 10.0, 40.0)
    assert job.blocked_s == 30.0 and ex.total_blocked_time == 30.0


def test_the_wait_of_a_circulating_vehicle_goes_to_the_job_it_was_given():
    ex = _executor()
    leg = _job('x')
    leg.lot, leg.cruise = None, True
    given = _job('HotLot_3')
    given.request_time = 12.0
    ex._count_blocked_time(SimpleNamespace(deferred_job=None), leg, 7, 0.0, 5.0)    # idle wait
    assert (ex.cruise_blocked_time, ex.total_blocked_time, leg.blocked_s) == (5.0, 0.0, 0.0)
    # given the job at 12 while it waited from 5 to 25: only the 13 s after that are the
    # wait of the transport
    ex._count_blocked_time(SimpleNamespace(deferred_job=given), leg, 7, 5.0, 25.0)
    assert (ex.cruise_blocked_time, ex.total_blocked_time) == (12.0, 13.0)
    assert (given.blocked_s, leg.blocked_s) == (13.0, 0.0)
    assert ex.blocked_time_by_section == {7: 13.0}


def test_no_wait_is_booked_on_a_transport_before_the_measurement_starts():
    ex = _executor()
    ex.measurement_start_time = 100.0
    job = _job('Lot_3')
    ex._count_blocked_time(SimpleNamespace(deferred_job=None), job, 7, 10.0, 40.0)
    assert job.blocked_s == 0.0


# ── a co-simulation run ──────────────────────────────────────────────────────────────

RUNS = {
    'parked': dict(idle_positioning='off'),
    'circulating': dict(idle_positioning='circulate'),
    # the measurement starts after 0.004 days: transports asked for before are not counted
    'measured later': dict(days=0.012, amhs_settling_days=0.004),
}


@pytest.fixture(scope='module', params=list(RUNS))
def run(request, tmp_path_factory):
    """A short run with a fleet large enough to block: (results, executor, all jobs, files)."""
    from ufast.cosim.run import run_ufast
    out = tmp_path_factory.mktemp('results')
    patch = pytest.MonkeyPatch()
    patch.setattr(results_module, 'DEFAULT_RESULTS_DIR', str(out))
    jobs = []
    init = TransportJob.__init__

    def registering(self, *args, **kwargs):
        init(self, *args, **kwargs)
        jobs.append(self)

    patch.setattr(amhs_module.TransportJob, '__init__', registering)
    shown = []                               # the run must not open the viewer
    patch.setitem(sys.modules, 'ufast.viz.rerun_replay',
                  SimpleNamespace(show_run=lambda rail, path: shown.append(path)))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            _instance, amhs, _ = run_ufast(DATASET, RAIL, viz=True,
                                           **{'days': 0.005, 'num_oht': 400, **RUNS[request.param]})
    finally:
        patch.undo()
    files = sorted(str(path) for path in out.rglob('*') if path.is_file())
    result = json.load(open(next(f for f in files if f.endswith('.json')
                                 and not f.endswith('_trajectories.json'))))
    assert len(shown) == 1
    return result, amhs, jobs, files


def test_the_classes_add_up_to_the_totals(run, request):
    result, amhs, _jobs, _files = run
    name = request.node.callspec.params['run']
    kpi = result['amhs']
    classes = kpi['by_lot_class']
    assert set(classes) <= set(CLASSES)
    assert sum(c['jobs'] for c in classes.values()) == kpi['total_jobs'] > 0
    if name == 'measured later':
        # most transports were asked for before the measurement started
        assert kpi['total_jobs'] < len(amhs.trip_log)
    else:
        assert {'Regular', 'Hot'} <= set(classes)
    # a class whose transports of the window were all still under way has no times
    served = [c for c in classes.values() if c['jobs']]
    for c in classes.values():
        if not c['jobs']:
            assert c['requested_jobs'] > 0 and c['avg_transport_s'] is None
    weighted = sum(c['jobs'] * c['avg_transport_s'] for c in served) / kpi['total_jobs']
    assert weighted == pytest.approx(kpi['avg_transport_s'], abs=0.02)
    weighted = sum(c['jobs'] * c['avg_delivery_s'] for c in served) / kpi['total_jobs']
    assert weighted == pytest.approx(kpi['avg_delivery_s'], abs=0.02)
    for c in served:
        assert c['avg_delivery_s'] == pytest.approx(c['avg_transport_s'] + c['avg_oht_wait_s'], abs=0.02)
        assert 0.0 <= c['blocked_job_pct'] <= 100.0
        assert c['avg_blocked_s'] == pytest.approx(c['blocked_time_s'] / c['jobs'], abs=0.01)


def test_every_wait_of_a_transport_is_booked_on_exactly_one_job(run):
    result, amhs, jobs, _files = run
    assert amhs.total_blocked_time > 0
    assert sum(job.blocked_s for job in jobs) == pytest.approx(amhs.total_blocked_time)
    assert all(job.blocked_s == 0.0 for job in jobs if job.cruise)
    # the classes hold the waits of the delivered transports of lots
    counted = sum(c['blocked_time_s'] for c in result['amhs']['by_lot_class'].values())
    in_stats = sum(s['blocked'] for s in amhs.lot_stats.values())
    assert counted == pytest.approx(in_stats, abs=0.02)
    assert in_stats <= amhs.total_blocked_time + 1e-6
    # per class: exactly the delivered transports of its lots that count for the statistics
    for name, kpis in result['amhs']['by_lot_class'].items():
        mine = [job for job in jobs if job.lot is not None and job.count_for_stats
                and job.dur > 0 and categorize(job.lot.name) == name]
        assert kpis['jobs'] == len(mine)
        assert kpis['blocked_time_s'] == pytest.approx(sum(job.blocked_s for job in mine), abs=0.01)
        if not mine:                          # requested in the window, none delivered yet
            assert kpis['blocked_job_pct'] is None and kpis['delivery_p95_s'] is None
            continue
        assert kpis['blocked_job_pct'] == pytest.approx(
            100.0 * sum(job.blocked_s > 0 for job in mine) / len(mine), abs=0.01)
        delivery = sorted(job.wait + job.dur for job in mine)
        assert kpis['delivery_p95_s'] == pytest.approx(_percentile(delivery, 95), abs=0.01)
    assert result['amhs']['blocked_time_s'] == pytest.approx(amhs.total_blocked_time, abs=0.01)


def test_the_trip_file_names_the_lot_its_class_and_its_wait(run):
    result, amhs, _jobs, files = run
    with open(next(f for f in files if f.endswith('_trips.csv')), newline='', encoding='utf-8') as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0])[-3:] == ['lot_name', 'lot_class', 'blocked_s']
    assert all(row['lot_class'] == categorize(row['lot_name']) for row in rows)
    assert {row['lot_class'] for row in rows} >= {'Regular', 'Hot'}
    # a transport cannot have waited for longer than it took from request to delivery
    assert all(0.0 <= float(row['blocked_s'])
               <= float(row['delivery_time']) - float(row['request_time']) + 1e-6 for row in rows)
    assert any(float(row['blocked_s']) > 0 for row in rows)


def test_a_trip_without_a_lot_has_no_class(tmp_path):
    trips = [{'oht_id': 'OHT_0001', 'request_time': 0.0, 'assignment_time': 1.0,
              'delivery_time': 9.0, 'empty_duration': 3.0, 'loaded_duration': 5.0,
              'congestion': 1.0, 'empty_path': [1], 'loaded_path': [1, 2]}]      # e.g. a from-to job
    written = save_csv_exports(str(tmp_path / 'r.json'), trip_log=trips)
    with open(written[0], newline='', encoding='utf-8') as f:
        row = next(csv.DictReader(f))
    assert (row['lot_name'], row['lot_class'], row['blocked_s']) == ('', '', '0.0')


def test_the_run_still_writes_the_trajectory_file(run):
    # the extra columns of the trip log are for _trips.csv; the trajectory takes the rest
    _result, amhs, _jobs, files = run
    from ufast.viz.trajectory import TrajectoryLog
    assert any(f.endswith('_trajectories.json') for f in files)
    log = TrajectoryLog.from_amhs_log(amhs.trip_log, amhs.initial_positions)
    assert len(log.trips) == len(amhs.trip_log) > 0
    assert 'lot_name' in amhs.trip_log[0] and not hasattr(log.trips[0], 'lot_name')


def test_a_from_to_run_has_no_lot_classes(tmp_path, monkeypatch):
    from ufast.cosim import run_fromto
    monkeypatch.setattr(results_module, 'DEFAULT_RESULTS_DIR', str(tmp_path))
    monkeypatch.setattr(run_fromto, 'DEFAULT_RESULTS_DIR', str(tmp_path))
    with contextlib.redirect_stdout(io.StringIO()):
        result = run_fromto.run_fromto(str(REPO / 'dataset' / 'case1.rail'),
                                       str(REPO / 'dataset' / 'case1_Fromto.dat'),
                                       num_oht=10, sim_duration_s=1800.0)
    saved = json.load(open(result['result_path']))
    assert saved['amhs']['total_jobs'] > 0 and 'by_lot_class' not in saved['amhs']
