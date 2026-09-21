"""2026-09-18 rules: restore base=0 demand, pre-migrate, then schedule.

The pinned shared service-cell list, grid universe, power models and batteries
stay unchanged. Original non-base cells supply demand only, never coverage.
"""
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
import hashlib
import math
import numpy as np

from .data_loader import iter_grid_rows, load_relations
from .shared_alignment import load_shared_scenario
from .model_engine import WORK, _active_cells, _migrate

THRESHOLDS = (-110, -105, -100, -95)


def restore_nonbase_demand(root: Path, scenario):
    source = root / 'cooperation_final_extract'
    relations = load_relations(source, include_out=True)
    relation = {r.cell: r for r in relations}
    assert len(relation) == len(relations)
    nonbase = {r.cell for r in relations if r.is_base_cell == 0}
    serving = scenario.opt_cells | scenario.out_cells
    assert not nonbase & serving
    universe = set(scenario.optimization_grids)
    extra = defaultdict(dict)
    by_cell = defaultdict(float)
    by_source = defaultdict(float)
    outside = 0.0
    for row in iter_grid_rows(source):
        if row.cell not in nonbase:
            continue
        if row.traffic_gb < 0 or not math.isfinite(row.traffic_gb):
            raise ValueError('Non-base traffic must be finite and nonnegative')
        grid = row.grid_x, row.grid_y
        if grid not in universe:
            outside += row.traffic_gb
            continue
        if row.traffic_gb > 0:
            extra[grid][row.cell] = extra[grid].get(row.cell, 0.0) + row.traffic_gb
        by_cell[row.cell] += row.traffic_gb
        by_source[relation[row.cell].source] += row.traffic_gb
    provenance = {
        'source': str(source.relative_to(root)),
        'source_sha256': {name: hashlib.sha256((source/name).read_bytes()).hexdigest()
                          for name in ('table_1_new_opt.csv', 'table_1_new_out.csv', 'table_3.csv')},
        'selection': 'original Table1 base=0; only existing 914 shared grids; original grid coordinates joined by GridX/GridY',
        'extra_traffic_by_cell_GB': dict(sorted(by_cell.items())),
        'extra_traffic_by_source_GB': dict(by_source),
        'extra_traffic_GB': sum(by_cell.values()),
        'nonbase_outside_shared_grids_not_added_GB': outside,
        'previously_removed_base1_external_cells_restored': False,
    }
    return dict(extra), provenance


def initialize_migration(scenario, extra):
    """Apply pre-schedule migration at t=0 with all eligible base RRUs WORK.

    Weak base holdings and all non-base holdings enter the same per-grid pool.
    A frozen retained-traffic snapshot supplies receiver proportions. This step
    consumes no time or battery and is distinct from the schedule's t=0 action.
    """
    traffic = {g: dict(q) for g, q in scenario.initial_grid_traffic.items()}
    for g, values in extra.items():
        for cell, q in values.items():
            if cell in scenario.opt_cells | scenario.out_cells:
                raise ValueError('Extra demand cell must not be a serving cell')
            traffic.setdefault(g, {})[cell] = traffic.get(g, {}).get(cell, 0.0) + q
    before = {g: dict(q) for g, q in traffic.items()}
    pool = defaultdict(float, scenario.initial_suspended_by_grid)
    total = sum(sum(q.values()) for q in before.values()) + sum(pool.values())
    active = _active_cells(scenario, {h: WORK for h in scenario.hardware_specs}, scenario.power_initial_kwh, 0)
    _, suspended, computed_total = _migrate(scenario, traffic, pool, active)
    assert abs(computed_total - total) < 1e-8

    # Independently vectorize the one-step allocation, including unknown source
    # cells as demand-only columns, without calling any migration helper.
    cells = sorted((scenario.opt_cells | scenario.out_cells) | {c for v in extra.values() for c in v})
    ci = {c: i for i, c in enumerate(cells)}
    grids = list(scenario.optimization_grids)
    original = np.zeros((len(grids), len(cells)))
    eligible = np.zeros_like(original, dtype=bool)
    for i, g in enumerate(grids):
        for c, q in before.get(g, {}).items():
            original[i, ci[c]] = q
        for c, signal in scenario.grid_rsrp.get(g, {}).items():
            eligible[i, ci[c]] = c in active and signal >= scenario.rsrp_threshold
    held = np.where(eligible, original, 0.0)
    source_pool = (original - held).sum(axis=1) + np.array([scenario.initial_suspended_by_grid.get(g, 0.0) for g in grids])
    weight_sum = held.sum(axis=1)
    counts = eligible.sum(axis=1)
    expected = held.copy()
    ready = (source_pool > 1e-12) & (counts > 0)
    positive = ready & (weight_sum > 1e-12)
    zero = ready & ~positive
    expected[positive] += held[positive] * (source_pool[positive] / weight_sum[positive])[:, None]
    expected[zero] += eligible[zero] * (source_pool[zero] / counts[zero])[:, None]
    source_pool[ready] = 0
    error = pool_error = grid_error = 0.0
    for i, g in enumerate(grids):
        observed = np.array([traffic.get(g, {}).get(c, 0.0) for c in cells])
        error = max(error, float(np.max(np.abs(observed - expected[i]))))
        pool_error = max(pool_error, abs(pool.get(g, 0.0) - source_pool[i]))
        grid_error = max(grid_error, abs(sum(traffic.get(g, {}).values()) + pool.get(g, 0.0)
                                         - sum(before.get(g, {}).values()) - scenario.initial_suspended_by_grid.get(g, 0.0)))
    assert max(error, pool_error, grid_error) < 1e-8
    serving = scenario.opt_cells | scenario.out_cells
    assert all(c in serving for q in traffic.values() for c in q)
    result = replace(scenario, initial_grid_traffic=traffic,
                     initial_suspended_by_grid={g: q for g, q in pool.items() if q > 0},
                     total_initial_traffic=total)
    return result, {'total_demand_GB': total, 'initial_suspended_GB': suspended,
                    'initial_served_GB': computed_total - suspended,
                    'independent_initialization_max_cell_error_GB': error,
                    'independent_initialization_max_pool_error_GB': pool_error,
                    'max_grid_conservation_error_GB': grid_error,
                    'initialization_seconds_elapsed_in_business_model': 0,
                    'order': 'all available shared base cells active -> pool non-base and weak holdings -> proportional migration -> apply optimized t0 schedule'}


def load_meeting_scenario(root: Path, threshold: int):
    if threshold not in THRESHOLDS:
        raise ValueError('Unsupported meeting experiment threshold')
    original = load_shared_scenario(root)
    extra, provenance = restore_nonbase_demand(root, original)
    masks = defaultdict(int)
    for i, g in enumerate(original.optimization_grids):
        for c, signal in original.grid_rsrp[g].items():
            if signal >= threshold:
                masks[c] |= 1 << i
    scenario = replace(original, rsrp_threshold=threshold, migration_rsrp_threshold=threshold,
                       release_weak_holdings=True, migration_weight_basis='current',
                       cell_good_grid_masks=dict(masks))
    result, audit = initialize_migration(scenario, extra)
    audit.update(provenance)
    audit.update({'rule_version': 'meeting-2026-09-18-nonbase-unified-rsrp-v1',
                  'coverage_and_receive_and_release_threshold_dBm': threshold,
                  'shared_initial_traffic_GB': original.total_initial_traffic,
                  'source_shared_dataset': original.input_paths.dataset_version})
    return result, audit
