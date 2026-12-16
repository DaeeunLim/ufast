"""The deadlock check of the queue congestion model (--deadlock-check-interval) and the
scenario script that makes deadlocks occur (scripts/deadlock_stress.py)."""
import contextlib
import csv
import io
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "tests"))

import deadlock_stress  # noqa: E402
import ufast.cosim.results as results_module  # noqa: E402
from test_assign import _chain_executor  # noqa: E402
from test_event_log import _cosim  # noqa: E402
from test_idle_circulation import _setup  # noqa: E402
from test_queue_model import _bare_executor, _FakeOHT  # noqa: E402
from ufast.cosim import amhs as amhs_module  # noqa: E402
from ufast.cosim import analyze as analyze_module  # noqa: E402
from ufast.cosim import run as run_module  # noqa: E402
from ufast.cosim import run_fromto as fromto_module  # noqa: E402
from ufast.cosim.amhs import (AMHSExecutor, DeadlockCheckEvent,  # noqa: E402
                              check_deadlock_interval)

RAIL = str(REPO / "dataset" / "case1.rail")
DEMAND = str(REPO / "dataset" / "case1_Fromto.dat")
DATASET = str(REPO / "dataset" / "HVLM")
SMAT_RAIL = str(REPO / "dataset" / "SMAT2022.rail")
# Twice the bundled demand with 160 vehicles: deadlocks occur on the case1 rail. When
# the first one forms depends on the seed; with seed 1 it is early (without a check
# nothing moves after 677 s), which is why the runs below can be short. With another
# seed or after a change that shifts the runs, they may need to be longer.
CROWD = {"num_oht": 160, "sim_duration_s": 1500.0, "seed": 1}


def _rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _fromto(folder, monkeypatch, demand=DEMAND, **kw):
    """A logistics-only run: its result, its executor, the rows of its event log and
    what every deadlock check found and left behind."""
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(folder))
    monkeypatch.setattr(fromto_module, "DEFAULT_RESULTS_DIR", str(folder))
    made, checks = [], []
    setup = fromto_module.setup_fromto_amhs
    check = AMHSExecutor.check_deadlocks

    def spy_setup(*a, **k):
        made.append(setup(*a, **k))
        return made[-1]

    def spy_check(self, t):
        before = self.deadlock_forced
        waiting = len(self._blocked_since)
        check(self, t)
        checks.append(SimpleNamespace(
            time=t, forced=self.deadlock_forced - before, waiting=waiting,
            left=self._find_deadlock_victim(), planned=self._deadlock_check_pending))

    monkeypatch.setattr(fromto_module, "setup_fromto_amhs", spy_setup)
    monkeypatch.setattr(AMHSExecutor, "check_deadlocks", spy_check)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        summary = fromto_module.run_fromto(RAIL, demand, event_log=True,
                                           **{"num_oht": 30, "sim_duration_s": 900.0, **kw})
    monkeypatch.setattr(fromto_module, "setup_fromto_amhs", setup)
    monkeypatch.setattr(AMHSExecutor, "check_deadlocks", check)
    with open(summary["result_path"], encoding="utf-8") as f:
        result = json.load(f)
    return SimpleNamespace(result=result, amhs=made[0][0], heap=made[0][1], checks=checks,
                           rows=_rows(summary["event_log_path"]), summary=summary,
                           out=out.getvalue())


@pytest.fixture(scope="module")
def doubled(tmp_path_factory):
    """The bundled demand, doubled (written by the script's own function)."""
    return deadlock_stress.scaled_demand(str(tmp_path_factory.mktemp("demand")), 2)


@pytest.fixture(scope="module")
def crowd(tmp_path_factory, doubled):
    """The saturated rail without a deadlock check and with one every 10 and 60 s."""
    with pytest.MonkeyPatch.context() as patch:
        return {interval: _fromto(tmp_path_factory.mktemp(f"crowd{interval}"), patch, doubled,
                                  deadlock_check_interval_s=interval, **CROWD)
                for interval in (0, 10, 60)}


# ── the interval ─────────────────────────────────────────────────────

def test_the_interval_is_zero_or_at_least_a_second():
    assert [check_deadlock_interval(v) for v in (0, 1, 60, 2.5, "10", "0")] == [
        0.0, 1.0, 60.0, 2.5, 10.0, 0.0]
    assert all(type(check_deadlock_interval(v)) is float for v in (0, 60, "5"))
    assert [repr(check_deadlock_interval(v)) for v in (-0.0, "-0", "-0.0")] == ["0.0"] * 3
    for wrong in (-1, 0.5, 0.999, 0.9999999, -0.0001, float("nan"), float("inf"), 10 ** 400,
                  "soon", "", None, [60]):
        with pytest.raises(ValueError, match="must be 0 .no check. or at least 1 second, not "):
            check_deadlock_interval(wrong)
    assert amhs_module.DEADLOCK_CHECK_INTERVAL_S == AMHSExecutor.DEADLOCK_CHECK_INTERVAL_S == 60.0


