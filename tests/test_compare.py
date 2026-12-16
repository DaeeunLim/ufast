"""Statistics over replicated runs: the confidence interval of ufast-aggregate and the
tests of ufast-compare (groups, pairing by seed, Holm correction, equivalence)."""
import csv
import itertools
import json
import math
import statistics
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from scipy import stats  # noqa: E402

from ufast.cosim import aggregate, compare  # noqa: E402
from ufast.cosim.aggregate import aggregate_runs, ci95, save_aggregates  # noqa: E402
from ufast.cosim.compare import COLUMNS, holm, rank_sum_p, signed_rank_p, two_group  # noqa: E402


def _table(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _run(rule, seed, completed, oht=100, delivery=150.0, **meta):
    """A result as ufast-run saves it (the meta as run.py writes it, the KPIs cut down
    to two). Every run has its own run_id, wall time, simulated time and step count."""
    return {
        "meta": {"mode": "production", "run_id": f"2026-01-01_00-00-{seed:02d}_{rule}_{oht}",
                 "dataset_dir": "dataset/HVLM", "rail_file": "dataset/SMAT2022.rail",
                 "dataset_short": "HVLM", "rail_short": "SMAT2022.rail",
                 "days": 7.0, "num_oht": oht, "alpha": 0.05, "seed": seed, "dispatcher": rule,
                 "load_factor": 1.0, "amhs_strategy": "fifo", "congestion_model": "queue",
                 "custom_strategies": {},
                 "vehicle": {"source": "built-in", "max_speed_mm_s": 5000.0, "length_mm": 784.0},
                 "wall_time_s": 10.0 + seed, "sim_time_days": 7.0 + seed * 1e-7,
                 "dispatch_steps": 1000 + 7 * seed + len(rule), **meta},
        "production": {"completed": completed},
        "amhs": {"avg_delivery_s": delivery},
        "_path": f"{rule}_{oht}_s{seed}.json",
    }


def _fromto_run(strategy, seed, rate, **meta):
    """A result as ufast-fromto saves it."""
    return {
        "meta": {"mode": "fromto", "engine": "amhs", "run_id": f"2026-01-02_00-00-{seed:02d}",
                 "rail_file": "dataset/case1.rail", "fromto_file": "dataset/case1_Fromto.dat",
                 "rail_short": "case1.rail", "fromto_short": "case1_Fromto.dat", "num_oht": 10,
                 "sim_duration_s": 3600.0, "seed": seed, "strategy": strategy,
                 "wall_time_s": 1.5 + seed, "sim_time_s": 3599.9 + seed / 100,
                 "events_processed": 9700 + 13 * seed + len(strategy), **meta},
        "transport": {"completion_rate": rate},
        "_path": f"fromto_{strategy}_s{seed}.json",
    }


def _signed_rank_by_counting(d):
    """The exact two-sided Wilcoxon signed-rank p-value: every assignment of signs."""
    d = [v for v in d if v != 0]
    ranks = stats.rankdata([abs(v) for v in d])
    w = sum(r for r, v in zip(ranks, d) if v > 0)
    sums = [sum(r for r, plus in zip(ranks, signs) if plus)
            for signs in itertools.product((False, True), repeat=len(d))]
    return min(1.0, 2 * min(sum(x <= w + 1e-9 for x in sums),
                            sum(x >= w - 1e-9 for x in sums)) / len(sums))


def _rank_sum_by_counting(x, y):
    """The exact two-sided Mann-Whitney p-value: every division of the runs over the groups."""
    ranks = stats.rankdata(list(x) + list(y))
    w = sum(ranks[:len(x)])
    sums = [sum(ranks[i] for i in chosen)
            for chosen in itertools.combinations(range(len(ranks)), len(x))]
    return min(1.0, 2 * min(sum(v <= w + 1e-9 for v in sums),
                            sum(v >= w - 1e-9 for v in sums)) / len(sums))


def _runs(table, **kw):
    """{rule: [value of seed 0, of seed 1, ...]} -> results."""
    return [_run(rule, seed, v, **kw) for rule, vals in table.items() for seed, v in enumerate(vals)]


FIFO = [10.0, 11.0, 10.0, 12.0, 11.0]
EDD = [12.0, 14.0, 11.0, 15.0, 13.0]          # differences to FIFO: 2 3 1 3 2
SPT = [10.5, 11.0, 10.5, 12.5, 11.0]          # differences to FIFO: .5 0 .5 .5 0


# ── ufast-aggregate: confidence interval ─────────────────────────────

def test_the_confidence_interval_is_the_t_interval_of_the_mean():
    low, high = ci95([1.0, 2.0, 3.0, 4.0, 5.0])
    # mean 3, standard deviation sqrt(2.5), t(0.975, 4 degrees of freedom) = 2.776445
    half = 2.776445 * math.sqrt(2.5) / math.sqrt(5)
    assert (low, high) == pytest.approx((3 - half, 3 + half), abs=1e-5)
    assert ci95([4.0]) == (None, None) and ci95([]) == (None, None)
    assert ci95([2.0, 2.0, 2.0]) == (2.0, 2.0)


def test_the_aggregate_gives_the_interval_of_every_kpi(tmp_path):
    groups = aggregate_runs(_runs({"fifo": FIFO}) + [_run("edd", 0, 12.0)])
    by_rule = {g["config"]["dispatcher"]: g for g in groups}
    kpi = by_rule["fifo"]["metrics"]["production.completed"]
    low, high = ci95(FIFO)
    assert (kpi["n"], kpi["mean"]) == (5, 10.8)
    assert (kpi["ci95_low"], kpi["ci95_high"]) == (low, high)
    assert kpi["rel_halfwidth"] == pytest.approx((high - low) / 2 / 10.8)
    assert low < 10.8 < high
    one = by_rule["edd"]["metrics"]["production.completed"]          # one run: no interval
    assert (one["ci95_low"], one["ci95_high"], one["rel_halfwidth"]) == (None, None, None)

    save_aggregates(groups, str(tmp_path))
    rows = _table(tmp_path / "aggregate.csv")
    assert list(rows[0]) == ["group", "dataset", "days", "num_oht", "dispatcher", "n_runs", "seeds",
                             "metric", "mean", "std", "min", "max", "ci95_low", "ci95_high",
                             "rel_halfwidth", "config", "n"]
    row = {(r["dispatcher"], r["metric"]): r for r in rows}
    assert float(row["fifo", "production.completed"]["ci95_low"]) == round(low, 4)
    assert row["edd", "production.completed"]["ci95_low"] == ""
    saved = json.loads(Path(tmp_path / "aggregate.json").read_text(encoding="utf-8"))
    assert {g["config"]["dispatcher"]: g["metrics"]["production.completed"]["ci95_high"]
            for g in saved} == {"fifo": high, "edd": None}


def test_a_kpi_that_some_runs_lack_is_counted_over_the_runs_that_have_it(tmp_path, capsys):
    runs = _runs({"fifo": FIFO})
    for r in runs[:3]:
        r["production"]["hot_cycle_days"] = 2.0 + r["meta"]["seed"] / 1e4
    runs[4]["production"]["once"] = 1.0
    groups = aggregate_runs(runs)
    hot = groups[0]["metrics"]["production.hot_cycle_days"]
    assert (groups[0]["n_runs"], hot["n"]) == (5, 3)
    assert (hot["ci95_low"], hot["ci95_high"]) == ci95([2.0, 2.0001, 2.0002])
    assert groups[0]["metrics"]["production.once"]["ci95_low"] is None
    save_aggregates(groups, str(tmp_path))
    row = {r["metric"]: r for r in _table(tmp_path / "aggregate.csv")}
    assert (row["production.hot_cycle_days"]["n_runs"], row["production.hot_cycle_days"]["n"]) == ("5", "3")
    assert (row["production.once"]["n"], row["production.once"]["ci95_low"]) == ("1", "")
    assert row["production.completed"]["n"] == "5"
    # the half-width relative to the mean keeps four significant digits
    assert float(row["production.hot_cycle_days"]["rel_halfwidth"]) == float(f"{hot['rel_halfwidth']:.4g}")
    assert 0 < hot["rel_halfwidth"] < 0.001
    aggregate.print_summary(groups, ["production.hot_cycle_days", "production.completed"])
    lines = capsys.readouterr().out.splitlines()
    assert [("(in 3 of 5 runs)" in line) for line in lines if "production." in line] == [True, False]


def test_runs_of_one_experiment_are_one_group_wherever_they_were_run(capsys):
    # the same dataset typed with a trailing slash, or addressed from another folder
    runs = _runs({"fifo": FIFO})
    runs[3]["meta"]["dataset_dir"] = "dataset/HVLM/"
    runs[4]["meta"].update(dataset_dir="/home/someone/ufast/dataset/HVLM",
                           rail_file="/home/someone/ufast/dataset/SMAT2022.rail")
    groups = aggregate_runs(runs)
    assert [(g["n_runs"], g["varying"]) for g in groups] == [(5, "")]
    assert "dataset_dir" not in groups[0]["config"] and groups[0]["config"]["dataset_short"] == "HVLM"
    # files of one name from different folders are one input: said, as they could differ
    assert capsys.readouterr().out.splitlines() == [
        "[aggregate] note: HVLM was given as /home/someone/ufast/dataset/HVLM, dataset/HVLM: "
        "taken as the same input (files count by their name)",
        "[aggregate] note: SMAT2022.rail was given as /home/someone/ufast/dataset/SMAT2022.rail, "
        "dataset/SMAT2022.rail: taken as the same input (files count by their name)"]
    aggregate_runs(runs[:4])                    # a trailing slash is not another folder
    assert capsys.readouterr().out == ""
    # another dataset is another experiment; so is another path when the meta has no name for it
    other = _runs({"fifo": FIFO}, dataset_dir="dataset/LVHM", dataset_short="LVHM")
    assert len(aggregate_runs(runs + other)) == 2
    for r in runs:
        del r["meta"]["dataset_short"]
    assert len(aggregate_runs(runs)) == 3
    # what a run counted (its events, its simulated time) is a result, not a setting
    fromto = [_fromto_run("fifo", seed, 0.9 + seed / 100) for seed in range(4)]
    groups = aggregate_runs(fromto)
    assert [g["n_runs"] for g in groups] == [4]
    kpi = groups[0]["metrics"]
    assert kpi["transport.completion_rate"]["ci95_low"] is not None
    assert kpi["meta.events_processed"]["mean"] == pytest.approx(9700 + 13 * 1.5 + 4)
    assert set(kpi) == {"transport.completion_rate", "meta.wall_time_s", "meta.sim_time_s",
                        "meta.events_processed"}
    # the label of a group names what its configuration has
    aggregate.print_summary(aggregate_runs(fromto + [_fromto_run("nearest", 0, 0.95)]), None)
    assert [line for line in capsys.readouterr().out.splitlines() if "[group" in line] == [
        "[group 0] case1_Fromto.dat | OHT=10 | strategy=fifo",
        "[group 1] case1_Fromto.dat | OHT=10 | strategy=nearest"]


def test_the_aggregate_says_in_what_its_groups_differ(tmp_path, capsys):
    runs = (_runs({"fifo": FIFO}) + _runs({"fifo": EDD}, load_factor=1.2)
            + _runs({"fifo": SPT}, load_factor=1.2,
                    vehicle={"source": "vehicle_spec.json", "max_speed_mm_s": 5000.0}))
    groups = aggregate_runs(runs)
    assert sorted(g["varying"] for g in groups) == [
        "load_factor=1.0; vehicle.length_mm=784.0; vehicle.source=built-in",
        "load_factor=1.2; vehicle.length_mm=784.0; vehicle.source=built-in",
        "load_factor=1.2; vehicle.length_mm=<absent>; vehicle.source=vehicle_spec.json"]
    save_aggregates(groups, str(tmp_path))
    rows = _table(tmp_path / "aggregate.csv")
    assert {r["config"] for r in rows} == {g["varying"] for g in groups}
    aggregate.print_summary(groups, ["production.completed"])
    out = capsys.readouterr().out
    assert ("HVLM | days=7.0 | OHT=100 | dispatcher=fifo | strategy=fifo | load_factor=1.2; "
            "vehicle.length_mm=<absent>; vehicle.source=vehicle_spec.json") in out
    assert "95% CI [" in out
    # a setting whose name ends like a column of the heading does not hide that column
    groups = aggregate_runs(_runs({"fifo": FIFO}, measurement_start_days=1.0)
                            + _runs({"fifo": EDD}, measurement_start_days=2.0))
    aggregate.print_summary(groups, ["production.completed"])
    assert ("HVLM | days=7.0 | OHT=100 | dispatcher=fifo | strategy=fifo | "
            "measurement_start_days=2.0") in capsys.readouterr().out
    # groups told apart by the columns the table already has need no extra label
    groups = aggregate_runs(_runs({"fifo": FIFO, "edd": EDD}) + _runs({"fifo": SPT}, oht=60))
    assert [g["varying"] for g in groups] == ["", "", ""]
    # a block that is empty in one group and filled in another: only its entries are named
    groups = aggregate_runs(_runs({"fifo": FIFO}) + _runs(
        {"custom-mine": EDD}, custom_strategies={"dispatcher": "mine.py"}))
    assert sorted(g["varying"] for g in groups) == ["custom_strategies.dispatcher=<absent>",
                                                    "custom_strategies.dispatcher=mine.py"]


# ── ufast-compare: the tests ─────────────────────────────────────────

def test_holm_correction():
    assert holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm([0.5, 0.9]) == [1.0, 1.0] and holm([0.6, 0.9]) == [1.0, 1.0]
    assert holm([0.04, 0.01, 0.03, 0.02]) == pytest.approx([0.06, 0.04, 0.06, 0.06])
    assert holm([0.02]) == [0.02] and holm([]) == []
    # a comparison without a p-value keeps none; whether it counts is for the caller to say
    adjusted = holm([0.02, float("nan"), 0.03])
    assert adjusted[0] == 0.04 and math.isnan(adjusted[1]) and adjusted[2] == 0.04
    adjusted = holm([0.02, float("nan"), 0.03], 3)
    assert adjusted[0] == pytest.approx(0.06) and math.isnan(adjusted[1]) and adjusted[2] == 0.06
    assert holm([0.3, 0.2], 4) == pytest.approx([0.9, 0.8]) and holm([0.02, 0.03], 1) == [0.04, 0.04]


def test_two_groups_with_the_same_seeds_are_tested_as_pairs():
    r = two_group(dict(enumerate(EDD)), dict(enumerate(FIFO)))
    # differences 2 3 1 3 2: mean 2.2, variance 0.7, t = 2.2 / sqrt(0.7 / 5) on 4 degrees of freedom
    t = 2.2 / math.sqrt(0.7 / 5)
    assert (r["paired"], r["test"], r["rank_test"]) == (True, "paired t", "Wilcoxon signed-rank")
    assert (r["n_group"], r["n_baseline"]) == (5, 5)
    assert r["mean_diff"] == pytest.approx(2.2)
    assert r["p_t"] == pytest.approx(2 * stats.t.sf(t, 4)) == pytest.approx(0.004181, abs=1e-6)
    assert r["p_t"] == pytest.approx(stats.ttest_rel(EDD, FIFO).pvalue)
    assert r["p_rank"] == 2 / 2 ** 5             # five pairs, all in one direction
    assert (r["effect_name"], r["effect"]) == ("d_z", pytest.approx(2.2 / math.sqrt(0.7)))
    half = stats.t.ppf(0.975, 4) * math.sqrt(0.7 / 5)
    assert (r["diff_ci95_low"], r["diff_ci95_high"]) == pytest.approx((2.2 - half, 2.2 + half))
    assert (r["eq_margin"], r["p_tost"]) == (None, None)
    # the order of the runs does not matter, the seeds do
    shuffled = {s: EDD[s] for s in (3, 0, 4, 1, 2)}
    assert two_group(shuffled, dict(enumerate(FIFO)))["p_t"] == r["p_t"]


def test_groups_with_other_seeds_are_tested_unpaired():
    x = {10 + i: v for i, v in enumerate(EDD)}
    y = dict(enumerate(FIFO[:4]))
    r = two_group(x, y)
    assert (r["paired"], r["test"], r["rank_test"]) == (False, "Welch t", "Mann-Whitney U")
    assert (r["n_group"], r["n_baseline"]) == (5, 4)
    xs, ys = EDD, FIFO[:4]
    vx, vy = statistics.variance(xs), statistics.variance(ys)
    se = math.sqrt(vx / 5 + vy / 4)
    df = se ** 4 / ((vx / 5) ** 2 / 4 + (vy / 4) ** 2 / 3)
    diff = statistics.mean(xs) - statistics.mean(ys)
    assert r["mean_diff"] == pytest.approx(diff) == pytest.approx(2.25)
    assert r["p_t"] == pytest.approx(2 * stats.t.sf(diff / se, df))
    assert r["p_t"] == pytest.approx(stats.ttest_ind(xs, ys, equal_var=False).pvalue)
    assert r["p_rank"] == pytest.approx(_rank_sum_by_counting(xs, ys))
    half = stats.t.ppf(0.975, df) * se
    assert (r["diff_ci95_low"], r["diff_ci95_high"]) == pytest.approx((diff - half, diff + half))
    pooled = math.sqrt((4 * vx + 3 * vy) / 7)
    assert (r["effect_name"], r["effect"]) == ("g", pytest.approx(diff / pooled * (1 - 3 / 27)))
    # the same seeds, but pairing switched off
    forced = two_group(dict(enumerate(EDD)), dict(enumerate(FIFO)), unpaired=True)
    assert forced["paired"] is False
    assert forced["p_t"] == pytest.approx(stats.ttest_ind(EDD, FIFO, equal_var=False).pvalue)
    assert forced["p_t"] > two_group(dict(enumerate(EDD)), dict(enumerate(FIFO)))["p_t"]


def test_the_rank_tests_are_exact():
    # Wilcoxon signed-rank: ties, zero differences, both directions
    for d in ([2, 3, 1, 3, 2], [0.5, 0, 0.5, 0.5, 0], [1, -2, 3, -4, 5, 6], [1, 1, -1, 2, -2, 2, 3],
              [-0.3, 0.1, 0.1, 0.0, 2.5, -0.1, 0.7, 0.7], [4.0], [-1, -1]):
        assert signed_rank_p(d) == pytest.approx(_signed_rank_by_counting(d)), d
    assert signed_rank_p([-1.0] * 5) == 0.0625 and signed_rank_p([-1.0, -1.0]) == 0.5
    assert signed_rank_p([0.0, 0.0, 0.0]) == 1.0 and signed_rank_p([]) == 1.0
    assert signed_rank_p([1, -1]) == 1.0 and signed_rank_p([2, -2, 2, -2]) == 1.0
    no_ties = [1.5, -0.2, 3.1, 0.7, -0.4, 2.2, 0.9]
    assert signed_rank_p(no_ties) == pytest.approx(stats.wilcoxon(no_ties, method="exact").pvalue)
    # differences that are the same but for rounding share a rank, whatever their size
    for size in (1.0, 1e-6, 1e9):
        d = [size * v for v in (0.1 + 0.2, -0.3, 0.5)]
        assert abs(d[0]) != abs(d[1])
        assert signed_rank_p(d) == pytest.approx(_signed_rank_by_counting([0.3, -0.3, 0.5])) == 0.75
        assert signed_rank_p([size * v for v in (0.31, -0.3, 0.5)]) == 0.5
        assert signed_rank_p([size * v for v in (0.1 + 0.2, 0.3, 1e-14)]) == 0.5     # the last is zero
    # the caller can say what the values are small against
    assert signed_rank_p([0.3, -0.2, 0.1, 1e-11]) == 0.625
    assert signed_rank_p([0.3, -0.2, 0.1, 1e-11], scale=170.6) == signed_rank_p([0.3, -0.2, 0.1]) == 0.75
    # Mann-Whitney: ties within and between the groups
    for x, y in (([10] * 5, [9] * 5), ([3, 3, 3, 4, 4], [2, 2, 3, 2, 2]), (EDD, FIFO[:4]),
                 ([1.0, 2.0], [3.0, 4.0, 5.0, 6.0]), ([5, 5, 5], [5, 5, 5]), (SPT, FIFO)):
        assert rank_sum_p(x, y) == pytest.approx(_rank_sum_by_counting(x, y)), (x, y)
    assert rank_sum_p([10] * 5, [9] * 5) == pytest.approx(2 / math.comb(10, 5))
    assert rank_sum_p([5, 5, 5], [5, 5, 5]) == 1.0
    # values that are the same but for rounding tie
    assert rank_sum_p([0.1 + 0.2, 0.5], [0.3, 0.1]) == pytest.approx(_rank_sum_by_counting(
        [0.3, 0.5], [0.3, 0.1])) == pytest.approx(2 / 3)
    assert rank_sum_p([0.31, 0.5], [0.3, 0.1]) == pytest.approx(1 / 3)
    assert rank_sum_p([1e9 + 1e-6, 1e9], [1e9, 1e9 - 1e-6]) == 1.0
    assert rank_sum_p([1e9 + 1e-6, 1e9], [1e9, 1e9 - 1e-6], scale=1.0) == pytest.approx(2 / 3)
    x, y = [1.5, 3.1, 0.7, 2.2, 6.0], [0.2, 0.4, 0.9, 5.5]
    assert rank_sum_p(x, y) == pytest.approx(
        stats.mannwhitneyu(x, y, alternative="two-sided", method="exact").pvalue)


def test_large_groups_get_the_approximate_rank_tests(monkeypatch):
    d = [1.5, -0.2, 3.1, 0.7, -0.4, 2.2, 0.9, 1.1, -1.3, 0.6, 0.6]
    x, y = [3, 3, 3, 4, 4], [2, 2, 3, 2, 2]
    exact = signed_rank_p(d), rank_sum_p(x, y)
    assert exact == pytest.approx((_signed_rank_by_counting(d), _rank_sum_by_counting(x, y)))
    monkeypatch.setattr(compare, "EXACT_MAX", 10)                   # exact up to and with 10
    assert rank_sum_p(x, y) == exact[1] and signed_rank_p(d[:10]) == pytest.approx(
        _signed_rank_by_counting(d[:10]))
    approximate = stats.wilcoxon(d, method="asymptotic").pvalue
    assert signed_rank_p(d) == pytest.approx(approximate) != pytest.approx(exact[0], rel=0.01)
    monkeypatch.setattr(compare, "EXACT_MAX", 9)
    approximate = stats.mannwhitneyu(x, y, alternative="two-sided", method="asymptotic").pvalue
    assert rank_sum_p(x, y) == pytest.approx(approximate) != pytest.approx(exact[1], rel=0.1)
    # values that are all the same: 1, not what the approximation makes of it
    assert rank_sum_p([5.0] * 6, [5.0] * 6) == 1.0 and signed_rank_p([0.0] * 12) == 1.0


def test_groups_without_spread_or_with_one_run():
    # nothing to make a t-test with; the rank tests still say what they can
    same = two_group({0: 5.0, 1: 6.0}, {0: 5.0, 1: 6.0}, equivalence=0.1)
    assert math.isnan(same["p_t"]) and math.isnan(same["effect"]) and same["p_rank"] == 1.0
    assert (same["mean_diff"], same["diff_ci95_low"], same["diff_ci95_high"]) == (0.0, 0.0, 0.0)
    for values in ([4.0, 5.0], [4.0, 5.0, 3.0, 7.0, 6.0], [4.1, 5.3, 3.7, 7.9, 6.2]):
        # every pair differs by -1: with five pairs the rank test gives 2 / 2^5, not 0
        shifted = two_group(dict(enumerate(values)), {s: v + 1.0 for s, v in enumerate(values)})
        assert math.isnan(shifted["p_t"]) and math.isnan(shifted["effect"])
        assert shifted["p_rank"] == 2 / 2 ** len(values)
        assert shifted["mean_diff"] == pytest.approx(-1.0)
        assert (shifted["diff_ci95_low"], shifted["diff_ci95_high"]) == pytest.approx((-1.0, -1.0))
    # the same but for rounding: no spread either, and the interval is the one value
    for size in (1.0, 1e9):
        x = [size + v for v in (0.3, 1.4, 2.6)]
        noisy = two_group(dict(enumerate(x)), {s: v - 0.2 for s, v in enumerate(x)})
        assert len({a - (a - 0.2) for a in x}) > 1 or size == 1e9
        assert math.isnan(noisy["p_t"]) and math.isnan(noisy["effect"]) and noisy["p_rank"] == 0.25
        assert noisy["diff_ci95_low"] == noisy["diff_ci95_high"] == noisy["mean_diff"]
        assert noisy["mean_diff"] == pytest.approx(0.2, rel=1e-5)
    wobble = two_group({0: 150.3, 1: 160.4, 2: 170.6}, {0: 150.1, 1: 160.2, 2: 170.4})
    assert math.isnan(wobble["p_t"]) and wobble["p_rank"] == 0.25
    flat = two_group({0: 5.0, 1: 5.0}, {2: 7.0, 3: 7.0})
    assert flat["paired"] is False and math.isnan(flat["p_t"]) and math.isnan(flat["effect"])
    assert flat["p_rank"] == pytest.approx(2 / math.comb(4, 2))
    assert (flat["diff_ci95_low"], flat["diff_ci95_high"]) == (-2.0, -2.0)
    equal = two_group({0: 5.0, 1: 5.0}, {2: 5.0, 3: 5.0})
    assert math.isnan(equal["p_t"]) and equal["p_rank"] == 1.0
    single = two_group({0: 5.0}, {0: 7.0}, equivalence=0.1)
    assert single["paired"] is False and single["mean_diff"] == -2.0
    assert all(math.isnan(single[k]) for k in ("p_t", "p_rank", "effect", "p_tost"))
    assert single["diff_ci95_low"] is None and single["eq_margin"] == pytest.approx(0.7)


def test_equivalence_within_a_margin():
    ys = [100.0, 102.0, 98.0, 101.0, 99.0]
    xs = [100.2, 101.9, 98.1, 101.2, 98.9]
    base, close = dict(enumerate(ys)), dict(enumerate(xs))

    def one_sample(z):                  # mean and its standard error
        return statistics.mean(z), statistics.stdev(z) / math.sqrt(len(z))

    r = two_group(close, base, equivalence=0.01)
    assert r["eq_margin"] == pytest.approx(1.0)                      # 1% of the baseline mean 100
    # the margin is 1% of a mean that is itself estimated: the two one-sided tests are of
    # x - 0.99 y > 0 and x - 1.01 y < 0
    low, se_low = one_sample([a - 0.99 * b for a, b in zip(xs, ys)])
    high, se_high = one_sample([a - 1.01 * b for a, b in zip(xs, ys)])
    assert r["p_tost"] == pytest.approx(max(stats.t.sf(low / se_low, 4), stats.t.cdf(high / se_high, 4)))
    assert r["p_tost"] < 0.001 and r["p_t"] > 0.3                    # equivalent, no difference shown
    # a difference of about 2 is outside the 1% margin, inside a 5% margin
    far = {s: v + 2.0 + 0.1 * s for s, v in base.items()}
    assert two_group(far, base, equivalence=0.01)["p_tost"] > 0.95
    wide = two_group(far, base, equivalence=0.05)
    assert wide["eq_margin"] == pytest.approx(5.0) and wide["p_tost"] < 0.001
    # the same for KPIs below zero, and in both directions
    minus = two_group({s: -v for s, v in close.items()}, {s: -v for s, v in base.items()},
                      equivalence=0.01)
    assert (minus["eq_margin"], minus["p_tost"]) == pytest.approx((1.0, r["p_tost"]))
    below = two_group({s: v - 2.0 - 0.1 * s for s, v in base.items()}, base, equivalence=0.01)
    assert below["p_tost"] > 0.95
    # without pairing: Welch's test of the same two combinations
    welch = two_group(close, {10 + s: v for s, v in base.items()}, equivalence=0.03)
    vx, vy = statistics.variance(xs) / 5, statistics.variance(ys) / 5
    ps = []
    for c, tail in ((0.97, stats.t.sf), (1.03, stats.t.cdf)):
        se = math.sqrt(vx + c * c * vy)
        df = se ** 4 / (vx ** 2 / 4 + (c * c * vy) ** 2 / 4)
        ps.append(tail((statistics.mean(xs) - c * statistics.mean(ys)) / se, df))
    assert welch["paired"] is False and welch["p_tost"] == pytest.approx(max(ps))
    assert 0.001 < welch["p_tost"] < 0.05
    # runs that are the same in every seed are equivalent, though no difference can be tested
    twin = two_group(dict(base), base, equivalence=0.01)
    assert math.isnan(twin["p_t"]) and twin["p_tost"] < 1e-6
    # ... if the baseline mean is clearly not zero: for identical runs the test is that test
    rare = {0: 0.0, 1: 14000.0, 2: 0.0, 3: 0.0, 4: 0.0}
    for margin in (0.01, 0.5):
        twin = two_group(dict(rare), rare, equivalence=margin)
        assert twin["p_tost"] == pytest.approx(stats.ttest_1samp(list(rare.values()), 0).pvalue / 2)
        assert twin["p_tost"] > 0.15
    # no test without any spread, nor with a margin relative to a baseline of zero
    assert math.isnan(two_group({0: 5.0, 1: 5.0}, {0: 5.01, 1: 5.01}, equivalence=0.01)["p_tost"])
    zero = two_group({0: 0.0, 1: 0.0, 2: 0.0}, {0: 0.0, 1: 0.0, 2: 0.0}, equivalence=0.01)
    assert zero["eq_margin"] == 0.0 and math.isnan(zero["p_tost"])
    around = two_group({0: 0.1, 1: -0.2, 2: 0.3}, {0: 1.0, 1: -2.0, 2: 1.0}, equivalence=0.5)
    assert around["eq_margin"] == 0.0 and math.isnan(around["p_tost"])


# ── ufast-compare: groups and configurations ─────────────────────────

def test_every_group_is_compared_with_the_baseline():
    rows = compare.compare(_runs({"fifo": FIFO, "edd": EDD, "spt": SPT}), "dispatcher",
                           ["production.completed"], baseline="fifo")
    assert [(r["group"], r["baseline"], r["config"]) for r in rows] == [("edd", "fifo", ""),
                                                                        ("spt", "fifo", "")]
    edd, spt = rows
    alone = two_group(dict(enumerate(EDD)), dict(enumerate(FIFO)))
    assert edd["p_t"] == alone["p_t"] and edd["paired"] is True
    assert (edd["mean_group"], edd["mean_baseline"]) == (13.0, 10.8)
    assert edd["mean_diff"] == pytest.approx(2.2)
    assert edd["rel_diff_pct"] == pytest.approx(100 * 2.2 / 10.8)
    below_zero = compare.compare(_runs({"fifo": [-v for v in FIFO], "edd": [-v for v in EDD]}),
                                 "dispatcher", ["production.completed"], baseline="fifo")[0]
    assert below_zero["mean_diff"] == pytest.approx(-2.2)           # the sign of the difference
    assert below_zero["rel_diff_pct"] == pytest.approx(-100 * 2.2 / 10.8)
    # two comparisons: the smaller p-value is doubled, the larger kept (Holm)
    assert edd["p_t"] < spt["p_t"]
    assert (edd["p_t_holm"], spt["p_t_holm"]) == pytest.approx((2 * edd["p_t"], spt["p_t"]))
    assert spt["p_rank_holm"] >= spt["p_rank"]
    # one test over the three groups; the same seeds everywhere, so Friedman
    cols = [EDD, FIFO, SPT]
    assert {r["omnibus"] for r in rows} == {"Friedman"}
    assert edd["p_omnibus"] == pytest.approx(stats.friedmanchisquare(*cols).pvalue)
    assert set(edd) == set(COLUMNS)
    # the files of a group may come in any order: the seeds are what is lined up
    runs = _runs({"fifo": FIFO, "edd": EDD}) + _runs({"spt": SPT})[::-1]
    mixed = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert mixed[0]["p_omnibus"] == edd["p_omnibus"] and mixed[1]["p_t"] == spt["p_t"]
    assert edd["p_omnibus"] != pytest.approx(stats.friedmanchisquare(EDD, FIFO, SPT[::-1]).pvalue)
    # a comparison in which a test cannot be made still counts for the correction of the others
    same = compare.compare(_runs({"fifo": FIFO, "edd": EDD, "spt": [v + 1.0 for v in FIFO]}),
                           "dispatcher", ["production.completed"], baseline="fifo")
    assert math.isnan(same[1]["p_t"]) and math.isnan(same[1]["p_t_holm"])
    assert same[0]["p_t_holm"] == pytest.approx(2 * edd["p_t"])
    assert (same[0]["p_rank_holm"], same[1]["p_rank_holm"]) == (0.125, 0.125)
    # results that do not say their seed cannot be paired, and are not taken for one run
    runs = _runs({"fifo": FIFO, "edd": EDD})
    for r in runs:
        del r["meta"]["seed"]
    free = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["n_group"], r["n_baseline"], r["paired"]) for r in free] == [(5, 5, False)]
    # without --baseline the first group in order is the baseline
    rows = compare.compare(_runs({"fifo": FIFO, "edd": EDD}), "dispatcher", ["production.completed"])
    assert [(r["group"], r["baseline"], r["omnibus"]) for r in rows] == [("fifo", "edd", "")]
    assert rows[0]["mean_diff"] == pytest.approx(-2.2) and rows[0]["p_t_holm"] == rows[0]["p_t"]


