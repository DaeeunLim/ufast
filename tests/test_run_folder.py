"""Every run gets a results folder of its own, also when runs start at the same moment."""
import contextlib
import io
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tests"))

import ufast.cosim.results as results_module  # noqa: E402
from test_event_log import _cosim  # noqa: E402
from ufast.cosim import run as run_module  # noqa: E402
from ufast.cosim import run_fromto as fromto_module  # noqa: E402
from ufast.cosim import run_legacy as legacy_module  # noqa: E402
from ufast.cosim.results import claim_result_run_id, new_result_run_id  # noqa: E402

RAIL = str(REPO / "dataset" / "case1.rail")
DEMAND = str(REPO / "dataset" / "case1_Fromto.dat")
STAMP = "2026-01-02_03-04-05_678901"


def test_a_run_id_is_claimed_by_making_its_folder(tmp_path):
    root = tmp_path / "results" / "below"                 # made if it is not there
    assert claim_result_run_id(str(root), STAMP) == STAMP
    assert [p.name for p in root.iterdir()] == [STAMP] and (root / STAMP).is_dir()
    # the folder is taken: the next runs of that moment get a number
    assert claim_result_run_id(str(root), STAMP) == STAMP + "_2"
    assert claim_result_run_id(str(root), STAMP) == STAMP + "_3"
    (root / (STAMP + "_4")).write_text("a file of that name", encoding="utf-8")
    assert claim_result_run_id(str(root), STAMP) == STAMP + "_5"
    assert sorted(p.name for p in root.iterdir()) == [
        STAMP, STAMP + "_2", STAMP + "_3", STAMP + "_4", STAMP + "_5"]
    assert all(not any((root / name).iterdir()) for name in (STAMP, STAMP + "_2", STAMP + "_5"))
    # a folder that is there already is never handed out, even if it is empty
    (root / "other").mkdir()
    assert claim_result_run_id(str(root), "other") == "other_2"
    # without a stamp: the time now, as new_result_run_id() gives it
    now = claim_result_run_id(str(root))
    assert re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_\d{6}", now) and (root / now).is_dir()
    assert re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_\d{6}", new_result_run_id())
    # a results folder that cannot be made is an error
    with pytest.raises(OSError):
        claim_result_run_id(str(root / STAMP / "x" / ("y" * 300)), STAMP)


def test_a_folder_that_cannot_be_made_is_an_error_not_an_endless_search(tmp_path, monkeypatch):
    tried = []

    def denied(path, *args, **kwargs):
        tried.append(path)
        if len(tried) > 5:
            raise RuntimeError("the search goes on")
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(results_module.os, "mkdir", denied)
    with pytest.raises(PermissionError):
        claim_result_run_id(str(tmp_path), STAMP)
    assert tried[-1] == str(tmp_path / STAMP) and len(tried) <= 2     # no _2 was tried


def test_threads_that_start_together_get_folders_of_their_own(tmp_path):
    start, claimed = threading.Barrier(16), []

    def claim():
        start.wait()
        for n in range(20):
            claimed.append(claim_result_run_id(str(tmp_path), f"moment{n}"))

    threads = [threading.Thread(target=claim) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == len(set(claimed)) == 320
    assert sorted(claimed) == sorted(p.name for p in tmp_path.iterdir())
    for n in range(20):
        assert {c for c in claimed if c.split("_")[0] == f"moment{n}"} == {
            f"moment{n}", *(f"moment{n}_{k}" for k in range(2, 17))}


CLAIM = """
import sys, time
sys.path.insert(0, sys.argv[1])
from ufast.cosim.results import claim_result_run_id
while time.time() < float(sys.argv[3]):         # every process starts at the same moment
    pass
print(" ".join(claim_result_run_id(sys.argv[2], "moment%d" % n) for n in range(40)))
"""


def test_processes_that_start_together_get_folders_of_their_own(tmp_path):
    import time
    go = time.time() + 1.5
    workers = [subprocess.Popen([sys.executable, "-c", CLAIM, str(REPO / "src"), str(tmp_path),
                                 repr(go)], stdout=subprocess.PIPE, text=True)
               for _ in range(6)]
    claimed = [name for w in workers for name in w.communicate(timeout=60)[0].split()]
    assert all(w.returncode == 0 for w in workers)
    assert len(claimed) == len(set(claimed)) == 240
    assert sorted(claimed) == sorted(p.name for p in tmp_path.iterdir())
    for n in range(40):
        assert {c for c in claimed if c.split("_")[0] == f"moment{n}"} == {
            f"moment{n}", *(f"moment{n}_{k}" for k in range(2, 7))}


MODULES = (results_module, run_module, fromto_module, legacy_module)


def _same_moment(monkeypatch):
    """Every run from now on starts at the same microsecond."""
    for module in MODULES:
        monkeypatch.setattr(module, "new_result_run_id", lambda: STAMP)


def _logs_opened(monkeypatch):
    """The run ids under which event logs are opened from now on, in order."""
    opened = []
    for module in (run_module, fromto_module):
        real = module.open_event_log

        def spy(results_dir, run_id, *args, _real=real, **kwargs):
            opened.append((Path(results_dir).name, run_id))
            return _real(results_dir, run_id, *args, **kwargs)

        monkeypatch.setattr(module, "open_event_log", spy)
    return opened


def _fromto(folder, monkeypatch, **kw):
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(folder))
    monkeypatch.setattr(fromto_module, "DEFAULT_RESULTS_DIR", str(folder))
    with contextlib.redirect_stdout(io.StringIO()):
        return fromto_module.run_fromto(RAIL, DEMAND, **{"num_oht": 30, "sim_duration_s": 900.0,
                                                         "verbose": False, **kw})


