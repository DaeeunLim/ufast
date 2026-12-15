"""
compare.py — statistical tests of KPI differences between configurations.

Takes the result JSONs of replicated runs, puts them in groups by one setting (a
meta key such as dispatcher, num_oht or load_factor) and tests, for each KPI asked
for, the difference between every group and a baseline group.

Usage:
  ufast-compare results/ --by dispatcher --baseline fifo \\
      --metrics production.completed amhs.avg_delivery_s
  ufast-compare results/ --by num_oht --baseline 100 --equivalence 0.01 \\
      --metrics production.completed
  (or: python3 -m ufast.cosim.compare ...)

Behaviour:
  - Runs are compared only with runs that share all their other settings. When the
    inputs differ in more than the --by setting (say, three rules at four fleet
    sizes), the comparison is made within each combination of the other settings,
    named in the `config` column. A combination without the baseline is left out,
    with a message.
  - --ignore names settings that are not to keep runs apart. If a group then has
    several runs of one seed (three rules at four fleet sizes, --ignore num_oht),
    the value of a seed is the mean of its runs, and every group must have the same
    runs for it; n stays the number of seeds. A note says when the runs compared
    differ in an ignored setting.
  - Two runs with the same seed, one in the group and one in the baseline, are a
    pair. When a group and the baseline have the same seeds, the tests are the
    paired t-test and the Wilcoxon signed-rank test; otherwise (or with
    --unpaired) Welch's t-test and the Mann-Whitney U test, which take the two
    groups as independent.
  - With three or more groups every group is tested against the baseline and the
    p-values are Holm-corrected over those comparisons of one KPI (all that have two
    or more runs on both sides); one overall test is added, Friedman (all groups
    have the same seeds) or Kruskal-Wallis.
  - --equivalence m adds an equivalence test (TOST, two one-sided t-tests) with the
    margin m x |baseline mean|: a small p_tost says the two means differ by less
    than the margin. The baseline mean is estimated from the same runs, so the two
    tests are made on x - (1 - m) y and x - (1 + m) y (for a negative baseline mean,
    with m of the opposite sign).
  - Effect size: Cohen's d_z (paired) or Hedges' g (unpaired).
  - A run that does not have a KPI is left out of the comparison of that KPI, with
    a message (a KPI of a lot class is absent from a run in which no lot of that
    class was finished).
  - Saves stats.csv (one row per metric, configuration and group) and prints the
    rows to the console.

What the p-values are:
  - The t-tests and the confidence interval of the difference assume that the values
    (the differences, when paired) are roughly normal over the seeds. Where the
    values have no spread at all (every pair differs by the same amount, or all
    values of both groups are the same) a t-test cannot be made and p_t and the
    effect size are nan; the interval is then the single value of the difference.
  - The Wilcoxon and Mann-Whitney p-values are exact (ties included) up to 50 runs
    and need no such assumption, but with few seeds they cannot be small: five
    pairs give 0.0625 at best, five against five unpaired 0.0079.
  - The Friedman and Kruskal-Wallis p-values are chi-square approximations, rough
    with fewer than about ten runs a group.
  - p_tost and p_omnibus are not corrected for the number of comparisons. p_tost
    below 0.05 says that both one-sided tests reject at 5%, which is roughly the 90%
    (not the 95%) confidence interval of the difference lying within the margin.
    The test has to show as well that the baseline mean is not zero: a KPI that is
    zero in most runs, or varies over the seeds as much as its mean, cannot be
    shown equivalent even between identical runs.

Uses scipy.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
import warnings
from typing import Any, Dict, List, Optional, Sequence

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # src
if _BASE not in sys.path:
    sys.path.insert(0, _BASE)

from ufast.cosim.aggregate import (  # noqa: E402
    _VOLATILE_META, _flatten, ci95, config_of, default_folder, flat_settings, load_runs,
    path_notes, t975, varying_settings)

NAN = float("nan")

COLUMNS = [
    "metric", "by", "config", "group", "baseline", "n_group", "n_baseline", "paired",
    "mean_group", "mean_baseline", "mean_diff", "rel_diff_pct",
    "diff_ci95_low", "diff_ci95_high",
    "test", "p_t", "p_t_holm", "rank_test", "p_rank", "p_rank_holm",
    "effect_name", "effect", "omnibus", "p_omnibus", "eq_margin", "p_tost",
]

# the rank tests are exact up to this many runs (pairs; both groups together)
EXACT_MAX = 50
# a spread, a difference or a gap between two values below this share of the largest
# value is rounding noise
_NOISE = 1e-12


def _kpis(run: Dict[str, Any]) -> Dict[str, float]:
    """Every KPI of a result by its dotted path."""
    flat: Dict[str, float] = {}
    for section in ("production", "amhs", "equipment", "transport"):
        if section in run:
            _flatten(section, run[section], flat)
    for k, v in run.get("meta", {}).items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            flat[f"meta.{k}"] = float(v)
    return flat


def metric_value(run: Dict[str, Any], path: str) -> Optional[float]:
    """The KPI at a dotted path ('amhs.avg_delivery_s', 'meta.wall_time_s'); None if absent."""
    return _kpis(run).get(path)


def holm(pvals: Sequence[float], family: Optional[int] = None) -> List[float]:
    """Holm-adjusted p-values, in the order given. A p-value that is not a number
    stays so. `family` is the number of comparisons corrected for (default: those
    with a p-value); a comparison without a p-value counts as one that does not
    reject."""
    known = [i for i, p in enumerate(pvals) if not math.isnan(p)]
    size = max(family or 0, len(known))
    adjusted = [NAN] * len(pvals)
    running = 0.0
    for rank, i in enumerate(sorted(known, key=lambda i: pvals[i])):
        running = max(running, min(1.0, (size - rank) * pvals[i]))
        adjusted[i] = running
    return adjusted


def _quiet(test, *args, **kw):
    """Run a scipy test without its warnings (ties, values that are all the same):
    such a test gives a p-value that is not a number, which the table shows."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return test(*args, **kw)


