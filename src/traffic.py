"""V2 固定 Grid 需求与动态业务分配。读取Table1真实GB和Table3采样/RSRP，完成一次非基础业务迁移并冻结权重；allocate 从当前在线集合独立重算小区 GB。供精确回放与可视化使用。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import fsum, isfinite
from pathlib import Path
import csv


def _rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle)


@dataclass(frozen=True)
class GridProfile:
    demand_gb: float
    # Frozen normalized *post-initialization-migration* weights (active subset renormalizes)
    frozen_weight: dict[str, float]
    rsrp_by_cell: dict[str, float]
    nonbase_gb: float


@dataclass(frozen=True)
class RawTrafficDataset:
    profiles: dict[str, GridProfile]
    decision_cells: frozenset[str]
    nonbase_cells: frozenset[str]
    external_cells: frozenset[str]
    original_total_gb: float
    original_nonbase_gb: float
    original_internal_base_gb: float
    original_external_gb: float
    record_count: int

    @property
    def base_cells(self) -> frozenset[str]:
        return self.decision_cells | self.external_cells


@dataclass(frozen=True)
class Allocation:
    cell_traffic_gb: dict[str, float]
    unallocated_gb: float
    covered_grid_count: int
    total_grid_count: int


def load_raw_traffic(root: Path | str) -> RawTrafficDataset:
    """构造固定Grid需求和迁移后权重。
    参数root：V2五表目录；返回RawTrafficDataset，业务单位GB。汇总每Grid基础/非基础业务，基础小区按原分布承接一次非基础业务；接收权重全零时仅由RSRP严格>-100的最强者承接，并列均分。Table3原始采样不是需求。
    """
    root = Path(root)
    internal = list(_rows(root / "table_1_new_opt.csv"))
    external = []
    decision = {r["基础覆盖区域"] for r in internal if r["是否基础层小区"] == "1"}
    nonbase = {r["基础覆盖区域"] for r in internal if r["是否基础层小区"] != "1"}
    ext = {r["基础覆盖区域"] for r in external if r["是否基础层小区"] == "1"}
    if decision & nonbase or decision & ext or nonbase & ext:
        raise ValueError("Overlapping cell roles in Table 1")
    all_cells = decision | nonbase | ext

    by_grid: dict[str, dict[str, tuple[float, float]]] = defaultdict(dict)
    classes = {"internal_base": [], "internal_nonbase": [], "external": []}
    rows = 0
    for row in _rows(root / "table_3.csv"):
        rows += 1
        grid = f'{row["GridX"]},{row["GridY"]}'
        cell = row["基础覆盖区域"]
        if cell not in all_cells:
            raise ValueError(f"Table 3 cell {cell} is not present in Table 1")
        if cell in by_grid[grid]:
            raise ValueError(f"Duplicate Table 3 Grid-cell pair {grid},{cell}")
        demand = float(row["基础覆盖区域数据量"])
        rsrp = float(row["基础覆盖区域信号强度"])
        if not isfinite(demand) or demand < 0 or not isfinite(rsrp):
            raise ValueError(f"Invalid traffic/RSRP at {grid},{cell}")
        by_grid[grid][cell] = (demand, rsrp)
        category = (
            "internal_base"
            if cell in decision
            else "internal_nonbase" if cell in nonbase else "external"
        )
        classes[category].append(demand)

    # Table3 is sampling only: distribute each Table1 Q over its existing associations.
    true_q = {row["基础覆盖区域"]: float(row["avg_traffic_gb"]) for row in internal}
    sample_sum = {c: fsum(v[c][0] for v in by_grid.values() if c in v) for c in all_cells}
    counts = {c: sum(c in v for v in by_grid.values()) for c in all_cells}
    profiles = {}
    for grid, values in by_grid.items():
        q = {c: true_q[c] * (v[0]/sample_sum[c] if sample_sum[c]>0 else 1/counts[c]) for c,v in values.items()}
        total = fsum(q.values())
        receivers = {c:q[c] for c in q if c in decision}
        nonbase_gb = fsum(q[c] for c in q if c in nonbase)
        denominator = fsum(receivers.values())
        if denominator > 0:
            weights = {c:v/denominator for c,v in receivers.items()}
        else:
            strong = [c for c in receivers if values[c][1] > -100]
            best = max((values[c][1] for c in strong), default=None)
            winners = [c for c in strong if values[c][1]==best]
            weights = {c:(1/len(winners) if c in winners else 0.) for c in receivers}
        profiles[grid] = GridProfile(total, weights, {c:values[c][1] for c in receivers}, nonbase_gb)
    classes = {"internal_base":[true_q[c] for c in decision], "internal_nonbase":[true_q[c] for c in nonbase], "external":[]}

    return RawTrafficDataset(
        profiles=profiles,
        decision_cells=frozenset(decision),
        nonbase_cells=frozenset(nonbase),
        external_cells=frozenset(ext),
        original_total_gb=fsum(x for vals in classes.values() for x in vals),
        original_nonbase_gb=fsum(classes["internal_nonbase"]),
        original_internal_base_gb=fsum(classes["internal_base"]),
        original_external_gb=fsum(classes["external"]),
        record_count=rows,
    )


def allocate(
    dataset: RawTrafficDataset,
    active_cells: set[str] | frozenset[str],
    rsrp_threshold: float = -100.0,
) -> Allocation:
    """由当前在线集合重算全部Grid业务。
    参数dataset：固定需求与权重；active_cells：当前可服务基础小区；rsrp_threshold：dBm覆盖门槛。返回Allocation（小区GB、未承载GB、覆盖数）。每Grid在线正权重重新归一化，全零则严格门槛内最强RSRP承接，无接收者记为未承载；不依赖上一时刻，故开关顺序不影响相同在线集合。
    """
    unknown = set(active_cells) - dataset.base_cells
    if unknown:
        raise ValueError(f"Unknown / nonbase active service cell(s): {sorted(unknown)[:5]}")
    contributions: dict[str, list[float]] = defaultdict(list)
    unallocated = []
    covered = 0
    for profile in dataset.profiles.values():
        online = [c for c in profile.frozen_weight if c in active_cells]
        if any(profile.rsrp_by_cell[c] >= rsrp_threshold for c in online):
            covered += 1
        if not online:
            unallocated.append(profile.demand_gb)
            continue
        weight_sum = fsum(profile.frozen_weight[c] for c in online)
        if weight_sum > 0:
            # 只对当前在线的正权重重新归一化。零权重小区此时不承接业务；
            # 每次从固定D_g重新分配，避免关开顺序导致业务“漂移”或丢失。
            for c in online:
                contributions[c].append(
                    profile.demand_gb * profile.frozen_weight[c] / weight_sum
                )
        else:
            eligible = [c for c in online if profile.rsrp_by_cell[c] > -100]
            if not eligible:
                unallocated.append(profile.demand_gb)
                continue
            strongest = max(profile.rsrp_by_cell[c] for c in eligible)
            winners = [c for c in eligible if profile.rsrp_by_cell[c] == strongest]
            for c in online:
                contributions[c].append(profile.demand_gb/len(winners) if c in winners else 0.)
    return Allocation(
        cell_traffic_gb={c: fsum(parts) for c, parts in contributions.items()},
        unallocated_gb=fsum(unallocated),
        covered_grid_count=covered,
        total_grid_count=len(dataset.profiles),
    )
