"""scripts/run_sweep.py: a grid of co-simulations with seeds, in one results folder."""
import csv
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import run_sweep  # noqa: E402
from run_sweep import SweepError, parse_assignments, plan  # noqa: E402

HVLM = str(REPO / "dataset" / "HVLM")
SMAT = str(REPO / "dataset" / "SMAT2022.rail")


def _options(args):
    """{option: value} of an argument list (the two inputs under 'dataset' and 'rail')."""
    out, key = {"dataset": args[0], "rail": args[1]}, None
    for item in args[2:]:
        if item.startswith("--"):
            key = item[2:]
            out[key] = True
        else:
            out[key] = item if out[key] is True else f"{out[key]} {item}"
    return out


def test_keys_and_values_are_read_in_the_order_given():
    assert parse_assignments(["oht=5,10", "--dispatcher=fifo, cr"], many=True) == {
        "oht": ["5", "10"], "dispatcher": ["fifo", "cr"]}
    assert list(parse_assignments(["oht=5,10", "dispatcher=fifo"], many=True)) == [
        "oht", "dispatcher"]
    assert parse_assignments(["days=180", "load-time=10 25"], many=False) == {
        "days": "180", "load-time": "10 25"}
    for bad in (["oht"], ["=5"], ["oht="], ["oht=5", "oht=6"], ["oht=5,5"], ["oht=5,,6"]):
        with pytest.raises(SweepError):
            parse_assignments(bad, many=True)


def test_every_combination_is_run_with_every_seed(tmp_path):
    runs = plan({"oht": ["5", "10"], "dispatcher": ["fifo", "cr"]}, {"days": "180"}, 3,
                str(tmp_path))
    assert [r["name"] for r in runs][:4] == ["oht5_dispatcherfifo_s0", "oht5_dispatcherfifo_s1",
                                             "oht5_dispatcherfifo_s2", "oht5_dispatchercr_s0"]
    assert len(runs) == 12 and len({r["name"] for r in runs}) == 12
    assert sorted({r["seed"] for r in runs}) == [0, 1, 2]
    last = _options(runs[-1]["args"])
    assert last == {"dataset": HVLM, "rail": SMAT, "idle": "circulate", "days": "180",
                    "oht": "10", "dispatcher": "cr", "seed": "2", "results-dir": str(tmp_path)}
    assert runs[-1]["settings"] == {"dataset": "HVLM", "rail": "SMAT2022.rail",
                                    "idle": "circulate", "days": "180", "oht": "10",
                                    "dispatcher": "cr"}
    # without a grid and without --seeds: one run
    (one,) = plan({}, {}, 1, str(tmp_path))
    assert one["name"] == "run_s0" and _options(one["args"])["seed"] == "0"


def test_the_idle_mode_is_always_in_the_command(tmp_path):
    def modes(grid, fixed):
        return [_options(r["args"])["idle"] for r in plan(grid, fixed, 1, str(tmp_path))]

    assert modes({"oht": ["5", "10"]}, {}) == ["circulate", "circulate"]
    assert modes({"oht": ["5"]}, {"idle": "off"}) == ["off"]
    assert modes({"idle": ["off", "circulate", "on"]}, {}) == ["off", "circulate", "on"]
    assert [r["name"] for r in plan({"idle": ["off", "circulate"]}, {}, 1, str(tmp_path))] == [
        "idleoff_s0", "idlecirculate_s0"]


def test_inputs_flags_and_options_of_two_values(tmp_path):
    runs = plan({"dataset": ["HVLM", str(REPO / "dataset" / "LVHM")]},
                {"strict": "true", "event-log": "false", "load-time": "10 25"}, 1, str(tmp_path))
    assert [r["name"] for r in runs] == ["datasetHVLM_s0", "datasetLVHM_s0"]
    first = _options(runs[0]["args"])
    assert first["dataset"] == HVLM and first["strict"] is True and "event-log" not in first
    assert first["load-time"] == "10 25"
    assert _options(runs[1]["args"])["dataset"] == str(REPO / "dataset" / "LVHM")


@pytest.mark.parametrize("grid, fixed, seeds, word", [
    ({"seed": ["0", "1"]}, {}, 1, "--seeds"),
    ({}, {"results-dir": "x"}, 1, "--out"),
    ({}, {"viz": "true"}, 1, "viewer"),
    ({"ohts": ["5"]}, {}, 1, "no option --ohts"),
    ({"oht": ["5"]}, {"oht": "10"}, 1, "--grid and in --fixed"),
    ({}, {"strict": "yes"}, 1, "takes no value"),
    ({"oht": ["5", "many"]}, {}, 1, "does not take the arguments of ohtmany_s0"),
    ({"dispatcher": ["fifo", "odd"]}, {}, 1, "does not take the arguments"),
    ({}, {"idle": "sometimes"}, 1, "does not take the arguments"),
    ({}, {"dataset": "NOSUCH"}, 1, "no such path"),
    ({"oht": ["5"]}, {}, 0, "--seeds must be 1 or more"),
])
def test_a_sweep_that_cannot_run_is_refused_before_the_first_run(tmp_path, grid, fixed, seeds,
                                                                 word, capsys):
    with pytest.raises(SweepError, match=word):
        plan(grid, fixed, seeds, str(tmp_path))
    assert capsys.readouterr().err == ""        # the parser of ufast-run does not write here