def _meta(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["meta"]


def test_logistics_runs_of_the_same_moment_do_not_share_a_folder(tmp_path, monkeypatch):
    _same_moment(monkeypatch)
    opened = _logs_opened(monkeypatch)
    runs = [_fromto(tmp_path, monkeypatch, seed=0, event_log=True),
            _fromto(tmp_path, monkeypatch, seed=0, event_log=True),      # the very same run
            _fromto(tmp_path, monkeypatch, seed=1)]
    names = [STAMP, STAMP + "_2", STAMP + "_3"]
    assert sorted(p.name for p in tmp_path.iterdir()) == names
    # every event log is written in the folder of its own run from the start, never in
    # the folder that bears the bare time
    assert opened == [(tmp_path.name, STAMP), (tmp_path.name, STAMP + "_2")]
    for run, name in zip(runs, names):
        folder = tmp_path / name
        assert Path(run["result_path"]).parent == folder
        assert _meta(run["result_path"])["run_id"] == name
        assert not list(folder.glob("*.partial*"))
    # the two runs with an event log each have their own, whole and the same
    logs = [Path(run["event_log_path"]) for run in runs[:2]]
    assert [log.parent.name for log in logs] == names[:2]
    assert logs[0].read_bytes() == logs[1].read_bytes() and len(logs[0].read_bytes()) > 1000
    assert runs[2]["event_log_path"] == "" and not list((tmp_path / names[2]).glob("*_events.csv"))


def test_the_folder_bears_the_start_time_and_is_made_when_first_used(tmp_path, monkeypatch):
    from ufast.cosim.heap_instance import HeapInstance
    pop = HeapInstance.pop_until
    state = {"simulated": False, "folders": None}

    def spy(self, until):
        folder = state["results"]
        state["folders"] = sorted(p.name for p in folder.iterdir()) if folder.exists() else []
        state["simulated"] = True
        return pop(self, until)

    monkeypatch.setattr(HeapInstance, "pop_until", spy)
    for module in (results_module, fromto_module):
        monkeypatch.setattr(module, "new_result_run_id",
                            lambda: "end" if state["simulated"] else "start")

    def run(name, **kw):
        state.update(simulated=False, folders=None, results=tmp_path / name)
        return _fromto(tmp_path / name, monkeypatch, **kw)

    # named by the time the run began; without an event log no folder while the run goes on
    plain = run("plain")
    assert _meta(plain["result_path"])["run_id"] == "start" and state["folders"] == []
    assert [p.name for p in (tmp_path / "plain").iterdir()] == ["start"]
    # with an event log the folder is there from the start of the simulation
    logged = run("log", event_log=True)
    assert _meta(logged["result_path"])["run_id"] == "start" and state["folders"] == ["start"]
    # a run that is refused for its arguments leaves no folder behind
    with pytest.raises(ValueError):
        run("refused", deadlock_check_interval_s=0.5)
    with pytest.raises(ValueError):
        run("refused", event_log=True, event_log_window=(5, 1))
    assert not (tmp_path / "refused").exists() and not state["simulated"]


def test_co_simulations_of_the_same_moment_do_not_share_a_folder(tmp_path, monkeypatch):
    _same_moment(monkeypatch)
    opened = _logs_opened(monkeypatch)
    first = _cosim(tmp_path, days=0.02, event_log=True)
    assert first.result["meta"]["run_id"] == STAMP

    # _cosim reads the first folder it finds: look at the folders themselves from here on
    def again(**kw):
        before = {p.name for p in tmp_path.iterdir()}
        with contextlib.redirect_stdout(io.StringIO()):
            monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(tmp_path))
            run_module.run_ufast(str(REPO / "dataset" / "HVLM"),
                                 str(REPO / "dataset" / "SMAT2022.rail"),
                                 days=0.02, num_oht=100, **kw)
        (new,) = {p.name for p in tmp_path.iterdir()} - before
        return tmp_path / new

    second, third = again(event_log=True), again()
    assert (second.name, third.name) == (STAMP + "_2", STAMP + "_3")
    assert opened == [(tmp_path.name, STAMP), (tmp_path.name, STAMP + "_2")]
    for folder in (tmp_path / STAMP, second, third):
        (result,) = [p for p in folder.glob("*.json")]
        assert _meta(result)["run_id"] == folder.name
        assert not list(folder.glob("*.partial*"))
    (log_1,), (log_2,) = (list(f.glob("*_events.csv")) for f in (tmp_path / STAMP, second))
    assert log_1.read_bytes() == log_2.read_bytes() and not list(third.glob("*_events.csv"))


