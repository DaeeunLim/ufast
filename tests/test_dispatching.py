"""Production lot-dispatch rules: the built-in ones and rule files (--custom-dispatcher)."""
import contextlib
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ufast.common.strategy_loader import StrategyLoadError
from ufast.production.dispatching.dispatcher import (
    Dispatchers, as_dispatching_rule, dispatcher_map, load_custom_dispatcher)
from ufast.production.greedy import get_lots_to_dispatch_by_machine

REPO = Path(__file__).resolve().parent.parent
DATASET = REPO / "dataset"
EXAMPLE = REPO / "examples" / "custom_dispatching_example.py"


def _lot(name, *, due=1000.0, since=0.0, step_time=10.0, priority=10, setup='',
         setup_time=None, cqt=None, remaining=100.0, step_name='step', batch=1):
    step = SimpleNamespace(setup_needed=setup, setup_time=setup_time, step_name=step_name,
                           batch_min=1, batch_max=batch,
                           processing_time=SimpleNamespace(avg=lambda: step_time))
    return SimpleNamespace(name=name, deadline_at=due, free_since=since, priority=priority,
                           actual_step=step, cqt_waiting=cqt, remaining_time=remaining,
                           cr=lambda time: (due - time) / remaining, ptuple=None)


def _machine(**kw):
    return SimpleNamespace(**dict(dict(min_runs_left=None, min_runs_setup=None, current_setup='',
                                       family='F', dispatch_failed=0), **kw))


def _order(rule, lots, machine=None, setups=None, time=50.0):
    fn = dispatcher_map[rule] if isinstance(rule, str) else rule
    machine = machine or _machine()
    return [lot.name for lot in sorted(lots, key=lambda lot: fn(lot, time, machine, setups or {}))]


NEW_RULES = ('edd', 'spt', 'lpt')


# ── the built-in rules ───────────────────────────────────────────────────────────────

def test_the_built_in_rules():
    assert list(dispatcher_map) == ['fifo', 'cr', 'random', 'edd', 'spt', 'lpt']


def test_edd_takes_the_earliest_due_date_first():
    lots = [_lot('a', due=300, since=1), _lot('b', due=100, since=3), _lot('c', due=200, since=2)]
    assert _order('edd', lots) == ['b', 'c', 'a']
    assert _order('fifo', lots) == ['a', 'c', 'b']          # the same lots in waiting order


def test_spt_and_lpt_go_by_the_processing_time_of_the_waiting_step():
    lots = [_lot('a', step_time=30, since=1), _lot('b', step_time=10, since=3),
            _lot('c', step_time=20, since=2)]
    assert _order('spt', lots) == ['b', 'c', 'a']
    assert _order('lpt', lots) == ['a', 'c', 'b']


@pytest.mark.parametrize('rule', NEW_RULES)
def test_lots_equal_under_the_rule_go_in_the_order_they_started_to_wait(rule):
    lots = [_lot('a', since=30), _lot('b', since=10), _lot('c', since=20)]
    assert _order(rule, lots) == ['b', 'c', 'a']


@pytest.mark.parametrize('rule', NEW_RULES)
def test_the_rule_decides_only_behind_the_standard_prefix(rule):
    # 'first' would be last under every rule: late due date, and a processing time
    # that is neither the shortest nor the longest ... 
    def lots(**first):
        return [_lot('first', due=900, step_time=20, since=9, **first),
                _lot('x', due=100, step_time=10, since=1), _lot('y', due=200, step_time=30, since=2)]
    assert _order(rule, lots())[0] != 'first'
    # ... but it goes first as the higher priority class,
    assert _order(rule, lots(priority=20))[0] == 'first'
    # as the lot under a queue-time limit,
    assert _order(rule, lots(cqt=1))[0] == 'first'
    # as the lot that needs no setup when the others do,
    others_need_setup = lots()
    for lot in others_need_setup[1:]:
        lot.actual_step.setup_needed, lot.actual_step.setup_time = 'S', 600
    assert _order(rule, others_need_setup)[0] == 'first'
    # and as the lot that keeps the running minimum-run setup
    keeps_setup = lots(setup='R')
    assert _order(rule, keeps_setup, _machine(min_runs_left=3, min_runs_setup='R',
                                              current_setup='R'))[0] == 'first'


