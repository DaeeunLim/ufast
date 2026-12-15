"""The event log (--event-log): what it records, in what order, and that recording
does not change the run."""
import contextlib
import csv
import io
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import ufast.cosim.results as results_module  # noqa: E402
from ufast.cosim import run as run_module  # noqa: E402
from ufast.cosim import run_fromto as fromto_module  # noqa: E402
from ufast.cosim.amhs import AMHSExecutor, TransportJob  # noqa: E402
from ufast.cosim.event_log import COLUMNS, EventLog, EventLogPlugin, check_window  # noqa: E402
from ufast.cosim.run import run_ufast  # noqa: E402

DATASET = str(REPO / "dataset" / "HVLM")
RAIL = str(REPO / "dataset" / "SMAT2022.rail")
DAY = 86400.0
FROMTO = (str(REPO / "dataset" / "case1.rail"), str(REPO / "dataset" / "case1_Fromto.dat"))
AMHS_EVENTS = {"request", "claim", "assign", "block", "resume", "force", "deliver"}
SECTION_EVENTS = {"enter", "park"}          # only with --event-log-sections
PRODUCTION_EVENTS = {"release", "next_step", "machine_hold", "process_start", "machine_free",
                     "lot_done", "breakdown", "maintenance", "maintenance_by_count",
                     "static_deliver"}


def _rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _cosim(folder, **kw):
    """A short co-simulation: (result, executor, instance, rows of its event log or None)."""
    old = results_module.DEFAULT_RESULTS_DIR
    results_module.DEFAULT_RESULTS_DIR = str(folder)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            instance, amhs, _ = run_ufast(DATASET, RAIL, **{"days": 0.03, "num_oht": 100, **kw})
    finally:
        results_module.DEFAULT_RESULTS_DIR = old
    files = sorted(os.listdir(os.path.join(folder, os.listdir(folder)[0])))
    result_file = next(f for f in files if f.endswith(".json"))
    run_dir = os.path.join(folder, os.listdir(folder)[0])
    with open(os.path.join(run_dir, result_file), encoding="utf-8") as f:
        result = json.load(f)
    log_file = result_file[:-len(".json")] + "_events.csv"
    rows = _rows(os.path.join(run_dir, log_file)) if log_file in files else None
    return SimpleNamespace(result=result, amhs=amhs, instance=instance, rows=rows, files=files,
                           result_file=result_file, out=out.getvalue())


def _is_the_part(rows, whole, start, end):
    """Are rows the part of the whole log from start to end? The file gives times to
    the millisecond, so a row within that of a bound may be on either side."""
    sure = [r for r in whole if start + 0.001 < float(r["time_s"]) < end - 0.001]
    maybe = [r for r in whole if start - 0.001 <= float(r["time_s"]) <= end + 0.001]
    if not rows or not len(sure) <= len(rows) <= len(maybe):
        return False
    first = maybe.index(rows[0])
    return rows == maybe[first:first + len(rows)] and all(r in rows for r in sure)


@pytest.fixture(scope="module")
def logged(tmp_path_factory):
    return _cosim(tmp_path_factory.mktemp("logged"), event_log=True)


@pytest.fixture(scope="module")
def unlogged(tmp_path_factory):
    return _cosim(tmp_path_factory.mktemp("unlogged"))


@pytest.fixture(scope="module")
def crowded(tmp_path_factory):
    """More vehicles than the circulation ring holds, logged with the section entries:
    some vehicles stay parked, and circulating vehicles are claimed while they wait."""
    return _cosim(tmp_path_factory.mktemp("crowded"), days=0.02, num_oht=600, event_log=True,
                  event_log_sections=True)


def _fromto(folder, monkeypatch, **kw):
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(folder))
    monkeypatch.setattr(fromto_module, "DEFAULT_RESULTS_DIR", str(folder))
    with contextlib.redirect_stdout(io.StringIO()):
        return fromto_module.run_fromto(*FROMTO, **{"num_oht": 10, "sim_duration_s": 1800.0, **kw})


# ── the file ─────────────────────────────────────────────────────────

def test_the_log_is_written_next_to_the_result(logged, unlogged):
    name = logged.result_file[:-len(".json")] + "_events.csv"
    assert name in logged.files and "events.partial.csv" not in logged.files
    assert list(logged.rows[0]) == list(COLUMNS)
    assert f"[U-FAST] event log: {name} ({len(logged.rows):,} events)" in logged.out
    assert logged.amhs.event_log.rows == len(logged.rows) > 5000
    # without the option there is no log
    assert unlogged.rows is None and unlogged.amhs.event_log is None
    assert not any("events" in f for f in unlogged.files) and "event log" not in unlogged.out


def test_recording_does_not_change_the_run(logged, unlogged):
    volatile = ("run_id", "wall_time_s")
    for part in ("production", "amhs", "equipment"):
        assert logged.result[part] == unlogged.result[part]
    assert ({k: v for k, v in logged.result["meta"].items() if k not in volatile}
            == {k: v for k, v in unlogged.result["meta"].items() if k not in volatile})


def test_the_rows_are_in_the_order_of_the_simulation(logged):
    times = [float(r["time_s"]) for r in logged.rows]
    assert times == sorted(times) and times[0] == 0.0
    assert times[-1] <= logged.instance.current_time + 0.0005      # written to the millisecond
    by_layer = defaultdict(set)
    for r in logged.rows:
        by_layer[r["layer"]].add(r["event"])
    assert set(by_layer) == {"amhs", "production"}
    assert by_layer["amhs"] <= AMHS_EVENTS and by_layer["production"] <= PRODUCTION_EVENTS
    # a default log has no section entries, and this run saw the main events of both layers
    assert {"request", "claim", "assign", "block", "resume", "deliver"} <= by_layer["amhs"]
    assert {"release", "next_step", "machine_hold", "process_start", "machine_free",
            "breakdown"} <= by_layer["production"]
    # a row names a transport, or has no lot, no origin and no destination
    for r in logged.rows:
        if r["layer"] == "amhs":
            assert bool(r["lot_idx"]) == bool(r["lot"]) == bool(r["from_node"]) == bool(r["to_node"])


