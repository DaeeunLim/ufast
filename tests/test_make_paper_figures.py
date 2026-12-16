"""scripts/make_paper_figures.py: the numbers and the files of the two figures."""
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import make_paper_figures as figures  # noqa: E402
from make_paper_figures import FigureError  # noqa: E402


def _classes(regular, hot=None):
    """by_category of a window: (lots, cycle days, on-time %) per lot class."""
    out = {"Regular": dict(zip(("throughput", "avg_cycle_days", "on_time_pct"), regular))}
    if hot:
        out["Hot"] = dict(zip(("throughput", "avg_cycle_days", "on_time_pct"), hot))
    return out


def ufast(folder, oht, seed, completed, days=180, start=130.0, blocked=2.0, used=0.25,
          classes=None, **meta):
    """Write a U-FAST result with the keys the figures read."""
    result = {
        "meta": {"mode": "production", "run_id": f"run_{oht}_{seed}", "dataset_short": "HVLM",
                 "days": days, "num_oht": oht, "seed": seed, "dispatcher": "fifo",
                 "idle_positioning": "circulate", "measurement_start_days": start,
                 "wall_time_s": 1.0 + seed, **meta},
        "production": {"completed": 3 * completed,
                       "window": {"start_days": start, "end_days": float(days),
                                  "length_days": days - start, "completed": completed,
                                  "by_category": classes or {}}},
        "amhs": {"avg_utilization": used},
        "equipment": {"transport_blocked_starvation_pct": blocked}}
    path = Path(folder) / f"run_{oht}_{seed}" / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


def baseline(folder, simulator, seed, completed, days=180, start=130.0, classes=None, **meta):
    """Write a baseline run as scripts/baseline_reference.py does."""
    window = {"start_days": float(start), "end_days": float(days),
              "length_days": float(days - start), "completed": completed,
              "by_category": classes or {}}
    result = {"meta": {"mode": "baseline", "simulator": simulator, "dataset_short": "HVLM",
                       "days": days, "dispatcher": "fifo", "alg": "l4m", "seed": seed,
                       "measurement_start_days": float(start), "wall_time_s": 2.0, **meta},
              "production": {"completed": 3 * completed, "by_category": {}, "window": window}}
    path = Path(folder) / f"{simulator.lower()}_s{seed}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result), encoding="utf-8")
    return path


@pytest.fixture
def fleet(tmp_path):
    """Fleets of 5, 50 and 100 vehicles and a PySCFabSim reference, three seeds each."""
    for seed in range(3):
        ufast(tmp_path / "fleet", 5, seed, 300 + 10 * seed, blocked=60.0 + seed, used=1.0)
        ufast(tmp_path / "fleet", 50, seed, 2800 + 10 * seed, used=0.26)
        ufast(tmp_path / "fleet", 100, seed, 2760 + 20 * seed, used=0.13)
        baseline(tmp_path / "fleet_ref", "PySCFabSim", seed, 2790 + 10 * seed)
    return tmp_path


@pytest.fixture
def validation(tmp_path):
    """Runs of the three simulators over days 14-60, three seeds each."""
    for seed in range(3):
        ufast(tmp_path / "val", 200, seed, 2700, days=60, start=14.0,
              classes=_classes((2660 + seed, 38.0, 95.0), (66, 24.0 + seed, 94.0)))
        baseline(tmp_path / "val_ref", "PySCFabSim", seed, 2700, days=60, start=14.0,
                 classes=_classes((2670 - seed, 40.0, 96.0), (64, 25.0, 80.0 + seed)))
        baseline(tmp_path / "val_ref", "LogiFabSim", seed, 2700, days=60, start=14.0,
                 classes=_classes((2650, 38.5, 96.0), (65, 25.5, 76.0)))
    return tmp_path


def test_the_numbers_of_the_fleet_sweep(fleet):
    numbers = figures.fleet_numbers([str(fleet / "fleet"), str(fleet / "fleet_ref")], 50)
    assert [row["num_oht"] for row in numbers["by_fleet"]] == [5, 50, 100]
    assert (numbers["dataset"], numbers["days"], numbers["window_start_days"],
            numbers["window_length_days"]) == ("HVLM", 180, 130.0, 50.0)
    assert numbers["runs"] == {"U-FAST": 9, "PySCFabSim": 3}
    five = numbers["by_fleet"][0]
    assert five["completed"]["n"] == 3 and five["completed"]["seeds"] == [0, 1, 2]
    assert five["completed"]["mean"] == pytest.approx(310.0)
    # 95% confidence interval of the mean: t(0.975, 2) * s / sqrt(3), s = 10
    assert five["completed"]["ci95_low"] == pytest.approx(310.0 - 4.302653 * 10 / 3 ** 0.5)
    assert five["completed"]["ci95_high"] == pytest.approx(310.0 + 4.302653 * 10 / 3 ** 0.5)
    assert five["transport_blocked_starvation_pct"]["mean"] == pytest.approx(61.0)
    assert five["utilization_pct"]["mean"] == pytest.approx(100.0)      # a share, in percent
    assert numbers["by_fleet"][2]["utilization_pct"]["mean"] == pytest.approx(13.0)
    # the reference is the PySCFabSim runs; the second line the U-FAST fleets from 50 on
    assert numbers["pyscfabsim"]["mean"] == pytest.approx(2800.0)
    assert numbers["pyscfabsim"]["n"] == 3
    assert numbers["plateau"] == {"from_num_oht": 50, "fleets": [50, 100], "runs": 6,
                                  "mean": pytest.approx((2810.0 + 2780.0) / 2)}
    assert [row["in_plateau"] for row in numbers["by_fleet"]] == [False, True, True]
    versus = five["completed_vs_pyscfabsim"]
    assert versus["diff"] == pytest.approx(-2490.0)
    assert versus["rel_diff_pct"] == pytest.approx(-100 * 2490 / 2800)
    assert (versus["test"], versus["n"], versus["n_reference"]) == ("Welch t", 3, 3)
    assert versus["p"] < 1e-6
    assert five["completed_vs_plateau_pct"] == pytest.approx(100 * (310 - 2795) / 2795)
    files = numbers["files"]
    assert len(files["U-FAST"]) == 9 and len(files["PySCFabSim"]) == 3


