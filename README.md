# regional-backup-data-alignment

区域备电优化项目的数据版本对齐、清洗结果记录与规则口径追踪仓库。

## 当前数据版本

当前统一数据位于：

`data/current/`

当前版本基于 **EP 真实站点坐标**重建区域与相关数据，目标区域采用 25 个优化 Site 的凸包并外扩 100 m。

当前正式口径：

- 目标 Grid：731；
- 区域内小区：260，其中 202 个基础层可控小区、58 个内部非基础小区；
- 外部基础小区：34；
- 电源：25；
- RRU：173；
- Table 5：202 个决策小区，其中 56 个使用原始系数、146 个由原始 178 个 Table 5 小区作为 donor pool 补齐；
- Table 5 最终 SHA-256：`1fc4a0a08957e4897b48a31e6063a6c88ba0c9302d914c018f37d84a7e255be2`。

`data/current/` 包含：

- `EP.csv`：真实 Site 坐标；
- `table_1_new_opt.csv`：区域内网络数据；
- `table_1_new_out.csv`：外部网络数据；
- `table_2.csv`：**2026-10-13 更新**，291 小区全开四小时标定后的电源静态功耗和初始电量；
- `table_3.csv`：栅格覆盖与流量数据；
- `table_4.csv`：外部小区掉电数据；
- `table_5.csv`：小区 PRB 系数；
- `table_6.csv`：RRU 功耗模型。

完整行数与 SHA-256 见 `alignment/current/manifest.json`。

> **Table 3 同步状态（2026-10-10）**：`data/current/` 中的新版 `table_3.csv` 已同步，包含 180,136 条记录、731 个 Grid，SHA-256 为 `e465382261f136732356af2635a0ea3bf7f82e7f28bb0c45cb7492446153c1ba`。当前正式数据请以 `alignment/current/manifest.json` 为准。

## 当前 Table 2 电量标定（2026-10-13）

正式数据 `data/current/table_2.csv` 已更新，不再使用旧版 24 个 14.4 kWh、AM 28.8 kWh 的电量。

- **物理标定范围**：25 个电源对应的 **191 个 RRU / 291 个原始小区**，包括优化范围外但由同一电源供电的设备；以停电前所有相关小区正常工作为基准。
- **全开工作功耗**：使用原始 Table 1 **初始负荷**，以及 RRU 负荷截距、各载波负荷斜率计算；**不是** Table 3/5 业务流量换算 PRB，也不是 t=0 非基础小区退出后的功耗。
- **新规则**：`P_static = P_full_work/4`（静态占全站全开功耗 20%）；`E_initial = (P_full_work+P_static)×4h`。各电源按上述物理全开口径标定续航 4 小时，总电量 **228.55560095 kWh**。
- 已将 `AY2_1/23811-33` 负荷斜率修正为 `0.060185`；`AO2_1/62739-14` 的 `0.205138` 仍是补全斜率，非原始实测值。
- **重要差异**：仓库当前 `data/current/table_6.csv` 只包含 **173 个 RRU**。另外 18 个 RRU 已参与物理电量标定，但其动态耗电**未计入当前精简求解器**。因此不能把“191 RRU 物理全开四小时”直接视为“当前求解器全开四小时”或完整物理网络的实际续航。
- 当前 `data/current/` 的 260 小区 Table 1、173 RRU Table 6 不包含所有原始标定设备，**无法只用当前七张表独立复算 291 小区电量标定**；需参考原始输入与逐项审计。

哈希和设备范围记载在 `alignment/current/manifest.json` 中。

## 当前已确认规则

- 良好覆盖最低标准按 **-100 dBm**；
- 58 个内部非基础小区从 t=0 起不作为服务小区，但保留其原始流量并执行基础流量迁移；
- 流量迁移不设置额外 RSRP 门限；RSRP 门限用于覆盖判断；
- 同一 Grid 内，迁移流量按仍在线基础小区的原始流量比例分配；权重全为 0 时等分；
- 外部小区不可控，按 Table 4 给定时刻掉电；
- Table 5 的 PRB 结果为百分比，进入 Table 6 功耗公式前除以 100；
- 正式硬约束为工作基础小区的原始 PRB 不超过 250%；功耗计算仍将 PRB 截断到 0%–100%；
- 不设置最少工作电源数量约束；电源耗尽仍会使所属设备退出工作；
- 完整规则见 [最终 MILP 约束规格](docs/最终MILP约束规格.md)。

## 真实坐标重建审计

当前重建审计位于：

`alignment/current/`

包括：

- `manifest.json`：当前正式数据规模、哈希和 Table 5 donor 口径；
- `coverage_area_metadata.csv`；
- `site_metadata.csv`；
- `grid_rebuild_audit.csv`；
- `external_cell_filter_audit.csv`；
- `internal_non_base_audit.csv`；
- `table5_donor_audit.csv`；
- `table6_mapping_audit.csv`。