def test_the_executor_takes_the_interval():
    assert _chain_executor("queue").deadlock_check_interval_s == 60.0
    base = _chain_executor("queue")
    for given, kept in ((0, 0.0), (15, 15.0), ("90", 90.0)):
        ex = AMHSExecutor(base.rm, base.kin, num_oht=1, oht_start_nodes=["N0"],
                          bridge=base.bridge, deadlock_check_interval_s=given)
        assert ex.deadlock_check_interval_s == kept
    with pytest.raises(ValueError, match="deadlock check interval"):
        AMHSExecutor(base.rm, base.kin, num_oht=1, oht_start_nodes=["N0"], bridge=base.bridge,
                     deadlock_check_interval_s=0.5)
    # the runs refuse it before they load anything
    with pytest.raises(ValueError, match="deadlock check interval"):
        fromto_module.run_fromto("no.rail", "no.dat", deadlock_check_interval_s=-5)
    with pytest.raises(ValueError, match="deadlock check interval"):
        run_module.run_ufast("no_dataset", "no.rail", deadlock_check_interval_s=float("nan"))
    # the interval of an executor that is given none is the constant of its class
    assert setup_fromto_amhs_default() == 60.0

    class Often(AMHSExecutor):
        DEADLOCK_CHECK_INTERVAL_S = 10.0

    often = Often(base.rm, base.kin, num_oht=1, oht_start_nodes=["N0"], bridge=base.bridge)
    assert often.deadlock_check_interval_s == 10.0
    # an executor made without __init__ goes by the constant of its class too
    planned = []
    bare = _bare_executor(instance=SimpleNamespace(add_event=planned.append))
    assert bare.deadlock_check_interval_s is None
    bare._schedule_deadlock_check(5.0)
    bare_often = object.__new__(Often)
    bare_often._deadlock_check_pending = False
    bare_often.instance = bare.instance
    bare_often._schedule_deadlock_check(5.0)
    assert [e.timestamp for e in planned] == [65.0, 15.0]


def setup_fromto_amhs_default():
    amhs, _ = _setup(num_oht=2)
    return amhs.deadlock_check_interval_s


def test_a_check_is_planned_one_interval_after_a_vehicle_starts_to_wait():
    planned = []
    ex = _bare_executor(instance=SimpleNamespace(add_event=planned.append),
                        deadlock_check_interval_s=15.0)
    ex._schedule_deadlock_check(100.0)
    ex._schedule_deadlock_check(104.0)           # one is planned already
    assert [(type(e), e.timestamp, e.executor) for e in planned] == [
        (DeadlockCheckEvent, 115.0, ex)]
    assert ex._deadlock_check_pending
    # the check itself plans the next one only while a vehicle still waits
    ex.check_deadlocks(115.0)
    assert not ex._deadlock_check_pending and len(planned) == 1
    ex._blocked_since["A"] = (7, 110.0)
    ex.check_deadlocks(115.0)
    assert ex._deadlock_check_pending and planned[-1].timestamp == 130.0 and len(planned) == 2
    # with an interval of 0 none is ever planned
    off = _bare_executor(instance=SimpleNamespace(add_event=planned.append),
                         deadlock_check_interval_s=0.0)
    off._blocked_since["A"] = (7, 110.0)
    off._schedule_deadlock_check(200.0)
    assert not off._deadlock_check_pending and len(planned) == 2
    # the shortest interval there is, and a long one
    for interval in (1.0, 86400.0):
        ex = _bare_executor(instance=SimpleNamespace(add_event=planned.append),
                            deadlock_check_interval_s=interval)
        ex._schedule_deadlock_check(200.0)
        assert ex._deadlock_check_pending and planned[-1].timestamp == 200.0 + interval
    assert len(planned) == 4


def test_a_check_lets_one_vehicle_of_every_circle_through():
    # two circles that have nothing to do with each other: A and B wait for each other's
    # section, and so do C and D; of each circle the vehicle that has waited longest goes
    ex = _bare_executor(instance=SimpleNamespace(add_event=lambda e: None),
                        section_capacity={1: 1, 2: 1, 3: 1, 4: 1},
                        section_inflight={1: 1, 2: 1, 3: 1, 4: 1})
    ex._section_vehicles = defaultdict(set, {1: {"A"}, 2: {"B"}, 3: {"C"}, 4: {"D"}})
    held = {"A": 1, "B": 2, "C": 3, "D": 4}
    for name, target, since in (("A", 2, 30.0), ("B", 1, 10.0), ("C", 4, 5.0), ("D", 3, 20.0)):
        ex._waiting[target].append((_FakeOHT(name), SimpleNamespace(blocked_s=0.0), 1))
        ex._blocked_since[name] = (target, since)
    let_in = []

    def enter(instance, oht, job, next_idx, t, force=False):
        let_in.append((oht.name, force))
        ex._section_vehicles[held[oht.name]].discard(oht.name)     # it has moved on

    ex.on_section_enter = enter
    ex.check_deadlocks(100.0)
    assert let_in == [("B", True), ("C", True)] and ex.deadlock_forced == 2
    assert ex._find_deadlock_victim() is None
    assert sorted(ex._blocked_since) == ["A", "D"] and ex._deadlock_check_pending


def _waiting_vehicles(capacity, vehicles, waits):
    """An executor in which the vehicles of `vehicles` (section -> names) stand and
    those of `waits` (name, section waited for, since) wait."""
    ex = _bare_executor(instance=SimpleNamespace(add_event=lambda e: None),
                        section_capacity=dict(capacity),
                        section_inflight={sec: len(names) for sec, names in vehicles.items()})
    ex._section_vehicles = defaultdict(set, {sec: set(names) for sec, names in vehicles.items()})
    for name, target, since in waits:
        ex._waiting[target].append((_FakeOHT(name), SimpleNamespace(blocked_s=0.0), 1))
        ex._blocked_since[name] = (target, since)
    return ex


def test_a_circle_is_a_deadlock_only_if_every_vehicle_of_its_sections_waits():
    # A waits for a section of three: B and C wait for A's section, D still moves and
    # will make room, so nothing is forced
    ex = _waiting_vehicles({1: 1, 2: 3}, {1: "A", 2: "BCD"},
                           [("A", 2, 10.0), ("B", 1, 20.0), ("C", 1, 30.0)])
    assert ex._find_deadlock_victim() is None
    ex.check_deadlocks(100.0)
    assert ex.deadlock_forced == 0 and ex._deadlock_check_pending
    # once D waits too (for a section outside), every vehicle of section 2 waits: a deadlock
    ex._section_vehicles[3] = {"E"}
    ex._waiting[3].append((_FakeOHT("D"), SimpleNamespace(blocked_s=0.0), 1))
    ex._blocked_since["D"] = (3, 40.0)
    assert ex._find_deadlock_victim() == "A"
    # the circle may run through any vehicle of a section, not only its first: A waits
    # for the section of B and C; B waits behind a moving vehicle, C waits for A's section
    ex = _waiting_vehicles({1: 1, 2: 2, 3: 1}, {1: "A", 2: "BC", 3: "D"},
                           [("A", 2, 10.0), ("B", 3, 20.0), ("C", 1, 30.0)])
    assert ex._find_deadlock_victim() == "A"


