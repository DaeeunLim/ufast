"""--results-dir: a run writes its folder <run_id>/ in the folder asked for."""
import contextlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import ufast.cosim.results as results_module  # noqa: E402
from ufast.cosim import run as run_module  # noqa: E402
from ufast.cosim import run_fromto as fromto_module  # noqa: E402
from ufast.cosim import run_legacy as legacy_module  # noqa: E402
from ufast.cosim.aggregate import load_runs  # noqa: E402
from ufast.cosim.results import resolve_results_dir  # noqa: E402

RAIL = str(REPO / "dataset" / "case1.rail")
DEMAND = str(REPO / "dataset" / "case1_Fromto.dat")
HVLM = str(REPO / "dataset" / "HVLM")
SMAT = str(REPO / "dataset" / "SMAT2022.rail")
MODULES = (results_module, fromto_module, legacy_module)


@pytest.fixture
def default_dir(tmp_path, monkeypatch):
    """The folder the runs use when none is asked for; it must stay unused."""
    folder = tmp_path / "default"
    for module in MODULES:
        monkeypatch.setattr(module, "DEFAULT_RESULTS_DIR", str(folder))
    return folder


def _quiet(call, *args, **kw):
    with contextlib.redirect_stdout(io.StringIO()):
        return call(*args, **kw)


def _fromto(**kw):
    return _quiet(fromto_module.run_fromto, RAIL, DEMAND,
                  **{"num_oht": 30, "sim_duration_s": 900.0, "verbose": False, **kw})


def _files(folder):
    """{run folder: sorted file names} below a results folder."""
    return {run.name: sorted(p.name for p in run.iterdir()) for run in Path(folder).iterdir()}


def test_the_folder_asked_for_or_else_the_default(tmp_path, monkeypatch):
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", "the/default")
    assert resolve_results_dir() == "the/default"
    assert resolve_results_dir(None, "of/the/runner") == "of/the/runner"
    assert resolve_results_dir("asked/for", "of/the/runner") == "asked/for"
    assert resolve_results_dir(tmp_path / "x") == str(tmp_path / "x")      # a Path is taken too
    assert not (tmp_path / "x").exists()                                  # nothing is made here
    a_file = tmp_path / "a_file"
    a_file.write_text("")
    for bad in ("", "  ", a_file):
        with pytest.raises(ValueError):
            resolve_results_dir(bad)
    with pytest.raises(ValueError):
        resolve_results_dir(None, str(a_file))


def test_a_folder_that_cannot_be_made_or_written_is_refused_before_the_run(tmp_path,
                                                                           default_dir):
    a_file = tmp_path / "a_file"
    a_file.write_text("kept")
    below_a_file = a_file / "sub" / "deeper"
    with pytest.raises(ValueError, match="cannot be made: .*a_file is not a folder"):
        resolve_results_dir(below_a_file)
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        if os.access(locked, os.W_OK):                 # e.g. run as root: nothing to refuse
            pytest.skip("this user may write to a read-only folder")
        with pytest.raises(ValueError, match="cannot be written to"):
            resolve_results_dir(locked)
        with pytest.raises(ValueError, match="cannot be made: no permission to write to"):
            resolve_results_dir(locked / "new" / "deeper")
        # the runners refuse it before they simulate
        for bad in (below_a_file, locked / "new"):
            with pytest.raises(ValueError, match="cannot be made"):
                _fromto(results_dir=str(bad))
            with pytest.raises(ValueError, match="cannot be made"):
                _quiet(run_module.run_ufast, HVLM, SMAT, days=0.02, num_oht=100,
                       results_dir=str(bad))
            with pytest.raises(ValueError, match="cannot be made"):
                _quiet(legacy_module.run_legacy_fromto, RAIL, DEMAND, num_oht=5,
                       sim_duration_s=60.0, verbose=False, results_dir=str(bad))
    finally:
        locked.chmod(0o755)
    assert a_file.read_text() == "kept" and list(locked.iterdir()) == []
    assert not default_dir.exists()
    assert resolve_results_dir(tmp_path / "new" / "deeper") == str(tmp_path / "new" / "deeper")


def test_a_logistics_run_writes_everything_in_the_folder_asked_for(tmp_path, default_dir):
    asked = tmp_path / "experiments" / "fleet"             # made with its parents
    run = _fromto(results_dir=str(asked), event_log=True)
    (run_id,) = [p.name for p in asked.iterdir()]
    result = Path(run["result_path"])
    assert result.parent == asked / run_id
    assert Path(run["event_log_path"]).parent == asked / run_id
    meta = json.loads(result.read_text(encoding="utf-8"))["meta"]
    # the folder is where the run is, not a setting of it: runs of the same settings in
    # different folders are still one condition for ufast-aggregate
    assert meta["run_id"] == run_id and not [k for k in meta if "results" in k]
    assert not list((asked / run_id).glob("*.partial*"))
    assert not default_dir.exists()
    # a second run of the same settings gets a run folder of its own in the same folder
    again = _fromto(results_dir=str(asked))
    assert len(_files(asked)) == 2 and Path(again["result_path"]).parent.parent == asked
    assert [r["meta"]["seed"] for r in _quiet(load_runs, [str(asked)])] == [0, 0]
    assert not default_dir.exists()


def test_without_the_option_the_default_folder_is_used(default_dir):
    run = _fromto()
    assert Path(run["result_path"]).parent.parent == default_dir