其中 Table 5 donor pool 使用原始 Table 5 全部 178 个小区。缺失系数优先同后缀，再同频段、同扇区、最后全体 donor；同距离时按 coverage_area_id 字典序确定。

## 当前补充分析

当前分析位于：

`analysis/current/`

主要包括：

- `battery_lifetime_analysis.csv`：当前 25 个电源的动态寿命诊断；
- `nonbase_transfer_by_donor.csv`：58 个内部非基础小区的 t=0 流量迁出统计；
- `nonbase_transfer_by_receiver.csv`：基础小区承接迁移流量统计；
- `initial_prb_by_cell.csv`：0 流量、基础小区自身原始负载、加入非基础流量迁移后的三层 PRB；
- `analysis_summary.json`：汇总指标；
- `README.md`：分析口径说明。

电池容量已按上述规则更新。`analysis/current/` 中的电池寿命数据，是用新版 Table 2 对**旧调度轨迹记录的最低功耗**进行换算，**没有重新运行求解器**，且不包括被排除的 18 个 RRU 的动态耗电；它不是新的优化结果或 191 RRU 完整网络续航。流量迁移和 PRB 统计不受此次 Table 2 改动影响。

## 范围外负载补充（2026-10-19，独立 overlay 审计）

为避免把“物理上仍工作的设备”误当成不存在，新增以下**补充输入与对照结果**：

实验说明、补丁、审计和文件哈希见 [物理供电范围补充实验 README](experiments/physical_scope_overlay/README.md) 与 [实验 manifest](experiments/physical_scope_overlay/manifest.json)。完整可运行包另存于项目 Library。

- `experiments/physical_scope_overlay/table_6_uncontrolled_load.csv`：18 台优化范围外 RRU + 8 个范围外载波，共 26 条记录；RRU 工作功耗合计 **3.48202447 kW**，额外载波功耗合计 **0.34695319 kW**。
- `experiments/physical_scope_overlay/full_on_calibration_gap.csv`：逐电源比较新版 Table 2 全开标定功率与精简求解模型加入 overlay 后的功率。
- `experiments/physical_scope_overlay/scope_comparison_results.csv`：历史调度轨迹加入范围外负载后的对照（仅作历史敏感性分析）；逐小区依据见 `experiments/physical_scope_overlay/uncontrolled_load_audit.csv`，代码补丁见 `experiments/physical_scope_overlay/solver_overlay.patch`。

| 策略 | 不计范围外负载 | 计入范围外负载 | 变化 |
|---|---:|---:|---:|
| All Work | 5.25 h | 4.75 h | -0.50 h |
| Greedy | 13.50 h | 10.50 h | -3.00 h |
| User Solver | 13.00 h | 10.50 h | -2.50 h |
| Open Nothing | 7.50 h | 7.50 h | 0 h |

**使用限制：** 这些结果是历史 overlay 对照，不表示 overlay 已经集成进正式 solver，也不是新求解出的策略。Greedy overlay 最大原始 PRB 为 1228.847%，超过当前正式模型的 250% 硬上限，因此这些轨迹不能作为当前正式约束下的可行调度。功率审计中部分电源与 Table 2 全开功率仍有明显偏差，正式采用前需要统一各 RRU 的负荷状态与截距/载波项，不能直接宣称已完成全站功率闭合。

## 历史结果归档

阶段性求解结果、离线回放和历史材料仍放在 `reports/archive/`，只作为历史追踪，不代表当前 `data/current/`。2026-10-19 已从 `评估器.html` 原样恢复并核验 `evaluation.json`；原始 `exact_upper_bound.json` 未找到，另存了可复算的 `exact_upper_bound_reconstructed_2026-10-19.json`，状态说明见 [历史归档 README](reports/archive/original_shared_2026-09-18/README.md)。

工作目录不再通过 `v2/v3/final2` 等重复目录维护版本；当前数据只保留一套 `current`，版本回退依赖 Git 历史。

## 目录

```text
regional-backup-data-alignment/
├── README.md
├── data/
│   └── current/
├── alignment/
│   └── current/
├── analysis/
│   └── current/
├── experiments/
│   └── physical_scope_overlay/
├── docs/
└── reports/
    └── archive/
```

## 使用原则

1. `data/current/` 只保留当前用于实验和交付的统一版本。
2. `alignment/current/` 只保留当前版本的重建与映射审计。
3. `analysis/current/` 只保留当前数据口径下的分析结果。
4. 数据或规则变化后，直接更新 current，并通过 Git commit 保留历史，不再新建本地多版本目录。
5. 历史求解结果只在 `reports/archive/` 中保留，且必须注明数据版本和规则口径。
