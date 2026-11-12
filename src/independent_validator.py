"""独立审计：输入数据、完整控制日程及 ReplayResult，重新计算业务、PRB、功率、能量积分和事件，输出审计字典。刻意不调用回放器的快照计算，避免同一实现错误被双方同时接受。"""

from __future__ import annotations
from collections import defaultdict
from math import fsum, isfinite
from typing import Iterable
from data_loader import ProblemData, WORK, SLEEP_POWER_OFF, SLEEP_EXTREME, SLEEP_DEEP


def prepare_reference_grid_index(data):
    """独立用Table1真实GB按Table3采样拆分，重建Grid需求和基础接收者；不使用求解器预计算权重。

    输入ProblemData，返回按Grid排序的总需求和小区原始GB/RSRP列表。
    非基础业务仍计入总需求，但非基础小区不能充当接收者。
    """
    totals = defaultdict(float)
    counts = defaultdict(int)
    for row in data.grid_records:
        totals[row.cell] += row.traffic_gb
        counts[row.cell] += 1
    real = getattr(data, "initial_traffic_by_cell", None)
    by_grid = defaultdict(list)
    demands = defaultdict(list)
    for row in data.grid_records:
        volume = row.traffic_gb if real is None else real[row.cell] * (row.traffic_gb/totals[row.cell] if totals[row.cell]>0 else 1/counts[row.cell])
        demands[row.grid_id].append(volume)
        if row.cell in data.decision_cells:
            by_grid[row.grid_id].append((row.cell,volume,row.rsrp))
    result = []
    for grid in sorted(demands):
        rows = by_grid[grid]
        if sum(q for _,q,_ in rows) == 0:
            eligible = [(c,q,r) for c,q,r in rows if r > -100]
            best = max((r for _,_,r in eligible), default=None)
            winners = {c for c,_,r in eligible if r==best}
            rows = [(c,1. if c in winners else 0.,r) for c,q,r in rows]
        result.append((fsum(demands[grid]),rows))
    return result


def _evaluate_independent(data, by_grid, groups, off_rrus, exhausted, external_out):
    """独立复算单个设备状态。
    输入正式数据、状态与预建Grid索引；返回覆盖、业务、PRB、源功率等。为审计独立性不调用ReplayEngine._snapshot或traffic.allocate；规则相同但计算路径分离。
    """
    rru_rows = data.unique_rru_rows()
    cell_rru = data.cell_to_rru()
    active_rrus = {
        r
        for r, row in rru_rows.items()
        if row.source not in exhausted and groups[row.group] == WORK and r not in off_rrus
    }
    active = {cell for cell, rru in cell_rru.items() if rru in active_rrus}
    active.update(c for c in data.external_cells if c not in external_out)
    served = defaultdict(float)
    covered = 0
    lost = []
    for total, rows in by_grid:
        online = [(cell, gb, rsrp) for cell, gb, rsrp in rows if cell in active]
        if any(rsrp > -100 for cell, gb, rsrp in online):
            covered += 1
        if not online:
            lost.append(total)
            continue
        denom = sum(gb for cell, gb, rsrp in online)
        if denom > 0:
            for cell, gb, rsrp in online:
                served[cell] += total * gb / denom
        else:
            eligible = [(c,g,r) for c,g,r in online if r > -100]
            best = max((r for _,_,r in eligible), default=None)
            winners = [c for c,_,r in eligible if r==best]
            if not winners:
                lost.append(total)
            else:
                for cell in winners:
                    served[cell] += total / len(winners)
    prb = {}
    for cell in data.decision_cells:
        if cell not in active:
            continue
        coeff = data.prb_coefficients[cell]
        prb[cell] = max(0.0, coeff.slope * served[cell] + coeff.intercept)
    live = set(data.power_sources) - exhausted
    power = {
        p: (data.power_sources[p].static_kw if p in live else 0.0) for p in data.power_sources
    }
    for r, row in rru_rows.items():
        if row.source in exhausted:
            continue
        model = data.rru_power_models[r]
        if groups[row.group] == WORK:
            if r in off_rrus:
                rru_power = model.carrier_off_kw
            else:
                rru_power = model.intercept_kw
                for cell, slope in zip(model.slope_cells, model.prb_slopes):
                    rru_power += slope * min(100.0, max(0.0, prb[cell])) / 100
        elif groups[row.group] == SLEEP_POWER_OFF:
            rru_power = model.power_off_kw
        elif groups[row.group] == SLEEP_EXTREME:
            rru_power = model.extreme_sleep_kw
        elif groups[row.group] == SLEEP_DEEP:
            rru_power = model.deep_sleep_kw
        else:
            raise AssertionError(f"Unknown group status {groups[row.group]}")
        power[row.source] += rru_power
    max_cell, max_prb = max(prb.items(), key=lambda q: q[1], default=("", 0.0))
    return {
        "covered": covered,
        "max_prb": max_prb,
        "max_cell": max_cell,
        "unallocated_gb": fsum(lost),
        "served_gb": fsum(served.values()),
        "prb_by_cell": dict(prb),
        "power": power,
        "working_sources": len({rru_rows[r].source for r in active_rrus}),
    }


