"""正式五表解析与数据结构。输入仅 data/current 五个 CSV；输出 ProblemData，供回放器、搜索器与独立验证器读取。保留的外部字段必须为空，作为拒绝旧模型混入的防线，不提供外部接管功能。"""

from __future__ import annotations

import csv

import re

from dataclasses import dataclass, field

from pathlib import Path

from typing import Any, Iterable

SLEEP_POWER_OFF = "power_off"

SLEEP_EXTREME = "extreme_sleep"

SLEEP_DEEP = "deep_sleep"

CARRIER_OFF = "carrier_off"

WORK = "work"

SOURCE_OFF = "source_off"

STATE_LABELS = {
    WORK: "工作",
    SLEEP_POWER_OFF: "下电休眠",
    SLEEP_EXTREME: "极致休眠",
    SLEEP_DEEP: "深度休眠",
    CARRIER_OFF: "载波关断",
    SOURCE_OFF: "电源耗尽停机",
}


@dataclass(frozen=True, slots=True)
class RruCell:
    source: str
    group: str
    rru: str
    cell: str
    initial_prb: float
    power_off_count: int
    extreme_sleep_count: int
    deep_sleep_count: int
    carrier_shutdown: int
    is_base_cell: int = 1


@dataclass(frozen=True, slots=True)
class PowerSource:
    source: str
    initial_kwh: float
    static_kw: float


@dataclass(frozen=True, slots=True)
class GridRecord:
    grid_id: str
    longitude: float | None
    latitude: float | None
    cell: str
    rsrp: float
    traffic_gb: float


@dataclass(frozen=True, slots=True)
class ExternalOutage:
    time_h: float
    cell: str


@dataclass(frozen=True, slots=True)
class PrbCoefficient:
    cell: str
    slope: float
    intercept: float


@dataclass(frozen=True, slots=True)
class RruPowerModel:
    rru: str
    power_off_kw: float
    deep_sleep_kw: float
    extreme_sleep_kw: float
    carrier_off_kw: float
    prb_slopes: tuple[float, ...]
    intercept_kw: float
    slope_cells: tuple[str, ...] = ()
    explicit_slope_mapping: bool = False