# ── a saturated rail ─────────────────────────────────────────────────

def test_without_a_check_a_deadlock_stays(crowd):
    off = crowd[0]
    assert off.amhs.deadlock_check_interval_s == 0.0
    assert off.checks == [] and off.amhs.deadlock_forced == 0
    assert off.result["amhs"]["deadlock_forced"] == 0
    assert not any(r["event"] == "force" for r in off.rows)
    # every vehicle ends up waiting, the vehicles of the deadlock among them: the run
    # stops moving long before its end
    end = CROWD["sim_duration_s"]
    assert len(off.amhs._blocked_since) == CROWD["num_oht"]
    assert off.amhs._find_deadlock_victim() is not None
    assert off.rows[-1]["event"] == "request"          # transports are still asked for
    last_event = max(float(r["time_s"]) for r in off.rows if r["event"] != "request")
    assert last_event < end - 600
    assert all(since <= last_event + 0.001 for _, since in off.amhs._blocked_since.values())
    assert off.amhs.total_jobs < off.amhs.total_requested_jobs / 4
    assert "deadlock check: off (a deadlock is not resolved)" in off.out
    # the summary does not give a count of 0, which would read as "no deadlock"
    assert "| no deadlock check (--deadlock-check-interval 0)" in off.out
    assert "entries forced by deadlock checks" not in off.out


@pytest.mark.parametrize("interval", [10, 60])
def test_with_a_check_every_deadlock_found_is_resolved(crowd, interval):
    run, off = crowd[interval], crowd[0]
    assert f"deadlock check: every {interval} s while a vehicle waits" in run.out
    assert run.amhs.deadlock_check_interval_s == interval
    checks = run.checks
    forced = sum(c.forced for c in checks)
    assert forced == run.amhs.deadlock_forced == run.result["amhs"]["deadlock_forced"] > 5
    assert forced == sum(r["event"] == "force" for r in run.rows)
    assert f"| entries forced by deadlock checks {forced}\n" in run.out
    assert "no deadlock check" not in run.out
    # after a check the search finds no further circle, and the next check is planned
    # as long as a vehicle waits
    assert all(c.left is None for c in checks)
    assert all(c.planned == bool(c.waiting) or c.forced for c in checks)
    # checks come one interval after the first wait, then one interval apart while
    # vehicles wait; never closer
    times = [c.time for c in checks]
    assert all(b - a >= interval - 1e-9 for a, b in zip(times, times[1:]))
    first_wait = float(next(r["time_s"] for r in run.rows if r["event"] == "block"))
    assert times[0] == pytest.approx(first_wait + interval, abs=0.001)
    # a vehicle is let through only at a check, into a section that is full
    check_times = {f"{t:.3f}" for t in times}
    for r in run.rows:
        if r["event"] == "force":
            assert r["time_s"] in check_times
            assert int(r["section_inflight"]) >= run.amhs.section_capacity[int(r["section"])]
    # the run keeps moving to its end, and delivers more than the run without a check
    assert max(float(r["time_s"]) for r in run.rows if r["event"] != "request") > \
        CROWD["sim_duration_s"] - 2 * interval
    assert run.amhs.total_jobs > off.amhs.total_jobs


def test_the_runs_are_the_same_until_the_first_deadlock_is_resolved(crowd):
    # the check touches nothing until it finds a deadlock
    off = crowd[0].rows
    for interval in (10, 60):
        rows = crowd[interval].rows
        first = next(i for i, r in enumerate(rows) if r["event"] == "force")
        assert first > 1000 and rows[:first] == off[:first]
        assert rows[first] != off[first]
    assert crowd[10].amhs.deadlock_forced > crowd[60].amhs.deadlock_forced


def test_the_interval_is_in_the_result(crowd):
    for interval, run in crowd.items():
        assert run.result["meta"]["deadlock_check_interval_s"] == float(interval)
        assert run.summary["deadlock_check_interval_s"] == float(interval)


# ── where no deadlock occurs ─────────────────────────────────────────

def test_the_check_changes_nothing_where_no_deadlock_occurs(tmp_path, monkeypatch):
    runs = {i: _fromto(tmp_path / f"i{i}", monkeypatch, deadlock_check_interval_s=i)
            for i in (0, 5, 60)}
    plain = _fromto(tmp_path / "plain", monkeypatch)
    assert plain.result["meta"]["deadlock_check_interval_s"] == 60.0
    assert plain.amhs.deadlock_check_interval_s == 60.0
    assert any(r["event"] == "block" for r in plain.rows)        # vehicles did wait
    assert len(runs[5].checks) > len(runs[60].checks) > 0 == len(runs[0].checks)
    assert not any(c.forced or c.left for run in runs.values() for c in run.checks)
    for interval, run in runs.items():
        assert run.rows == plain.rows and run.result["amhs"] == plain.result["amhs"]
        # the checks are events of their own: only the count of events differs
        assert run.heap.processed - len(run.checks) == runs[0].heap.processed
        assert run.result["meta"]["events_processed"] == run.heap.processed
        written = run.result["meta"]["deadlock_check_interval_s"]
        assert written == interval and type(written) is float      # given as an int
    text = _fromto(tmp_path / "text", monkeypatch, deadlock_check_interval_s="7.5")
    assert text.result["meta"]["deadlock_check_interval_s"] == 7.5
    assert type(text.result["meta"]["deadlock_check_interval_s"]) is float
    assert "[fromto] deadlock check: every 7.5 s while a vehicle waits" in text.out
    # a run that is given no interval goes by the constant of the executor
    monkeypatch.setattr(AMHSExecutor, "DEADLOCK_CHECK_INTERVAL_S", 20.0)
    const = _fromto(tmp_path / "const", monkeypatch)
    assert const.result["meta"]["deadlock_check_interval_s"] == 20.0
    assert const.amhs.deadlock_check_interval_s == 20.0
    assert "[fromto] deadlock check: every 20 s while a vehicle waits" in const.out
    times = [c.time for c in const.checks]
    assert len(times) > 1 and all(b - a >= 20.0 - 1e-9 for a, b in zip(times, times[1:]))


