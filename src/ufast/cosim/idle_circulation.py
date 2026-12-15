"""
idle_circulation.py — where idle OHTs circulate: the outermost rails of the layout.

The ring is found from the node coordinates and the links of the rail network only,
so it works for any layout and needs no bay names. It is the boundary of the rail
drawing: the rails that have nothing but the outside of the fab on one side. Dead-end
branches (for example a fab-in or fab-out stub) are left out. The ring is used only
when these rails form a one-way loop.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Set, Tuple

Step = Tuple[str, str]


def _boundary_walk(xy: Dict[str, Tuple[float, float]],
                   adj: Dict[str, Set[str]]) -> List[Step]:
    """Walk once around the outside of the rail drawing, keeping the outside on the right.

    Starts at the lowest node and at every node takes the first rail counter-clockwise
    from the one it arrived on. A dead-end branch is walked out and back.
    """
    # the connected part that holds the most rail
    best: List[str] = []
    best_len = -1.0
    seen: Set[str] = set()
    for start in sorted(adj):
        if start in seen:
            continue
        seen.add(start)
        part, stack = [], [start]
        while stack:
            v = stack.pop()
            part.append(v)
            for w in adj[v]:
                if w not in seen:
                    seen.add(w)
                    stack.append(w)
        length = math.fsum(math.dist(xy[v], xy[w]) for v in part for w in adj[v])
        if length > best_len:
            best, best_len = part, length
    if len(best) < 3:
        return []

    def turn(came_from: Tuple[float, float], v: str, prev: Optional[str] = None) -> str:
        back = math.atan2(came_from[1] - xy[v][1], came_from[0] - xy[v][0])
        choice, smallest = '', math.inf
        for w in sorted(adj[v]):
            angle = (math.atan2(xy[w][1] - xy[v][1], xy[w][0] - xy[v][0]) - back) % math.tau
            if w == prev or (prev is None and angle < 1e-9):
                angle = math.tau          # straight back: only out of a dead end
            if angle < smallest - 1e-12:
                choice, smallest = w, angle
        return choice

    start = min(best, key=lambda n: (xy[n][1], xy[n][0], n))
    first = turn((xy[start][0], xy[start][1] - 1.0), start)
    steps = [(start, first)]
    u, v = start, first
    limit = 2 * sum(len(adj[n]) for n in best) + 2
    while len(steps) <= limit:
        w = turn(xy[u], v, u)
        if (v, w) == steps[0]:
            return steps
        steps.append((v, w))
        u, v = v, w
    return []                               # drawing is not planar: no boundary


def _strong_components(edges: Sequence[Step]) -> List[Set[str]]:
    """Strongly connected components (iterative Kosaraju), in a fixed order."""
    out: Dict[str, List[str]] = {}
    rev: Dict[str, List[str]] = {}
    for a, b in edges:
        out.setdefault(a, []).append(b)
        out.setdefault(b, [])
        rev.setdefault(b, []).append(a)
        rev.setdefault(a, [])

    order: List[str] = []
    seen: Set[str] = set()
    for start in out:
        if start in seen:
            continue
        seen.add(start)
        stack = [(start, iter(out[start]))]
        while stack:
            node, it = stack[-1]
            for nxt in it:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, iter(out[nxt])))
                    break
            else:
                order.append(node)
                stack.pop()

    comps: List[Set[str]] = []
    seen = set()
    for start in reversed(order):
        if start in seen:
            continue
        comp = {start}
        seen.add(start)
        todo = [start]
        while todo:
            for nxt in rev[todo.pop()]:
                if nxt not in seen:
                    seen.add(nxt)
                    comp.add(nxt)
                    todo.append(nxt)
        comps.append(comp)
    return comps


def outer_ring(network) -> Optional[List[str]]:
    """Nodes of the outermost one-way loop, in the direction of travel.

    ``ring[i] → ring[i + 1]`` (and the last node back to the first) are rail links.
    The loop is the longest one that the outermost rails of the largest connected
    part of the layout form in one direction. A node appears twice where the loop
    touches itself. Returns None when the outermost rails do not form a one-way
    loop; idle OHTs then have nowhere to circulate and stay parked.
    """
    nodes = network.nodes
    off = set(getattr(network, 'disabled_nodes', ()))
    xy = {name: (float(n.x), float(n.y)) for name, n in nodes.items()
          if name not in off and getattr(n, 'use', True)}
    rail: Set[Step] = set()                 # directed rail links
    adj: Dict[str, Set[str]] = {}
    for link in network.links:
        a, b = link.from_node, link.to_node
        if a not in xy or b not in xy or xy[a] == xy[b]:
            continue
        rail.add((a, b))
        if getattr(link, 'two_way', False):
            rail.add((b, a))
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)

    steps = _boundary_walk(xy, adj)
    walked = set(steps)
    # a rail walked in both directions is a dead-end branch, not part of the boundary
    steps = [s for s in steps if (s[1], s[0]) not in walked]
    if len(steps) < 3:
        return None

    best: Optional[List[str]] = None
    best_len = 0.0
    for forward in (True, False):           # the loop runs with or against the walk
        legs = [s for s in steps if (s if forward else (s[1], s[0])) in rail]
        comps = _strong_components(legs)
        where = {n: i for i, comp in enumerate(comps) for n in comp}
        size = [0.0] * len(comps)
        for a, b in legs:
            if where[a] == where[b]:
                size[where[a]] += math.dist(xy[a], xy[b])
        if not comps:
            continue
        top = max(range(len(comps)), key=lambda i: (size[i], -i))
        loop = [s for s in legs if where[s[0]] == top and where[s[1]] == top]
        if len(loop) < 3 or size[top] <= best_len:
            continue
        if all(loop[i][1] == loop[(i + 1) % len(loop)][0] for i in range(len(loop))):
            best_len = size[top]
            best = [a for a, _b in loop] if forward else [b for _a, b in reversed(loop)]
    return best


def ring_stops(ring: Sequence[str], network) -> List[int]:
    """Positions on the ring where a circulating OHT ends one leg and starts the next:
    the four corners of the ring."""
    pos = [(float(network.nodes[n].x), float(network.nodes[n].y)) for n in ring]
    stops = {max(range(len(ring)), key=lambda i: (sx * pos[i][0] + sy * pos[i][1], -i))
             for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))}
    if len(stops) < 2:
        stops = {0, len(ring) // 2}
    return sorted(stops)