def test_groups_with_other_seeds_get_the_kruskal_wallis_test(capsys):
    runs = _runs({"fifo": FIFO, "edd": EDD}) + [_run("spt", 20 + s, v) for s, v in enumerate(SPT)]
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["group"], r["paired"], r["test"]) for r in rows] == [("edd", True, "paired t"),
                                                                    ("spt", False, "Welch t")]
    assert rows[0]["omnibus"] == "Kruskal-Wallis"
    assert rows[0]["p_omnibus"] == pytest.approx(stats.kruskal(EDD, FIFO, SPT).pvalue)
    # said once for the configuration, not once a KPI
    rows += compare.compare(runs, "dispatcher", ["amhs.avg_delivery_s"], baseline="fifo")
    assert capsys.readouterr().out.splitlines() == [
        "[compare] dispatcher=spt and fifo do not have the same seeds: not paired"] * 2
    compare.compare(runs + _runs({"fifo": FIFO, "edd": EDD}, oht=60)
                    + [_run("spt", 20 + s, v, oht=60) for s, v in enumerate(SPT)], "dispatcher",
                    ["production.completed", "amhs.avg_delivery_s"], baseline="fifo")
    assert capsys.readouterr().out.splitlines() == [
        "[compare] dispatcher=spt and fifo (num_oht=60) do not have the same seeds: not paired",
        "[compare] dispatcher=spt and fifo (num_oht=100) do not have the same seeds: not paired"]
    rows = compare.compare(_runs({"fifo": FIFO, "edd": EDD, "spt": SPT}), "dispatcher",
                           ["production.completed"], baseline="fifo", unpaired=True)
    assert {(r["paired"], r["omnibus"]) for r in rows} == {(False, "Kruskal-Wallis")}
    assert capsys.readouterr().out == ""