def _approximate(test, *args, **kw):
    """A scipy rank test by its normal approximation, whatever the size of the groups."""
    try:
        return _quiet(test, *args, method="asymptotic", **kw)
    except (TypeError, ValueError):     # older scipy names it otherwise
        return _quiet(test, *args, method="approx", **kw)


def _ranks2(values: Sequence[float], tol: float) -> List[int]:
    """Twice the mid-ranks (whole numbers). A value no more than tol above the one
    before it shares its rank."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0] * len(values)
    start = 0
    for pos in range(1, len(order) + 1):
        if pos == len(order) or values[order[pos]] - values[order[pos - 1]] > tol:
            for i in order[start:pos]:
                ranks[i] = start + pos + 1          # (start + 1) + pos, twice their mean
            start = pos
    return ranks


def _tolerance(values: Sequence[float], scale: Optional[float]) -> float:
    if scale is None:
        scale = max((abs(v) for v in values), default=0.0)
    return _NOISE * (scale or 1.0)


def signed_rank_p(d: Sequence[float], scale: Optional[float] = None) -> float:
    """Two-sided p-value of the Wilcoxon signed-rank test of the differences d. Zero
    differences are left out and equal sizes share their ranks. Exact (every way of
    giving signs to the ranks is counted) up to EXACT_MAX differences. 1 when all
    differences are zero. Differences below 1e-12 of `scale` (default: the largest
    difference) count as zero, or as equal."""
    import numpy as np
    tol = _tolerance(d, scale)
    d = [v for v in d if abs(v) > tol]
    n = len(d)
    if n == 0:
        return 1.0
    if n > EXACT_MAX:
        from scipy import stats
        return float(_approximate(stats.wilcoxon, d).pvalue)
    r2 = _ranks2([abs(v) for v in d], tol)
    w = sum(r for r, v in zip(r2, d) if v > 0)
    ways = np.zeros(sum(r2) + 1, dtype=np.int64)        # ways[s]: sign patterns with rank sum s
    ways[0] = 1
    for r in r2:
        ways[r:] += ways[:-r].copy()
    return min(1.0, 2 * int(min(ways[:w + 1].sum(), ways[w:].sum())) / 2 ** n)


def rank_sum_p(x: Sequence[float], y: Sequence[float], scale: Optional[float] = None) -> float:
    """Two-sided p-value of the Mann-Whitney U (Wilcoxon rank-sum) test. Equal values
    share their ranks. Exact (every way of dividing the runs over the two groups is
    counted) up to EXACT_MAX runs in all. 1 when all values are the same. Values
    closer than 1e-12 of `scale` (default: the largest value) count as equal."""
    import numpy as np
    both = list(x) + list(y)
    n, total = len(x), len(both)
    tol = _tolerance(both, scale)
    if max(both) - min(both) <= tol:
        return 1.0
    if total > EXACT_MAX:
        from scipy import stats
        return float(_approximate(stats.mannwhitneyu, x, y, alternative="two-sided").pvalue)
    r2 = _ranks2(both, tol)
    w = sum(r2[:n])
    # ways[k, s]: choices of k runs with rank sum s
    ways = np.zeros((n + 1, sum(r2) + 1), dtype=np.int64)
    ways[0, 0] = 1
    for r in r2:
        ways[1:, r:] += ways[:-1, :-r].copy()
    dist = ways[n]
    return min(1.0, 2 * int(min(dist[:w + 1].sum(), dist[w:].sum())) / math.comb(total, n))


def _tost(xs: List[float], ys: List[float], m: float, paired: bool, noise: float) -> float:
    """p-value of the equivalence test: is mean(x) within m x mean(y) of mean(y)? The
    larger of the two one-sided tests of mean(x) - (1 - m) mean(y) > 0 and
    mean(x) - (1 + m) mean(y) < 0. nan when there is no spread to test against."""
    from scipy import stats
    ps = []
    for c, upper in ((1 - m, False), (1 + m, True)):
        if paired:
            z = [a - c * b for a, b in zip(xs, ys)]
            est, se, df = statistics.mean(z), statistics.stdev(z) / math.sqrt(len(z)), len(z) - 1
        else:
            nx, ny = len(xs), len(ys)
            ex, ey = statistics.variance(xs) / nx, c * c * statistics.variance(ys) / ny
            est, se = statistics.mean(xs) - c * statistics.mean(ys), math.sqrt(ex + ey)
            df = se ** 4 / (ex ** 2 / (nx - 1) + ey ** 2 / (ny - 1)) if se > noise else 1
        if se <= noise:
            return NAN
        t = est / se
        ps.append(float(stats.t.cdf(t, df)) if upper else float(stats.t.sf(t, df)))
    return max(ps)


def two_group(x: Dict[Any, float], y: Dict[Any, float], equivalence: float = 0.0,
              unpaired: bool = False) -> Dict[str, Any]:
    """Test the difference x - y, x the group and y the baseline (seed -> value)."""
    from scipy import stats
    paired = (not unpaired) and len(x) >= 2 and set(x) == set(y)
    res: Dict[str, Any] = {
        "paired": paired, "n_group": len(x), "n_baseline": len(y),
        "p_t": NAN, "p_rank": NAN, "effect": NAN,
        "diff_ci95_low": None, "diff_ci95_high": None, "eq_margin": None, "p_tost": None,
    }
    if paired:
        seeds = sorted(x, key=str)
        xs, ys = [x[s] for s in seeds], [y[s] for s in seeds]
    else:
        xs, ys = list(x.values()), list(y.values())
    scale = max(abs(v) for v in xs + ys) or 1.0
    noise = _NOISE * scale
    mean_y = statistics.mean(ys)
    if equivalence:
        # a margin relative to a baseline of zero is no margin: no test
        res["eq_margin"], res["p_tost"] = equivalence * abs(mean_y), NAN
    if paired:
        d = [a - b for a, b in zip(xs, ys)]
        md, sd = statistics.mean(d), statistics.stdev(d)
        res.update(mean_diff=md, test="paired t", rank_test="Wilcoxon signed-rank",
                   effect_name="d_z")
        res["p_rank"] = signed_rank_p(d, scale)
        if sd > noise:
            res["diff_ci95_low"], res["diff_ci95_high"] = ci95(d)
            res["p_t"] = float(_quiet(stats.ttest_rel, xs, ys).pvalue)
            res["effect"] = md / sd
        else:                           # every pair differs by the same amount: no t-test
            res["diff_ci95_low"] = res["diff_ci95_high"] = md
    else:
        md = statistics.mean(xs) - mean_y
        res.update(mean_diff=md, test="Welch t", rank_test="Mann-Whitney U", effect_name="g")
        if len(xs) < 2 or len(ys) < 2:  # no spread to test against
            return res
        nx, ny = len(xs), len(ys)
        vx, vy = statistics.variance(xs), statistics.variance(ys)
        se = math.sqrt(vx / nx + vy / ny)
        res["p_rank"] = rank_sum_p(xs, ys, scale)
        if se > noise:
            res["p_t"] = float(_quiet(stats.ttest_ind, xs, ys, equal_var=False).pvalue)
            # Welch-Satterthwaite degrees of freedom
            df = se ** 4 / ((vx / nx) ** 2 / (nx - 1) + (vy / ny) ** 2 / (ny - 1))
            half = t975(df) * se
            res["diff_ci95_low"], res["diff_ci95_high"] = md - half, md + half
            pooled = math.sqrt(((nx - 1) * vx + (ny - 1) * vy) / (nx + ny - 2))
            res["effect"] = md / pooled * (1 - 3 / (4 * (nx + ny) - 9))     # Hedges' g
        else:                           # no spread in either group: no t-test
            res["diff_ci95_low"] = res["diff_ci95_high"] = md
    if equivalence and abs(mean_y) > noise:
        res["p_tost"] = _tost(xs, ys, math.copysign(equivalence, mean_y), paired, noise)
    return res


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _group_order(value):
    """Numbers in numeric order, then the rest by name."""
    if _is_number(value):
        return (0, float(value), "")
    return (1, 0.0, value if isinstance(value, str) else _text(value))


def _group_key(value) -> str:
    """What makes two values of the --by setting the same group: 100 and 100.0 are."""
    return _text(float(value) if _is_number(value) else value)


def _find_group(values: Dict[str, Any], name: str) -> Optional[str]:
    """The group that answers to the name given on the command line: the same text,
    else the same number, else the same text whatever the case."""
    def number(value):
        try:
            return _is_number(value) and float(value) == float(name)
        except ValueError:
            return False
    for match in (lambda v: str(v) == name, number, lambda v: str(v).lower() == name.lower()):
        found = [key for key, v in values.items() if match(v)]
        if found:
            return found[0]
    return None


def _omnibus(groups: Dict[Any, Dict[Any, float]], names: list, unpaired: bool):
    """One test over three or more groups: (name, p-value). The p-value is nan when a
    group has too few runs for the test to say anything."""
    from scipy import stats
    seeds = set(groups[names[0]])
    friedman = not unpaired and all(set(groups[n]) == seeds for n in names)
    try:
        if friedman:
            if len(seeds) < 2:
                return "Friedman", NAN
            cols = [[groups[n][s] for s in sorted(seeds, key=str)] for n in names]
            return "Friedman", float(_quiet(stats.friedmanchisquare, *cols).pvalue)
        if min(len(groups[n]) for n in names) < 2:
            return "Kruskal-Wallis", NAN
        return "Kruskal-Wallis", float(_quiet(stats.kruskal, *[list(groups[n].values())
                                                               for n in names]).pvalue)
    except ValueError:                  # e.g. every value is the same
        return ("Friedman" if friedman else "Kruskal-Wallis"), NAN


def _named(key: str, names: Sequence[str]) -> bool:
    """Is the setting `key` ('vehicle.source') one of the names, or part of one ('vehicle')?"""
    return any(key == n or key.startswith(n + ".") for n in names)


def _setting(meta: Dict[str, Any], path: str):
    """(found, value) of a setting by its name or dotted path ('vehicle.source')."""
    if path in meta:
        return True, meta[path]
    node: Any = meta
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def compare(runs: List[Dict[str, Any]], by: str, metrics: Sequence[str],
            baseline: Optional[str] = None, equivalence: float = 0.0,
            ignore: Sequence[str] = (), unpaired: bool = False) -> List[Dict[str, Any]]:
    """Rows of stats.csv: for each metric and each combination of the other settings,
    every group of `by` against the baseline group."""
    if equivalence < 0 or not math.isfinite(equivalence):
        raise ValueError(f"the equivalence margin must be a positive fraction, not {equivalence!r}")
    if _named(by, sorted(_VOLATILE_META)):
        raise ValueError(f"{by} is not a setting: runs cannot be put in groups by it")
    with_key = [r for r in runs if _setting(r["meta"], by)[0]]
    if not with_key:
        raise ValueError(f"no result has the setting meta.{by}")
    if len(with_key) < len(runs):
        print(f"[compare] left out {len(runs) - len(with_key)} results without meta.{by}")
    block = next((v for v in (_setting(r["meta"], by)[1] for r in with_key)
                  if isinstance(v, dict)), None)
    if block is not None:
        raise ValueError(f"{by} is a block of settings: name one of them"
                         + (f", e.g. {by}.{sorted(block)[0]}" if block else ""))
    for note in path_notes(with_key):
        print(f"[compare] {note}")

    # the settings of each run by dotted name, without the one compared by
    settings = [{k: v for k, v in flat.items() if not _named(k, [by])}
                for flat in flat_settings([config_of(r["meta"]) for r in with_key])]
    for name in ignore:
        if not any(_named(k, [name]) for flat in settings for k in flat):
            if not (_named(name, [by]) or any(_setting(r["meta"], name)[0] for r in with_key)):
                raise ValueError(f"no result has the setting meta.{name} (--ignore)")
            print(f"[compare] note: --ignore {name}: runs are not kept apart by it anyway")

    # the groups, and the baseline: the same one in every comparison
    group_of = [_group_key(_setting(r["meta"], by)[1]) for r in with_key]
    values: Dict[str, Any] = {}
    for g, r in zip(group_of, with_key):
        value = _setting(r["meta"], by)[1]
        if g not in values or isinstance(value, int):       # 100 rather than 100.0
            values[g] = value
    order = sorted(values, key=lambda g: _group_order(values[g]))
    if baseline is None:
        base = order[0]
    else:
        base = _find_group(values, baseline)
        if base is None:
            raise ValueError(f"no result has {by}={baseline} "
                             f"(found: {', '.join(str(values[g]) for g in order)})")

    # runs that share every other setting belong to one comparison
    strata: Dict[str, List[int]] = {}
    for i, flat in enumerate(settings):
        cfg = {k: v for k, v in flat.items() if not _named(k, ignore)}
        strata.setdefault(json.dumps(cfg, ensure_ascii=False, sort_keys=True), []).append(i)
    keys = sorted(strata, key=lambda k: [(name, _group_order(v))    # 60 before 100
                                         for name, v in sorted(json.loads(k).items())])
    labels = dict(zip(keys, varying_settings([json.loads(k) for k in keys])))
    kpis = [_kpis(r) for r in with_key]
    known = {m: any(m in k for k in kpis) for m in metrics}

    rows: List[Dict[str, Any]] = []
    for key in keys:
        members = strata[key]
        where = f" ({labels[key]})" if labels[key] else ""
        names = [g for g in order if any(group_of[i] == g for i in members)]
        if len(names) < 2:
            print(f"[compare] nothing to compare{where}: only {by}={values[names[0]]}")
            continue
        if base not in names:
            print(f"[compare] no {by}={values[base]}{where}: left out")
            continue

        # ignored settings that differ here: between runs of one group (`within`: such
        # runs can be pooled, or paired across the setting), or only from group to group
        def shown(i, k):
            return f"{k}={settings[i][k]}" if k in settings[i] else f"{k}=<absent>"
        ignored = sorted({k for i in members for k in settings[i] if _named(k, ignore)})
        within = [k for k in ignored
                  if any(len({shown(i, k) for i in members if group_of[i] == g}) > 1 for g in names)]
        between = [k for k in ignored
                   if k not in within and len({shown(i, k) for i in members}) > 1]
        if between:
            one = {g: next(i for i in members if group_of[i] == g) for g in names}
            print(f"[compare] note{where}: the groups differ in a setting that is ignored ("
                  + " / ".join(f"{by}={values[g]}: " + "; ".join(shown(one[g], k) for k in between)
                               for g in names)
                  + "): the difference between the groups includes its effect")

        # the runs of each group by seed; with --ignore a seed can have several
        units: Dict[str, Dict[Any, Dict[str, int]]] = {g: {} for g in names}
        for i in members:
            meta = with_key[i]["meta"]
            seed = meta.get("seed", f"no seed {i}")
            pooled = "; ".join(shown(i, k) for k in within) or "(none)"
            runs_of_seed = units[group_of[i]].setdefault(seed, {})
            if pooled in runs_of_seed:
                raise ValueError(
                    f"two results of {by}={values[group_of[i]]}{where} have seed {meta.get('seed')} "
                    f"(the same run saved twice?): {with_key[runs_of_seed[pooled]].get('_path', '?')} "
                    f"and {with_key[i].get('_path', '?')}")
            runs_of_seed[pooled] = i
        sets = {g: {seed: sorted(u) for seed, u in units[g].items()} for g in names}
        pooling = any(len(u) > 1 for g in names for u in sets[g].values())
        if pooling:
            first = next(iter(sets[names[0]].values()))
            for g in names:
                for seed, u in sets[g].items():
                    if u != first:
                        raise ValueError(
                            f"cannot pool over {', '.join(within)}{where}: seed {seed} of "
                            f"{by}={values[g]} has the runs [{' | '.join(u)}], another seed or "
                            f"group has [{' | '.join(first)}]. Every seed of every group must "
                            "have the same runs")
            print(f"[compare] pooled over {', '.join(within)}{where}: the value of a seed is "
                  f"the mean of its {len(first)} runs")
        elif within:
            # one run a seed: is like compared with like?
            for g in names:
                if g == base:
                    continue
                mine = {seed: u[0] for seed, u in sets[g].items()}
                theirs = {seed: u[0] for seed, u in sets[base].items()}
                if not unpaired and set(mine) == set(theirs):
                    odd = [seed for seed in sorted(mine, key=str) if mine[seed] != theirs[seed]]
                    detail = "; ".join(f"seed {seed}: {mine[seed]} against {theirs[seed]}"
                                       for seed in odd[:3])
                    detail += f"; and {len(odd) - 3} more seeds" if len(odd) > 3 else ""
                else:
                    def shares(labels):
                        return {v: labels.count(v) / len(labels) for v in set(labels)}

                    def counts(labels):
                        return ", ".join(f"{labels.count(v)} x {v}" for v in sorted(set(labels)))
                    a, b = list(mine.values()), list(theirs.values())
                    odd = shares(a) != shares(b)
                    detail = f"{counts(a)} against {counts(b)}"
                if odd:
                    print(f"[compare] note{where}: {by}={values[g]} and {values[base]} are "
                          f"compared across a setting that is ignored ({detail}): the difference "
                          "includes its effect")

        # groups whose runs do not have the seeds of the baseline's: said once, not per KPI
        unlike = set()
        if not unpaired:
            for g in names:
                if g != base and set(units[g]) != set(units[base]) \
                        and min(len(units[g]), len(units[base])) >= 2:
                    unlike.add(g)
                    print(f"[compare] {by}={values[g]} and {values[base]}{where} do not have "
                          "the same seeds: not paired")

        for metric in metrics:
            groups: Dict[str, Dict[Any, float]] = {}
            none, emptied = [], []      # groups in which no run has the KPI / no seed is left
            for g in names:
                lacking = []
                for seed, u in units[g].items():
                    vals = [kpis[i].get(metric) for i in u.values()]
                    if any(v is None for v in vals):
                        lacking.append(seed)
                    else:
                        groups.setdefault(g, {})[seed] = statistics.mean(vals)
                if not any(metric in kpis[i] for u in units[g].values() for i in u.values()):
                    none.append(g)
                    continue
                if g not in groups:
                    emptied.append(g)
                if lacking:
                    seeds = ", ".join(str(seed) for seed in sorted(lacking, key=str))
                    if pooling:
                        print(f"[compare] {metric}{where}: {len(lacking)} of {len(units[g])} seeds "
                              f"of {by}={values[g]} left out (seed {seeds}): not all runs of the "
                              "seed have it")
                    else:
                        print(f"[compare] {metric}{where}: {len(lacking)} of {len(units[g])} runs "
                              f"of {by}={values[g]} do not have it (seed {seeds}): left out")
            present = [g for g in names if g in groups]
            why = []
            if none:
                why.append(f"no run of {by}={', '.join(str(values[g]) for g in none)} has it")
            if emptied:
                why.append(f"no seed of {by}={', '.join(str(values[g]) for g in emptied)} is left")
            if base not in groups or len(present) < 2:
                if known[metric]:
                    print(f"[compare] {metric}{where}: not compared, {' and '.join(why)}")
                continue
            if why:
                print(f"[compare] {metric}{where}: {' and '.join(why)}: left out")
            others = [g for g in present if g != base]
            if not unpaired:
                for g in others:
                    if g not in unlike and set(groups[g]) != set(groups[base]) \
                            and min(len(groups[g]), len(groups[base])) >= 2:
                        print(f"[compare] {metric}{where}: {by}={values[g]} and "
                              f"{values[base]} do not have the same seeds: not paired")
            results = [two_group(groups[g], groups[base], equivalence, unpaired) for g in others]
            # corrected for all comparisons that have two or more runs on both sides,
            # also where one of the tests could not be made
            family = sum(min(r["n_group"], r["n_baseline"]) >= 2 for r in results)
            p_t = holm([r["p_t"] for r in results], family)
            p_rank = holm([r["p_rank"] for r in results], family)
            omnibus = _omnibus(groups, present, unpaired) if len(present) >= 3 else ("", None)
            for g, r, pt, pr in zip(others, results, p_t, p_rank):
                mean_base = statistics.mean(groups[base].values())
                rows.append({
                    "metric": metric, "by": by, "config": labels[key],
                    "group": values[g], "baseline": values[base],
                    "n_group": r["n_group"], "n_baseline": r["n_baseline"], "paired": r["paired"],
                    "mean_group": statistics.mean(groups[g].values()),
                    "mean_baseline": mean_base,
                    "mean_diff": r["mean_diff"],
                    "rel_diff_pct": 100 * r["mean_diff"] / abs(mean_base) if mean_base else None,
                    "diff_ci95_low": r["diff_ci95_low"], "diff_ci95_high": r["diff_ci95_high"],
                    "test": r["test"], "p_t": r["p_t"], "p_t_holm": pt,
                    "rank_test": r["rank_test"], "p_rank": r["p_rank"], "p_rank_holm": pr,
                    "effect_name": r["effect_name"], "effect": r["effect"],
                    "omnibus": omnibus[0], "p_omnibus": omnibus[1],
                    "eq_margin": r["eq_margin"], "p_tost": r["p_tost"],
                })
    for metric in metrics:
        if not known[metric]:
            print(f"[compare] {metric}: no result has this KPI"
                  + (" (a meta value that is not a number?)" if metric.startswith("meta.") else ""))
    return rows


def save_stats(rows: List[Dict[str, Any]], path: str) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for row in rows:
            w.writerow({k: "" if v is None else v for k, v in row.items()})
    return path


def print_rows(rows: List[Dict[str, Any]]):
    def p_with_holm(p, adjusted):
        note = "" if math.isnan(p) or adjusted == p else f" (Holm {adjusted:.4g})"
        return f"p={p:.4g}{note}"

    shown = None
    for r in rows:
        head = (r["metric"], r["config"])
        if head != shown:
            shown = head
            print(f"\n{r['metric']}" + (f"  [{r['config']}]" if r["config"] else ""))
            if r["omnibus"]:
                print(f"  {r['omnibus']} test over all groups: p={r['p_omnibus']:.4g}")
        rel = f" ({r['rel_diff_pct']:+.2f}%)" if r["rel_diff_pct"] is not None else ""
        ci = (f" 95% CI [{r['diff_ci95_low']:.4g}, {r['diff_ci95_high']:.4g}]"
              if r["diff_ci95_low"] is not None else "")
        tost = f" | TOST p={r['p_tost']:.4g}" if r["p_tost"] is not None else ""
        print(f"  {r['by']}={r['group']} vs {r['baseline']} (n={r['n_group']}/{r['n_baseline']}): "
              f"diff={r['mean_diff']:+.4g}{rel}{ci}"
              f" | {r['test']} {p_with_holm(r['p_t'], r['p_t_holm'])}"
              f" | {r['rank_test']} {p_with_holm(r['p_rank'], r['p_rank_holm'])}"
              f" | {r['effect_name']}={r['effect']:.2f}{tost}")


def default_out(inputs: Sequence[str], runs: List[Dict[str, Any]]) -> str:
    """<the folder given, or the folder that holds all the inputs>/compare/stats.csv"""
    return os.path.join(default_folder(list(inputs), runs), "compare", "stats.csv")


def main():
    p = argparse.ArgumentParser(
        prog="ufast-compare",
        description="Test KPI differences between groups of replicated runs "
                    "(t-tests, rank tests, Holm correction, equivalence test)")
    p.add_argument("inputs", nargs="+", help="result JSON files/folders/globs")
    p.add_argument("--by", required=True,
                   help="the setting (meta key) that defines the groups, e.g. dispatcher, "
                        "num_oht, vehicle.max_speed_mm_s")
    p.add_argument("--metrics", nargs="+", required=True,
                   help="dotted KPI paths, e.g. production.completed amhs.avg_delivery_s")
    p.add_argument("--baseline", default=None,
                   help="the group every other group is compared with (default: the first)")
    p.add_argument("--equivalence", type=float, default=0.0, metavar="M",
                   help="also test equivalence (TOST) within the margin M x |baseline mean|, "
                        "e.g. 0.01 for 1%%")
    p.add_argument("--ignore", nargs="+", default=[], metavar="KEY",
                   help="settings (meta keys) that do not keep runs apart; if a group then has "
                        "several runs of a seed, their mean is that seed's value")
    p.add_argument("--unpaired", action="store_true",
                   help="do not pair runs by seed (Welch's t-test and Mann-Whitney U)")
    p.add_argument("--out", default=None,
                   help="output file (a name ending in .csv), or a folder to put stats.csv in "
                        "(default: <input folder>/compare/stats.csv; with several inputs, in "
                        "the folder that holds them all)")
    a = p.parse_args()

    runs = load_runs(a.inputs, tag="compare")
    if not runs:
        sys.exit("[compare] no result JSON found")
    print(f"[compare] loaded {len(runs)} results")
    try:
        rows = compare(runs, a.by, a.metrics, a.baseline, a.equivalence, a.ignore, a.unpaired)
    except ValueError as e:
        sys.exit(f"[compare] {e}")
    if not rows:
        sys.exit("[compare] nothing to compare: it takes two or more groups that have the metric "
                 "and share their other settings (see --ignore)")
    out = a.out or default_out(a.inputs, runs)
    if os.path.isdir(out) or not out.lower().endswith(".csv"):
        out = os.path.join(out, "stats.csv")
    print_rows(rows)
    try:
        print(f"\n[compare] saved: {save_stats(rows, out)}")
    except OSError as e:
        sys.exit(f"\n[compare] cannot write {out}: {e}")


if __name__ == "__main__":
    main()
