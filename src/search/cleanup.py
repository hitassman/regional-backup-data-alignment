"""日程局部精修。输入引擎、日程、容量档和预算秒；先逐项删除动作，再尝试移动时刻。只保留完整回放及独立验证通过的严格改善，输出日程、评价次数和改善记录，不改变控制规则。"""

from __future__ import annotations
from runtime_utils import write_sorted_events
from dataclasses import replace
from time import perf_counter
from pathlib import Path
import json, math
from event_replay import ReplayEngine
from independent_validator import validate_trace
from rules import Scenario


def cleanup(engine, cap, events, budget_sec, output_dir, allow_retime=True):
    """先删动作，再移动时刻的确定性局部精修。
    输入预算秒、输出目录、是否调时等；返回最佳日程与统计。每轮扫描单动作删除，选择严格最长改善；无删除改善才扫描既有粗细时间候选。重复日程跳过，无改善或到截止停止。"""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    start = perf_counter()
    deadline = start + budget_sec
    truth = ReplayEngine(engine.data, engine.traffic)
    events = list(events)
    evaluated = 0
    seen = set()
    improvements = []

    def evaluate(candidate):
        nonlocal evaluated
        key = tuple(sorted((x.minute, x.action, x.mode, x.group, x.rru) for x in candidate))
        if key in seen:
            return None
        seen.add(key)
        try:
            r = engine.replay(Scenario(cap), candidate, 12)
        except ValueError:
            return None
        evaluated += 1
        if r.events_applied != len(candidate) or not r.trace[0]["valid"]:
            return None
        return r.duration_h * 60

    def keep(candidate, minutes, explanation):
        # Independent frozen original P1 is authoritative, never only fast oracle.
        original = truth.replay(Scenario(cap), candidate, 12)
        assert abs(original.duration_h * 60 - minutes) < 1e-6
        assert original.events_applied == len(candidate)
        assert all(row["valid"] for row in original.trace[:-1])
        assert validate_trace(engine.data, candidate, original)["pass"]
        record = dict(
            minutes=minutes,
            elapsed_sec=perf_counter() - start,
            actions=len(candidate),
            why=explanation,
            evaluated=evaluated,
        )
        improvements.append(record)
        write_sorted_events(output_dir / "best_schedule.csv", candidate, create_parents=True)
        (output_dir / "history.json").write_text(
            json.dumps(improvements, ensure_ascii=False, indent=2), encoding="utf8"
        )
        print("VERIFIED BEST", round(minutes, 6), explanation, flush=True)

    best = evaluate(events)
    assert best is not None
    keep(events, best, "initial generic cold construction")
    while perf_counter() < deadline:
        # 先完整扫描所有单动作删除，取本轮最好的严格改善；没有改善才调时。
        # 不按动作少就直接接受，因为少开设备也可能把业务挤向即将耗尽的源。
        candidate_best = None
        next_val = best
        reason = ""
        for idx, e in enumerate(events):
            if perf_counter() >= deadline:
                break
            cand = events[:idx] + events[idx + 1 :]
            val = evaluate(cand)
            if val is not None and val > next_val + 1e-8:
                candidate_best = cand
                next_val = val
                reason = f"delete event index {idx}"
        if candidate_best is not None:
            events = candidate_best
            best = next_val
            keep(events, best, reason)
            continue
        if not allow_retime:
            break
        for idx, e in enumerate(events):
            if perf_counter() >= deadline:
                break
            times = set(range(0, math.ceil(best), 30)) | {
                max(0, math.ceil(best) - d) for d in (1, 5, 15, 30, 60, 90, 120, 180)
            }
            for dt in (
                -180,
                -120,
                -90,
                -60,
                -45,
                -30,
                -20,
                -15,
                -10,
                -5,
                -2,
                -1,
                1,
                2,
                5,
                10,
                15,
                20,
                30,
                45,
                60,
                90,
                120,
                180,
            ):
                times.add(e.minute + dt)
            for minute in sorted(
                t for t in times if 0 <= t < math.ceil(best) and t != e.minute
            ):
                if perf_counter() >= deadline:
                    break
                cand = events[:idx] + [replace(e, minute=minute)] + events[idx + 1 :]
                val = evaluate(cand)
                if val is not None and val > next_val + 1e-8:
                    candidate_best = cand
                    next_val = val
                    reason = f"retime event index {idx}"
        if candidate_best is not None:
            events = candidate_best
            best = next_val
            keep(events, best, reason)
            continue
        break
    return events, dict(
        best_minutes=best,
        elapsed_sec=perf_counter() - start,
        evaluated=evaluated,
        improvements=improvements,
    )
