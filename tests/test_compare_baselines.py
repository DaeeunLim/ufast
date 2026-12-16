"""The benchmark script scripts/compare_baselines.py: how it starts U-FAST and finds the
result of the run, how it finds an existing result by its settings, the names of the
files it writes and of the baseline cache, and its options.

No simulator runs here: the subprocess of the script and its runner functions are
replaced by fakes, and every file is written below tmp_path."""
import csv
import inspect
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import compare_baselines as cb  # noqa: E402

DAY = 86400
# The lots of a made-up run: name, cycle time (days), on time, tardiness, waiting,
# processing and transport (s), release and completion (s).
LOTS = [
    ("Lot_A", 10.0, 1, 0.0, 86400.0, 43200.0, 3600.0, 0.0, 10 * DAY),
    ("Lot_A", 20.0, 0, 86400.0, 172800.0, 43200.0, 7200.0, DAY, 21 * DAY),
    ("HotLot_B", 5.0, 1, 0.0, 8640.0, 43200.0, 1800.0, -4.5 * DAY, 0.5 * DAY),
    ("SuperHotLot_C", 2.0, 1, 0.0, 864.0, 43200.0, 900.0, DAY, 3 * DAY),
]
LOT_COLUMNS = ("lot_name", "cycle_time_days", "on_time", "tardiness_s", "waiting_s",
               "processing_s", "transport_s", "release_at", "done_at")
RUN_ID = "2026-01-01_00-00-00_000001"


def _meta(**changes):
    """The meta of a result of the U-FAST runner with the default settings."""
    meta = {"mode": "production", "run_id": RUN_ID, "dataset_short": "HVLM", "days": 30,
            "num_oht": 100, "alpha": 0.05, "seed": 0, "dispatcher": "fifo",
            "amhs_strategy": "fifo", "congestion_model": "queue",
            "idle_positioning": "circulate", "machine_selection": "exact",
            "static_warmup_days": 0.0, "amhs_settling_days": 0.0, "wall_time_s": 12.0,
            "rail_short": "SMAT2022.rail", "load_factor": 1.0, "routing_model": "off",
            "relocate_move": "on", "handling": "on", "deadlock_check_interval_s": 60.0,
            "custom_strategies": {},
            "vehicle": cb.default_vehicle_meta()}   # as ufast-run writes it without options
    for key, value in changes.items():
        if "." in key:                                    # an entry of a block
            block, entry = key.split(".")
            meta[block] = {**meta[block], entry: value}
        else:
            meta[key] = value
    return meta


