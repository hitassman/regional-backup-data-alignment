"""正式四阶段求解编排和预算控制。输入容量档、墙钟秒数及输出目录；worker 依次执行初始多组修复、单/双/三组接管、后续多组修复、删减/调时。父进程只导出截止前提交且最终独立核验通过的完整最佳日程。"""

from pathlib import Path
import collections, json, time, traceback
from runtime_utils import bounded_case, atomic, events_csv, read_events
from data_loader import load_problem
from traffic import load_raw_traffic
from event_replay import ReplayEngine
from independent_validator import validate_trace
from rules import Scenario

ROOT = Path(__file__).resolve().parents[1]


class Cutoff(Exception):
    pass


def eligible(r, ev):
    """检查完整无时限回放的结构性候选资格；不能替代独立物理核验。
    参数r为回放结果、ev为全部动作；返回bool。必须从0开始并在首次失效结束，
    初始及末次失效前各事件有效、时长为正、全部动作执行；保存前另需validate_trace。
    """
    return bool(
        r.trace
        and r.trace[0]['time_min'] == 0
        and r.status == 'terminated'
        and not r.trace[-1]['valid']
        and r.reason == r.trace[-1]['failed_reason']
        and r.trace[0]["valid"]
        and r.duration_h > 0
        and all(x["valid"] for x in r.trace[:-1])
        and r.events_applied == len(ev)
    )


def worker(cap, budget, folder, go, clock, pipe):
    """执行受严格预算保护的四阶段搜索。
    参数cap为容量百分数或None，budget为秒，folder为输出路径，其余为父子进程同步对象；无业务返回值，通过文件和管道交付。初始化就绪后启动时钟，候选/快照/验证前后检查截止，只有完整有效且时长严格改善的日程能提交。
    """
    run = Path(folder)
    journal = None
    try:
        init = time.perf_counter()
        t = time.perf_counter()
        d = load_problem(ROOT / "data/current")
        traffic = load_raw_traffic(ROOT / "data/current")
        loading = time.perf_counter() - t
        from search.fast_snapshot import FastCaptureEngine
        import search.joint_takeover as classical
        import search.initial_repair as initial
        import search.joint_repair as extended
        import search.cleanup as cleaner

        t = time.perf_counter()
        e = FastCaptureEngine(d, traffic)
        engine_sec = time.perf_counter() - t
        pipe.send(
            (
                "ready",
                dict(
                    data_load_seconds=loading,
                    engine_initialization_seconds=engine_sec,
                    worker_initialization_seconds=time.perf_counter() - init,
                ),
            )
        )
        go.wait()
        start = clock.value
        end = start + budget
        phase = "baseline"
        phase_end = end
        best_ev = None
        best_result = None
        serial = 0
        counts = collections.Counter()
        journal = (run / "candidates.jsonl").open("w", encoding="utf8", buffering=1)

        def check():
            """候选、筛选和验证前后均检查阶段/总截止，抛出Cutoff即停止当前阶段。"""
            if time.perf_counter() >= min(end, phase_end):
                raise Cutoff()

        def keep(ev, r, origin):
            """仅提交完整可行且续航严格改善的日程；提交后再次检查预算。"""
            nonlocal best_ev, best_result, serial
            check()
            if not eligible(r, ev) or (
                best_result is not None and r.duration_h <= best_result.duration_h + 1e-10
            ):
                return
            serial += 1
            p = run / "checkpoints" / f"{serial:04d}"
            p.mkdir(parents=True)
            events_csv(p / "schedule.csv", ev)
            atomic(p / "result.json", r.to_dict())
            check()
            meta = dict(
                minutes=r.duration_h * 60,
                phase=phase,
                origin=origin,
                checked_seconds=time.perf_counter() - start,
                published_seconds=time.perf_counter() - start,
            )
            atomic(p / "committed.json", meta)
            check()
            best_ev = list(ev)
            best_result = r

        original_validate = validate_trace

        def audited(data, ev, r, *a, **kw):
            """包装各搜索模块原有验证入口，统一执行截止检查和全局最好保存。"""
            check()
            answer = original_validate(data, ev, r, *a, **kw)
            check()
            if answer["pass"]:
                keep(list(ev), r, "native independent acceptance")
            return answer

        for module in [classical, initial, extended, cleaner]:
            module.validate_trace = audited
        original_snapshot = e._snapshot

        def snapshot(*a, **kw):
            check()
            x = original_snapshot(*a, **kw)
            check()
            return x

        e._snapshot = snapshot
        original_replay = e.replay

        def replay(scenario, ev, *a, **kw):
            check()
            ev = list(ev)
            counts[phase + "_evaluations"] += 1
            try:
                r = original_replay(scenario, ev, *a, **kw)
            except ValueError as exc:
                journal.write(
                    json.dumps(dict(phase=phase, error=str(exc)), ensure_ascii=False) + "\n"
                )
                raise
            check()
            journal.write(
                json.dumps(
                    dict(
                        phase=phase,
                        elapsed=time.perf_counter() - start,
                        minutes=r.duration_h * 60,
                        actions=len(ev),
                        initial_valid=r.trace[0]["valid"],
                        unallocated=max(p["unallocated_gb"] for p in r.trace),
                    ),
                    ensure_ascii=False,
                )
                + "\n"
            )
            return r

        e.replay = replay
        original_screen = classical.GridScreen.screen

        def screen(obj, *a, **kw):
            check()
            counts[phase + "_screens"] += 1
            x = original_screen(obj, *a, **kw)
            check()
            return x

        classical.GridScreen.screen = screen
        stop = "native_complete"
        phase_stats = []
        try:
            ev = e.all_work_events()
            r = e.replay(Scenario(cap), ev)
            audited(d, ev, r)
            # 这些是原有累计截止比例，绝非重新分配的算法参数：
            # 25%前初始修复、45%前经典接管、65%前后续多组修复，剩余删减/调时。
            # 函数提前返回不强制填满阶段，后续仍使用同一总时钟。
            pipeline = [
                ("multi_initial", 0.25),
                ("classical_joint", 0.45),
                ("multi_later", 0.65),
                ("delete_retime", 1.0),
            ]
            for phase, fraction in pipeline:
                phase_end = start + budget * fraction
                if time.perf_counter() >= phase_end:
                    phase_stats.append(dict(phase=phase, status="no_phase_time"))
                    continue
                t = time.perf_counter()
                status = "returned"
                try:
                    if phase == "multi_initial":
                        ans = initial.repair_initial(
                            e,
                            cap=cap,
                            deadline=phase_end,
                            beam_width=4,
                            max_depth=len(e.preferred),
                        )
                        if ans.replay is not None:
                            audited(d, ans.events, ans.replay)
                    elif best_ev is not None and phase == "classical_joint":
                        classical.search_joint(
                            e,
                            cap,
                            best_ev,
                            budget_sec=phase_end - time.perf_counter(),
                            wide=True,
                            max_repair_rounds=25,
                            screen_top_pairs=30,
                            screen_top_triples=10,
                            audit_improvements=True,
                            verbose=False,
                        )
                    elif best_ev is not None and phase == "multi_later":
                        extended.extend(e, cap, best_ev, phase_end, width=4, verbose=False)
                    elif best_ev is not None:
                        cleaner.cleanup(
                            e,
                            cap,
                            best_ev,
                            max(0.001, phase_end - time.perf_counter()),
                            run / "cleanup",
                            allow_retime=True,
                        )
                except Cutoff:
                    status = "phase_deadline"
                phase_stats.append(
                    dict(phase=phase, status=status, seconds=time.perf_counter() - t)
                )
            if time.perf_counter() >= end:
                stop = "deadline"
        except Cutoff:
            stop = "deadline"
        atomic(
            run / "worker_finished.json",
            dict(
                stop=stop,
                counts=dict(counts),
                phases=phase_stats,
                elapsed=time.perf_counter() - start,
            ),
        )
        pipe.send(("done", None))
    except BaseException:
        err = traceback.format_exc()
        atomic(run / "worker_error.json", dict(error=err))
        try:
            pipe.send(("error", err))
        except (OSError, EOFError):
            pass
    finally:
        if journal:
            journal.close()
        pipe.close()