@pytest.mark.parametrize('rule,key', [('edd', (700.0, 5.0)), ('spt', (40.0, 5.0)),
                                      ('lpt', (-40.0, 5.0))])
def test_the_sort_key_is_the_standard_prefix_followed_by_the_rule(rule, key):
    lot = _lot('a', due=700.0, since=5.0, step_time=40.0, priority=20, setup='S', setup_time=60)
    machine = _machine(current_setup='T')
    assert Dispatchers.standard_prefix(lot, machine, {}) == (0, 1, 60, -20)
    assert dispatcher_map[rule](lot, 50.0, machine, {}) == (0, 1, 60, -20) + key
    assert lot.ptuple == (0, 1, 60, -20) + key
    # without a machine (lot-based dispatching) only the priority class comes first
    assert dispatcher_map[rule](lot, 50.0) == (-20,) + key


@pytest.mark.parametrize('rule', NEW_RULES)
def test_a_setup_time_from_the_setup_table_counts_as_well(rule):
    lot = _lot('a', setup='S')                               # the step names no setup time
    machine = _machine(current_setup='T')
    assert dispatcher_map[rule](lot, 50.0, machine, {('T', 'S'): 300})[:4] == (0, 1, 300, -10)
    assert dispatcher_map[rule](lot, 50.0, machine, {('', 'S'): 200})[:4] == (0, 1, 200, -10)
    assert dispatcher_map[rule](lot, 50.0, machine, {})[:4] == (0, 1, 0, -10)


def test_the_earlier_rules_keep_their_sort_keys():
    lot = _lot('a', due=700.0, since=5.0, priority=20, setup='S', setup_time=60, remaining=130.0)
    machine = _machine(current_setup='T')
    assert dispatcher_map['fifo'](lot, 50.0, machine, {}) == (0, 1, 60, -20, 5.0, 700.0)
    assert dispatcher_map['fifo'](lot, 50.0) == (-20, 5.0, 700.0)
    assert dispatcher_map['cr'](lot, 50.0, machine, {}) == (0, 1, 60, -20, 5.0)
    assert dispatcher_map['cr'](lot, 50.0) == (-20, 5.0)
    assert len(dispatcher_map['random'](lot, 50.0, machine, {})) == 3


def test_a_rule_may_give_a_number_instead_of_a_tuple():
    by_name = Dispatchers.rule(lambda lot, time: ord(lot.name))
    assert _order(by_name, [_lot('c'), _lot('a'), _lot('b')]) == ['a', 'b', 'c']
    assert by_name(_lot('a', priority=20), 0.0) == (-20, ord('a'))


def test_a_rule_is_given_the_simulation_time():
    seen = []
    rule = Dispatchers.rule(lambda lot, time: seen.append(time) or 0)
    rule(_lot('a'), 123.0, _machine(), {})
    rule(_lot('a'), 456.0)
    assert seen == [123.0, 456.0]


def _instance(machine):
    return SimpleNamespace(current_time=50.0, setups={}, usable_machines=[machine],
                           family_machines={'F': [machine]})


@pytest.mark.parametrize('rule,expected', [('fifo', 'a'), ('edd', 'b'), ('spt', 'c'), ('lpt', 'd')])
def test_a_tool_takes_the_lot_the_rule_puts_first(rule, expected):
    machine = _machine()
    machine.waiting_lots = [_lot('a', due=400, step_time=20, since=1),
                            _lot('b', due=100, step_time=20, since=2),
                            _lot('c', due=300, step_time=10, since=3),
                            _lot('d', due=200, step_time=30, since=4)]
    chosen, lots = get_lots_to_dispatch_by_machine(_instance(machine), dispatcher_map[rule], machine)
    assert chosen is machine and [lot.name for lot in lots] == [expected]


@pytest.mark.parametrize('rule,expected', [('fifo', 'p'), ('edd', 'q'), ('spt', 'q'), ('lpt', 'p')])
def test_a_batching_tool_takes_the_full_batch_the_rule_puts_first(rule, expected):
    # two full batches of two lots; the rule decides between them by their first lot
    machine = _machine()
    machine.waiting_lots = [
        _lot('p1', step_name='p', batch=2, due=400, step_time=30, since=1),
        _lot('p2', step_name='p', batch=2, due=400, step_time=30, since=1),
        _lot('q1', step_name='q', batch=2, due=100, step_time=10, since=2),
        _lot('q2', step_name='q', batch=2, due=100, step_time=10, since=2)]
    _, lots = get_lots_to_dispatch_by_machine(_instance(machine), dispatcher_map[rule], machine)
    assert [lot.name for lot in lots] == [expected + '1', expected + '2']


