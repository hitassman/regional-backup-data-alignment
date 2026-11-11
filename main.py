"""统一命令行入口：读取任务和路径、校验正式五表哈希，再调用求解、回放、独立验证或离线页面生成。输入为命令行参数，结果写入独立 outputs 子目录；所有路径以本文件为基准。"""

from pathlib import Path
import argparse, hashlib, json, os, sys, uuid

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "src"))
os.environ.update(
    PYTHONDONTWRITEBYTECODE="1",
    PYTHONHASHSEED="0",
    OMP_NUM_THREADS="1",
    OPENBLAS_NUM_THREADS="1",
    MKL_NUM_THREADS="1",
    NUMEXPR_NUM_THREADS="1",
)


def resources():
    """读取唯一正式数据目录。
    返回：(ProblemData, RawTrafficDataset)。不根据工作目录或旧工程寻找数据。"""
    from data_loader import load_problem
    from traffic import load_raw_traffic

    return load_problem(ROOT / "data/current"), load_raw_traffic(ROOT / "data/current")


def parse_arguments():
    """读取并检查任务参数，返回解析器与参数对象。

    任务1不能指定容量档，任务2必须指定；预算以秒计，必须为正。
    此处只检查用户输入，不读取业务数据或进行搜索。
    """
    p = argparse.ArgumentParser(
        description="RegionalBackupOptimizer V2: internal-only, clipped power, six working sources, no time ceiling"
    )
    sub = p.add_subparsers(dest="command", required=True)
    for name in ["solve", "replay", "verify", "viewer"]:
        q = sub.add_parser(name)
        q.add_argument("--task", type=int, choices=[1, 2], required=True)
        q.add_argument("--cap", type=int, choices=[200, 250, 300])
        q.add_argument("--out", type=Path)
        if name == "solve":
            q.add_argument("--budget", type=float, default=10)
        else:
            q.add_argument("--schedule", type=Path, required=True)
    args = p.parse_args()
    if (args.task == 1 and args.cap is not None) or (args.task == 2 and args.cap is None):
        p.error("Task1 has no capacity cap; task2 requires --cap")
    if args.command == "solve" and args.budget <= 0:
        p.error("Budget must be positive")
    return p, args


def check_data_hashes():
    """将正式五表逐一与manifest中的SHA-256比较；不符立即停止。

    无参数和返回值。只读取本工程data/current，防止误读旧数据。
    """
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf8"))
    for name, h in manifest["data_sha256"].items():
        if hashlib.sha256((ROOT / "data/current" / name).read_bytes()).hexdigest() != h:
            raise RuntimeError("V2 data modified: " + name)


def replay_and_verify(args, out):
    """从零回放并独立核验日程，返回摘要字典。

    args包含容量档、日程路径和命令，out是新输出目录。
    保存完整轨迹和审计；viewer命令额外生成离线页面。
    终止事件允许失效，但此前必须连续有效且所有动作执行才标记可行。
    """
    from event_replay import ReplayEngine
    from independent_validator import validate_trace
    from rules import Scenario
    from runtime_utils import read_events, atomic
    from solver import eligible

    data, traffic = resources()
    events = read_events(args.schedule.resolve())
    replay = ReplayEngine(data, traffic).replay(Scenario(args.cap), events)
    audit = validate_trace(data, events, replay)
    atomic(out / "replay_result.json", replay.to_dict())
    atomic(out / "independent_audit.json", audit)
    result = dict(
        status=(
            "verified_feasible"
            if eligible(replay, events) and audit["pass"]
            else "not_feasible_found"
        ),
        minutes=replay.duration_h * 60,
        termination=replay.reason,
        max_unallocated_gb=max(x["unallocated_gb"] for x in replay.trace),
        independent_pass=audit["pass"],
    )
    if args.command == "viewer":
        from viewer import export

        export(data, traffic, events, args.cap, args.schedule.resolve(), out / "replay.html")
    atomic(out / "summary.json", result)
    return result


def main():
    """依次解析参数、校验数据、创建输出、执行工作流并打印摘要。

    输入为命令行参数；返回可行结果0，否则2。搜索与回放共用同一模型。
    """
    p, args = parse_arguments()
    check_data_hashes()
    out = (
        args.out.resolve()
        if args.out
        else ROOT
        / "outputs"
        / f"{args.command}_task{args.task}_{args.cap}_{uuid.uuid4().hex[:8]}"
    )
    if out.is_relative_to(ROOT / "data") or out.is_relative_to(ROOT / "src"):
        p.error("Output cannot overwrite data/source")
    out.mkdir(parents=True, exist_ok=False)
    if args.command == "solve":
        from solver import solve

        result = solve(args.cap, args.budget, out)
    else:
        result = replay_and_verify(args, out)
    print(json.dumps(dict(**result, output=str(out)), ensure_ascii=False, indent=2))
    return 0 if result["status"] == "verified_feasible" else 2


if __name__ == "__main__":
    raise SystemExit(main())
