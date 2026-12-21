"""Destination machine of a lot: the built-in modes and rule files (--custom-machine-selection)."""
import contextlib
import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ufast.common.strategy_loader import (
    StrategyLoadError, invoke_machine_selection_strategy, load_strategy,
    normalize_machine_selection)

REPO = Path(__file__).resolve().parents[1]
DATASET = REPO / "dataset"
EXAMPLE = REPO / "examples" / "custom_machine_selection_example.py"
RUN_DAYS = 0.02

LAST = "def select_machine(lot, candidates, current_node, instance):\n    return candidates[-1]\n"
NONE = "def select_machine(lot, candidates, current_node, instance):\n    return None\n"


def _file(tmp_path, text, name="rule.py"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _machines(*idx):
    return [SimpleNamespace(idx=i) for i in idx]


# ── the rule file ────────────────────────────────────────────────────────────────────

def test_a_rule_file_is_a_function_a_class_or_a_factory(tmp_path):
    machines = _machines(3, 5)
    as_function = load_strategy(_file(tmp_path, LAST), "machine_selection")
    as_class = load_strategy(_file(tmp_path, (
        "class MachineSelectionStrategy:\n"
        "    def select_machine(self, lot, candidates, current_node, instance):\n"
        "        return candidates[0]\n"), "cls.py"), "machine_selection")
    as_factory = load_strategy(_file(tmp_path, (
        "class Mine:\n"
        "    def select_machine(self, lot, candidates):\n"
        "        return candidates[-1].idx\n"
        "def create_machine_selection_strategy():\n"
        "    return Mine()\n"), "factory.py"), "machine_selection")
    assert invoke_machine_selection_strategy(as_function, "lot", machines, "n1", None) is machines[1]
    assert invoke_machine_selection_strategy(as_class, "lot", machines, "n1", None) is machines[0]
    # a rule may take fewer arguments, and may name the machine by its idx
    assert invoke_machine_selection_strategy(as_factory, "lot", machines, "n1", None) == 5


def test_a_file_without_a_rule_is_refused(tmp_path):
    with pytest.raises(StrategyLoadError, match="entry point"):
        load_strategy(_file(tmp_path, "x = 1\n"), "machine_selection")
    with pytest.raises(StrategyLoadError, match="select_machine"):
        invoke_machine_selection_strategy(object(), "lot", _machines(1), None, None)


def test_the_answer_of_a_rule_is_a_candidate_its_idx_or_none():
    machines = _machines(3, 5, 8)
    assert normalize_machine_selection(machines[2], machines) is machines[2]
    assert normalize_machine_selection(5, machines) is machines[1]
    assert normalize_machine_selection(None, machines) is None
    class NumpyLike:                 # an integer that is not an int, as numpy has them
        def __index__(self):
            return 8
    assert normalize_machine_selection(NumpyLike(), machines) is machines[2]
    for wrong in (SimpleNamespace(idx=3), 4, "5", 5.0, True, [machines[0]]):
        with pytest.raises(StrategyLoadError, match="one of the candidate machines"):
            normalize_machine_selection(wrong, machines)


# ── the co-simulation runner ─────────────────────────────────────────────────────────

def _run(tmp_path, monkeypatch, **kw):
    """A short co-simulation; returns (result JSON without the run-specific fields, name, output)."""
    import ufast.cosim.results as results
    from ufast.cosim.run import run_ufast
    monkeypatch.setattr(results, "DEFAULT_RESULTS_DIR", str(tmp_path / "results"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        run_ufast(str(DATASET / "HVLM"), str(DATASET / "SMAT2022.rail"),
                  **dict(dict(days=RUN_DAYS, num_oht=100), **kw))
    paths = sorted((tmp_path / "results").rglob("*.json"), key=os.path.getmtime)
    res = json.loads(paths[-1].read_text(encoding="utf-8"))
    for key in ("run_id", "wall_time_s"):
        res["meta"].pop(key, None)
    return res, paths[-1].name, out.getvalue()


def _without_file_names(res):
    return dict(res, meta={k: v for k, v in res["meta"].items() if k != "custom_strategies"})


def _chosen(out, name):
    line = next(l for l in out.splitlines() if f"destinations chosen by {name}" in l)
    words = line.split()
    return int(words[words.index("destinations") - 1]), int(words[words.index("by", words.index("chosen") + 2) - 1])


def test_a_rule_that_always_returns_none_leaves_the_run_as_it_is(tmp_path, monkeypatch):
    for mode in ("exact", "nearest"):
        built_in, name, _ = _run(tmp_path, monkeypatch, machine_selection=mode)
        assert built_in["meta"]["custom_strategies"] == {}
        res, name_with_file, out = _run(tmp_path, monkeypatch, machine_selection=mode,
                                        custom_machine_selection_path=_file(tmp_path, NONE, "none.py"))
        assert res["meta"]["custom_strategies"] == {"machine_selection": "none.py"}
        assert res["meta"]["machine_selection"] == mode and name_with_file == name
        assert _without_file_names(res) == _without_file_names(built_in)
        by_file, by_mode = _chosen(out, "none.py")
        assert by_file == 0 and by_mode > 0
        assert f"--machine-selection {mode} chooses when it returns None" in out


def test_run_ufast_sends_the_lots_where_the_rule_says(tmp_path, monkeypatch):
    from ufast.cosim.instance import UFastInstance
    seen = tmp_path / "seen.txt"
    text = ("def select_machine(lot, candidates, current_node, instance):\n"
            "    assert candidates and all(m.family == lot.actual_step.family for m in candidates)\n"
            "    assert instance.transport_time(current_node, current_node) == 0.0\n"
            "    chosen = max(candidates, key=lambda m: m.idx)\n"
            f"    open({str(seen)!r}, 'a').write(f'{{lot.idx}} {{chosen.idx}}\\n')\n"
            "    return chosen\n")
    built_in, _, _ = _run(tmp_path, monkeypatch)
    # what the instance takes as the destination machine of each lot
    taken = []
    select = UFastInstance._select_machine_for_lot

    def recorded(self, lot, current_node):
        machine = select(self, lot, current_node)
        taken.append(f"{lot.idx} {machine.idx}")
        return machine

    monkeypatch.setattr(UFastInstance, "_select_machine_for_lot", recorded)
    res, _, out = _run(tmp_path, monkeypatch, custom_machine_selection_path=_file(tmp_path, text, "last.py"))
    by_file, by_mode = _chosen(out, "last.py")
    assert by_file > 0 and by_mode == 0
    # every lot is given the machine the rule answered with
    assert taken == seen.read_text().splitlines() and len(taken) == by_file
    assert res["meta"]["custom_strategies"] == {"machine_selection": "last.py"}
    # the lots go to other machines than with the built-in mode
    assert _without_file_names(res) != _without_file_names(built_in)


def test_the_example_file_runs(tmp_path, monkeypatch):
    res, _, out = _run(tmp_path, monkeypatch, custom_machine_selection_path=str(EXAMPLE))
    assert res["meta"]["custom_strategies"] == {"machine_selection": EXAMPLE.name}
    by_file, by_mode = _chosen(out, EXAMPLE.name)
    assert by_file > 0 and by_file + by_mode > 0


def test_run_ufast_stops_on_a_rule_file_it_cannot_use(tmp_path, monkeypatch):
    from ufast.cosim.run import run_ufast
    with pytest.raises(StrategyLoadError, match="not found") as stop:
        run_ufast("no such dataset", "no such rail",
                  custom_machine_selection_path=str(tmp_path / "no_such_rule.py"))
    assert stop.value.option == "--custom-machine-selection"
    with pytest.raises(StrategyLoadError, match="SyntaxError"):
        run_ufast("no such dataset", "no such rail", custom_machine_selection_path=_file(
            tmp_path, "def select_machine(lot, candidates)\n", "broken.py"))
    # nor does a file whose strategy is not a rule get as far as reading the dataset
    with pytest.raises(StrategyLoadError, match="defines select_machine") as stop:
        run_ufast("no such dataset", "no such rail", custom_machine_selection_path=_file(
            tmp_path, "strategy = 42\n", "no_rule.py"))
    assert stop.value.option == "--custom-machine-selection"
    # a rule that answers with something that is not a candidate ends the run
    wrong = _file(tmp_path, "def select_machine(lot, candidates, current_node, instance):\n"
                            "    return 'the first one'\n", "wrong.py")
    with pytest.raises(StrategyLoadError, match="one of the candidate machines") as stop:
        _run(tmp_path, monkeypatch, custom_machine_selection_path=wrong)
    assert stop.value.option == "--custom-machine-selection"


def test_the_command_line_offers_the_rule_file(tmp_path, monkeypatch, capsys):
    from ufast.cosim import run
    parser = run._build_arg_parser()
    assert parser.parse_args([]).custom_machine_selection == ""
    assert parser.parse_args(["--custom-machine-selection", "rule.py"]).custom_machine_selection == "rule.py"
    capsys.readouterr()
    called = []
    monkeypatch.setattr(run, "UFastInstance", lambda *a, **k: called.append("started"))
    monkeypatch.setattr(sys, "argv", ["ufast-run", "--custom-machine-selection",
                                      str(tmp_path / "no_such_rule.py")])
    with pytest.raises(SystemExit) as stop:
        run.main()
    assert "--custom-machine-selection" in str(stop.value) and "not found" in str(stop.value)
    assert "--custom-dispatcher" not in str(stop.value)
    assert called == []