def test_a_row_comes_before_the_rows_of_the_vehicles_it_makes_room_for(tmp_path, monkeypatch):
    # a vehicle that arrives, or moves on, frees a place; the vehicles let in by that are
    # handled inside the same call, and their rows must come after the row of the cause
    trace = []
    real = {name: getattr(AMHSExecutor, name) for name in ("on_arrive", "on_section_enter",
                                                           "_wake_waiters")}
    real_write = EventLog.write

    def on_arrive(self, instance, oht, job, t):
        trace.append(("arrive", oht.name, job.lot is not None))
        real["on_arrive"](self, instance, oht, job, t)

    def on_section_enter(self, instance, oht, job, next_idx, t, force=False):
        trace.append(("move", oht.name, None))
        real["on_section_enter"](self, instance, oht, job, next_idx, t, force)

    def wake(self, sec, now):
        if self._waiting.get(sec):
            trace.append(("wake", sec, None))
        real["_wake_waiters"](self, sec, now)

    def write(self, t, layer, event, **kw):
        trace.append(("row", kw.get("oht", ""), event))
        real_write(self, t, layer, event, **kw)

    monkeypatch.setattr(AMHSExecutor, "on_arrive", on_arrive)
    monkeypatch.setattr(AMHSExecutor, "on_section_enter", on_section_enter)
    monkeypatch.setattr(AMHSExecutor, "_wake_waiters", wake)
    monkeypatch.setattr(EventLog, "write", write)
    _cosim(tmp_path, days=0.02, idle_positioning="off", event_log=True, event_log_sections=True)
    arrivals = moves = woken = 0
    for (kind, name, with_lot), after in zip(trace, trace[1:]):
        if kind == "arrive" and with_lot:
            assert after == ("row", name, "deliver")
            arrivals += 1
        elif kind == "move":
            assert after[0] == "row" and after[1] == name and after[2] in ("enter", "block")
            moves += 1
        woken += kind == "wake"
    assert arrivals > 500 and moves > 10000 and woken > 1000


# ── the transports ───────────────────────────────────────────────────

def _transports(rows, key="lot_idx"):
    """The rows of each transport, in order: a transport is the stretch of a lot's
    rows from a request to its delivery."""
    open_, done = {}, []
    for r in rows:
        if r["layer"] != "amhs" or not r[key]:
            continue
        if r["event"] == "request":
            assert r[key] not in open_, "a lot is requested again while under way"
            open_[r[key]] = [r]
        else:
            open_[r[key]].append(r)
            if r["event"] == "deliver":
                done.append(open_.pop(r[key]))
    return done, list(open_.values())


def _check_pending(rows, key="lot_idx"):
    """`pending` of every AMHS row is the number of transports asked for and not yet given
    to a vehicle (claimed or assigned), a request not counting itself."""
    waiting, claimed, checked = 0, set(), 0
    for r in rows:
        if r["layer"] != "amhs":
            continue
        if r["event"] == "claim":
            waiting -= 1
            claimed.add(r[key])
        elif r["event"] == "assign":
            if r[key] in claimed:
                claimed.discard(r[key])
            else:
                waiting -= 1
        assert int(r["pending"]) == waiting, r
        waiting += r["event"] == "request"
        checked += 1
    return checked


def _check_transports(done):
    for story in done:
        events = [r["event"] for r in story]
        request, deliver = story[0], story[-1]
        assign = story[events.index("assign")]
        assert events.count("assign") == 1 and events.count("deliver") == 1
        # a vehicle is claimed, if at all, before it is assigned; it blocks only on its way
        assert set(events[1:events.index("assign")]) <= {"claim", "block", "resume", "force"}
        assert set(events[events.index("assign") + 1:-1]) <= {"block", "resume", "force"}
        assert events.count("claim") <= 1
        assert not request["oht"] and assign["oht"] == deliver["oht"] != ""
        assert {r["oht"] for r in story[1:]} == {assign["oht"]}
        assert {(r["from_node"], r["to_node"]) for r in story} == {(request["from_node"],
                                                                    request["to_node"])}
        # the request has no vehicle, no section and no duration yet
        assert (request["section"], request["seconds"], request["held_section"]) == ("", "", "")
        waited = float(assign["time_s"]) - float(request["time_s"])
        assert float(assign["seconds"]) == pytest.approx(waited, abs=0.002)
        moved = float(deliver["time_s"]) - float(assign["time_s"])
        assert float(deliver["seconds"]) == pytest.approx(moved, abs=0.002) and moved > 0
        # where the vehicle starts and where it delivers, itself counted in both
        for row in (assign, deliver):
            assert row["section"] and int(row["section_inflight"]) >= 1


def test_every_transport_reads_request_assign_deliver(logged):
    done, under_way = _transports(logged.rows)
    amhs = logged.amhs
    assert len(done) == amhs._delivered_count > 500
    assert len(done) + len(under_way) == amhs.total_requested_jobs
    _check_transports(done)
    # transports still under way: asked for, perhaps assigned, not delivered
    assert all(story[0]["event"] == "request" and story[-1]["event"] != "deliver"
               for story in under_way)
    assigned = sum(any(r["event"] == "assign" for r in story) for story in under_way)
    assert len(amhs.pending) <= len(under_way) - assigned
    # the queue of transports without a vehicle, as the rows give it
    last = [r for r in logged.rows if r["layer"] == "amhs"][-1]
    assert int(last["pending"]) == len(amhs.pending)
    assert _check_pending(logged.rows) > 10000
    assert max(int(r["pending"]) for r in logged.rows if r["layer"] == "amhs") > 5