@dataclass
class ProblemData:
    rru_cells: list[RruCell]
    power_sources: dict[str, PowerSource]
    grid_records: list[GridRecord]
    external_outages: list[ExternalOutage]
    prb_coefficients: dict[str, PrbCoefficient]
    rru_power_models: dict[str, RruPowerModel]
    external_cells: set[str] = field(default_factory=set)
    # Internal non-base-layer cells are not controllable and never provide
    # service.  Their table-3 traffic is nevertheless part of the optimization
    # region and must be migrated at time zero to active cells in the same grid.
    internal_non_base_cells: set[str] = field(default_factory=set)
    ignored_non_base_cells: set[str] = field(default_factory=set)
    filter_stats: dict[str, int] = field(default_factory=dict)
    # 旧数据结构保留的拒绝检查字段：V2必须为空，回放器遇到非空即报错。
    # 不读取范围外文件，也不把这些字段加入V2功耗或业务。
    uncontrolled_power_by_source: dict[str, float] = field(default_factory=dict)
    uncontrolled_cell_power_by_rru: dict[str, float] = field(default_factory=dict)

    @property
    def groups(self) -> list[str]:
        return sorted({row.group for row in self.rru_cells})

    @property
    def decision_cells(self) -> set[str]:
        return {row.cell for row in self.rru_cells}

    @property
    def grid_ids(self) -> list[str]:
        return sorted({row.grid_id for row in self.grid_records}, key=_natural_key)

    def cells_by_rru(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for row in self.rru_cells:
            out.setdefault(row.rru, [])
            if row.cell not in out[row.rru]:
                out[row.rru].append(row.cell)
        return out

    def rrus_by_group(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for row in self.rru_cells:
            out.setdefault(row.group, [])
            if row.rru not in out[row.group]:
                out[row.group].append(row.rru)
        return out

    def group_source(self) -> dict[str, str]:
        return {row.group: row.source for row in self.rru_cells}

    def cell_to_group(self) -> dict[str, str]:
        return {row.cell: row.group for row in self.rru_cells}

    def cell_to_rru(self) -> dict[str, str]:
        return {row.cell: row.rru for row in self.rru_cells}

    def unique_rru_rows(self) -> dict[str, RruCell]:
        rows: dict[str, RruCell] = {}
        for row in self.rru_cells:
            rows.setdefault(row.rru, row)
        return rows

    def preferred_sleep_mode_by_group(self) -> dict[str, str | None]:
        """返回每个同步组预选的合法休眠方式；None表示组初始工作。

        无参数。组内所有RRU都支持某方式才算公共能力，当前实现按1→2→3预选，但未找到其作为华为硬约束的原始依据；
        本轮保留状态机权限，待确认后才能支持其他公共方式；
        不能为节能任意给同组不同设备分配不同方式。
        """
        rows = self.unique_rru_rows()
        out: dict[str, str | None] = {}
        for group, rrus in self.rrus_by_group().items():
            if all(rows[rru].power_off_count > 0 for rru in rrus):
                out[group] = SLEEP_POWER_OFF
            elif all(rows[rru].extreme_sleep_count > 0 for rru in rrus):
                out[group] = SLEEP_EXTREME
            elif all(rows[rru].deep_sleep_count > 0 for rru in rrus):
                out[group] = SLEEP_DEEP
            else:
                out[group] = None
        return out


ALIASES = {
    "source": ["电源", "power", "power_source", "source"],
    "group": ["rru组别", "rru_group", "group", "组别", "发射硬件组别"],
    "rru": ["rru", "发射硬件"],
    "cell": ["基础层小区", "基础覆盖区域", "小区编号", "cell", "小区", "n_cell_1", "n_cell_2"],
    "initial_prb": ["avg_prb_utilization","初始prb", "初始负荷", "initial_prb", "prb"],
    "is_base_cell": ["是否基础层小区", "is_base_cell"],
    "power_off_count": ["剩余可下电休眠次数", "节能方式1", "power_off_count", "下电"],
    "extreme_sleep_count": ["剩余可极致休眠次数", "节能方式2", "extreme_sleep_count", "极致"],
    "deep_sleep_count": ["剩余可深度休眠次数", "节能方式3", "deep_sleep_count", "深度"],
    "carrier_shutdown": ["是否可载波关断", "节能方式4", "carrier_shutdown", "载波"],
    "initial_kwh": ["电源初始电量(kwh)", "initial_kwh", "电源初始电量"],
    "static_kw": ["电源静态基础功耗(kw)", "static_kw", "静态基础功耗"],
    "grid_id": ["grid id", "grid_id", "栅格id", "栅格"],
    "grid_x": ["gridx", "grid_x"],
    "grid_y": ["gridy", "grid_y"],
    "longitude": ["longitude", "lon", "经度"],
    "latitude": ["latitude", "lat", "纬度"],
    "rsrp": ["cell rsrp(db)", "cell rsrp（db）", "rsrp", "cell_rsrp", "基础覆盖区域信号强度"],
    "traffic_gb": ["cell traffic(gb)", "traffic_gb", "traffic", "流量", "基础覆盖区域数据量"],
    "time_h": ["time(h)", "time_h", "time", "掉电时刻"],
    "slope": ["流量斜率", "数据量斜率", "slope", "traffic_slope"],
    "intercept": ["截距", "负荷截距", "intercept"],
    "power_off_kw": ["下电功耗（kw）", "下电功耗(kw)", "节能方式1", "power_off_kw"],
    "extreme_sleep_kw": [
        "极致休眠功耗（kw）",
        "极致休眠功耗(kw)",
        "节能方式2",
        "extreme_sleep_kw",
    ],
    "deep_sleep_kw": ["深度休眠功耗（kw）", "深度休眠功耗(kw)", "节能方式3", "deep_sleep_kw"],
    "carrier_off_kw": ["载波关断功耗（kw）", "载波关断功耗(kw)", "节能方式4", "carrier_off_kw"],
    "prb_slope": ["prb斜率", "prb_slope"],
    "component_type": ["组件类型", "component_type"],
    "power_kw": ["工作功耗_kw", "工作功耗(kw)", "power_kw", "功耗贡献_kw"],
}


def _load_rows(path: Path) -> tuple[list[str], list[list[Any]]]:
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding=_csv_encoding(path), newline="") as f:
            rows = list(csv.reader(f))
    else:
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        rows = [[cell for cell in row] for row in ws.iter_rows(values_only=True)]
    rows = [
        [("" if v is None else v) for v in row]
        for row in rows
        if any(str(v).strip() for v in row)
    ]
    if not rows:
        return [], []
    headers = [str(v).strip() for v in rows[0]]
    return headers, rows[1:]


def _records(path: Path) -> list[dict[str, Any]]:
    headers, rows = _load_rows(path)
    out = []
    for row in rows:
        record = {headers[i]: row[i] if i < len(row) else "" for i in range(len(headers))}
        if any(str(v).strip() for v in record.values()):
            out.append(record)
    return out


def _load_rru_network(path: Path) -> list[RruCell]:
    out: list[RruCell] = []
    for rec in _records(path):
        out.append(
            RruCell(
                source=_text(_get(rec, "source")),
                group=_text(_get(rec, "group")),
                rru=_text(_get(rec, "rru")),
                cell=_text(_get(rec, "cell")),
                # 初始负荷是标定来源记录；动态回放使用数据包已标定的Table3，
                # 不能在每次开关后再次按初始负荷生成业务。
                initial_prb=_float(_try_get(rec, "initial_prb", 0.0)),
                power_off_count=_int(_get(rec, "power_off_count")),
                extreme_sleep_count=_int(_get(rec, "extreme_sleep_count")),
                deep_sleep_count=_int(_get(rec, "deep_sleep_count")),
                carrier_shutdown=_int(_get(rec, "carrier_shutdown")),
                is_base_cell=_int(_try_get(rec, "is_base_cell", 1)),
            )
        )
    return out


def _load_power_sources(path: Path) -> dict[str, PowerSource]:
    out = {}
    for rec in _records(path):
        row = PowerSource(
            _text(_get(rec, "source")),
            _float(_get(rec, "initial_kwh")),
            _float(_get(rec, "static_kw")),
        )
        out[row.source] = row
    return out


def _load_grid_traffic(path: Path) -> list[GridRecord]:
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding=_csv_encoding(path), newline="") as f:
            reader = csv.reader(f)
            try:
                headers = [str(v).strip() for v in next(reader)]
            except StopIteration:
                return []
            return _parse_grid_rows(headers, reader)

    headers, rows = _load_rows(path)
    return _parse_grid_rows(headers, rows)


