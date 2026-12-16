"""production.window: the production KPIs of the lots completed in the measurement window."""
import contextlib
import csv
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from ufast.cosim import aggregate  # noqa: E402
from ufast.cosim import run as run_module  # noqa: E402
from ufast.cosim.analyze import _production_window, analyze_one  # noqa: E402
from ufast.cosim.results import _aggregate, _window_production, categorize  # noqa: E402

DAY = 86400.0


def _lot(name, done_day, cycle_days=10.0, late=False):
    done = done_day * DAY
    return SimpleNamespace(name=name, release_at=done - cycle_days * DAY, done_at=done,
                           deadline_at=done - 1.0 if late else done + 1.0,
                           waiting_time=100.0, processing_time=200.0, transport_time=30.0)


def _instance(start_day, now_day, run_to_day=None):
    return SimpleNamespace(measurement_start_time=start_day * DAY, current_time=now_day * DAY,
                           run_to=(now_day if run_to_day is None else run_to_day) * DAY)


LOTS = [_lot("Lot_3", 2.0), _lot("Lot_3", 5.0, cycle_days=20.0), _lot("Lot_4", 9.0, late=True),
        _lot("HotLot_3", 4.999), _lot("HotLot_3", 7.0, cycle_days=4.0),
        _lot("SuperHotLot_3", 1.0), _lot("Engineering", 6.0)]


def test_a_lot_counts_when_it_is_completed_in_the_window():
    window = _window_production(_instance(5.0, 10.0), LOTS)
    assert (window["start_days"], window["end_days"], window["length_days"]) == (5.0, 10.0, 5.0)
    # the lot completed at the very start of the window counts, the one just before does not;
    # when a lot was released does not matter (both regular lots were released before day 5)
    assert window["completed"] == 4
    by = window["by_category"]
    assert sorted(by) == ["Hot", "Other", "Regular"]           # no super-hot lot in the window
    assert by["Regular"] == _aggregate([LOTS[1], LOTS[2]])
    assert (by["Regular"]["throughput"], by["Regular"]["avg_cycle_days"]) == (2, 15.0)
    assert (by["Regular"]["on_time_count"], by["Regular"]["on_time_pct"]) == (1, 50.0)
    assert (by["Hot"]["throughput"], by["Hot"]["avg_cycle_days"]) == (1, 4.0)
    assert sum(v["throughput"] for v in by.values()) == window["completed"]


def test_without_a_warm_up_the_window_is_the_whole_run():
    window = _window_production(_instance(0.0, 10.0), LOTS)
    assert (window["start_days"], window["length_days"], window["completed"]) == (0.0, 10.0, 7)
    whole = {}
    for lot in LOTS:
        whole.setdefault(categorize(lot.name), []).append(lot)
    assert window["by_category"] == {k: _aggregate(v) for k, v in whole.items()}


def test_a_window_without_lots_and_a_run_that_stops_early():
    empty = _window_production(_instance(9.5, 10.0), LOTS)
    assert (empty["completed"], empty["by_category"]) == (0, {})
    # a run that ends before the time asked for: the window ends where the run ended
    so_far = [lot for lot in LOTS if lot.done_at <= 8.0 * DAY]
    early = _window_production(_instance(5.0, 8.0, run_to_day=10.0), so_far)
    assert (early["end_days"], early["length_days"], early["completed"]) == (8.0, 3.0, 3)
    # the last step of a run can complete a lot after the end time: it is past the window
    late = so_far + [_lot("Lot_3", 8.0), _lot("HotLot_3", 8.00001)]
    over = _window_production(_instance(5.0, 8.0001, run_to_day=8.0), late)
    assert (over["end_days"], over["completed"]) == (8.0, 4)      # the lot at the end counts
    assert over["by_category"]["Hot"]["throughput"] == 1
    # a run that ends before the warm-up is over has a window of no length
    short = _window_production(_instance(5.0, 3.0, run_to_day=3.0), LOTS[:1] + LOTS[5:6])
    assert (short["start_days"], short["end_days"], short["length_days"]) == (5.0, 5.0, 0.0)
    assert short["completed"] == 0


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """Half a day of co-simulation whose measurement starts after a quarter of a day."""
    folder = tmp_path_factory.mktemp("window")
    text = io.StringIO()
    with contextlib.redirect_stdout(text):
        run_module.run_ufast(str(REPO / "dataset" / "HVLM"),
                             str(REPO / "dataset" / "SMAT2022.rail"), days=0.5, num_oht=100,
                             static_warmup_days=0.1, amhs_settling_days=0.15,
                             results_dir=str(folder))
    (path,) = folder.glob("*/*.json")
    return SimpleNamespace(path=path, text=text.getvalue(),
                           result=json.loads(path.read_text(encoding="utf-8")))


