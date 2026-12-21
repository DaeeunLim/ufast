"""
Custom machine selection example (ufast-run --custom-machine-selection).

When a lot is ready for its next step, U-FAST chooses the machine the lot is transported
to. The built-in modes (--machine-selection exact / nearest) prefer a free machine that
needs no setup. This example takes the free machine with the shortest driving time,
whether it needs a setup or not. It shows the interface and is not meant as a better
rule: it leads to more setups.

Return rules:
- Define select_machine(lot, candidates, current_node, instance).
- candidates: the machines that may process the next step of the lot (never empty).
- current_node: the rail node the lot is at (None for a lot that was just released).
- The return value is one of the candidates (or its idx).
- Returning None lets the built-in mode (--machine-selection) choose for this lot.
- Returning anything else, or raising an error, ends the run.
"""


class MachineSelectionStrategy:
    def select_machine(self, lot, candidates, current_node, instance):
        free = [m for m in candidates if instance.free_machines[m.idx]]
        if not free or current_node is None:
            return None      # no free machine, or no position yet: the built-in mode chooses

        def driving_time(machine):
            # free-flow driving time [s] from the lot to the machine; the machine idx
            # breaks ties, so that a run can be repeated
            return (instance.transport_time(current_node, instance.machine_node(machine)),
                    machine.idx)

        return min(free, key=driving_time)
