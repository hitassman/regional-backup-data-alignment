# regional-backup-data-alignment

区域备电优化项目的数据版本对齐、清洗结果记录与问题追踪仓库。

## 当前数据口径

当前工作版本包含 7 张 CSV：

- `table_1_new_opt.csv`：参与优化的网络数据
- `table_1_new_out.csv`：外部网络数据
- `table_2.csv`：电源数据
- `table_3.csv`：栅格覆盖与流量数据
- `table_4.csv`：外部小区掉电数据
- `table_5.csv`：小区 PRB 系数
- `table_6.csv`：RRU 功耗模型

当前自动一致性检查结果：

- 决策小区：202
- 外部小区：41
- RRU：173
- RRU组：173
- 电源：25
- 目标栅格：914
- `data.py` 校验：0 errors / 0 warnings

## 建议目录

```text
regional-backup-data-alignment/
├── README.md
├── data/
│   ├── current/      # 当前确认的数据版本
│   └── archive/      # 历史版本
├── docs/
│   └── 问题清单.txt
└── scripts/          # 数据检查与清洗脚本
```

## 使用原则

1. `data/current/` 只保留当前用于实验的统一版本。
2. 发现异常时先记录到 `docs/问题清单.txt`，确认原始数据和业务口径后再修改。
3. 不在缺少依据的情况下直接修正可疑数值。
4. 数据变更应在 commit message 中注明修改表、字段、原因和依据。