def test_no_overall_test_where_a_group_has_too_few_runs():
    # one run a group: with any values the Kruskal-Wallis statistic would be the same
    one_each = compare.compare(_runs({"fifo": FIFO[:1], "edd": EDD[:1], "spt": SPT[:1]}),
                               "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["omnibus"], math.isnan(r["p_omnibus"]), math.isnan(r["p_t"])) for r in one_each] == [
        ("Friedman", True, True)] * 2
    runs = _runs({"fifo": FIFO, "edd": EDD}) + [_run("spt", 9, 10.5)]
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["group"], r["omnibus"], math.isnan(r["p_omnibus"])) for r in rows] == [
        ("edd", "Kruskal-Wallis", True), ("spt", "Kruskal-Wallis", True)]
    assert not math.isnan(rows[0]["p_t"]) and math.isnan(rows[1]["p_t"])
    # groups whose values are all the same
    rows = compare.compare(_runs({"fifo": [3.0] * 4, "edd": [3.0] * 4, "spt": [3.0] * 4}),
                           "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["omnibus"], math.isnan(r["p_omnibus"]), r["p_rank"]) for r in rows] == [
        ("Friedman", True, 1.0)] * 2


def test_runs_are_compared_only_within_the_same_other_settings(capsys):
    runs = (_runs({"fifo": FIFO, "edd": EDD}) + _runs({"fifo": EDD, "edd": FIFO}, oht=60))
    # the same experiment from another folder is still the same experiment
    runs[1]["meta"]["dataset_dir"] = "dataset/HVLM/"
    runs[7]["meta"].update(dataset_dir="/data/HVLM", rail_file="/data/SMAT2022.rail")
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["config"], r["group"], round(r["mean_diff"], 6)) for r in rows] == [
        ("num_oht=60", "edd", -2.2), ("num_oht=100", "edd", 2.2)]         # 60 before 100
    assert all(r["n_group"] == 5 and r["paired"] for r in rows)
    assert rows[0]["p_t"] == pytest.approx(stats.ttest_rel(EDD, FIFO).pvalue)
    assert capsys.readouterr().out.splitlines() == [
        "[compare] note: HVLM was given as /data/HVLM, dataset/HVLM: taken as the same input "
        "(files count by their name)",
        "[compare] note: SMAT2022.rail was given as /data/SMAT2022.rail, dataset/SMAT2022.rail: "
        "taken as the same input (files count by their name)"]
    # ... and can be compared by the folder, if the two are not the same after all
    rows = compare.compare(_runs({"fifo": FIFO}) + _runs({"fifo": EDD}, dataset_dir="variants/B/HVLM"),
                           "dataset_dir", ["production.completed"], baseline="dataset/HVLM")
    assert [(r["group"], r["n_group"], r["paired"], round(r["mean_diff"], 6)) for r in rows] == [
        ("variants/B/HVLM", 5, True, 2.2)]
    assert "note: HVLM was given as dataset/HVLM, variants/B/HVLM" in capsys.readouterr().out
    # a setting inside a block of the meta keeps runs apart too, under its dotted name
    runs = _runs({"fifo": FIFO, "edd": EDD}) + _runs(
        {"fifo": SPT, "edd": EDD}, vehicle={"source": "vehicle_spec.json", "max_speed_mm_s": 4000.0,
                                            "length_mm": 784.0})
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert [r["config"] for r in rows] == [
        "vehicle.max_speed_mm_s=4000.0; vehicle.source=vehicle_spec.json",
        "vehicle.max_speed_mm_s=5000.0; vehicle.source=built-in"]
    rows = compare.compare(runs, "vehicle.max_speed_mm_s", ["production.completed"], baseline="5000",
                           ignore=["vehicle.source"])
    assert [(r["config"], r["group"], r["baseline"], r["paired"]) for r in rows] == [
        ("dispatcher=edd", 4000.0, 5000.0, True), ("dispatcher=fifo", 4000.0, 5000.0, True)]
    assert [r["mean_diff"] for r in rows] == pytest.approx([0.0, 0.3])       # SPT against FIFO
    # a block of settings is not one setting
    with pytest.raises(ValueError, match="vehicle is a block of settings: name one of them, "
                                         "e.g. vehicle.length_mm"):
        compare.compare(runs, "vehicle", ["production.completed"])


