"""
event_log.py — the event log of a run (--event-log): one CSV row per event, in the
order the simulation handled them, for checking a newly configured model.

Both layers write to the same file, so the rows of a lot read as its story: step
done, transport requested, vehicle assigned, blocked at a section, delivered,
processing started.

  AMHS layer (written by AMHSExecutor)
    request   the production layer (or the from-to demand) asks for a transport
    claim     a circulating vehicle is chosen for the transport; it takes it at its
              next section change
    assign    a vehicle starts on the transport, in `section` (seconds: waited for
              a vehicle)
    block     `section` is full: the vehicle waits in its queue, standing in
              `held_section`
    resume    the wait is over (seconds: waited)
    force     the vehicle is let into a full section to resolve a deadlock
              (seconds: waited)
    deliver   the lot is at its destination (seconds: from assignment to delivery)
    enter     a vehicle enters a section, or sets out in it after standing parked
    park      a vehicle without a transport stops and takes up no room any more
              (enter and park only with --event-log-sections: these rows outnumber
              all others many times over)

  production layer (written by UFastInstance and EventLogPlugin)
    release        a lot enters the fab (step: its first step; lots in the fab at
                   the start are released at time 0 at the step they are at)
    next_step      a lot has finished a step and goes on to `step`
    machine_hold   a machine takes lots of which some are at another node: it is
                   held while they are brought to it (a request for each follows)
    process_start  a machine starts on a lot (seconds: the planned time until the
                   lot is done; a breakdown in between postpones it)
    machine_free   a machine can take the next lots (for many tools before the
                   lots it started are done: their end is their next_step row)
    lot_done       a lot has finished its last step
    breakdown      a machine breaks down (seconds: for how long); the work in
                   progress is postponed by that time
    maintenance    maintenance of a machine by the calendar (seconds: its length);
                   it acts like a breakdown
    maintenance_by_count
                   maintenance that falls due after a number of processed pieces
                   (seconds: its length), written with the batch that reached the
                   number: the machine is free that much later
    static_deliver a transport of the static warm-up ends (seconds: its duration)

Columns: time_s, layer, event, oht, lot, lot_idx, machine, step, from_node, to_node,
section, section_inflight, section_waiting, held_section, pending, seconds. `lot` is
the lot name (shared by the lots of one product) and `lot_idx` the number of the lot;
in a from-to run `lot` is the id of the transport and `lot_idx` is empty. `machine`
is <tool family>#<machine number>. section_inflight / section_waiting are the
vehicles in the section and in its queue, pending the transports waiting for a
vehicle, all at the moment the row is written. docs/output_files.md (section 5)
says how to read the file.
"""
from __future__ import annotations

import csv
import math
import os
from typing import Optional, Tuple

from ufast.production.plugins.interface import IPlugin

COLUMNS = ("time_s", "layer", "event", "oht", "lot", "lot_idx", "machine", "step",
           "from_node", "to_node", "section", "section_inflight", "section_waiting",
           "held_section", "pending", "seconds")


def check_window(window, run_length: Optional[float] = None, unit: str = "") -> Tuple[float, float]:
    """(start, end) of the part of the run to log; None for all of it. run_length,
    in the unit of the window ('days', 'seconds'), is the length of the run: a window
    that starts at or after its end would give an empty log."""
    if window is None:
        return 0.0, math.inf
    try:
        start, end = (float(v) for v in window)
    except (TypeError, ValueError):
        raise ValueError(f"the event log window must be two numbers (start, end), not {window!r}")
    if not (0 <= start < end):          # also refuses nan
        raise ValueError(f"the event log window must be 0 <= start < end, not {start:g} to {end:g}")
    if run_length is not None and start >= run_length:
        raise ValueError(f"the event log window starts at {start:g}, at or after the end of "
                         f"the run ({run_length:g})" + (f"; both are in {unit}" if unit else ""))
    return start, end