def _parse_grid_rows(headers: list[str], rows: Iterable[list[Any]]) -> list[GridRecord]:
    if not headers:
        return []
    norm_headers = [_norm(h) for h in headers]
    cell_idx = _find_idx(norm_headers, "cell")
    rsrp_idx = _find_idx(norm_headers, "rsrp")
    traffic_idx = _find_idx(norm_headers, "traffic_gb")
    has_long = cell_idx is not None and rsrp_idx is not None and traffic_idx is not None
    if has_long:
        grid_id_idx = _find_idx(norm_headers, "grid_id")
        grid_x_idx = _find_idx(norm_headers, "grid_x")
        grid_y_idx = _find_idx(norm_headers, "grid_y")
        lon_idx = _find_idx(norm_headers, "longitude")
        lat_idx = _find_idx(norm_headers, "latitude")
        out = []
        for raw in rows:
            grid_id = (
                _text(raw[grid_id_idx])
                if grid_id_idx is not None and grid_id_idx < len(raw)
                else ""
            )
            if not grid_id:
                grid_x = (
                    _text(raw[grid_x_idx])
                    if grid_x_idx is not None and grid_x_idx < len(raw)
                    else ""
                )
                grid_y = (
                    _text(raw[grid_y_idx])
                    if grid_y_idx is not None and grid_y_idx < len(raw)
                    else ""
                )
                grid_id = f"{grid_x}:{grid_y}"
            out.append(
                GridRecord(
                    grid_id=grid_id,
                    longitude=(
                        _optional_float(raw[lon_idx])
                        if lon_idx is not None and lon_idx < len(raw)
                        else None
                    ),
                    latitude=(
                        _optional_float(raw[lat_idx])
                        if lat_idx is not None and lat_idx < len(raw)
                        else None
                    ),
                    cell=_text(raw[cell_idx]),
                    rsrp=_float(raw[rsrp_idx]),
                    traffic_gb=_float(raw[traffic_idx]),
                )
            )
        return out

    grid_idx = _find_idx(norm_headers, "grid_id") or 0
    lon_idx = _find_idx(norm_headers, "longitude")
    lat_idx = _find_idx(norm_headers, "latitude")
    start = max(i for i in [grid_idx, lon_idx or 0, lat_idx or 0]) + 1
    out = []
    for raw in rows:
        grid_id = _text(raw[grid_idx])
        lon = _optional_float(raw[lon_idx]) if lon_idx is not None else None
        lat = _optional_float(raw[lat_idx]) if lat_idx is not None else None
        i = start
        while i + 2 < len(raw):
            cell = _text(raw[i])
            if cell and cell != "……":
                out.append(
                    GridRecord(grid_id, lon, lat, cell, _float(raw[i + 1]), _float(raw[i + 2]))
                )
            i += 3
    return out


def _load_prb_coefficients(path: Path) -> dict[str, PrbCoefficient]:
    out = {}
    for rec in _records(path):
        row = PrbCoefficient(
            _text(_get(rec, "cell")), _float(_get(rec, "slope")), _float(_get(rec, "intercept"))
        )
        out[row.cell] = row
    return out