def test_the_summary_of_a_result_without_the_interval(tmp_path, monkeypatch, capsys):
    # a result written before the option existed has no interval in its meta: the check
    # ran every 60 s then, and the summary gives the count of forced entries
    run = _fromto(tmp_path / "run", monkeypatch)
    forced = run.result["amhs"]["deadlock_forced"]
    for name, change in (("old", lambda meta: meta.pop("deadlock_check_interval_s")),
                         ("off", lambda meta: meta.update(deadlock_check_interval_s=0.0))):
        result = json.loads(json.dumps(run.result))
        change(result["meta"])
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(result), encoding="utf-8")
        analyze_module.analyze_one(str(path))
        text = capsys.readouterr().out
        if name == "off":
            assert "| no deadlock check (--deadlock-check-interval 0)\n" in text
            assert "entries forced" not in text
        else:
            assert f"| entries forced by deadlock checks {forced}\n" in text
            assert "no deadlock check" not in text


def test_a_co_simulation_takes_the_interval(tmp_path):
    plain = _cosim(tmp_path / "plain", days=0.02)
    off = _cosim(tmp_path / "off", days=0.02, deadlock_check_interval_s=0)
    often = _cosim(tmp_path / "often", days=0.02, deadlock_check_interval_s=7.5)
    assert plain.result["meta"]["deadlock_check_interval_s"] == 60.0
    assert off.result["meta"]["deadlock_check_interval_s"] == 0.0
    assert all(type(run.result["meta"]["deadlock_check_interval_s"]) is float
               for run in (plain, off, often))                      # 0 was an int
    assert (plain.amhs.deadlock_check_interval_s, off.amhs.deadlock_check_interval_s,
            often.amhs.deadlock_check_interval_s) == (60.0, 0.0, 7.5)
    assert "[U-FAST] deadlock check: every 7.5 s while a vehicle waits" in often.out
    assert "[U-FAST] deadlock check: every 60 s while a vehicle waits" in plain.out
    assert "[U-FAST] deadlock check: off (a deadlock is not resolved)" in off.out
    assert plain.amhs.total_blocked_events > 100 and plain.amhs.deadlock_forced == 0
    for run in (off, often):
        for part in ("production", "amhs", "equipment"):
            assert run.result[part] == plain.result[part]


# ── the commands ─────────────────────────────────────────────────────

COMMANDS = [(run_module, "run_ufast", [DATASET, SMAT_RAIL]),
            (fromto_module, "run_fromto", [RAIL, DEMAND])]


@pytest.mark.parametrize("module, name, args", COMMANDS)
def test_the_commands_hand_the_interval_to_the_run(module, name, args, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(module, name, lambda *a, **kw: seen.update(kw) or {})
    for options, expected in (([], 60.0), (["--deadlock-check-interval", "0"], 0.0),
                              (["--deadlock-check-interval", "7.5"], 7.5)):
        seen.clear()
        monkeypatch.setattr(sys, "argv", ["prog", *args, *options])
        module.main()
        assert seen["deadlock_check_interval_s"] == expected
        assert isinstance(seen["deadlock_check_interval_s"], float)
    for wrong in ("0.5", "-10", "nan", "inf", "often"):
        monkeypatch.setattr(sys, "argv", ["prog", *args, "--deadlock-check-interval", wrong])
        with pytest.raises(SystemExit) as stop:
            module.main()
        assert stop.value.code == 2
        assert (f"--deadlock-check-interval: must be 0 (no check) or at least 1 second, "
                f"not '{wrong}'") in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", ["prog", "--help"])
    with pytest.raises(SystemExit):
        module.main()
    text = " ".join(capsys.readouterr().out.split())
    assert "--deadlock-check-interval SECONDS" in text and "0 = no check" in text
    assert "(default: 60.0)" in text


# ── the scenario script ──────────────────────────────────────────────

def test_the_script_multiplies_the_demand(tmp_path, doubled):
    assert deadlock_stress.scaled_demand(str(tmp_path), 1) == DEMAND       # the bundled file
    assert not list(tmp_path.iterdir())
    assert Path(doubled).name == "fromto_x2.dat"
    with open(DEMAND, encoding="utf-8") as a, open(doubled, encoding="utf-8") as b:
        for n, (plain, twice) in enumerate(zip(a, b)):
            if n % 9973 == 0:
                p, t = plain.rstrip("\n").split("\t"), twice.rstrip("\n").split("\t")
                assert p[:2] == t[:2] and float(t[2]) == 2 * float(p[2])
        assert a.readline() == "" and b.readline() == ""                   # the same length
    # lines that are not a rate are kept; a file of that name is written anew, so that
    # an old or broken one is never run
    monkey = pytest.MonkeyPatch()
    source = tmp_path / "small.dat"
    source.write_text("A\tB\t1.5\n\nonly two\tfields\nC\tD\t0.1\textra\n", encoding="utf-8")
    monkey.setattr(deadlock_stress, "DEMAND", str(source))
    try:
        path = deadlock_stress.scaled_demand(str(tmp_path), 2.5)
        assert Path(path).name == "fromto_x2.5.dat"
        assert Path(path).read_text(encoding="utf-8") == (
            "A\tB\t3.75\n\nonly two\tfields\nC\tD\t0.25\textra\n")
        source.write_text("A\tB\t9\n", encoding="utf-8")
        assert deadlock_stress.scaled_demand(str(tmp_path), 2.5) == path
        assert Path(path).read_text(encoding="utf-8") == "A\tB\t22.5\n"
        assert not list(tmp_path.glob("*.partial"))
        # scales that differ get files of their own
        names = {Path(deadlock_stress.scaled_demand(str(tmp_path), k)).name
                 for k in (2, 2.0, 2.0000001, 10.0, 0.001)}
        assert names == {"fromto_x2.dat", "fromto_x2.0000001.dat", "fromto_x10.dat",
                         "fromto_x0.001.dat"}
    finally:
        monkey.undo()


# of a block row: the section waited for and the section the vehicle is in
LOG_COLUMNS = ("time_s", "event", "oht", "seconds", "section", "held_section")


def _log(folder, rows, name="events.csv"):
    path = folder / name
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, LOG_COLUMNS)
        writer.writeheader()
        writer.writerows(dict(zip(LOG_COLUMNS, r)) for r in rows)
    return str(path)