def test_a_full_batch_goes_before_a_lot_the_rule_prefers():
    machine = _machine()
    machine.waiting_lots = [
        _lot('p1', step_name='p', batch=2, due=400, since=1),
        _lot('p2', step_name='p', batch=2, due=400, since=1),
        _lot('q1', step_name='q', batch=2, due=100, since=2)]
    _, lots = get_lots_to_dispatch_by_machine(_instance(machine), dispatcher_map['edd'], machine)
    assert [lot.name for lot in lots] == ['p1', 'p2']


def test_every_processing_time_distribution_has_an_average():
    from ufast.production.tools import get_distribution
    assert get_distribution('constant', 'min', 2).avg() == 120
    assert get_distribution('uniform', 'min', 2, 1).avg() == 120
    assert get_distribution('exponential', 'min', 2).avg() == 120


# ── rule files ───────────────────────────────────────────────────────────────────────

def _file(tmp_path, text, name='rule.py'):
    path = tmp_path / name
    path.write_text(text, encoding='utf-8')
    return str(path)


LATEST_DUE_FIRST = (0, 1, 0, -10, -300)        # sort key of a lot due at 300 under such a rule


def test_a_rule_file_with_a_priority_key_goes_behind_the_standard_prefix(tmp_path):
    rule = load_custom_dispatcher(_file(tmp_path, "def priority_key(lot, time):\n"
                                                  "    return -lot.deadline_at\n"))
    lots = [_lot('a', due=300), _lot('b', due=100), _lot('c', due=200, priority=20)]
    assert _order(rule, lots) == ['c', 'a', 'b']            # latest due date, priority class first
    assert rule(lots[0], 50.0, _machine(), {}) == LATEST_DUE_FIRST


@pytest.mark.parametrize('text', [
    # the rule is found by the name it has in the file, whatever kind of callable it is
    "priority_key = lambda lot, time: -lot.deadline_at\n",
    "def latest(lot, time):\n    return -lot.deadline_at\npriority_key = latest\n",
    "import functools\ndef scaled(lot, time, scale):\n    return scale * lot.deadline_at\n"
    "priority_key = functools.partial(scaled, scale=-1)\n",
    # another variable or class of the file does not hide it
    "def priority_key(lot, time):\n    return -lot.deadline_at\nstrategy = 'latest due date'\n",
    "def priority_key(lot, time):\n    return -lot.deadline_at\nclass Strategy:\n    pass\n",
    # a factory, a variable (object or class) and a class give an object with the method
    "class Latest:\n    def priority_key(self, lot, time):\n        return -lot.deadline_at\n"
    "def create_dispatching_strategy():\n    return Latest()\n",
    "class Latest:\n    def priority_key(self, lot, time):\n        return -lot.deadline_at\n"
    "DISPATCHING_STRATEGY = Latest()\n",
    "class Latest:\n    def priority_key(self, lot, time):\n        return -lot.deadline_at\n"
    "strategy = Latest\n",
    "class DispatchingStrategy:\n    def priority_key(self, lot, time):\n"
    "        return -lot.deadline_at\n",
    "class Strategy:\n    def priority_key(self, lot, time):\n        return -lot.deadline_at\n",
])
def test_the_ways_a_rule_file_may_define_its_rule(tmp_path, text):
    rule = load_custom_dispatcher(_file(tmp_path, text))
    assert rule(_lot('a', due=300), 50.0, _machine(), {}) == LATEST_DUE_FIRST
    # and the rule works at a batching tool
    machine = _machine()
    machine.waiting_lots = [_lot('p1', step_name='p', batch=2, due=100),
                            _lot('p2', step_name='p', batch=2, due=100),
                            _lot('q1', step_name='q', batch=2, due=400),
                            _lot('q2', step_name='q', batch=2, due=400)]
    _, lots = get_lots_to_dispatch_by_machine(_instance(machine), rule, machine)
    assert [lot.name for lot in lots] == ['q1', 'q2']