def test_the_legacy_engine_claims_its_folder_too(tmp_path, monkeypatch):
    _same_moment(monkeypatch)
    monkeypatch.setattr(legacy_module, "DEFAULT_RESULTS_DIR", str(tmp_path))
    runs = []
    for viz in (False, True):
        with contextlib.redirect_stdout(io.StringIO()):
            runs.append(legacy_module.run_legacy_fromto(
                RAIL, DEMAND, num_oht=5, sim_duration_s=120.0, seed=0, verbose=False, viz=viz))
    assert sorted(p.name for p in tmp_path.iterdir()) == [STAMP, STAMP + "_2"]
    assert [Path(r["result_path"]).parent.name for r in runs] == [STAMP, STAMP + "_2"]
    assert [r["run_id"] for r in runs] == [STAMP, STAMP + "_2"]
    assert [_meta(r["result_path"])["run_id"] for r in runs] == [STAMP, STAMP + "_2"]
    # the trajectory file of the second run is in its own folder, not in the first one
    files = [list((tmp_path / name).glob("*trajector*")) for name in (STAMP, STAMP + "_2")]
    assert [len(found) for found in files] == [0, 1]


def _clock(monkeypatch):
    """The time is 'start' the first time a run asks for it and 'later' from then on."""
    asked = []

    def now():
        asked.append(1)
        return "start" if len(asked) == 1 else "later"

    for module in MODULES:
        monkeypatch.setattr(module, "new_result_run_id", now)
    return asked


def _cosim_run(folder, monkeypatch, **kw):
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(folder))
    with contextlib.redirect_stdout(io.StringIO()):
        run_module.run_ufast(str(REPO / "dataset" / "HVLM"),
                             str(REPO / "dataset" / "SMAT2022.rail"),
                             **{"days": 0.02, "num_oht": 100, **kw})


@pytest.mark.parametrize("event_log", [False, True])
def test_the_folder_of_a_co_simulation_bears_its_start_time(tmp_path, monkeypatch, event_log):
    from ufast.cosim.instance import UFastInstance
    step = UFastInstance.next_decision_point
    during = []

    def spy(self):
        if not during:                     # the folders there are when the loop begins
            during.append(sorted(p.name for p in tmp_path.iterdir()) if tmp_path.exists() else [])
        return step(self)

    monkeypatch.setattr(UFastInstance, "next_decision_point", spy)
    asked = _clock(monkeypatch)
    _cosim_run(tmp_path, monkeypatch, event_log=event_log)
    # made at the start with an event log, else only when the result is saved
    assert during == [["start"] if event_log else []]
    assert [p.name for p in tmp_path.iterdir()] == ["start"] and len(asked) == 1
    (result,) = (tmp_path / "start").glob("*.json")
    assert _meta(result)["run_id"] == "start"
    assert len(list((tmp_path / "start").glob("*_events.csv"))) == int(event_log)


def test_the_other_runs_bear_their_start_time_too(tmp_path, monkeypatch):
    asked = _clock(monkeypatch)
    logged = _fromto(tmp_path / "log", monkeypatch, event_log=True)
    assert [p.name for p in (tmp_path / "log").iterdir()] == ["start"] and len(asked) == 1
    assert Path(logged["event_log_path"]).parent.name == "start"
    # the legacy engine: named by the start, made when the run is over
    asked.clear()
    monkeypatch.setattr(legacy_module, "DEFAULT_RESULTS_DIR", str(tmp_path / "legacy"))
    with contextlib.redirect_stdout(io.StringIO()):
        run = legacy_module.run_legacy_fromto(RAIL, DEMAND, num_oht=5, sim_duration_s=120.0,
                                              seed=0, verbose=False)
    assert run["run_id"] == "start" and len(asked) == 1
    assert [p.name for p in (tmp_path / "legacy").iterdir()] == ["start"]


def test_a_run_that_does_not_get_going_leaves_no_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(legacy_module, "DEFAULT_RESULTS_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        _cosim_run(tmp_path, monkeypatch, deadlock_check_interval_s=0.5, event_log=True)
    with pytest.raises(ValueError):
        _cosim_run(tmp_path, monkeypatch, event_log=True, event_log_window=(5, 1))
    with pytest.raises(ValueError):
        _cosim_run(tmp_path, monkeypatch, load_factor=-1)
    with pytest.raises(Exception):
        with contextlib.redirect_stdout(io.StringIO()):
            legacy_module.run_legacy_fromto(RAIL, str(tmp_path / "no_such.dat"), num_oht=5,
                                            sim_duration_s=120.0, seed=0, verbose=False)
    assert not tmp_path.exists() or not list(tmp_path.iterdir())

