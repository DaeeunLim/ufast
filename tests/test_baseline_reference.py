"""scripts/baseline_reference.py: the baseline simulators as references, in U-FAST layout."""
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import baseline_reference  # noqa: E402
import compare_baselines  # noqa: E402

DAY = 86400.0


def _lot_rows(seed):
    """Lots as the baselines report them (times in days, done_at in seconds): two classes,
    completed on the days 1 .. 9."""
    rows = {}
    for i in range(1, 10):
        hot = i % 3 == 0
        rows[f"lot{i}"] = {"lot_type": "HotLot_Product_3" if hot else "Lot_Product_3",
                           "done_at": i * DAY, "CT": 1.0 + seed, "on_time": 0 if hot else 1,
                           "tardiness": 0.5 if hot else 0.0, "waiting_time": 0.25,
                           "processing_time": 0.5, "transport_time": 0.125}
    return rows


@pytest.fixture
def fakes(monkeypatch, tmp_path):
    """Baselines that return lots instead of simulating; the calls are recorded."""
    calls = []

    def pysc(dataset, days, dispatcher, seed, alg, python=None, warmup_days=0.0):
        calls.append(("pysc", dataset, days, dispatcher, seed, alg, python, warmup_days))
        return {"meta": {"simulator": "PySCFabSim", "wall_time_s": 1.5},
                "lot_rows": _lot_rows(seed)}

    def logi(dataset, days, dispatcher, seed, alg, cf, cf_max, max_transport_load,
             python=None, warmup_days=0.0):
        if seed == 1 and dispatcher == "cr":
            raise RuntimeError("Command failed in /somewhere\nSTDERR:\nNo module named 'x'")
        calls.append(("logi", dataset, days, dispatcher, seed, alg, cf, cf_max,
                      max_transport_load, python, warmup_days))
        return {"meta": {"simulator": "LogiFabSim"}, "lot_rows": _lot_rows(seed)}

    for folder in ("pysc", "logi"):
        (tmp_path / folder).mkdir()
    monkeypatch.setattr(compare_baselines, "run_pysc", pysc)
    monkeypatch.setattr(compare_baselines, "run_logi", logi)
    monkeypatch.setattr(compare_baselines, "PYSC_DIR", tmp_path / "pysc")
    monkeypatch.setattr(compare_baselines, "LOGI_DIR", tmp_path / "logi")
    return calls


def test_one_file_per_simulator_and_seed_in_the_layout_of_a_result(tmp_path, fakes, capsys):
    out = tmp_path / "ref" / "fleet"
    code = baseline_reference.main(["--out", str(out), "--simulators", "pysc", "logi",
                                    "--days", "10", "--warmup-days", "6", "--seeds", "2"])
    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == [
        "logifabsim_HVLM_10d_w6_fifo_s0.json", "logifabsim_HVLM_10d_w6_fifo_s1.json",
        "pyscfabsim_HVLM_10d_w6_fifo_s0.json", "pyscfabsim_HVLM_10d_w6_fifo_s1.json"]
    assert sorted(fakes) == [
        ("logi", "HVLM", 10, "fifo", 0, "l4m", None, None, 300, None, 6.0),
        ("logi", "HVLM", 10, "fifo", 1, "l4m", None, None, 300, None, 6.0),
        ("pysc", "HVLM", 10, "fifo", 0, "l4m", None, 6.0),
        ("pysc", "HVLM", 10, "fifo", 1, "l4m", None, 6.0)]
    result = json.loads((out / "pyscfabsim_HVLM_10d_w6_fifo_s1.json").read_text())
    assert result["meta"] == {"mode": "baseline", "simulator": "PySCFabSim",
                              "dataset_short": "HVLM", "days": 10, "dispatcher": "fifo",
                              "alg": "l4m", "seed": 1, "measurement_start_days": 6.0,
                              "wall_time_s": 1.5}
    production = result["production"]
    assert production["completed"] == 9
    assert {k: v["throughput"] for k, v in production["by_category"].items()} == {
        "Regular": 6, "Hot": 3}
    # the window: the lots completed from day 6 on (6, 7, 8, 9; the lot of day 6 counts)
    window = production["window"]
    assert (window["start_days"], window["end_days"], window["length_days"]) == (6.0, 10.0, 4.0)
    assert window["completed"] == 4
    assert {k: v["throughput"] for k, v in window["by_category"].items()} == {
        "Regular": 2, "Hot": 2}
    assert window["by_category"]["Regular"]["avg_cycle_days"] == pytest.approx(2.0)
    assert window["by_category"]["Regular"]["on_time_pct"] == 100.0
    assert window["by_category"]["Hot"]["on_time_pct"] == 0.0
    assert window["by_category"]["Hot"]["avg_transport_s"] == pytest.approx(0.125 * DAY)
    assert set(window["by_category"]["Hot"]) >= {"throughput", "avg_cycle_days", "on_time_pct"}
    logi = json.loads((out / "logifabsim_HVLM_10d_w6_fifo_s0.json").read_text())
    assert logi["meta"]["simulator"] == "LogiFabSim" and logi["meta"]["wall_time_s"] is None
    assert logi["meta"]["congestion_factor"] == "none"
    text = capsys.readouterr().out
    assert "pyscfabsim_HVLM_10d_w6_fifo_s1.json: 4 lots completed from day 6 on, 2 s" in text


