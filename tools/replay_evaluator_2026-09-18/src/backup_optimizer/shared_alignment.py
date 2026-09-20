"""Pinned shared-data loader and t=0 calculation; independent of old raw data.

The shared repository has not specified the full dynamic optimization rules.
The loader selects weak-signal release and original Table3 migration weights.
Dynamic trials explicitly retain baseline rules where upstream is silent.
"""
from collections import defaultdict
from pathlib import Path
import hashlib
import json
import math
import csv

from .data_loader import (load_relations, load_power_rows, load_external_shutdown_rows,
                          load_traffic_prb_rows, load_rru_power_rows, iter_grid_rows)
from .model_engine import (Scenario, HardwareSpec, WORK, MODE_INDEX_TO_STATE,
                           _active_cells, _good_grids, _power_rates)
from .model_inputs import ModelInputPaths


def load_shared_scenario(project_root: Path, *, rules: str = 'current') -> Scenario:
    """Read all seven pinned tables without baseline coefficients or donor repair."""
    if rules not in {'current', 'reference_2026-09-14'}:
        raise ValueError('Unknown shared rule version')
    coverage_threshold = -100 if rules == 'current' else -110
    directory = project_root / 'data/shared_2026-09-14'
    data = directory / 'raw'
    manifest_path = directory / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    for entry in manifest['files']:
        content = (data / entry['file']).read_bytes()
        if hashlib.sha256(content).hexdigest() != entry['sha256']:
            raise ValueError(f"Shared data hash mismatch: {entry['file']}")
    relations = load_relations(data, include_out=True)
    if len({r.cell for r in relations}) != len(relations):
        raise ValueError('Duplicate Table1 cells')
    opt = frozenset(r.cell for r in relations if r.source == 'opt' and r.is_base_cell == 1)
    external = frozenset(r.cell for r in relations if r.source == 'out' and r.is_base_cell == 1)
    power_rows = load_power_rows(data)
    powers = {r.power:r for r in power_rows}
    shutdown_rows = load_external_shutdown_rows(data)
    shutdown = {r.cell:r.time_h for r in shutdown_rows}
    prb_rows = load_traffic_prb_rows(data)
    prb = {r.cell:(r.slope,r.intercept) for r in prb_rows}
    model_rows = load_rru_power_rows(data)
    models = {r.hardware:r for r in model_rows}
    if any(len(a) != len(b) for a,b in [(power_rows,powers),(shutdown_rows,shutdown),(prb_rows,prb),(model_rows,models)]):
        raise ValueError('Duplicate parameter keys')
    hw_rows = defaultdict(list)
    for row in relations:
        if row.cell in opt:
            hw_rows[row.hardware].append(row)
    specs = {}
    groups, power_hw = defaultdict(list), defaultdict(list)
    owners = {}
    for hardware, rows in hw_rows.items():
        first = rows[0]
        if any((r.group,r.power,r.energy_modes) != (first.group,first.power,first.energy_modes) for r in rows):
            raise ValueError(f'Inconsistent hardware ownership: {hardware}')
        sleep = next((MODE_INDEX_TO_STATE[i] for i in range(3) if first.energy_modes[i]),None)
        cells = tuple(sorted(r.cell for r in rows))
        specs[hardware] = HardwareSpec(hardware,first.group,first.power,cells,first.energy_modes,sleep)
        groups[first.group].append(hardware)
        power_hw[first.power].append(hardware)
        owners.update({c:hardware for c in cells})
    if set(models)!=set(specs) or set(prb)!=set(opt) or set(shutdown)!=set(external) or set(powers)!=set(power_hw):
        raise ValueError('Parameter ownership mismatch')
    for h,spec in specs.items():
        m = models[h]
        if set(m.cells)!=set(spec.cells) or any(x is None for x in m.load_slopes):
            raise ValueError(f'Table6 slot mismatch: {h}')
        if any(flag and value is None for flag,value in zip(spec.energy_modes,m.energy_power_kw)):
            raise ValueError(f'Missing supported-mode power: {h}')
    signal, traffic, coordinates = defaultdict(dict), defaultdict(dict), {}
    observed = set()
    for row in iter_grid_rows(data):
        c = row.cell
        if c not in opt|external:
            raise ValueError(f'Unknown Table3 cell: {c}')
        observed.add(c)
        g = (row.grid_x,row.grid_y)
        xy = (row.longitude,row.latitude)
        if coordinates.setdefault(g,xy)!=xy:
            raise ValueError(f'Grid coordinates disagree: {g}')
        signal[g][c] = max(signal[g].get(c,-math.inf),row.rsrp)
        if abs(row.traffic_gb)>1e-12:
            traffic[g][c] = traffic[g].get(c,0)+row.traffic_gb
    if observed != opt|external:
        raise ValueError('Table1/Table3 cell sets differ')
    grids = tuple(sorted(signal))
    masks = defaultdict(int)
    for index,g in enumerate(grids):
        for c,rsrp in signal[g].items():
            if rsrp>=coverage_threshold:
                masks[c] |= 1<<index
    if (len(opt),len(external),len(specs),len(groups),len(powers),len(grids)) != (202,41,173,173,25,914):
        raise ValueError('Pinned shared instance dimensions changed')
    range_path = project_root/'prepared_data/shared_2026-09-14/optimization_range.csv'
    range_path.parent.mkdir(parents=True,exist_ok=True)
    with range_path.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['GridX','GridY','Longitude','Latitude'])
        writer.writerows([*g,*coordinates[g]] for g in grids)
    return Scenario(project_root,data,ModelInputPaths(range_path,data/'table_5.csv',manifest_path,'shared_2026-09-14'),coverage_threshold,grids,dict(signal),dict(masks),dict(traffic),sum(sum(d.values()) for d in traffic.values()),0,opt,external,owners,specs,{g:tuple(v) for g,v in groups.items()},{p:tuple(v) for p,v in power_hw.items()},{p:r.initial_kwh for p,r in powers.items()},{p:r.static_kw for p,r in powers.items()},shutdown,prb,models,(),release_weak_holdings=rules!='current',migration_weight_basis='current' if rules=='current' else 'original',migration_rsrp_threshold=-120 if rules=='current' else -110)


