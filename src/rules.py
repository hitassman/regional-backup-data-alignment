"""V2 单位和约束定义：任务1无容量上限，任务2为200/250/300%；功耗PRB截断、覆盖85%、六工作电源。输入标量，输出规则计算值；回放和验证使用或独立复算这些规则。"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, isfinite
from typing import Iterable

PRB_CAPS = (None, 200, 250, 300)
COVERAGE_RATIO = 0.85
RSRP_DBM = -100.0
MIN_WORKING_SOURCES = 6
DECISION_STEP_MIN = 1


@dataclass(frozen=True, slots=True)
class Scenario:
    prb_cap_percent: int
    power_prb_mode: str = "clipped"

    def __post_init__(self):
        if self.prb_cap_percent not in PRB_CAPS:
            raise ValueError(f"Not one of the five PRB caps: {self.prb_cap_percent}")
        if self.power_prb_mode != "clipped":
            raise ValueError("V2 requires clipped PRB for power")

    @property
    def scenario_id(self):
        return f"v2_{self.prb_cap_percent if self.prb_cap_percent is not None else 'none'}"


def cases():
    return tuple(Scenario(x) for x in PRB_CAPS)


def raw_prb_percent(traffic_gb: float, slope: float, intercept: float) -> float:
    """按Table5仿射关系计算原始PRB。
    参数traffic_gb单位GB，slope/intercept来自正式系数；返回百分数。只拒绝非有限值，不在此上限截断，保证容量判断仍看到真实负载。"""
    value = slope * traffic_gb + intercept
    if not isfinite(value):
        raise ValueError("Nonfinite PRB input")
    return value


def effective_prb_percent(raw_prb: float) -> float:
    """Raw capacity PRB is nonnegative and is not upper-clipped."""
    if not isfinite(raw_prb):
        raise ValueError("Nonfinite PRB")
    return max(0.0, raw_prb)


def power_prb_fraction(raw_prb: float) -> float:
    """计算功耗使用的PRB比例。
    参数raw_prb单位%；返回[0,1]。先限制非负再截断100%，与200/250/300%的容量硬约束独立；超过100%的负载不会继续增加本项动态功耗。"""
    return min(100.0, effective_prb_percent(raw_prb)) / 100.0


def meets_prb_cap(raw_prb: float, cap_percent: int, tolerance: float = 1e-9) -> bool:
    if cap_percent not in PRB_CAPS:
        raise ValueError("Invalid cap")
    return cap_percent is None or effective_prb_percent(raw_prb) <= cap_percent + tolerance


def rru_work_power_kw(
    intercept_kw: float, cell_slopes_and_prbs: Iterable[tuple[float, float]]
) -> float:
    """Per-RRU intercept is charged ONCE; each cell slope multiplies true PRB/100."""
    return intercept_kw + sum(
        slope_kw * power_prb_fraction(prb) for slope_kw, prb in cell_slopes_and_prbs
    )


def coverage_count_required(total_grids: int, ratio: float = COVERAGE_RATIO) -> int:
    if total_grids <= 0 or not 0 <= ratio <= 1:
        raise ValueError("Invalid grid count or coverage ratio")
    return ceil(total_grids * ratio - 1e-12)


def energy_after_interval(energy_kwh: float, power_kw: float, duration_h: float) -> float:
    if power_kw < 0 or duration_h < 0:
        raise ValueError("Power and duration must be nonnegative")
    return energy_kwh - power_kw * duration_h


def exact_depletion_dt_h(energy_kwh: float, power_kw: float) -> float:
    """求恒功率区间的精确耗尽间隔。
    输入电量kWh、功率kW，返回小时E/P；功率零返回无穷，负功率拒绝。自然耗尽不取整到控制分钟。"""
    if power_kw < 0:
        raise ValueError("Negative power")
    return max(0.0, energy_kwh) / power_kw if power_kw > 0 else float("inf")
