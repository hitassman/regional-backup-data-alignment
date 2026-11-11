"""运行基础设施：日程CSV读写、JSON原子落盘及子进程墙钟看门狗。输入路径/控制事件/预算秒；输出文件或计时记录。供main和solver调用，CSV保留原事件顺序以避免改变导出行为。"""

import os, json, csv, time, multiprocessing as mp
from pathlib import Path
from dataclasses import asdict
from event_replay import ControlEvent


def atomic(path, obj):
    """将JSON完整写入临时文件后原子替换目标。
    输入路径和可序列化对象；无返回值。先创建父目录，避免进程被看门狗终止时留下半个正式检查点。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")
    os.replace(tmp, path)


def events_csv(path, events):
    """按传入顺序原子写出五字段控制日程CSV。
    输入路径、ControlEvent序列；无返回值。不自动排序，以保持已有导出及相同时刻动作行为。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["minute", "action", "mode", "group", "rru"])
        w.writeheader()
        w.writerows(asdict(e) for e in events)
    os.replace(tmp, path)


def read_events(path):
    """读取五字段控制CSV。
    参数path为UTF-8-BOM兼容文件；返回ControlEvent列表，minute解析为整数。动作是否合法由正式回放器判断，不在这里放宽或修复。"""
    with Path(path).open(encoding="utf-8-sig") as f:
        return [
            ControlEvent(int(r["minute"]), r["action"], r["mode"], r["group"], r["rru"])
            for r in csv.DictReader(f)
        ]


def write_sorted_events(path, events, create_parents=False):
    """按分钟、组、RRU排序输出搜索模块的日程CSV。

    path是输出路径，events是控制事件，create_parents保留原调用方建目录行为。
    无返回值。与events_csv区别：此接口排序且直接写文件；后者保留传入顺序、
    使用原子提交，专供预算检查点。不能合并成改变写出顺序的单一接口。
    """
    path = Path(path)
    if create_parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["minute", "action", "mode", "group", "rru"])
        writer.writeheader()
        writer.writerows(
            asdict(e) for e in sorted(events, key=lambda e: (e.minute, e.group, e.rru))
        )


def bounded_case(cap, budget, run, worker_target=None, ready_timeout=90):
    """用独立进程执行真实墙钟预算。
    参数budget为搜索秒数，ready_timeout为初始化最大等待秒数；返回初始化/搜索时间及退出状态。等待ready后统一发出起点，截止即停止子进程；不把超时完成候选计为改善。
    """
    context = mp.get_context("spawn")
    go = context.Event()
    clock = context.Value("d", 0.0)
    parent, child = context.Pipe(False)
    p = context.Process(target=worker_target, args=(cap, budget, str(run), go, clock, child))
    setup = time.perf_counter()
    started = False
    done = False
    failure = None
    try:
        p.start()
        started = True
        child.close()
        while not parent.poll(0.02):
            if not p.is_alive():
                raise RuntimeError(f"worker died before ready: {p.exitcode}")
            if time.perf_counter() - setup >= ready_timeout:
                raise TimeoutError("worker ready timeout")
        kind, init = parent.recv()
        if kind != "ready":
            raise RuntimeError(str(init))
        setup_seconds = time.perf_counter() - setup
        start = time.perf_counter()
        wall_start = time.time()
        clock.value = start
        go.set()
        deadline = start + budget
        while time.perf_counter() < deadline:
            if parent.poll(min(0.02, max(0, deadline - time.perf_counter()))):
                kind, payload = parent.recv()
                if kind == "error":
                    failure = payload
                done = kind == "done"
                break
            if not p.is_alive():
                if parent.poll(0.1):
                    continue
                failure = f"worker exited unexpectedly: {p.exitcode}"
                break
        elapsed = time.perf_counter() - start
        return dict(
            actual_solve_seconds=elapsed,
            worker_setup_seconds=setup_seconds,
            worker_initialization=init,
            hard_deadline_hit=not done,
            worker_error=failure,
            start_perf=start,
            deadline_perf=deadline,
            start_wall=wall_start,
            deadline_wall=wall_start + budget,
            requested_seconds=budget,
        )
    finally:
        if started:
            if p.is_alive():
                p.terminate()
            p.join(timeout=5)
            if p.is_alive():
                p.kill()
                p.join(timeout=5)
        parent.close()
        try:
            child.close()
        except OSError:
            pass
