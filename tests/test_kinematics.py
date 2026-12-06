"""VehicleKinematics — time-optimal accelerate/cruise/decelerate profile over a path."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ufast.cosim.kinematics import VehicleKinematics  # noqa: E402

# SMAT2022 OHTV0: 5 m/s, 2 m/s² up, 3.5 m/s² down (mm units)
KIN = VehicleKinematics(5000.0, 2000.0, 3500.0)


def _close(a, b, tol=1e-9):
    return math.isclose(a, b, rel_tol=tol, abs_tol=tol)


def test_short_link_from_rest_to_rest_is_triangular():
    # peak speed sqrt(2·a·d·s/(a+d)); both ramps take positive time
    v = math.sqrt(2 * 2000 * 3500 * 5000 / 5500)
    assert _close(KIN.path_time([(5000.0, 5000.0)]), v / 2000 + v / 3500)
    assert KIN.path_time([(5000.0, 5000.0)]) > 5000.0 / 5000.0


def test_long_link_from_rest_to_rest_is_trapezoidal():
    cruise = 100000.0 - 5000 ** 2 / 4000 - 5000 ** 2 / 7000
    assert _close(KIN.path_time([(100000.0, 5000.0)]),
                  5000 / 2000 + 5000 / 3500 + cruise / 5000)


def test_split_path_adds_up_and_is_never_faster_than_the_limit():
    edges = [(800.0, 5000.0), (3000.0, 5000.0), (1500.0, 1000.0),
             (12000.0, 5000.0), (400.0, 1000.0), (6000.0, 5000.0)]
    times = KIN.edge_times(edges)
    assert len(times) == len(edges)
    assert _close(sum(times), KIN.path_time(edges))
    for (dist, limit), t in zip(edges, times):
        assert t > 0
        assert t >= dist / min(limit, KIN.max_speed) - 1e-12


def test_matches_a_fine_numeric_profile():
    edges = [(2000.0, 5000.0), (5000.0, 1000.0), (12000.0, 5000.0),
             (500.0, 5000.0), (30000.0, 5000.0), (2000.0, 1000.0)]
    ds = 1.0
    caps = []
    for dist, limit in edges:
        caps += [min(KIN.max_speed, limit)] * int(dist / ds)
    n = len(caps)
    v = [0.0] * (n + 1)
    for i in range(1, n):
        v[i] = min(caps[i - 1], caps[i])
    for i in range(1, n + 1):
        v[i] = min(v[i], math.sqrt(v[i - 1] ** 2 + 2 * 2000 * ds))
    for i in range(n - 1, -1, -1):
        v[i] = min(v[i], math.sqrt(v[i + 1] ** 2 + 2 * 3500 * ds))
    numeric = sum(2 * ds / (v[i] + v[i + 1]) for i in range(n))
    assert _close(KIN.path_time(edges), numeric, tol=1e-5)


def test_single_edge_interface_is_consistent():
    # entering and leaving at the edge limit = pure cruise
    assert _close(KIN.edge_time(5000.0, 5000.0, 5000.0, 5000.0), 1.0)
    # from rest to rest equals the path profile
    assert _close(KIN.edge_time(5000.0, 5000.0, 0.0, 0.0),
                  KIN.path_time([(5000.0, 5000.0)]))