def _check_claimed(rows):
    """A circulating vehicle given a transport keeps driving until its next section change;
    whatever it does until then is part of that transport and names the lot. Returns the
    number of such rows and of vehicles that were claimed while they waited."""
    claimed, on_the_way, turned = {}, 0, 0
    rows = [r for r in rows if r["layer"] == "amhs"]
    for i in range(1, len(rows)):
        before, r = rows[i - 1], rows[i]
        if before["event"] == "claim":
            assert before["oht"] not in claimed
            claimed[before["oht"]] = before["lot_idx"]
        if r["oht"] not in claimed:
            continue
        if r["event"] == "assign":
            assert claimed.pop(r["oht"]) == r["lot_idx"]
        elif r["event"] == "resume" and not r["lot_idx"]:
            # claimed while it waited, with a transport that starts elsewhere: the wait ends
            # there, as that of an idle vehicle, right after the claim, and the vehicle
            # goes on (into another section, or to wait for one) for its transport
            assert before["event"] == "claim" and before["oht"] == r["oht"]
            assert before["time_s"] == r["time_s"]
            after = next(x for x in rows[i + 1:] if x["oht"] == r["oht"])
            assert after["time_s"] == r["time_s"] and after["lot_idx"] == claimed[r["oht"]]
            assert after["event"] in ("block", "enter", "assign")
            assert after["event"] == "assign" or after["section"] != r["section"]
            turned += 1
        else:
            assert r["event"] in ("block", "resume", "force", "enter")
            assert r["lot_idx"] == claimed[r["oht"]]
            on_the_way += 1
    return on_the_way, turned


def test_a_claimed_vehicle_is_on_its_transport_from_the_claim_on(logged, crowded):
    on_the_way, _ = _check_claimed(logged.rows)
    assert on_the_way > 5 and sum(r["event"] == "claim" for r in logged.rows) > 200
    on_the_way, turned = _check_claimed(crowded.rows)
    assert on_the_way > 100 and turned >= 5
    # the rows of a vehicle without a transport name none
    for r in crowded.rows:
        if r["layer"] == "amhs" and not r["lot_idx"]:
            assert not r["lot"] and not r["from_node"] and not r["to_node"]


def _check_waits(rows, amhs, start=0.0):
    """Every block is closed by a resume or force of the same vehicle and section; returns
    the closed waits. Counts and times are checked against the run from `start` on."""
    waiting, closed = {}, []
    for r in rows:
        if r["event"] == "block":
            assert r["oht"] not in waiting, "blocked again before the wait was over"
            assert int(r["section_waiting"]) >= 1 and int(r["section_inflight"]) >= 1
            assert r["held_section"] and r["held_section"] != r["section"]
            waiting[r["oht"]] = r
        elif r["event"] in ("resume", "force"):
            begun = waiting.pop(r["oht"])
            assert (begun["section"], begun["held_section"]) == (r["section"], r["held_section"])
            waited = float(r["time_s"]) - float(begun["time_s"])
            assert float(r["seconds"]) == pytest.approx(waited, abs=0.002)
            closed.append(r)
    assert set(waiting) == set(amhs._blocked_since)              # those still waiting at the end
    measured = [r for r in closed if float(r["time_s"]) >= start]
    blocks = sum(r["event"] == "block" and float(r["time_s"]) >= start for r in rows)
    assert blocks == amhs.total_blocked_events + amhs.cruise_blocked_events > 500
    # the waits of transports and of idle vehicles together are the blocked time of the run
    assert sum(float(r["seconds"]) for r in measured) == pytest.approx(
        amhs.total_blocked_time + amhs.cruise_blocked_time, abs=0.002 * len(measured))
    assert sum(r["event"] == "force" for r in rows) == amhs.deadlock_forced
    return closed


def test_every_wait_at_a_section_opens_and_closes(logged, crowded):
    closed = _check_waits(logged.rows, logged.amhs)
    # rows of an idle vehicle name no lot; a vehicle on a transport names its lot
    assert any(not r["lot_idx"] for r in closed) and any(r["lot_idx"] for r in closed)
    assert len(_check_waits(crowded.rows, crowded.amhs)) > 20000


def test_waits_before_the_measurement_starts_are_logged_too(tmp_path):
    run = _cosim(tmp_path, event_log=True, amhs_settling_days=0.01)
    start = 0.01 * DAY
    assert run.amhs.measurement_start_time == start
    _check_waits(run.rows, run.amhs, start)
    assert sum(r["event"] == "block" and float(r["time_s"]) < start for r in run.rows) > 500
    # so are the transports, from the first one on
    done, under_way = _transports(run.rows)
    _check_transports(done)
    assert len(done) == run.amhs._delivered_count > 300
    assert sum(float(story[-1]["time_s"]) < start for story in done) > 100
    assert len(done) + len(under_way) == sum(r["event"] == "request" for r in run.rows)
    _check_pending(run.rows)


# ── the two layers together ──────────────────────────────────────────

