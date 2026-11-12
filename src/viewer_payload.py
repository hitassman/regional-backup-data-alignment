"""可视化数据适配：精确回放日程，生成硬件、Grid、小区、事件以及逐帧功率/电量/PRB。输入与回放器一致，输出供viewer嵌入的JSON对象；帧间电量按该事件区间实际功率积分。"""

from bisect import bisect_right
from math import fsum, isclose, ceil
from hashlib import sha256


def build_payload(engine, traffic, result, states, events, cap, schedule, sources):
    """生成V2离线页面数据。
    输入正式数据、固定流量、日程和容量档；返回含硬件/Grid/事件/逐帧能量的字典。每个事件取真实回放快照，帧间仅按区间功率积分，不借用历史缓存。"""
    from data_loader import WORK, SLEEP_POWER_OFF, SLEEP_EXTREME, SLEEP_DEEP
    from traffic import allocate
    from rules import power_prb_fraction, raw_prb_percent

    powers = sorted(engine.data.power_sources)
    power_idx = {p: i for i, p in enumerate(powers)}
    hardware = sorted(engine.rrus)
    hardware_idx = {r: i for i, r in enumerate(hardware)}
    cells = sorted(engine.data.decision_cells | engine.data.external_cells)
    cell_idx = {c: i for i, c in enumerate(cells)}
    cell_hw = [hardware_idx[engine.cell_rru[c]] if c in engine.cell_rru else -1 for c in cells]
    hardware_power = [power_idx[engine.rru_source[r]] for r in hardware]
    hardware_group = [engine.rrus[r].group for r in hardware]
    grids_sorted = sorted(traffic.profiles, key=lambda k: tuple(map(int, k.split(","))))
    grids = [[int(x) for x in k.split(",")] for k in grids_sorted]
    good_cells = [
        [cell_idx[c] for c, rsrp in traffic.profiles[g].rsrp_by_cell.items() if rsrp > -100]
        for g in grids_sorted
    ]
    initial_energy = [engine.data.power_sources[p].initial_kwh for p in powers]
    slopes = [engine.coefficients[c].slope if c in engine.coefficients else 0 for c in cells]
    intercepts = [
        engine.coefficients[c].intercept if c in engine.coefficients else 0 for c in cells
    ]
    outage = {o.cell: o.time_h for o in engine.data.external_outages}
    shutdown = [outage.get(c) for c in cells]

    flow_cache = {}
    flows = []
    flow_stats = []
    states_by_time = [s.minute for s in states]
    assert len(states) == len(result.trace)
    # Include EVERY P1 event instant, including fractional-minute depletion, plus integer-minute frames.
    total = result.duration_h * 60
    integer_times = list(range(int(total) + 1))
    all_times = sorted(set(integer_times) | {round(s.minute, 10) for s in states})

    def state_at(t):
        i = bisect_right(states_by_time, t + 1e-8) - 1
        return states[max(i, 0)]

    def make_flow(st):
        key = (
            tuple(sorted(st.alive)),
            tuple(sorted(st.off)),
            tuple(sorted(st.outage)),
            tuple(sorted(g for g, m in st.groups.items() if m == WORK)),
        )
        if key in flow_cache:
            return flow_cache[key]
        active_rrus = {
            r
            for r in engine.rrus
            if engine.rru_source[r] in st.alive
            and st.groups[engine.rrus[r].group] == WORK
            and r not in st.off
        }
        active = {c for c, r in engine.cell_rru.items() if r in active_rrus} | (
            engine.external - st.outage
        )
        a = allocate(traffic, active)
        # Per-grid coverage is independent of whether a cell received positive traffic.
        coverage = []
        grid_traffic = []
        grid_suspended = []
        for g in grids_sorted:
            prof = traffic.profiles[g]
            online = [c for c in prof.frozen_weight if c in active]
            coverage.append("1" if any(prof.rsrp_by_cell[c] > -100 for c in online) else "0")
            weight_sum = fsum(prof.frozen_weight[c] for c in online)
            can_receive = weight_sum > 0 or any(prof.rsrp_by_cell[c] > -100 for c in online)
            grid_traffic.append(prof.demand_gb if can_receive else 0.0)
            grid_suspended.append(0.0 if can_receive else prof.demand_gb)
        assert coverage.count("1") == st.snapshot.coverage_count
        assert isclose(fsum(grid_suspended), a.unallocated_gb, rel_tol=0, abs_tol=1e-7)
        prbs = []
        for c in cells:
            if c in active and c in engine.coefficients:
                k = engine.coefficients[c]
                prbs.append(
                    max(
                        0.0,
                        raw_prb_percent(a.cell_traffic_gb.get(c, 0.0), k.slope, k.intercept),
                    )
                )
        prbs.sort()
        n = len(prbs)
        cut = 0.95 * (n - 1) if n else 0
        lo = int(cut)
        over = sum(v > cap + 1e-8 for v in prbs) if cap is not None else 0
        metric = {
            "active_cells": n,
            "mean_raw_percent": sum(prbs) / n if n else None,
            "max_raw_percent": prbs[-1] if n else None,
            "p95_raw_percent": (
                (prbs[lo] + (cut - lo) * (prbs[min(lo + 1, n - 1)] - prbs[lo])) if n else None
            ),
            "over_100_cells": over,
            "over_100_fraction": over / n if n else None,
        }
        # Cross-validate against the unmodified P1 snapshot.
        calc_max = max(prbs, default=0)
        assert abs(calc_max - st.snapshot.max_prb_percent) < 1e-8, (
            st.minute,
            calc_max,
            st.snapshot.max_prb_percent,
        )
        assert abs(a.unallocated_gb - st.snapshot.unallocated_gb) < 1e-8
        fid = len(flows)
        flows.append(
            {
                "traffic": [a.cell_traffic_gb.get(c, 0.0) for c in cells],
                "active": [c in active for c in cells],
                "coverage": "".join(coverage),
                "grid_traffic": grid_traffic,
                "grid_suspended": grid_suspended,
            }
        )
        flow_stats.append(metric)
        flow_cache[key] = fid
        return fid

    frames = []
    all_hardware_error = 0
    for t in all_times:
        st = state_at(t)
        fid = make_flow(st)
        fflow = flows[fid]
        elapsed = (t - st.minute) / 60
        energy = [
            max(0.0, st.energy[p] - st.snapshot.power_by_source_kw[p] * elapsed) for p in powers
        ]
        rates = [st.snapshot.power_by_source_kw[p] for p in powers]
        states_code = []
        rates_rru = []
        for r in hardware:
            row = engine.rrus[r]
            g_state = st.groups[row.group]
            if g_state == WORK and r in st.off:
                mode = 4
            elif g_state == WORK:
                mode = 0
            elif g_state == SLEEP_POWER_OFF:
                mode = 1
            elif g_state == SLEEP_EXTREME:
                mode = 2
            elif g_state == SLEEP_DEEP:
                mode = 3
            else:
                raise AssertionError(g_state)
            states_code.append(mode)
            model = engine.model[r]
            if row.source not in st.alive:
                p = 0.0
            elif mode == 0:
                p = model.intercept_kw + sum(
                    slope
                    * power_prb_fraction(
                        max(
                            0.0,
                            raw_prb_percent(
                                fflow["traffic"][cell_idx[c]],
                                engine.coefficients[c].slope,
                                engine.coefficients[c].intercept,
                            ),
                        )
                    )
                    for slope, c in zip(model.prb_slopes, model.slope_cells)
                )
            elif mode == 1:
                p = model.power_off_kw
            elif mode == 2:
                p = model.extreme_sleep_kw
            elif mode == 3:
                p = model.deep_sleep_kw
            else:
                p = model.carrier_off_kw
            rates_rru.append(p)
        for ps in powers:
            i = power_idx[ps]
            rr_sum = sum(
                rates_rru[j] for j, r in enumerate(hardware) if engine.rru_source[r] == ps
            )
            expected = (
                (engine.data.power_sources[ps].static_kw + rr_sum) if ps in st.alive else 0.0
            )
            all_hardware_error = max(all_hardware_error, abs(expected - rates[i]))
            assert abs(expected - rates[i]) < 2e-8, (t, ps, expected, rates[i])
        failed = abs(t - total) < 1e-7 and result.status == "terminated"
        frames.append(
            {
                "t": t,
                "good": st.snapshot.coverage_count,
                "working": st.snapshot.working_sources,
                "alive": not failed,
                "reason": result.reason if failed else "",
                "suspended": st.snapshot.unallocated_gb,
                "served": st.snapshot.served_gb,
                "total": traffic.original_total_gb,
                "energy": energy,
                "rates": rates,
                "states": states_code,
                "hardware_rates": rates_rru,
                "flow": fid,
            }
        )
    assert len(frames) == len(all_times)
    assert abs(frames[-1]["t"] - result.trace[-1]["time_min"]) < 1e-7
    assert frames[-1]["good"] == result.trace[-1]["coverage_grids"]
    assert (
        abs(
            max(flow_stats[frames[-1]["flow"]]["max_raw_percent"] or 0, 0)
            - result.trace[-1]["max_prb_percent"]
        )
        < 1e-6
    )
    for frame in frames:
        flow = flows[frame["flow"]]
        assert isclose(fsum(flow["grid_traffic"])+fsum(flow["grid_suspended"]), traffic.original_total_gb, abs_tol=1e-7)
        assert isclose(fsum(flow["grid_traffic"]), fsum(flow["traffic"]), abs_tol=1e-7)
    # A failing terminal P1 snapshot is not a valid incumbent state; leave it as failure frame.
    events_timeline = []
    for i, point in enumerate(result.trace):
        t = point["time_min"]
        kind = point["event_kind"]
        lbl = {
            "initial": "初始状态",
            "control": "设备控制",
            "external": "外部小区掉电",
            "control+external": "控制与外部掉电",
            "depletion": "电源自然耗尽",
            "horizon": "仿真上限",
        }.get(kind, kind)
        if not point["valid"]:
            lbl += " · 首次违反 " + (
                "PRB容量" if point["failed_reason"] == "prb_cap_exceeded" else "覆盖率"
            )
        idx = next((j for j, v in enumerate(all_times) if abs(v - t) < 1e-7), None)
        assert idx is not None
        events_timeline.append(
            {
                "frame_index": idx,
                "minute": t,
                "kind": kind,
                "label": lbl,
                "valid": point["valid"],
            }
        )
    dataset_hashes = {
        name: sha256((sources["data"] / name).read_bytes()).hexdigest()
        for name in [
            "table_1_new_opt.csv",
            "table_2.csv",
            "table_3.csv",
            "table_5.csv",
            "table_6.csv",
        ]
    }
    meta = {
        "dataset": f"V2 internal-only {len(grids)} Grid · {traffic.original_total_gb:.9f} GB",
        "rule_version": "V2 2.1.1 / 20261112 · RSRP严格大于 / 连续事件 / 六工作电源 / 功耗截断",
        "schedule_name": schedule.name,
        "schedule_sha256": sha256(schedule.read_bytes()).hexdigest(),
        "data_manifest": {"dataset_version": "regional_20261111", "files": dataset_hashes},
        "rules": {
            "rsrp_dbm": -100,
            "rsrp_comparison": ">",
            "zero_weight_fallback": "strongest_exact_ties_strict_threshold",
            "unserved_zero_hard_constraint": False,
            "migration_weights": "fixed_after_nonbase_migration",
            "release_weak_holdings": False,
        },
        "last_feasible_minute": (
            max(0, ceil(total) - 1)
            if result.status == "terminated" and result.trace[0]["valid"]
            else (int(total) if result.trace[0]["valid"] else None)
        ),
        "first_failure_minute": total if result.status == "terminated" else None,
        "duration_min": total,
        "horizon": None,
        "stats": {
            "checkpoints": len(result.trace),
            "depletions": len(result.depletion_events),
            "controls_applied": result.events_applied,
            "prb_cap": cap,
            "frames": len(frames),
            "unique_states": len(flows),
            "hardware_power_check_max_error_kw": all_hardware_error,
        },
        "agreement": {"p1_result_matches": True, "independent_validation_pass": True},
        "total_initial_traffic_gb": traffic.original_total_gb,
        "total_initial_energy_kwh": sum(initial_energy),
        "prb_cap_percent": cap,
        "scope": "V2 internal-only; >=6 working sources; power PRB clipped100%; no external cells",
        "status": result.status,
        "reason": result.reason,
    }
    return {
        "meta": meta,
        "frames": frames,
        "flows": flows,
        "grids": grids,
        "good_cells": good_cells,
        "powers": powers,
        "initial_energy": initial_energy,
        "hardware": hardware,
        "hardware_power": hardware_power,
        "hardware_group": hardware_group,
        "cells": cells,
        "cell_hardware": cell_hw,
        "cell_prb_slope": slopes,
        "cell_prb_intercept": intercepts,
        "shutdown": shutdown,
        "actions": sorted(e.minute for e in events),
        "prb_metrics": flow_stats,
        "exact_events": events_timeline,
        "depletion_events": result.depletion_events,
        "control_events": [e.__dict__ for e in events],
    }