def test_the_script_reads_the_waits_from_the_event_log(tmp_path, crowd):
    waits = deadlock_stress.read_waits(_log(tmp_path, [
        ("0.000", "request", "", ""),
        ("10.000", "block", "OHT_1", "", "5", "4"), ("12.000", "block", "OHT_2", "", "4", "5"),
        ("30.500", "resume", "OHT_1", "20.500"), ("31.040", "deliver", "OHT_1", "31.040"),
        # OHT_1 and OHT_2 wait for each other's section: a forced entry inside a circle
        ("40.000", "block", "OHT_1", "", "5", "4"), ("70.260", "force", "OHT_1", "30.260"),
        # OHT_3 is forced although nobody waits for its section 7
        ("80.000", "block", "OHT_3", "", "5", "7"), ("81.000", "force", "OHT_3", "1.000"),
        ("82.260", "deliver", "OHT_3", "5.000"), ("90.000", "block", "OHT_3", "", "5", "7"),
        ("95.000", "request", "", ""),
    ]), 100.0)
    assert waits == {"waiting_at_end": 2, "longest_open_wait_s": 88.0, "longest_wait_s": 30.3,
                     "last_delivery_s": 82.3, "last_movement_s": 90.0, "first_forced_s": 70.3,
                     "forced_in_log": 2, "forced_outside_circle": 1,
                     "force_times": [70.26, 81.0], "first_wait": 10.0, "last_movement": 90.0}
    assert deadlock_stress.read_waits(_log(tmp_path, [("1.000", "request", "", "")]), 50.0) == {
        "waiting_at_end": 0, "longest_open_wait_s": 0.0, "longest_wait_s": 0.0,
        "last_delivery_s": "", "last_movement_s": "", "first_forced_s": "", "forced_in_log": 0,
        "forced_outside_circle": 0, "force_times": [], "first_wait": None, "last_movement": None}
    # a waiting vehicle ahead only, or behind only, is not enough; two entries forced at
    # one time are one time
    for other, outside in ((("5", "9"), 1), (("9", "4"), 1), (("5", "4"), 0)):
        waits = deadlock_stress.read_waits(_log(tmp_path, [
            ("1.000", "block", "OHT_1", "", "5", "4"), ("2.000", "block", "OHT_2", "", *other),
            ("3.000", "block", "OHT_3", "", "4", "5"),
            ("9.000", "force", "OHT_1", "8.000"), ("9.000", "force", "OHT_3", "6.000")]), 50.0)
        assert (waits["forced_outside_circle"], waits["force_times"]) == (outside, [9.0])
    assert issubclass(deadlock_stress.EventLogError, ValueError)
    with pytest.raises(deadlock_stress.EventLogError, match="OHT_1 waits twice at 12.000 s"):
        deadlock_stress.read_waits(_log(tmp_path, [("10.000", "block", "OHT_1", ""),
                                                   ("12.000", "block", "OHT_1", "")]), 50.0)
    with pytest.raises(deadlock_stress.EventLogError,
                       match="OHT_2 ends a wait it did not begin at 12.000 s"):
        deadlock_stress.read_waits(_log(tmp_path, [("10.000", "block", "OHT_1", ""),
                                                   ("12.000", "force", "OHT_2", "2.000")]), 50.0)
    # a real log: the vehicles the executor still has waiting, and its forced entries
    for interval, run in crowd.items():
        waits = deadlock_stress.read_waits(run.summary["event_log_path"], CROWD["sim_duration_s"])
        assert waits["waiting_at_end"] == len(run.amhs._blocked_since)
        assert waits["forced_in_log"] == run.amhs.deadlock_forced
        assert waits["forced_outside_circle"] == 0
        oldest = min(since for _, since in run.amhs._blocked_since.values())
        assert waits["longest_open_wait_s"] == pytest.approx(
            CROWD["sim_duration_s"] - oldest, abs=0.06)
        forced_at = sorted({float(r["time_s"]) for r in run.rows if r["event"] == "force"})
        assert waits["force_times"] == forced_at
        assert forced_at == sorted({round(c.time, 3) for c in run.checks if c.forced})
        assert waits["first_forced_s"] == (round(forced_at[0], 1) if forced_at else "")
        moved = max(float(r["time_s"]) for r in run.rows if r["event"] != "request")
        assert waits["last_movement"] == moved and waits["last_movement_s"] == round(moved, 1)
        assert waits["first_wait"] == min(float(r["time_s"]) for r in run.rows
                                          if r["event"] == "block")


