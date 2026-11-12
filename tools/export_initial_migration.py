"""Export V2 Table1 initial traffic/PRB and one-time initial nonbase migration tables.

Run from repository root:
    python -B tools/export_initial_migration.py

Uses the EXACT production traffic.load_raw_traffic() and allocate() rules.
This is an all-base-receivers-online INITIALIZATION snapshot, NOT a solved schedule
and NOT an assumption that every base RRU is physically powered on at t=0.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from traffic import load_raw_traffic, allocate  # noqa: E402

DATA = ROOT / "data" / "current"
OUT = ROOT / "reports" / "v2_initial_migration"
TOL = 1e-6


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def md5_or_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def close(a, b, name, tol=TOL):
    if not math.isclose(a, b, abs_tol=tol, rel_tol=0):
        raise AssertionError(f"{name}: {a:.12f} != {b:.12f}")


def main():
    table1 = read_csv(DATA / "table_1_new_opt.csv")
    table5 = read_csv(DATA / "table_5.csv")
    coefficients = {
        r["基础覆盖区域"]: (float(r["数据量斜率"]), float(r["截距"]))
        for r in table5
    }
    by_cell = {r["基础覆盖区域"]: r for r in table1}
    if len(by_cell) != 260 or len(coefficients) != 260:
        raise AssertionError("Expected 260 unique Table1/Table5 internal cells")
    if set(by_cell) != set(coefficients):
        raise AssertionError("Table1 and Table5 cell IDs differ")

    raw = load_raw_traffic(DATA)
    online = set(raw.decision_cells)
    allocation = allocate(raw, online)
    if len(raw.profiles) != 731:
        raise AssertionError("Expected 731 internal Grids")

    per_cell_served = defaultdict(float)
    grids = []
    flows = []
    for grid_id, profile in sorted(raw.profiles.items()):
        online_receivers = sorted(c for c in profile.frozen_weight if c in online)
        denom = math.fsum(profile.frozen_weight[c] for c in online_receivers)
        weights = {}
        if denom > 0:
            weights = {c: profile.frozen_weight[c] / denom for c in online_receivers}
            route = "positive_frozen_weight"
        else:
            eligible = [c for c in online_receivers if profile.rsrp_by_cell[c] > -100]
            if eligible:
                strongest = max(profile.rsrp_by_cell[c] for c in eligible)
                winners = [c for c in eligible if profile.rsrp_by_cell[c] == strongest]
                weights = {c: (1.0 / len(winners) if c in winners else 0.0) for c in online_receivers}
                route = "strongest_rsrp"
            else:
                weights = {}
                route = "unserved"

        served = 0.0
        for c in online_receivers:
            amount = profile.demand_gb * weights.get(c, 0.0)
            per_cell_served[c] += amount
            served += amount
            if amount > 0:
                flows.append({
                    "grid_id": grid_id, "receiver_cell": c,
                    "rsrp_dbm": profile.rsrp_by_cell[c],
                    "post_migration_traffic_gb": f"{amount:.12f}",
                    "allocation_rule": route
                })
        lost = max(0.0, profile.demand_gb - served)
        close(served + lost, profile.demand_gb, "Grid balance " + grid_id)
        grids.append({
            "grid_id": grid_id,
            "original_grid_demand_gb": f"{profile.demand_gb:.12f}",
            "original_nonbase_gb": f"{profile.nonbase_gb:.12f}",
            "original_base_gb": f"{profile.demand_gb - profile.nonbase_gb:.12f}",
            "post_migration_served_gb": f"{served:.12f}",
            "post_migration_unserved_gb": f"{lost:.12f}",
            "allocation_rule": route,
            "covered_gt_minus100_dbm": int(any(profile.rsrp_by_cell[c] > -100 for c in online_receivers))
        })

    cell_rows = []
    for c, r in sorted(by_cell.items()):
        is_base = r["是否基础层小区"] == "1"
        before_gb = float(r["avg_traffic_gb"])
        table1_prb = float(r["avg_prb_utilization"])
        slope, intercept = coefficients[c]
        initial_prb_model = slope * before_gb + intercept
        after_gb = per_cell_served[c] if is_base else 0.0
        post_prb = slope * after_gb + intercept if is_base else None
        cell_rows.append({
            "cell_id": c,
            "cell_type": "base" if is_base else "nonbase_closed_after_initialization",
            "source_id": r["电源"],
            "rru_group": r["发射硬件组别"],
            "rru_id": r["发射硬件"],
            "initial_table1_traffic_gb": f"{before_gb:.12f}",
            "initial_table1_prb_ratio": f"{table1_prb:.12f}",
            "initial_table5_estimated_prb_ratio": f"{initial_prb_model:.12f}",
            "post_initial_migration_traffic_gb": f"{after_gb:.12f}",
            "post_initial_migration_table5_prb_ratio": "" if post_prb is None else f"{post_prb:.12f}",
            "change_traffic_gb": f"{after_gb - before_gb:.12f}",
        })

    initial = math.fsum(float(r["avg_traffic_gb"]) for r in table1)
    served = math.fsum(per_cell_served.values())
    unserved = math.fsum(float(g["post_migration_unserved_gb"]) for g in grids)
    close(initial, raw.original_total_gb, "Table1 vs raw total")
    close(initial, served + unserved, "Global conservation")
    close(served, math.fsum(allocation.cell_traffic_gb.values()), "Production allocation served")
    close(unserved, allocation.unallocated_gb, "Production allocation unserved")
    for c in online:
        close(per_cell_served[c], allocation.cell_traffic_gb.get(c, 0.), "Production per-cell " + c)

    write_csv(OUT / "cell_initial_vs_migrated.csv", list(cell_rows[0]), cell_rows)
    write_csv(OUT / "grid_initial_vs_migrated.csv", list(grids[0]), grids)
    write_csv(OUT / "grid_to_receiver_flow.csv", [
        "grid_id", "receiver_cell", "rsrp_dbm", "post_migration_traffic_gb", "allocation_rule"
    ], flows)
    summary = {
        "description": "Initialization snapshot with all internal base receivers eligible; NOT a solver time-0 schedule",
        "model": "V2 2.1.1",
        "traffic_total_gb": initial,
        "initial_nonbase_traffic_gb": raw.original_nonbase_gb,
        "post_migration_served_gb": served,
        "post_migration_unserved_gb": unserved,
        "cell_count": len(cell_rows),
        "grid_count": len(grids),
        "flow_rows": len(flows),
        "units": "traffic GB; PRB ratio (1.0 = 100%); RSRP dBm",
        "table1_prb_note": "Table1 observed initial PRB; Table5-derived PRB is separately labeled and not clipped to 100%.",
        "nonbase_prb_note": "After initialization nonbase is closed; post PRB is blank, NOT an active PRB=0 observation.",
        "source_sha256": {p.name: md5_or_sha(p) for p in [
            DATA / "table_1_new_opt.csv", DATA / "table_3.csv", DATA / "table_5.csv"
        ]}
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
