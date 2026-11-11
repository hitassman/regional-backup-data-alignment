"""后续失效的多设备组联合修复。输入已有完整日程及截止时间；在首次失效状态逐层生成多组集合，再尝试提前整数分钟接管。只有完整回放延长备电且通过验证的方案才更新，输出日程和逐轮诊断。"""

import math
from time import perf_counter
import numpy as np
from search.joint_takeover import GridScreen, failure_state
from event_replay import ControlEvent, SLEEP_MODE
from rules import Scenario
from independent_validator import validate_trace


def repair_failed_snapshot(
    screen, engine, cap, events, result, deadline, width=6, max_depth=130
):
    """为后续首次失效生成不限于三组的修复集合。
    输入筛选器、引擎、现解、容量档及截止秒；返回候选组元组和诊断。只扩展尚未唤醒且电源存活的组，逐层按约束缺口排序并保留有差异的路径；静态可行仅触发后续回放。"""
    t, alive, outage, groups, off, online, wakes = failure_state(engine, events, result)
    available = sorted(
        g
        for g, mode in engine.preferred.items()
        if mode is not None and g not in wakes and engine.group_source[g] in alive
    )
    mask = np.zeros(len(screen.cells), dtype=bool)
    for c in online:
        mask[screen.idx[c]] = True
    base = screen.screen(mask, cap)
    required = math.ceil(0.85 * len(screen.grids))

    def feasible(v):
        return v.violation_count == 0 and v.covered >= required and v.working_sources >= 6

    frontier = [(tuple(), mask, base)]
    seen = {tuple()}
    evals = 0
    for dep in range(1, max_depth + 1):
        if perf_counter() >= deadline:
            return [], {
                "status": "deadline",
                "depth": dep,
                "screened": evals,
                "base_excess": base.excess,
                "base_count": base.violation_count,
            }
        candidates = []
        for gs, oldmask, prev in frontier:
            for g in available:
                if perf_counter() >= deadline:
                    break
                if g in gs:
                    continue
                newgs = tuple(sorted((*gs, g)))
                if newgs in seen:
                    continue
                seen.add(newgs)
                newmask = oldmask | screen.group_mask[g]
                sv = screen.screen(newmask, cap)
                evals += 1
                key = (
                    max(0, 6 - sv.working_sources),
                    sv.violation_count,
                    round(sv.excess, 7),
                    max(0, required - sv.covered),
                    round(sv.uncovered_gb, 8),
                    len(newgs),
                )
                candidates.append((key, newgs, newmask, sv))
        if not candidates:
            break
        candidates.sort(key=lambda x: (x[0], x[1]))
        feasible_nodes = [node for node in candidates if feasible(node[3])]
        if feasible_nodes:
            return [node[1] for node in feasible_nodes[: min(width, 8)]], {
                "status": "found",
                "depth": dep,
                "screened": evals,
                "base_excess": base.excess,
                "base_count": base.violation_count,
            }
        # 与初始修复同样保留精英和组集合差异；这里修的是首次失效后的状态，
        # 只能用仍有电量且未唤醒的组。评分只选路径，不能代替实际备电目标。
        picked = []
        used = []
        for node in candidates:
            if len(picked) >= width:
                break
            if len(picked) >= max(2, width // 2) and any(
                len(set(node[1]) ^ set(u)) <= 2 for u in used
            ):
                continue
            picked.append(node)
            used.append(node[1])
        if len(picked) < width:
            keep = {n[1] for n in picked}
            for node in candidates:
                if len(picked) >= width:
                    break
                if node[1] not in keep:
                    picked.append(node)
                    keep.add(node[1])
        frontier = [(gs, m, sv) for _, gs, m, sv in picked]
    return [], {
        "status": "no_candidate",
        "screened": evals,
        "base_excess": base.excess,
        "base_count": base.violation_count,
    }


def extend(engine, cap, events, deadline, width=6, verbose=True):
    """把多组静态修复落实为提前接管日程。
    输入engine、cap、events、绝对截止时间及宽度；返回事件、精确结果和逐轮报告。尝试既有多尺度整数分钟，完整回放比较续航；没有真实改善、到30轮或截止就停止，不接受仅静态评分变好。
    """
    start = perf_counter()
    screen = GridScreen(engine)
    events = list(events)
    best = engine.replay(Scenario(cap), events, 12)
    report = []
    if not best.trace[0]["valid"]:
        return events, best, report
    for idx in range(30):
        if perf_counter() >= deadline:
            break
        t = best.duration_h * 60
        if not math.isfinite(t):
            break
        choices, info = repair_failed_snapshot(
            screen, engine, cap, events, best, deadline, width=width
        )
        info.update(round=idx, previous_min=t, elapsed_seconds=perf_counter() - start)
        if verbose:
            print("REPAIR", info, "candidate sets", choices[:2], flush=True)
        if not choices:
            break
        chosen = None
        nextbest = None
        for gs in choices:
            if perf_counter() >= deadline:
                break
            possible_minutes = sorted(
                {max(0, int(math.ceil(t)) - d) for d in (1, 2, 5, 10, 30, 60, 120)} | {0},
                reverse=True,
            )
            for minute in possible_minutes:
                if minute >= t or perf_counter() >= deadline:
                    continue
                cand = events + [
                    ControlEvent(minute, "开启", SLEEP_MODE[engine.preferred[g]], g) for g in gs
                ]
                try:
                    r = engine.replay(Scenario(cap), cand, 12)
                except ValueError:
                    continue
                if (
                    r.trace[0]["valid"]
                    and r.events_applied == len(cand)
                    and r.duration_h > best.duration_h + 1e-9
                ):
                    if nextbest is None or r.duration_h > nextbest.duration_h:
                        nextbest = r
                        chosen = cand
        if nextbest is None:
            info["status"] = "static_repair_failed_in_full_replay"
            report.append(info)
            break
        # Independent validation is performed only when a new best is accepted.
        validate_trace(engine.data, chosen, nextbest)
        if perf_counter() > deadline:
            break
        best = nextbest
        events = chosen
        info.update(new_best_min=best.duration_h * 60, wake_count=len(events))
        report.append(info)
        if verbose:
            print("BEST", round(best.duration_h * 60, 6), "actions", len(events), flush=True)
    return events, best, report