def test_the_script_compares_a_run_with_the_run_without_a_check(tmp_path, crowd):
    start = [("0.000", "request", "", ""), ("5.000", "block", "OHT_1", ""),
             ("6.000", "block", "OHT_2", "")]
    forced = start + [("60.000", "force", "OHT_1", "55.000"), ("61.000", "resume", "OHT_2", "55")]
    stays = _log(tmp_path, start + [("70.000", "request", "", "")], "stays.csv")
    opens = _log(tmp_path, start + [("70.000", "resume", "OHT_2", "64.000"),
                                    ("71.000", "resume", "OHT_1", "66.000")], "opens.csv")
    other = _log(tmp_path, [start[0], ("5.000", "block", "OHT_9", ""), start[2]], "other.csv")
    short = _log(tmp_path, start[:2], "short.csv")
    with_check = _log(tmp_path, forced, "forced.csv")
    compare = deadlock_stress.first_forced_entry
    assert compare(with_check, stays) == (True, True)         # the same start; it never opens
    assert compare(with_check, opens) == (True, False)        # it would have opened by itself
    assert compare(with_check, other)[0] is False             # the runs differ before
    assert compare(with_check, short)[0] is False
    # without a forced entry the logs are to be the same to the end
    assert compare(stays, stays) == (True, None)
    assert compare(stays, opens) == (False, None) and compare(short, stays) == (False, None)
    assert compare(stays, short) == (False, None)
    # real logs: the same up to the first forced entry, and its wait never ends otherwise
    for interval in (10, 60):
        assert compare(crowd[interval].summary["event_log_path"],
                       crowd[0].summary["event_log_path"]) == (True, True)

    def row(interval, log, **kw):
        return _row(interval, event_log=log, first_forced_needed="", duration_s=100.0, **kw)

    name = "demand x2, 160 OHTs, seed 0, interval "
    # check 4: a run that differs before its first forced entry, or without having forced one
    frozen = row(0, stays, waiting_at_end=160, last_movement_s=6.0, last_movement=6.04)
    good = row(10, with_check, force_times=[16.0])
    covered = Counter()
    assert deadlock_stress.compare_with_no_check([frozen, good], covered) == []
    assert good["first_forced_needed"] == "yes" and covered == {4: 1, 5: 1}
    assert deadlock_stress.compare_with_no_check([row(0, opens), row(10, with_check)]) == []
    assert deadlock_stress.compare_with_no_check(
        [row(60, with_check), row(0, other, waiting_at_end=2)]) == [
        name + "60: the run differs from the run without a check before its first forced entry"]
    assert deadlock_stress.compare_with_no_check([row(0, stays), row(10, opens)]) == [
        name + "10: the run differs from the run without a check although it forced no entry"]
    # check 5: every vehicle waits without a check from 6.04 s on; a check every 10 s
    # forces its first entry by 16.04 s
    late, never, far = (row(10, with_check, force_times=[16.1]), row(10, stays),
                        row(93.96, stays))
    covered = Counter()
    assert deadlock_stress.compare_with_no_check([frozen, late, never, far], covered) == [
        name + "10: without a check every vehicle waits and nothing moves from 6 s on, yet "
               "the first entry was forced only at 16 s",
        name + "10: without a check every vehicle waits and nothing moves from 6 s on, yet "
               "no entry was forced"]
    assert never["first_forced_needed"] == "" and covered == {4: 3, 5: 2}    # 93.96 s: too late
    on_time = row(10, with_check, force_times=[16.041])
    assert deadlock_stress.compare_with_no_check([frozen, on_time]) == []
    # not when some vehicle still moves, and nothing at all without the run of interval 0
    covered = Counter()
    assert deadlock_stress.compare_with_no_check(
        [row(0, stays, waiting_at_end=159, last_movement_s=6.0), row(10, stays)], covered) == []
    assert covered == {4: 1}
    assert deadlock_stress.compare_with_no_check([row(10, stays), row(60, with_check)],
                                                 covered) == [] and covered == {4: 1}


def _row(interval, **kw):
    return {"demand_scale": 2, "num_oht": 160, "seed": 0, "deadlock_check_interval_s": interval,
            "requested": 100, "completed": 90, "forced": 0, "forced_in_log": 0,
            "blocked_events": 40, "waiting_at_end": 3, "longest_open_wait_s": 5.0,
            "longest_wait_s": 20.0, "last_delivery_s": 99.0, "last_movement_s": 99.5, **kw}