def test_the_fleet_sweep_without_a_reference_and_with_one_seed(tmp_path):
    for size, completed in ((5, 300), (20, 2700), (100, 2800)):
        ufast(tmp_path / "fleet", size, 0, completed)
    numbers = figures.fleet_numbers([str(tmp_path / "fleet")], 50)
    assert numbers["pyscfabsim"] is None
    assert numbers["plateau"]["fleets"] == [100] and numbers["plateau"]["mean"] == 2800
    row = numbers["by_fleet"][0]
    assert row["completed"] == {"n": 1, "seeds": [0], "mean": 300, "ci95_low": None,
                                "ci95_high": None}
    assert row["completed_vs_pyscfabsim"] is None
    assert row["completed_vs_plateau_pct"] == pytest.approx(100 * (300 - 2800) / 2800)
    # no fleet of that size, or the line switched off
    assert figures.fleet_numbers([str(tmp_path / "fleet")], 500)["plateau"] is None
    assert figures.fleet_numbers([str(tmp_path / "fleet")], 0)["plateau"] is None
    # one seed on each side: a difference, no test
    baseline(tmp_path / "ref", "PySCFabSim", 0, 2750)
    numbers = figures.fleet_numbers([str(tmp_path / "fleet"), str(tmp_path / "ref")], 50)
    versus = numbers["by_fleet"][0]["completed_vs_pyscfabsim"]
    assert versus["diff"] == -2450 and versus["test"] is None and versus["p"] is None


def test_the_numbers_of_the_validation(validation):
    numbers = figures.validation_numbers([str(validation / "val"),
                                          str(validation / "val_ref")])
    assert numbers["simulators"] == ["PySCFabSim", "LogiFabSim", "U-FAST"]
    assert numbers["lot_classes"] == ["Regular", "Hot"]             # no SuperHot lot at all
    assert (numbers["days"], numbers["window_start_days"], numbers["num_oht"]) == (60, 14.0, 200)
    assert numbers["runs"] == {"PySCFabSim": 3, "LogiFabSim": 3, "U-FAST": 3}
    regular = numbers["by_lot_class"]["Regular"]
    assert regular["throughput"]["U-FAST"]["mean"] == pytest.approx(2661.0)
    assert regular["throughput"]["PySCFabSim"]["mean"] == pytest.approx(2669.0)
    versus = regular["throughput"]["ufast_vs"]["PySCFabSim"]
    assert versus["unit"] == "%" and versus["diff"] == pytest.approx(-8.0)
    assert versus["shown"] == pytest.approx(-100 * 8 / 2669)
    assert versus["test"] == "Welch t" and 0 < versus["p"] < 0.01
    cycle = regular["avg_cycle_days"]["ufast_vs"]["PySCFabSim"]
    assert cycle["shown"] == pytest.approx(-5.0) and cycle["p"] is None   # no spread: no test
    # the on-time rate differs in percentage points
    on_time = numbers["by_lot_class"]["Hot"]["on_time_pct"]["ufast_vs"]["PySCFabSim"]
    assert on_time["unit"] == "pp" and on_time["shown"] == pytest.approx(94.0 - 81.0)
    assert on_time["rel_diff_pct"] == pytest.approx(100 * 13 / 81)
    assert set(regular["throughput"]["ufast_vs"]) == {"PySCFabSim", "LogiFabSim"}


def test_the_validation_draws_the_simulators_that_have_results(tmp_path):
    ufast(tmp_path / "val", 200, 0, 2700, days=60, start=14.0,
          classes=_classes((2660, 38.0, 95.0), (66, 24.0, 94.0)))
    numbers = figures.validation_numbers([str(tmp_path / "val")])
    assert numbers["simulators"] == ["U-FAST"]
    assert numbers["by_lot_class"]["Hot"]["throughput"]["ufast_vs"] == {}
    # a seed without a lot of a class completed none of it: a 0 in the mean of the lots,
    # no value in the mean of the cycle time
    ufast(tmp_path / "val", 200, 1, 2600, days=60, start=14.0,
          classes=_classes((2600, 39.0, 95.0)))
    hot = figures.validation_numbers([str(tmp_path / "val")])["by_lot_class"]["Hot"]
    assert hot["throughput"]["U-FAST"]["mean"] == 33.0 and hot["throughput"]["U-FAST"]["n"] == 2
    assert hot["avg_cycle_days"]["U-FAST"] == {"n": 1, "seeds": [0], "mean": 24.0,
                                               "ci95_low": None, "ci95_high": None}


