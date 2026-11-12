"""搜索诊断快照采集。CaptureEngine在正式回放器每个事件处复制设备状态；replay_states重建事件电量，返回回放结果与State列表。只观测，不改变回放逻辑。"""

from dataclasses import dataclass
from event_replay import ReplayEngine
from independent_validator import validate_trace
from rules import Scenario


@dataclass
class State:
    minute: float
    energy: dict
    groups: dict
    off: set
    alive: set
    outage: set
    snapshot: object


class CaptureEngine(ReplayEngine):
    def replay(self, *args, **kwargs):
        self.captured = []
        self._recording = True
        try:
            return super().replay(*args, **kwargs)
        finally:
            self._recording = False

    def _snapshot(self, groups, off, alive, outage):
        value = super()._snapshot(groups, off, alive, outage)
        if getattr(self, "_recording", False):
            self.captured.append((dict(groups), set(off), set(alive), set(outage), value))
        return value


def replay_states(engine, cap, events, horizon=None, independent=True, stop_minute=None):
    """采集真实事件及其完整状态。
    输入CaptureEngine、容量档、日程；返回ReplayResult和逐事件State。按上一个事件的kW和间隔小时积分kWh，耗尽源置零；校验覆盖、PRB、总功率和终点电量与正式回放一致。
    """
    result = engine.replay(Scenario(cap), events, horizon, stop_minute=stop_minute)
    if independent:
        validate_trace(engine.data, events, result, window_minutes=stop_minute)
    states = []
    energy = {s: max(0.0, p.initial_kwh) for s, p in engine.data.power_sources.items()}
    for i, (point, capture) in enumerate(zip(result.trace, engine.captured)):
        groups, off, alive, outage, snapshot = capture
        if states:
            dt = (point["time_min"] - states[-1].minute) / 60
            for s, p in states[-1].snapshot.power_by_source_kw.items():
                energy[s] = max(0.0, energy[s] - p * dt)
        for s in set(energy) - alive:
            energy[s] = 0.0
        state = State(point["time_min"], dict(energy), groups, off, alive, outage, snapshot)
        states.append(state)
        assert point["coverage_grids"] == snapshot.coverage_count
        assert abs(point["total_power_kw"] - sum(snapshot.power_by_source_kw.values())) < 1e-7
        assert abs(point["max_prb_percent"] - snapshot.max_prb_percent) < 1e-7
    assert len(states) == len(result.trace)
    for s, value in result.remaining_energy_kwh.items():
        assert abs(states[-1].energy[s] - value) < 2e-6, (s, states[-1].energy[s], value)
    return result, states
