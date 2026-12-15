import math
from typing import Dict, List

from ufast.production.classes import Machine, FileRoute, Lot
from ufast.production.events import BreakdownEvent
from ufast.production.instance import Instance
from ufast.production.randomizer import Randomizer
from ufast.production.tools import get_interval, get_distribution, UniformDistribution, date_time_parse


def check_load_factor(load_factor) -> float:
    try:
        value = float(load_factor)
    except (TypeError, ValueError, OverflowError):
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"load_factor must be a positive number, not {load_factor!r}")
    return value


class FileInstance(Instance):

    def __init__(self, files: Dict[str, List[Dict]], run_to, lot_for_machine, plugins,
                 machine_equipment: Dict[str, List[Dict]] = None, load_factor: float = 1.0):
        self.run_to = float(run_to)
        # Release rate of new lots relative to the dataset: the interval between releases
        # of every order is divided by load_factor. Lots already in the fab at the start
        # (WIP) and the time each lot is given until its due date are not changed.
        self.load_factor = check_load_factor(load_factor)
        machines = []
        machine_id = 0
        r = Randomizer()
        family_locations = {}
        machine_equipment = machine_equipment or {}
        for d_m in files['tool.txt.1l']:
            family = d_m['STNFAM']
            equipment_pool = machine_equipment.get(family, [])
            for i in range(int(d_m['STNQTY'])):
                speed = 1  # r.random.uniform(0.7, 1.3)
                m = Machine(idx=machine_id, d=d_m, speed=speed)
                if equipment_pool:
                    equipment = equipment_pool[i % len(equipment_pool)]
                    m.equipment_id = equipment.get('equipment_id')
                    m.node_name = equipment.get('node')
                family_locations[m.family] = m.loc
                machines.append(m)
                machine_id += 1

        from_to = {(a['FROMLOC'], a['TOLOC']): get_distribution(a['DDIST'], a['DUNITS'], a['DTIME'], a['DTIME2']) for a
                   in files['fromto.txt']}

        pieces = max([a['PIECES'] for a in files['order.txt'] + files['WIP.txt']])
        routes = {}
        route_keys = [key for key in files.keys() if 'route' in key]
        for rk in route_keys:
            route = FileRoute(rk, pieces, files[rk])
            last_loc = None
            for s in route.steps:
                s.family_location = family_locations[s.family]
                key = (last_loc, s.family_location)
                if last_loc is not None and key in from_to:
                    s.transport_time = from_to[key]
                last_loc = s.family_location
            routes[rk] = route

        parts = {p['PART']: p['ROUTEFILE'] for p in files['part.txt']}

        lots = []
        idx = 0
        lot_pre = {}
        for order in files['order.txt']:
            assert pieces == order['PIECES']
            first_release = 0
            release_interval = get_interval(order['REPEAT'], order['RUNITS'])
            if self.load_factor != 1.0:        # the default leaves the dataset's times as they are
                release_interval = release_interval / self.load_factor
                if not math.isfinite(release_interval):
                    raise ValueError(f"load_factor {self.load_factor!r} is too small: the interval "
                                     f"between releases of {order['LOT']} is not a finite time")
            relative_deadline = (date_time_parse(order['DUE']) - date_time_parse(order['START'])).total_seconds()

            for i in range(order['RPT#']):
                rel_time = first_release + i * release_interval
                lot = Lot(idx, routes[parts[order['PART']]], order['PRIOR'], rel_time, relative_deadline, order)
                lots.append(lot)
                lot_pre[lot.name] = relative_deadline
                idx += 1
                if rel_time > run_to:
                    break

        for wip in files['WIP.txt']:
            assert pieces == wip['PIECES']
            first_release = 0
            relative_deadline = (date_time_parse(wip['DUE']) - date_time_parse(wip['START'])).total_seconds()
            if wip['CURSTEP'] < len(routes[parts[wip['PART']]].steps) - 1:
                lot = Lot(idx, routes[parts[wip['PART']]], wip['PRIOR'], first_release, relative_deadline, wip)
                lots.append(lot)
                lot.release_at = lot.deadline_at - lot_pre[lot.name]
            idx += 1

        setups = {(s['CURSETUP'], s['NEWSETUP']): get_interval(s['STIME'], s['STUNITS']) for s in files['setup.txt']}
        setup_min_run = {s['SETUP']: s['MINRUN'] for s in files['setupgrp.txt']}

        downcals = {}
        for dc in files['downcal.txt']:
            downcals[dc['DOWNCALNAME']] = (get_distribution(dc['MTTFDIST'], dc['MTTFUNITS'], dc['MTTF']),
                                           get_distribution(dc['MTTRDIST'], dc['MTTRUNITS'], dc['MTTR']))
        pmcals = {}
        for dc in files['pmcal.txt']:
            pmcals[dc['PMCALNAME']] = (get_distribution('constant', dc['MTBPMUNITS'], dc['MTBPM']),
                                       get_distribution(dc['MTTRDIST'], dc['MTTRUNITS'], dc['MTTR'], dc['MTTR2']))

        breakdowns = []
        for a in files['attach.txt']:
            if a['RESTYPE'] == 'stngrp':
                m_break = [m for m in machines if m.group == a['RESNAME']]
            else:
                m_break = [m for m in machines if m.family == a['RESNAME']]
            distribution = get_distribution(a['FOADIST'], a['FOAUNITS'], a['FOA'])
            if a['CALTYPE'] == 'down':
                is_breakdown = True
                ne, le = downcals[a['CALNAME']]
            else:
                is_breakdown = False
                ne, le = pmcals[a['CALNAME']]
            if distribution is None:
                distribution = ne
            if a['FOAUNITS'] == '':
                for m in m_break:
                    m.piece_per_maintenance.append(ne.c)
                    m.pieces_until_maintenance.append(a['FOA'])
                    m.maintenance_time.append(le)
            else:
                for m in m_break:
                    br = BreakdownEvent(distribution.sample(), le, ne, m, is_breakdown)
                    if not is_breakdown:
                        m.pms.append(br)
                    breakdowns.append(br)

        super().__init__(machines, routes, lots, setups, setup_min_run, breakdowns, lot_for_machine, plugins)
