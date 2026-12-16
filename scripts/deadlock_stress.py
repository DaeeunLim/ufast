"""A scenario in which deadlocks occur, to check how they are found and handled.

Logistics-only runs (the engine of ufast-fromto, queue congestion model) on the bundled
case1 layout. The bundled From-To demand is multiplied by each of --scales, and every
combination of demand, fleet size (--oht), deadlock check interval (--intervals, in
simulated seconds; 0 = no check) and seed is run once, with the event log on.

    python scripts/deadlock_stress.py
    python scripts/deadlock_stress.py --scales 2 5 --oht 140 160 --intervals 0 10 60 \\
                                      --seeds 0 1 2 3 4

Written to --out (default results/deadlock_stress/):
    fromto_x<scale>.dat     the multiplied demand, about 26 MB each (the bundled file
                            itself is used for 1)
    deadlock_stress.csv     one row per run; a file of that name is emptied at the start
The result files and event logs of the runs are where ufast-fromto puts them, one
folder per run (results/<run_id>/, about 85 MB for the default 24 runs); the `result`
column of the CSV names them, relative to the repository. One row of the CSV is one run of
    ufast-fromto dataset/case1.rail <demand file> --oht N --duration S --seed K
                 --deadlock-check-interval I --event-log
Scenarios that run at the same time need an --out of their own: the demand files and
deadlock_stress.csv are written there.

Columns of a run, besides its settings:
    requested, completed    transports asked for and delivered
    forced                  entries into a full section that a deadlock check forced
    blocked_events          waits of vehicles on a transport at a full section that
                            began during the run
    waiting_at_end          vehicles that stand waiting at a full section when the run ends
    longest_open_wait_s     how long the one of them that has waited longest has waited
    longest_wait_s          the longest wait that ended during the run
    last_delivery_s         time of the last delivery
    last_movement_s         time of the last event other than a transport being asked for
    first_forced_s          time of the first forced entry
    first_forced_needed     yes if the wait which that entry ended never ends in the run
                            without a check, no if it ends there by itself (empty without
                            a forced entry, or when interval 0 is not among the runs)
The columns from waiting_at_end on are read from the event logs.

What the script checks. It exits with 0 if every check holds, with 1 if one fails and
with 2 if it cannot write to --out; any other error ends it with a traceback.
    1. a run without a check (interval 0) forces no entry;
    2. where no run of a demand, fleet and seed forced an entry, the check changes
       nothing: these runs give the same numbers for every interval;
    3. in every event log, no wait at a full section is opened twice or ended without
       having been opened, and the forced entries are those the result counts;
    4. a run with a check is the run without a check, row for row of the event log, up
       to its first forced entry (to the end, if it forced none);
    5. where the run without a check comes to a standstill with every vehicle waiting,
       the run with a check forces its first entry no later than one interval after
       that moment (if the run is long enough for it);
    6. at every forced entry another waiting vehicle is in the section that is entered,
       and another waiting vehicle waits for the section the entering vehicle is in
       (what holds for a vehicle of a circle, as far as the event log can tell);
    7. forced entries come from checks: two times at which entries are forced are at
       least one interval apart, and the first is at least one interval after the
       first wait of the run.
Checks 4 and 5 need the run without a check (interval 0) among the runs. The closing
lines say how many runs, groups or entries each check covered. The checks do not
replace the tests of the search itself (tests/test_queue_model.py,
tests/test_deadlock_check.py): the event log does not show which vehicles of a section
are moving.

What a check does, and what the runs show: a check looks for a circle of waiting
vehicles in which every vehicle waits for a section whose vehicles all wait too, and
lets one vehicle of the circle into its section. In a section that holds several
vehicles such a circle can open by itself, so an entry can be forced that was not
needed (first_forced_needed = no); in a few runs such an entry starts a jam that the
run without a check does not have. Without a check a circle that cannot open stays: its
vehicles, and those that queue up behind them, wait to the end of the run. With a check
vehicles move after each check that finds a circle, but the jam mostly stays; whether
the flow comes back depends on the run. The script names the runs in which a check
delivered fewer transports than no check.
"""
import argparse
import contextlib
import csv
import io
import json
import os
import sys
import time
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from ufast.cosim.amhs import check_deadlock_interval  # noqa: E402
from ufast.cosim.run_fromto import run_fromto  # noqa: E402