def _refused(call, *words):
    with pytest.raises(FigureError) as stop:
        call()
    for word in words:
        assert word in str(stop.value)


def test_runs_that_cannot_be_put_in_one_figure_are_refused(fleet, tmp_path_factory):
    both = [str(fleet / "fleet"), str(fleet / "fleet_ref")]
    # the reference has another window, another length, another rule
    late = baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, start=120.0)
    _refused(lambda: figures.fleet_numbers(both, 50), "same measurement_start_days", str(late))
    late.unlink()
    short = baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, days=170)
    _refused(lambda: figures.fleet_numbers(both, 50), "same days")
    short.unlink()
    rule = baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, dispatcher="cr")
    _refused(lambda: figures.fleet_numbers(both, 50), "same dispatcher")
    rule.unlink()
    other = baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, dataset_short="LVHM")
    _refused(lambda: figures.fleet_numbers(both, 50), "same dataset_short", "LVHM", str(other))
    other.unlink()
    # a window that starts a quarter of an hour later is another window
    nearly = baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, start=130.01)
    _refused(lambda: figures.fleet_numbers(both, 50), "same measurement_start_days")
    nearly.unlink()
    # baseline runs of two settings: named as runs of that simulator, not of U-FAST
    variant = baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, alg="m4l")
    _refused(lambda: figures.fleet_numbers(both, 50),
             "the PySCFabSim runs differ in more than the seed", "alg=m4l")
    variant.unlink()
    for seed, correction in enumerate(("none", "none", "exp")):
        baseline(fleet / "logi", "LogiFabSim", seed, 2700, days=60, start=14.0,
                 congestion_factor=correction, classes=_classes((2650, 38.5, 96.0)))
    ufast(fleet / "val_one", 200, 0, 2700, days=60, start=14.0,
          classes=_classes((2660, 38.0, 95.0)))
    _refused(lambda: figures.validation_numbers([str(fleet / "val_one"), str(fleet / "logi")]),
             "the LogiFabSim runs differ in more than the seed", "congestion_factor=exp")
    # a U-FAST run that differs in more than the fleet size; two runs of one seed
    parked = ufast(fleet / "fleet", 20, 0, 2700, idle_positioning="off")
    _refused(lambda: figures.fleet_numbers(both, 50), "differ in more than the seed and num_oht",
             "idle_positioning=off")
    parked.unlink()
    twice = ufast(fleet / "again", 50, 0, 2801)
    _refused(lambda: figures.fleet_numbers(both + [str(fleet / "again")], 50),
             "two runs of U-FAST with seed 0")
    twice.unlink()
    # a result of an older version, a count that does not start where the window starts
    old = ufast(fleet / "fleet", 20, 0, 2700)
    data = json.loads(old.read_text())
    del data["production"]["window"]
    old.write_text(json.dumps(data))
    _refused(lambda: figures.fleet_numbers(both, 50), "no production.window", "older version")
    data["production"]["window"] = {"start_days": 100.0, "completed": 5}
    old.write_text(json.dumps(data))
    _refused(lambda: figures.fleet_numbers(both, 50), "counts lots from day 100.0")
    old.unlink()
    assert figures.fleet_numbers(both, 50)["runs"]["U-FAST"] == 9     # as before
    # nothing to draw
    other = tmp_path_factory.mktemp("other")
    _refused(lambda: figures.fleet_numbers([str(other / "nowhere")], 50), "is not there")
    _refused(lambda: figures.fleet_numbers([str(fleet / "fleet_ref")], 50), "no U-FAST")
    ufast(other / "one", 50, 0, 2800)
    _refused(lambda: figures.fleet_numbers([str(other / "one")], 50), "two or more fleet sizes")
    _refused(lambda: figures.validation_numbers([str(other / "one")]), "no lot was completed")
    _refused(lambda: figures.validation_numbers([str(fleet / "fleet")]),
             "differ in more than the seed", "num_oht")


def test_other_files_in_the_folders_are_left_out(fleet):
    (fleet / "fleet" / "aggregate").mkdir()
    (fleet / "fleet" / "aggregate" / "aggregate.json").write_text('{"meta": {}}')
    (fleet / "fleet" / "figures_summary.json").write_text('{"fleet_sweep": {}}')
    (fleet / "fleet" / "logistics.json").write_text(json.dumps(
        {"meta": {"mode": "logistics", "num_oht": 7, "seed": 0}, "amhs": {}}))
    numbers = figures.fleet_numbers([str(fleet / "fleet"), str(fleet / "fleet_ref")], 50)
    assert numbers["runs"] == {"U-FAST": 9, "PySCFabSim": 3}


