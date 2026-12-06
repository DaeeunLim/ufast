"""
ufast/cosim/vehicle.py — OHT vehicle specification (VehicleSpec).

Bundles speed, acceleration/deceleration, vehicle length, minimum headway and link
speed limits into one object. Priority: CLI flags > `--vehicle-spec` file > default
file (dataset/vehicle_spec.json) > built-in defaults. The values in the default
file match SMAT2022 OHTV0 (VehicleType.csv).

Internal units are mm / mm/s / mm/s², the same as the rail file. CLI flags take
human-readable units (speed m/s, acceleration m/s², length mm) and are converted here.

Both run modes (co-simulation `ufast-run`, logistics-only `ufast-fromto`) use the
same object, and all values are recorded in the result JSON under meta['vehicle'].
"""
from __future__ import annotations
import csv
import json
import os
from dataclasses import dataclass, asdict, replace
from typing import Any, Dict, Optional

from ufast.paths import DATASET_DIR

DEFAULT_SPEC_FILE = os.path.join(DATASET_DIR, 'vehicle_spec.json')


@dataclass(frozen=True)
class VehicleSpec:
    length_mm: float = 784.0          # vehicle body length
    headway_mm: float = 125.0         # minimum headway
    max_speed_mm_s: float = 5000.0    # maximum speed
    accel_mm_s2: float = 2000.0       # acceleration
    decel_mm_s2: float = 3500.0       # deceleration
    line_speed_mm_s: float = 5000.0   # speed limit on straight links
    curve_speed_mm_s: float = 1000.0  # speed limit on curved links
    # OHT load / unload handling time, uniform [min, max] seconds each. Used only
    # when handling time is switched on (--handling on).
    load_time_min_s: float = 10.0
    load_time_max_s: float = 25.0
    unload_time_min_s: float = 10.0
    unload_time_max_s: float = 25.0
    source: str = 'built-in'

    @property
    def load_time_s(self):
        return (self.load_time_min_s, self.load_time_max_s)

    @property
    def unload_time_s(self):
        return (self.unload_time_min_s, self.unload_time_max_s)

    @property
    def footprint_mm(self) -> float:
        """Vehicle occupancy length for section capacity = body + minimum headway."""
        return self.length_mm + self.headway_mm

    def kinematics(self):
        from ufast.cosim.kinematics import VehicleKinematics
        return VehicleKinematics(self.max_speed_mm_s, self.accel_mm_s2,
                                 self.decel_mm_s2)

    def as_meta(self) -> Dict[str, Any]:
        d = asdict(self)
        d['footprint_mm'] = self.footprint_mm
        return d

    def describe(self) -> str:
        return (f"Vmax {self.max_speed_mm_s / 1000:.2f} m/s, "
                f"accel {self.accel_mm_s2 / 1000:.2f} / decel "
                f"{self.decel_mm_s2 / 1000:.2f} m/s², "
                f"footprint {self.footprint_mm:.0f} mm "
                f"({self.length_mm:.0f} + {self.headway_mm:.0f}), "
                f"limits line {self.line_speed_mm_s / 1000:.1f} / curve "
                f"{self.curve_speed_mm_s / 1000:.1f} m/s [{self.source}]")


_FIELDS = ('length_mm', 'headway_mm', 'max_speed_mm_s', 'accel_mm_s2',
           'decel_mm_s2', 'line_speed_mm_s', 'curve_speed_mm_s',
           'load_time_min_s', 'load_time_max_s',
           'unload_time_min_s', 'unload_time_max_s')
# JSON range keys: "load_time_s": [min, max] → load_time_min_s / load_time_max_s
_RANGE_KEYS = ('load_time_s', 'unload_time_s')


def _num(s) -> float:
    return float(str(s).replace(',', '.'))


def _read_json(path: str) -> Dict[str, float]:
    with open(path, encoding='utf-8') as f:
        raw = json.load(f)
    out = {k: _num(raw[k]) for k in _FIELDS if k in raw}
    for key in _RANGE_KEYS:
        if key in raw:
            lo, hi = raw[key]
            base = key[:-len('_s')]
            out[f'{base}_min_s'] = _num(lo)
            out[f'{base}_max_s'] = _num(hi)
    return out