RAIL = os.path.join(ROOT, "dataset", "case1.rail")
DEMAND = os.path.join(ROOT, "dataset", "case1_Fromto.dat")
DEFAULT_OUT = os.path.join(ROOT, "results", "deadlock_stress")

COLUMNS = ["demand_scale", "num_oht", "deadlock_check_interval_s", "seed", "requested",
           "completed", "forced", "blocked_events", "waiting_at_end",
           "longest_open_wait_s", "longest_wait_s", "last_delivery_s", "last_movement_s",
           "first_forced_s", "first_forced_needed", "result"]
# what two runs must share when no check forced an entry (check 2)
SAME_WITHOUT_DEADLOCK = ("requested", "completed", "forced", "blocked_events",
                         "waiting_at_end", "longest_open_wait_s", "longest_wait_s",
                         "last_delivery_s", "last_movement_s")


class EventLogError(ValueError):
    """An event log whose rows do not fit together (check 3)."""


def _plain(number: float):
    """2.0 → 2, as it is written in the CSV and in the names of the demand files."""
    return int(number) if float(number).is_integer() else number


def scaled_demand(out_dir: str, scale: float) -> str:
    """Write the From-To file with every rate multiplied by scale and return its path
    (the bundled file for 1). A file of that name is written anew."""
    if scale == 1:
        return DEMAND
    path = os.path.join(out_dir, f"fromto_x{_plain(scale)}.dat")
    partial = path + ".partial"
    with open(DEMAND, encoding="utf-8") as src, open(partial, "w", encoding="utf-8") as dst:
        for line in src:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3:
                parts[2] = repr(float(parts[2]) * scale)
                line = "\t".join(parts) + "\n"
            dst.write(line)
    os.replace(partial, path)
    return path