def test_the_story_of_a_lot_runs_through_both_layers(logged):
    stories = defaultdict(list)
    for r in logged.rows:
        if r["lot_idx"] and r["event"] in ("release", "next_step", "machine_hold", "request",
                                           "deliver", "process_start", "lot_done"):
            stories[r["lot_idx"]].append(r)
    started = moved_to_machine = 0
    for story in stories.values():
        events = [r["event"] for r in story]
        assert events[0] == "release" and events.count("release") == 1
        under_way, ready, at = False, None, None
        for before, r in zip([None] + story, story):
            event = r["event"]
            if event == "request":
                # every transport has its reason in the row before: the lot goes on to a
                # step, or a machine elsewhere has taken it
                assert not under_way and before["event"] in ("release", "next_step", "machine_hold")
                assert before["time_s"] == r["time_s"]
                if before["event"] == "machine_hold":
                    assert (before["from_node"], before["to_node"]) == (r["from_node"], r["to_node"])
                    moved_to_machine += 1
                under_way = True
            elif event == "deliver":
                assert under_way
                under_way, at = False, r["to_node"]
            else:
                assert not under_way        # nothing happens to a lot while it is carried
            if event in ("release", "next_step"):
                # one processing per step: a lot goes on only after it has been processed
                assert ready is None or event == "release"
                ready = r["step"]
                if event == "next_step":
                    assert at is None or r["from_node"] == at   # where the last step left it
                    at = r["from_node"] or None
                else:
                    assert not r["from_node"]
            elif event == "machine_hold":
                assert r["step"] == ready and "#" in r["machine"]
            elif event == "process_start":
                # at the step it was made ready for, on a machine at the node the lot is at
                # (a machine the rail layout does not place has no node)
                assert r["step"] == ready
                assert at is None or r["to_node"] in ("", at)
                at = r["to_node"] or at
                ready, started = None, started + 1
        assert events.count("process_start") in (events.count("next_step") + events.count("lot_done"),
                                                 events.count("next_step") + events.count("lot_done") + 1)
    assert started > 500 and moved_to_machine > 300
    lots = Counter(r["lot_idx"] for r in logged.rows if r["event"] == "release")
    assert set(lots.values()) == {1}
    # a machine that is held has a row for every lot of the batch, also those already there:
    # the same lots it then starts on
    batches, held = 0, {}
    for r in logged.rows:
        if r["event"] == "machine_hold":
            held.setdefault(r["machine"], (r["time_s"], set()))
            assert held[r["machine"]][0] == r["time_s"]
            held[r["machine"]][1].add(r["lot_idx"])
        elif r["event"] == "process_start" and r["machine"] in held:
            started_now = {x["lot_idx"] for x in logged.rows if x["event"] == "process_start"
                           and (x["machine"], x["time_s"]) == (r["machine"], r["time_s"])}
            assert started_now == held.pop(r["machine"])[1]
            batches += len(started_now) > 1
        elif r["event"] == "machine_free":
            assert r["machine"] not in held
    assert batches >= 1
    free = [r for r in logged.rows if r["event"] == "machine_free"]
    assert free and all(r["machine"] and not r["lot"] for r in free)
    assert len({r["machine"] for r in free}) == len(logged.instance.machines)


def test_processing_takes_the_time_its_row_gives_unless_the_machine_breaks_down(logged):
    rows = logged.rows
    kept = postponed = 0
    for i, r in enumerate(rows):
        if r["event"] != "process_start":
            continue
        end = next((x for x in rows[i + 1:] if x["lot_idx"] == r["lot_idx"]
                    and x["event"] in ("next_step", "lot_done")), None)
        if end is None:
            continue                        # still on the machine at the end of the run
        planned = float(r["time_s"]) + float(r["seconds"])
        if float(end["time_s"]) == pytest.approx(planned, abs=0.002):
            kept += 1
        else:
            between = rows[i:rows.index(end)]
            assert float(end["time_s"]) > planned
            assert any(x["event"] == "breakdown" and x["machine"] == r["machine"] for x in between)
            postponed += 1
    assert kept > 150 and postponed < kept / 20
    # a breakdown says how long it lasts
    breakdowns = [r for r in rows if r["event"] == "breakdown"]
    assert len(breakdowns) == sum(len(m.breakdown_intervals) for m in logged.instance.machines) > 0
    assert sum(float(r["seconds"]) for r in breakdowns) == pytest.approx(
        sum(end - start for m in logged.instance.machines for start, end in m.breakdown_intervals),
        abs=0.002 * len(breakdowns))


