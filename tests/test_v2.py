from pathlib import Path
import csv, json, math, random, sys, unittest
from dataclasses import replace, asdict

ROOT = Path(__file__).resolve().parents[1]
(ROOT / "outputs").mkdir(exist_ok=True)
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "src"))
from data_loader import (
    load_problem,
    ProblemData,
    RruCell,
    PowerSource,
    GridRecord,
    PrbCoefficient,
    RruPowerModel,
    WORK,
)
from traffic import load_raw_traffic, allocate, RawTrafficDataset, GridProfile
from event_replay import ReplayEngine, ControlEvent, Snapshot
from independent_validator import validate_trace
from rules import Scenario, power_prb_fraction
from search.fast_snapshot import FastCaptureEngine
from search.state import replay_states


def tiny(n=6, energy=0.12345):
    rows = [RruCell(f"p{i}", f"g{i}", f"r{i}", f"c{i}", 0.1, 0, 0, 0, 1) for i in range(n)]
    d = ProblemData(
        rows,
        {f"p{i}": PowerSource(f"p{i}", energy if i == 0 else energy * 10, 0) for i in range(n)},
        [GridRecord("0,0", 0, 0, f"c{i}", -80, 10) for i in range(n)],
        [],
        {f"c{i}": PrbCoefficient(f"c{i}", 1, 0) for i in range(n)},
        {
            f"r{i}": RruPowerModel(f"r{i}", 0, 0, 0, 0.2, (0,), 1, (f"c{i}",), True)
            for i in range(n)
        },
    )
    t = RawTrafficDataset(
        {
            "0,0": GridProfile(
                n * 10, {f"c{i}": 1 / n for i in range(n)}, {f"c{i}": -80 for i in range(n)}, 0
            )
        },
        frozenset(d.decision_cells),
        frozenset(),
        frozenset(),
        n * 10,
        0,
        n * 10,
        0,
        n,
    )
    return d, t