def read_waits(event_log_path: str, duration_s: float) -> dict:
    """The waits at full sections of one run, from its event log. Raises EventLogError
    if a wait is opened twice or ended without having been opened (check 3)."""
    waiting = {}             # vehicle -> (time its wait began, section waited for, section held)
    longest = 0.0
    forced = outside_circle = 0
    force_times = []         # the different times at which entries are forced
    last_delivery = last_movement = first_wait = None
    with open(event_log_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            event, oht = row["event"], row["oht"]
            if event != "request":
                last_movement = float(row["time_s"])
            if event == "block":
                if oht in waiting:
                    raise EventLogError(f"{oht} waits twice at {row['time_s']} s")
                waiting[oht] = (float(row["time_s"]), row.get("section"),
                                row.get("held_section"))
                if first_wait is None:
                    first_wait = float(row["time_s"])
            elif event in ("resume", "force"):
                if oht not in waiting:
                    raise EventLogError(
                        f"{oht} ends a wait it did not begin at {row['time_s']} s")
                _, target, held = waiting.pop(oht)
                longest = max(longest, float(row["seconds"]))
                if event == "force":
                    forced += 1
                    at = float(row["time_s"])
                    if not force_times or force_times[-1] != at:
                        force_times.append(at)
                    # check 6: one waiting vehicle ahead of it, one behind it
                    ahead = any(theirs == target for _, _, theirs in waiting.values())
                    behind = any(wanted == held for _, wanted, _ in waiting.values())
                    if not (ahead and behind):
                        outside_circle += 1
            elif event == "deliver":
                last_delivery = float(row["time_s"])

    def shown(value):
        return "" if value is None else round(value, 1)

    return {
        "waiting_at_end": len(waiting),
        "longest_open_wait_s": round(max((duration_s - since for since, _, _ in waiting.values()),
                                         default=0.0), 1),
        "longest_wait_s": round(longest, 1),
        "last_delivery_s": shown(last_delivery),
        "last_movement_s": shown(last_movement),
        "first_forced_s": shown(force_times[0] if force_times else None),
        "forced_in_log": forced,
        # not columns of the CSV: what checks 5 to 7 go by
        "forced_outside_circle": outside_circle,
        "force_times": force_times,
        "first_wait": first_wait,
        "last_movement": last_movement,
    }


def first_forced_entry(log_with_check: str, log_without_check: str):
    """Compare the event log of a run with a check with that of the same run without.
    Returns (same, needed). `same`: the two logs have the same rows before the first
    forced entry of the first log, or to the end if it has none (check 4). `needed`:
    whether the wait which that entry ended is never ended in the log without a check;
    None without a forced entry."""
    with open(log_with_check, newline="", encoding="utf-8") as a, \
            open(log_without_check, newline="", encoding="utf-8") as b:
        with_check, without = csv.reader(a), csv.reader(b)
        header = next(with_check)
        same = next(without, None) == header
        event, oht = header.index("event"), header.index("oht")
        for row in with_check:
            if row[event] == "force":
                # the vehicle waits at this point in both runs; does it ever get on?
                needed = not any(other[oht] == row[oht] and other[event] in ("resume", "force")
                                 for other in without)
                return same, needed
            same = same and next(without, None) == row
        return same and next(without, None) is None, None


def one_run(demand_file: str, scale: float, num_oht: int, interval: float, seed: int,
            duration_s: float) -> dict:
    with contextlib.redirect_stdout(io.StringIO()):
        summary = run_fromto(RAIL, demand_file, num_oht=num_oht, sim_duration_s=duration_s,
                             seed=seed, deadlock_check_interval_s=interval,
                             event_log=True, verbose=False)
    with open(summary["result_path"], encoding="utf-8") as f:
        amhs = json.load(f)["amhs"]
    row = {"demand_scale": _plain(scale), "num_oht": num_oht,
           "deadlock_check_interval_s": _plain(interval), "seed": seed,
           "requested": amhs["total_requested_jobs"], "completed": amhs["total_jobs"],
           "forced": amhs["deadlock_forced"], "blocked_events": amhs["blocked_events"],
           "first_forced_needed": "", "duration_s": duration_s,
           "result": os.path.relpath(summary["result_path"], ROOT),
           "event_log": summary["event_log_path"]}
    row.update(read_waits(summary["event_log_path"], duration_s))
    return row


def _name(row) -> str:
    return (f"demand x{row['demand_scale']}, {row['num_oht']} OHTs, seed {row['seed']}, "
            f"interval {row['deadlock_check_interval_s']:g}")


# times in the event log are written to the millisecond
_MS = 0.002


def compare_with_no_check(group, covered=None) -> list:
    """Checks 4 and 5 for the runs of one demand, fleet and seed; fills in
    first_forced_needed. Returns the failures and counts in `covered` the runs each
    check applied to. Nothing is done without a run of interval 0."""
    covered = Counter() if covered is None else covered
    plain = next((row for row in group if row["deadlock_check_interval_s"] == 0), None)
    if plain is None:
        return []
    failures = []
    # the time from which every vehicle waits and nothing moves any more, if there is one
    standstill = None
    if plain["waiting_at_end"] == plain["num_oht"] and plain["last_movement_s"] != "":
        standstill = plain.get("last_movement", plain["last_movement_s"])
    for row in group:
        interval = row["deadlock_check_interval_s"]
        if interval == 0:
            continue
        covered[4] += 1
        same, needed = first_forced_entry(row["event_log"], plain["event_log"])
        if needed is not None:
            row["first_forced_needed"] = "yes" if needed else "no"
        if not same:
            failures.append(f"{_name(row)}: the run differs from the run without a check "
                            + ("before its first forced entry" if needed is not None
                               else "although it forced no entry"))
        if standstill is not None and standstill + interval + _MS < row["duration_s"]:
            covered[5] += 1
            times = row.get("force_times", [])
            if not times or times[0] > standstill + interval + _MS:
                failures.append(
                    f"{_name(row)}: without a check every vehicle waits and nothing moves from "
                    f"{standstill:,.0f} s on, yet "
                    + (f"the first entry was forced only at {times[0]:,.0f} s" if times
                       else "no entry was forced"))
    return failures


def check_rows(rows, covered=None) -> list:
    """Checks 1, 2, 6 and 7 and the count of check 3, as a list of failures; counts in
    `covered` what each check applied to."""
    covered = Counter() if covered is None else covered
    failures = []
    groups = {}
    for row in rows:
        interval = row["deadlock_check_interval_s"]
        covered[3] += 1
        if interval == 0:
            covered[1] += 1
            if row["forced"]:
                failures.append(f"{_name(row)}: {row['forced']} forced entries without a check")
        if row["forced_in_log"] != row["forced"]:
            failures.append(f"{_name(row)}: the event log has {row['forced_in_log']} forced "
                            f"entries, the result {row['forced']}")
        if row["forced_in_log"]:
            covered[6] += row["forced_in_log"]
        if row.get("forced_outside_circle"):
            failures.append(
                f"{_name(row)}: {row['forced_outside_circle']} of {row['forced_in_log']} forced "
                "entries without a waiting vehicle in the section entered and one waiting for "
                "the section left")
        times = row.get("force_times", [])
        if times and interval:
            covered[7] += 1
            if any(later - earlier < interval - _MS for earlier, later in zip(times, times[1:])):
                failures.append(f"{_name(row)}: entries were forced at two times less than "
                                "one interval apart")
            if times[0] < row["first_wait"] + interval - _MS:
                failures.append(
                    f"{_name(row)}: the first entry was forced at {times[0]:,.1f} s, less than "
                    f"one interval after the first wait at {row['first_wait']:,.1f} s")
        groups.setdefault((row["demand_scale"], row["num_oht"], row["seed"]), []).append(row)
    for (scale, num_oht, seed), group in groups.items():
        if any(row["forced"] for row in group) or len(group) < 2:
            continue
        covered[2] += 1
        for row in group[1:]:
            differing = [k for k in SAME_WITHOUT_DEADLOCK if row[k] != group[0][k]]
            if differing:
                failures.append(
                    f"demand x{scale}, {num_oht} OHTs, seed {seed}: no entry was forced, "
                    f"yet interval {row['deadlock_check_interval_s']:g} and "
                    f"{group[0]['deadlock_check_interval_s']:g} differ in {', '.join(differing)}")
    return failures


def fewer_with_a_check(rows) -> list:
    """The runs with a check that delivered fewer transports than the run of the same
    demand, fleet and seed without one, as (row, completed without a check)."""
    plain = {(row["demand_scale"], row["num_oht"], row["seed"]): row["completed"]
             for row in rows if row["deadlock_check_interval_s"] == 0}
    found = []
    for row in rows:
        without = plain.get((row["demand_scale"], row["num_oht"], row["seed"]))
        if row["deadlock_check_interval_s"] and without is not None and row["completed"] < without:
            found.append((row, without))
    return found


CHECKS = (
    (1, "no entry is forced without a check", "run"),
    (2, "the same numbers for every interval where no entry was forced", "group"),
    (3, "no wait is opened twice or ended without being opened, and the forced entries "
        "are those of the result", "event log"),
    (4, "the same event log as without a check up to the first forced entry", "run"),
    (5, "the first entry is forced within one interval of the standstill of the run "
        "without a check", "run"),
    (6, "a waiting vehicle ahead of and behind every forced entry", "forced entry"),
    (7, "forced entries at least one interval apart and after the first wait", "run"),
)


def _interval(text: str) -> float:
    try:
        return check_deadlock_interval(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def _positive(kind):
    def convert(text: str):
        try:
            value = kind(text)
        except ValueError:
            value = 0
        if not 0 < value < float("inf"):
            raise argparse.ArgumentTypeError(f"must be a positive number, not {text!r}")
        return value
    return convert


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Runs a scenario in which deadlocks occur, with several deadlock check "
                    "intervals, and checks the outcome (see the text at the top of this file).")
    p.add_argument("--out", default=DEFAULT_OUT,
                   help="folder for the multiplied demand files and deadlock_stress.csv "
                        "(default: results/deadlock_stress)")
    p.add_argument("--scales", type=_positive(float), nargs="+", default=[1, 2],
                   metavar="FACTOR", help="demand, as a multiple of the bundled From-To "
                                          "table (default: 1 2)")
    p.add_argument("--oht", type=_positive(int), nargs="+", default=[160], metavar="N",
                   help="fleet sizes (default: 160)")
    p.add_argument("--intervals", type=_interval, nargs="+", default=[0, 10, 60, 300],
                   metavar="SECONDS", help="deadlock check intervals; 0 = no check "
                                           "(default: 0 10 60 300)")
    p.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2], metavar="SEED",
                   help="random seeds (default: 0 1 2)")
    p.add_argument("--duration", type=_positive(float), default=3600.0, metavar="SECONDS",
                   help="simulated seconds of every run (default: 3600)")
    return p


