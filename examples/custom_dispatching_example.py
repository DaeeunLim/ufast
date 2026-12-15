"""
Custom production dispatching rule example: minimum slack.

Return rules:
- Define priority_key(lot, time). Of the lots waiting at a tool, the one with the smallest
  key is processed first. The key is a number or a tuple; time is the simulation time in
  seconds.
- U-FAST places the key behind the start of the sort key that the built-in rules fifo, cr,
  edd, spt and lpt share (Dispatchers.standard_prefix in
  production/dispatching/dispatcher.py). The rule therefore decides only among lots that
  are equal in that part.
- Instead of the function, the file may define a factory (create_dispatching_strategy), a
  variable (DISPATCHING_STRATEGY) or a class (DispatchingStrategy) that gives an object with
  a priority_key(lot, time) method.
- A file that cannot be loaded, or a rule that returns None, stops the run.

Lot attributes a rule can use: deadline_at, release_at, free_since (when it started to wait),
priority, remaining_time (expected processing time still to come), remaining_steps,
actual_step (processing_time.avg(), family, setup_needed). All times are in seconds.
"""


def priority_key(lot, time):
    # slack: time left to the due date minus the processing time still to come
    slack = lot.deadline_at - time - lot.remaining_time
    return slack, lot.free_since
