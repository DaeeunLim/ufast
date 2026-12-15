from ufast.production.classes import Lot, Machine
from ufast.production.randomizer import Randomizer

r = Randomizer()


class Dispatchers:
    
    @staticmethod
    def get_setup(new_setup, machine, actual_step_setup_time, setups):
        if new_setup != '' and machine.current_setup != new_setup:
            if actual_step_setup_time is not None:
                return actual_step_setup_time
            elif (machine.current_setup, new_setup) in setups:
                return setups[(machine.current_setup, new_setup)]
            elif ('', new_setup) in setups:
                return setups[('', new_setup)]
        return 0

    @staticmethod
    def fifo_ptuple_for_lot(lot: Lot, time, machine: Machine = None, setups=None):
        if machine is not None:
            lot.ptuple = (
                0 if machine.min_runs_left is None or machine.min_runs_setup == lot.actual_step.setup_needed else 1,
                0 if lot.cqt_waiting is not None else 1,
                Dispatchers.get_setup(lot.actual_step.setup_needed, machine, lot.actual_step.setup_time, setups),
                -lot.priority, lot.free_since, lot.deadline_at,
            )
            return lot.ptuple
        else:
            return -lot.priority, lot.free_since, lot.deadline_at,

    @staticmethod
    def cr_ptuple_for_lot(lot: Lot, time, machine: Machine = None, setups=None):
        if machine is not None:
            lot.ptuple = (
                0 if machine.min_runs_left is None or machine.min_runs_setup == lot.actual_step.setup_needed else 1,
                0 if lot.cqt_waiting is not None else 1,
                Dispatchers.get_setup(lot.actual_step.setup_needed, machine, lot.actual_step.setup_time, setups),
                -lot.priority, lot.cr(time),
            )
            return lot.ptuple
        else:
            return -lot.priority, lot.cr(time),

    @staticmethod
    def random_ptuple_for_lot(lot: Lot, time, machine: Machine = None, setups=None):
        if machine is not None:
            return (
                0 if machine.min_runs_left is None or machine.min_runs_setup == lot.actual_step.setup_needed else 1,
                0 if lot.cqt_waiting is not None else 1,
                r.random.uniform(0, 99999),
            )
        else:
            return r.random.uniform(0, 99999),

    @staticmethod
    def standard_prefix(lot: Lot, machine: Machine, setups):
        """The start of the sort key that fifo, cr, edd, spt and lpt share.

        In this order: lots that keep a running minimum-run setup, lots whose queue-time
        flag is set, lots that need the shorter setup, lots of the higher priority class.
        A rule decides only among lots that are equal in all four.

        The queue-time flag is `cqt_waiting is not None`, as in fifo and cr. With the
        bundled datasets the first dispatch of a lot in a run sets it and it stays set
        (a step without a queue-time limit has STEP_CQT '' rather than None), so in effect
        it puts lots that have been processed once before lots waiting for their first step.
        """
        return (
            0 if machine.min_runs_left is None or machine.min_runs_setup == lot.actual_step.setup_needed else 1,
            0 if lot.cqt_waiting is not None else 1,
            Dispatchers.get_setup(lot.actual_step.setup_needed, machine, lot.actual_step.setup_time, setups),
            -lot.priority,
        )

    @staticmethod
    def rule(priority_key):
        """Dispatching rule from priority_key(lot, time): the lot with the smallest key goes first.

        The key (a number or a tuple) is placed behind the standard prefix.
        """
        def ptuple_for_lot(lot: Lot, time, machine: Machine = None, setups=None):
            key = priority_key(lot, time)
            if key is None:
                raise TypeError(f"the dispatching rule gave no key (None) for {lot!r}")
            if not isinstance(key, tuple):
                key = (key,)
            if machine is None:
                return (-lot.priority,) + key
            lot.ptuple = Dispatchers.standard_prefix(lot, machine, setups) + key
            return lot.ptuple
        return ptuple_for_lot


def _step_time(lot: Lot):
    """Expected processing time of the step the lot is waiting for."""
    return lot.actual_step.processing_time.avg()


dispatcher_map = {
    'fifo': Dispatchers.fifo_ptuple_for_lot,
    'cr': Dispatchers.cr_ptuple_for_lot,
    'random': Dispatchers.random_ptuple_for_lot,
    # Earliest due date, shortest and longest processing time of the waiting step.
    # Lots that are equal under the rule go in the order they started to wait.
    'edd': Dispatchers.rule(lambda lot, time: (lot.deadline_at, lot.free_since)),
    'spt': Dispatchers.rule(lambda lot, time: (_step_time(lot), lot.free_since)),
    'lpt': Dispatchers.rule(lambda lot, time: (-_step_time(lot), lot.free_since)),
}


RULE_FILE_HELP = ("a dispatching rule file must define priority_key(lot, time), or a "
                  "factory, variable or class that gives an object with such a method")


def as_dispatching_rule(obj):
    """Dispatching rule of an object (or class) with a priority_key(lot, time) method."""
    from ufast.common.strategy_loader import StrategyLoadError
    if isinstance(obj, type):
        obj = obj()
    key = getattr(obj, 'priority_key', None)
    if not callable(key):
        raise StrategyLoadError(f"{type(obj).__name__} object has no priority_key method: "
                                f"{RULE_FILE_HELP}")
    return Dispatchers.rule(key)


def load_custom_dispatcher(path: str):
    """Load the dispatching rule of a .py / .pkl file (--custom-dispatcher).

    A file that cannot be read or holds no rule raises StrategyLoadError.
    """
    from types import ModuleType
    from ufast.common.strategy_loader import (
        StrategyLoadError, _extract_strategy_from_module, load_strategy_source)
    try:
        source = load_strategy_source(path)
        if isinstance(source, ModuleType):
            key = getattr(source, 'priority_key', None)
            if callable(key):
                return Dispatchers.rule(key)
            try:
                source = _extract_strategy_from_module(source, 'dispatching')
            except StrategyLoadError:
                raise StrategyLoadError(f"{path}: {RULE_FILE_HELP}") from None
        return as_dispatching_rule(source)
    except StrategyLoadError:
        raise
    except Exception as e:      # syntax or import error in the file, broken pickle, ...
        raise StrategyLoadError(f"{path}: {type(e).__name__}: {e}") from e
