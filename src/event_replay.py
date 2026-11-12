"""正式连续时间事件回放器。读取 ProblemData、固定 Grid 需求和整数分钟控制日程；按控制/耗尽事件推进，输出 ReplayResult（轨迹、电量、失效原因）。搜索调用它评价，独立验证器复核其结果。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite
from typing import Any, Iterable

from data_loader import WORK, SLEEP_DEEP, SLEEP_EXTREME, SLEEP_POWER_OFF, ProblemData
from traffic import RawTrafficDataset, allocate
from rules import Scenario, power_prb_fraction, raw_prb_percent, coverage_count_required

SLEEP_MODE = {SLEEP_POWER_OFF: "方式1", SLEEP_EXTREME: "方式2", SLEEP_DEEP: "方式3"}
_MODE_SLEEP = {v: k for k, v in SLEEP_MODE.items()}
EPS_MIN = 1e-8
EPS_KWH = 1e-10


@dataclass(frozen=True)
class ControlEvent:
    """All control actions must occur at an *integer* minute boundary."""

    minute: int
    action: str  # 开启 / 关闭
    mode: str  # 方式1 / 方式2 / 方式3 / 方式4
    group: str
    rru: str = ""


@dataclass
class Snapshot:
    coverage_count: int
    required_coverage: int
    total_grids: int
    covered_ratio: float
    unallocated_gb: float
    served_gb: float
    max_prb_percent: float
    max_prb_cell: str
    prb_by_cell: dict[str, float]
    power_by_source_kw: dict[str, float]
    working_sources: int


@dataclass
class ReplayResult:
    scenario_id: str
    status: str
    duration_h: float
    horizon_h: float
    reason: str
    initial_traffic_gb: float
    remaining_energy_kwh: dict[str, float]
    depletion_events: list[dict[str, Any]]
    trace: list[dict[str, Any]]
    events_applied: int
    scope: str = "V2 internal-only 173 RRU; clipped power; at least6 working sources"

    def to_dict(self):
        return asdict(self)


class ReplayEngine:
    def __init__(self, data: ProblemData, traffic: RawTrafficDataset):
        self.data = data
        self.traffic = traffic
        self.rrus = data.unique_rru_rows()
        self.rrus_by_group = data.rrus_by_group()
        self.groups = data.groups
        self.group_source = data.group_source()
        self.preferred = data.preferred_sleep_mode_by_group()
        self.cell_rru = data.cell_to_rru()
        self.cells_by_rru = data.cells_by_rru()
        self.external = set(data.external_cells)
        self.all_source = set(data.power_sources)
        self.rru_source = {r: row.source for r, row in self.rrus.items()}
        self.model = data.rru_power_models
        self.coefficients = data.prb_coefficients
        self._check_input()

    def _check_input(self):
        if (
            self.external
            or self.data.external_outages
            or self.traffic.external_cells
            or self.traffic.original_external_gb
        ):
            raise ValueError("V2 forbids all external service, outage and load contributions")
        if set(self.data.decision_cells) != set(self.traffic.decision_cells):
            raise ValueError("Decision cells differ between Table 1/3 and demand oracle")
        if self.external != set(self.traffic.external_cells):
            raise ValueError("External cells differ between Table 1/3 and demand oracle")
        if set(self.data.internal_non_base_cells) != set(self.traffic.nonbase_cells):
            raise ValueError("Non-base cell sets differ between Table 1/3 and demand oracle")
        if self.data.uncontrolled_power_by_source or self.data.uncontrolled_cell_power_by_rru:
            raise ValueError("P1 baseline strictly excludes overlay. Use data_no_overlay")
        if set(self.cells_by_rru) != set(self.model):
            raise ValueError("Table 6 RRU model is incomplete")
        for r, cells in self.cells_by_rru.items():
            m = self.model[r]
            if set(cells) != set(m.slope_cells) or len(cells) != len(m.prb_slopes):
                raise ValueError(f"Incomplete Table6 PRB slope mapping for RRU {r}")
        if set(self.data.decision_cells) != set(self.coefficients):
            raise ValueError("Table 5 coefficients do not match decision cells")
        if not self.data.power_sources:
            raise ValueError("No power sources")
        if len(self.traffic.profiles) != len(self.data.grid_ids):
            raise ValueError("Grid population mismatch")
        if (
            abs(
                self.traffic.original_total_gb
                - sum(p.demand_gb for p in self.traffic.profiles.values())
            )
            > 1e-7
        ):
            raise ValueError("Business volume not conserved in raw traffic loader")

    def all_work_events(self):
        return [
            ControlEvent(0, "开启", SLEEP_MODE[mode], g)
            for g, mode in self.preferred.items()
            if mode is not None
        ]

    def _validate_events(self, events: list[ControlEvent], horizon_min: float):
        """检查整数分钟、动作能力、重复唤醒和同刻冲突；非法时抛ValueError。

        events是完整控制序列，horizon_min在V2为无穷。不在这里猜测失效后的
        执行状态；电源是否仍存活由replay在真正执行该事件时判断。
        """
        seen = set()
        opened = set()
        rrugroup = {r: row.group for r, row in self.rrus.items()}
        for e in events:
            if (
                not isinstance(e.minute, int)
                or e.minute < 0
                or e.minute > horizon_min + EPS_MIN
            ):
                raise ValueError(f"Invalid control minute: {e}")
            if e.action not in ("开启", "关闭") or e.mode not in (
                "方式1",
                "方式2",
                "方式3",
                "方式4",
            ):
                raise ValueError(f"Invalid control action: {e}")
            if e.group not in self.preferred:
                raise ValueError(f"Unknown group: {e}")
            key = (e.minute, e.rru if e.mode == "方式4" else e.group, e.mode == "方式4")
            if key in seen:
                raise ValueError(f"Duplicate or conflicting control at minute {e.minute}: {e}")
            seen.add(key)
            if e.mode == "方式4":
                if e.rru not in self.rrus or rrugroup[e.rru] != e.group:
                    raise ValueError(f"RRU/group mismatch: {e}")
                if self.rrus[e.rru].carrier_shutdown <= 0:
                    raise ValueError(f"Unsupported mode-4: {e}")
            else:
                if (
                    e.rru
                    or e.action != "开启"
                    or self.preferred[e.group] != _MODE_SLEEP[e.mode]
                ):
                    raise ValueError(f"Illegal group wake event: {e}")
                if e.group in opened:
                    raise ValueError(f"Group wake repeated: {e.group}")
                opened.add(e.group)

    def _snapshot(self, group_states, off_rrus, alive, outage) -> Snapshot:
        """由完整在线集合计算一次状态，不读取上一时刻的业务分配。

        输入组状态、方式4关闭RRU集合、仍有电量电源集合；outage在V2必须为空。
        返回Snapshot：覆盖、业务、原始PRB、逐源kW及实际工作电源数。
        电量与时间推进由replay负责，此函数只计算恒定状态。
        """
        active_rrus = {
            r
            for r, row in self.rrus.items()
            if row.source in alive and group_states[row.group] == WORK and r not in off_rrus
        }
        active_cells = {c for c, r in self.cell_rru.items() if r in active_rrus} | (
            self.external - outage
        )
        allocation = allocate(self.traffic, active_cells)
        p_by_cell = {}
        for cell in self.data.decision_cells:
            if cell not in active_cells:
                continue
            coeff = self.coefficients[cell]
            p_by_cell[cell] = max(
                0.0,
                raw_prb_percent(
                    allocation.cell_traffic_gb.get(cell, 0.0), coeff.slope, coeff.intercept
                ),
            )
        # 静态功耗按仍有电量的电源计入；“有耗电”不等于“实际工作电源”。
        # 后者必须至少带一台WORK且未被方式4关闭的RRU，在返回值处单独计数。
        power = {
            s: (self.data.power_sources[s].static_kw if s in alive else 0.0)
            for s in self.all_source
        }
        for r, row in self.rrus.items():
            if row.source not in alive:
                continue
            model = self.model[r]
            state = group_states[row.group]
            if state == WORK and r in off_rrus:
                p = model.carrier_off_kw
            elif state == WORK:
                p = model.intercept_kw + sum(
                    slope * power_prb_fraction(p_by_cell[cell])
                    for cell, slope in zip(model.slope_cells, model.prb_slopes)
                )
            elif state == SLEEP_POWER_OFF:
                p = model.power_off_kw
            elif state == SLEEP_EXTREME:
                p = model.extreme_sleep_kw
            elif state == SLEEP_DEEP:
                p = model.deep_sleep_kw
            else:
                raise ValueError(f"Unknown group state: {state}")
            if not isfinite(p) or p < -1e-9:
                raise ValueError(f"Invalid RRU power {r}={p}")
            power[row.source] += max(0.0, p)
        if any(not isfinite(v) or v < 0 for v in power.values()):
            raise ValueError("Invalid source power")
        maxcell, maxp = max(p_by_cell.items(), key=lambda pair: pair[1], default=("", 0.0))
        required = coverage_count_required(allocation.total_grid_count)
        return Snapshot(
            coverage_count=allocation.covered_grid_count,
            required_coverage=required,
            total_grids=allocation.total_grid_count,
            covered_ratio=allocation.covered_grid_count / allocation.total_grid_count,
            unallocated_gb=allocation.unallocated_gb,
            served_gb=sum(allocation.cell_traffic_gb.values()),
            max_prb_percent=maxp,
            max_prb_cell=maxcell,
            prb_by_cell=p_by_cell,
            power_by_source_kw=power,
            working_sources=len({self.rru_source[r] for r in active_rrus}),
        )

    @staticmethod
    def _failure(snapshot: Snapshot, cap: int) -> str | None:
        """按既有优先级返回首个失效原因；None表示本事件状态有效。

        检查覆盖、可选容量上限、六工作电源；未承载业务仅记录，不新增硬约束。
        多项同时失败时仍沿用此顺序，便于前后轨迹一致。
        """
        if snapshot.coverage_count < snapshot.required_coverage:
            return "coverage_below_85pct"
        if cap is not None and snapshot.max_prb_percent > cap + 1e-8:
            return "prb_cap_exceeded"
        if snapshot.working_sources < 6:
            return "working_sources_below_6"
        return None

    def replay(
        self,
        scenario: Scenario,
        events: Iterable[ControlEvent],
        horizon_h: float | None = None,
        trace: bool = True,
        *, stop_minute: float | None = None,
    ) -> ReplayResult:
        """从0分钟精确推进到首次失效，返回完整事件轨迹与耗尽记录。

        scenario给出容量档，events为整数分钟ControlEvent；保留的horizon_h参数
        不生效（V2无人工时长上限），trace控制是否记录逐事件字典。
        每轮先处理同刻控制，再重分配/计功耗/判约束；按最早控制或E/P耗尽推进，
        耗尽可落在非整数分钟。多个源同时耗尽时一并移除，再立即判六源约束。
        非法动作抛ValueError；正常终止的最后一个快照是失效状态。
        """
        # Legacy positional horizon arguments are ignored: V2 has no artificial time ceiling.
        # Only task3's explicit evaluation window can impose an endpoint.
        if stop_minute is not None and (not isfinite(stop_minute) or stop_minute <= 0):
            raise ValueError("Invalid explicit replay window")
        horizon_h = None if stop_minute is None else stop_minute/60
        cap = scenario.prb_cap_percent
        horizon_min = float("inf") if stop_minute is None else stop_minute
        events = sorted(events, key=lambda e: (e.minute, e.mode, e.group, e.rru))
        self._validate_events(events, horizon_min)
        event_by_min: dict[float, list[ControlEvent]] = {}
        for e in events:
            event_by_min.setdefault(float(e.minute), []).append(e)
        outage_by_min: dict[float, set[str]] = {}
        for o in self.data.external_outages:
            minute = round(o.time_h * 60, 10)
            if minute <= horizon_min + EPS_MIN:
                outage_by_min.setdefault(minute, set()).add(o.cell)
        timepoints = sorted(set(event_by_min) | set(outage_by_min))
        t = 0.0
        idx = 0
        source_energy = {s: ps.initial_kwh for s, ps in self.data.power_sources.items()}
        alive = {s for s, energy in source_energy.items() if energy > EPS_KWH}
        source_energy = {
            s: (max(0.0, e) if s in alive else 0.0) for s, e in source_energy.items()
        }
        sleep = self.preferred
        group_states = {g: (sleep[g] if sleep[g] is not None else WORK) for g in self.groups}
        carrier_off: set[str] = set()
        external_off: set[str] = set()
        depletions = []
        timeline = []
        applied = 0
        # Iterate only actual changes (control, external outage or depletion).
        # Minutes with no controls have identical power/coverage and are integrated exactly.
        guard = 0
        while t < horizon_min + EPS_MIN:
            guard += 1
            if guard > 50000:
                raise RuntimeError("event replay did not make progress")
            # An energy event at t has already removed its depleted source.
            for cell in outage_by_min.get(round(t, 10), ()):
                external_off.add(cell)
            actions = event_by_min.get(round(t, 10), [])
            # apply group wakes first so simultaneous mode4 commands are meaningful
            for e in actions:
                if e.mode == "方式4":
                    continue
                source = self.group_source[e.group]
                if source not in alive:
                    raise ValueError(f"Group wake after source death: {e}")
                if group_states[e.group] == WORK:
                    raise ValueError(f"Group already awake: {e}")
                group_states[e.group] = WORK
                applied += 1
            for e in actions:
                if e.mode != "方式4":
                    continue
                source = self.rru_source[e.rru]
                if source not in alive:
                    raise ValueError(f"Mode4 after source death: {e}")
                if group_states[e.group] != WORK:
                    raise ValueError(f"Mode4 while group sleeping: {e}")
                if e.action == "关闭":
                    if e.rru in carrier_off:
                        raise ValueError(f"Mode4 already off: {e}")
                    carrier_off.add(e.rru)
                else:
                    if e.rru not in carrier_off:
                        raise ValueError(f"Mode4 already on: {e}")
                    carrier_off.remove(e.rru)
                applied += 1
            snapshot = self._snapshot(group_states, carrier_off, alive, external_off)
            why = self._failure(snapshot, cap)
            entry = {
                "time_min": round(t, 10),
                "time_h": round(t / 60, 10),
                "event_kind": (
                    "control+external"
                    if actions and round(t, 10) in outage_by_min
                    else (
                        "control"
                        if actions
                        else (
                            "external"
                            if round(t, 10) in outage_by_min
                            else (
                                "depletion"
                                if depletions and abs(depletions[-1]["time_min"] - t) < EPS_MIN
                                else "initial" if t == 0 else "horizon"
                            )
                        )
                    )
                ),
                "alive_sources": len(alive),
                "working_sources": snapshot.working_sources,
                "coverage_grids": snapshot.coverage_count,
                "coverage_ratio": snapshot.covered_ratio,
                "required_grids": snapshot.required_coverage,
                "max_prb_percent": round(snapshot.max_prb_percent, 9),
                "max_prb_cell": snapshot.max_prb_cell,
                "violating_prb_cells": (
                    sum(p > cap + 1e-8 for p in snapshot.prb_by_cell.values())
                    if cap is not None
                    else 0
                ),
                "unallocated_gb": round(snapshot.unallocated_gb, 10),
                "served_gb": round(snapshot.served_gb, 10),
                "total_power_kw": round(sum(snapshot.power_by_source_kw.values()), 10),
                "power_by_source_kw": dict(snapshot.power_by_source_kw),
                "energy_kwh": dict(source_energy),
                "valid": why is None,
                "failed_reason": why,
            }
            if trace:
                timeline.append(entry)
            if why is not None:
                return ReplayResult(
                    scenario.scenario_id,
                    "terminated",
                    round(t / 60, 12),
                    horizon_h,
                    why,
                    self.traffic.original_total_gb,
                    source_energy,
                    depletions,
                    timeline,
                    applied,
                )
            if t >= horizon_min - EPS_MIN:
                return ReplayResult(
                    scenario.scenario_id,
                    "window_completed",
                    horizon_h,
                    horizon_h,
                    "fixed_window_complete",
                    self.traffic.original_total_gb,
                    source_energy,
                    depletions,
                    timeline,
                    applied,
                )
            # next deterministic control/outage/horizon event
            future = [q for q in timepoints if q > t + EPS_MIN]
            next_external = future[0] if future else float(horizon_min)
            # 当前设备集合不变时功率恒定，因此E(kWh)/P(kW)×60得到精确剩余分钟。
            # 与下一主动事件取最小值，不能按整数分钟扣电，否则会错过六源失效瞬间。
            dep_candidates = {
                s: source_energy[s] / p * 60
                for s, p in snapshot.power_by_source_kw.items()
                if s in alive and p > 0
            }
            smallest_dep = min(dep_candidates.values(), default=float("inf"))
            duration = min(next_external - t, smallest_dep)
            if duration < -EPS_MIN:
                raise RuntimeError("Time would reverse")
            if duration <= EPS_MIN:
                # zero-energy battery at event instant, remove immediately
                depleted = {s for s, mins in dep_candidates.items() if mins <= EPS_MIN}
                if not depleted:
                    raise RuntimeError("Nonprogressing event")
            else:
                for s in alive:
                    source_energy[s] = max(
                        0.0, source_energy[s] - snapshot.power_by_source_kw[s] * duration / 60
                    )
                depleted = {
                    s for s, mins in dep_candidates.items() if mins <= duration + EPS_MIN
                }
                t = round(t + duration, 10)
            if depleted:
                for s in sorted(depleted):
                    alive.remove(s)
                    source_energy[s] = 0.0
                    depletions.append(
                        {"source": s, "time_min": round(t, 10), "time_h": round(t / 60, 12)}
                    )
                carrier_off = {r for r in carrier_off if self.rru_source[r] in alive}
                # Group settings are retained but source death permanently masks them.
            else:
                # align exact event time, before applying change
                t = round(next_external, 10)
        raise RuntimeError("Unexpected replay termination")