def test_settings_can_be_ignored(capsys):
    # a setting that follows from the rule would split the groups; --ignore joins them,
    # and the runs are still paired by seed
    runs = _runs({"fifo": FIFO}) + _runs({"custom-mine": EDD},
                                         custom_strategies={"dispatcher": "mine.py"})
    assert compare.compare(runs, "dispatcher", ["production.completed"]) == []
    assert capsys.readouterr().out.splitlines() == [
        "[compare] nothing to compare (custom_strategies.dispatcher=mine.py): only "
        "dispatcher=custom-mine",
        "[compare] nothing to compare (custom_strategies.dispatcher=<absent>): only dispatcher=fifo"]
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo",
                           ignore=["custom_strategies"])
    assert [(r["group"], r["config"], r["paired"], r["n_group"]) for r in rows] == [
        ("custom-mine", "", True, 5)]
    assert rows[0]["p_t"] == pytest.approx(stats.ttest_rel(EDD, FIFO).pvalue)
    assert capsys.readouterr().out.splitlines() == [
        "[compare] note: the groups differ in a setting that is ignored (dispatcher=custom-mine: "
        "custom_strategies.dispatcher=mine.py / dispatcher=fifo: custom_strategies.dispatcher="
        "<absent>): the difference between the groups includes its effect"]
    # ... also when the runs are pooled over another setting at the same time
    both = runs + _runs({"fifo": SPT}, oht=60) + _runs(
        {"custom-mine": EDD}, oht=60, custom_strategies={"dispatcher": "mine.py"})
    rows = compare.compare(both, "dispatcher", ["production.completed"], baseline="fifo",
                           ignore=["custom_strategies", "num_oht"])
    assert [(r["n_group"], r["n_baseline"], r["paired"]) for r in rows] == [(5, 5, True)]
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2 and "the groups differ in a setting that is ignored" in out[0]
    assert out[1] == "[compare] pooled over num_oht: the value of a seed is the mean of its 2 runs"
    # so is a whole block, or one setting of it
    runs = _runs({"fifo": FIFO}) + _runs({"edd": EDD}, vehicle={
        "source": "flags", "max_speed_mm_s": 5000.0, "length_mm": 784.0})
    for name in ("vehicle", "vehicle.source"):
        rows = compare.compare(runs, "dispatcher", ["production.completed"], ignore=[name])
        assert [(r["group"], r["baseline"], r["paired"]) for r in rows] == [("fifo", "edd", True)]
    # the groups differ in the fleet size as well: said, not hidden
    runs = _runs({"fifo": FIFO}, oht=60) + _runs({"edd": EDD})
    capsys.readouterr()
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo",
                           ignore=["num_oht"])
    assert [(r["paired"], r["config"]) for r in rows] == [(True, "")]
    assert capsys.readouterr().out.splitlines() == [
        "[compare] note: the groups differ in a setting that is ignored (dispatcher=edd: "
        "num_oht=100 / dispatcher=fifo: num_oht=60): the difference between the groups "
        "includes its effect"]
    for name in ("num_ohts", "num", "oht"):                 # the whole name, or a block
        with pytest.raises(ValueError, match=rf"no result has the setting meta.{name} \(--ignore\)"):
            compare.compare(runs, "dispatcher", ["production.completed"], ignore=[name])
    # what does not keep runs apart anyway can be named without harm
    rows = compare.compare(_runs({"fifo": FIFO, "edd": EDD}), "dispatcher", ["production.completed"],
                           ignore=["dataset_dir", "seed", "dispatcher", "wall_time_s"])
    assert len(rows) == 1 and capsys.readouterr().out.splitlines() == [
        f"[compare] note: --ignore {name}: runs are not kept apart by it anyway"
        for name in ("dataset_dir", "seed", "dispatcher", "wall_time_s")]


