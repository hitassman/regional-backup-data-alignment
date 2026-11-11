"""终止事件驱动的单/双/三组联合接管。GridScreen以矩阵筛选当前失败状态的候选，再由完整回放比较真实备电时间，独立验证后接受严格改善。输入引擎、档位及当前日程，输出改进日程和诊断。"""

from __future__ import annotations

from runtime_utils import write_sorted_events as write_events
import json
import math
import time
from dataclasses import asdict, dataclass
from itertools import combinations
from pathlib import Path

import numpy as np

from data_loader import WORK
from event_replay import ControlEvent, ReplayEngine, SLEEP_MODE
from independent_validator import validate_trace
from rules import Scenario


@dataclass(frozen=True)
class Screen:
    max_prb: float
    excess: float
    violation_count: int
    covered: int
    uncovered_gb: float
    prbs: dict[str, float]
    working_sources: int


class GridScreen:
    """Vectorized ORIGINAL-Grid demand allocation, used for screening only.

    Includes zero-weight receivers, the all-zero strict >-100dBm strongest-RSRP fallback, and the
    threshold-based Grid coverage. Never used to certify a solution.
    """

    def __init__(self, engine: ReplayEngine):
        self.engine = engine
        self.cells = sorted(engine.traffic.base_cells)
        self.idx = {cell: i for i, cell in enumerate(self.cells)}
        self.grids = list(engine.traffic.profiles)
        self.demand = np.array(
            [engine.traffic.profiles[g].demand_gb for g in self.grids], dtype=float
        )
        ng, nc = len(self.grids), len(self.cells)
        self.w = np.zeros((ng, nc), dtype=float)
        self.present = np.zeros((ng, nc), dtype=float)
        self.strong = np.zeros((ng, nc), dtype=float)
        self.rsrp = np.full((ng,nc), -np.inf)
        for i, g in enumerate(self.grids):
            p = engine.traffic.profiles[g]
            for cell, weight in p.frozen_weight.items():
                j = self.idx[cell]
                self.w[i, j] = weight
                self.rsrp[i,j] = p.rsrp_by_cell[cell]
                self.present[i, j] = 1.0
                if p.rsrp_by_cell[cell] >= -100:
                    self.strong[i, j] = 1.0
        self.decision = sorted(engine.data.decision_cells)
        self.d_idx = np.array([self.idx[c] for c in self.decision], dtype=int)
        self.slope = np.array([engine.coefficients[c].slope for c in self.decision])
        self.intercept = np.array([engine.coefficients[c].intercept for c in self.decision])
        self.group_mask: dict[str, np.ndarray] = {}
        for g in engine.groups:
            m = np.zeros(nc, dtype=bool)
            for r in engine.rrus_by_group[g]:
                for c in engine.cells_by_rru[r]:
                    m[self.idx[c]] = True
            self.group_mask[g] = m

    def screen(self, active: np.ndarray, cap: float) -> Screen:
        """矩阵计算当前在线小区的约束缺口，仅用于候选排序。

        active是与cells一一对应的布尔数组，cap单位%（None表示无上限）；
        返回Screen。正权重按Grid归一化，全零则只在严格>-100的最强RSRP接收者间均分，无接收记GB。
        筛选不做电池时间积分，因此静态可行不能证明日程可行。
        """
        cap = float("inf") if cap is None else cap
        activef = active.astype(float)
        totals = self.w @ activef
        cnt = self.present @ activef
        den = np.divide(self.demand, totals, out=np.zeros_like(totals), where=totals > 0)
        base_load = (den @ self.w) * activef
        zero = (totals <= 0) & (cnt > 0)
        if zero.any():
            for i in np.flatnonzero(zero):
                eligible = active & (self.present[i]>0) & (self.rsrp[i]>-100)
                if eligible.any():
                    winners = eligible & (self.rsrp[i] == self.rsrp[i,eligible].max())
                    base_load[winners] += self.demand[i]/winners.sum()
        unserved = (cnt==0) | ((totals<=0) & ~(((self.rsrp>-100) & active).any(axis=1)))
        prb = (
            np.maximum(0, self.slope * base_load[self.d_idx] + self.intercept)
            * active[self.d_idx]
        )
        excess = np.maximum(0, prb - cap)
        covered = int(np.count_nonzero((self.strong @ activef) > 0))
        return Screen(
            float(max(prb, default=0.0)),
            float(excess.sum()),
            int(np.count_nonzero(excess > 1e-8)),
            covered,
            float(self.demand[unserved].sum()),
            {c: float(p) for c, p in zip(self.decision, prb) if p > cap + 1e-8},
            len(
                {
                    self.engine.rru_source[self.engine.cell_rru[c]]
                    for c in self.cells
                    if active[self.idx[c]]
                }
            ),
        )