def test_the_production_rows_of_the_plugin():
    written = []
    log = SimpleNamespace(write=lambda t, layer, event, **kw: written.append((t, layer, event, kw)))
    plugin = EventLogPlugin(log)

    def rows(*keys):
        got = [(t, event) + tuple(kw.get(k) for k in keys) for t, layer, event, kw in written]
        assert {layer for _, layer, _, _ in written} <= {"production"}
        del written[:]
        return got

    machine = SimpleNamespace(family="Litho", idx=3, pm_intervals=[], breakdown_intervals=[])
    twin = SimpleNamespace(family="Litho", idx=4, pm_intervals=[], breakdown_intervals=[])
    lots = [SimpleNamespace(idx=1, actual_step="s1"), SimpleNamespace(idx=2, actual_step="s1")]
    instance = SimpleNamespace(current_time=100.0, machine_node=lambda m: f"node{m.idx}")
    # a batch of two lots: a row for each, with the machine's node and the planned time
    plugin.on_dispatch(instance, machine, lots, 400.0, 350.0)
    assert rows("lot", "machine", "step", "to_node", "seconds") == [
        (100.0, "process_start", lots[0], machine, "s1", "node3", 250.0),
        (100.0, "process_start", lots[1], machine, "s1", "node3", 250.0)]
    # maintenance due after a number of pieces is only recorded on the machine: one row,
    # once, for that machine (another machine of the tool group has its own)
    machine.pm_intervals.append((100.0, 700.0))
    plugin.on_dispatch(instance, machine, lots[:1], 400.0, 350.0)
    plugin.on_dispatch(instance, machine, lots[:1], 400.0, 350.0)
    twin.pm_intervals.append((100.0, 300.0))
    plugin.on_dispatch(instance, twin, lots[1:], 400.0, 350.0)
    assert rows("machine", "seconds") == [
        (100.0, "process_start", machine, 250.0), (100.0, "maintenance_by_count", machine, 600.0),
        (100.0, "process_start", machine, 250.0),
        (100.0, "process_start", twin, 250.0), (100.0, "maintenance_by_count", twin, 200.0)]
    # maintenance by the calendar and breakdowns are announced, after being recorded
    instance.current_time = 900.0
    machine.pm_intervals.append((900.0, 1000.0))
    plugin.on_preventive_maintenance(instance, SimpleNamespace(machine=machine))
    machine.breakdown_intervals.append((900.0, 930.5))
    plugin.on_breakdown(instance, SimpleNamespace(machine=machine))
    plugin.on_lot_done(instance, lots[1])
    plugin.on_machine_free(instance, machine)
    plugin.on_dispatch(instance, machine, lots[:1], 950.0, 950.0)
    assert rows("machine", "lot", "seconds") == [
        (900.0, "maintenance", machine, None, 100.0), (900.0, "breakdown", machine, None, 30.5),
        (900.0, "lot_done", None, lots[1], None), (900.0, "machine_free", machine, None, None),
        (900.0, "process_start", machine, lots[0], 50.0)]
    # a second breakdown of the machine states its own length
    instance.current_time = 2000.0
    machine.breakdown_intervals.append((2000.0, 2015.0))
    plugin.on_breakdown(instance, SimpleNamespace(machine=machine))
    assert rows("machine", "seconds") == [(2000.0, "breakdown", machine, 15.0)]


# ── options ──────────────────────────────────────────────────────────

def test_the_window_limits_the_log(tmp_path, logged):
    run = _cosim(tmp_path, event_log=True, event_log_window=(0.01, 0.02))
    assert _is_the_part(run.rows, logged.rows, 0.01 * DAY, 0.02 * DAY)
    assert 1000 < len(run.rows) < len(logged.rows) / 2
    assert f"({len(run.rows):,} events)" in run.out


def _check_places(rows, leaving=("park",)):
    """Follow every vehicle through the sections by its rows: the number of vehicles a
    row gives for its section must be the number the rows before have put there."""
    place, count, checked = {}, Counter(), Counter()
    for r in rows:
        event, oht, sec = r["event"], r["oht"], r["section"]
        if event in ("enter", "assign"):
            if oht in place:
                count[place[oht]] -= 1
            place[oht] = sec
            count[sec] += 1
        if event in ("enter", "assign", "block", "resume", "force", "deliver", "park"):
            assert int(r["section_inflight"]) == count[sec], r
            checked[event] += 1
        if event in ("block", "resume", "force"):
            assert r["held_section"] == place[oht], r
        if event in ("deliver", "park"):
            assert sec == place[oht], r         # where the vehicle is
        if event in leaving:
            count[place.pop(oht)] -= 1
    return checked


def _check_what_follows_a_wait(rows):
    """A wait ends with the vehicle entering the section it waited for, or taking its
    transport there; a vehicle claimed while it waited (its resume names no lot) can turn
    to another section instead."""
    by_vehicle = defaultdict(list)
    for r in rows:
        if r["oht"]:
            by_vehicle[r["oht"]].append(r)
    ended = 0
    for own in by_vehicle.values():
        for before, r, after in zip(own, own[1:], own[2:]):
            if r["event"] != "resume":
                continue
            ended += 1
            if before["event"] == "claim" and not r["lot_idx"]:
                assert after["event"] in ("enter", "block", "assign")
            else:
                assert (after["event"] == "enter" and after["section"] == r["section"]) \
                    or after["event"] == "assign"
    return ended


def test_section_entries_are_logged_on_request(tmp_path, logged):
    run = _cosim(tmp_path, days=0.02, event_log=True, event_log_sections=True)
    entries = [r for r in run.rows if r["event"] == "enter"]
    assert len(entries) == run.amhs.total_transitions > 10000
    # vehicles on a transport and, once some are free, vehicles circulating idle
    assert all(r["oht"] and r["section"] and int(r["section_inflight"]) >= 1 for r in entries)
    assert any(not r["lot_idx"] for r in entries) and any(r["lot_idx"] for r in entries)
    others = [r for r in run.rows if r["event"] not in SECTION_EVENTS]
    assert others == logged.rows[:len(others)] and len(others) > 5000
    checked = _check_places(run.rows)
    assert checked["enter"] == len(entries) and checked["block"] > 500 and checked["assign"] > 500
    assert _check_what_follows_a_wait(run.rows) > 500


def test_vehicles_that_find_no_room_on_the_ring_are_logged_as_parked(tmp_path, crowded):
    # more vehicles than the ring holds: the rest stay where they are, out of the count
    checked = _check_places(crowded.rows)
    parked = [r for r in crowded.rows if r["event"] == "park"]
    assert checked["park"] == len(parked) > 50
    assert all(r["oht"] and r["section"] and not r["lot"] and int(r["section_inflight"]) >= 1
               for r in parked)
    assert sum(r["event"] == "enter" for r in crowded.rows) == crowded.amhs.total_transitions
    assert _check_what_follows_a_wait(crowded.rows) > 20000
    _check_pending(crowded.rows)
    # without --event-log-sections the same run has neither the entries nor the parking
    plain = _cosim(tmp_path, days=0.005, num_oht=600, event_log=True)
    assert not any(r["event"] in SECTION_EVENTS for r in plain.rows)
    others = [r for r in crowded.rows if r["event"] not in SECTION_EVENTS]
    assert plain.rows == others[:len(plain.rows)] and len(plain.rows) > 3000
    assert any(r["event"] == "park" and float(r["time_s"]) < float(plain.rows[-1]["time_s"])
               for r in crowded.rows)