def test_the_window_of_a_run_is_that_of_its_lot_file(run):
    production, meta = run.result["production"], run.result["meta"]
    window = production["window"]
    assert window["start_days"] == meta["measurement_start_days"] == 0.25
    assert (window["end_days"], window["length_days"]) == (0.5, 0.25)
    # the same window as the equipment KPIs
    equipment = run.result["equipment"]
    assert equipment["measurement_start_s"] == window["start_days"] * DAY
    assert equipment["measurement_end_s"] == window["end_days"] * DAY
    with open(str(run.path)[:-len(".json")] + "_lots.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    inside = [r for r in rows if float(r["done_at"]) >= 0.25 * DAY]
    assert len(rows) == production["completed"]
    assert 0 < len(inside) == window["completed"] < production["completed"]
    regular = [r for r in inside if r["lot_name"].startswith("Lot")]
    got = window["by_category"]["Regular"]
    assert got["throughput"] == len(regular)
    assert got["on_time_count"] == sum(int(r["on_time"]) for r in regular)
    mean = sum(float(r["cycle_time_days"]) for r in regular) / len(regular)
    assert got["avg_cycle_days"] == pytest.approx(mean, abs=0.006)
    # the whole-run numbers are still there, and count more lots
    assert production["by_category"]["Regular"]["throughput"] > got["throughput"]


def test_the_report_and_the_aggregate_show_the_window(run, capsys):
    window = run.result["production"]["window"]
    line = (f"measurement window (lots completed from day 0.25 to day 0.5): "
            f"{window['completed']:,} lots")
    assert line in run.text
    analyze_one(str(run.path))
    assert line in capsys.readouterr().out
    groups = aggregate.aggregate_runs(aggregate.load_runs([str(run.path)]))
    metrics = groups[0]["metrics"]
    assert metrics["production.window.completed"]["mean"] == window["completed"]
    assert "production.window.by_category.Regular.avg_cycle_days" in metrics
    capsys.readouterr()
    aggregate.print_summary(groups, None)
    shown = capsys.readouterr().out
    assert "production.window.completed" in shown and "production.completed" not in shown
    # a result of version 1.0.0 has no window: its whole-run rows are shown instead
    old = json.loads(run.path.read_text(encoding="utf-8"))
    del old["production"]["window"]
    old["_path"] = "old.json"
    aggregate.print_summary(aggregate.aggregate_runs([old]), None)
    shown = capsys.readouterr().out
    assert "production.completed" in shown and "production.window" not in shown
    assert "production.by_category.Regular.avg_cycle_days" in shown


def test_a_run_without_a_warm_up_reports_no_separate_window(capsys):
    window = {"start_days": 0.0, "end_days": 1.0, "length_days": 1.0, "completed": 3,
              "by_category": {"Regular": _aggregate(LOTS[:3])}}
    _production_window({"production": {"completed": 3, "window": window}})
    _production_window({"production": {"completed": 3}})          # a result of version 1.0.0
    assert capsys.readouterr().out == ""
    warmed = dict(window, start_days=0.5)
    _production_window({"production": {"completed": 3, "window": warmed}})
    out = capsys.readouterr().out
    assert "from day 0.5 to day 1): 3 lots" in out and "Regular" in out


def test_the_report_without_a_file_name_takes_the_newest_result_of_a_run(run, tmp_path,
                                                                         monkeypatch, capsys):
    """Tables and summaries that scripts write under results/ are passed over."""
    import os
    import shutil

    import ufast.cosim.analyze as analyze_module
    import ufast.cosim.results as results_module
    results = tmp_path / "results"
    (results / "a_run").mkdir(parents=True)
    shutil.copy(run.path, results / "a_run" / run.path.name)
    newer = {"aggregate/aggregate.json": [{"config": {}}],
             "figs/figures_summary.json": {"fleet_sweep": {}},
             "ref/pyscfabsim_s0.json": {"meta": {"mode": "baseline"}, "production": {}},
             # what scripts/compare_baselines.py writes: its copy of a run and a baseline
             "baseline_compare/u-fast_HVLM_1d_s0_5oht.json": {
                 "meta": {"mode": "production", "simulator": "U-FAST"},
                 "production": {"completed": 3}, "amhs": {}},
             "baseline/pyscfabsim_HVLM_1d_s0.json": {
                 "meta": {"simulator": "PySCFabSim"}, "production": {"completed": 3}},
             "notes/settings.json": {"meta": {"mode": "production"}},   # no result in it
             "ref/broken.json": None}
    for i, (name, content) in enumerate(newer.items(), 1):
        path = results / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("{" if content is None else json.dumps(content), encoding="utf-8")
        os.utime(path, (2_000_000_000 + i, 2_000_000_000 + i))
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(results))
    monkeypatch.setattr(sys, "argv", ["ufast-analyze"])
    analyze_module.main()
    out = capsys.readouterr().out
    assert f"auto-loading the newest result: {results / 'a_run' / run.path.name}" in out
    assert "measurement window" in out
    shutil.rmtree(results / "a_run")
    with pytest.raises(SystemExit) as stop:
        analyze_module.main()
    assert stop.value.code == 1 and "no result files found" in capsys.readouterr().out