def failure_state(engine: ReplayEngine, events: list[ControlEvent], result):
    """重建首次失效之后的设备在线集合。
    输入精确引擎、日程、完整回放结果；返回分钟、存活源、关闭状态、在线小区及已唤醒组。耗尽源不会因后续唤醒重新获得供电；只用于生成候选，不能替代完整回放。"""
    t = result.duration_h * 60
    dead = {d["source"] for d in result.depletion_events if d["time_min"] <= t + 1e-7}
    alive = set(engine.all_source) - dead
    outage = {o.cell for o in engine.data.external_outages if o.time_h * 60 <= t + 1e-7}
    wakes = {e.group for e in events if e.mode != "方式4" and e.minute <= t + 1e-7}
    groups = {
        g: (WORK if engine.preferred[g] is None or g in wakes else engine.preferred[g])
        for g in engine.groups
    }
    off = set()
    for e in sorted(events, key=lambda x: (x.minute, x.mode, x.group, x.rru)):
        if e.minute > t + 1e-7 or e.mode != "方式4":
            continue
        if e.action == "关闭":
            off.add(e.rru)
        else:
            off.discard(e.rru)
    off = {r for r in off if engine.rru_source[r] in alive}
    active_rru = {
        r
        for r, row in engine.rrus.items()
        if row.source in alive and groups[row.group] == WORK and r not in off
    }
    active_cells = {c for c, r in engine.cell_rru.items() if r in active_rru} | (
        engine.external - outage
    )
    return t, alive, outage, groups, off, active_cells, wakes


