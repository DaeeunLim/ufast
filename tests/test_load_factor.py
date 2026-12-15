"""--load-factor: release rate of new lots relative to the dataset."""
import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from ufast.production.file_instance import FileInstance, check_load_factor
from ufast.production.randomizer import Randomizer
from ufast.production.read import read_all

REPO = Path(__file__).resolve().parent.parent
DATASET = REPO / "dataset"
DAY = 86400.0
HORIZON = 10 * DAY


@pytest.fixture(scope='module')
def files():
    return read_all(str(DATASET / 'HVLM'))


# minutes between two releases of each order in dataset/HVLM/order.txt
HVLM_INTERVALS = {'Lot_3': 51.69, 'Lot_4': 51.69, 'HotLot_3': 2016, 'HotLot_4': 2016,
                  'SuperHotLot_3': 27397.61}


def _split(instance, horizon, factor=1.0):
    """(lots in the fab at the start, lots of the orders) of an instance.

    The lots of the orders are created first: for each order those released up to the
    end of the run and one more.
    """
    lots = sorted(instance.dispatchable_lots + instance.active_lots + instance.done_lots,
                  key=lambda lot: lot.idx)
    orders = sum(int(horizon // (minutes * 60 / factor)) + 2 for minutes in HVLM_INTERVALS.values())
    return lots[orders:], lots[:orders]


def _lots(files, load_factor=None):
    """A 10-day instance: (instance, lots in the fab at the start, lots of the orders)."""
    Randomizer().random.seed(0)
    kw = {} if load_factor is None else {'load_factor': load_factor}
    instance = FileInstance(files, HORIZON, True, [], **kw)
    return (instance,) + _split(instance, HORIZON, load_factor or 1.0)


def _releases(lots):
    by_order = {}
    for lot in lots:
        by_order.setdefault(lot.name, []).append(lot.release_at)
    return {name: sorted(times) for name, times in by_order.items()}


def test_the_default_is_the_release_rate_of_the_dataset(files):
    instance, wip, new = _lots(files)
    assert instance.load_factor == 1.0
    releases = _releases(new)
    assert set(releases) == set(HVLM_INTERVALS)
    for name, times in releases.items():
        assert times == pytest.approx([i * HVLM_INTERVALS[name] * 60 for i in range(len(times))])
    _, same_wip, same_new = _lots(files, load_factor=1.0)
    assert _releases(same_new) == releases and len(same_wip) == len(wip)


@pytest.mark.parametrize('factor', [0.5, 0.8, 1.2, 2.0])
def test_the_interval_between_releases_is_divided_by_the_load_factor(files, factor):
    instance, _, new = _lots(files, load_factor=factor)
    assert instance.load_factor == factor
    releases = _releases(new)
    assert set(releases) == set(HVLM_INTERVALS)
    for name, times in releases.items():
        interval = HVLM_INTERVALS[name] * 60 / factor
        assert times == pytest.approx([i * interval for i in range(len(times))])
        # lots are created up to the first one past the end of the run
        assert times[-1] > HORIZON >= times[-2] if len(times) > 1 else times == [0]
    # so the number of regular lots released in ten days grows by the factor: 279 each at 1.0
    in_horizon = sum(t <= HORIZON for t in releases['Lot_3'])
    assert in_horizon == int(HORIZON / (51.69 * 60 / factor)) + 1
    assert in_horizon == pytest.approx(279 * factor, abs=1)


def test_lots_in_the_fab_at_the_start_and_due_date_allowances_do_not_change(files):
    _, wip, new = _lots(files)
    _, wip2, new2 = _lots(files, load_factor=1.5)

    def described(lots):
        return [(lot.name, lot.release_at, lot.deadline_at, len(lot.processed_steps),
                 len(lot.remaining_steps), lot.priority) for lot in lots]
    assert len(wip) > 1000 and described(wip) == described(wip2)
    assert len(new2) > len(new)
    # every new lot keeps the time the dataset gives it from release to due date
    allowance = {lot.name: round(lot.deadline_at - lot.release_at, 3) for lot in new}
    assert len(allowance) == 5
    for lot in new2:
        assert round(lot.deadline_at - lot.release_at, 3) == allowance[lot.name]


@pytest.mark.parametrize('bad', [0, -1.0, float('nan'), float('inf'), 'much', '', None, 10 ** 400])
def test_a_load_factor_that_is_not_a_positive_number_is_rejected(files, bad):
    with pytest.raises(ValueError, match='load_factor must be a positive number'):
        check_load_factor(bad)
    with pytest.raises(ValueError):
        FileInstance(files, HORIZON, True, [], load_factor=bad)
    from ufast.cosim.run import run_ufast
    with pytest.raises(ValueError):                 # before anything is loaded
        run_ufast('no such dataset', 'no such rail', load_factor=bad)


def test_a_load_factor_too_small_for_a_finite_release_interval_is_rejected(files):
    with pytest.raises(ValueError, match='too small'):
        FileInstance(files, HORIZON, True, [], load_factor=1e-306)
    FileInstance(files, HORIZON, True, [], load_factor=0.001)        # a slow fab is fine


def test_the_default_leaves_the_release_times_of_the_dataset_untouched(files):
    # an order released every whole number of seconds keeps whole-number release times,
    # so result files of a default run read exactly as before the option existed
    for kw in ({}, {'load_factor': 1.0}, {'load_factor': 1}):
        _instance, _wip, new = _lots(files, **kw)
        hot = [lot.release_at for lot in new if lot.name == 'HotLot_3']
        assert hot[:3] == [0, 120960, 241920] and all(type(t) is int for t in hot)


def test_the_command_line_takes_a_positive_load_factor(capsys):
    from ufast.cosim.run import _build_arg_parser
    parser = _build_arg_parser()
    assert parser.parse_args([]).load_factor == 1.0
    assert parser.parse_args(['--load-factor', '1.2']).load_factor == 1.2
    for bad in ('0', '-2', 'nan', 'inf', 'much'):
        with pytest.raises(SystemExit):
            parser.parse_args(['--load-factor', bad])
        assert 'must be a positive number' in capsys.readouterr().err


def test_the_command_line_hands_the_load_factor_to_the_run(monkeypatch):
    import ufast.cosim.run as run
    given = {}
    monkeypatch.setattr(run, 'run_ufast', lambda *args, **kw: given.update(kw))
    run._run_cli(run._build_arg_parser().parse_args(['dataset', 'rail', '--load-factor', '1.25']))
    assert given['load_factor'] == 1.25


def _run(tmp_path, monkeypatch, **kw):
    import ufast.cosim.results as results
    from ufast.cosim.run import run_ufast
    monkeypatch.setattr(results, 'DEFAULT_RESULTS_DIR', str(tmp_path / 'results'))
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        instance, _amhs, _ = run_ufast(str(DATASET / 'HVLM'), str(DATASET / 'SMAT2022.rail'),
                                       days=RUN_DAYS, num_oht=100, **kw)
    paths = sorted((tmp_path / 'results').rglob('*.json'), key=os.path.getmtime)
    res = json.loads(paths[-1].read_text(encoding='utf-8'))
    return instance, res, paths[-1].name, out.getvalue()


RUN_DAYS = 0.04         # 57.6 minutes


def _released(instance, factor=1.0):
    """Minutes at which the lots of the orders were released after the start of the run."""
    _, new = _split(instance, RUN_DAYS * DAY, factor)
    return sorted(round(lot.release_at / 60, 2) for lot in new
                  if 0 < lot.release_at <= RUN_DAYS * DAY)


def test_run_ufast_releases_lots_at_the_given_rate_and_records_it(tmp_path, monkeypatch):
    instance, res, name, out = _run(tmp_path, monkeypatch)
    assert res['meta']['load_factor'] == 1.0 and '_lf' not in name
    assert 'load factor' not in out
    # one lot of each of the two regular products after 51.69 minutes
    assert _released(instance) == [51.69, 51.69]
    fast, res_fast, name_fast, out_fast = _run(tmp_path, monkeypatch, load_factor=2.5)
    assert res_fast['meta']['load_factor'] == 2.5 and '_lf2p5_' in name_fast
    assert 'load factor=2.5' in out_fast
    assert fast.load_factor == 2.5
    assert _released(fast, 2.5) == [20.68, 20.68, 41.35, 41.35]
    assert res_fast['production']['active'] == res['production']['active'] + 2


def test_a_load_factor_is_written_into_the_result_name():
    from ufast.cosim.results import auto_result_path
    meta = {'mode': 'production', 'run_id': 'r', 'dataset_short': 'HVLM', 'days': 7, 'num_oht': 25}
    assert '_lf' not in auto_result_path('results', meta)
    assert '_lf' not in auto_result_path('results', dict(meta, load_factor=1.0))
    assert '_queue_lf1p2_s0' in auto_result_path('results', dict(meta, load_factor=1.2,
                                                                 congestion_model='queue'))
    assert '_lf0p8_sw30_' in auto_result_path('results', dict(meta, load_factor=0.8,
                                                              static_warmup_days=30))
