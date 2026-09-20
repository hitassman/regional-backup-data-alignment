from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from collections import defaultdict
from typing import Mapping
import csv
import math

from .data_loader import (
    DATA_FILES,
    ExternalShutdownRow,
    RruPowerRow,
    load_csv,
    load_external_shutdown_rows,
    load_power_rows,
    load_relations,
    load_rru_power_rows,
    load_traffic_prb_file,
    iter_grid_rows,
)
from .model_inputs import ModelInputPaths, prepare_model_inputs


WORK = "work"
SLEEP_POWEROFF = "sleep_poweroff"
SLEEP_EXTREME = "sleep_extreme"
SLEEP_DEEP = "sleep_deep"
CARRIER_SHUTDOWN = "carrier_shutdown"

SLEEP_STATES = {SLEEP_POWEROFF, SLEEP_EXTREME, SLEEP_DEEP}
STATE_TO_MODE_INDEX = {
    SLEEP_POWEROFF: 0,
    SLEEP_EXTREME: 1,
    SLEEP_DEEP: 2,
    CARRIER_SHUTDOWN: 3,
}
MODE_INDEX_TO_STATE = {
    0: SLEEP_POWEROFF,
    1: SLEEP_EXTREME,
    2: SLEEP_DEEP,
}
GridKey = tuple[int, int]


@dataclass(frozen=True)
class HardwareSpec:
    hardware: str
    group: str
    power: str
    cells: tuple[str, ...]
    energy_modes: tuple[int, int, int, int]
    selected_sleep_state: str | None