def screen_candidates(
    engine: ReplayEngine,
    screen: GridScreen,
    events: list[ControlEvent],
    result,
    cap,
    max_single=32,
    max_pairs=100,
    max_triples=30,
):
    """按失败传播关系排序单/双/三组候选。
    参数engine/screen为模型和筛选器，events/result为现解，cap为容量档，其余为保留数量；返回基准评分、候选及统计。先排六源缺口、超限数量/幅度、未承载和覆盖，再决定组合池；排序只决定评估顺序，不替代真实续航目标。
    """
    t, alive, outage, groups, off, active_cells, wakes = failure_state(engine, events, result)
    active = np.zeros(len(screen.cells), dtype=bool)
    for c in active_cells:
        active[screen.idx[c]] = True
    base = screen.screen(active, cap)
    available = sorted(
        g
        for g, mode in engine.preferred.items()
        if mode is not None and g not in wakes and engine.group_source[g] in alive
    )
    # Score viability against ALL failed cells, making singleton improvement useful
    # even if a single wake cannot make the whole state feasible.
    single = []
    for g in available:
        v = screen.screen(active | screen.group_mask[g], cap)
        single.append((g, v))
    single.sort(
        key=lambda x: (
            max(0, 6 - x[1].working_sources),
            x[1].violation_count,
            x[1].excess,
            x[1].uncovered_gb,
            -x[1].covered,
            x[0],
        )
    )
    pool = [g for g, _ in single[:max_single]]
    ranked = []
    for g, v in single:
        ranked.append(((g,), v))
    for g, h in combinations(pool, 2):
        v = screen.screen(active | screen.group_mask[g] | screen.group_mask[h], cap)
        ranked.append(((g, h), v))
    # The third group is searched only among the most useful single-group candidates.
    if max_triples:
        for gs in combinations(pool[: min(13, len(pool))], 3):
            v = screen.screen(
                active
                | screen.group_mask[gs[0]]
                | screen.group_mask[gs[1]]
                | screen.group_mask[gs[2]],
                cap,
            )
            ranked.append((gs, v))
    ranked.sort(
        key=lambda kv: (
            max(0, 6 - kv[1].working_sources),
            kv[1].violation_count,
            kv[1].excess,
            kv[1].uncovered_gb,
            -kv[1].covered,
            len(kv[0]),
            kv[0],
        )
    )
    # 排序同时考虑所有超限小区，避免仅降低最坏PRB却遗漏其他瓶颈。
    # 单、双、三组分别按原保留数量截断；此处剪枝只减少精确回放次数。
    top = []
    seen = set()
    counter = {1: 0, 2: 0, 3: 0}
    for gs, v in ranked:
        if gs in seen:
            continue
        n = len(gs)
        limit = {1: max_single, 2: max_pairs, 3: max_triples}[n]
        if counter[n] >= limit:
            continue
        counter[n] += 1
        top.append((gs, v))
        seen.add(gs)
    return (
        base,
        top,
        dict(
            terminal_min=t,
            available_groups=len(available),
            single_screened=len(single),
            pool_groups=pool,
            joint_screened=(
                math.comb(len(pool), 2) + math.comb(min(13, len(pool)), 3)
                if max_triples
                else math.comb(len(pool), 2)
            ),
            current_excess_prb=base.excess,
            current_violations=base.violation_count,
            static_repairing_pairs=sum(
                len(gs) == 2
                and v.violation_count == 0
                and v.covered >= math.ceil(0.85 * len(screen.grids))
                for gs, v in ranked
            ),
            static_repairing_triples=sum(
                len(gs) == 3
                and v.violation_count == 0
                and v.covered >= math.ceil(0.85 * len(screen.grids))
                for gs, v in ranked
            ),
        ),
    )


def candidate_minutes(terminal_min: float, events: list[ControlEvent], wide=False):
    """生成整数分钟接管候选。
    参数terminal_min为当前失效分钟、events为现日程、wide选择已有较宽偏移；返回逆序分钟列表。除临近失效时刻还保留较早时刻，因为早接管可能减轻其他源负荷；不是15分钟网格。
    """
    offsets = [1, 5, 10, 15, 20, 30, 45, 60, 90] if wide else [5, 15, 30, 60]
    times = {max(0, int(math.floor(terminal_min - d))) for d in offsets}
    times.update(e.minute for e in events if 0 <= e.minute < terminal_min)
    # At an initial t=0 violation, minute 0 is the only legal repair time.
    if terminal_min > 0:
        times.discard(int(math.ceil(terminal_min)))
    return sorted(times, reverse=True)