def _fake_runner(calls, fail=()):
    """A runner that writes a result of two KPIs instead of simulating."""
    def runner(run, out_dir, python):
        calls.append(run["name"])
        if run["name"] in fail:
            return {"name": run["name"], "seed": run["seed"], "status": "failed",
                    "returncode": 1, "wall_s": 0.1, "result": "", "settings": run["settings"]}
        given = run["settings"]
        oht, seed = int(given.get("oht", 5)), run["seed"]
        folder = out_dir / f"run_{run['name']}"
        folder.mkdir(exist_ok=True)
        warmup = float(given.get("static-warmup-days", 0))
        speed = float(given.get("oht-speed", 5))
        load = [float(x) for x in given.get("load-time", "10 25").split()]
        vehicle = {"source": os.path.basename(given.get("vehicle-spec", "vehicle_spec.json"))
                   + (" + flags" if {"oht-speed", "load-time"} & set(given) else ""),
                   "max_speed_mm_s": speed * 1000.0, "accel_mm_s2": 3000.0,
                   "load_time_min_s": load[0], "load_time_max_s": load[1]}
        result = {"meta": {"mode": "production", "run_id": folder.name,
                           "dataset_short": os.path.basename(given["dataset"]),
                           "days": 1, "num_oht": oht, "seed": seed,
                           "dispatcher": given.get("dispatcher", "fifo"),
                           "static_warmup_days": warmup, "measurement_start_days": warmup,
                           "vehicle": vehicle,
                           "idle_positioning": given["idle"], "wall_time_s": 1.0},
                  "production": {"window": {"completed": 100 * oht + 7 * seed + seed * oht
                                            + int(100 * (speed - 5)) + int(10 * warmup)}},
                  "amhs": {"avg_delivery_s": 500.0 / oht + seed + load[0]}}
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return {"name": run["name"], "seed": seed, "status": "done", "returncode": 0,
                "wall_s": 0.1, "result": f"{folder.name}/result.json",
                "settings": run["settings"]}
    return runner