def test_a_pickled_rule_object_is_accepted(tmp_path):
    import pickle
    path = tmp_path / 'rule.pkl'
    path.write_bytes(pickle.dumps(_PickledRule()))
    rule = load_custom_dispatcher(str(path))
    assert rule(_lot('a', due=300), 50.0, _machine(), {}) == (0, 1, 0, -10, 300)


class _PickledRule:
    def priority_key(self, lot, time):
        return lot.deadline_at


@pytest.mark.parametrize('text,message', [
    ("def something_else(lot, time):\n    return 0\n", 'must define priority_key'),
    ("strategy = 3\n", 'int object has no priority_key method'),
    # a bare function under another name is not taken for a rule
    ("def latest(lot, time):\n    return 0\nstrategy = latest\n", 'has no priority_key method'),
    ("def priority_key(lot, time)\n    return 0\n", 'SyntaxError'),
    ("import no_such_module_of_ufast\ndef priority_key(lot, time):\n    return 0\n",
     'ModuleNotFoundError'),
    ("class DispatchingStrategy:\n    def __init__(self, weight):\n        pass\n"
     "    def priority_key(self, lot, time):\n        return 0\n", 'TypeError'),
])
def test_a_rule_file_without_a_usable_rule_is_rejected(tmp_path, text, message):
    with pytest.raises(StrategyLoadError, match=message):
        load_custom_dispatcher(_file(tmp_path, text))


def test_a_file_that_cannot_be_read_as_a_rule_file_is_rejected(tmp_path):
    with pytest.raises(StrategyLoadError, match='has no priority_key method'):
        as_dispatching_rule(object())
    with pytest.raises(StrategyLoadError, match='not found'):
        load_custom_dispatcher(str(tmp_path / 'no_such_rule.py'))
    with pytest.raises(StrategyLoadError, match='Only .py, .pkl'):
        load_custom_dispatcher(_file(tmp_path, "priority_key = 1\n", 'rule.txt'))
    broken = tmp_path / 'broken.pkl'
    broken.write_bytes(b'not a pickle')
    with pytest.raises(StrategyLoadError, match='UnpicklingError'):
        load_custom_dispatcher(str(broken))


def test_a_rule_that_returns_nothing_stops_the_run(tmp_path):
    forgot_return = load_custom_dispatcher(_file(tmp_path, "def priority_key(lot, time):\n"
                                                           "    lot.deadline_at\n"))
    with pytest.raises(TypeError, match='gave no key'):
        forgot_return(_lot('a'), 50.0, _machine(), {})


def test_the_example_rule_is_minimum_slack():
    rule = load_custom_dispatcher(str(EXAMPLE))
    lots = [_lot('a', due=500, remaining=100), _lot('b', due=400, remaining=300),
            _lot('c', due=300, remaining=50)]                # slack at t=50: 350, 50, 200
    assert _order(rule, lots) == ['b', 'c', 'a']
    assert rule(lots[0], 50.0, _machine(), {}) == (0, 1, 0, -10, 350.0, 0.0)
    # lots with the same slack go in the order they started to wait
    assert _order(rule, [_lot('late', since=9), _lot('early', since=3)]) == ['early', 'late']