def test_the_script_checks_the_runs():
    name = "demand x2, 160 OHTs, seed 0, interval "
    covered = Counter()
    assert deadlock_stress.check_rows([_row(0), _row(10), _row(60)], covered) == []
    assert covered == {1: 1, 2: 1, 3: 3}
    # runs that forced an entry may differ from the others of their group
    forcing = dict(forced=4, forced_in_log=4, force_times=[30.0, 40.0, 61.5], first_wait=20.0)
    covered = Counter()
    assert deadlock_stress.check_rows([
        _row(0, completed=10), _row(10, **forcing), _row(60, completed=50)], covered) == []
    assert covered == {1: 1, 3: 3, 6: 4, 7: 1}
    assert deadlock_stress.check_rows([_row(0, forced=1, forced_in_log=1)]) == [
        name + "0: 1 forced entries without a check"]
    assert deadlock_stress.check_rows([_row(10, forced=3, forced_in_log=2)]) == [
        name + "10: the event log has 2 forced entries, the result 3"]
    # check 6: a forced entry that is not between two waiting vehicles
    assert deadlock_stress.check_rows([_row(10, **forcing, forced_outside_circle=3)]) == [
        name + "10: 3 of 4 forced entries without a waiting vehicle in the section entered "
               "and one waiting for the section left"]
    # check 7: entries forced closer together than the interval, or too soon after the first wait
    assert deadlock_stress.check_rows([_row(10, **{**forcing, "force_times": [30.0, 39.9]})]) == [
        name + "10: entries were forced at two times less than one interval apart"]
    assert deadlock_stress.check_rows([_row(10, **{**forcing, "first_wait": 20.1})]) == [
        name + "10: the first entry was forced at 30.0 s, less than one interval after the "
               "first wait at 20.1 s"]
    assert deadlock_stress.check_rows([_row(10, **{**forcing, "force_times": [29.999, 39.998]})]) \
        == []                                       # times are written to the millisecond
    # runs of another demand, fleet or seed are not compared with each other
    covered = Counter()
    assert deadlock_stress.check_rows([
        _row(0), _row(10, completed=91, waiting_at_end=4), _row(0, seed=1, completed=7),
        _row(0, num_oht=120, completed=8), _row(0, demand_scale=1, completed=9)], covered) == [
        "demand x2, 160 OHTs, seed 0: no entry was forced, yet interval 10 and 0 "
        "differ in completed, waiting_at_end"]
    assert covered[2] == 1                          # a run alone is compared with nothing
    # every number of a run counts
    assert deadlock_stress.SAME_WITHOUT_DEADLOCK == (
        "requested", "completed", "forced", "blocked_events", "waiting_at_end",
        "longest_open_wait_s", "longest_wait_s", "last_delivery_s", "last_movement_s")
    for column in deadlock_stress.SAME_WITHOUT_DEADLOCK:
        if column != "forced":
            assert deadlock_stress.check_rows([_row(0), _row(60, **{column: -1})]) == [
                "demand x2, 160 OHTs, seed 0: no entry was forced, yet interval 60 and 0 "
                f"differ in {column}"]
    # runs that delivered fewer transports with a check than without
    rows = [_row(0), _row(10, completed=89), _row(60, completed=90), _row(10, seed=1, completed=1)]
    assert deadlock_stress.fewer_with_a_check(rows) == [(rows[1], 90)]
    assert [number for number, _, _ in deadlock_stress.CHECKS] == [1, 2, 3, 4, 5, 6, 7]


def _results_in(folder, monkeypatch):
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(folder))
    monkeypatch.setattr(fromto_module, "DEFAULT_RESULTS_DIR", str(folder))


def test_the_script_runs_the_scenario(tmp_path, monkeypatch, capsys):
    _results_in(tmp_path / "runs", monkeypatch)
    out = tmp_path / "out"
    code = deadlock_stress.main(["--out", str(out), "--scales", "1", "--oht", "5", "20",
                                 "--intervals", "0", "30", "--seeds", "3", "--duration", "900"])
    text = capsys.readouterr().out
    assert code == 0 and "[deadlock] 4 runs of 900 s on dataset/case1.rail" in text
    assert "FAILED" not in text and text.endswith(
        "[deadlock] checks passed:\n"
        "  1. no entry is forced without a check (2 runs)\n"
        "  2. the same numbers for every interval where no entry was forced (2 groups)\n"
        "  3. no wait is opened twice or ended without being opened, and the forced entries "
        "are those of the result (4 event logs)\n"
        "  4. the same event log as without a check up to the first forced entry (2 runs)\n"
        "  5. the first entry is forced within one interval of the standstill of the run "
        "without a check (nothing to check in these runs)\n"
        "  6. a waiting vehicle ahead of and behind every forced entry (nothing to check in "
        "these runs)\n"
        "  7. forced entries at least one interval apart and after the first wait (nothing to "
        "check in these runs)\n")
    assert "runs in which an entry was forced: 0 of 2 with a check" in text
    assert "note: no entry was forced in any run" in text
    assert "first forced entry of a run:" not in text
    rows = _rows(out / "deadlock_stress.csv")
    assert list(rows[0]) == deadlock_stress.COLUMNS and [p.name for p in out.iterdir()] == [
        "deadlock_stress.csv"]
    assert [(r["demand_scale"], r["num_oht"], r["deadlock_check_interval_s"], r["seed"])
            for r in rows] == [("1", "5", "0", "3"), ("1", "5", "30", "3"),
                               ("1", "20", "0", "3"), ("1", "20", "30", "3")]
    for r in rows:
        assert not Path(r["result"]).is_absolute()        # relative to the repository
        with open(REPO / r["result"], encoding="utf-8") as f:
            result = json.load(f)
        assert result["meta"]["deadlock_check_interval_s"] == float(r["deadlock_check_interval_s"])
        assert (result["meta"]["num_oht"], result["meta"]["seed"]) == (int(r["num_oht"]), 3)
        assert int(r["completed"]) == result["amhs"]["total_jobs"] > 10
        assert int(r["requested"]) == result["amhs"]["total_requested_jobs"]
        assert (r["forced"], r["first_forced_s"], r["first_forced_needed"]) == ("0", "", "")
    # runs without a check only
    code = deadlock_stress.main(["--out", str(out), "--scales", "1", "--oht", "5",
                                 "--intervals", "0", "--seeds", "3", "--duration", "120"])
    text = capsys.readouterr().out
    assert code == 0 and "note: no run had a deadlock check (every interval is 0)" in text
    assert "an entry was forced" not in text and "  1. no entry is forced without a check (1 run)\n" in text
    assert "(1 event log)" in text and text.count("nothing to check in these runs") == 5
    # a failed check is reported and gives exit code 1
    monkeypatch.setattr(deadlock_stress, "check_rows", lambda rows, covered: ["made up"])
    code = deadlock_stress.main(["--out", str(out), "--scales", "1", "--oht", "5",
                                 "--intervals", "0", "--seeds", "3", "--duration", "120"])
    text = capsys.readouterr().out
    assert code == 1 and "FAILED: 1 check(s) do not hold:\n  - made up" in text
    assert "checks passed" not in text