def solve(cap, budget, out):
    """启动一次独立冷启动并做最终核验。
    输入cap、budget秒和全新out目录；返回summary字典。初始化后看门狗限时运行worker，筛选截止前提交的检查点，重新从零回放并独立验证，导出真实最佳。最终核验计时与搜索分开。
    """
    out = Path(out)
    begin = time.perf_counter()
    run = out / "search"
    run.mkdir()
    timing = bounded_case(cap, budget, run, worker_target=worker)
    atomic(out / "timing.json", timing)
    t = time.perf_counter()
    d = load_problem(ROOT / "data/current")
    traffic = load_raw_traffic(ROOT / "data/current")
    validation_loading = time.perf_counter() - t
    t = time.perf_counter()
    best = None
    events = []
    audit = None
    accepted = []
    for p in sorted((run / "checkpoints").glob("*/committed.json")):
        meta = json.loads(p.read_text(encoding="utf8"))
        if (
            meta["checked_seconds"] > budget
            or meta["published_seconds"] > budget
            or p.stat().st_mtime > timing["deadline_wall"]
        ):
            continue
        ev = read_events(p.parent / "schedule.csv")
        r = ReplayEngine(d, traffic).replay(Scenario(cap), ev)
        a = validate_trace(d, ev, r)
        if eligible(r, ev) and a["pass"]:
            accepted.append(dict(**meta, checkpoint=str(p.relative_to(out))))
            if best is None or r.duration_h > best.duration_h:
                best = r
                events = ev
                audit = a
    validation = time.perf_counter() - t
    t = time.perf_counter()
    events_csv(out / "schedule.csv", events)
    atomic(out / "anytime.json", accepted)
    if best:
        atomic(out / "replay_result.json", best.to_dict())
        atomic(out / "independent_audit.json", audit)
    row = dict(
        status="verified_feasible" if best else "not_feasible_found",
        task=1 if cap is None else 2,
        cap=cap,
        budget_seconds=budget,
        minutes=best.duration_h * 60 if best else None,
        highest_prb=(
            max(x["max_prb_percent"] for x in best.trace[:-1] or best.trace) if best else None
        ),
        terminal_prb=best.trace[-1]["max_prb_percent"] if best else None,
        termination=best.reason if best else None,
        max_unallocated_gb=max(x["unallocated_gb"] for x in best.trace) if best else None,
        independent_pass=bool(audit),
        search_wall_seconds=timing["actual_solve_seconds"],
        data_loading_seconds=timing["worker_initialization"]["data_load_seconds"],
        engine_initialization_seconds=timing["worker_initialization"][
            "engine_initialization_seconds"
        ],
        process_setup_seconds=timing["worker_setup_seconds"],
        final_validation_seconds=validation,
        validation_data_loading_seconds=validation_loading,
        export_seconds=time.perf_counter() - t,
        end_to_end_seconds=time.perf_counter() - begin,
        worker_error=timing["worker_error"],
        actions=len(events),
    )
    atomic(out / "summary.json", row)
    return row
