"""初始多设备组可行化。输入精确引擎、容量档和截止时间；逐层扩展唤醒集合，保留少量排序较好且有差异的路径，直到找到静态可行集合，再完整回放。输出RepairResult；不读取历史解。"""

from __future__ import annotations
from dataclasses import dataclass
from time import perf_counter
import math
from search.joint_takeover import GridScreen
from event_replay import ControlEvent, SLEEP_MODE
from rules import Scenario
from independent_validator import validate_trace
import numpy as np


@dataclass
class RepairResult:
    events: list
    replay: object
    seconds: float
    screened: int
    depth: int
    complete_sets: int
    # original P1 is used for final acceptance, not the screen


def repair_initial(
    engine,
    cap=100,
    budget=10,
    beam_width=24,
    max_depth=130,
    deadline=None,
    max_groups_per_step=None,
):
    """逐层组合唤醒，修复第0分钟可行性。
    输入engine、cap、预算/截止时间、保留路径宽度与最大组数；返回RepairResult。允许中间集合不可行，排序后保留精英与不同组集合，首次出现静态可行层后完整回放选真实最长；无解返回replay=None而不是0分钟可行解。
    """
    start = perf_counter()
    deadline = deadline or start + budget
    screener = GridScreen(engine)
    valid_sources = {s for s, p in engine.data.power_sources.items() if p.initial_kwh > 1e-10}
    available = sorted(
        g
        for g, m in engine.preferred.items()
        if m is not None and engine.group_source[g] in valid_sources
    )
    base_active = {
        c
        for c, r in engine.cell_rru.items()
        if engine.preferred[engine.rrus[r].group] is None
        and engine.rru_source[r] in valid_sources
    } | engine.external
    base = np.zeros(len(screener.cells), dtype=bool)
    for c in base_active:
        base[screener.idx[c]] = True
    initial = screener.screen(base, cap)
    required = math.ceil(0.85 * len(screener.grids))

    def feasible(s):
        return s.violation_count == 0 and s.covered >= required and s.working_sources >= 6

    # Every state is an initial t=0 group wake set and its current cell state.
    # Beam allows an infeasible yet improving prefix to be extended by further wakes.
    if feasible(initial):
        ev = []
        rr = engine.replay(Scenario(cap), ev, 12)
        if not rr.trace[0]["valid"]:
            raise AssertionError("Static screen/P1 initial disagreement")
        validate_trace(engine.data, ev, rr)
        return RepairResult(ev, rr, perf_counter() - start, 0, 0, 1)
    frontier = [(tuple(), base, initial)]
    seen = {tuple()}
    evals = 0
    solutions = []
    for depth in range(0, max_depth + 1):
        if perf_counter() >= deadline:
            break
        if depth > 0:
            for gs, mask, v in frontier:
                if feasible(v):
                    solutions.append((gs, v))
            if solutions:
                break
        next_states = []
        for groups, mask, v in frontier:
            if perf_counter() >= deadline:
                break
            for g in available:
                if perf_counter() >= deadline:
                    break
                if g in groups:
                    continue
                if max_groups_per_step and len(groups) + 1 > max_groups_per_step:
                    continue
                newgs = tuple(sorted((*groups, g)))
                if newgs in seen:
                    continue
                seen.add(newgs)
                newmask = mask | screener.group_mask[g]
                newv = screener.screen(newmask, cap)
                evals += 1
                # 字典序先补足工作源，再减少PRB超限数及幅度，随后看覆盖缺口、
                # 未承载GB和组数。它仅决定哪些不可行前缀值得继续扩展；
                # 不把这些辅助量当作“续航”，最终比较仍用完整回放分钟数。
                lack = max(0, required - newv.covered)
                key = (
                    max(0, 6 - newv.working_sources),
                    newv.violation_count,
                    round(newv.excess, 8),
                    lack,
                    round(newv.uncovered_gb, 8),
                    len(newgs),
                )
                next_states.append((key, newgs, newmask, newv))
        if not next_states:
            break
        next_states.sort(key=lambda x: (x[0], x[1]))
        # 前半保留排序精英，后半尽量保留组集合不同的路径；否则有限宽度
        # 容易被只差一组的近重复集合占满。宽度和差异阈值保持既有值。
        selected = []
        used = []
        for node in next_states:
            if len(selected) >= beam_width:
                break
            if len(selected) >= max(2, beam_width // 2) and any(
                len(set(node[1]) ^ set(u)) <= 2 for u in used
            ):
                continue
            selected.append(node)
            used.append(node[1])
        if len(selected) < beam_width:
            already = {x[1] for x in selected}
            selected.extend(
                node
                for node in next_states
                if node[1] not in already and len(selected) < beam_width
            )
        frontier = [(gs, mask, v) for _, gs, mask, v in selected]
    # Static feasibility is not a certificate; exact P1 checks and validator required.
    best = None
    best_events = []
    best_gs = None
    count = 0
    for gs, v in solutions:
        ev = [ControlEvent(0, "开启", SLEEP_MODE[engine.preferred[g]], g) for g in gs]
        rr = engine.replay(Scenario(cap), ev, 12)
        if (
            rr.trace[0]["valid"]
            and rr.events_applied == len(ev)
            and all(p["valid"] for p in rr.trace[:-1])
        ):
            validate_trace(engine.data, ev, rr)
            count += 1
            if best is None or rr.duration_h > best.duration_h:
                best = rr
                best_events = ev
                best_gs = gs
    return RepairResult(
        best_events, best, perf_counter() - start, evals, len(best_gs) if best_gs else 0, count
    )