def test_every_vehicle_can_be_followed_in_the_other_idle_modes(tmp_path):
    # parked vehicles (--idle off) are in no section; with --idle on they also set out
    # on repositioning moves and park again; after a static warm-up all set out at once
    off = _cosim(tmp_path / "off", days=0.02, idle_positioning="off", event_log=True,
                 event_log_sections=True)
    assert _check_places(off.rows, leaving=("park", "deliver"))["deliver"] > 300
    assert not any(r["event"] == "park" for r in off.rows)
    on = _cosim(tmp_path / "on", idle_positioning="on", event_log=True, event_log_sections=True)
    checked = _check_places(on.rows, leaving=("park", "deliver"))
    assert checked["park"] > 20 and checked["deliver"] > 500
    assert sum(r["event"] == "enter" for r in on.rows) > on.amhs.total_transitions
    assert all(not r["lot"] and not r["from_node"] for r in on.rows if r["event"] == "park")
    plain = _cosim(tmp_path / "plain", idle_positioning="on", event_log=True)
    assert plain.rows == [r for r in on.rows if r["event"] not in SECTION_EVENTS]
    warm = _cosim(tmp_path / "warm", days=0.02, static_warmup_days=0.01, event_log=True,
                  event_log_sections=True)
    _check_places(warm.rows)
    assert sum(r["event"] == "enter" for r in warm.rows) == warm.amhs.total_transitions + 100


def test_static_warm_up_transports_are_logged(tmp_path):
    run = _cosim(tmp_path, days=0.02, static_warmup_days=0.01, event_log=True)
    static = [r for r in run.rows if r["event"] == "static_deliver"]
    assert len(static) == run.instance.static_transport_count >= 3
    assert all(r["layer"] == "production" and r["lot_idx"] and r["to_node"]
               and float(r["seconds"]) >= 0 for r in static)
    assert sum(float(r["seconds"]) for r in static) == pytest.approx(
        run.instance.static_transport_time, abs=0.002 * len(static))
    # they set out during the warm-up; the AMHS takes over after it
    assert all(float(r["time_s"]) - float(r["seconds"]) < 0.01 * DAY for r in static)
    first_request = next(float(r["time_s"]) for r in run.rows if r["event"] == "request")
    assert first_request >= 0.01 * DAY


def test_a_from_to_run_logs_its_transports(tmp_path, monkeypatch):
    res = _fromto(tmp_path, monkeypatch, event_log=True)
    cut = _fromto(tmp_path, monkeypatch, event_log=True, event_log_window=(600, 900))
    plain = _fromto(tmp_path, monkeypatch)
    assert res["event_log_path"] == res["result_path"][:-len(".json")] + "_events.csv"
    rows = _rows(res["event_log_path"])
    assert {r["layer"] for r in rows} == {"amhs"}
    events = Counter(r["event"] for r in rows)
    assert events["request"] == res["jobs_requested"] > 0
    assert events["deliver"] == res["jobs_completed"] > 0
    # a from-to transport is known by its job id, in the lot column
    requests = [r for r in rows if r["event"] == "request"]
    assert len({r["lot"] for r in requests}) == len(requests)
    assert all(r["lot"].startswith("FT_") and not r["lot_idx"] for r in requests)
    done, under_way = _transports(rows, key="lot")
    assert len(done) == events["deliver"] and len(done) + len(under_way) == events["request"]
    _check_transports(done)
    assert any(r["event"] == "block" and r["lot"] for r in rows)
    assert _check_pending(rows, key="lot") == len(rows)
    assert _is_the_part(_rows(cut["event_log_path"]), rows, 600, 900)
    assert plain["event_log_path"] == "" and plain["jobs_completed"] == res["jobs_completed"]
    # section entries on request, here too
    full = _fromto(tmp_path, monkeypatch, sim_duration_s=900.0, event_log=True,
                   event_log_sections=True)
    entries = [r for r in _rows(full["event_log_path"]) if r["event"] == "enter"]
    assert len(entries) > 2000 and not events["enter"]
    _check_places(_rows(full["event_log_path"]))


# ── the writer ───────────────────────────────────────────────────────

def test_the_writer_formats_a_row_and_moves_the_file(tmp_path):
    log = EventLog(str(tmp_path / "run" / "events.partial.csv"), window=(10.0, 20.0))
    lot = SimpleNamespace(name="HotLot_3", idx=7)
    machine = SimpleNamespace(family="Litho_FE", idx=12)
    log.write(9.999, "amhs", "request", lot=lot)                    # before the window
    log.write(10.0, "production", "process_start", lot=lot, machine=machine,
              step=SimpleNamespace(order=41), seconds=1234.5678)
    log.write(15.0, "amhs", "request", lot="FT_000012", from_node="a", to_node="b", pending=3)
    log.write(20.0, "amhs", "block", oht="OHT_0001", lot=lot, from_node="a", to_node="b",
              section=5, section_inflight=2, section_waiting=1, held_section=4, pending=0)
    log.write(20.001, "amhs", "deliver", lot=lot)                   # after the window
    assert log.rows == 3 and log.covers(10.0) and log.covers(20.0) and not log.covers(20.5)
    assert log.count("days") == "(3 events)"
    final = log.close(str(tmp_path / "run" / "result_events.csv"))
    assert final == log.path and os.listdir(tmp_path / "run") == ["result_events.csv"]
    with open(final, encoding="utf-8") as f:
        assert f.read().splitlines() == [
            "time_s,layer,event,oht,lot,lot_idx,machine,step,from_node,to_node,section,"
            "section_inflight,section_waiting,held_section,pending,seconds",
            "10.000,production,process_start,,HotLot_3,7,Litho_FE#12,41,,,,,,,,1234.568",
            "15.000,amhs,request,,FT_000012,,,,a,b,,,,,3,",
            "20.000,amhs,block,OHT_0001,HotLot_3,7,,,a,b,5,2,1,4,0,"]
    assert log.close() == final                                      # closing twice is harmless
    # an empty log is most often a window in the wrong unit
    empty = EventLog(str(tmp_path / "other" / "events.partial.csv"), window=(0.5, 1.0))
    empty.write(600.0, "amhs", "request")
    assert empty.count("seconds") == "(0 events: nothing happened in the window, which is in seconds)"
    empty.close()