def calculate_t0(scenario: Scenario, *, sleep: bool) -> dict:
    """Release inactive AND weak holdings; use Table3 original receiver weights."""
    if not scenario.release_weak_holdings or scenario.migration_weight_basis != 'original':
        raise ValueError('Published t0 calculation requires reference_2026-09-14 rules')
    states = {h:WORK for h in scenario.hardware_specs}
    if sleep:
        for group,hardware in scenario.group_to_hardware.items():
            mode = next((i for i in range(3) if all(scenario.hardware_specs[h].energy_modes[i] for h in hardware)),None)
            if mode is not None:
                for h in hardware:
                    states[h] = MODE_INDEX_TO_STATE[mode]
    active = _active_cells(scenario,states,scenario.power_initial_kwh,0)
    retained, incoming = defaultdict(float),defaultdict(float)
    suspended = 0.0
    for g in scenario.optimization_grids:
        raw = scenario.initial_grid_traffic.get(g,{})
        receivers = [c for c,v in scenario.grid_rsrp[g].items() if c in active and v>=scenario.rsrp_threshold]
        receiver_set = set(receivers)
        pool = sum(v for c,v in raw.items() if c not in receiver_set)
        for c in receivers:
            retained[c] += raw.get(c,0)
        weight = sum(raw.get(c,0) for c in receivers)
        if pool>1e-12 and receivers:
            for c in receivers:
                incoming[c] += pool*(raw.get(c,0)/weight if weight>1e-12 else 1/len(receivers))
        else:
            suspended += pool
    total = {c:retained[c]+incoming[c] for c in scenario.opt_cells|scenario.out_cells}
    raw_prb = {c:scenario.table5_coefficients[c][0]*total[c]+scenario.table5_coefficients[c][1] for c in scenario.opt_cells&active}
    power_prb = {c:min(100,max(0,v)) for c,v in raw_prb.items()}
    if abs(sum(total.values())+suspended-scenario.total_initial_traffic)>1e-8:
        raise AssertionError('Traffic conservation failed')
    return dict(states=states,retained=dict(retained),incoming=dict(incoming),total=total,raw_prb=raw_prb,power_prb=power_prb,suspended=suspended,good_grids=_good_grids(scenario,active),working_rrus=sum(v==WORK for v in states.values()),working_powers=len({scenario.hardware_specs[h].power for h,v in states.items() if v==WORK}),power_kw=_power_rates(scenario,states,scenario.power_initial_kwh,total))