def test_a_note_says_when_runs_are_compared_across_an_ignored_setting(capsys):
    def at(rule, values, fleet):
        return [_run(rule, s, v, oht=fleet[s]) for s, v in enumerate(values)]

    def notes(runs, **kw):
        rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo",
                               ignore=["num_oht"], **kw)
        assert [(r["n_group"], r["n_baseline"]) for r in rows] == [(5, 5)]
        return capsys.readouterr().out.splitlines()

    # both rules at both fleet sizes, but not in the same seeds: every pair is across fleets
    crossed = at("fifo", FIFO, [60, 60, 60, 100, 100]) + at("edd", EDD, [100, 100, 100, 60, 60])
    assert notes(crossed) == [
        "[compare] note: dispatcher=edd and fifo are compared across a setting that is ignored "
        "(seed 0: num_oht=100 against num_oht=60; seed 1: num_oht=100 against num_oht=60; "
        "seed 2: num_oht=100 against num_oht=60; and 2 more seeds): the difference includes its "
        "effect"]
    one = at("fifo", FIFO, [60, 60, 60, 100, 100]) + at("edd", EDD, [60, 60, 100, 100, 100])
    assert notes(one) == [
        "[compare] note: dispatcher=edd and fifo are compared across a setting that is ignored "
        "(seed 2: num_oht=100 against num_oht=60): the difference includes its effect"]
    # like with like in every seed: nothing to say
    assert notes(at("fifo", FIFO, [60, 60, 60, 100, 100]) + at("edd", EDD, [60, 60, 60, 100, 100])) == []
    # not paired: the shares of the two groups are what counts
    assert notes(crossed, unpaired=True) == [
        "[compare] note: dispatcher=edd and fifo are compared across a setting that is ignored "
        "(3 x num_oht=100, 2 x num_oht=60 against 2 x num_oht=100, 3 x num_oht=60): the difference "
        "includes its effect"]
    swapped = at("fifo", FIFO, [60, 60, 60, 100, 100]) + at("edd", EDD, [100, 100, 60, 60, 60])
    assert notes(swapped, unpaired=True) == []