def test_a_bare_file_name_is_looked_up_in_the_strategies_folder(tmp_path, monkeypatch):
    import ufast.paths
    (tmp_path / 'strategies').mkdir()
    _file(tmp_path / 'strategies', "def priority_key(lot, time):\n    return 7\n", 'my_rule.py')
    monkeypatch.setattr(ufast.paths, 'REPO_ROOT', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert load_custom_dispatcher('my_rule.py')(_lot('a'), 0.0) == (-10, 7)


# ── the co-simulation runner ─────────────────────────────────────────────────────────

def _run(tmp_path, monkeypatch, **kw):
    """A short co-simulation; returns (result JSON without the run-specific fields, name, output)."""
    import ufast.cosim.results as results
    from ufast.cosim.run import run_ufast
    monkeypatch.setattr(results, 'DEFAULT_RESULTS_DIR', str(tmp_path / 'results'))
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        run_ufast(str(DATASET / 'HVLM'), str(DATASET / 'SMAT2022.rail'),
                  **dict(dict(days=RUN_DAYS, num_oht=100), **kw))
    paths = sorted((tmp_path / 'results').rglob('*.json'), key=os.path.getmtime)
    res = json.loads(paths[-1].read_text(encoding='utf-8'))
    for key in ('run_id', 'wall_time_s'):
        res['meta'].pop(key, None)
    return res, paths[-1].name, out.getvalue()


RUN_DAYS = 0.02


def _without_rule_names(res):
    meta = {k: v for k, v in res['meta'].items() if k not in ('dispatcher', 'custom_strategies')}
    return dict(res, meta=meta)


def test_run_ufast_dispatches_by_the_chosen_rule(tmp_path, monkeypatch):
    fifo, name, _ = _run(tmp_path, monkeypatch)
    assert fifo['meta']['dispatcher'] == 'fifo' and '_fifo_fifo_' in name
    results = {'fifo': _without_rule_names(fifo)}
    for rule in NEW_RULES:
        res, name, _ = _run(tmp_path, monkeypatch, dispatcher=rule)
        assert res['meta']['dispatcher'] == rule and f'_{rule}_fifo_' in name
        assert res['meta']['custom_strategies'] == {}
        results[rule] = _without_rule_names(res)
    # each rule leads to a different run
    as_text = {rule: json.dumps(res, sort_keys=True) for rule, res in results.items()}
    assert len(set(as_text.values())) == len(as_text)


def test_run_ufast_with_a_rule_file_runs_that_rule(tmp_path, monkeypatch):
    built_in, _, _ = _run(tmp_path, monkeypatch, dispatcher='edd')
    same_rule = _file(tmp_path, "def priority_key(lot, time):\n"
                                "    return lot.deadline_at, lot.free_since\n", 'my_edd.py')
    # the file is used instead of --dispatcher
    res, name, out = _run(tmp_path, monkeypatch, dispatcher='lpt', custom_dispatcher_path=same_rule)
    assert res['meta']['dispatcher'] == 'custom-my_edd' and '_custom-my_edd_fifo_' in name
    assert res['meta']['custom_strategies'] == {'dispatching': 'my_edd.py'}
    assert 'custom dispatching: my_edd.py' in out
    assert _without_rule_names(res) == _without_rule_names(built_in)


def test_a_rule_file_name_is_made_safe_for_the_result_name(tmp_path):
    from ufast.cosim.run import _production_rule
    path = _file(tmp_path, "priority_key = lambda lot, time: 0\n", 'min slack: v2 (납기).py')
    name, _rule, file_name = _production_rule('fifo', path)
    assert name == 'custom-min-slack-v2-납기-' and file_name == 'min slack: v2 (납기).py'


def test_run_ufast_stops_on_a_rule_it_cannot_use(tmp_path):
    from ufast.cosim.run import run_ufast
    with pytest.raises(ValueError, match="unknown dispatcher 'odd'.*fifo, cr, random, edd, spt, lpt"):
        run_ufast('no such dataset', 'no such rail', dispatcher='odd')
    with pytest.raises(StrategyLoadError, match='not found'):
        run_ufast('no such dataset', 'no such rail',
                  custom_dispatcher_path=str(tmp_path / 'no_such_rule.py'))
    # nor does a file with an error in it fall back to a built-in rule
    with pytest.raises(StrategyLoadError, match='SyntaxError'):
        run_ufast('no such dataset', 'no such rail',
                  custom_dispatcher_path=_file(tmp_path, "def priority_key(lot, time)\n"))


def test_the_command_line_offers_the_rules_and_the_rule_file(tmp_path, monkeypatch, capsys):
    from ufast.cosim import run
    parser = run._build_arg_parser()
    for rule in dispatcher_map:
        assert parser.parse_args(['--dispatcher', rule]).dispatcher == rule
    assert parser.parse_args([]).custom_dispatcher == ''
    assert parser.parse_args([]).dispatcher == 'fifo'
    with pytest.raises(SystemExit):
        parser.parse_args(['--dispatcher', 'odd'])
    capsys.readouterr()
    # a rule file that cannot be loaded ends the run with a message, not with another rule
    called = []
    monkeypatch.setattr(run, 'UFastInstance', lambda *a, **k: called.append('started'))
    monkeypatch.setattr(sys, 'argv', ['ufast-run', '--custom-dispatcher',
                                      str(tmp_path / 'no_such_rule.py')])
    with pytest.raises(SystemExit) as stop:
        run.main()
    assert '--custom-dispatcher' in str(stop.value) and 'not found' in str(stop.value)
    assert called == []