def test_the_command_writes_the_figures_and_the_summary(fleet, validation, capsys):
    pytest.importorskip("matplotlib")
    out = fleet / "figs"
    code = figures.main(["--out", str(out),
                         "--validation", str(validation / "val"), str(validation / "val_ref"),
                         "--fleet", str(fleet / "fleet"), str(fleet / "fleet_ref")])
    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == [
        "figures_summary.json", "fleet_sweep.pdf", "fleet_sweep.png", "validation.pdf",
        "validation.png"]
    assert (out / "fleet_sweep.pdf").read_bytes().startswith(b"%PDF")
    assert (out / "validation.png").read_bytes().startswith(b"\x89PNG")
    assert b"Type3" not in (out / "validation.pdf").read_bytes()          # fonts embedded
    summary = json.loads((out / "figures_summary.json").read_text(encoding="utf-8"))
    assert set(summary) == {"validation", "fleet_sweep"}                  # not a result file
    assert summary["fleet_sweep"]["pyscfabsim"]["mean"] == pytest.approx(2800.0)
    text = capsys.readouterr().out
    assert "fleet sweep: HVLM, 180 days, lots completed from day 130 on" in text
    assert "validation: HVLM, 60 days, lots completed from day 14 on" in text
    assert "-88.9% (p=" in text and "U-FAST vs PySCFabSim +13.0 pp" in text
    assert text.count("[figures] saved: ") == 5
    # one figure, one file type, no second line
    out = fleet / "one"
    assert figures.main(["--out", str(out), "--fleet", str(fleet / "fleet"), "--formats",
                         "png", "--plateau-from", "0"]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["figures_summary.json", "fleet_sweep.png"]
    assert json.loads((out / "figures_summary.json").read_text())["fleet_sweep"]["plateau"] is None


def test_a_single_seed_and_a_single_simulator_can_be_drawn(tmp_path):
    pytest.importorskip("matplotlib")
    for size, completed in ((5, 300), (20, 2700)):
        ufast(tmp_path / "fleet", size, 0, completed)
    ufast(tmp_path / "val", 200, 0, 2700, days=60, start=14.0,
          classes=_classes((2660, 38.0, 95.0)))
    assert figures.main(["--out", str(tmp_path / "figs"), "--fleet", str(tmp_path / "fleet"),
                         "--validation", str(tmp_path / "val"), "--formats", "png"]) == 0
    assert (tmp_path / "figs" / "validation.png").stat().st_size > 1000


def test_the_command_refuses_what_it_cannot_draw(fleet, capsys):
    out = fleet / "figs"
    baseline(fleet / "fleet_ref", "PySCFabSim", 3, 2800, start=120.0)
    assert figures.main(["--out", str(out), "--fleet", str(fleet / "fleet"),
                         str(fleet / "fleet_ref")]) == 2
    assert "[figures] --fleet: the runs do not have the same" in capsys.readouterr().err
    assert not out.exists()                                    # nothing is drawn
    for argv in (["--out", str(out)], ["--fleet", str(fleet / "fleet")],
                 ["--out", str(out), "--fleet", str(fleet / "fleet"), "--plateau-from", "-1"],
                 ["--out", str(out), "--fleet", str(fleet / "fleet"), "--formats", "jpg"]):
        with pytest.raises(SystemExit) as stop:
            figures.main(argv)
        assert stop.value.code == 2
    args = figures.build_parser().parse_args(["--out", "x", "--fleet", "y"])
    assert (args.plateau_from, args.formats, args.validation) == (50, ["pdf", "png"], [])


# ── what is drawn ────────────────────────────────────────────────────

def _texts(ax):
    return [text.get_text().replace("\N{MINUS SIGN}", "-") for text in ax.texts]


def _legend(ax):
    return [text.get_text() for text in ax.get_legend().get_texts()]


def _whiskers(ax):
    """[(x, lower end, upper end)] of the error bars of a panel."""
    from matplotlib.collections import LineCollection
    return sorted((float(a[0]), float(min(a[1], b[1])), float(max(a[1], b[1])))
                  for c in ax.collections if isinstance(c, LineCollection)
                  for a, b in c.get_segments())


def _bands(ax):
    from matplotlib.collections import PolyCollection
    return [c for c in ax.collections if isinstance(c, PolyCollection)]


def _band_limits(band):
    """[(x, lower limit, upper limit)] of a band drawn with fill_between."""
    points = {}
    for x, y in band.get_paths()[0].vertices:
        points.setdefault(float(x), set()).add(float(y))
    return [(x, min(ys), max(ys)) for x, ys in sorted(points.items())]


def _free(fig, ax, text):
    """True if the text is inside the panel and nothing drawn in it comes nearer to the
    text than the clearance: no curve, whisker or horizontal line, and no marker."""
    from matplotlib.collections import LineCollection
    from matplotlib.text import Text
    fig.canvas.draw()
    # (the box of the letters: that of an annotation would take in its thin line)
    box, panel = Text.get_window_extent(text), ax.get_window_extent()
    scale = fig.dpi / 72.0
    if not (panel.x0 <= box.x0 and box.x1 <= panel.x1 and panel.y0 <= box.y0
            and box.y1 <= panel.y1):
        return False

    def gap(x, y):                                               # 0 inside the box
        dx = max(box.x0 - x, 0.0, x - box.x1)
        dy = max(box.y0 - y, 0.0, y - box.y1)
        return (dx * dx + dy * dy) ** 0.5 / scale

    paths, markers = [], []
    for line in ax.lines:
        xs, ys = list(line.get_xdata()), list(line.get_ydata())
        if len(xs) < 2:
            continue
        if len(set(ys)) == 1 and len(xs) == 2:                    # a line across the panel
            height = ax.transData.transform((1, ys[0]))[1]
            paths.append([(panel.x0, height), (panel.x1, height)])
            continue
        path = [tuple(p) for p in ax.transData.transform(list(zip(xs, ys)))]
        paths.append(path)
        markers += path if line.get_marker() not in ("", "None", None) else []
    for collection in ax.collections:
        if isinstance(collection, LineCollection):                # the whiskers
            paths += [[tuple(p) for p in ax.transData.transform(segment)]
                      for segment in collection.get_segments()]
    nearest = min(gap(x0 + (x1 - x0) * k / 400, y0 + (y1 - y0) * k / 400)
                  for path in paths for (x0, y0), (x1, y1) in zip(path, path[1:])
                  for k in range(401))
    radius = figures.MARKER_SIZE_PT / 2.0
    return nearest >= 1.5 - 1e-6 and all(gap(x, y) >= radius + 1.5 for x, y in markers)


@pytest.mark.parametrize("name, sizes, lots, reference, drawn", [
    ("the curve rises", (5, 10, 50, 100), (310, 620, 2810, 2790), 2795, True),
    ("the curve rises steeply", (5, 10, 50, 100), (310, 1500, 2810, 2790), 2795, True),
    ("a flat start", (5, 10, 50, 100), (310, 330, 2810, 2790), 2795, True),
    ("a start that falls", (5, 10, 50, 100), (330, 300, 2810, 2790), 2795, True),
    ("flat, near the lines", (50, 100, 200, 300), (2750, 2800, 2790, 2805), 2795, True),
    # the line of PySCFabSim passes through the point, the curve leaves it steeply
    ("on a line", (5, 10, 50, 100), (2795, 4000, 4100, 4050), 2795, True),
    # ... and the line of the mean of the large fleets, when it is the only one
    ("on the second line", (5, 10, 50, 100), (2810, 4000, 2700, 2900), None, True),
    # under the point the falling curve, over it the curve that rises again: no place
    ("a start that falls steeply", (5, 10, 50, 100), (700, 300, 2810, 2790), 2795, False),
    ("flat, no reference", (20, 50, 100, 150, 200), (2700, 2800, 2790, 2805, 2800), None, True),
    # the curve lies on the axis and then rises through every place beside the point
    ("nothing completed", (5, 10, 50, 100), (0, 0, 2810, 2790), 2795, False),
    ("nothing completed, steep", (5, 10, 50, 100), (0, 2000, 2810, 2790), 2795, True),
    ("the grid of the paper", (5, 10, 15, 20, 25, 50, 100, 200, 300),
     (310, 450, 900, 1500, 2100, 2800, 2790, 2805, 2800), 2795, True),
])
def test_the_number_at_the_smallest_fleet_is_not_written_on_a_line(
        tmp_path, capsys, name, sizes, lots, reference, drawn):
    pytest.importorskip("matplotlib")
    for size, completed in zip(sizes, lots):
        for seed in range(2):
            ufast(tmp_path / "fleet", size, seed, completed + seed)
    folders = [str(tmp_path / "fleet")]
    if reference:
        for seed in range(2):
            baseline(tmp_path / "ref", "PySCFabSim", seed, reference + seed)
        folders.append(str(tmp_path / "ref"))
    numbers = figures.fleet_numbers(folders, 50)
    assert figures.smallest_fleet_note(numbers)
    fig = figures.fleet_figure(numbers)
    left = fig.axes[0]
    assert len(left.texts) == (1 if drawn else 0)
    for text in left.texts:
        assert text.xy == (sizes[0], pytest.approx(lots[0] + 0.5)) and _free(fig, left, text)
        # ... it is not moved further than 24 pt, and a thin line ties it to its point
        # when it is moved by more than 4 pt
        moved = abs(text.xyann[1] + 1.0)
        assert text.xyann[0] == 9.0 and moved <= 24.0
        assert (text.arrow_patch is not None) == (moved > 4.0)
    if name == "the curve rises steeply":
        assert left.texts[0].xyann == (9.0, -1.0)
    figures._pyplot().close(fig)
    figures.draw_fleet(numbers, tmp_path, ["png"])
    assert ("not written in the figure" in capsys.readouterr().out) == (not drawn)


def test_no_place_for_the_number(tmp_path, capsys, monkeypatch):
    pytest.importorskip("matplotlib")
    for size, completed in ((5, 310), (10, 330), (50, 2800)):
        ufast(tmp_path / "fleet", size, 0, completed)
    numbers = figures.fleet_numbers([str(tmp_path / "fleet")], 50)
    monkeypatch.setattr(figures, "NOTE_SHIFT_PT", 0.0)
    fig = figures.fleet_figure(numbers)
    assert len(fig.axes[0].texts) == 0              # beside the point it is on the curve
    figures._pyplot().close(fig)
    figures.draw_fleet(numbers, tmp_path, ["png"])
    assert ("the number at the smallest fleet (-88.9% vs. >=50-OHT mean) is not written in "
            "the figure") in capsys.readouterr().out
    assert not figures._segment_meets_box((0, 0), (0, 10), (4, 4, 6, 6))
    assert figures._segment_meets_box((0, 0), (10, 10), (4, 4, 6, 6))
    assert figures._segment_meets_box((0, 5), (10, 5), (4, 4, 6, 6))
    assert not figures._segment_meets_box((0, 0), (10, 1), (4, 4, 6, 6))
    assert not figures._segment_meets_box((0, 0), (3, 3), (4, 4, 6, 6))
    assert not figures._segment_meets_box((5, 0), (5, 3), (4, 4, 6, 6))


def test_the_number_keeps_clear_of_a_whisker_and_of_the_edges_of_the_panel(tmp_path):
    pytest.importorskip("matplotlib")
    # 10 OHTs alone has three runs: its whisker stands where the number would be written
    for size, completed in ((5, 310), (100, 400), (300, 2800)):
        ufast(tmp_path / "fleet", size, 0, completed)
    for seed, completed in enumerate((250, 330, 410)):
        ufast(tmp_path / "fleet", 10, seed, completed)
    fig = figures.fleet_figure(figures.fleet_numbers([str(tmp_path / "fleet")], 300))
    left = fig.axes[0]
    assert len(_whiskers(left)) == 1 and len(left.texts) == 1 and _free(fig, left, left.texts[0])
    assert left.texts[0].xyann[1] > 10 and left.texts[0].arrow_patch is not None   # above it
    figures._pyplot().close(fig)

    # a panel whose every place below the point is taken: the number does not leave it
    def place(top, right):
        fig, ax = figures._pyplot().subplots(figsize=(3.0, 2.0))
        ax.set_xlim(0, right)
        ax.set_ylim(0, top)
        lines = [([0, right], [level, level]) for level in range(40, 100, 4)]
        for xs, ys in lines:
            ax.plot(xs, ys)
        note = figures._place_note(fig, ax, "-88.9% vs. PySCFabSim", (1, 100), lines, [])
        ok = note is None or _free(fig, ax, note)
        figures._pyplot().close(fig)
        return note is not None, ok

    assert place(top=101, right=10) == (False, True)      # no room above the point
    assert place(top=130, right=10) == (True, True)       # room above it
    assert place(top=130, right=1.2) == (False, True)     # the panel ends beside the point


def test_what_the_fleet_figure_shows(fleet):
    pytest.importorskip("matplotlib")
    numbers = figures.fleet_numbers([str(fleet / "fleet"), str(fleet / "fleet_ref")], 50)
    fig = figures.fleet_figure(numbers)
    left, right = fig.axes
    # the lines are named for what they are: the second one is not a simulator
    assert _legend(left) == ["PySCFabSim (no vehicles)",
                             "mean of U-FAST runs with \N{GREATER-THAN OR EQUAL TO}50 OHTs",
                             "U-FAST co-simulation"]
    assert _legend(right) == ["transport-blocked share of equipment starvation (%)",
                              "OHT fleet utilization (%)"]
    # the legends are above the panels, where no curve passes
    fig.canvas.draw()
    for ax in (left, right):
        assert ax.get_legend().get_window_extent().y0 >= ax.get_window_extent().y1
    # the number at the smallest fleet is the one of the console and of the summary
    assert numbers["by_fleet"][0]["completed_vs_pyscfabsim"]["rel_diff_pct"] == \
        pytest.approx(-88.93, abs=0.01)
    assert _texts(left) == ["-88.9% vs. PySCFabSim"]
    assert left.texts[0].xy == (5, pytest.approx(310.0))
    assert left.get_ylabel() == "Completed lots (50-day measurement window)"
    # the horizontal lines: PySCFabSim at its mean, the second at the mean of the runs
    heights = sorted(line.get_ydata()[0] for line in left.lines
                     if len(set(line.get_ydata())) == 1 and len(line.get_xdata()) == 2)
    assert heights == pytest.approx([2795.0, 2800.0])
    curve = [line for line in left.lines if list(line.get_xdata()) == [5, 50, 100]]
    assert len(curve) == 1 and list(curve[0].get_ydata()) == pytest.approx([310, 2810, 2780])
    # three seeds: a band for the curve of each panel, from the lower to the upper limit
    assert len(_bands(left)) == 1 and len(_bands(right)) == 2
    by_fleet = numbers["by_fleet"]
    assert sum(_band_limits(_bands(left)[0]), ()) == pytest.approx(sum(
        [(row["num_oht"], row["completed"]["ci95_low"], row["completed"]["ci95_high"])
         for row in by_fleet], ()))
    # ... and one for the interval of PySCFabSim
    (span,) = [patch for patch in left.patches if patch.get_height() > 0]
    low = numbers["pyscfabsim"]["ci95_low"]
    assert (span.get_y(), span.get_y() + span.get_height()) == pytest.approx(
        (low, numbers["pyscfabsim"]["ci95_high"])) and low < 2795.0
    # panel (b): the transport-blocked share and the utilization, each from its own numbers
    blocked, used = [line for line in right.lines if list(line.get_xdata()) == [5, 50, 100]]
    assert list(blocked.get_ydata()) == pytest.approx([61.0, 2.0, 2.0])
    assert list(used.get_ydata()) == pytest.approx([100.0, 26.0, 13.0])
    assert _band_limits(_bands(right)[0])[0] == pytest.approx(
        (5, by_fleet[0]["transport_blocked_starvation_pct"]["ci95_low"],
         by_fleet[0]["transport_blocked_starvation_pct"]["ci95_high"]))
    assert [tick.get_text() for tick in left.get_xticklabels()] == ["5", "50", "100"]
    assert left.get_xscale() == "log" and left.get_ylim()[0] == 0
    figures._pyplot().close(fig)
    # without the PySCFabSim runs the number is against the second line; no line, no number
    numbers = figures.fleet_numbers([str(fleet / "fleet")], 50)
    assert figures.smallest_fleet_note(numbers).replace("\N{MINUS SIGN}", "-") == \
        "-88.9% vs. \N{GREATER-THAN OR EQUAL TO}50-OHT mean"
    fig = figures.fleet_figure(numbers)
    assert _legend(fig.axes[0])[0].startswith("mean of U-FAST runs")
    figures._pyplot().close(fig)
    assert figures.smallest_fleet_note(figures.fleet_numbers([str(fleet / "fleet")], 0)) is None
    assert figures.smallest_fleet_note(figures.fleet_numbers([str(fleet / "fleet")], 5)) is None


def test_the_number_at_the_smallest_fleet_is_rounded_not_cut(tmp_path):
    for size, completed in ((5, 944), (50, 1000)):
        ufast(tmp_path / "fleet", size, 0, completed)
    numbers = figures.fleet_numbers([str(tmp_path / "fleet")], 50)
    assert figures.smallest_fleet_note(numbers).startswith("\N{MINUS SIGN}5.6% vs.")


def test_fleet_sizes_with_another_number_of_runs(tmp_path, capsys):
    pytest.importorskip("matplotlib")
    for seed, (five, fifty, two_hundred) in enumerate(((300, 2800, 2790), (340, 2860, 2810),
                                                         (380, 2920, 2830))):
        ufast(tmp_path / "fleet", 5, seed, five)
        ufast(tmp_path / "fleet", 50, seed, fifty)
        ufast(tmp_path / "fleet", 200, seed, two_hundred)
    ufast(tmp_path / "fleet", 100, 0, 2700)                       # one run only
    numbers = figures.fleet_numbers([str(tmp_path / "fleet")], 50)
    # the second line is the mean of the seven runs, not of the three fleet means
    assert numbers["plateau"]["runs"] == 7
    assert numbers["plateau"]["mean"] == pytest.approx((2800 + 2860 + 2920 + 2700
                                                        + 2790 + 2810 + 2830) / 7)
    fig = figures.fleet_figure(numbers)
    left = fig.axes[0]
    # 5-50 has a band; 200 stands alone behind the fleet without an interval: a whisker
    assert len(_bands(left)) == 1
    (whisker,) = _whiskers(left)
    alone = numbers["by_fleet"][-1]["completed"]
    assert whisker == pytest.approx((200, alone["ci95_low"], alone["ci95_high"]))
    assert alone["ci95_low"] < alone["mean"] < alone["ci95_high"]
    figures._pyplot().close(fig)
    figures.print_fleet(numbers)
    assert ("note: one run only with 100 OHTs: no confidence interval there"
            in capsys.readouterr().out)
    assert "mean of the 7 U-FAST runs with 50 OHTs or more (50, 100, 200)" in \
        "".join(_printed(figures.print_fleet, numbers, capsys))


def _printed(call, numbers, capsys):
    call(numbers)
    return capsys.readouterr().out


def test_one_seed_has_no_band_and_no_note(tmp_path, capsys):
    pytest.importorskip("matplotlib")
    for size, completed in ((5, 300), (20, 2700), (100, 2800)):
        ufast(tmp_path / "fleet", size, 0, completed)
    numbers = figures.fleet_numbers([str(tmp_path / "fleet")], 50)
    fig = figures.fleet_figure(numbers)
    assert all(not _bands(ax) for ax in fig.axes)
    figures._pyplot().close(fig)
    assert "note:" not in _printed(figures.print_fleet, numbers, capsys)


def test_tick_labels_that_would_touch_are_left_out(tmp_path):
    pytest.importorskip("matplotlib")
    sizes = (5, 10, 15, 20, 25, 50, 100, 200, 300)                # the grid of the paper
    for size in sizes:
        ufast(tmp_path / "fleet", size, 0, 100 * size)
    fig = figures.fleet_figure(figures.fleet_numbers([str(tmp_path / "fleet")], 50))
    renderer = fig.canvas.get_renderer()
    for ax in fig.axes:
        labels = [tick.label1 for tick in ax.xaxis.get_major_ticks()]
        assert [label.get_text() for label in labels] == [str(size) for size in sizes]
        shown = [label for label in labels if label.get_visible()]
        assert [label.get_text() for label in labels if not label.get_visible()] == ["25"]
        assert len(ax.get_xticks()) == len(sizes)                 # the tick stays
        boxes = [label.get_window_extent(renderer) for label in shown]
        gaps = [b.x0 - a.x1 for a, b in zip(boxes, boxes[1:])]
        assert min(gaps) >= figures.TICK_LABEL_GAP_PT * fig.dpi / 72.0 - 1e-6
    figures._pyplot().close(fig)
    # the first and the last label are kept: the one before the last gives way
    for size in (5, 95, 100, 1000, 1100):
        ufast(tmp_path / "ends", size, 0, 100 * size)
    fig = figures.fleet_figure(figures.fleet_numbers([str(tmp_path / "ends")], 50))
    labels = [tick.label1 for tick in fig.axes[0].xaxis.get_major_ticks()]
    assert [label.get_text() for label in labels if not label.get_visible()] == ["100", "1000"]
    assert [label.get_text() for label in labels if label.get_visible()] == ["5", "95", "1100"]
    figures._pyplot().close(fig)


def test_what_the_validation_figure_shows(validation):
    pytest.importorskip("matplotlib")
    numbers = figures.validation_numbers([str(validation / "val"), str(validation / "val_ref")])
    fig = figures.validation_figure(numbers)
    lots, cycle, on_time = fig.axes
    assert [text.get_text() for text in fig.legends[0].get_texts()] == [
        "PySCFabSim", "LogiFabSim", "U-FAST"]
    # per lot class the difference of U-FAST from PySCFabSim, centred on the group
    assert _texts(lots) == ["-0.3%", "+3.1%"]
    assert _texts(cycle) == ["-5.0%", "0.0%"]
    assert _texts(on_time) == ["-1.0 pp", "+13.0 pp"]
    assert [text.xy[0] for text in on_time.texts] == [0, 1]
    # ... and above every bar and whisker of its group
    hot = numbers["by_lot_class"]["Hot"]["on_time_pct"]
    assert on_time.texts[1].xy[1] == pytest.approx(
        max(hot[name]["ci95_high"] for name in numbers["simulators"]))
    # six bars per panel, in the colours of the simulators; whiskers where the runs differ
    for ax in fig.axes:
        assert len(ax.patches) == 6
        assert [tick.get_text() for tick in ax.get_xticklabels()] == ["Regular", "Hot"]
    from matplotlib.colors import to_hex
    assert [to_hex(p.get_facecolor()) for p in on_time.patches[:3]] == [
        figures.COLORS[name].lower() for name in ("PySCFabSim", "LogiFabSim", "U-FAST")]
    # the whiskers are the confidence intervals; none where the runs do not differ
    regular = numbers["by_lot_class"]["Regular"]["throughput"]
    assert [w[1:] for w in _whiskers(lots)] == [
        pytest.approx((regular[name]["ci95_low"], regular[name]["ci95_high"]))
        for name in ("PySCFabSim", "U-FAST")]
    assert len(_whiskers(on_time)) == 1 and len(_whiskers(cycle)) == 1
    # a whisker of a baseline is the highest of the group: the text is above it
    assert lots.texts[0].xy[1] == pytest.approx(regular["PySCFabSim"]["ci95_high"])
    assert regular["PySCFabSim"]["ci95_high"] > regular["PySCFabSim"]["mean"] > \
        regular["U-FAST"]["ci95_high"]
    assert on_time.texts[0].xy[1] == pytest.approx(96.0)     # U-FAST itself is at 95
    assert lots.get_yscale() == "log" and cycle.get_yscale() == "linear"
    assert lots.get_ylabel() == "Lots completed, days 14\N{EN DASH}60"
    figures._pyplot().close(fig)


def test_small_counts_and_values_of_zero_are_drawn(tmp_path):
    pytest.importorskip("matplotlib")
    for seed in range(3):
        ufast(tmp_path / "val", 200, seed, 2700, days=60, start=14.0, classes={
            "Regular": {"throughput": 2660, "avg_cycle_days": 38.0, "on_time_pct": 95.0},
            "Hot": {"throughput": 66, "avg_cycle_days": 24.0, "on_time_pct": 0.0},
            "SuperHot": {"throughput": 1, "avg_cycle_days": 12.0, "on_time_pct": 100.0}})
        baseline(tmp_path / "ref", "PySCFabSim", seed, 2700, days=60, start=14.0, classes={
            "Regular": {"throughput": 2670, "avg_cycle_days": 40.0, "on_time_pct": 96.0},
            "Hot": {"throughput": 64, "avg_cycle_days": 25.0, "on_time_pct": 80.0 + seed},
            "SuperHot": {"throughput": 1, "avg_cycle_days": 12.5, "on_time_pct": 100.0}})
    numbers = figures.validation_numbers([str(tmp_path / "val"), str(tmp_path / "ref")])
    assert numbers["lot_classes"] == ["Regular", "Hot", "SuperHot"]
    fig = figures.validation_figure(numbers)
    lots, _, on_time = fig.axes
    # one lot per run: the log axis starts below it, so the bar can be seen
    assert lots.get_ylim()[0] == pytest.approx(0.1)
    assert min(patch.get_height() for patch in lots.patches) == 1
    # an on-time rate of 0 is a value: its difference is written
    assert _texts(on_time) == ["-1.0 pp", "-81.0 pp", "0.0 pp"]
    assert len(on_time.patches) == 6 and sorted(p.get_height() for p in on_time.patches)[0] == 0
    figures._pyplot().close(fig)
    # the usual counts leave the axis at 1
    for seed in range(3):
        for folder, name in (("val", f"run_200_{seed}/result.json"),
                             ("ref", f"pyscfabsim_s{seed}.json")):
            path = tmp_path / folder / name
            data = json.loads(path.read_text())
            data["production"]["window"]["by_category"]["SuperHot"]["throughput"] = 4
            path.write_text(json.dumps(data))
    fig = figures.validation_figure(figures.validation_numbers(
        [str(tmp_path / "val"), str(tmp_path / "ref")]))
    assert fig.axes[0].get_ylim()[0] == pytest.approx(1.0)
    figures._pyplot().close(fig)