def test_pooling_over_a_setting_keeps_the_seed_as_the_unit(capsys):
    # two rules at two fleet sizes, pooled over the fleet size: a seed's value is the mean
    # of its two runs, and there are five seeds, not ten runs
    runs = _runs({"fifo": FIFO, "edd": EDD}) + _runs({"fifo": SPT, "edd": EDD}, oht=60)
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo",
                           ignore=["num_oht"])
    pooled = [(f + s) / 2 for f, s in zip(FIFO, SPT)]
    assert [(r["config"], r["n_group"], r["n_baseline"], r["paired"]) for r in rows] == [
        ("", 5, 5, True)]
    assert rows[0]["mean_baseline"] == pytest.approx(statistics.mean(pooled))
    assert rows[0]["mean_group"] == pytest.approx(statistics.mean(EDD))
    assert rows[0]["p_t"] == pytest.approx(stats.ttest_rel(EDD, pooled).pvalue)
    assert capsys.readouterr().out.splitlines() == [
        "[compare] pooled over num_oht: the value of a seed is the mean of its 2 runs"]
    # a group without the runs the others have cannot be pooled with them
    with pytest.raises(ValueError, match=r"cannot pool over num_oht: seed 0 of dispatcher=spt has "
                                         r"the runs \[num_oht=100\], another seed or group has "
                                         r"\[num_oht=100 \| num_oht=60\]"):
        compare.compare(runs + _runs({"spt": SPT}), "dispatcher", ["production.completed"],
                        baseline="fifo", ignore=["num_oht"])
    with pytest.raises(ValueError, match="cannot pool over num_oht"):
        compare.compare(runs[:-1], "dispatcher", ["production.completed"], ignore=["num_oht"])
    # the same run twice is still refused
    with pytest.raises(ValueError, match=r"two results of dispatcher=fifo have seed 2 \(the same "
                                         r"run saved twice\?\): fifo_60_s2.json and fifo_60_s2.json"):
        compare.compare(runs + [_run("fifo", 2, 9.0, oht=60)], "dispatcher",
                        ["production.completed"], ignore=["num_oht"])
    # a KPI one of a seed's runs lacks: that seed is left out, and the message counts seeds
    del runs[2]["production"]["completed"]
    capsys.readouterr()
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo",
                           ignore=["num_oht"])
    assert (rows[0]["n_group"], rows[0]["n_baseline"], rows[0]["paired"]) == (5, 4, False)
    assert capsys.readouterr().out.splitlines() == [
        "[compare] pooled over num_oht: the value of a seed is the mean of its 2 runs",
        "[compare] production.completed: 1 of 5 seeds of dispatcher=fifo left out (seed 2): not all "
        "runs of the seed have it",
        "[compare] production.completed: dispatcher=edd and fifo do not have the same seeds: not paired"]
    # no seed left, though some runs have the KPI: that is what is said
    for r in runs:
        if r["meta"]["dispatcher"] == "edd" and r["meta"]["num_oht"] == 60:
            del r["production"]["completed"]
    assert compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo",
                           ignore=["num_oht"]) == []
    assert capsys.readouterr().out.splitlines()[1:] == [
        "[compare] production.completed: 5 of 5 seeds of dispatcher=edd left out (seed 0, 1, 2, 3, 4): "
        "not all runs of the seed have it",
        "[compare] production.completed: 1 of 5 seeds of dispatcher=fifo left out (seed 2): not all "
        "runs of the seed have it",
        "[compare] production.completed: not compared, no seed of dispatcher=edd is left"]


def test_the_baseline_is_the_same_in_every_comparison(capsys):
    runs = (_runs({"fifo": FIFO, "edd": EDD, "spt": SPT}) + _runs({"edd": EDD, "spt": SPT}, oht=60)
            + _runs({"fifo": FIFO, "spt": SPT}, oht=30))
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert [(r["config"], r["group"], r["baseline"]) for r in rows] == [
        ("num_oht=30", "spt", "fifo"), ("num_oht=100", "edd", "fifo"), ("num_oht=100", "spt", "fifo")]
    assert capsys.readouterr().out.splitlines() == [
        "[compare] no dispatcher=fifo (num_oht=60): left out"]
    # without --baseline: the first group of all results, not of each configuration
    rows = compare.compare(runs, "dispatcher", ["production.completed"])
    assert [(r["config"], r["group"], r["baseline"]) for r in rows] == [
        ("num_oht=60", "spt", "edd"), ("num_oht=100", "fifo", "edd"), ("num_oht=100", "spt", "edd")]
    assert capsys.readouterr().out.splitlines() == [
        "[compare] no dispatcher=edd (num_oht=30): left out"]
    # the name of the baseline: as written, else whatever the case
    for name in ("FIFO", "Fifo"):
        rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline=name)
        assert {r["baseline"] for r in rows} == {"fifo"}
    flags = [_run("fifo", s, v + 3 * flag, relocate=flag) for flag in (True, False)
             for s, v in enumerate(FIFO)]
    rows = compare.compare(flags, "relocate", ["production.completed"], baseline="true")
    assert [(r["group"], r["baseline"]) for r in rows] == [(False, True)]
    assert rows[0]["mean_diff"] == pytest.approx(-3.0)
    both = _runs({"fifo": FIFO, "FIFO": EDD})
    assert compare.compare(both, "dispatcher", ["production.completed"],
                           baseline="FIFO")[0]["baseline"] == "FIFO"