def _read_smat2022_csv(path: str) -> Dict[str, float]:
    """First row of SMAT2022 VehicleType.csv (tab-separated) → spec. No link speed limits."""
    with open(path, encoding='utf-8-sig') as f:
        row = next(csv.DictReader(f, delimiter='\t'))
    out = {}
    for key, col in (('length_mm', 'SIZE'), ('headway_mm', 'MIN_DISTANCE'),
                     ('max_speed_mm_s', 'MAX_SPEED'),
                     ('accel_mm_s2', 'ACCELERATION'),
                     ('decel_mm_s2', 'DECELERATION')):
        if col in row and str(row[col]).strip():
            out[key] = _num(row[col])
    return out


def load_vehicle_spec(path: Optional[str] = None,
                      overrides: Optional[Dict[str, float]] = None) -> VehicleSpec:
    """Read the spec file (built-in defaults if absent) and apply overrides (mm-unit field names)."""
    spec = VehicleSpec()
    src = path or (DEFAULT_SPEC_FILE if os.path.exists(DEFAULT_SPEC_FILE) else None)
    if src:
        values = (_read_json(src) if src.lower().endswith('.json')
                  else _read_smat2022_csv(src))
        spec = replace(spec, **values, source=os.path.basename(src))
    if overrides:
        clean = {k: _num(v) for k, v in overrides.items()
                 if k in _FIELDS and v is not None}
        if clean:
            spec = replace(spec, **clean, source=spec.source + ' + flags')
    return spec


# ── argparse integration ─────────────────────────────────────
def add_vehicle_args(parser) -> None:
    """Vehicle spec options shared by both runners. Flags > file > default file."""
    g = parser.add_argument_group(
        'vehicle (defaults: dataset/vehicle_spec.json; flags override)')
    g.add_argument('--vehicle-spec', metavar='PATH', default=None,
                   help='vehicle spec file (.json, or SMAT2022 VehicleType.csv)')
    g.add_argument('--oht-speed', type=float, default=None, metavar='M_S',
                   help='max speed [m/s]')
    g.add_argument('--oht-accel', type=float, default=None, metavar='M_S2',
                   help='acceleration [m/s^2]')
    g.add_argument('--oht-decel', type=float, default=None, metavar='M_S2',
                   help='deceleration [m/s^2]')
    g.add_argument('--oht-length', type=float, default=None, metavar='MM',
                   help='vehicle body length [mm]')
    g.add_argument('--oht-headway', type=float, default=None, metavar='MM',
                   help='minimum headway [mm]; section capacity = '
                        'floor(section length / (length + headway))')
    g.add_argument('--line-speed', type=float, default=None, metavar='M_S',
                   help='speed limit on straight links [m/s]')
    g.add_argument('--curve-speed', type=float, default=None, metavar='M_S',
                   help='speed limit on curved links [m/s]')
    g.add_argument('--handling', choices=['off', 'on'], default='off',
                   help='OHT load/unload handling time: each delivery adds a load '
                        'and an unload time drawn from uniform ranges, spent in the '
                        'pickup and destination sections')
    g.add_argument('--load-time', type=float, nargs=2, default=None,
                   metavar=('MIN_S', 'MAX_S'),
                   help='load handling time range [s] (default from the spec: 10 25)')
    g.add_argument('--unload-time', type=float, nargs=2, default=None,
                   metavar=('MIN_S', 'MAX_S'),
                   help='unload handling time range [s] (default from the spec: 10 25)')


def spec_from_args(args) -> VehicleSpec:
    def m(v):        # m → mm
        return None if v is None else v * 1000.0
    overrides = {
        'max_speed_mm_s': m(getattr(args, 'oht_speed', None)),
        'accel_mm_s2': m(getattr(args, 'oht_accel', None)),
        'decel_mm_s2': m(getattr(args, 'oht_decel', None)),
        'length_mm': getattr(args, 'oht_length', None),
        'headway_mm': getattr(args, 'oht_headway', None),
        'line_speed_mm_s': m(getattr(args, 'line_speed', None)),
        'curve_speed_mm_s': m(getattr(args, 'curve_speed', None)),
    }
    for flag in ('load_time', 'unload_time'):
        rng = getattr(args, flag, None)
        if rng is not None:
            overrides[f'{flag}_min_s'], overrides[f'{flag}_max_s'] = rng
    return load_vehicle_spec(getattr(args, 'vehicle_spec', None), overrides)