def _manifest(out):
    with open(out / "sweep_runs.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _sweep(monkeypatch, out, *argv, fail=()):
    calls = []
    monkeypatch.setattr(run_sweep, "run_one", _fake_runner(calls, fail))
    code = run_sweep.main(["--out", str(out), *argv])
    return code, calls


def test_runs_that_are_done_are_not_run_again(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    grid = ("--grid", "oht=5,10", "--fixed", "days=1")
    code, calls = _sweep(monkeypatch, out, *grid, "--seeds", "2")
    assert code == 0 and sorted(calls) == ["oht10_s0", "oht10_s1", "oht5_s0", "oht5_s1"]
    assert [r["name"] for r in _manifest(out)] == ["oht5_s0", "oht5_s1", "oht10_s0", "oht10_s1"]
    assert {r["status"] for r in _manifest(out)} == {"done"}
    assert json.loads(_manifest(out)[0]["settings"]) == {
        "dataset": "HVLM", "rail": "SMAT2022.rail", "idle": "circulate", "days": "1", "oht": "5"}
    text = capsys.readouterr().out
    assert "4 runs in" in text and "0 done before, 4 to do" in text
    # the same command again runs nothing; more seeds and more grid values run only the new
    code, calls = _sweep(monkeypatch, out, *grid, "--seeds", "2")
    assert (code, calls) == (0, []) and "4 done before, 0 to do" in capsys.readouterr().out
    code, calls = _sweep(monkeypatch, out, *grid, "--seeds", "3")
    assert sorted(calls) == ["oht10_s2", "oht5_s2"]
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10,15", "--fixed", "days=1")
    assert calls == ["oht15_s0"] and len(_manifest(out)) == 7
    # a result file that is gone or cannot be read is made again
    gone = out / _manifest(out)[0]["result"]
    gone.unlink()
    code, calls = _sweep(monkeypatch, out, *grid)
    assert calls == ["oht5_s0"]
    broken = next(r for r in _manifest(out) if r["name"] == "oht10_s0")
    (out / broken["result"]).write_text('{"meta": ', encoding="utf-8")
    code, calls = _sweep(monkeypatch, out, *grid)
    assert calls == ["oht10_s0"]


def test_a_failed_run_is_reported_and_run_again(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10", fail=("oht10_s0",))
    assert code == 1 and len(calls) == 2
    text = capsys.readouterr().out
    assert "FAILED (see logs/oht10_s0.log)" in text and "1 of 2 runs ended well, 1 failed" in text
    assert [(r["name"], r["status"]) for r in _manifest(out)] == [("oht5_s0", "done"),
                                                                 ("oht10_s0", "failed")]
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10")
    assert (code, calls) == (0, ["oht10_s0"])


def test_a_folder_holds_one_experiment(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10", "--fixed", "days=1")[0] == 0
    capsys.readouterr()
    for other in (("--grid", "oht=5,10", "--fixed", "days=2"),            # another length
                  ("--grid", "oht=20", "--fixed", "days=2"),              # also with new names
                  ("--grid", "oht=5,10", "--fixed", "days=1", "idle=off"),      # parked
                  ("--grid", "oht=5,10", "--fixed", "days=1", "dispatcher=cr"),
                  ("--grid", "oht=5", "--grid", "dispatcher=fifo,cr", "--fixed", "days=1")):
        code, calls = _sweep(monkeypatch, out, *other)
        assert (code, calls) == (2, [])
        assert "holds runs of another experiment" in capsys.readouterr().err
    assert len(_manifest(out)) == 2
    # a file of that name that this script did not write
    (out / "sweep_runs.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10", "--fixed", "days=1")[0] == 2
    assert "not a file of this script" in capsys.readouterr().err


def test_the_closing_tables(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    _sweep(monkeypatch, out, "--grid", "oht=5,10,20", "--seeds", "1")
    text = capsys.readouterr().out
    assert "production.window.completed" in text and "one seed per combination" in text
    assert (out / "aggregate" / "aggregate.csv").exists() and not (out / "compare").exists()
    # from two seeds on: confidence intervals and tests against the smallest value of the grid
    _sweep(monkeypatch, out, "--grid", "oht=5,10,20", "--seeds", "3")
    text = capsys.readouterr().out
    assert "95% CI" in text and "num_oht=10 vs 5 (n=3/3)" in text
    assert ("with 3 seeds the Wilcoxon signed-rank test cannot give p < 0.05: its smallest "
            "p-value is 0.25, 0.5 after the Holm correction for 2 comparisons; it takes 7 seeds "
            "or more") in text
    with open(out / "compare" / "stats.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert {(r["by"], r["group"], r["baseline"]) for r in rows} == {
        ("num_oht", "10", "5"), ("num_oht", "20", "5")}
    assert {r["metric"] for r in rows} == {"production.window.completed", "amhs.avg_delivery_s",
                                           "meta.wall_time_s"}
    with open(out / "aggregate" / "aggregate.csv", newline="", encoding="utf-8") as f:
        groups = {r["num_oht"]: r for r in csv.DictReader(f)
                  if r["metric"] == "production.window.completed"}
    assert sorted(groups, key=int) == ["5", "10", "20"] and groups["5"]["n_runs"] == "3"
    assert float(groups["10"]["mean"]) == pytest.approx(1000 + 17 * (0 + 1 + 2) / 3)
    # five seeds are too few for the Wilcoxon test, six are enough for one comparison
    _sweep(monkeypatch, tmp_path / "five", "--grid", "oht=5,10", "--seeds", "5")
    assert ("with 5 seeds the Wilcoxon signed-rank test cannot give p < 0.05: its smallest "
            "p-value is 0.0625; it takes 6 seeds or more") in capsys.readouterr().out
    two = tmp_path / "two"
    _sweep(monkeypatch, two, "--grid", "oht=5,10", "--seeds", "6")
    text = capsys.readouterr().out
    assert "num_oht=10 vs 5 (n=6/6)" in text and "cannot give p < 0.05" not in text
    # ... but not for two comparisons, whose p-values are Holm-corrected; another baseline
    _sweep(monkeypatch, out, "--grid", "oht=5,10,20", "--seeds", "6", "--baseline", "20",
           "--metrics", "amhs.avg_delivery_s")
    text = capsys.readouterr().out
    assert "num_oht=5 vs 20 (n=6/6)" in text and "production.window.completed" not in text
    assert ("with 6 seeds the Wilcoxon signed-rank test cannot give p < 0.05: its smallest "
            "p-value is 0.0312, 0.0625 after the Holm correction for 2 comparisons; it takes 7 "
            "seeds or more") in text
    assert run_sweep.rank_test_floor(9, 8) < 0.05 <= run_sweep.rank_test_floor(8, 8)


def test_what_is_compared(tmp_path, monkeypatch, capsys):
    """--compare-by, the options that vary in the folder, and a --baseline that is no value."""
    out = tmp_path / "fleet[queue] 1"                    # a folder name with glob characters
    grid = ("--grid", "idle=circulate,off", "--grid", "oht=5,10", "--seeds", "2")
    assert _sweep(monkeypatch, out, *grid)[0] == 0
    text = capsys.readouterr().out
    assert "idle_positioning=off vs circulate (n=2/2)" in text      # the first grid option
    assert "tests of idle: compare/stats.csv" in text and "num_oht=10 vs" not in text
    assert _sweep(monkeypatch, out, *grid, "--compare-by", "oht", "--baseline", "10")[0] == 0
    text = capsys.readouterr().out
    assert "num_oht=5 vs 10 (n=2/2)" in text and "idle_positioning=off vs" not in text
    # a value that is added later by itself is still compared with those of the folder
    one = tmp_path / "one"
    _sweep(monkeypatch, one, "--grid", "oht=5", "--seeds", "2")
    assert "vs" not in capsys.readouterr().out
    _sweep(monkeypatch, one, "--grid", "oht=10", "--seeds", "2")
    assert "num_oht=10 vs 5 (n=2/2)" in capsys.readouterr().out
    assert (one / "compare" / "stats.csv").exists()
    # refused before a run is made
    new = tmp_path / "new"
    for argv, word in ((("--grid", "oht=5,10", "--baseline", "7"), "not a value of oht (10, 5)"),
                       (("--grid", "oht=5,10", "--compare-by", "days"), "do not differ in it"),
                       (("--grid", "oht=5", "--baseline", "5"), "nothing is compared"),
                       (("--grid", "dataset=HVLM,LVHM", "--baseline", "LVLM"), "not a value")):
        assert _sweep(monkeypatch, new, *argv) == (2, [])
        assert word in capsys.readouterr().err
    assert not new.exists()
    for baseline in ("5.0", "10"):                       # a number, however it is written
        assert _sweep(monkeypatch, new, "--grid", "oht=5,10", "--baseline", baseline,
                      "--dry-run")[0] == 0
    # a dataset is named as it is written or by its folder name
    lvhm = str(REPO / "dataset" / "LVHM")
    for baseline in (lvhm, "LVHM", "HVLM"):
        assert _sweep(monkeypatch, new, "--grid", f"dataset=HVLM,{lvhm}", "--baseline",
                      baseline, "--dry-run")[0] == 0
    assert run_sweep.meta_value("dataset", lvhm + "/") == "LVHM"
    assert run_sweep.meta_value("rail", SMAT) == "SMAT2022.rail"
    assert run_sweep.meta_value("oht", "5") == "5"


def test_a_run_is_known_by_its_settings_not_by_its_name(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    first = ("--grid", "oht=5,10", "--fixed", "days=1", "dispatcher=fifo", "--seeds", "2")
    assert len(_sweep(monkeypatch, out, *first)[1]) == 4
    capsys.readouterr()
    # the same value written in another way is the same run
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=05,10", "--fixed", "days=1",
                         "dispatcher=fifo", "--seeds", "2")
    assert (code, calls) == (0, []) and len(_manifest(out)) == 4
    assert "4 done before (2 of them under another name), 0 to do" in capsys.readouterr().out
    # the rule moves into the grid: the fifo runs have new names and are not run again
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10", "--grid",
                         "dispatcher=fifo,cr", "--fixed", "days=1", "--seeds", "2")
    assert code == 0 and sorted(calls) == ["oht10_dispatchercr_s0", "oht10_dispatchercr_s1",
                                           "oht5_dispatchercr_s0", "oht5_dispatchercr_s1"]
    text = capsys.readouterr().out
    assert "8 runs in" in text and "4 done before (4 of them under another name), 4 to do" in text
    assert len(_manifest(out)) == 8 and "seeds=[0, 1] (n=2)" in text and "(n=4)" not in text
    # an option the folder was made without is another experiment, even at its default
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10", "--grid",
                         "dispatcher=fifo,cr", "--fixed", "days=1", "load-factor=1.0",
                         "--seeds", "2")
    assert (code, calls) == (2, [])
    assert "holds runs of another experiment" in capsys.readouterr().err
    # two values of one grid that mean the same
    with pytest.raises(SweepError, match="loadfactor1_s0 are the same run|same run"):
        plan({"load-factor": ["1", "1.0"]}, {}, 1, str(tmp_path))


def test_several_fixed_options_and_values_with_blanks(tmp_path):
    args = run_sweep.build_parser().parse_args(
        ["--out", "x", "--fixed", "days=180", "static-warmup-days=120", "--grid", "oht=5,10",
         "--fixed", "amhs-settling-days=10"])
    assert args.fixed == ["days=180", "static-warmup-days=120", "amhs-settling-days=10"]
    with pytest.raises(SweepError, match="days is given twice"):
        parse_assignments(["days=1", "days=2"], many=False)
    # a value with a blank stays one value, unless the option takes two
    spec = tmp_path / "my specs" / "spec.json"
    spec.parent.mkdir()
    spec.write_text("{}")
    (run,) = plan({}, {"vehicle-spec": str(spec), "load-time": "10 25"}, 1, str(tmp_path))
    at = run["args"].index("--vehicle-spec")
    assert run["args"][at + 1] == str(spec)
    at = run["args"].index("--load-time")
    assert run["args"][at + 1:at + 3] == ["10", "25"]


def test_names_of_inputs_do_not_depend_on_the_folder_the_script_is_started_in(
        tmp_path, monkeypatch, capsys):
    for start in ("one", "two"):
        (tmp_path / start / "mydata" / "SET").mkdir(parents=True)
        (tmp_path / start / "spec.json").write_text("{}")
        (tmp_path / start / "rule.py").write_text("")
    monkeypatch.chdir(tmp_path / "one")
    (run,) = plan({}, {"dataset": "mydata/SET", "vehicle-spec": "spec.json",
                       "custom-dispatcher": "rule.py"}, 1, str(tmp_path / "out"))
    here = Path(os.path.abspath("."))
    assert run["args"][0] == str(here / "mydata" / "SET") and run["args"][1] == SMAT
    # the manifest says which inputs the run used, not what they were called that day
    assert run["settings"]["dataset"] == str(here / "mydata" / "SET")
    assert run["settings"]["vehicle-spec"] == str(here / "spec.json")
    assert run["settings"]["custom-dispatcher"] == str(here / "rule.py")
    assert run["settings"]["rail"] == "SMAT2022.rail"            # a name stays a name
    assert _options(run["args"])["vehicle-spec"] == str(here / "spec.json")
    # values of the grid and the rail file as well; a file is in the run name by its name
    (here / "other.json").write_text("{}")
    (here / "line.rail").write_text("")
    runs = plan({"vehicle-spec": ["spec.json", "other.json"]}, {"rail": "line.rail"}, 1,
                str(tmp_path / "out"))
    assert [r["settings"]["vehicle-spec"] for r in runs] == [str(here / "spec.json"),
                                                             str(here / "other.json")]
    assert [r["name"] for r in runs] == ["vehiclespecspec.json_s0", "vehiclespecother.json_s0"]
    assert runs[0]["settings"]["rail"] == str(here / "line.rail") == runs[0]["args"][1]
    from ufast.cosim.run import _build_arg_parser
    assert set(run_sweep.PATHS) == {"dataset", "rail", "vehicle-spec"} | {
        key for key in run_sweep._flags(_build_arg_parser()) if key.startswith("custom-")}
    # a default name that the start folder has an entry for means that entry, and says so
    (here / "HVLM").mkdir()
    (default,) = plan({}, {}, 1, str(tmp_path / "out"))
    assert default["settings"]["dataset"] == str(here / "HVLM") == default["args"][0]
    (here / "HVLM").rmdir()
    # the same words from another folder are other inputs: not "done before"
    out = tmp_path / "out"
    argv = ("--fixed", "dataset=mydata/SET", "oht=5")
    assert _sweep(monkeypatch, out, *argv) == (0, ["run_s0"])
    assert _sweep(monkeypatch, out, *argv) == (0, [])
    monkeypatch.chdir(tmp_path / "two")
    capsys.readouterr()
    assert _sweep(monkeypatch, out, *argv) == (2, [])
    assert "holds runs of another experiment" in capsys.readouterr().err


def test_one_sweep_at_a_time_writes_to_a_folder(tmp_path, monkeypatch, capsys):
    import socket
    out = tmp_path / "fleet"
    (out / "logs").mkdir(parents=True)
    lock = out / "sweep.lock"
    lock.write_text(f"{os.getpid()} {socket.gethostname()}\n")        # a sweep that is running
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10") == (2, [])
    assert "another sweep is writing to" in capsys.readouterr().err and lock.exists()
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10", "--dry-run")[0] == 0   # reads only
    lock.write_text(f"{os.getpid()} some-other-host\n")               # cannot be looked at
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10") == (2, [])
    capsys.readouterr()
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    lock.write_text(f"{ended.pid} {socket.gethostname()}\n")          # left by a killed sweep
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10")
    assert code == 0 and len(calls) == 2 and not lock.exists()
    # the lock is gone after a sweep with a failed run and after one that is refused, too
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10,15", fail=("oht15_s0",))[0] == 1
    assert not lock.exists() and not list(out.glob("*.partial"))


def test_the_row_of_a_run_as_a_process(tmp_path):
    """run_one with stand-ins for the interpreter: what makes a run done or failed."""
    (tmp_path / "logs").mkdir()
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "good.json").write_text('{"meta": {}}')
    (tmp_path / "r" / "bad.json").write_text('{"meta": ')

    def row(name, script):
        fake = tmp_path / f"{name}.sh"
        fake.write_text("#!/bin/sh\n" + script + "\n")
        fake.chmod(0o755)
        run = {"name": name, "seed": 0, "settings": {}, "args": []}
        return run_sweep.run_one(run, tmp_path, str(fake))

    saved = f"echo '[U-FAST] results saved: {tmp_path}/r/"
    # the input of this process holds a line; a run must not get it (nor a closed terminal)
    reader, writer = os.pipe()
    os.write(writer, b"from the terminal\n")
    os.close(writer)
    keep = os.dup(0)
    os.dup2(reader, 0)
    try:
        done = row("done", saved + "bad.json'; " + saved + "good.json'; "
                   "echo io=$PYTHONIOENCODING; read line; echo \"input=[$line]\"")
    finally:
        os.dup2(keep, 0)
        os.close(keep)
        os.close(reader)
    assert (done["status"], done["returncode"], done["result"]) == ("done", 0, "r/good.json")
    log = (tmp_path / "logs" / "done.log").read_text()
    assert "io=utf-8" in log and "input=[]" in log       # the log is read as UTF-8
    assert row("silent", "exit 0")["status"] == "failed"            # no result was named
    assert row("unreadable", saved + "bad.json'")["status"] == "failed"
    assert row("missing", saved + "nothing.json'")["status"] == "failed"
    crashed = row("crashed", saved + "good.json'; exit 3")
    assert (crashed["status"], crashed["returncode"]) == ("failed", 3)
    log = (tmp_path / "logs" / "done.log").read_text()
    assert log.startswith("$ ") and "results saved" in log


def test_the_settings_that_are_compared_are_in_a_result(tmp_path):
    """Every name the tests of a sweep look up exists in the meta block of a real result."""
    from ufast.cosim import compare
    from ufast.cosim import run as run_module
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        run_module.run_ufast(HVLM, SMAT, days=0.01, num_oht=5, results_dir=str(tmp_path))
    (path,) = tmp_path.glob("*/*.json")
    meta = json.loads(path.read_text(encoding="utf-8"))["meta"]
    from ufast.cosim.run import _build_arg_parser
    options = set(run_sweep._flags(_build_arg_parser())) | {"dataset", "rail"}
    for option, name in run_sweep.META_KEY.items():
        assert option in options, option
        assert compare._setting(meta, name)[0], (option, name)
    for option, names in run_sweep.FOLLOWS.items():
        assert option in options, option
        for name in names:
            assert compare._setting(meta, name)[0], (option, name)
    # the other options that take a value are in the meta block under their own name
    plain = {"days", "dispatcher", "load-factor", "static-warmup-days", "amhs-settling-days",
             "alpha", "machine-selection", "relocate-move", "handling"}
    for option in plain:
        assert option.replace("-", "_") in meta, option


def _ctrl_c_is_not_ignored():
    """In the sweep that is started (a test run in the background of a shell script
    ignores Ctrl-C, and so would every process it starts)."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):   # (or under nohup)
        signal.signal(number, signal.SIG_DFL)


@pytest.mark.skipif(os.name != "posix", reason="signals of a process group")
@pytest.mark.parametrize("how", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_ctrl_c_stops_the_sweep_and_keeps_what_is_done(tmp_path, how):
    """A real sweep, one run at a time, stopped after its first run: by Ctrl-C (the
    signal goes to the sweep and its runs), by `kill` and by a closed terminal (to the
    sweep only)."""
    out = tmp_path / "stopped"
    command = [sys.executable, str(REPO / "scripts" / "run_sweep.py"), "--out", str(out),
               "--grid", "oht=5,6,7,8,9,10", "--fixed", "days=1"]
    sweep = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True,
                             preexec_fn=_ctrl_c_is_not_ignored)
    try:
        deadline = time.time() + 120
        while time.time() < deadline and sweep.poll() is None and not (
                (out / "sweep_runs.csv").exists() and len(_manifest(out)) >= 1):
            time.sleep(0.2)
        if how == "SIGINT":
            os.killpg(sweep.pid, signal.SIGINT)
        else:
            os.kill(sweep.pid, getattr(signal, how))
        began = time.time()
        _, err = sweep.communicate(timeout=60)
    finally:
        if sweep.poll() is None:
            os.killpg(sweep.pid, signal.SIGKILL)
    assert sweep.returncode == 130 and time.time() - began < 30
    assert "[sweep] stopped" in err and "Traceback" not in err
    rows = _manifest(out)
    assert 1 <= len(rows) <= 3 and {r["status"] for r in rows} == {"done"}
    assert not (out / "sweep.lock").exists()
    # the run that was under way was ended, not left to finish: its log has no result
    logs = sorted((out / "logs").glob("*.log"))
    unfinished = [log.name for log in logs if run_sweep.SAVED_LINE not in log.read_text()]
    assert len(unfinished) == 1 and len(logs) == len(rows) + 1
    time.sleep(1.0)                                    # nothing goes on in the background
    assert len([p for p in out.iterdir() if p.name[:2] == "20"]) <= len(rows) + 1
    again = subprocess.run(command + ["--dry-run"], capture_output=True, text=True)
    assert f"6 runs in {out}: {len(rows)} done before, {6 - len(rows)} to do" in again.stdout


def test_bad_arguments_of_the_script(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    for argv in (("--grid", "oht=5", "--jobs", "0"),
                 ("--grid", "oht=5", "--compare-by", "days"),
                 ("--grid", "oht")):
        assert _sweep(monkeypatch, out, *argv) == (2, [])
        assert capsys.readouterr().err.startswith("[sweep] ")
    assert not out.exists()
    a_file = tmp_path / "a_file"
    a_file.write_text("")
    assert _sweep(monkeypatch, a_file, "--grid", "oht=5")[0] == 2
    with pytest.raises(SystemExit) as stop:
        run_sweep.main(["--grid", "oht=5"])                 # no --out
    assert stop.value.code == 2
    args = run_sweep.build_parser().parse_args(["--out", "x"])
    assert (args.seeds, args.jobs, args.dry_run) == (1, 1, False)


def test_a_dry_run_prints_the_commands_and_writes_nothing(tmp_path, monkeypatch, capsys):
    out = tmp_path / "fleet"
    code, calls = _sweep(monkeypatch, out, "--grid", "oht=5,10", "--seeds", "2", "--dry-run")
    lines = [line for line in capsys.readouterr().out.splitlines()
             if line.startswith("ufast-run ")]
    assert (code, calls, len(lines)) == (0, [], 4) and not out.exists()
    assert all(" --idle circulate " in line and f"--results-dir {out}" in line for line in lines)
    assert lines[0].endswith(f"--oht 5 --seed 0 --results-dir {out}")


def test_a_real_sweep(tmp_path, capsys, monkeypatch):
    """Four short co-simulations, as processes, four at a time, started from another
    folder than the repository."""
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "real"
    before = set(p.name for p in (REPO / "results").iterdir()) if (REPO / "results").exists() \
        else set()
    argv = ["--out", str(out), "--grid", "oht=5,10", "--seeds", "2", "--jobs", "4",
            "--fixed", "days=1", "amhs-settling-days=0.5"]
    assert run_sweep.main(argv) == 0
    rows = _manifest(out)
    assert [(r["name"], r["status"], r["returncode"]) for r in rows] == [
        ("oht5_s0", "done", "0"), ("oht5_s1", "done", "0"),
        ("oht10_s0", "done", "0"), ("oht10_s1", "done", "0")]
    run_folders = sorted(p.name for p in out.iterdir() if p.name[:2] == "20")
    assert len(run_folders) == 4                      # one folder per run, all in --out
    for row in rows:
        result = json.loads((out / row["result"]).read_text(encoding="utf-8"))
        meta = result["meta"]
        assert (meta["num_oht"], meta["seed"]) == (int(row["name"][3:].split("_")[0]),
                                                   int(row["seed"]))
        assert meta["idle_positioning"] == "circulate" and meta["measurement_start_days"] == 0.5
        assert Path(row["result"]).parts[0] == meta["run_id"]
        assert result["production"]["window"]["start_days"] == 0.5
        log = (out / "logs" / f"{row['name']}.log").read_text(encoding="utf-8")
        assert log.startswith("$ ") and "--idle circulate" in log.splitlines()[0]
        assert "[U-FAST] results saved: " in log
    text = capsys.readouterr().out
    assert "4 of 4 runs ended well, 0 failed" in text and "num_oht=10 vs 5 (n=2/2)" in text
    assert (out / "aggregate" / "aggregate.csv").exists()
    assert (out / "compare" / "stats.csv").exists()
    # nothing in the results folder of the repository, and nothing is run a second time
    after = set(p.name for p in (REPO / "results").iterdir()) if (REPO / "results").exists() \
        else set()
    assert after == before
    assert run_sweep.main(argv) == 0
    assert "4 done before, 0 to do" in capsys.readouterr().out
    assert sorted(p.name for p in out.iterdir() if p.name[:2] == "20") == run_folders


def test_a_run_that_ends_badly_is_a_failed_row(tmp_path):
    """A run whose process ends with an error (here: a rail file that is no rail file)."""
    out = tmp_path / "bad"
    broken = tmp_path / "broken.rail"
    broken.write_text("not a rail file\n", encoding="utf-8")
    assert run_sweep.main(["--out", str(out), "--fixed", f"rail={broken}", "days=1"]) == 1
    (row,) = _manifest(out)
    assert (row["name"], row["status"], row["result"]) == ("run_s0", "failed", "")
    assert row["returncode"] != "0"
    assert (out / "logs" / "run_s0.log").read_text(encoding="utf-8").startswith("$ ")


def test_options_whose_setting_has_another_name_or_unit(tmp_path, monkeypatch, capsys):
    """The tests of options that are not in the results as they are written."""
    # the warm-up moves the measurement start with it: still one comparison
    assert _sweep(monkeypatch, tmp_path / "warm", "--grid", "static-warmup-days=0,2",
                  "--seeds", "2")[0] == 0
    text = capsys.readouterr().out
    assert "static_warmup_days=2.0 vs 0.0 (n=2/2)" in text
    assert "tests of static-warmup-days: compare/stats.csv" in text
    # a speed is given in m/s and is in the results in mm/s; the baseline as it is given
    assert _sweep(monkeypatch, tmp_path / "speed", "--grid", "oht-speed=3,5", "--seeds", "2",
                  "--baseline", "5")[0] == 0
    text = capsys.readouterr().out
    assert "vehicle.max_speed_mm_s=3000.0 vs 5000.0 (n=2/2): diff=-200" in text
    assert _sweep(monkeypatch, tmp_path / "speed", "--grid", "oht-speed=3,5", "--seeds", "2",
                  "--baseline", "5000") == (2, [])
    assert "--baseline 5000: not a value of oht-speed (3, 5)" in capsys.readouterr().err
    assert run_sweep.meta_value("oht-speed", "3") == "3000.0"
    assert run_sweep.meta_value("oht-length", "800") == "800"
    # a dataset is named by its path in the grid and by its name in the results
    lvhm = str(REPO / "dataset" / "LVHM")
    assert _sweep(monkeypatch, tmp_path / "data", "--grid", f"dataset=HVLM,{lvhm}", "--seeds",
                  "2", "--baseline", lvhm)[0] == 0
    assert "dataset_short=HVLM vs LVHM (n=2/2)" in capsys.readouterr().out
    # ... also when it is written as a relative path, in the grid and as the baseline
    monkeypatch.chdir(REPO)
    assert _sweep(monkeypatch, tmp_path / "data", "--grid", "dataset=HVLM,dataset/LVHM",
                  "--seeds", "2", "--baseline", "dataset/LVHM") == (0, [])
    assert "dataset_short=HVLM vs LVHM (n=2/2)" in capsys.readouterr().out
    # every option in m/s or m/s2 is one that has a setting in mm/s or mm/s2
    assert run_sweep.IN_METRES == ("oht-speed", "oht-accel", "oht-decel", "line-speed",
                                   "curve-speed")
    assert all(run_sweep.META_KEY[key].endswith(("_mm_s", "_mm_s2"))
               for key in run_sweep.IN_METRES)
    assert run_sweep.meta_value("oht-accel", "1.5") == "1500.0"
    # two numbers, a file: no test, and that is said before the runs when one is asked for
    load = tmp_path / "load"
    grid = ("--grid", "load-time=10 25,10 40,5 6", "--seeds", "2")
    for more in (("--baseline", "5 6"), ("--compare-by", "load-time")):
        assert _sweep(monkeypatch, load, *grid, *more) == (2, [])
        assert "load-time has no test here" in capsys.readouterr().err
    code, calls = _sweep(monkeypatch, load, *grid)
    assert code == 0 and len(calls) == 6
    text = capsys.readouterr().out
    assert "[sweep] no tests of load-time: its value is not one setting of a result" in text
    assert " vs " not in text and not (load / "compare").exists()
    spec = tmp_path / "spec"
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text("{}")
    grid = ("--grid", f"vehicle-spec={tmp_path / 'a.json'},{tmp_path / 'b.json'}", "--seeds", "2")
    assert _sweep(monkeypatch, spec, *grid, "--compare-by", "vehicle-spec") == (2, [])
    assert "vehicle-spec has no test here" in capsys.readouterr().err
    assert _sweep(monkeypatch, spec, *grid)[0] == 0
    assert "[sweep] no tests of vehicle-spec:" in capsys.readouterr().out
    assert run_sweep.NO_TEST == (
        "vehicle-spec", "load-time", "unload-time", "custom-routing", "custom-assignment",
        "custom-idle", "custom-routing-cost", "custom-dispatcher",
        "custom-machine-selection")
    # ... while another option of the same sweep can be compared
    assert _sweep(monkeypatch, tmp_path / "both", "--grid", "load-time=10 25,5 6", "--grid",
                  "oht=5,10", "--seeds", "2", "--compare-by", "oht")[0] == 0
    assert "num_oht=10 vs 5 (n=2/2)" in capsys.readouterr().out
    assert set(run_sweep.NO_TEST) & set(run_sweep.META_KEY) == set()


def test_the_note_on_the_rank_test_counts_the_pairs_of_the_tests(tmp_path, monkeypatch, capsys):
    out = tmp_path / "uneven"
    metric = ("--metrics", "production.window.completed")
    _sweep(monkeypatch, out, "--grid", "oht=5,10", "--seeds", "3", *metric)
    capsys.readouterr()
    _sweep(monkeypatch, out, "--grid", "oht=20", "--seeds", "6", *metric)
    text = capsys.readouterr().out
    assert "num_oht=10 vs 5 (n=3/3)" in text and "num_oht=20 vs 5 (n=6/3)" in text
    assert "note: with 3 seeds the Wilcoxon signed-rank test cannot give p < 0.05" in text
    assert "with 6 seeds" not in text
    # ... the fewest of them when the comparisons differ in it
    mixed = tmp_path / "mixed"
    _sweep(monkeypatch, mixed, "--grid", "oht=5,10", "--grid", "dispatcher=fifo,cr",
           "--seeds", "2", *metric)
    capsys.readouterr()
    _sweep(monkeypatch, mixed, "--grid", "oht=5,10", "--grid", "dispatcher=cr", "--seeds", "6",
           *metric)
    text = capsys.readouterr().out
    assert text.count("num_oht=10 vs 5 (n=2/2)") == 1 and "num_oht=10 vs 5 (n=6/6)" in text
    assert "note: with 2 seeds (the fewest of a comparison) the Wilcoxon" in text
    # no paired comparison, no note on the paired test
    apart = tmp_path / "apart"
    _sweep(monkeypatch, apart, "--grid", "oht=5", "--seeds", "2", *metric)
    manifest = run_sweep.read_manifest(apart)
    for row in manifest.values():                        # the seeds 0, 1 become 7, 8
        path = apart / row["result"]
        data = json.loads(path.read_text())
        data["meta"]["seed"] += 7
        path.write_text(json.dumps(data))
    capsys.readouterr()
    _sweep(monkeypatch, apart, "--grid", "oht=10", "--seeds", "2", *metric)
    text = capsys.readouterr().out
    assert "num_oht=10 vs 5 (n=2/2)" in text and "Wilcoxon signed-rank test cannot" not in text


def test_an_error_of_the_loop_stops_the_runs_that_wait(tmp_path, monkeypatch, capsys):
    """sweep_runs.csv cannot be written any more (disk full): no run is made after that
    which the file does not know of."""
    out = tmp_path / "full"
    calls, written = [], []
    fake = _fake_runner(calls)

    def slow(run, out_dir, python):
        time.sleep(0.05)
        return fake(run, out_dir, python)

    write = run_sweep.write_manifest

    def full_disk(folder, manifest):
        written.append(len(manifest))
        if len(written) == 3:                            # once; there is room again after
            raise OSError(28, "No space left on device")
        write(folder, manifest)

    monkeypatch.setattr(run_sweep, "run_one", slow)
    monkeypatch.setattr(run_sweep, "write_manifest", full_disk)
    code = run_sweep.main(["--out", str(out), "--grid", "oht=5,6,7,8,9,10,11,12"])
    assert code == 2 and "No space left on device" in capsys.readouterr().err
    assert len(calls) <= 4                               # not all eight
    assert not (out / "sweep.lock").exists()
    # what was finished by then is in the file, the run whose row could not be written too
    rows = _manifest(out)
    assert 3 <= len(rows) <= len(calls) and {r["status"] for r in rows} == {"done"}
    assert all((out / r["result"]).exists() for r in rows)


def test_rows_another_sweep_wrote_before_the_folder_was_taken_are_kept(tmp_path, monkeypatch):
    out = tmp_path / "shared"
    _sweep(monkeypatch, out, "--grid", "oht=5")
    take = run_sweep.take_lock

    def take_after_another_sweep(folder):
        lock = take(folder)
        manifest = run_sweep.read_manifest(folder)
        row = dict(next(iter(manifest.values())), name="oht7_s0",
                   settings=dict(next(iter(manifest.values()))["settings"], oht="7"))
        (folder / "run_oht7_s0").mkdir()
        result = json.loads((folder / manifest["oht5_s0"]["result"]).read_text())
        result["meta"]["num_oht"] = 7
        (folder / "run_oht7_s0" / "result.json").write_text(json.dumps(result))
        row["result"] = "run_oht7_s0/result.json"
        manifest[row["name"]] = row
        run_sweep.write_manifest(folder, manifest)
        return lock

    monkeypatch.setattr(run_sweep, "take_lock", take_after_another_sweep)
    assert _sweep(monkeypatch, out, "--grid", "oht=5,10") == (0, ["oht10_s0"])
    assert sorted(r["name"] for r in _manifest(out)) == ["oht10_s0", "oht5_s0", "oht7_s0"]


@pytest.mark.skipif(os.name != "posix", reason="signals")
def test_under_nohup_a_closed_terminal_does_not_stop_the_sweep(tmp_path):
    """A real sweep that ignores the hangup signal, as under nohup, gets it and goes on."""
    out = tmp_path / "nohup"
    command = [sys.executable, str(REPO / "scripts" / "run_sweep.py"), "--out", str(out),
               "--grid", "oht=5,6", "--fixed", "days=1"]
    sweep = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True,
                             preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
    try:
        deadline = time.time() + 120
        while time.time() < deadline and sweep.poll() is None and not (
                (out / "sweep_runs.csv").exists() and len(_manifest(out)) >= 1):
            time.sleep(0.2)
        os.kill(sweep.pid, signal.SIGHUP)
        text, err = sweep.communicate(timeout=120)
    finally:
        if sweep.poll() is None:
            os.killpg(sweep.pid, signal.SIGKILL)
    assert sweep.returncode == 0 and "stopped" not in err
    assert [r["status"] for r in _manifest(out)] == ["done", "done"]
    assert "2 of 2 runs ended well" in text