class Contract(unittest.TestCase):
    def test_power_clip(self):
        self.assertEqual([power_prb_fraction(x) for x in [80, 100, 150, 250]], [0.8, 1, 1, 1])

    def test_actual_rru_power_at_four_prbs(self):
        for raw in [80, 100, 150, 250]:
            d, t = tiny()
            d.prb_coefficients = {c: PrbCoefficient(c, 0, raw) for c in d.decision_cells}
            d.rru_power_models = {
                k: replace(v, prb_slopes=(2.0,)) for k, v in d.rru_power_models.items()
            }
            r = ReplayEngine(d, t).replay(Scenario(None), [])
            self.assertAlmostEqual(
                r.trace[0]["power_by_source_kw"]["p0"], 1 + 2 * min(100, raw) / 100, 12
            )
            self.assertTrue(validate_trace(d, [], r)["pass"])

    def test_six_to_five_fractional_depletion(self):
        d, t = tiny()
        r = ReplayEngine(d, t).replay(Scenario(None), [])
        self.assertEqual(r.trace[0]["working_sources"], 6)
        self.assertEqual(r.trace[-1]["working_sources"], 5)
        self.assertAlmostEqual(r.duration_h * 60, 7.407, 8)
        self.assertEqual(r.reason, "working_sources_below_6")
        self.assertTrue(validate_trace(d, [], r)["pass"])

    def test_initial_five_infeasible(self):
        d, t = tiny(5)
        r = ReplayEngine(d, t).replay(Scenario(None), [])
        self.assertEqual(r.duration_h, 0)
        self.assertEqual(r.reason, "working_sources_below_6")
        self.assertTrue(validate_trace(d, [], r)["pass"])

    def test_external_injection_rejected(self):
        d, t = tiny()
        d.external_cells = {"outside"}
        t = replace(t, external_cells=frozenset({"outside"}))
        with self.assertRaises(ValueError):
            ReplayEngine(d, t)

    def test_mode4_off_does_not_count_source(self):
        d, t = tiny()
        r = ReplayEngine(d, t).replay(
            Scenario(None), [ControlEvent(0, "关闭", "方式4", "g0", "r0")]
        )
        self.assertEqual(r.trace[0]["working_sources"], 5)
        self.assertEqual(r.duration_h, 0)
        self.assertTrue(
            validate_trace(d, [ControlEvent(0, "关闭", "方式4", "g0", "r0")], r)["pass"]
        )

    def test_no_horizon_even_legacy_argument(self):
        d, t = tiny(6, energy=20)
        r = ReplayEngine(d, t).replay(Scenario(None), [], 12)
        self.assertGreater(r.duration_h, 12)
        self.assertEqual(r.reason, "working_sources_below_6")
        self.assertTrue(validate_trace(d, [], r)["pass"])

    def test_task_caps_and_unserved_not_hard_constraint(self):
        s = Snapshot(731, 622, 731, 1, 50, 100, 225, "x", {"x": 225}, {}, 6)
        self.assertIsNone(ReplayEngine._failure(s, None))
        self.assertEqual(ReplayEngine._failure(s, 200), "prb_cap_exceeded")
        self.assertIsNone(ReplayEngine._failure(s, 250))
        self.assertIsNone(ReplayEngine._failure(s, 300))
        self.assertEqual(
            ReplayEngine._failure(replace(s, working_sources=5), None),
            "working_sources_below_6",
        )

    def test_capacity_is_not_clipped(self):
        d, t = tiny()
        d.prb_coefficients = {c: PrbCoefficient(c, 30, 0) for c in d.decision_cells}
        for cap, valid in [(None, True), (200, False), (250, False), (300, True)]:
            r = ReplayEngine(d, t).replay(Scenario(cap), [])
            self.assertEqual(r.trace[0]["valid"], valid)
            self.assertTrue(validate_trace(d, [], r)["pass"])

    def test_zero_weight_and_no_receiver(self):
        profile = GridProfile(8, {"a": 1, "b": 0, "c": 0}, {"a": -80, "b": -80, "c": -80}, 0)
        t = RawTrafficDataset(
            {"x": profile}, frozenset(["a", "b", "c"]), frozenset(), frozenset(), 8, 0, 8, 0, 3
        )
        self.assertEqual(allocate(t, {"a", "b"}).cell_traffic_gb, {"a": 8, "b": 0})
        self.assertEqual(allocate(t, {"b", "c"}).cell_traffic_gb, {"b": 4, "c": 4})
        self.assertEqual(allocate(t, set()).unallocated_gb, 8)

    def test_independent_validator_catches_tampering(self):
        d, t = tiny()
        r = ReplayEngine(d, t).replay(Scenario(None), [])
        r.trace[0]["total_power_kw"] += 1
        with self.assertRaises(AssertionError):
            validate_trace(d, [], r)

    def test_missing_depletion_event_rejected(self):
        d, t = tiny()
        r = ReplayEngine(d, t).replay(Scenario(None), [])
        r.depletion_events = []
        with self.assertRaises(AssertionError):
            validate_trace(d, [], r)

    def test_tampered_action_count_rejected(self):
        d, t = tiny()
        r = ReplayEngine(d, t).replay(Scenario(None), [])
        r.events_applied = 1
        with self.assertRaises(AssertionError):
            validate_trace(d, [], r)

    def test_nonzero_unserved_allowed_in_replay_and_search(self):
        import tempfile, time
        from search.initial_repair import repair_initial
        from search.cleanup import cleanup

        d, t = tiny(7)
        d.rru_cells[-1] = replace(d.rru_cells[-1], power_off_count=1)
        d.grid_records = [GridRecord(str(i), 0, 0, f"c{i}", -80, 10) for i in range(7)]
        t = replace(
            t,
            profiles={
                str(i): GridProfile(10, {f"c{i}": 1}, {f"c{i}": -80}, 0) for i in range(7)
            },
        )
        e = FastCaptureEngine(d, t)
        r = e.replay(Scenario(None), [])
        self.assertTrue(r.trace[0]["valid"])
        self.assertEqual(r.trace[0]["unallocated_gb"], 10)
        self.assertTrue(validate_trace(d, [], r)["pass"])
        ans = repair_initial(e, cap=None, deadline=time.perf_counter() + 2, beam_width=4)
        self.assertIsNotNone(ans.replay)
        with tempfile.TemporaryDirectory(dir=ROOT / "outputs") as out:
            ev, stats = cleanup(e, None, [], 0.1, out)
            self.assertGreater(stats["best_minutes"], 0)


