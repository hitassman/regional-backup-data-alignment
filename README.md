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
- `table_2.csv`：电源数据；
- `table_3.csv`：栅格覆盖与流量数据；
- `table_4.csv`：外部小区掉电数据；
- `table_5.csv`：小区 PRB 系数；
- `table_6.csv`：RRU 功耗模型。

完整行数与 SHA-256 见 `alignment/current/manifest.json`。

> **同步状态说明（2026-10-09）**：除 `table_3.csv` 外，其余当前正式文件已同步到本仓库。新版 `table_3.csv` 为 180,136 条记录、731 个 Grid，SHA-256 为 `e465382261f136732356af2635a0ea3bf7f82e7f28bb0c45cb7492446153c1ba`。当前 GitHub 连接器受大文件传输限制，仓库中的 `table_3.csv` 仍需单独完成一次大文件同步；在此之前请以 manifest 中的哈希为准，不要将仓库中的旧 `table_3.csv` 与本次其余 current 文件混用。

## 当前已确认规则

- 良好覆盖最低标准按 **-100 dBm**；
- 58 个内部非基础小区从 t=0 起不作为服务小区，但保留其原始流量并执行基础流量迁移；
- 流量迁移不设置额外 RSRP 门限；RSRP 门限用于覆盖判断；
- 同一 Grid 内，迁移流量按仍在线基础小区的原始流量比例分配；权重全为 0 时等分；
- 外部小区不可控，按 Table 4 给定时刻掉电；
- Table 5 的 PRB 结果为百分比，进入 Table 6 功耗公式前除以 100；
- “工作电源”要求电源仍有电且名下存在至少一个实际工作的 RRU；系统要求至少 6 个工作电源。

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

当前诊断用于与甲方继续确认电池容量/待机功耗等参数，不代表最终电池参数方案。

## 历史结果归档

阶段性求解结果、离线回放和历史材料仍放在 `reports/archive/`，只作为历史追踪，不代表当前 `data/current/`。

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