def search_joint(
    engine: ReplayEngine,
    cap: int,
    warm: list[ControlEvent],
    *,
    budget_sec=120,
    screen_top_pairs=35,
    screen_top_triples=8,
    wide=False,
    max_repair_rounds=3,
    output_dir: Path | None = None,
    audit_improvements=True,
    verbose=True,
):
    """执行单/双/三组接管迭代。
    输入engine、cap、warm及预算/候选上限等既有参数；返回最佳事件与统计。终止快照筛选、按时刻完整回放、仅接受续航严格增加且全部动作执行的候选；无改善、轮数或截止即停止。"""
    start = time.perf_counter()
    s = GridScreen(engine)
    warm = list(warm)
    best = engine.replay(Scenario(cap), warm, 12)
    if best.trace and (not all(x["valid"] for x in best.trace[:-1])):
        raise AssertionError("Invalid warm prefix")
    best_events = warm[:]
    evaluated = 0
    illegal = 0
    rounds = []
    improvements = []
    seen = set()
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)
        write_events(output_dir / "best_schedule.csv", best_events)

    def best_store(r, ev, reason):
        nonlocal best, best_events
        if r.duration_h <= best.duration_h + 1e-10:
            return False
        if audit_improvements:
            audit = validate_trace(engine.data, ev, r)
            if not audit.get("pass", False):
                raise AssertionError(f"Independent validator failed: {audit}")
            if abs(r.trace[-1]["time_min"] - r.duration_h * 60) > 1e-6:
                raise AssertionError("Duration mismatch")
            if not all(row["valid"] for row in r.trace[:-1]):
                raise AssertionError("Failed before end")
            if r.events_applied != len(ev):
                raise AssertionError("Unexecuted actions in incumbent")
        best = r
        best_events = list(ev)
        rec = {
            "duration_min": r.duration_h * 60,
            "elapsed_sec": time.perf_counter() - start,
            "events": [asdict(e) for e in ev],
            "reason": reason,
        }
        improvements.append(rec)
        if verbose:
            print(
                "NEW BEST",
                round(rec["duration_min"], 6),
                rec["elapsed_sec"],
                reason,
                flush=True,
            )
        if output_dir:
            write_events(output_dir / "best_schedule.csv", ev)
            (output_dir / "best_improvements.json").write_text(
                json.dumps(improvements, ensure_ascii=False, indent=2), encoding="utf8"
            )
        return True

    for rnd in range(max_repair_rounds):
        if time.perf_counter() - start >= budget_sec:
            break
        base, ranked, diag = screen_candidates(
            engine,
            s,
            best_events,
            best,
            cap,
            max_single=16,
            max_pairs=screen_top_pairs,
            max_triples=screen_top_triples,
        )
        times = candidate_minutes(best.duration_h * 60, best_events, wide=wide)
        round_stat = {
            "round": rnd,
            "start_min": best.duration_h * 60,
            "diag": diag,
            "time_candidates": times,
            "evaluated": 0,
            "best_min": None,
        }
        rounds.append(round_stat)
        if verbose:
            print(
                "round",
                rnd,
                "start",
                round_stat["start_min"],
                "available",
                diag["available_groups"],
                "static-repairing pairs",
                diag["static_repairing_pairs"],
                "times",
                times,
                flush=True,
            )
        start_minutes = best.duration_h * 60
        # Evaluate repair-feasible pairs first, with small latest-to-earliest offsets.
        # Other pairs follow as controlled exploration (the terminal snapshot is
        # only an indicator; successful candidates need not screen as feasible).
        for gs, quality in ranked:
            if time.perf_counter() - start >= budget_sec:
                break
            if (
                len(gs) > 1
                and quality.violation_count > 0
                and quality.excess > base.excess * 0.8
            ):
                continue
            for minute in times:
                if time.perf_counter() - start >= budget_sec:
                    break
                candidate = best_events + [
                    ControlEvent(minute, "开启", SLEEP_MODE[engine.preferred[g]], g) for g in gs
                ]
                key = tuple(
                    sorted((e.minute, e.group, e.rru, e.mode, e.action) for e in candidate)
                )
                if key in seen:
                    continue
                seen.add(key)
                try:
                    res = engine.replay(Scenario(cap), candidate, 12)
                except ValueError:
                    illegal += 1
                    continue
                evaluated += 1
                round_stat["evaluated"] += 1
                # 更长不够：还必须全部动作已执行。否则把失效后的无效动作
                # 写入incumbent，会虚构一条不可执行的“最佳”日程。
                if res.duration_h > best.duration_h + 1e-10:
                    if res.events_applied == len(candidate):
                        best_store(
                            res, candidate, f"{gs}@{minute} screen_excess={quality.excess:.3f}"
                        )
                        break
        round_stat["best_min"] = best.duration_h * 60
        if best.duration_h * 60 <= start_minutes + 1e-8:
            break
    summary = {
        "cap": cap,
        "warm_min": engine.replay(Scenario(cap), warm, 12).duration_h * 60,
        "best_min": best.duration_h * 60,
        "elapsed_sec": time.perf_counter() - start,
        "evaluated": evaluated,
        "illegal": illegal,
        "rounds": rounds,
        "improvements": improvements,
        "schedule": [asdict(e) for e in best_events],
    }
    if output_dir:
        (output_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8"
        )
    return best_events, summary