class Integrated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = load_problem(ROOT / "data/current")
        cls.t = load_raw_traffic(ROOT / "data/current")
        cls.e = ReplayEngine(cls.d, cls.t)

    def test_scope(self):
        self.assertEqual(
            (
                len(self.d.network_all),
                len(self.d.unique_rru_rows()),
                len(self.d.power_sources),
                len(self.t.profiles),
            ),
            (260, 173, 25, 731),
        )
        self.assertFalse(self.t.external_cells)
        self.assertFalse(self.d.external_outages)
        self.assertEqual(len(list((ROOT / "data/current").glob("*.csv"))), 5)

    def test_reconstruct_all_260_demand(self):
        with (ROOT / "data/current/table_1_new_opt.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        demand = {r["基础覆盖区域"]:float(r["avg_traffic_gb"]) for r in rows}
        self.assertAlmostEqual(math.fsum(demand.values()), self.t.original_total_gb, 7)
        self.assertAlmostEqual(math.fsum(demand[c] for c in self.t.nonbase_cells), self.t.original_nonbase_gb, 7)
        a = allocate(self.t, set(self.t.decision_cells))
        self.assertAlmostEqual(
            math.fsum(a.cell_traffic_gb.values()), self.t.original_total_gb, 7
        )
        self.assertEqual(a.unallocated_gb, 0)

    def test_every_grid_matches_migration_audit(self):
        with (ROOT / "provenance/20261111/grid_initialization.csv").open(
            encoding="utf-8-sig"
        ) as f:
            for r in csv.DictReader(f):
                p = self.t.profiles[r["GridX"] + "," + r["GridY"]]
                self.assertAlmostEqual(p.demand_gb, float(r["初始化后基础流量GB"]), 8)
                self.assertAlmostEqual(math.fsum(p.frozen_weight.values()), 1, 12)

    def test_per_source_calibration(self):
        with (ROOT / "provenance/20261111/table_2_recalibration.csv").open(
            encoding="utf-8-sig"
        ) as f:
            for r in csv.DictReader(f):
                p = self.d.power_sources[r["电源"]]
                w = float(r["参考动态功耗W_kW"])
                self.assertAlmostEqual(p.static_kw, w / 4, 10)
                self.assertAlmostEqual(p.initial_kwh, 5 * w, 9)
                intercept = sum(
                    self.d.rru_power_models[k].intercept_kw
                    for k, row in self.d.unique_rru_rows().items()
                    if row.source == p.source
                )
                self.assertAlmostEqual(intercept, float(r["RRU截距kW"]), 10)

    def test_random_rru_switches_path_independent(self):
        rng = random.Random(20261106)
        rrus = sorted(self.e.rrus)
        for _ in range(60):
            on = set(rng.sample(rrus, rng.randrange(174)))
            cells = {c for c, r in self.e.cell_rru.items() if r in on}
            a = allocate(self.t, cells)
            restored = set(rrus)
            for r in rrus:
                if r not in on:
                    restored.remove(r)
            b = allocate(self.t, {c for c, r in self.e.cell_rru.items() if r in restored})
            self.assertEqual(a, b)
            self.assertAlmostEqual(
                math.fsum(a.cell_traffic_gb.values()) + a.unallocated_gb,
                self.t.original_total_gb,
                7,
            )

    def test_repeated_mode4_exact_replay_and_restore(self):
        ev = self.e.all_work_events()
        row = next(row for row in self.e.rrus.values() if row.carrier_shutdown > 0)
        ev += [
            ControlEvent(i, "关闭" if i % 2 else "开启", "方式4", row.group, row.rru)
            for i in [1, 2, 3, 4]
        ]
        r, states = replay_states(FastCaptureEngine(self.d, self.t), None, ev, independent=True)
        reference = ReplayEngine(self.d, self.t).replay(Scenario(None), ev)
        self.assertEqual(r.to_dict(), reference.to_dict())
        frames = {x.minute: x for x in states}
        self.assertEqual(frames[0].snapshot.prb_by_cell, frames[2].snapshot.prb_by_cell)
        self.assertEqual(frames[0].snapshot.prb_by_cell, frames[4].snapshot.prb_by_cell)

    def test_different_legal_off_on_orders(self):
        rows = [r for r in self.e.rrus.values() if r.carrier_shutdown > 0][:2]
        base = self.e.all_work_events()
        snapshots = []
        for ordered in [rows, list(reversed(rows))]:
            ev = (
                base
                + [
                    ControlEvent(i, "关闭", "方式4", r.group, r.rru)
                    for i, r in enumerate(ordered, 1)
                ]
                + [
                    ControlEvent(i, "开启", "方式4", r.group, r.rru)
                    for i, r in enumerate(reversed(ordered), 3)
                ]
            )
            _, states = replay_states(
                FastCaptureEngine(self.d, self.t), None, ev, independent=True
            )
            snapshots.append(next(s.snapshot for s in states if s.minute == 4))
        self.assertEqual(snapshots[0], snapshots[1])

    def test_illegal_repeat_and_fractional_minute(self):
        ev = self.e.all_work_events()
        row = next(r for r in self.e.rrus.values() if r.carrier_shutdown > 0)
        with self.assertRaises(ValueError):
            self.e.replay(
                Scenario(None), ev + [ControlEvent(1.5, "关闭", "方式4", row.group, row.rru)]
            )
        with self.assertRaises(ValueError):
            self.e.replay(
                Scenario(None),
                ev
                + [
                    ControlEvent(1, "关闭", "方式4", row.group, row.rru),
                    ControlEvent(2, "关闭", "方式4", row.group, row.rru),
                ],
            )

    def test_all_tasks_exact_reference_and_independent(self):
        for cap in [None, 200, 250, 300]:
            ev = self.e.all_work_events()
            a = self.e.replay(Scenario(cap), ev)
            b = FastCaptureEngine(self.d, self.t).replay(Scenario(cap), ev)
            self.assertEqual(a.to_dict(), b.to_dict())
            self.assertTrue(validate_trace(self.d, ev, a)["pass"])
            self.assertEqual(a.events_applied, len(ev))

    def test_joint_screen_interface_all_caps(self):
        import numpy as np
        from search.joint_takeover import GridScreen

        screen = GridScreen(self.e)
        mask = np.ones(len(screen.cells), dtype=bool)
        for cap in [None, 200, 250, 300]:
            s = screen.screen(mask, cap)
            self.assertEqual(s.working_sources, 25)
            self.assertEqual(s.covered, 731)
            self.assertEqual(s.violation_count, 0)

    def test_old_table4_not_accepted(self):
        import shutil, tempfile

        with tempfile.TemporaryDirectory(dir=ROOT / "outputs") as folder:
            out = Path(folder)
            for p in (ROOT / "data/current").glob("*.csv"):
                shutil.copy2(p, out / p.name)
            (out / "table_4.csv").write_text("not a V2 input", encoding="utf8")
            with self.assertRaises(ValueError):
                load_problem(out)


if __name__ == "__main__":
    unittest.main()