def test_the_files_can_be_aggregated(tmp_path, fakes, capsys):
    from ufast.cosim import aggregate
    out = tmp_path / "ref"
    baseline_reference.main(["--out", str(out), "--simulators", "pysc", "logi", "--days", "10",
                             "--warmup-days", "6", "--seeds", "3"])
    capsys.readouterr()
    groups = aggregate.aggregate_runs(aggregate.load_runs([str(out)]))
    by_simulator = {g["config"]["simulator"]: g for g in groups}
    assert sorted(by_simulator) == ["LogiFabSim", "PySCFabSim"]
    stats = by_simulator["PySCFabSim"]["metrics"]["production.window.completed"]
    assert (by_simulator["PySCFabSim"]["seeds"], stats["n"], stats["mean"]) == ([0, 1, 2], 3, 4.0)


def test_a_file_that_is_there_is_not_made_again(tmp_path, fakes, capsys):
    out = tmp_path / "ref"
    argv = ["--out", str(out), "--days", "10", "--warmup-days", "6"]
    assert baseline_reference.main(argv + ["--seeds", "2"]) == 0 and len(fakes) == 2
    assert baseline_reference.main(argv + ["--seeds", "3"]) == 0
    assert [call[4] for call in fakes] == [0, 1, 2]              # only the new seed
    assert capsys.readouterr().out.count("there already") == 2
    # another window, rule or length is another file; a file that is no reference is replaced
    assert baseline_reference.main(argv[:4] + ["--warmup-days", "7"]) == 0
    assert baseline_reference.main(argv + ["--dispatcher", "cr"]) == 0
    assert baseline_reference.main(["--out", str(out), "--days", "12"]) == 0
    assert len(fakes) == 6 and len(list(out.iterdir())) == 6
    (out / "pyscfabsim_HVLM_10d_w6_fifo_s0.json").write_text("{}", encoding="utf-8")
    assert baseline_reference.main(argv) == 0 and len(fakes) == 7
    # the other greedy variant is another file, not the one of l4m under the same name
    assert baseline_reference.main(argv + ["--alg", "m4l"]) == 0 and len(fakes) == 8
    assert fakes[-1][5] == "m4l" and (out / "pyscfabsim_HVLM_10d_w6_fifo_m4l_s0.json").exists()
    assert baseline_reference.main(argv + ["--alg", "m4l"]) == 0 and len(fakes) == 8
    assert baseline_reference.main(argv) == 0 and len(fakes) == 8
    # a file of the name with other settings (made by hand, or by an older call) is made again
    path = out / "pyscfabsim_HVLM_10d_w6_fifo_s0.json"
    for key, value in (("alg", "m4l"), ("days", 11), ("measurement_start_days", 5.0),
                       ("dispatcher", "cr"), ("dataset_short", "LVHM"), ("seed", 3),
                       ("simulator", "LogiFabSim"), ("mode", "production")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["meta"][key] = value
        path.write_text(json.dumps(data), encoding="utf-8")
        before = len(fakes)
        assert baseline_reference.main(argv) == 0 and len(fakes) == before + 1, key
        assert json.loads(path.read_text(encoding="utf-8"))["meta"][key] != value
    capsys.readouterr()
    assert baseline_reference.main(argv) == 0
    assert "there already" in capsys.readouterr().out
    assert not [p for p in out.iterdir() if "partial" in p.name or p.name.startswith(".")]


def test_the_window_ends_with_the_run(tmp_path, fakes, monkeypatch):
    """A lot the simulator reports after the end of the run is not in the window (it is
    not in that of a U-FAST result either), a lot completed at the end is."""
    rows = _lot_rows(0)
    rows["late"] = dict(rows["lot1"], done_at=10 * DAY + 60.0)
    rows["last"] = dict(rows["lot1"], done_at=10 * DAY)
    monkeypatch.setattr(compare_baselines, "run_pysc", lambda *a, **k: {"lot_rows": rows})
    out = tmp_path / "ref"
    assert baseline_reference.main(["--out", str(out), "--days", "10", "--warmup-days",
                                    "6"]) == 0
    (path,) = out.iterdir()
    production = json.loads(path.read_text())["production"]
    assert production["completed"] == 11 and production["window"]["completed"] == 5


def test_options_reach_the_baselines(tmp_path, fakes):
    out = tmp_path / "ref"
    assert baseline_reference.main(
        ["--out", str(out), "--simulators", "logi", "--dataset", "LVHM", "--days", "5",
         "--dispatcher", "cr", "--alg", "m4l", "--logi-cf", "flat",
         "--baseline-python", "/some/python"]) == 0
    assert fakes == [("logi", "LVHM", 5, "cr", 0, "m4l", "flat", 2, 300, "/some/python", 0.0)]
    (name,) = [p.name for p in out.iterdir()]
    assert name == "logifabsim_LVHM_5d_w0_cr_m4l_cfflat_s0.json"
    meta = json.loads((out / name).read_text())["meta"]
    assert (meta["congestion_factor"], meta["alg"]) == ("flat", "m4l")
    # the same file is not taken for another correction
    assert baseline_reference.file_name("logi", "LVHM", 5, 0, "cr", 0) == \
        "logifabsim_LVHM_5d_w0_cr_s0.json"
    del fakes[:]
    assert baseline_reference.main(
        ["--out", str(out), "--simulators", "pysc", "--dataset", "LVLM", "--days", "7",
         "--warmup-days", "2.5", "--dispatcher", "cr", "--alg", "m4l", "--seeds", "2",
         "--jobs", "2", "--baseline-python", "/some/python", "--logi-cf", "flat"]) == 0
    assert sorted(fakes) == [("pysc", "LVLM", 7, "cr", 0, "m4l", "/some/python", 2.5),
                             ("pysc", "LVLM", 7, "cr", 1, "m4l", "/some/python", 2.5)]
    names = sorted(p.name for p in out.iterdir() if p.name.startswith("pysc"))
    assert names == ["pyscfabsim_LVLM_7d_w2.5_cr_m4l_s0.json",          # no correction in the
                     "pyscfabsim_LVLM_7d_w2.5_cr_m4l_s1.json"]          # name of PySCFabSim
    assert "congestion_factor" not in json.loads((out / names[0]).read_text())["meta"]


def test_a_run_that_fails_does_not_stop_the_others(tmp_path, fakes, monkeypatch, capsys):
    out = tmp_path / "ref"
    code = baseline_reference.main(["--out", str(out), "--simulators", "pysc", "logi",
                                    "--dispatcher", "cr", "--days", "10", "--seeds", "2"])
    assert code == 1
    assert sorted(p.name for p in out.iterdir()) == [
        "logifabsim_HVLM_10d_w0_cr_s0.json", "pyscfabsim_HVLM_10d_w0_cr_s0.json",
        "pyscfabsim_HVLM_10d_w0_cr_s1.json"]
    shown = capsys.readouterr()
    assert ("logifabsim_HVLM_10d_w0_cr_s1.json: FAILED — Command failed in /somewhere ... "
            "No module named 'x'") in shown.out
    assert "1 of 4 runs failed" in shown.err
    # ... and neither does a file that cannot be written (the disk is full for one of them)
    replace = os.replace

    def full_for_one(part, path):
        if str(path).endswith("_s0.json"):
            raise OSError(28, "No space left on device")
        replace(part, path)

    monkeypatch.setattr(baseline_reference.os, "replace", full_for_one)
    other = tmp_path / "other"
    assert baseline_reference.main(["--out", str(other), "--days", "10", "--seeds", "2"]) == 1
    shown = capsys.readouterr()
    assert ("pyscfabsim_HVLM_10d_w0_fifo_s0.json: FAILED — the file cannot be written: "
            "[Errno 28] No space left on device") in shown.out
    assert "1 of 2 runs failed" in shown.err
    assert "pyscfabsim_HVLM_10d_w0_fifo_s1.json" in [p.name for p in other.iterdir()]


def test_what_cannot_be_run(tmp_path, fakes, monkeypatch, capsys):
    out = tmp_path / "ref"
    for argv in (["--seeds", "0"], ["--jobs", "0"], ["--days", "0"],
                 ["--days", "10", "--warmup-days", "10"], ["--warmup-days", "-1"],
                 ["--simulators", "ufast"]):
        with pytest.raises(SystemExit) as stop:
            baseline_reference.main(["--out", str(out), *argv])
        assert stop.value.code == 2
    with pytest.raises(SystemExit):
        baseline_reference.main(["--days", "10"])                # no --out
    assert not out.exists() and fakes == []
    capsys.readouterr()
    # a simulator that is not there: said before anything is run
    monkeypatch.setattr(compare_baselines, "LOGI_DIR", tmp_path / "nowhere")
    assert baseline_reference.main(["--out", str(out), "--simulators", "pysc", "logi"]) == 2
    assert "LogiFabSim is not at" in capsys.readouterr().err and fakes == []
    # --out is a file
    a_file = tmp_path / "a_file"
    a_file.write_text("")
    assert baseline_reference.main(["--out", str(a_file)]) == 2
    assert "cannot write to" in capsys.readouterr().err
    # a folder that cannot be written to: said before the runs, not after them
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        locked = tmp_path / "locked"
        locked.mkdir()
        locked.chmod(0o555)
        try:
            assert baseline_reference.main(["--out", str(locked)]) == 2
            assert baseline_reference.main(["--out", str(locked / "below")]) == 2
        finally:
            locked.chmod(0o755)
        assert "cannot write to" in capsys.readouterr().err and fakes == []
    args = baseline_reference.build_parser().parse_args(["--out", "x"])
    assert (args.seeds, args.simulators, args.warmup_days, args.logi_cf) == (
        1, ["pysc"], 0.0, "none")