def test_number_groups_are_ordered_and_named_as_numbers():
    runs = [_run("fifo", s, v + oht / 100, oht=oht)
            for oht in (1000, 60, 100) for s, v in enumerate(FIFO)]
    rows = compare.compare(runs, "num_oht", ["production.completed"])
    assert [(r["group"], r["baseline"]) for r in rows] == [(100, 60), (1000, 60)]
    rows = compare.compare(runs, "num_oht", ["production.completed"], baseline="100")
    assert [(r["group"], r["baseline"]) for r in rows] == [(60, 100), (1000, 100)]
    rows = compare.compare([_run("fifo", s, v + lf, load_factor=lf)
                            for lf in (1.0, 1.2) for s, v in enumerate(FIFO)],
                           "load_factor", ["production.completed"], baseline="1")
    assert [(r["group"], r["baseline"]) for r in rows] == [(1.2, 1.0)]
    # 100 and 100.0 are one group
    for r in runs[10:12]:
        r["meta"]["num_oht"] = 100.0
    rows = compare.compare(runs, "num_oht", ["production.completed"], baseline="60")
    assert [(r["group"], r["n_group"], r["paired"]) for r in rows] == [(100, 5, True), (1000, 5, True)]
    assert isinstance(rows[0]["group"], int)


def test_several_metrics_and_runs_without_one(capsys):
    runs = _runs({"fifo": FIFO, "edd": EDD})
    for r in runs:
        if r["meta"]["dispatcher"] == "edd":
            r["amhs"]["avg_delivery_s"] = 140.0 + r["meta"]["seed"]
            r["equipment"] = {"starved_pct": 1.0 + r["meta"]["seed"]}
    rows = compare.compare(runs, "dispatcher",
                           ["production.completed", "amhs.avg_delivery_s", "equipment.starved_pct",
                            "meta.wall_time_s", "no.such.kpi", "meta.run_id"], baseline="fifo")
    # the KPI only one group has, and the ones nobody has, give no row, and that is said
    assert [r["metric"] for r in rows] == ["production.completed", "amhs.avg_delivery_s",
                                           "meta.wall_time_s"]
    assert rows[1]["mean_diff"] == pytest.approx(-8.0)
    assert rows[2]["mean_diff"] == 0.0 and math.isnan(rows[2]["p_t"]) and rows[2]["p_rank"] == 1.0
    assert capsys.readouterr().out.splitlines() == [
        "[compare] equipment.starved_pct: not compared, no run of dispatcher=fifo has it",
        "[compare] no.such.kpi: no result has this KPI",
        "[compare] meta.run_id: no result has this KPI (a meta value that is not a number?)"]
    # a group none of whose runs has the KPI is left out, the others are compared
    more = runs + _runs({"spt": SPT})
    for r in more[-5:]:
        del r["amhs"]["avg_delivery_s"]
    rows = compare.compare(more, "dispatcher", ["amhs.avg_delivery_s"], baseline="fifo")
    assert [(r["group"], r["omnibus"]) for r in rows] == [("edd", "")]
    assert capsys.readouterr().out.splitlines() == [
        "[compare] amhs.avg_delivery_s: no run of dispatcher=spt has it: left out"]
    # ... but not if it is the baseline that lacks it
    assert compare.compare(more, "dispatcher", ["amhs.avg_delivery_s"], baseline="spt") == []
    assert capsys.readouterr().out.splitlines() == [
        "[compare] amhs.avg_delivery_s: not compared, no run of dispatcher=spt has it"]
    # runs without the KPI (a lot class of which no lot was finished) are left out and named
    for r in runs:
        r["production"]["hot"] = 1.0 + r["meta"]["seed"]
    del runs[0]["production"]["hot"], runs[6]["production"]["hot"], runs[8]["production"]["hot"]
    rows = compare.compare(runs, "dispatcher", ["production.hot"], baseline="fifo")
    assert (rows[0]["n_group"], rows[0]["n_baseline"], rows[0]["paired"]) == (3, 4, False)
    assert capsys.readouterr().out.splitlines() == [
        "[compare] production.hot: 2 of 5 runs of dispatcher=edd do not have it (seed 1, 3): left out",
        "[compare] production.hot: 1 of 5 runs of dispatcher=fifo do not have it (seed 0): left out",
        "[compare] production.hot: dispatcher=edd and fifo do not have the same seeds: not paired"]
    # a value that is not a number is no value
    runs[1]["production"]["hot"] = float("nan")
    rows = compare.compare(runs, "dispatcher", ["production.hot"], baseline="fifo")
    assert (rows[0]["n_group"], rows[0]["n_baseline"]) == (3, 3)
    assert "2 of 5 runs of dispatcher=fifo do not have it (seed 0, 1)" in capsys.readouterr().out
    assert aggregate_runs(runs[:5])[0]["metrics"]["production.hot"]["n"] == 3
    # a result without the setting is left out
    del runs[0]["meta"]["dispatcher"]
    rows = compare.compare(runs, "dispatcher", ["production.completed"], baseline="fifo")
    assert (rows[0]["n_group"], rows[0]["n_baseline"], rows[0]["paired"]) == (5, 4, False)
    assert "[compare] left out 1 results without meta.dispatcher" in capsys.readouterr().out


def test_what_cannot_be_compared_is_refused():
    runs = _runs({"fifo": FIFO, "edd": EDD})
    with pytest.raises(ValueError, match="no result has the setting meta.rule"):
        compare.compare(runs, "rule", ["production.completed"])
    with pytest.raises(ValueError, match="no result has the setting meta.vehicle.mass"):
        compare.compare(runs, "vehicle.mass", ["production.completed"])
    with pytest.raises(ValueError, match=r"no result has dispatcher=cr \(found: edd, fifo\)"):
        compare.compare(runs, "dispatcher", ["production.completed"], baseline="cr")
    with pytest.raises(ValueError, match="two results of dispatcher=fifo have seed 2"):
        compare.compare(runs + [_run("fifo", 2, 9.0)], "dispatcher", ["production.completed"])
    for margin in (-0.01, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="equivalence margin"):
            compare.compare(runs, "dispatcher", ["production.completed"], equivalence=margin)
    # what tells the replications apart is not a setting to compare by
    for name in ("seed", "run_id", "wall_time_s", "dispatch_steps"):
        with pytest.raises(ValueError, match=f"{name} is not a setting"):
            compare.compare(runs, name, ["production.completed"])
    assert compare.compare(_runs({"fifo": FIFO}), "dispatcher", ["production.completed"]) == []


def test_from_to_results_are_compared_too():
    runs = [_fromto_run(strategy, seed, rate + seed / 100)
            for strategy, rate in (("fifo", 0.90), ("nearest", 0.93)) for seed in range(4)]
    runs[5]["transport"]["completion_rate"] += 0.005
    rows = compare.compare(runs, "strategy", ["transport.completion_rate", "meta.events_processed"],
                           baseline="fifo")
    assert [(r["metric"], r["group"], r["config"], r["paired"], r["n_group"]) for r in rows] == [
        ("transport.completion_rate", "nearest", "", True, 4),
        ("meta.events_processed", "nearest", "", True, 4)]
    assert rows[0]["mean_diff"] == pytest.approx(0.03125)
    assert rows[1]["mean_diff"] == pytest.approx(3.0) and rows[1]["p_rank"] == 2 / 2 ** 4


# ── ufast-compare: the command ───────────────────────────────────────