def _load_rru_power_model(path: Path) -> dict[str, RruPowerModel]:
    out = {}
    for rec in _records(path):
        slopes: list[tuple[int, float]] = []
        slope_cells: list[tuple[int, str]] = []
        for key, value in rec.items():
            normalized = _norm(str(key))
            index_match = re.search(r"(\d+)$", normalized)
            index = int(index_match.group(1)) if index_match else len(slopes) + 1
            if "斜率" in str(key).lower() or normalized.startswith("prbslope"):
                if str(value).strip() not in {"", "/"}:
                    slopes.append((index, _float(value)))
            if normalized.startswith("小区编号") or normalized.startswith("slopecell"):
                if str(value).strip() not in {"", "/"}:
                    slope_cells.append((index, _text(value)))
        slopes.sort()
        slope_cells.sort()
        row = RruPowerModel(
            rru=_text(_get(rec, "rru")),
            power_off_kw=_float(_get(rec, "power_off_kw")),
            deep_sleep_kw=_float(_get(rec, "deep_sleep_kw")),
            extreme_sleep_kw=_float(_get(rec, "extreme_sleep_kw")),
            carrier_off_kw=_float(_get(rec, "carrier_off_kw")),
            prb_slopes=tuple(value for _, value in slopes),
            intercept_kw=_float(_get(rec, "intercept")),
            slope_cells=tuple(value for _, value in slope_cells),
            explicit_slope_mapping=bool(slope_cells),
        )
        out[row.rru] = row
    return out


def _get(record: dict[str, Any], field: str) -> Any:
    wanted = [_norm(v) for v in ALIASES[field]]
    for key, value in record.items():
        nkey = _norm(key)
        if nkey in wanted:
            return value
    for key, value in record.items():
        nkey = _norm(key)
        if any(len(w) > 3 and w in nkey for w in wanted):
            return value
    raise KeyError(f"Missing column for {field}. Available columns: {list(record)}")


def _try_get(record: dict[str, Any], field: str, default: Any = None) -> Any:
    try:
        return _get(record, field)
    except KeyError:
        return default


def _find_idx(norm_headers: list[str], field: str) -> int | None:
    wanted = [_norm(v) for v in ALIASES[field]]
    for i, header in enumerate(norm_headers):
        if header in wanted:
            return i
    for i, header in enumerate(norm_headers):
        if any(len(w) > 3 and w in header for w in wanted):
            return i
    return None


def _text(value: Any) -> str:
    return str(value).strip()


def _float(value: Any) -> float:
    if value is None or str(value).strip() in {"", "/"}:
        return 0.0
    return float(str(value).strip())


def _optional_float(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    return _float(value)


def _int(value: Any) -> int:
    return int(round(_float(value)))


def _norm(value: Any) -> str:
    return re.sub(r"[\s_\-()/（）%]+", "", str(value).strip().lower())


def _natural_key(value: str) -> list[Any]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", value)]


def _csv_encoding(path: Path) -> str:
    with path.open("rb") as f:
        head = f.read(4096)
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    try:
        head.decode("utf-8")
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "gb18030"


def load_problem(input_dir):
    """解析并核验正式五表。
    参数root：数据目录；返回ProblemData（kW、kWh、GB及PRB系数）。按表装配设备、源、Grid和系数；拒绝范围外设备、旧Table4及规模/系数缺失。"""
    root = Path(input_dir)
    required = {
        "table_1_new_opt.csv",
        "table_2.csv",
        "table_3.csv",
        "table_5.csv",
        "table_6.csv",
    }
    if {p.name for p in root.iterdir() if p.is_file()} != required:
        raise ValueError("V2 requires exactly five tables")
    network = _load_rru_network(root / "table_1_new_opt.csv")
    base = [r for r in network if r.is_base_cell == 1]
    nonbase = {r.cell for r in network if not r.is_base_cell}
    records = _load_grid_traffic(root / "table_3.csv")
    models = _load_rru_power_model(root / "table_6.csv")
    sources = _load_power_sources(root / "table_2.csv")
    # Table5原始输出为比例；此处唯一转换成旧percent接口，禁止其他模块重复转换。
    coeff = _load_prb_coefficients(root / "table_5.csv")
    cells = {r.cell for r in network}
    assert len(network) == len(cells) == 260 and len(base) == 202 and len(nonbase) == 58
    assert len({r.rru for r in network}) == len(models) == 173 and len(sources) == 25
    assert set(models) == {r.rru for r in network} and set(coeff) == cells
    assert (
        {r.cell for r in records} == cells
        and len({r.grid_id for r in records}) == 731
        and len(records) == 159828
    )
    assert {r.source for r in network} == set(sources)
    for r in network:
        assert r.source in sources
    data = ProblemData(
        base, sources, records, [], {c: PrbCoefficient(c, coeff[c].slope*100, coeff[c].intercept*100) for c in {x.cell for x in base}}, models, internal_non_base_cells=nonbase
    )
    data.initial_traffic_by_cell = {row["基础覆盖区域"]: float(row["avg_traffic_gb"]) for row in _records(root / "table_1_new_opt.csv")}
    data.network_all = network
    return data
