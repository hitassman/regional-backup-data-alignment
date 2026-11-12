from pathlib import Path
from bisect import bisect_right
import json, os, re, shutil, subprocess, sys, tempfile, time

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "src"))


def main():
    """执行本文件定义的页面/独立复制验收，输出真实检查记录；不运行长预算实验。"""
    proof = ROOT / "outputs/tests"
    proof.mkdir(parents=True, exist_ok=True)
    from data_loader import load_problem
    from traffic import load_raw_traffic
    from search.state import CaptureEngine, replay_states
    from runtime_utils import read_events
    from viewer import export

    d = load_problem(ROOT / "data/current")
    t = load_raw_traffic(ROOT / "data/current")
    schedule = ROOT / "outputs/integrity_20261112/task1/schedule.csv"
    ev = read_events(schedule)
    html = proof / "v2_replay.html"
    p = export(d, t, ev, None, schedule, html)
    r, states = replay_states(CaptureEngine(d, t), None, ev, independent=True)
    assert (len(p["hardware"]), len(p["powers"]), len(p["grids"]), len(p["cells"])) == (
        173,
        25,
        731,
        202,
    )
    assert abs(p["meta"]["total_initial_traffic_gb"] - t.original_total_gb) < 1e-8
    stamps = [s.minute for s in states]
    energy_error = power_error = prb_error = 0.0
    for f in p["frames"]:
        state = states[max(0, bisect_right(stamps, f["t"] + 1e-8) - 1)]
        for i, source in enumerate(p["powers"]):
            expected = max(
                0,
                state.energy[source]
                - state.snapshot.power_by_source_kw[source] * (f["t"] - state.minute) / 60,
            )
            energy_error = max(energy_error, abs(expected - f["energy"][i]))
            power_error = max(
                power_error, abs(state.snapshot.power_by_source_kw[source] - f["rates"][i])
            )
        prb_error = max(
            prb_error,
            abs(
                p["prb_metrics"][f["flow"]]["max_raw_percent"] - state.snapshot.max_prb_percent
            ),
        )
    assert energy_error < 1e-7 and power_error < 1e-9 and prb_error < 1e-8
    view = dict(
        pass_=True,
        frames=len(p["frames"]),
        events=len(p["exact_events"]),
        traffic_gb=t.original_total_gb,
        energy_error_kwh=energy_error,
        power_error_kw=power_error,
        prb_error=prb_error,
    )
    (proof / "viewer_payload.json").write_text(json.dumps(view, indent=2), encoding="utf8")
    base = Path(tempfile.mkdtemp(prefix="RegionalBackupOptimizer_V2_acceptance_")).resolve()
    copy = base / "app"
    copy.mkdir()
    report = dict(directory=str(base), commands=[])
    try:
        for folder in ["src", "data"]:
            shutil.copytree(
                ROOT / folder,
                copy / folder,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        for name in ["main.py", "manifest.json"]:
            shutil.copy2(ROOT / name, copy / name)
        shutil.copy2(schedule, copy / "task1.csv")
        shutil.copy2(ROOT / "outputs/integrity_20261112/task2_200/schedule.csv", copy / "task2.csv")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("PYTHONPATH", None)
        jobs = [
            (
                "verify",
                [
                    "verify",
                    "--task",
                    "2",
                    "--cap",
                    "200",
                    "--schedule",
                    str(copy / "task2.csv"),
                ],
            ),
            ("viewer", ["viewer", "--task", "1", "--schedule", str(copy / "task1.csv")]),
            # 完整独立核验也在搜索预算内；2秒可能合法地无检查点。
            # 保留“必须可行”的断言，用10秒短冒烟验证复制后的求解闭环。
            ("worker", ["solve", "--task", "2", "--cap", "300", "--budget", "10"]),
        ]
        for name, args in jobs:
            cmd = [
                sys.executable,
                "-I",
                "-B",
                str(copy / "main.py"),
                *args,
                "--out",
                str(copy / name),
            ]
            x = subprocess.run(
                cmd,
                cwd=base,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf8",
                errors="replace",
                timeout=90,
            )
            report["commands"].append(
                dict(command=cmd, exit_code=x.returncode, stdout=x.stdout, stderr=x.stderr)
            )
            assert x.returncode == 0, (name, x.stderr)
        report["pass"] = True
        report["no_parent_data_read"] = (
            "Isolated copy contains only new five tables; PYTHONPATH removed and -I used"
        )
    finally:
        assert (
            base.parent == Path(tempfile.gettempdir()).resolve()
            and base.name.startswith("RegionalBackupOptimizer_V2_acceptance_")
            and not base.is_symlink()
        )
        shutil.rmtree(base)
        report["own_temporary_copy_removed"] = True
        (proof / "portability.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
        )
    print("Viewer parity and physical isolated copy passed")


if __name__ == "__main__":
    main()