@dataclass(frozen=True)
class Scenario:
    project_root: Path
    data_dir: Path
    input_paths: ModelInputPaths
    rsrp_threshold: float
    optimization_grids: tuple[GridKey, ...]
    grid_rsrp: dict[GridKey, dict[str, float]]
    cell_good_grid_masks: dict[str, int]
    initial_grid_traffic: dict[GridKey, dict[str, float]]
    total_initial_traffic: float
    ignored_initial_traffic: float
    opt_cells: frozenset[str]
    out_cells: frozenset[str]
    cell_to_hardware: dict[str, str]
    hardware_specs: dict[str, HardwareSpec]
    group_to_hardware: dict[str, tuple[str, ...]]
    power_to_hardware: dict[str, tuple[str, ...]]
    power_initial_kwh: dict[str, float]
    power_static_kw: dict[str, float]
    shutdown_time_h: dict[str, float]
    table5_coefficients: dict[str, tuple[float, float]]
    hardware_power_models: dict[str, RruPowerRow]
    warnings: tuple[str, ...]
    release_weak_holdings: bool = False
    migration_weight_basis: str = "current"
    migration_rsrp_threshold: float | None = None
    initial_suspended_by_grid: dict[GridKey, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SimulationConfig:
    dt_minutes: int = 1
    horizon_hours: float = 12.0
    coverage_target: float = 0.85
    min_working_powers: int = 6
    rsrp_threshold: float = -110.0


@dataclass(frozen=True)
class TimelineRow:
    step: int
    time_min: int
    time_h: float
    coverage_rate: float
    good_grids: int
    total_grids: int
    working_powers: int
    suspended_traffic: float
    total_current_traffic: float
    depleted_powers: int
    min_remaining_kwh: float
    alive: bool
    failure_reason: str


@dataclass(frozen=True)
class SimulationResult:
    config: SimulationConfig
    scenario: Scenario
    timeline: tuple[TimelineRow, ...]
    backup_duration_h: float
    power_depletion_min: dict[str, float]
    assumptions: tuple[str, ...]


class Schedule:
    """Minute-indexed hardware state schedule.

    A missing hardware entry means WORK. This makes an all-work baseline small
    and lets later heuristics emit only state changes.
    """

    def __init__(self, states_by_minute: Mapping[int, Mapping[str, str]] | None = None):
        if any(not math.isfinite(float(t)) or float(t) != int(t) for t in (states_by_minute or {})):
            raise ValueError("Schedule actions require integer minutes")
        self._states = {int(t): dict(values) for t, values in (states_by_minute or {}).items()}
        self._times = sorted(self._states)

    def state_at(self, time_min: int, hardware: str) -> str:
        for start in reversed(self._times):
            if start <= time_min:
                return self._states[start].get(hardware, WORK)
        return WORK

    def snapshots(self) -> dict[int, dict[str, str]]:
        """Return defensive copies of the explicit schedule snapshots."""
        return {time_min: dict(states) for time_min, states in self._states.items()}


def write_schedule_csv(path: Path, schedule: Schedule, hardware_names: list[str]) -> None:
    """Write compact, full snapshots that can be loaded without hidden state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    hardware_names = sorted(hardware_names)
    previous: dict[str, str] | None = None
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time_min", "hardware", "state"])
        for time_min, raw_states in sorted(schedule.snapshots().items()):
            states = {
                hardware: raw_states.get(hardware, WORK)
                for hardware in hardware_names
            }
            if states == previous:
                continue
            for hardware in hardware_names:
                writer.writerow([time_min, hardware, states[hardware]])
            previous = states


def read_schedule_csv(path: Path) -> Schedule:
    """Load a schedule produced by :func:`write_schedule_csv`."""
    snapshots: dict[int, dict[str, str]] = defaultdict(dict)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        expected = {"time_min", "hardware", "state"}
        if set(reader.fieldnames or ()) != expected:
            raise ValueError(f"Unexpected schedule columns in {path}: {reader.fieldnames}")
        for row in reader:
            minute = int(row["time_min"])
            if row["hardware"] in snapshots[minute]:
                raise ValueError(f"Duplicate schedule row at {minute}: {row['hardware']}")
            snapshots[minute][row["hardware"]] = row["state"]
    return Schedule(snapshots)


def _ceil_minute(time_h: float, dt_minutes: int) -> int:
    raw = time_h * 60.0 / dt_minutes
    return int(math.ceil(raw - 1e-12) * dt_minutes)


def _selected_sleep_state(flags: tuple[int, int, int, int]) -> str | None:
    for index in range(3):
        if flags[index] == 1:
            return MODE_INDEX_TO_STATE[index]
    return None


def _load_model_table5(path: Path) -> dict[str, tuple[float, float]]:
    return {row.cell: (row.slope, row.intercept) for row in load_traffic_prb_file(path)}


def _suffix_similarity(target: str, source: str) -> tuple[bool, bool, int, str]:
    target_suffix = target.rsplit("-", 1)[-1]
    source_suffix = source.rsplit("-", 1)[-1]
    same_sector = target_suffix[-1:] == source_suffix[-1:]
    same_layer = target_suffix[:1] == source_suffix[:1]
    try:
        numeric_distance = abs(int(target_suffix) - int(source_suffix))
    except ValueError:
        numeric_distance = 10_000
    return (not same_sector, not same_layer, numeric_distance, source)


def _align_hardware_power_models(
    hardware_specs: Mapping[str, HardwareSpec],
    raw_models: Mapping[str, RruPowerRow],
    warnings: list[str],
) -> dict[str, RruPowerRow]:
    """Use Table1 cell ownership while preserving the nearest Table6 slope slots."""
    aligned: dict[str, RruPowerRow] = {}
    for hardware, spec in hardware_specs.items():
        model = raw_models.get(hardware)
        if model is None:
            continue
        source_slots = list(zip(model.cells, model.load_slopes))
        used: set[int] = set()
        slopes: list[float | None] = []
        donor_notes: list[str] = []
        for cell in spec.cells:
            exact = next(
                (index for index, (source, slope) in enumerate(source_slots) if source == cell and slope is not None),
                None,
            )
            if exact is not None:
                donor_index = exact
            else:
                available = [
                    index
                    for index, (_, slope) in enumerate(source_slots)
                    if slope is not None and index not in used
                ]
                if not available:
                    available = [index for index, (_, slope) in enumerate(source_slots) if slope is not None]
                if not available:
                    slopes.append(None)
                    donor_notes.append(f"{cell}<-missing")
                    continue
                donor_index = min(available, key=lambda index: _suffix_similarity(cell, source_slots[index][0]))
                donor_notes.append(f"{cell}<-{source_slots[donor_index][0]}")
            used.add(donor_index)
            slopes.append(source_slots[donor_index][1])
        if tuple(model.cells) != spec.cells:
            detail = ",".join(donor_notes) or "exact Table1 subset"
            warnings.append(f"Table6 {hardware} realigned to Table1 cells ({detail}).")
        aligned[hardware] = RruPowerRow(
            hardware=model.hardware,
            energy_power_kw=model.energy_power_kw,
            load_slopes=tuple(slopes),
            intercept_kw=model.intercept_kw,
            cells=spec.cells,
        )
    return aligned


def build_scenario(data_dir: Path, project_root: Path, rsrp_threshold: float = -110.0) -> Scenario:
    input_paths = prepare_model_inputs(data_dir, project_root)
    ranges: list[GridKey] = []
    with input_paths.optimization_range.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            ranges.append((int(row["GridX"]), int(row["GridY"])))

    relations = load_relations(data_dir, include_out=True)
    table5 = _load_model_table5(input_paths.table5_opt)
    effective_opt_cells = set(table5)
    shutdown_rows = load_external_shutdown_rows(data_dir)
    table4_cells = {row.cell for row in shutdown_rows}
    opt_rows = [
        row
        for row in relations
        if row.source == "opt" and row.is_base_cell == 1 and row.cell in effective_opt_cells
    ]
    out_rows = [
        row
        for row in relations
        if row.source == "out" and row.is_base_cell == 1 and row.cell in table4_cells
    ]
    opt_cells = frozenset(row.cell for row in opt_rows)
    out_cells = frozenset(row.cell for row in out_rows)

    hardware_rows: dict[str, list] = defaultdict(list)
    for row in opt_rows:
        hardware_rows[row.hardware].append(row)
    hardware_specs: dict[str, HardwareSpec] = {}
    cell_to_hardware: dict[str, str] = {}
    group_to_hardware: dict[str, list[str]] = defaultdict(list)
    power_to_hardware: dict[str, list[str]] = defaultdict(list)
    warnings: list[str] = []
    for hardware, rows in hardware_rows.items():
        first = rows[0]
        flags = first.energy_modes
        if any(row.energy_modes != flags for row in rows[1:]):
            warnings.append(f"Hardware {hardware} has inconsistent mode flags; first row used.")
        cells = tuple(sorted({row.cell for row in rows}))
        selected = _selected_sleep_state(flags)
        hardware_specs[hardware] = HardwareSpec(
            hardware=hardware,
            group=first.group,
            power=first.power,
            cells=cells,
            energy_modes=flags,
            selected_sleep_state=selected,
        )
        group_to_hardware[first.group].append(hardware)
        power_to_hardware[first.power].append(hardware)
        for cell in cells:
            cell_to_hardware[cell] = hardware

    grid_rsrp: dict[GridKey, dict[str, float]] = defaultdict(dict)
    initial_grid_traffic: dict[GridKey, dict[str, float]] = defaultdict(dict)
    ignored_initial_traffic = 0.0
    for row in iter_grid_rows(data_dir):
        grid = (row.grid_x, row.grid_y)
        if row.cell in opt_cells or row.cell in out_cells:
            grid_rsrp[grid][row.cell] = max(grid_rsrp[grid].get(row.cell, -math.inf), row.rsrp)
            if abs(row.traffic_gb) > 1e-12:
                initial_grid_traffic[grid][row.cell] = initial_grid_traffic[grid].get(row.cell, 0.0) + row.traffic_gb
        elif row.traffic_gb > 1e-12:
            ignored_initial_traffic += row.traffic_gb

    total_initial_traffic = sum(sum(values.values()) for values in initial_grid_traffic.values())
    power_rows = load_power_rows(data_dir)
    relevant_powers = set(power_to_hardware)
    power_initial_kwh = {row.power: row.initial_kwh for row in power_rows if row.power in relevant_powers}
    power_static_kw = {row.power: row.static_kw for row in power_rows if row.power in relevant_powers}
    missing_power = sorted(relevant_powers - set(power_initial_kwh))
    if missing_power:
        warnings.append(f"Missing power rows ignored: {','.join(missing_power)}")

    shutdown_time_h = {row.cell: row.time_h for row in shutdown_rows}
    raw_hardware_power_models = {row.hardware: row for row in load_rru_power_rows(data_dir)}
    missing_models = sorted(set(hardware_specs) - set(raw_hardware_power_models))
    if missing_models:
        warnings.append(f"Missing Table6 hardware rows: {','.join(missing_models)}")
    if input_paths.dataset_version == "unified_2026-09-07":
        # Unified Table6 is authoritative. A mismatched slot is an input error,
        # never a request to borrow an old coefficient from another cell.
        hardware_power_models = raw_hardware_power_models
        for hardware, spec in hardware_specs.items():
            model = hardware_power_models[hardware]
            slots = dict(zip(model.cells, model.load_slopes))
            if set(slots) != set(spec.cells) or any(value is None for value in slots.values()):
                raise ValueError(f"Unified Table6 slot mismatch for {hardware}")
    else:
        hardware_power_models = _align_hardware_power_models(
            hardware_specs, raw_hardware_power_models, warnings
        )
    optimization_grids = tuple(sorted(ranges))
    cell_good_grid_masks: dict[str, int] = defaultdict(int)
    for grid_index, grid in enumerate(optimization_grids):
        bit = 1 << grid_index
        for cell, rsrp in grid_rsrp.get(grid, {}).items():
            if rsrp >= rsrp_threshold:
                cell_good_grid_masks[cell] |= bit

    return Scenario(
        project_root=project_root,
        data_dir=data_dir,
        input_paths=input_paths,
        rsrp_threshold=rsrp_threshold,
        optimization_grids=optimization_grids,
        grid_rsrp={grid: dict(values) for grid, values in grid_rsrp.items()},
        cell_good_grid_masks=dict(cell_good_grid_masks),
        initial_grid_traffic={grid: dict(values) for grid, values in initial_grid_traffic.items()},
        total_initial_traffic=total_initial_traffic,
        ignored_initial_traffic=ignored_initial_traffic,
        opt_cells=opt_cells,
        out_cells=out_cells,
        cell_to_hardware=cell_to_hardware,
        hardware_specs=hardware_specs,
        group_to_hardware={key: tuple(sorted(value)) for key, value in group_to_hardware.items()},
        power_to_hardware={key: tuple(sorted(value)) for key, value in power_to_hardware.items()},
        power_initial_kwh=power_initial_kwh,
        power_static_kw=power_static_kw,
        shutdown_time_h=shutdown_time_h,
        table5_coefficients=table5,
        hardware_power_models=hardware_power_models,
        warnings=tuple(sorted(set(warnings))),
    )


def all_work_schedule() -> Schedule:
    return Schedule()


def _state_snapshot(scenario: Scenario, schedule: Schedule, time_min: int) -> dict[str, str]:
    return {hardware: schedule.state_at(time_min, hardware) for hardware in scenario.hardware_specs}


def _validate_schedule(scenario: Scenario, schedule: Schedule, times: list[int]) -> None:
    for minute, snapshot in schedule.snapshots().items():
        if minute < 0:
            raise ValueError("Schedule minutes must be nonnegative")
        unknown = set(snapshot) - set(scenario.hardware_specs)
        if unknown:
            raise ValueError(f"Unknown scheduled hardware: {sorted(unknown)}")
    sleep_used: set[str] = set()
    initial_sleep = {h for h in scenario.hardware_specs if schedule.state_at(0, h) in SLEEP_STATES}
    previous: dict[str, str] = {hardware: WORK for hardware in scenario.hardware_specs}
    for time_min in sorted(set(times) | set(schedule.snapshots())):
        states = _state_snapshot(scenario, schedule, time_min)
        for group, hardware_set in scenario.group_to_hardware.items():
            sleep_states = {states[hardware] for hardware in hardware_set if states[hardware] in SLEEP_STATES}
            if sleep_states and sleep_states != {next(iter(sleep_states))}:
                raise ValueError(f"Group {group} has multiple sleep states at t={time_min}.")
            if sleep_states and any(states[hardware] not in SLEEP_STATES for hardware in hardware_set):
                raise ValueError(f"Group {group} sleep states are not synchronized at t={time_min}.")
            if sleep_states:
                state = next(iter(sleep_states))
                if any(scenario.hardware_specs[hardware].selected_sleep_state != state for hardware in hardware_set):
                    raise ValueError(f"Group {group} requests unsupported sleep state {state}.")

        for hardware, state in states.items():
            spec = scenario.hardware_specs[hardware]
            if previous[hardware] in SLEEP_STATES and state not in SLEEP_STATES and hardware not in initial_sleep:
                raise ValueError(f"Hardware {hardware} cannot wake after a post-initial shutdown (meeting rule 11).")
            if state not in {WORK, CARRIER_SHUTDOWN} | SLEEP_STATES:
                raise ValueError(f"Unknown state {state} for hardware {hardware}.")
            if state in SLEEP_STATES and spec.selected_sleep_state != state:
                raise ValueError(f"Hardware {hardware} cannot use {state}.")
            if state == CARRIER_SHUTDOWN and spec.energy_modes[3] != 1:
                raise ValueError(f"Hardware {hardware} cannot use carrier shutdown.")
            if state in SLEEP_STATES and previous[hardware] == CARRIER_SHUTDOWN:
                raise ValueError(f"Hardware {hardware} cannot enter sleep from carrier shutdown.")
            if state == CARRIER_SHUTDOWN and previous[hardware] in SLEEP_STATES:
                raise ValueError(f"Hardware {hardware} cannot enter carrier shutdown from sleep.")
            if state in SLEEP_STATES and previous[hardware] not in SLEEP_STATES:
                if hardware in sleep_used:
                    raise ValueError(f"Hardware {hardware} re-entered its one sleep interval.")
                sleep_used.add(hardware)
            previous[hardware] = state


def _active_cells(scenario: Scenario, states: Mapping[str, str], remaining_kwh: Mapping[str, float], time_min: int) -> set[str]:
    active = set()
    for cell in scenario.out_cells:
        shutdown = scenario.shutdown_time_h.get(cell)
        if shutdown is None or time_min / 60.0 < shutdown:
            active.add(cell)
    for hardware, spec in scenario.hardware_specs.items():
        if states[hardware] != WORK or remaining_kwh.get(spec.power, 0.0) <= 1e-9:
            continue
        active.update(spec.cells)
    return active


def _good_grids(scenario: Scenario, active_cells: set[str]) -> int:
    covered = 0
    for cell in active_cells:
        covered |= scenario.cell_good_grid_masks.get(cell, 0)
    return covered.bit_count()


def _migrate(
    scenario: Scenario,
    traffic_by_grid: dict[GridKey, dict[str, float]],
    suspended_by_grid: dict[GridKey, float],
    active_cells: set[str],
) -> tuple[dict[str, float], float, float]:
    traffic_by_cell: dict[str, float] = defaultdict(float)
    suspended_total = 0.0
    all_grids = set(scenario.optimization_grids) | set(traffic_by_grid) | set(suspended_by_grid)
    for grid in all_grids:
        current = traffic_by_grid.get(grid, {})
        pool = suspended_by_grid.get(grid, 0.0)
        next_current: dict[str, float] = {}
        for cell, traffic in current.items():
            if cell in active_cells and (
                not scenario.release_weak_holdings
                or scenario.grid_rsrp.get(grid, {}).get(cell, -math.inf) >= scenario.rsrp_threshold
            ):
                next_current[cell] = next_current.get(cell, 0.0) + traffic
            else:
                pool += traffic

        candidates = [
            cell
            for cell, rsrp in scenario.grid_rsrp.get(grid, {}).items()
            if cell in active_cells and rsrp >= (scenario.migration_rsrp_threshold if scenario.migration_rsrp_threshold is not None else scenario.rsrp_threshold)
        ]
        if pool > 1e-12 and candidates:
            if scenario.migration_weight_basis not in {"current", "original"}:
                raise ValueError("Unknown migration weight basis")
            weights = (scenario.initial_grid_traffic.get(grid, {})
                       if scenario.migration_weight_basis == "original" else dict(next_current))
            weight_sum = sum(weights.get(cell, 0.0) for cell in candidates)
            if weight_sum > 1e-12:
                for cell in candidates:
                    next_current[cell] = next_current.get(cell, 0.0) + pool * weights.get(cell, 0.0) / weight_sum
            else:
                share = pool / len(candidates)
                for cell in candidates:
                    next_current[cell] = next_current.get(cell, 0.0) + share
            pool = 0.0

        traffic_by_grid[grid] = {cell: value for cell, value in next_current.items() if value > 1e-12}
        suspended_by_grid[grid] = pool
        suspended_total += pool
        for cell, value in traffic_by_grid[grid].items():
            traffic_by_cell[cell] += value

    total_current = sum(traffic_by_cell.values()) + suspended_total
    return dict(traffic_by_cell), suspended_total, total_current


def _prb_for_power(scenario: Scenario, traffic_by_cell: Mapping[str, float], cell: str) -> float:
    slope, intercept = scenario.table5_coefficients[cell]
    prb_percent = slope * traffic_by_cell.get(cell, 0.0) + intercept
    return min(max(prb_percent, 0.0), 100.0) / 100.0


def _power_rates(
    scenario: Scenario,
    states: Mapping[str, str],
    remaining_kwh: Mapping[str, float],
    traffic_by_cell: Mapping[str, float],
) -> dict[str, float]:
    rates = {power: scenario.power_static_kw.get(power, 0.0) for power in scenario.power_initial_kwh}
    for hardware, spec in scenario.hardware_specs.items():
        if remaining_kwh.get(spec.power, 0.0) <= 1e-9:
            continue
        model = scenario.hardware_power_models.get(hardware)
        if model is None:
            continue
        state = states[hardware]
        if state == WORK:
            kw = model.intercept_kw
            for cell, slope in zip(model.cells, model.load_slopes):
                if slope is not None and cell in scenario.opt_cells:
                    kw += slope * _prb_for_power(scenario, traffic_by_cell, cell)
        else:
            mode_index = STATE_TO_MODE_INDEX[state]
            kw = model.energy_power_kw[mode_index] or 0.0
        rates[spec.power] = rates.get(spec.power, 0.0) + kw
    return rates


def _failure_reason(coverage_rate: float, working_powers: int, config: SimulationConfig) -> str:
    reasons = []
    if coverage_rate < config.coverage_target - 1e-12:
        reasons.append("coverage_below_target")
    if working_powers < config.min_working_powers:
        reasons.append("working_powers_below_minimum")
    return "+".join(reasons)


def simulate(
    scenario: Scenario,
    schedule: Schedule | None = None,
    config: SimulationConfig | None = None,
) -> SimulationResult:
    config = config or SimulationConfig(rsrp_threshold=scenario.rsrp_threshold)
    if config.dt_minutes <= 0 or 60 % config.dt_minutes != 0:
        raise ValueError("dt_minutes must be a positive divisor of 60 for the baseline.")
    schedule = schedule or all_work_schedule()
    steps = int(round(config.horizon_hours * 60 / config.dt_minutes))
    times = [step * config.dt_minutes for step in range(steps + 1)]
    _validate_schedule(scenario, schedule, times)

    traffic_by_grid = {grid: dict(values) for grid, values in scenario.initial_grid_traffic.items()}
    suspended_by_grid: dict[GridKey, float] = defaultdict(float, scenario.initial_suspended_by_grid)
    remaining_kwh = dict(scenario.power_initial_kwh)
    power_depletion_min: dict[str, float] = {}
    timeline: list[TimelineRow] = []
    alive = True
    failure_time_h = config.horizon_hours
    dt_hours = config.dt_minutes / 60.0
    previous_active_cells: set[str] | None = None
    traffic_by_cell: dict[str, float] = {}
    suspended = 0.0
    total_current = scenario.total_initial_traffic
    good = 0

    for index, time_min in enumerate(times):
        states = _state_snapshot(scenario, schedule, time_min)
        active_cells = _active_cells(scenario, states, remaining_kwh, time_min)
        if active_cells != previous_active_cells:
            traffic_by_cell, suspended, total_current = _migrate(
                scenario, traffic_by_grid, suspended_by_grid, active_cells
            )
            good = _good_grids(scenario, active_cells)
            previous_active_cells = set(active_cells)
        if abs(total_current - scenario.total_initial_traffic) > 1e-8:
            raise RuntimeError(f"Traffic conservation failed at minute {time_min}: {total_current}")
        total_grids = len(scenario.optimization_grids)
        coverage_rate = good / total_grids if total_grids else 0.0
        working_powers = sum(
            1
            for power, hardware_set in scenario.power_to_hardware.items()
            if any(states[hardware] == WORK for hardware in hardware_set)
            and remaining_kwh.get(power, 0.0) > 1e-9
        )
        depleted = sum(value <= 1e-9 for value in remaining_kwh.values())
        min_remaining = min(remaining_kwh.values()) if remaining_kwh else 0.0
        reason = _failure_reason(coverage_rate, working_powers, config)
        row_alive = alive and not reason
        if not row_alive and alive:
            failure_time_h = time_min / 60.0
        alive = row_alive
        timeline.append(
            TimelineRow(
                step=index,
                time_min=time_min,
                time_h=time_min / 60.0,
                coverage_rate=coverage_rate,
                good_grids=good,
                total_grids=total_grids,
                working_powers=working_powers,
                suspended_traffic=suspended,
                total_current_traffic=total_current,
                depleted_powers=depleted,
                min_remaining_kwh=min_remaining,
                alive=row_alive,
                failure_reason=reason,
            )
        )
        if not row_alive or index == len(times) - 1:
            break
        rates = _power_rates(scenario, states, remaining_kwh, traffic_by_cell)
        for power, remaining in list(remaining_kwh.items()):
            rate = rates.get(power, 0.0)
            interval_use = rate * dt_hours
            if (
                power not in power_depletion_min
                and remaining > 1e-9
                and rate > 1e-12
                and interval_use >= remaining - 1e-12
            ):
                power_depletion_min[power] = time_min + 60.0 * remaining / rate
            remaining_kwh[power] = max(0.0, remaining - interval_use)

    return SimulationResult(
        config=config,
        scenario=scenario,
        timeline=tuple(timeline),
        backup_duration_h=failure_time_h,
        power_depletion_min=power_depletion_min,
        assumptions=(
            "Coverage is good-grid count within the supplied optimization range.",
            f"Release weak holdings: {scenario.release_weak_holdings}; migration weights: {scenario.migration_weight_basis}; suspended traffic is retained.",
            "PRB may exceed 100%, but power calculation clips PRB at 100%.",
            "Backup ends when coverage drops below 85% or working opt powers drop below 6.",
            "Out cells affect external service until table4 shutdown but never enter opt power decisions.",
        ),
    )


def result_to_markdown(
    result: SimulationResult, title: str = "Refactored All-Work Baseline"
) -> str:
    lines = [
        f"# {title}",
        "",
        f"- Backup duration: {result.backup_duration_h:.4f} h",
        f"- Time step: {result.config.dt_minutes} min",
        f"- Optimization grids: {len(result.scenario.optimization_grids)}",
        f"- Opt cells: {len(result.scenario.opt_cells)}",
        f"- Out cells: {len(result.scenario.out_cells)} (external only)",
        f"- Initial modeled traffic: {result.scenario.total_initial_traffic:.6f}",
        f"- Ignored base-0/unusable traffic: {result.scenario.ignored_initial_traffic:.6f}",
        "",
        "## First and Last State",
        "",
    ]
    if result.timeline:
        first = result.timeline[0]
        last = result.timeline[-1]
        lines.extend(
            [
                f"- Initial: coverage={first.coverage_rate:.2%}, working_powers={first.working_powers}, alive={first.alive}",
                f"- Last: coverage={last.coverage_rate:.2%}, working_powers={last.working_powers}, alive={last.alive}",
                f"- Last failure reason: {last.failure_reason or 'none within horizon'}",
                "",
                "## Timeline Sample",
                "",
                "| time_min | coverage_rate | good_grids | working_powers | suspended_traffic | depleted_powers | alive | reason |",
                "| ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
            ]
        )
        sample = list(result.timeline[:5])
        if result.timeline[-1] not in sample:
            sample.append(result.timeline[-1])
        for row in sample:
            lines.append(
                f"| {row.time_min} | {row.coverage_rate:.4%} | {row.good_grids}/{row.total_grids} | {row.working_powers} | {row.suspended_traffic:.6f} | {row.depleted_powers} | {row.alive} | {row.failure_reason} |"
            )
    lines.extend(["", "## Assumptions", ""])
    lines.extend(f"- {item}" for item in result.assumptions)
    lines.extend(["", "## Warnings", ""])
    lines.extend(f"- {item}" for item in result.scenario.warnings) or lines.append("- None")
    return "\n".join(lines) + "\n"


def result_to_csv(result: SimulationResult) -> str:
    lines = [
        "step,time_min,time_h,coverage_rate,good_grids,total_grids,working_powers,suspended_traffic,total_current_traffic,depleted_powers,min_remaining_kwh,alive,failure_reason"
    ]
    for row in result.timeline:
        lines.append(
            f"{row.step},{row.time_min},{row.time_h:.8f},{row.coverage_rate:.10f},{row.good_grids},{row.total_grids},{row.working_powers},{row.suspended_traffic:.10f},{row.total_current_traffic:.10f},{row.depleted_powers},{row.min_remaining_kwh:.10f},{int(row.alive)},{row.failure_reason}"
        )
    return "\n".join(lines) + "\n"