def _ufast_file(folder, name="HVLM_30d_any_name_s0.json", mtime=None, lots=LOTS, **changes):
    """A result file as the U-FAST runner writes it, with its _lots.csv."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    result = {"meta": _meta(**changes), "production": {"completed": -1, "by_category": {}},
              "amhs": {"avg_transport_s": 77.0}, "equipment": {"starvation_count": 4}}
    path.write_text(json.dumps(result), encoding="utf-8")
    if lots is not None:
        with open(folder / (path.stem + "_lots.csv"), "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(LOT_COLUMNS)
            writer.writerows(lots)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _lot_rows():
    """The lots above in the form the baselines report them (times in days)."""
    return {f"{name}_{i}": {"lot_type": name, "CT": ct, "on_time": on_time,
                            "tardiness": tardy / DAY, "waiting_time": wait / DAY,
                            "processing_time": proc / DAY, "transport_time": move / DAY,
                            "release_at": release, "done_at": done}
            for i, (name, ct, on_time, tardy, wait, proc, move, release, done)
            in enumerate(LOTS)}


def _option(cmd, name):
    assert cmd.count(name) == 1
    return cmd[cmd.index(name) + 1]


class FakeUfastRun:
    """Stands in for subprocess.run: "runs" U-FAST by writing a result with the settings
    of the command into its --results-dir, under a name nobody could guess."""

    def __init__(self, returncode=0, report=True, write=True, stderr="", changes=None):
        self.returncode, self.report, self.write = returncode, report, write
        self.stderr, self.changes = stderr, changes or {}
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(SimpleNamespace(cmd=cmd, kwargs=kwargs))
        folder = Path(_option(cmd, "--results-dir")) / f"run_{len(self.calls)}"
        path = folder / f"named_by_the_runner_{len(self.calls)}.json"
        if self.write:
            _ufast_file(folder, path.name, **{
                "dataset_short": Path(cmd[3]).name, "days": int(_option(cmd, "--days")),
                "num_oht": int(_option(cmd, "--oht")), "seed": int(_option(cmd, "--seed")),
                "dispatcher": _option(cmd, "--dispatcher"),
                "congestion_model": _option(cmd, "--congestion"),
                "idle_positioning": _option(cmd, "--idle"),
                "machine_selection": _option(cmd, "--machine-selection"),
                "static_warmup_days": float(_option(cmd, "--static-warmup-days")),
                "amhs_settling_days": float(_option(cmd, "--amhs-settling-days")),
                **self.changes})
        out = "[U-FAST] Idle positioning: circulate\n"
        if self.report:
            out += f"\n[U-FAST] results saved: {path}\n[U-FAST] event log: none\n"
        return SimpleNamespace(returncode=self.returncode, stdout=out, stderr=self.stderr)


def _no_subprocess(*args, **kwargs):
    raise AssertionError(f"a subprocess was started: {args}")


@pytest.fixture(autouse=True)
def nothing_outside_tmp_path(tmp_path, monkeypatch):
    """The folders the script writes to by default are below tmp_path, no subprocess is
    started unless a test puts a fake in, and the folders of the repository stay as
    they are."""
    monkeypatch.setattr(cb, "BASELINE_CACHE_DIR", tmp_path / "baseline_cache")
    monkeypatch.setattr(cb, "UFAST_RESULTS_ROOT", tmp_path / "repo_results")
    monkeypatch.setattr(cb, "OUT_DIR", tmp_path / "default_out")
    monkeypatch.setattr(cb, "subprocess", SimpleNamespace(run=_no_subprocess))
    watched = [REPO / "results" / "baseline", REPO / "results" / "baseline_compare"]
    before = [sorted(p.name for p in d.iterdir()) if d.is_dir() else None for d in watched]
    yield
    assert before == [sorted(p.name for p in d.iterdir()) if d.is_dir() else None
                      for d in watched]


@pytest.fixture
def runners(monkeypatch):
    """Fakes for the three runner functions of the script; `calls` lists their calls."""
    calls = []

    def baseline(simulator, dataset, days, dispatcher, seed, alg, warmup_days, cf=None):
        meta = {"simulator": simulator, "dataset": dataset, "dataset_short": dataset,
                "days": days, "dispatcher": dispatcher, "seed": seed, "alg": alg,
                "wall_time_s": 3.0, "interpreter": "python", "warmup_days": warmup_days}
        if simulator == "LogiFabSim":
            meta["congestion_factor"] = cf
        return {"meta": meta, "lot_rows": _lot_rows(),
                "production": cb._aggregate_lots(_lot_rows(), warmup_days)}

    def run_pysc(dataset, days, dispatcher, seed, alg, python=None, warmup_days=0.0):
        calls.append(("pysc", dataset, dispatcher, alg))
        return baseline("PySCFabSim", dataset, days, dispatcher, seed, alg, warmup_days)

    def run_logi(dataset, days, dispatcher, seed, alg, cf, cf_max, max_transport_load,
                 python=None, warmup_days=0.0):
        calls.append(("logi", dataset, dispatcher, alg, cf))
        return baseline("LogiFabSim", dataset, days, dispatcher, seed, alg, warmup_days, cf)

    def run_fills(dataset, days, oht, dispatcher, seed, warmup_days=0.0, **kwargs):
        calls.append(("fills", dataset, oht, dispatcher, kwargs))
        meta = _meta(dataset_short=dataset, days=days, num_oht=oht, seed=seed,
                     dispatcher=dispatcher, congestion_model=kwargs["congestion"],
                     idle_positioning=kwargs["idle"], simulator="U-FAST",
                     machine_selection=kwargs["machine_selection"],
                     static_warmup_days=kwargs["static_warmup_days"],
                     amhs_settling_days=kwargs["amhs_settling_days"],
                     warmup_days=warmup_days)
        return {"meta": meta, "lot_rows": _lot_rows(), "amhs": {"avg_transport_s": 77.0},
                "production": cb._aggregate_lots(_lot_rows(), warmup_days)}

    monkeypatch.setattr(cb, "run_pysc", run_pysc)
    monkeypatch.setattr(cb, "run_logi", run_logi)
    monkeypatch.setattr(cb, "run_fills", run_fills)
    return SimpleNamespace(calls=calls, count=lambda kind: sum(c[0] == kind for c in calls))


def _no_figures(monkeypatch):
    monkeypatch.setattr(cb, "make_graphs", lambda results, out_dir: [])


def _summary(out):
    with open(out / "summary_by_category.csv", newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _json_names(folder):
    return sorted(p.name for p in folder.glob("*.json"))


# ── the U-FAST run ───────────────────────────────────────────────────

@pytest.mark.parametrize("idle", ["off", "on", "circulate"])
def test_the_ufast_run_gets_the_idle_mode_and_the_results_folder(idle, tmp_path, monkeypatch):
    fake = FakeUfastRun()
    monkeypatch.setattr(cb, "subprocess", SimpleNamespace(run=fake))
    out = tmp_path / "out" / "ufast"
    result = cb.run_fills("LVHM", 30, 50, "cr", 3, idle=idle, results_dir=out,
                          congestion="section_local", machine_selection="nearest",
                          static_warmup_days=5.0, amhs_settling_days=2.5)
    (call,) = fake.calls
    assert call.cmd[:5] == [sys.executable, "-m", "ufast.cosim.run", "dataset/LVHM",
                            "dataset/SMAT2022.rail"]
    assert _option(call.cmd, "--idle") == idle
    assert _option(call.cmd, "--results-dir") == str(out)
    assert [_option(call.cmd, name) for name in (
        "--days", "--oht", "--seed", "--dispatcher", "--congestion", "--machine-selection",
        "--static-warmup-days", "--amhs-settling-days")] == [
        "30", "50", "3", "cr", "section_local", "nearest", "5.0", "2.5"]
    assert call.kwargs["cwd"] == str(cb.ROOT)
    assert call.kwargs["env"]["PYTHONPATH"] == str(cb.SRC)
    # the result is the file the run reported
    assert result["meta"]["simulator"] == "U-FAST"
    assert (result["meta"]["num_oht"], result["meta"]["idle_positioning"]) == (50, idle)
    assert result["amhs"] == {"avg_transport_s": 77.0}
    # its lots are read from the _lots.csv next to it
    assert result["production"]["completed"] == 4 and len(result["lot_rows"]) == 4
    assert result["production"]["by_category"]["Regular"]["avg_cycle_days"] == 15.0


def test_the_ufast_result_is_the_file_the_run_reports(tmp_path, monkeypatch):
    fake = FakeUfastRun(changes={"wall_time_s": 5.0})
    monkeypatch.setattr(cb, "subprocess", SimpleNamespace(run=fake))
    out = tmp_path / "ufast"
    # a newer result with the same settings in the same folder, and one under the name
    # earlier versions of the script expected: neither is taken
    _ufast_file(out / "run_0", wall_time_s=999.0, mtime=4102444800)
    _ufast_file(out, "HVLM_30d_100oht_a0.05_fifo_fifo_queue_s0.json", wall_time_s=998.0)
    result = cb.run_fills("HVLM", 30, 100, "fifo", 0, warmup_days=1.0, results_dir=out)
    assert result["meta"]["wall_time_s"] == 5.0
    # the warm-up leaves out the lot that was completed on the first day
    assert result["meta"]["warmup_days"] == 1.0 and result["production"]["completed"] == 3
    assert sorted(result["production"]["by_category"]) == ["Regular", "SuperHot"]
    # without a folder the run goes to ufast/ of the default --out-dir
    cb.run_fills("HVLM", 30, 100, "fifo", 0)
    assert _option(fake.calls[-1].cmd, "--results-dir") == str(tmp_path / "default_out" / "ufast")
    assert _option(fake.calls[-1].cmd, "--idle") == "circulate"
    # a relative folder is relative to where the script was called, not to the repository
    monkeypatch.chdir(tmp_path)
    cb.run_fills("HVLM", 30, 100, "fifo", 0, results_dir="rel/ufast")
    assert _option(fake.calls[-1].cmd, "--results-dir") == str(tmp_path / "rel" / "ufast")


def test_the_line_that_reports_the_result():
    find = cb._saved_result_path
    assert find("a\n\n[U-FAST] results saved: /x/y z/r.json\nmore\n") == Path("/x/y z/r.json")
    # a relative path is relative to the repository, where the run is started
    assert find("[U-FAST] results saved: results/id/r.json") == cb.ROOT / "results/id/r.json"
    assert find("[U-FAST] results saved: /a.json\n[U-FAST] results saved: /b.json\n") == \
        Path("/b.json")
    for text in ("", "[U-FAST] done\n", "results saved: /a.json", "[U-FAST] results saved: "):
        assert find(text) is None


def test_a_ufast_run_that_fails_or_reports_no_result_is_an_error(tmp_path, monkeypatch):
    folders = iter(range(10))

    def run(**kwargs):
        monkeypatch.setattr(cb, "subprocess", SimpleNamespace(run=FakeUfastRun(**kwargs)))
        return cb.run_fills("HVLM", 30, 100, "fifo", 0,
                            results_dir=tmp_path / f"ufast_{next(folders)}")

    with pytest.raises(RuntimeError, match=r"(?s)exit code 3.*STDOUT:.*STDERR:\nit broke"):
        run(returncode=3, stderr="it broke")                # although a result is reported
    with pytest.raises(RuntimeError, match=r"(?s)did not report its result file.*"
                                           r"Idle positioning: circulate.*STDERR:\nnote"):
        run(report=False, stderr="note")
    with pytest.raises(RuntimeError, match="reported a result file that does not exist"):
        run(write=False)
    # only the end of a long output is given
    with pytest.raises(RuntimeError) as error:
        run(returncode=1, stderr="x" * 5000 + "the end")
    assert "the end" in str(error.value) and len(str(error.value)) < 3000
    assert run()["meta"]["simulator"] == "U-FAST"


# ── an existing U-FAST result, found by its settings ─────────────────

DIFFERENT = [{"idle_positioning": "off"}, {"idle_positioning": "on"}, {"dispatcher": "cr"},
             {"num_oht": 50}, {"seed": 1}, {"days": 60}, {"dataset_short": "LVHM"},
             {"congestion_model": "section_local"}, {"machine_selection": "nearest"},
             {"static_warmup_days": 5.0}, {"amhs_settling_days": 2.0},
             # what this script leaves at the default of ufast-run: a result of a sweep in
             # the same results folder is not a result of this comparison
             {"amhs_strategy": "nearest"}, {"alpha": 0.1}, {"load_factor": 1.2},
             {"routing_model": "congestion_aware"}, {"rail_short": "other.rail"},
             {"relocate_move": "off"}, {"handling": "off"},
             {"deadlock_check_interval_s": 0.0},
             {"custom_strategies": {"routing": "my_routing.py"}},
             {"vehicle.source": "vehicle_spec.json + flags"},
             # another spec file can have the same file name: the values are compared
             {"vehicle.max_speed_mm_s": 4000.0}, {"vehicle.load_time_max_s": 30.0},
             {"vehicle": {"source": "vehicle_spec.json"}}]


@pytest.mark.parametrize("change", DIFFERENT, ids=lambda c: "-".join(map(str, *c.items())))
def test_a_result_that_differs_in_one_setting_is_not_taken(change, tmp_path):
    wanted = cb.ufast_settings("HVLM", 30, 100, 0)
    assert set(wanted) == set(cb.UFAST_SETTING_KEYS) | set(cb.UFAST_FIXED_SETTINGS) | {
        "vehicle"}
    assert wanted["vehicle"]["max_speed_mm_s"] == 5000.0 and len(wanted["vehicle"]) == 13
    assert {key.split(".")[0] for key in change} <= set(wanted)
    other = _ufast_file(tmp_path / "newer", mtime=2000, **change)
    assert cb.find_ufast_result([tmp_path], wanted) is None
    match = _ufast_file(tmp_path / "older" / "deep", mtime=1000)
    assert cb.find_ufast_result([tmp_path], wanted) == match
    assert cb.find_ufast_result([tmp_path], {**wanted, **_meta(**change)}) == other
    assert not cb.ufast_meta_matches(_meta(**change), wanted)


def test_the_newest_of_the_results_that_match_is_taken(tmp_path):
    wanted = cb.ufast_settings("HVLM", 30, 100, 0)
    a = _ufast_file(tmp_path / "results" / "run_a", "one.json", mtime=1000)
    b = _ufast_file(tmp_path / "out" / "ufast" / "run_b", "two.json", mtime=2000)
    folders = [tmp_path / "results", tmp_path / "out" / "ufast", tmp_path / "missing"]
    assert cb.find_ufast_result(folders, wanted) == b
    assert cb.find_ufast_result(folders[::-1], wanted) == b
    os.utime(a, (3000, 3000))
    assert cb.find_ufast_result(folders, wanted) == a
    assert cb.find_ufast_result(folders[1:], wanted) == b
    # a folder that is given twice, or lies inside another, changes nothing
    assert cb.find_ufast_result([tmp_path, tmp_path / "results", tmp_path], wanted) == a
    assert cb.find_ufast_result([], wanted) is None
    assert cb.find_ufast_result([str(tmp_path / "missing")], wanted) is None


def test_numbers_are_compared_as_numbers(tmp_path):
    path = _ufast_file(tmp_path, days=30.0, num_oht=100.0, static_warmup_days=0,
                       amhs_settling_days=0)
    assert cb.find_ufast_result([tmp_path], cb.ufast_settings("HVLM", 30, 100, 0)) == path
    wanted = cb.ufast_settings("HVLM", 30, 100, 0, static_warmup_days=2.5)
    assert cb.find_ufast_result([tmp_path], wanted) is None
    assert cb.ufast_meta_matches(_meta(static_warmup_days=2.5), wanted)
    assert not cb.ufast_meta_matches(_meta(static_warmup_days="soon"), wanted)
    assert not cb.ufast_meta_matches(_meta(static_warmup_days=None), wanted)
    assert not cb.ufast_meta_matches(_meta(seed="0", dispatcher=0), {"dispatcher": "0"})


def test_files_that_are_not_results_of_the_runner_are_ignored(tmp_path):
    wanted = cb.ufast_settings("HVLM", 30, 100, 0)
    good = _meta()
    files = {
        "list.json": [{"meta": good}],
        "number.json": 5,
        "no_meta.json": {"production": {}},
        "meta_is_text.json": {"meta": "production"},
        "fromto.json": {"meta": {**good, "mode": "fromto"}},
        "no_mode.json": {"meta": {k: v for k, v in good.items() if k != "mode"}},
        # a setting the file does not have cannot be told to be the same
        "no_idle.json": {"meta": {k: v for k, v in good.items() if k != "idle_positioning"}},
        # a copy written by write_result of this script: it has no _lots.csv
        "u-fast_HVLM_30d_s0_100oht.json": {"meta": {**good, "simulator": "U-FAST"}},
        "pyscfabsim_HVLM_30d_s0.json": {"meta": {"simulator": "PySCFabSim", "days": 30}},
        ".hidden.json": {"meta": good},
        "result.txt": {"meta": good},
    }
    for name, content in files.items():
        (tmp_path / name).write_text(json.dumps(content), encoding="utf-8")
    (tmp_path / "broken.json").write_text('{"meta": {"mode": "production"', encoding="utf-8")
    (tmp_path / "binary.json").write_bytes(b"\xff\xfe\x00{")
    (tmp_path / "empty.json").write_text("", encoding="utf-8")
    (tmp_path / "folder.json").mkdir()
    assert cb.find_ufast_result([tmp_path], wanted) is None
    path = _ufast_file(tmp_path / "folder.json", mtime=1)
    assert cb.find_ufast_result([tmp_path], wanted) == path


def test_loading_an_existing_result(tmp_path, capsys):
    folders = [tmp_path / "results", tmp_path / "out" / "ufast"]
    _ufast_file(folders[0] / "run_a", "one.json", mtime=1000, wall_time_s=1.0)
    _ufast_file(folders[1] / "run_b", "two.json", mtime=2000, wall_time_s=2.0)
    _ufast_file(folders[1] / "run_c", "three.json", mtime=3000, wall_time_s=3.0,
                idle_positioning="off")
    _ufast_file(folders[0] / "run_d", "four.json", mtime=4000, wall_time_s=4.0,
                dispatcher="cr", lots=None)
    result = cb.load_fills("HVLM", 30, 100, 0, warmup_days=1.0, search_dirs=folders)
    assert result["meta"]["wall_time_s"] == 2.0 and result["meta"]["simulator"] == "U-FAST"
    assert result["meta"]["warmup_days"] == 1.0 and result["production"]["completed"] == 3
    assert f"[U-FAST] loading existing result: {folders[1] / 'run_b' / 'two.json'}" in \
        capsys.readouterr().out
    assert cb.load_fills("HVLM", 30, 100, 0, idle="off",
                         search_dirs=folders)["meta"]["wall_time_s"] == 3.0
    # without a _lots.csv the numbers of the file are kept, and a warm-up is not applied
    result = cb.load_fills("HVLM", 30, 100, 0, dispatcher="cr", warmup_days=1.0,
                           search_dirs=folders)
    assert result["meta"]["wall_time_s"] == 4.0 and result["production"]["completed"] == -1
    assert "warning: _lots.csv missing; warm-up not applied" in capsys.readouterr().out
    # the default folders: results/ of the repository and ufast/ of the default --out-dir
    with pytest.raises(FileNotFoundError):
        cb.load_fills("HVLM", 30, 100, 0)
    _ufast_file(tmp_path / "repo_results" / RUN_ID, wall_time_s=5.0, mtime=1000)
    assert cb.load_fills("HVLM", 30, 100, 0)["meta"]["wall_time_s"] == 5.0
    _ufast_file(tmp_path / "default_out" / "ufast" / RUN_ID, wall_time_s=6.0, mtime=2000)
    assert cb.load_fills("HVLM", 30, 100, 0)["meta"]["wall_time_s"] == 6.0


def test_no_existing_result_with_the_settings_is_an_error(tmp_path):
    folders = [tmp_path / "results", tmp_path / "out" / "ufast"]
    _ufast_file(folders[0] / "run_a")
    with pytest.raises(FileNotFoundError) as error:
        cb.load_fills("HVLM", 30, 100, 0, dispatcher="cr", idle="on", congestion="off",
                      machine_selection="nearest", static_warmup_days=5.0,
                      amhs_settling_days=2.0, search_dirs=folders)
    text = str(error.value)
    assert ("No U-FAST result with these settings: dataset_short=HVLM, days=30, num_oht=100, "
            "seed=0, dispatcher=cr, congestion_model=off, machine_selection=nearest, "
            "static_warmup_days=5.0, amhs_settling_days=2.0, idle_positioning=on, "
            "rail_short=SMAT2022.rail, amhs_strategy=fifo, ") in text
    assert text.splitlines()[0].endswith("vehicle=the values of dataset/vehicle_spec.json")
    assert f"searched: {folders[0]}, {folders[1]}\n" in text
    assert "--fills-source run" in text


# ── file names ───────────────────────────────────────────────────────

def test_the_name_of_a_ufast_file_has_the_settings_of_the_run():
    def name(**changes):
        return cb.result_file_name(_meta(simulator="U-FAST", **changes))

    assert name() == "u-fast_HVLM_30d_s0_100oht.json"
    names = {
        name(num_oht=50): "u-fast_HVLM_30d_s0_50oht.json",
        name(num_oht=200): "u-fast_HVLM_30d_s0_200oht.json",
        name(idle_positioning="off"): "u-fast_HVLM_30d_s0_100oht_idleoff.json",
        name(idle_positioning="on"): "u-fast_HVLM_30d_s0_100oht_idleon.json",
        name(dispatcher="cr"): "u-fast_HVLM_30d_s0_100oht_cr.json",
        name(dispatcher="edd"): "u-fast_HVLM_30d_s0_100oht_edd.json",
        name(congestion_model="section_local"): "u-fast_HVLM_30d_s0_100oht_section_local.json",
        name(congestion_model="off"): "u-fast_HVLM_30d_s0_100oht_off.json",
        name(machine_selection="nearest"): "u-fast_HVLM_30d_s0_100oht_nearest.json",
        name(static_warmup_days=5.0): "u-fast_HVLM_30d_s0_100oht_sw5.json",
        name(amhs_settling_days=2.5): "u-fast_HVLM_30d_s0_100oht_as2p5.json",
        name(dataset_short="LVLM", days=365, seed=7): "u-fast_LVLM_365d_s7_100oht.json",
        name(num_oht=50, dispatcher="cr", congestion_model="global_tip", idle_positioning="on",
             machine_selection="nearest", static_warmup_days=50, amhs_settling_days=10):
            "u-fast_HVLM_30d_s0_50oht_cr_global_tip_idleon_nearest_sw50_as10.json",
    }
    assert all(made == expected for made, expected in names.items())
    assert len(names) == 13                               # every name is another one


def test_ufast_results_of_other_settings_are_not_overwritten(tmp_path):
    written = []
    for wall, changes in enumerate([{}, {"num_oht": 50}, {"idle_positioning": "off"},
                                    {"dispatcher": "cr"}, {"congestion_model": "off"}]):
        result = {"meta": _meta(simulator="U-FAST", wall_time_s=wall, **changes)}
        written.append(cb.write_result(result, tmp_path))
    assert len(set(written)) == 5 and all(p.parent == tmp_path for p in written)
    assert [json.loads(p.read_text(encoding="utf-8"))["meta"]["wall_time_s"]
            for p in written] == [0, 1, 2, 3, 4]
    # the same settings again: the same file
    assert cb.write_result({"meta": _meta(simulator="U-FAST")}, str(tmp_path)) == written[0]


def test_the_names_of_baseline_files():
    name = cb.baseline_file_name
    # fifo and l4m: the names the cache has always had
    assert name("PySCFabSim", "HVLM", 30, 0) == "pyscfabsim_HVLM_30d_s0.json"
    assert name("PySCFabSim", "LVHM", 365, 7, "fifo", "l4m") == "pyscfabsim_LVHM_365d_s7.json"
    assert name("LogiFabSim", "HVLM", 30, 0) == "logifabsim_HVLM_30d_s0_none.json"
    assert name("LogiFabSim", "HVLM", 30, 0, cf_name="none") == "logifabsim_HVLM_30d_s0_none.json"
    assert name("LogiFabSim", "HVLM", 30, 0, "fifo", "l4m", "linear") == \
        "logifabsim_HVLM_30d_s0_linear.json"
    # another dispatcher or alg: another name
    assert name("PySCFabSim", "HVLM", 30, 0, "cr") == "pyscfabsim_HVLM_30d_s0_cr.json"
    assert name("PySCFabSim", "HVLM", 30, 0, alg="m4l") == "pyscfabsim_HVLM_30d_s0_m4l.json"
    assert name("PySCFabSim", "HVLM", 30, 0, "cr", "m4l") == "pyscfabsim_HVLM_30d_s0_cr_m4l.json"
    assert name("LogiFabSim", "HVLM", 30, 0, "cr", "m4l", "exp") == \
        "logifabsim_HVLM_30d_s0_exp_cr_m4l.json"
    assert name("LogiFabSim", "HVLM", 30, 0, "cr") == "logifabsim_HVLM_30d_s0_none_cr.json"


@pytest.mark.parametrize("dispatcher, alg", [("fifo", "l4m"), ("cr", "l4m"), ("fifo", "m4l"),
                                             ("cr", "m4l")])
def test_a_baseline_result_is_written_under_the_name_the_cache_looks_for(dispatcher, alg,
                                                                         tmp_path):
    for simulator, cf in (("PySCFabSim", None), ("LogiFabSim", None), ("LogiFabSim", "flat")):
        # the meta as the baselines report it; PySCFabSim reports the long dataset name
        meta = {"simulator": simulator, "dataset": "SMT2020_HVLM", "dataset_short": "HVLM",
                "days": 30, "seed": 0, "dispatcher": dispatcher, "alg": alg}
        if simulator == "LogiFabSim":
            meta["congestion_factor"] = cf
        looked_for = cb.baseline_file_name(simulator, "HVLM", 30, 0, dispatcher, alg,
                                           cf_name=cf or "none")
        assert cb.result_file_name(meta) == looked_for
        assert cb.write_result({"meta": meta}, tmp_path) == tmp_path / looked_for


# ── the baseline cache ───────────────────────────────────────────────

def test_a_baseline_is_run_once_for_each_dispatcher_and_alg(tmp_path, monkeypatch, runners):
    _no_figures(monkeypatch)
    out, cache = tmp_path / "out", tmp_path / "baseline_cache"
    args = ["--datasets", "HVLM", "--simulators", "pysc", "logi", "--logi-cf", "none",
            "linear", "--out-dir", str(out)]
    assert cb.main(args) == 0
    assert runners.calls == [("pysc", "HVLM", "fifo", "l4m"), ("logi", "HVLM", "fifo", "l4m", None),
                             ("logi", "HVLM", "fifo", "l4m", "linear")]
    default = ["logifabsim_HVLM_30d_s0_linear.json", "logifabsim_HVLM_30d_s0_none.json",
               "pyscfabsim_HVLM_30d_s0.json"]
    assert _json_names(cache) == default and _json_names(out) == default
    # the same settings again: nothing runs
    assert cb.main(args) == 0 and len(runners.calls) == 3
    # the cache is found for another warm-up too, which is applied to the cached lots
    assert cb.main(args + ["--warmup-days", "1"]) == 0 and len(runners.calls) == 3
    rows = _summary(out)
    assert {r["completed_total"] for r in rows} == {"3"} and len(rows) == 6
    assert {r["warmup_days"] for r in rows} == {"1.0"}
    # ... and with the warm-up of U-FAST it is static warm-up + settling for the baselines
    assert cb.main(args + ["--static-warmup-days", "5", "--amhs-settling-days", "2"]) == 0
    rows = _summary(out)
    assert len(runners.calls) == 3 and {r["warmup_days"] for r in rows} == {"7.0"}
    # (the two lots that are done after day 7, both of one class)
    assert {r["completed_total"] for r in rows} == {"2"} and len(rows) == 3
    # another dispatcher, another alg: each runs, and is cached under a name of its own
    assert cb.main(args + ["--dispatcher", "cr"]) == 0
    assert runners.calls[3:] == [("pysc", "HVLM", "cr", "l4m"), ("logi", "HVLM", "cr", "l4m", None),
                                 ("logi", "HVLM", "cr", "l4m", "linear")]
    assert cb.main(args + ["--alg", "m4l"]) == 0
    assert cb.main(args + ["--alg", "m4l", "--dispatcher", "cr"]) == 0
    assert (runners.count("pysc"), runners.count("logi")) == (4, 8)
    for more in (["--dispatcher", "cr"], ["--alg", "m4l"], ["--alg", "m4l", "--dispatcher", "cr"],
                 []):
        assert cb.main(args + more) == 0
    assert len(runners.calls) == 12
    assert _json_names(cache) == _json_names(out) == sorted(
        f"{base}{suffix}.json" for suffix in ("", "_cr", "_m4l", "_cr_m4l")
        for base in ("logifabsim_HVLM_30d_s0_linear", "logifabsim_HVLM_30d_s0_none",
                     "pyscfabsim_HVLM_30d_s0"))
    for path in cache.iterdir():
        meta = json.loads(path.read_text(encoding="utf-8"))["meta"]
        assert path.name == cb.result_file_name(meta)
    # other days, another seed and another dataset are other caches as before
    for more in (["--days", "60"], ["--seed", "1"], ["--datasets", "LVHM"]):
        before = len(runners.calls)
        assert cb.main(args[2:] + more + (["--datasets", "HVLM"] if "LVHM" not in more else []))\
            == 0
        assert len(runners.calls) == before + 3
    # a baseline that is run for the first time gets the warm-up of U-FAST as well
    first = ["--datasets", "HVLM", "--simulators", "pysc", "logi", "--out-dir",
             str(tmp_path / "first"), "--days", "90", "--static-warmup-days", "5",
             "--amhs-settling-days", "2"]
    before = len(runners.calls)
    assert cb.main(first) == 0 and len(runners.calls) == before + 2
    rows = _summary(tmp_path / "first")
    assert {r["warmup_days"] for r in rows} == {"7.0"} and len(rows) == 2
    assert {r["completed_total"] for r in rows} == {"2"}


def test_a_cache_written_by_an_earlier_version_is_found(tmp_path, monkeypatch, runners):
    _no_figures(monkeypatch)
    out, cache = tmp_path / "out", tmp_path / "baseline_cache"
    cache.mkdir()
    for name, simulator in (("pyscfabsim_HVLM_30d_s0.json", "PySCFabSim"),
                            ("logifabsim_HVLM_30d_s0_none.json", "LogiFabSim")):
        meta = {"simulator": simulator, "dataset": "HVLM", "dataset_short": "HVLM", "days": 30,
                "dispatcher": "fifo", "seed": 0, "alg": "l4m", "wall_time_s": 44.0,
                "congestion_factor": None, "warmup_days": 0.0}
        (cache / name).write_text(json.dumps({"meta": meta, "lot_rows": _lot_rows(),
                                              "production": {}}), encoding="utf-8")
    args = ["--datasets", "HVLM", "--simulators", "pysc", "logi", "--out-dir", str(out)]
    assert cb.main(args) == 0 and runners.calls == []
    assert {r["wall_time_s"] for r in _summary(out)} == {"44.0"}
    # a cache of that name that was made with another dispatcher is not used: it is
    # replaced by a run with the dispatcher asked for
    path = cache / "pyscfabsim_HVLM_30d_s0.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    old["meta"]["dispatcher"] = "cr"
    path.write_text(json.dumps(old), encoding="utf-8")
    assert cb.main(args) == 0 and runners.calls == [("pysc", "HVLM", "fifo", "l4m")]
    assert json.loads(path.read_text(encoding="utf-8"))["meta"]["dispatcher"] == "fifo"
    assert cb.main(args) == 0 and len(runners.calls) == 1


# ── the command ──────────────────────────────────────────────────────

def test_the_comparison_from_end_to_end(tmp_path, runners, capsys):
    pytest.importorskip("matplotlib")
    out = tmp_path / "out"
    assert cb.main(["--datasets", "HVLM", "LVLM", "--out-dir", str(out), "--oht", "50"]) == 0
    assert [c[:2] for c in runners.calls] == [("pysc", "HVLM"), ("logi", "HVLM"), ("fills", "HVLM"),
                                              ("pysc", "LVLM"), ("logi", "LVLM"), ("fills", "LVLM")]
    # U-FAST is run into ufast/ of the output folder, with the idle mode given
    options = runners.calls[2][4]
    assert options["results_dir"] == out / "ufast" and options["idle"] == "circulate"
    assert (options["congestion"], options["machine_selection"]) == ("queue", "exact")
    rows = _summary(out)
    assert list(rows[0])[:12] == ["simulator", "dataset", "days", "seed", "variant", "num_oht",
                                  "dispatcher", "alg", "idle", "category", "completed_total",
                                  "throughput"]
    assert sorted({(r["simulator"], r["dataset"], r["variant"]) for r in rows}) == [
        ("LogiFabSim", "HVLM", "none"), ("LogiFabSim", "LVLM", "none"),
        ("PySCFabSim", "HVLM", "none"), ("PySCFabSim", "LVLM", "none"),
        ("U-FAST", "HVLM", "queue"), ("U-FAST", "LVLM", "queue")]
    assert len(rows) == 18
    regular = [r for r in rows if r["category"] == "Regular"]
    assert {(r["throughput"], r["avg_cycle_days"], r["on_time_pct"]) for r in regular} == {
        ("2", "15.0", "50.0")}
    assert _json_names(out) == [
        "logifabsim_HVLM_30d_s0_none.json", "logifabsim_LVLM_30d_s0_none.json",
        "pyscfabsim_HVLM_30d_s0.json", "pyscfabsim_LVLM_30d_s0.json",
        "u-fast_HVLM_30d_s0_50oht.json", "u-fast_LVLM_30d_s0_50oht.json"]
    assert sorted(p.name for p in (out / "graphs").iterdir()) == [
        "hvlm_baseline_comparison.png", "lvlm_baseline_comparison.png"]
    assert sorted(p.name for p in out.iterdir()) == sorted(
        _json_names(out) + ["graphs", "summary_by_category.csv"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["baseline_cache", "out"]
    text = capsys.readouterr().out
    assert f"  {out / 'summary_by_category.csv'}\n" in text
    assert f"  {out / 'graphs' / 'hvlm_baseline_comparison.png'}\n" in text
    # the files of the folder again, without a run (in the order of their names)
    assert cb.main(["--summarize-only", "--out-dir", str(out)]) == 0 and len(runners.calls) == 6
    again = _summary(out)
    assert again != rows and sorted(map(str, again)) == sorted(map(str, rows))


def test_the_command_runs_ufast_and_keeps_every_result(tmp_path, monkeypatch, capsys):
    _no_figures(monkeypatch)
    fake = FakeUfastRun()
    monkeypatch.setattr(cb, "subprocess", SimpleNamespace(run=fake))
    out = tmp_path / "out"
    args = ["--datasets", "HVLM", "--simulators", "fills", "--out-dir", str(out)]
    for more in ([], ["--oht", "50"], ["--ufast-idle", "off"], ["--ufast-idle", "on"],
                 ["--dispatcher", "cr"], ["--ufast-congestion", "section_local"],
                 ["--machine-selection", "nearest", "--static-warmup-days", "5",
                  "--amhs-settling-days", "2"]):
        assert cb.main(args + more) == 0
    assert [_option(c.cmd, "--idle") for c in fake.calls] == [
        "circulate", "circulate", "off", "on", "circulate", "circulate", "circulate"]
    assert {_option(c.cmd, "--results-dir") for c in fake.calls} == {str(out / "ufast")}
    assert [_option(c.cmd, "--oht") for c in fake.calls] == ["100", "50"] + ["100"] * 5
    assert _json_names(out) == [
        "u-fast_HVLM_30d_s0_100oht.json", "u-fast_HVLM_30d_s0_100oht_cr.json",
        "u-fast_HVLM_30d_s0_100oht_idleoff.json", "u-fast_HVLM_30d_s0_100oht_idleon.json",
        "u-fast_HVLM_30d_s0_100oht_nearest_sw5_as2.json",
        "u-fast_HVLM_30d_s0_100oht_section_local.json", "u-fast_HVLM_30d_s0_50oht.json"]
    # the warm-up of the last call is static warm-up + settling
    rows = _summary(out)
    assert {r["warmup_days"] for r in rows} == {"7.0"} and {r["simulator"] for r in rows} == {
        "U-FAST"}
    assert not (tmp_path / "baseline_cache").exists()
    # the files of the output folder, not the run folders below ufast/, are summarised
    assert cb.main(["--summarize-only", "--out-dir", str(out)]) == 0
    # (three lot classes each; in the run with the warm-up of 7 days only one is left)
    assert len(_summary(out)) == 6 * 3 + 1 and len(fake.calls) == 7
    capsys.readouterr()
    # ... and the table and the legend tell the results of the calls apart
    rows = _summary(out)
    assert {(r["num_oht"], r["dispatcher"], r["idle"], r["variant"]) for r in rows} == {
        ("100", "fifo", "circulate", "queue"), ("50", "fifo", "circulate", "queue"),
        ("100", "fifo", "off", "queue"), ("100", "fifo", "on", "queue"),
        ("100", "cr", "circulate", "queue"), ("100", "fifo", "circulate", "section_local")}
    labels = cb.series_labels(cb.load_existing_results(out))
    assert len(set(labels)) == 7 and all(label.startswith("U-FAST (") for label in labels)
    assert "U-FAST (50 OHTs, fifo, queue, circulate, exact, s0, 30d)" in labels
    one_each = [{"meta": {"simulator": "PySCFabSim", "seed": 0, "days": 30}},
                {"meta": {"simulator": "LogiFabSim", "seed": 0, "days": 30}},
                {"meta": _meta(simulator="U-FAST")}]
    assert cb.series_labels(one_each) == ["PySCFabSim", "LogiFabSim:none", "U-FAST"]
    assert cb.series_labels(one_each + [{"meta": {
        "simulator": "PySCFabSim", "seed": 1, "days": 30, "dispatcher": "cr", "alg": "l4m"}}])[
        ::3] == ["PySCFabSim (s0, 30d)", "PySCFabSim (cr, l4m, s1, 30d)"]
    # the warm-up is named too, and two results with one description are numbered
    same = "U-FAST (100 OHTs, fifo, queue, circulate, exact, s0, 30d"
    assert cb.series_labels([{"meta": _meta(simulator="U-FAST", **more)} for more in (
        {}, {"static_warmup_days": 0.25}, {"amhs_settling_days": 2.0},
        {"static_warmup_days": 5.0, "amhs_settling_days": 2.0}, {"wall_time_s": 99.0},
        {"wall_time_s": 98.0})]) == [
        same + ") #1", same + ", static warm-up 0.25 d)", same + ", settling 2 d)",
        same + ", static warm-up 5 d, settling 2 d)", same + ") #2", same + ") #3"]

    # --fills-source load: no run; the result is found by its settings in ufast/
    monkeypatch.setattr(cb, "subprocess", SimpleNamespace(run=_no_subprocess))
    for more, run in ((["--oht", "50"], 2), (["--ufast-idle", "on"], 4),
                      (["--dispatcher", "cr"], 5), ([], 1),
                      (["--ufast-congestion", "section_local"], 6),
                      (["--machine-selection", "nearest", "--static-warmup-days", "5",
                        "--amhs-settling-days", "2"], 7)):
        assert cb.main(args + ["--fills-source", "load"] + more) == 0
        loaded = out / "ufast" / f"run_{run}" / f"named_by_the_runner_{run}.json"
        assert f"[U-FAST] loading existing result: {loaded}\n" in capsys.readouterr().out
        # the lots of the loaded run are counted from the end of its warm-up
        assert {r["warmup_days"] for r in _summary(out)} == {"7.0" if run == 7 else "0.0"}
        assert len(_summary(out)) == (1 if run == 7 else 3)
    for more in (["--machine-selection", "nearest"], ["--static-warmup-days", "5"],
                 ["--ufast-congestion", "off"]):           # no run was made with these alone
        with pytest.raises(FileNotFoundError):
            cb.main(args + ["--fills-source", "load"] + more)
    # a run of another experiment in the same folder (a sweep with another load) is not taken
    _ufast_file(out / "ufast" / "run_of_a_sweep", mtime=4102444700, load_factor=1.2)
    assert cb.main(args + ["--fills-source", "load"]) == 0
    assert "run_1/named_by_the_runner_1.json" in capsys.readouterr().out
    # ... or in results/ of the repository, when that one is newer
    newer = _ufast_file(tmp_path / "repo_results" / RUN_ID, mtime=4102444800, wall_time_s=8.0)
    assert cb.main(args + ["--fills-source", "load"]) == 0
    assert f"loading existing result: {newer}\n" in capsys.readouterr().out
    assert {r["wall_time_s"] for r in _summary(out)} == {"8.0"}
    with pytest.raises(FileNotFoundError, match="num_oht=75.*idle_positioning=off"):
        cb.main(args + ["--fills-source", "load", "--oht", "75", "--ufast-idle", "off"])


def test_the_options(capsys):
    a = cb.build_parser().parse_args([])
    assert a.ufast_idle == "circulate"
    assert (a.days, a.datasets, a.seed, a.dispatcher, a.alg, a.oht) == (
        30, ["HVLM", "LVHM", "LVLM"], 0, "fifo", "l4m", 100)
    assert (a.simulators, a.logi_cf, a.fills_source, a.ufast_congestion) == (
        ["pysc", "logi", "fills"], ["none"], "run", "queue")
    assert a.out_dir == str(cb.OUT_DIR) and not a.summarize_only
    assert not hasattr(a, "mode") and not hasattr(a, "oht_list")
    assert [cb.build_parser().parse_args(["--ufast-idle", mode]).ufast_idle
            for mode in ("off", "on", "circulate")] == ["off", "on", "circulate"]
    # the sweep is gone, with its options
    for gone in (["--mode", "sweep"], ["--mode", "compare"], ["--oht-list", "20", "50"],
                 ["--ufast-idle", "park"]):
        with pytest.raises(SystemExit) as stop:
            cb.main(gone)
        assert stop.value.code == 2
        error = capsys.readouterr().err
        assert ("invalid choice: 'park'" if gone[1] == "park" else
                f"unrecognized arguments: {' '.join(gone)}") in error
    for name in ("run_oht_sweep", "_write_sweep_csv", "make_sweep_graphs", "_overall_avg",
                 "_overall_throughput", "_fills_result_path"):
        assert not hasattr(cb, name)
    with pytest.raises(SystemExit) as stop:
        cb.main(["--help"])
    assert stop.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "--ufast-idle {off,on,circulate}" in text and "scripts/run_sweep.py" in text
    assert "[--mode" not in text and "--oht-list" not in text
    assert "scripts/run_sweep.py" in cb.__doc__


def test_what_other_scripts_import_is_unchanged():
    assert str(inspect.signature(cb.run_pysc)) == (
        "(dataset: 'str', days: 'int', dispatcher: 'str', seed: 'int', alg: 'str', "
        "python: 'str | None' = None, warmup_days: 'float' = 0.0) -> 'dict[str, Any]'")
    assert list(inspect.signature(cb.run_logi).parameters) == [
        "dataset", "days", "dispatcher", "seed", "alg", "cf", "cf_max", "max_transport_load",
        "python", "warmup_days"]
    defaults = {name: p.default for name, p in inspect.signature(cb.run_logi).parameters.items()
                if p.default is not inspect.Parameter.empty}
    assert defaults == {"python": None, "warmup_days": 0.0}
    assert str(inspect.signature(cb._aggregate_lots)) == (
        "(rows: 'dict[str, dict[str, Any]]', warmup_days: 'float' = 0.0) -> 'dict[str, Any]'")
    assert isinstance(cb.PYSC_DIR, Path) and isinstance(cb.LOGI_DIR, Path)
    assert inspect.signature(cb.main).parameters["argv"].default is None
    # the KPIs of the made-up lots: the lot completed on the first day is left out by a warm-up
    whole, late = cb._aggregate_lots(_lot_rows()), cb._aggregate_lots(_lot_rows(), 1.0)
    assert (whole["completed"], late["completed"]) == (4, 3)
    assert whole["by_category"]["Regular"] == late["by_category"]["Regular"] == {
        "throughput": 2, "avg_cycle_days": 15.0, "median_cycle_days": 15.0, "on_time_count": 1,
        "on_time_pct": 50.0, "avg_tardiness_s": 43200.0, "avg_waiting_s": 129600.0,
        "avg_processing_s": 43200.0, "avg_transport_s": 5400.0}
    assert sorted(whole["by_category"]) == ["Hot", "Regular", "SuperHot"]
    assert sorted(late["by_category"]) == ["Regular", "SuperHot"]


def test_a_legend_that_names_settings_is_below_the_panels(tmp_path, monkeypatch):
    """Entries with settings are wider than a panel: the legend is not drawn over one."""
    pytest.importorskip("matplotlib")
    import matplotlib.pyplot as plt
    figures = []
    monkeypatch.setattr(plt, "close", figures.append)
    production = cb._aggregate_lots(_lot_rows(), 0.0)

    def result(**changes):
        return {"meta": _meta(simulator="U-FAST", **changes), "production": production}

    cb.make_graphs([result(), result(static_warmup_days=5.0, amhs_settling_days=2.0)], tmp_path)
    cb.make_graphs([result()], tmp_path / "one")
    two, one = figures
    assert (tmp_path / "graphs" / "hvlm_baseline_comparison.png").exists()
    (legend,) = two.legends
    assert [text.get_text() for text in legend.get_texts()] == cb.series_labels(
        [result(), result(static_warmup_days=5.0, amhs_settling_days=2.0)])
    two.canvas.draw()
    box = legend.get_window_extent()
    for ax in two.axes:
        assert ax.get_legend() is None
        assert box.y1 <= ax.get_window_extent().y0        # below every panel
    assert one.legends == [] and one.axes[-1].get_legend() is not None
