"""
kinematics.py — OHT acceleration/deceleration kinematics travel-time model.

Reimplements the edge transport-time model of LogiFabSim (Rank & Betker, IFAC 2025;
calculate_edge_travel_time): every edge has a length and a speed limit, and the
vehicle has a maximum speed, an acceleration and a deceleration. A path starts and
ends at rest (speed 0).

Corrections to the original formula:
  - In the triangular case (edge too short to reach the speed limit) the original
    computes the deceleration time as (v_end − v_peak)/d, which is negative: a 5 m
    link from rest to rest takes 0.76 s instead of 2.80 s. Here it is (v_peak − v_end)/d.
  - The original enters every edge at that edge's speed limit, whether or not the
    vehicle can reach it there. Here the speeds at the nodes are made reachable, and
    a route is timed as one continuous profile (below).

Speed profile (time-optimal, bang-bang):
  - On edge i the vehicle may not exceed L_i = min(max_speed, speed_limit_i).
  - At the node between edges i-1 and i the speed is at most min(L_{i-1}, L_i),
    so a vehicle slows down *before* a slower edge and speeds up only after it.
  - A forward pass (v_k² ≤ v_{k-1}² + 2·a·s) and a backward pass
    (v_k² ≤ v_{k+1}² + 2·d·s) make the node speeds reachable.
  - Each edge is then accelerate → cruise at L_i → decelerate, or, if the edge is
    too short to reach L_i, a triangular profile with peak
    v_p = sqrt((2·a·d·s + d·u² + a·w²) / (a + d)).

``edge_times`` returns the time of every edge of one continuous profile, so the
per-section split of a route (AMHSExecutor._split_node_path_by_section) adds up to
exactly ``path_time`` of the whole route.
"""
from __future__ import annotations
import math
from typing import List, Tuple


class VehicleKinematics:
    """Kinematic travel-time calculator based on vehicle specs (max speed / acceleration / deceleration)."""

    def __init__(self, max_speed: float, acceleration: float, deceleration: float):
        self.max_speed = max_speed
        self.acceleration = acceleration
        self.deceleration = deceleration

    def _profile_time(self, s: float, limit: float, u: float, w: float) -> float:
        """Time over a distance s entered at speed u and left at speed w, never above limit.

        u and w must be reachable from each other within s (callers make sure of it).
        """
        if s <= 0:
            return 0.0
        a = self.acceleration
        d = self.deceleration
        v_peak = math.sqrt((2 * a * d * s + d * u * u + a * w * w) / (a + d))
        if v_peak <= limit:
            # triangular: accelerate u → v_peak, then decelerate v_peak → w
            return (v_peak - u) / a + (v_peak - w) / d
        # trapezoidal: accelerate to the limit, cruise, decelerate
        acc_dist = (limit * limit - u * u) / (2 * a)
        dec_dist = (limit * limit - w * w) / (2 * d)
        cruise = s - acc_dist - dec_dist
        return (limit - u) / a + (limit - w) / d + cruise / limit

    def edge_times(self, edges: List[Tuple[float, float]]) -> List[float]:
        """Traversal time of every edge of a path that starts and ends at rest.

        edges: [(distance, speed_limit), ...] in travel order (same units as the spec).
        """
        n = len(edges)
        if n == 0:
            return []
        a = self.acceleration
        d = self.deceleration
        limits = [max(0.0, min(self.max_speed, lim)) for _dist, lim in edges]
        dists = [max(0.0, dist) for dist, _lim in edges]

        # node speeds v[0..n]: rest at both ends, the slower adjacent limit inside
        v = [0.0] * (n + 1)
        for k in range(1, n):
            v[k] = min(limits[k - 1], limits[k])
        for k in range(1, n + 1):   # forward pass — acceleration limit
            v[k] = min(v[k], math.sqrt(v[k - 1] ** 2 + 2 * a * dists[k - 1]))
        for k in range(n - 1, -1, -1):   # backward pass — deceleration limit
            v[k] = min(v[k], math.sqrt(v[k + 1] ** 2 + 2 * d * dists[k]))

        times: List[float] = []
        for i in range(n):
            if dists[i] <= 0:
                times.append(0.0)
            elif limits[i] <= 0:
                times.append(math.inf)
            else:
                times.append(self._profile_time(dists[i], limits[i], v[i], v[i + 1]))
        return times

    def path_time(self, edges: List[Tuple[float, float]]) -> float:
        """Transport time over a whole path that starts and ends at rest."""
        return sum(self.edge_times(edges))

    def edge_time(self, distance: float, speed_limit: float,
                  initial_speed: float, speed_limit_next_edge: float) -> float:
        """Traversal time of a single edge entered at initial_speed.

        The exit speed is speed_limit_next_edge, capped by this edge's own limit and by
        what the vehicle can reach within the edge; the entry speed is capped likewise.
        Kept for callers of the LogiFabSim-style per-edge interface; routes should use
        edge_times/path_time.
        """
        a = self.acceleration
        d = self.deceleration
        limit = max(0.0, min(self.max_speed, speed_limit))
        if distance <= 0:
            return 0.0
        if limit <= 0:
            return math.inf
        s = distance
        u = max(0.0, min(initial_speed, limit))
        w = max(0.0, min(speed_limit_next_edge, limit))
        w = min(w, math.sqrt(u * u + 2 * a * s))
        # entering too fast to slow down to w within the edge: the exit speed is the lowest reachable
        w = max(w, math.sqrt(max(0.0, u * u - 2 * d * s)))
        return self._profile_time(s, limit, u, w)
