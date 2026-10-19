from dataclasses import replace
from pathlib import Path
import unittest

from backup_milp.data import load_problem, validate_problem
from backup_milp.solver import (
    _compute_power,
    _working_sources,
    WORK,
    SLEEP_POWER_OFF,
    SOURCE_OFF,
)
from backup_milp.user_solver import get_working_sources

ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = ROOT / "inputs" if (ROOT / "inputs" / "table_6_uncontrolled_load.csv").exists() else ROOT / "data_common"


class UncontrolledLoadOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_problem(INPUT_DIR)
        cls.base = replace(
            cls.data,
            uncontrolled_power_by_source={},
            uncontrolled_cell_power_by_rru={},
        )

    def test_problem_validation(self):
        self.assertEqual(validate_problem(self.data), [])
        self.assertEqual(len(self.data.unique_rru_rows()), 173)
        self.assertEqual(len(self.data.decision_cells), 202)

    def test_overlay_has_18_fixed_rrus_and_8_extra_carriers(self):
        self.assertEqual(len(self.data.uncontrolled_power_by_source), 8)
        self.assertEqual(len(self.data.uncontrolled_cell_power_by_rru), 8)
        self.assertAlmostEqual(sum(self.data.uncontrolled_power_by_source.values()), 3.48202447, places=8)
        self.assertAlmostEqual(sum(self.data.uncontrolled_cell_power_by_rru.values()), 0.34695319, places=8)

    def test_all_work_power_delta_matches_overlay(self):
        states = {group: WORK for group in self.data.groups}
        p0 = _compute_power(self.base, states, {}, set())
        p1 = _compute_power(self.data, states, {}, set())
        rru_source = {row.rru: row.source for row in self.data.rru_cells}
        for source in self.data.power_sources:
            expected = self.data.uncontrolled_power_by_source.get(source, 0.0)
            expected += sum(
                value
                for rru, value in self.data.uncontrolled_cell_power_by_rru.items()
                if rru_source.get(rru) == source
            )
            self.assertAlmostEqual(p1[source] - p0[source], expected, places=8)

    def test_extra_carrier_load_disappears_when_parent_rru_sleeps(self):
        states = {group: WORK for group in self.data.groups}
        target_rru = "AE1_1"
        target_group = next(row.group for row in self.data.rru_cells if row.rru == target_rru)
        states[target_group] = SLEEP_POWER_OFF
        p0 = _compute_power(self.base, states, {}, set())
        p1 = _compute_power(self.data, states, {}, set())
        rru_source = {row.rru: row.source for row in self.data.rru_cells}
        expected = self.data.uncontrolled_power_by_source.get("AE", 0.0)
        expected += sum(
            value
            for rru, value in self.data.uncontrolled_cell_power_by_rru.items()
            if rru_source.get(rru) == "AE" and rru != target_rru
        )
        self.assertAlmostEqual(p1["AE"] - p0["AE"], expected, places=8)

    def test_always_on_rru_keeps_source_working_until_source_is_off(self):
        all_sleep = {group: SLEEP_POWER_OFF for group in self.data.groups}
        self.assertIn("AE", _working_sources(self.data, all_sleep))
        self.assertIn("AE", get_working_sources(self.data, all_sleep, set(), set(self.data.power_sources)))
        ae_groups = {g for g, source in self.data.group_source().items() if source == "AE"}
        all_off = dict(all_sleep)
        all_off.update({group: SOURCE_OFF for group in ae_groups})
        self.assertNotIn("AE", _working_sources(self.data, all_off))
        self.assertNotIn("AE", get_working_sources(self.data, all_sleep, set(), set(self.data.power_sources) - {"AE"}))


if __name__ == "__main__":
    unittest.main()