def test_the_window_must_be_a_stretch_of_the_run(tmp_path, monkeypatch):
    assert check_window(None) == (0.0, float("inf")) == check_window(None, 5.0)
    assert check_window((0, 2.5)) == (0.0, 2.5) and check_window(["1", "2"]) == (1.0, 2.0)
    assert check_window((1, 9), 1.5) == (1.0, 9.0) == check_window((1, 9), 1.5, "days")
    for bad in ((2, 1), (1, 1), (-1, 3), (float("nan"), 3), (1, float("nan")), (1,), "ab", 5):
        with pytest.raises(ValueError, match="event log window"):
            check_window(bad)
    # a window that starts when the run is over would give an empty log
    for start in (1.5, 2.0):
        with pytest.raises(ValueError, match=rf"window starts at {start:g}, at or after the end of "
                                             r"the run \(1.5\)$"):
            check_window((start, 3), 1.5)
    with pytest.raises(ValueError, match="event log window"):
        run_ufast(DATASET, RAIL, days=0.01, event_log=True, event_log_window=(0.5, 0.2))
    with pytest.raises(ValueError, match=r"window starts at 0.5, at or after the end of the run "
                                         r"\(0.01\); both are in days"):
        run_ufast(DATASET, RAIL, days=0.01, event_log=True, event_log_window=(0.5, 0.6))
    with pytest.raises(ValueError, match=r"window starts at 3600, at or after the end of the run "
                                         r"\(1800\); both are in seconds"):
        _fromto(tmp_path, monkeypatch, event_log=True, event_log_window=(3600, 7200))
    assert os.listdir(tmp_path) == []


def _stand_in_executor(written):
    ex = object.__new__(AMHSExecutor)
    ex.event_log = SimpleNamespace(sections=False,
                                   write=lambda t, layer, event, **kw: written.append((t, event, kw)))
    ex.measurement_start_time = 0.0
    ex.total_blocked_time = ex.cruise_blocked_time = 0.0
    ex.blocked_time_by_section = {}
    ex.deadlock_forced = 0
    ex.instance = None
    ex.pending = []
    ex.section_inflight = {7: 3}
    return ex


def test_a_forced_entry_is_logged_with_its_wait():
    written = []
    ex = _stand_in_executor(written)
    job = TransportJob(SimpleNamespace(name="Lot_3", idx=4), "a", "b", 0.0, lambda dt, dur: None)
    job.section_path = [2, 7, 9]
    oht = SimpleNamespace(name="OHT_0002", deferred_job=None)
    ex._waiting = {7: [(oht, job, 1)]}
    ex._blocked_since = {"OHT_0002": (7, 12.0)}
    entered = []
    ex.on_section_enter = lambda instance, o, j, idx, t, force=False: entered.append(
        (o.name, force, len(written)))
    ex._force_admit("OHT_0002", t=50.0)
    assert entered == [("OHT_0002", True, 1)] and ex.deadlock_forced == 1    # row first, then entry
    (t, event, row), = written
    assert (t, event, row["oht"], row["lot"].idx, row["section"]) == (50.0, "force", "OHT_0002", 4, 7)
    assert (row["seconds"], row["section_inflight"], row["section_waiting"]) == (38.0, 3, 0)
    assert (row["held_section"], row["from_node"], row["to_node"]) == (2, "a", "b")
    assert ex.total_blocked_time == 38.0


def test_a_circulating_vehicle_claimed_while_it_waits_ends_that_wait_as_an_idle_one():
    written = []
    ex = _stand_in_executor(written)
    ex.bridge = SimpleNamespace(get_entry_node=lambda sec: "n7")
    ex._job_first_section = lambda node, job: 11             # the transport starts elsewhere
    leg = TransportJob(None, "x", "y", 0.0, lambda dt, dur: None)
    leg.cruise = True
    leg.section_path = [5, 7]
    given = TransportJob(SimpleNamespace(name="Lot_3", idx=4), "a", "b", 18.0, lambda dt, dur: None)
    oht = SimpleNamespace(name="OHT_0002", deferred_job=given)
    ex._waiting = {7: [(oht, leg, 1)]}
    ex._blocked_since = {"OHT_0002": (7, 12.0)}
    entered = []
    ex.on_section_enter = lambda instance, o, j, idx, t, force=False: entered.append(
        (o.name, j is leg, idx, len(written)))
    ex._turn_waiting_cruiser(oht, 20.0)
    assert entered == [("OHT_0002", True, 1, 1)]             # row first, then the vehicle moves on
    assert ex._waiting == {7: []} and ex._blocked_since == {}
    assert (ex.cruise_blocked_time, ex.total_blocked_time) == (8.0, 0.0)
    (t, event, row), = written
    assert (t, event, row["oht"], row["section"], row["held_section"]) == (20.0, "resume",
                                                                           "OHT_0002", 7, 5)
    assert (row["lot"], row["from_node"], row["to_node"], row["seconds"]) == (None, "", "", 8.0)
    # if its transport starts in the section it waits for, it goes on waiting there
    ex._waiting, ex._blocked_since = {7: [(oht, leg, 1)]}, {"OHT_0002": (7, 12.0)}
    ex._job_first_section = lambda node, job: 7
    ex._turn_waiting_cruiser(oht, 30.0)
    assert len(written) == 1 and len(entered) == 1 and ex._blocked_since == {"OHT_0002": (7, 12.0)}