def _write(folder, runs):
    for r in runs:
        path = folder / f"run_{r['meta']['seed']}" / r["_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({k: v for k, v in r.items() if k != "_path"}), encoding="utf-8")


def test_the_command_writes_the_table(tmp_path, monkeypatch, capsys):
    _write(tmp_path, _runs({"fifo": FIFO, "edd": EDD, "spt": SPT}))
    monkeypatch.setattr(sys, "argv", ["ufast-compare", str(tmp_path), "--by", "dispatcher",
                                      "--baseline", "fifo", "--equivalence", "0.05",
                                      "--metrics", "production.completed", "amhs.avg_delivery_s"])
    compare.main()
    out = capsys.readouterr().out
    saved = tmp_path / "compare" / "stats.csv"
    assert f"[compare] saved: {saved}" in out and "loaded 15 results" in out
    assert "Friedman test over all groups" in out and "dispatcher=edd vs fifo (n=5/5)" in out
    rows = _table(saved)
    assert list(rows[0]) == COLUMNS == [
        "metric", "by", "config", "group", "baseline", "n_group", "n_baseline", "paired",
        "mean_group", "mean_baseline", "mean_diff", "rel_diff_pct", "diff_ci95_low", "diff_ci95_high",
        "test", "p_t", "p_t_holm", "rank_test", "p_rank", "p_rank_holm", "effect_name", "effect",
        "omnibus", "p_omnibus", "eq_margin", "p_tost"]
    assert [(r["metric"], r["group"]) for r in rows] == [
        ("production.completed", "edd"), ("production.completed", "spt"),
        ("amhs.avg_delivery_s", "edd"), ("amhs.avg_delivery_s", "spt")]
    edd = rows[0]
    assert float(edd["p_t"]) == pytest.approx(stats.ttest_rel(EDD, FIFO).pvalue)
    assert float(edd["eq_margin"]) == pytest.approx(0.54) and edd["paired"] == "True"
    assert rows[2]["mean_diff"] == "0.0" and (rows[2]["p_t"], rows[2]["p_rank"]) == ("nan", "1.0")
    # the console gives the corrected p-value of both tests
    line = next(x for x in out.splitlines() if "dispatcher=edd vs fifo" in x)
    assert f"paired t p={float(edd['p_t']):.4g} (Holm {float(edd['p_t_holm']):.4g})" in line
    assert "Wilcoxon signed-rank p=0.0625 (Holm 0.125)" in line and "TOST p=" in line
    assert float(edd["p_rank_holm"]) == 0.125
    assert line == (
        f"  dispatcher=edd vs fifo (n=5/5): diff=+2.2 (+20.37%) 95% CI "
        f"[{float(edd['diff_ci95_low']):.4g}, {float(edd['diff_ci95_high']):.4g}]"
        f" | paired t p={float(edd['p_t']):.4g} (Holm {float(edd['p_t_holm']):.4g})"
        f" | Wilcoxon signed-rank p=0.0625 (Holm 0.125) | d_z={float(edd['effect']):.2f}"
        f" | TOST p={float(edd['p_tost']):.4g}")
    assert f"  Friedman test over all groups: p={float(edd['p_omnibus']):.4g}" in out.splitlines()
    assert "\nproduction.completed\n" in out and "\namhs.avg_delivery_s\n" in out
    # a second run reads the results again, not its own table; --out names the file
    monkeypatch.setattr(sys, "argv", ["ufast-compare", str(tmp_path), "--by", "dispatcher",
                                      "--metrics", "production.completed", "--unpaired",
                                      "--out", str(tmp_path / "t" / "welch.csv")])
    compare.main()
    rows = _table(tmp_path / "t" / "welch.csv")
    assert [(r["group"], r["baseline"], r["test"], r["p_tost"]) for r in rows] == [
        ("fifo", "edd", "Welch t", ""), ("spt", "edd", "Welch t", "")]
    assert len(aggregate.load_runs([str(tmp_path)])) == 15


def test_where_the_command_puts_the_table(tmp_path, monkeypatch, capsys):
    _write(tmp_path / "runs", _runs({"fifo": FIFO, "edd": EDD}))
    (tmp_path / "runs" / "notes.json").write_text('{"meta": null}', encoding="utf-8")
    (tmp_path / "runs" / "list.json").write_text('[1, 2]', encoding="utf-8")
    (tmp_path / "runs" / "broken.json").write_text('{"meta": ', encoding="utf-8")

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["ufast-compare", *args, "--by", "dispatcher",
                                          "--metrics", "production.completed"])
        compare.main()
        return capsys.readouterr().out

    # files that are not results are passed over
    out = run(str(tmp_path / "runs"))
    assert "loaded 10 results" in out and "[compare] skip (read failed)" in out
    assert "broken.json" in out and "[aggregate]" not in out
    assert (tmp_path / "runs" / "compare" / "stats.csv").exists()
    # given the result files themselves: next to the run folders, not inside the first
    files = sorted(str(f) for f in (tmp_path / "runs").glob("run_*/*.json"))
    (tmp_path / "runs" / "compare" / "stats.csv").unlink()
    assert f"saved: {tmp_path / 'runs' / 'compare' / 'stats.csv'}" in run(*files)
    # --out: a file, or a folder for stats.csv
    (tmp_path / "there").mkdir()
    assert f"saved: {tmp_path / 'there' / 'stats.csv'}" in run(str(tmp_path / "runs"), "--out",
                                                                str(tmp_path / "there"))
    assert f"saved: {tmp_path / 'new' / 'stats.csv'}" in run(str(tmp_path / "runs"), "--out",
                                                              str(tmp_path / "new"))
    assert f"saved: {tmp_path / 'mine.csv'}" in run(str(tmp_path / "runs"), "--out",
                                                    str(tmp_path / "mine.csv"))
    assert len(_table(tmp_path / "mine.csv")) == len(_table(tmp_path / "new" / "stats.csv")) == 1
    # several folders: in the folder that holds them all
    _write(tmp_path / "more" / "a", _runs({"fifo": FIFO}))
    _write(tmp_path / "more" / "b", _runs({"edd": EDD}))
    assert f"saved: {tmp_path / 'more' / 'compare' / 'stats.csv'}" in run(
        str(tmp_path / "more" / "a"), str(tmp_path / "more" / "b"))
    # ufast-aggregate puts its tables in the same place
    for inputs, folder in (([str(tmp_path / "more" / "a"), str(tmp_path / "more" / "b")], "more"),
                           (files, "runs"), ([str(tmp_path / "there")], "there")):
        monkeypatch.setattr(sys, "argv", ["ufast-aggregate", *inputs])
        if folder == "there":
            with pytest.raises(SystemExit):
                aggregate.main()                # no results there
            continue
        aggregate.main()
        assert f"[aggregate] saved: {tmp_path / folder / 'aggregate' / 'aggregate.csv'}" in \
            capsys.readouterr().out
    # a table that cannot be written is said plainly
    (tmp_path / "plain").write_text("not a folder", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["ufast-compare", str(tmp_path / "runs"), "--by", "dispatcher",
                                      "--metrics", "production.completed", "--out",
                                      str(tmp_path / "plain")])
    with pytest.raises(SystemExit) as stop:
        compare.main()
    assert str(stop.value).startswith(f"\n[compare] cannot write {tmp_path / 'plain' / 'stats.csv'}: ")
    monkeypatch.setattr(sys, "argv", ["ufast-aggregate", str(tmp_path / "runs"), "--out",
                                      str(tmp_path / "plain")])
    with pytest.raises(SystemExit) as stop:
        aggregate.main()
    assert str(stop.value).startswith(f"[aggregate] cannot write to {tmp_path / 'plain'}: ")


def test_the_command_says_why_it_cannot_compare(tmp_path, monkeypatch):
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["ufast-compare", str(tmp_path), *args])
        with pytest.raises(SystemExit) as stop:
            compare.main()
        return str(stop.value)

    assert run("--by", "dispatcher", "--metrics", "production.completed") == \
        "[compare] no result JSON found"
    _write(tmp_path, _runs({"fifo": FIFO}) + _runs({"edd": EDD}, oht=60))
    assert "nothing to compare" in run("--by", "dispatcher", "--metrics", "production.completed")
    assert run("--by", "dispatcher", "--baseline", "cr", "--metrics", "production.completed",
               "--ignore", "num_oht") == "[compare] no result has dispatcher=cr (found: edd, fifo)"
    assert run("--by", "dispatcher", "--metrics", "production.completed", "--ignore", "oht") == \
        "[compare] no result has the setting meta.oht (--ignore)"
    assert run("--by", "seed", "--metrics", "production.completed") == \
        "[compare] seed is not a setting: runs cannot be put in groups by it"
    assert "nothing to compare" in run("--by", "dispatcher", "--metrics", "production.complete",
                                       "--ignore", "num_oht")
    assert not (tmp_path / "compare").exists()


def test_the_command_is_installed_with_the_package():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'ufast-compare = "ufast.cosim.compare:main"' in text