def test_a_run_that_is_refused_makes_no_folder(tmp_path, default_dir):
    asked = tmp_path / "asked"
    with pytest.raises(ValueError):
        _fromto(results_dir=str(asked), deadlock_check_interval_s=0.5)
    a_file = tmp_path / "a_file"
    a_file.write_text("kept")
    with pytest.raises(ValueError, match="not a folder"):
        _fromto(results_dir=str(a_file))
    with pytest.raises(ValueError, match="not a folder"):
        _quiet(run_module.run_ufast, HVLM, SMAT, days=0.02, num_oht=100, results_dir=str(a_file))
    with pytest.raises(ValueError, match="not a folder"):
        _quiet(legacy_module.run_legacy_fromto, RAIL, DEMAND, num_oht=5, sim_duration_s=60.0,
               verbose=False, results_dir=str(a_file))
    assert not asked.exists() and not default_dir.exists() and a_file.read_text() == "kept"


@pytest.mark.parametrize("event_log", [False, True])
def test_a_co_simulation_writes_in_the_folder_asked_for(tmp_path, default_dir, event_log):
    asked = tmp_path / "cosim"
    _quiet(run_module.run_ufast, HVLM, SMAT, days=0.02, num_oht=100, event_log=event_log,
           results_dir=str(asked))
    ((run_id, names),) = _files(asked).items()
    assert sum(n.endswith("_events.csv") for n in names) == int(event_log)
    (result,) = [n for n in names if n.endswith(".json")]
    meta = json.loads((asked / run_id / result).read_text(encoding="utf-8"))["meta"]
    assert meta["run_id"] == run_id and not [k for k in meta if "results" in k]
    assert not default_dir.exists()


def test_the_legacy_engine_writes_in_the_folder_asked_for(tmp_path, default_dir):
    asked = tmp_path / "legacy"
    run = _quiet(legacy_module.run_legacy_fromto, RAIL, DEMAND, num_oht=5, sim_duration_s=120.0,
                 seed=0, verbose=False, viz=True, results_dir=str(asked))
    ((run_id, names),) = _files(asked).items()
    assert Path(run["result_path"]).parent == asked / run_id
    assert sum("trajector" in n for n in names) == 1           # the trajectory file too
    assert not default_dir.exists()


@pytest.mark.parametrize("runner", ["co-simulation", "logistics only"])
def test_the_trajectory_file_of_a_run_is_in_its_folder_whatever_the_folder_is_called(
        runner, tmp_path, default_dir, monkeypatch):
    """The viewer is replaced: only the file written for it is looked at."""
    import types
    viewer = types.ModuleType("ufast.viz.rerun_replay")
    viewer.show_run = lambda *args, **kw: None
    monkeypatch.setitem(sys.modules, "ufast.viz.rerun_replay", viewer)
    asked = tmp_path / "exp.json.d"
    if runner == "co-simulation":
        _instance, _amhs, trajectory = _quiet(
            run_module.run_ufast, HVLM, SMAT, days=0.02, num_oht=100, viz=True,
            results_dir=str(asked))
        ((run_id, names),) = _files(asked).items()
        (result,) = [n for n in names if n.endswith(".json") and "_trajectories" not in n]
    else:
        run = _fromto(results_dir=str(asked), num_oht=5, sim_duration_s=120.0, viz=True)
        trajectory, result = run["trajectory_path"], Path(run["result_path"]).name
        ((run_id, names),) = _files(asked).items()
    assert Path(trajectory).parent == asked / run_id and Path(trajectory).name in names
    assert Path(trajectory).name == result[:-len(".json")] + "_trajectories.json"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["exp.json.d"]


def _command(module, monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["prog", *argv])
    return _quiet(module.main)


def test_the_option_of_the_commands(tmp_path, default_dir, monkeypatch, capsys):
    short = ("--oht", "5", "--duration", "120")
    # a relative name is taken from the folder the command is run in
    monkeypatch.chdir(tmp_path)
    _command(fromto_module, monkeypatch, RAIL, DEMAND, *short, "--results-dir", "runs/a")
    _command(fromto_module, monkeypatch, RAIL, DEMAND, *short, "--results-dir", "runs/a",
             "--engine", "legacy")
    assert len(_files(tmp_path / "runs" / "a")) == 2
    _command(run_module, monkeypatch, HVLM, SMAT, "--days", "0", "--oht", "5",
             "--results-dir", str(tmp_path / "runs" / "b"))
    assert len(_files(tmp_path / "runs" / "b")) == 1
    assert not default_dir.exists()
    # no option: the default folder
    _command(fromto_module, monkeypatch, RAIL, DEMAND, *short)
    assert len(_files(default_dir)) == 1
    # a name that cannot be a folder is refused when the command is read
    (tmp_path / "a_file").write_text("")
    for module in (fromto_module, run_module):
        for bad in ("a_file", ""):
            with pytest.raises(SystemExit) as stop:
                _command(module, monkeypatch, "--results-dir", bad)
            assert stop.value.code == 2
    assert "--results-dir" in capsys.readouterr().err
    assert len(_files(default_dir)) == 1


def test_the_help_text_names_the_option():
    for module in (fromto_module, run_module):
        text = module._build_arg_parser().format_help()
        assert "--results-dir DIR" in text