def validate_trace(
    data: ProblemData,
    events: Iterable,
    result,
    tolerance: float = 2e-6,
    grid_index=None,
    cache=None,
    window_minutes=None,
) -> dict:
    """独立检查完整事件结果。
    输入data、events和回放结果（及可选容差）；输出含pass及分项检查的字典。重新恢复在线设备和业务分配，逐区间核对PRB/功率/电量、控制执行和耗尽事件；错误不会由搜索器自行豁免。
    """
    if not result.trace:
        raise AssertionError("Full trace required")
    if result.scenario_id not in ('v2_none','v2_200','v2_250','v2_300'):
        raise AssertionError('Unknown scenario')
    if window_minutes is not None and (not isfinite(window_minutes) or window_minutes <= 0):
        raise AssertionError('Invalid independently requested window')
    if not isfinite(result.duration_h) or result.duration_h < 0:
        raise AssertionError('Invalid duration')
    if result.trace[0]['time_min'] != 0:
        raise AssertionError('Trace must begin at zero')
    if window_minutes is None:
        if result.horizon_h is not None:
            raise AssertionError('Unexpected replay horizon')
    elif result.horizon_h is None or not isfinite(result.horizon_h) or abs(result.horizon_h*60-window_minutes)>1e-8:
        raise AssertionError('Window metadata mismatch')
    by_grid = grid_index if grid_index is not None else prepare_reference_grid_index(data)
    if not isfinite(result.initial_traffic_gb) or abs(result.initial_traffic_gb-fsum(q for q,_ in by_grid))>tolerance:
        raise AssertionError('Initial real demand mismatch')
    if set(result.remaining_energy_kwh) != set(data.power_sources):
        raise AssertionError('Final source set mismatch')
    if cache is None:
        cache = {}
    preferred = data.preferred_sleep_mode_by_group()
    spec_seen = set()
    woken = set()
    hardware = data.unique_rru_rows()
    mode_map = {"方式1": SLEEP_POWER_OFF, "方式2": SLEEP_EXTREME, "方式3": SLEEP_DEEP}
    events = list(events)
    for e in events:
        if not isinstance(e.minute, int) or e.minute < 0 or e.group not in preferred:
            raise AssertionError("Invalid action coordinates")
        if e.action not in ("开启", "关闭") or e.mode not in (*mode_map, "方式4"):
            raise AssertionError("Invalid action type")
        key = (e.minute, e.rru if e.mode == "方式4" else e.group, e.mode == "方式4")
        if key in spec_seen:
            raise AssertionError("Conflicting actions")
        spec_seen.add(key)
        if e.mode == "方式4":
            if (
                e.rru not in hardware
                or hardware[e.rru].group != e.group
                or hardware[e.rru].carrier_shutdown <= 0
            ):
                raise AssertionError("Illegal mode4")
        else:
            if (
                e.rru
                or e.action != "开启"
                or preferred[e.group] != mode_map[e.mode]
                or e.group in woken
            ):
                raise AssertionError("Illegal/repeated group wake")
            woken.add(e.group)
    group_state = {g: (m if m is not None else WORK) for g, m in preferred.items()}
    off_rrus = set()
    outstanding = sorted(events, key=lambda e: (e.minute, e.mode, e.group, e.rru))
    open_idx = 0
    depletions = result.depletion_events
    deleted = {p for p, v in data.power_sources.items() if v.initial_kwh <= 1e-10}
    dep_idx = 0
    prior_t = None
    prior_power = {}
    energy = {p: v.initial_kwh for p, v in data.power_sources.items()}
    checked = 0
    for checkpoint in result.trace:
        t = checkpoint["time_min"]
        if set(checkpoint['energy_kwh']) != set(data.power_sources) or set(checkpoint['power_by_source_kw']) != set(data.power_sources):
            raise AssertionError('Checkpoint source set mismatch')
        if not isfinite(checkpoint['time_h']) or abs(checkpoint['time_h']-t/60)>1e-8:
            raise AssertionError('Time unit mismatch')
        if not isfinite(t) or (prior_t is not None and t <= prior_t):
            raise AssertionError('Event times must be finite and strictly increasing')
        if window_minutes is not None and t > window_minutes + 1e-8:
            raise AssertionError('Trace exceeds requested window')
        if prior_t is not None:
            dt = (t - prior_t) / 60
            natural = min(
                (
                    max(0.0, energy[p]) / kw
                    for p, kw in prior_power.items()
                    if p not in deleted and kw > 0
                ),
                default=float("inf"),
            )
            next_control = min(
                (
                    e.minute / 60 - prior_t / 60
                    for e in outstanding[open_idx:]
                    if e.minute > prior_t + 1e-7
                ),
                default=float("inf"),
            )
            boundary = float('inf') if window_minutes is None else (window_minutes-prior_t)/60
            if abs(dt - min(natural, next_control, boundary)) > 2e-7:
                raise AssertionError("Missing/incorrect exact next event")
            if dt < -1e-8:
                raise AssertionError("Trace time went backwards")
            for p, kw in prior_power.items():
                energy[p] -= kw * dt
        # First account for any natural depletion at this checkpoint
        dep_before = dep_idx
        while dep_idx < len(depletions) and depletions[dep_idx]["time_min"] <= t + 1e-7:
            dp = depletions[dep_idx]
            if dp['source'] in deleted or dp['source'] not in energy or abs(dp['time_min']-t)>1e-7:
                raise AssertionError('Duplicate/unknown/mistimed depletion')
            if abs(energy[dp["source"]]) > tolerance:
                raise AssertionError(
                    f"Depletion energy mismatch {dp['source']} {energy[dp['source']]} at {t}"
                )
            deleted.add(dp["source"])
            energy[dp["source"]] = 0.0
            dep_idx += 1
        if any(energy[p] <= 1e-10 for p in energy if p not in deleted):
            raise AssertionError('Unreported exhausted source')
        # Then apply all group wakes; mode-4 actions are applied second.
        pending = []
        while open_idx < len(outstanding) and outstanding[open_idx].minute <= t + 1e-7:
            pending.append(outstanding[open_idx])
            open_idx += 1
        for e in pending:
            if e.mode == "方式4":
                continue
            if data.group_source()[e.group] in deleted or group_state[e.group] == WORK:
                raise AssertionError("Illegal wake state")
            group_state[e.group] = WORK
        for e in pending:
            if e.mode != "方式4":
                continue
            if hardware[e.rru].source in deleted or group_state[e.group] != WORK:
                raise AssertionError("Illegal carrier state")
            if e.action == "关闭":
                if e.rru in off_rrus:
                    raise AssertionError("Already off")
                off_rrus.add(e.rru)
            else:
                if e.rru not in off_rrus:
                    raise AssertionError("Already on")
                off_rrus.remove(e.rru)
        expected_kind = 'control' if pending else 'depletion' if dep_idx>dep_before else 'initial' if t==0 else 'horizon'
        if checkpoint['event_kind'] != expected_kind:
            raise AssertionError('Event kind mismatch')
        external_out = {
            row.cell for row in data.external_outages if row.time_h * 60 <= t + 1e-7
        }
        key = (
            frozenset((g, st) for g, st in group_state.items() if st == WORK),
            frozenset(off_rrus),
            frozenset(deleted),
            frozenset(external_out),
        )
        if key not in cache:
            cache[key] = _evaluate_independent(
                data, by_grid, group_state, off_rrus, deleted, external_out
            )
        ref = cache[key]
        checks = {
            "coverage_grids": (checkpoint["coverage_grids"], ref["covered"]),
            "max_prb_percent": (checkpoint["max_prb_percent"], ref["max_prb"]),
            "unallocated_gb": (checkpoint["unallocated_gb"], ref["unallocated_gb"]),
            "total_power_kw": (checkpoint["total_power_kw"], sum(ref["power"].values())),
            "working_sources": (checkpoint["working_sources"], ref["working_sources"]),
            "alive_sources": (checkpoint['alive_sources'],len(data.power_sources)-len(deleted)),
            "required_grids": (checkpoint['required_grids'],__import__('math').ceil(.85*len(by_grid)-1e-12)),
            "coverage_ratio": (checkpoint['coverage_ratio'],ref['covered']/len(by_grid)),
            "served_gb": (checkpoint['served_gb'],ref['served_gb']),
            "violating_prb_cells": (checkpoint['violating_prb_cells'],0 if result.scenario_id=='v2_none' else sum(p>int(result.scenario_id.split('_')[1])+1e-8 for p in ref['prb_by_cell'].values())),
        }
        if abs(ref['served_gb']+ref['unallocated_gb']-result.initial_traffic_gb)>tolerance:
            raise AssertionError('Real demand balance mismatch')
        for label, (actual, expect) in checks.items():
            if not isfinite(actual) or abs(actual - expect) > tolerance:
                raise AssertionError(
                    f"{label} mismatch at {t}: actual={actual}, independent={expect}"
                )
        if checkpoint["max_prb_cell"] != ref["max_cell"]:
            raise AssertionError(f"Maximum PRB cell mismatch at {t}")
        expected_failure = None
        if ref["covered"] < int(__import__("math").ceil(0.85 * len(by_grid) - 1e-12)):
            expected_failure = "coverage_below_85pct"
        if (
            result.scenario_id != "v2_none"
            and ref["max_prb"] > int(result.scenario_id.split("_")[1]) + 1e-8
            and expected_failure is None
        ):
            expected_failure = "prb_cap_exceeded"
        if ref["working_sources"] < 6 and expected_failure is None:
            expected_failure = "working_sources_below_6"
        if checkpoint["valid"] != (expected_failure is None):
            raise AssertionError("Validity flag mismatch")
        if checkpoint["failed_reason"] != expected_failure:
            raise AssertionError(
                f'Termination reason mismatch at {t}: {checkpoint["failed_reason"]} vs {expected_failure}'
            )
        for p, kw in ref["power"].items():
            if not isfinite(checkpoint['power_by_source_kw'][p]) or abs(kw - checkpoint["power_by_source_kw"][p]) > tolerance:
                raise AssertionError("Source power mismatch")
            if not isfinite(checkpoint['energy_kwh'][p]) or abs(energy[p] - checkpoint["energy_kwh"][p]) > tolerance:
                raise AssertionError("Source energy mismatch")
        if checked and result.trace[checked - 1]["failed_reason"] is not None:
            raise AssertionError("Trace continued after failure")
        prior_t = t
        prior_power = ref["power"]
        checked += 1
    if result.events_applied != open_idx:
        raise AssertionError("Executed control count mismatch")
    if dep_idx != len(depletions):
        raise AssertionError('Unused future depletion records')
    last = result.trace[-1]
    if last['valid']:
        if window_minutes is None or abs(last['time_min']-window_minutes)>1e-8 or result.status!='window_completed' or result.reason!='fixed_window_complete':
            raise AssertionError('Valid prefix is not a complete replay certificate')
        if abs(result.horizon_h*60-window_minutes)>1e-8:
            raise AssertionError('Window metadata mismatch')
    elif result.status != 'terminated' or result.reason != last['failed_reason']:
        raise AssertionError('Incorrect failure termination')
    if abs(result.duration_h * 60 - result.trace[-1]["time_min"]) > 1e-7:
        raise AssertionError("Duration mismatch")
    if not last['valid'] and result.reason != result.trace[-1]["failed_reason"]:
        raise AssertionError("Final reason mismatch")
    for p, en in energy.items():
        if not isfinite(result.remaining_energy_kwh[p]) or abs(en - result.remaining_energy_kwh[p]) > tolerance:
            raise AssertionError(
                f"Final source energy mismatch for {p}: {en}, {result.remaining_energy_kwh[p]}"
            )
    return {
        "independently_checked_trace_points": checked,
        "depletion_events_checked": dep_idx,
        "energy_sources_checked": len(data.power_sources),
        "pass": True,
    }