class EventLog:
    """Writes the rows. Times are in simulated seconds; the window too."""

    def __init__(self, path: str, window: Optional[Tuple[float, float]] = None,
                 sections: bool = False):
        self.start, self.end = check_window(window)
        self.sections = sections        # also log every section entry
        self.rows = 0
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._file = open(path, "w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._file)
        self._writer.writerow(COLUMNS)

    def covers(self, t: float) -> bool:
        return self.start <= t <= self.end

    def write(self, t: float, layer: str, event: str, *, oht: str = "", lot=None,
              machine=None, step=None, from_node="", to_node="", section=None,
              section_inflight=None, section_waiting=None, held_section=None,
              pending=None, seconds=None):
        if not (self.start <= t <= self.end):
            return
        self.rows += 1
        if lot is None or isinstance(lot, str):     # a from-to transport: its job id
            lot_name, lot_idx = lot or "", ""
        else:
            lot_name, lot_idx = getattr(lot, "name", ""), getattr(lot, "idx", "")
        self._writer.writerow((
            f"{t:.3f}", layer, event, oht, lot_name, lot_idx,
            f"{machine.family}#{machine.idx}" if machine is not None else "",
            getattr(step, "order", "") if step is not None else "",
            from_node or "", to_node or "",
            "" if section is None else section,
            "" if section_inflight is None else section_inflight,
            "" if section_waiting is None else section_waiting,
            "" if held_section is None else held_section,
            "" if pending is None else pending,
            "" if seconds is None else f"{seconds:.3f}",
        ))

    def count(self, unit: str) -> str:
        """The number of rows, for the message that names the file."""
        if self.rows:
            return f"({self.rows:,} events)"
        return f"(0 events: nothing happened in the window, which is in {unit})"

    def close(self, final_path: Optional[str] = None) -> str:
        """Close the file; with final_path, move it there (next to the result file)."""
        if not self._file.closed:
            self._file.close()
        if final_path and final_path != self.path:
            os.replace(self.path, final_path)
            self.path = final_path
        return self.path


def open_event_log(results_dir: str, run_id: str, window=None, sections: bool = False) -> EventLog:
    """Start the log of a run in its result folder. The file is named after the
    result file once that name is known (EventLog.close)."""
    return EventLog(os.path.join(results_dir, run_id, "events.partial.csv"), window, sections)


def add_event_log_args(parser, unit: str):
    """The --event-log options of a runner; unit is the unit of its window ('days', 'seconds')."""
    g = parser.add_argument_group('event log')
    g.add_argument('--event-log', action='store_true',
                   help='write <result>_events.csv: one row per event (transport requested, '
                        'assigned, blocked, resumed, delivered, forced through a deadlock; '
                        'in co-simulation also lot release, next step, machine held for a lot, '
                        'processing start, machine free, breakdown, maintenance), in the order the simulation '
                        'handled them' + (' (not with --engine legacy)' if unit == 'seconds' else ''))
    g.add_argument('--event-log-window', nargs=2, type=float, metavar=('START', 'END'),
                   help=f'log only the events from START to END ({unit} of simulated time)')
    g.add_argument('--event-log-sections', action='store_true',
                   help='also log every entry of a vehicle into a section, idle circulation '
                        'included, and when a vehicle parks (many times more rows)')


def check_event_log_args(parser, args, run_length: Optional[float] = None, unit: str = ""):
    """Stop with a usage error when the --event-log options do not fit together.
    run_length is the length of the run in the unit of the window."""
    if (args.event_log_window is not None or args.event_log_sections) and not args.event_log:
        parser.error("--event-log-window and --event-log-sections need --event-log")
    try:
        check_window(args.event_log_window, run_length, unit)
    except ValueError as e:
        parser.error(str(e))


class EventLogPlugin(IPlugin):
    """The production events the production layer announces to its plugins."""

    def __init__(self, log: EventLog):
        self.log = log
        self._maintenance_logged = {}       # id(machine) -> maintenance intervals written so far

    def _maintenance(self, instance, machine, event):
        """A row for each maintenance of the machine not written yet (seconds: its length)."""
        done = self._maintenance_logged.get(id(machine), 0)
        for start, end in machine.pm_intervals[done:]:
            self.log.write(instance.current_time, "production", event, machine=machine,
                           seconds=end - start)
        self._maintenance_logged[id(machine)] = len(machine.pm_intervals)

    def on_dispatch(self, instance, machine, lots, machine_end_time, lot_end_time):
        now = instance.current_time
        node = instance.machine_node(machine) if hasattr(instance, "machine_node") else ""
        for lot in lots:
            self.log.write(now, "production", "process_start", lot=lot, machine=machine,
                           step=lot.actual_step, to_node=node, seconds=lot_end_time - now)
        # maintenance that falls due after a number of pieces is added to this work:
        # the production layer announces it to no plugin, but records it on the machine
        self._maintenance(instance, machine, "maintenance_by_count")

    def on_machine_free(self, instance, machine):
        self.log.write(instance.current_time, "production", "machine_free", machine=machine)

    def on_lot_done(self, instance, lot):
        self.log.write(instance.current_time, "production", "lot_done", lot=lot)

    def on_breakdown(self, instance, event):
        start, end = event.machine.breakdown_intervals[-1]      # recorded just before the call
        self.log.write(instance.current_time, "production", "breakdown", machine=event.machine,
                       seconds=end - start)

    def on_preventive_maintenance(self, instance, event):
        # maintenance by the calendar: recorded on the machine just before the call
        self._maintenance(instance, event.machine, "maintenance")