def test_the_script_runs_a_scenario_with_deadlocks(tmp_path, monkeypatch, capsys, crowd):
    _results_in(tmp_path / "runs", monkeypatch)
    out = tmp_path / "out"
    code = deadlock_stress.main(["--out", str(out), "--scales", "2", "--oht", "160", "--seeds",
                                 "1", "--intervals", "0", "10", "--duration", "1500"])
    text = capsys.readouterr().out
    assert code == 0 and "runs in which an entry was forced: 1 of 1 with a check" in text
    assert ("first forced entry of a run: in 1 of 1 runs the wait it ended never ends "
            "without a check") in text
    assert "note:" not in text
    # every run of the one group forced an entry or is the run without a check
    assert ("  2. the same numbers for every interval where no entry was forced "
            "(nothing to check in these runs)\n") in text
    assert text.count("nothing to check") == 1
    assert "  5. the first entry is forced within one interval of the standstill of the run " \
           "without a check (1 run)\n" in text
    assert f"  6. a waiting vehicle ahead of and behind every forced entry " \
           f"({crowd[10].amhs.deadlock_forced} forced entries)\n" in text
    assert "  7. forced entries at least one interval apart and after the first wait (1 run)" in text
    assert sorted(p.name for p in out.iterdir()) == ["deadlock_stress.csv", "fromto_x2.dat"]
    off, on = _rows(out / "deadlock_stress.csv")
    for r, run in ((off, crowd[0]), (on, crowd[10])):        # the same runs as the fixture
        with open(REPO / r["result"], encoding="utf-8") as f:
            result = json.load(f)
        assert result["meta"]["fromto_short"] == "fromto_x2.dat"
        assert result["meta"]["sim_duration_s"] == 1500.0
        assert result["amhs"] == run.result["amhs"]
        assert (int(r["requested"]), int(r["completed"]), int(r["forced"]),
                int(r["blocked_events"]), int(r["waiting_at_end"])) == (
            run.amhs.total_requested_jobs, run.amhs.total_jobs, run.amhs.deadlock_forced,
            run.amhs.total_blocked_events, len(run.amhs._blocked_since))
        assert int(r["blocked_events"]) > 1000
    assert (off["demand_scale"], off["waiting_at_end"], off["forced"],
            off["first_forced_needed"]) == ("2", "160", "0", "")
    assert int(on["forced"]) > 5 and on["first_forced_needed"] == "yes"
    # the first circle is found while other vehicles still move
    assert 0 < float(on["first_forced_s"]) < float(off["last_movement_s"]) < 700
    assert float(off["longest_open_wait_s"]) > 1500 - float(off["last_movement_s"])

    # a log that does not fit together fails check 3 for that run; another error is not hidden
    real = deadlock_stress.read_waits

    def broken(path, duration):
        raise deadlock_stress.EventLogError("OHT_0001 waits twice at 1.000 s")

    monkeypatch.setattr(deadlock_stress, "read_waits", broken)
    code = deadlock_stress.main(["--out", str(out), "--scales", "1", "--oht", "5",
                                 "--intervals", "0", "--seeds", "3", "--duration", "120"])
    text = capsys.readouterr().out
    assert code == 1 and ("FAILED: 1 check(s) do not hold:\n  - demand x1, 5 OHTs, seed 3, "
                          "interval 0: OHT_0001 waits twice at 1.000 s") in text
    assert "checks passed" not in text
    assert len(_rows(out / "deadlock_stress.csv")) == 0

    def wrong(path, duration):
        raise ValueError("something else")

    monkeypatch.setattr(deadlock_stress, "read_waits", wrong)
    with pytest.raises(ValueError, match="something else"):
        deadlock_stress.main(["--out", str(out), "--scales", "1", "--oht", "5",
                              "--intervals", "0", "--seeds", "3", "--duration", "120"])
    monkeypatch.setattr(deadlock_stress, "read_waits", real)


def test_the_defaults_of_the_script():
    a = deadlock_stress.build_parser().parse_args([])
    assert (a.scales, a.oht, a.intervals, a.seeds, a.duration) == (
        [1, 2], [160], [0, 10, 60, 300], [0, 1, 2], 3600.0)
    assert a.out == str(REPO / "results" / "deadlock_stress")


@pytest.mark.parametrize("options, message", [
    (["--intervals", "0", "0.5"], "must be 0 (no check) or at least 1 second, not '0.5'"),
    (["--scales", "0"], "must be a positive number, not '0'"),
    (["--oht", "1.5"], "must be a positive number, not '1.5'"),
    (["--duration", "nan"], "must be a positive number, not 'nan'"),
    (["--seeds", "1", "1"], "--seeds: a value is given twice"),
    (["--intervals", "60", "60.0"], "--intervals: a value is given twice"),
    (["--scales", "2", "2.0"], "--scales: a value is given twice"),
    (["--oht", "160", "160"], "--oht: a value is given twice"),
])
def test_the_script_refuses_arguments_that_make_no_sense(options, message, tmp_path, capsys):
    with pytest.raises(SystemExit) as stop:
        deadlock_stress.main(["--out", str(tmp_path / "out"), *options])
    assert stop.value.code == 2 and message in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_the_script_says_when_it_cannot_write(tmp_path, capsys):
    (tmp_path / "file").write_text("", encoding="utf-8")
    for out in (tmp_path / "file", tmp_path / "file" / "below"):
        assert deadlock_stress.main(["--out", str(out), "--scales", "1", "--oht", "5",
                                     "--intervals", "0", "--seeds", "0"]) == 2
        streams = capsys.readouterr()
        assert f"[deadlock] cannot write to {out}: " in streams.err and streams.out == ""