def main(argv=None) -> int:
    p = build_parser()
    a = p.parse_args(argv)
    for name in ("scales", "oht", "intervals", "seeds"):
        values = getattr(a, name)
        if len(set(values)) != len(values):
            p.error(f"--{name}: a value is given twice")

    out_csv = os.path.join(a.out, "deadlock_stress.csv")
    try:
        os.makedirs(a.out, exist_ok=True)
        csv_file = open(out_csv, "w", newline="", encoding="utf-8")
    except OSError as e:
        print(f"[deadlock] cannot write to {a.out}: {e}", file=sys.stderr)
        return 2
    with csv_file:
        writer = csv.DictWriter(csv_file, COLUMNS, extrasaction="ignore")
        writer.writeheader()

        total = len(a.scales) * len(a.oht) * len(a.intervals) * len(a.seeds)
        print(f"[deadlock] {total} runs of {a.duration:g} s on {os.path.relpath(RAIL, ROOT)}")
        print("  demand   OHTs  interval  seed | requested  completed  forced | waiting at end  "
              "longest open wait  last delivery  last movement")
        rows, failures, covered = [], [], Counter()
        started = time.time()
        for scale in a.scales:
            try:
                demand_file = scaled_demand(a.out, scale)
            except OSError as e:
                print(f"[deadlock] cannot write the demand file to {a.out}: {e}",
                      file=sys.stderr)
                return 2
            for num_oht in a.oht:
                for seed in a.seeds:
                    group = []
                    for interval in a.intervals:
                        try:
                            row = one_run(demand_file, scale, num_oht, interval, seed,
                                          a.duration)
                        except EventLogError as e:           # check 3
                            failures.append(f"demand x{_plain(scale)}, {num_oht} OHTs, seed "
                                            f"{seed}, interval {interval:g}: {e}")
                            continue
                        group.append(row)

                        def at(value):
                            return "-" if value == "" else f"{value:,.0f}s"
                        print(f"  x{str(_plain(scale)):<6} {num_oht:>5} {interval:>8g}s "
                              f"{seed:>5} | "
                              f"{row['requested']:>9,} {row['completed']:>10,} "
                              f"{row['forced']:>7,} | {row['waiting_at_end']:>14,} "
                              f"{row['longest_open_wait_s']:>17,.0f}s "
                              f"{at(row['last_delivery_s']):>14} "
                              f"{at(row['last_movement_s']):>14}", flush=True)
                    failures += compare_with_no_check(group, covered)
                    writer.writerows(group)      # a group at a time: what is done is kept
                    csv_file.flush()
                    rows += group
        failures += check_rows(rows, covered)
    print(f"[deadlock] {len(rows)} runs in {time.time() - started:.0f} s wall time → {out_csv}")

    checked = [row for row in rows if row["deadlock_check_interval_s"]]
    forcing = [row for row in checked if row["forced"]]
    if not checked:
        print("[deadlock] note: no run had a deadlock check (every interval is 0)")
    else:
        print(f"[deadlock] runs in which an entry was forced: {len(forcing)} of "
              f"{len(checked)} with a check")
        compared = [row for row in forcing if row["first_forced_needed"]]
        if compared:
            needed = sum(row["first_forced_needed"] == "yes" for row in compared)
            print(f"[deadlock] first forced entry of a run: in {needed} of {len(compared)} "
                  "runs the wait it ended never ends without a check")
        if not forcing:
            print("[deadlock] note: no entry was forced in any run, so these runs say nothing "
                  "about how a deadlock is handled (no deadlock occurred, or no check was "
                  "reached before the end of the run)")
    for row, without in fewer_with_a_check(rows):
        print(f"[deadlock] note: {_name(row)}: {row['completed']:,} transports delivered, "
              f"fewer than the {without:,} without a check")
    if failures:
        print(f"[deadlock] FAILED: {len(failures)} check(s) do not hold:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print("[deadlock] checks passed:")
    for number, text, unit in CHECKS:
        count = covered[number]
        scope = (f"{count:,} {unit if count == 1 else _plural(unit)}" if count
                 else "nothing to check in these runs")
        print(f"  {number}. {text} ({scope})")
    return 0


def _plural(unit: str) -> str:
    return unit[:-1] + "ies" if unit.endswith("y") else unit + "s"


if __name__ == "__main__":
    sys.exit(main())