def _keep_the_log(monkeypatch, module):
    made = []
    real = module.open_event_log
    monkeypatch.setattr(module, "open_event_log",
                        lambda *a, **kw: made.append(real(*a, **kw)) or made[-1])
    return made


def _check_partial_log(folder, made):
    """While the failure is still being handled: the log is closed, and whole on disk."""
    (run_dir,) = os.listdir(folder)
    assert os.listdir(folder / run_dir) == ["events.partial.csv"]
    assert made[0]._file.closed
    rows = _rows(folder / run_dir / "events.partial.csv")
    assert len(rows) == made[0].rows > 300
    return rows


def test_a_run_that_stops_early_leaves_the_partial_log(tmp_path, monkeypatch):
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(tmp_path / "loop"))
    made = _keep_the_log(monkeypatch, run_module)
    real = run_module.get_lots_to_dispatch_by_machine
    calls = []

    def failing(instance, rule):
        calls.append(1)
        if len(calls) > 300:
            raise RuntimeError("stopped for the test")
        return real(instance, rule)

    monkeypatch.setattr(run_module, "get_lots_to_dispatch_by_machine", failing)
    with contextlib.redirect_stdout(io.StringIO()), pytest.raises(RuntimeError, match="stopped") as stop:
        run_ufast(DATASET, RAIL, days=0.03, num_oht=100, event_log=True)
    rows = _check_partial_log(tmp_path / "loop", made)
    assert rows[-1]["event"] in AMHS_EVENTS | PRODUCTION_EVENTS and stop.value is not None
    # also when it stops before the first decision, the rows of time 0 already written
    del made[:]
    monkeypatch.setattr(results_module, "DEFAULT_RESULTS_DIR", str(tmp_path / "setup"))
    monkeypatch.setattr(AMHSExecutor, "schedule_circulation_start",
                        lambda self, at: (_ for _ in ()).throw(RuntimeError("stopped before")))
    with contextlib.redirect_stdout(io.StringIO()), pytest.raises(RuntimeError, match="before") as stop:
        run_ufast(DATASET, RAIL, days=0.03, num_oht=100, event_log=True)
    rows = _check_partial_log(tmp_path / "setup", made)
    assert {r["time_s"] for r in rows} == {"0.000"} and stop.value is not None


def test_a_from_to_run_that_stops_early_leaves_the_partial_log(tmp_path, monkeypatch):
    made = _keep_the_log(monkeypatch, fromto_module)
    real = AMHSExecutor.on_arrive
    calls = []

    def failing(self, instance, oht, job, t):
        calls.append(1)
        if len(calls) > 150:
            raise RuntimeError("stopped for the test")
        return real(self, instance, oht, job, t)

    monkeypatch.setattr(AMHSExecutor, "on_arrive", failing)
    with pytest.raises(RuntimeError, match="stopped") as stop:
        _fromto(tmp_path, monkeypatch, num_oht=40, sim_duration_s=3600.0, event_log=True)
    _check_partial_log(tmp_path, made)
    assert stop.value is not None


# ── the commands ─────────────────────────────────────────────────────

@pytest.mark.parametrize("module, args", [(run_module, [DATASET, RAIL]),
                                          (fromto_module, list(FROMTO))])
def test_the_commands_refuse_options_that_do_not_fit(module, args, monkeypatch, capsys):
    def usage_error(*options):
        monkeypatch.setattr(sys, "argv", ["prog", *args, *options])
        with pytest.raises(SystemExit) as stop:
            module.main()
        assert stop.value.code == 2
        return capsys.readouterr().err

    assert "need --event-log" in usage_error("--event-log-window", "0", "1")
    assert "need --event-log" in usage_error("--event-log-sections")
    assert "0 <= start < end" in usage_error("--event-log", "--event-log-window", "3", "1")
    assert "expected 2 arguments" in usage_error("--event-log", "--event-log-window", "3")
    # the window is in days for the one command and in seconds for the other
    if module is run_module:
        assert ("window starts at 3600, at or after the end of the run (2); both are in days"
                in usage_error("--days", "2", "--event-log", "--event-log-window", "3600", "7200"))
    else:
        assert ("window starts at 900, at or after the end of the run (600); both are in seconds"
                in usage_error("--duration", "600", "--event-log", "--event-log-window", "900", "1000"))
        assert "not available with --engine legacy" in usage_error("--event-log", "--engine",
                                                                   "legacy")


@pytest.mark.parametrize("module, name, args", [
    (run_module, "run_ufast", [DATASET, RAIL]),
    (fromto_module, "run_fromto", list(FROMTO)),
])
def test_the_commands_hand_the_options_to_the_run(module, name, args, monkeypatch):
    seen = {}
    monkeypatch.setattr(module, name, lambda *a, **kw: seen.update(kw) or {})
    monkeypatch.setattr(sys, "argv", ["prog", *args, "--event-log",
                                      "--event-log-window", "0.5", "0.6", "--event-log-sections"])
    module.main()
    assert (seen["event_log"], seen["event_log_window"], seen["event_log_sections"]) == (
        True, [0.5, 0.6], True)
    seen.clear()
    monkeypatch.setattr(sys, "argv", ["prog", *args])
    module.main()
    assert (seen["event_log"], seen["event_log_window"], seen["event_log_sections"]) == (
        False, None, False)
