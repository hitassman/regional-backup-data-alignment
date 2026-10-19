# 物理供电范围补充实验（2026-10-19）

## 目的

新版 `data/current/table_2.csv` 是按原始 191 个 RRU / 291 个小区的停电前初始负荷标定电量，但原优化模型仅包含 173 个 RRU / 260 个区域内小区。本实验不修改正式 Table 1/2/3/4/5/6，而是以**可选 overlay**显式补入未进入决策模型、但仍由这 25 个电源供电的物理负载。

## 负载补充口径

`table_6_uncontrolled_load.csv` 有 26 行：

- 18 行 `uncontrolled_rru`：18 台完全不在优化决策中的 RRU，假设在整个调度期始终正常工作。每台功耗为其 Table 6 负荷截距（只计一次）加上原始 Table 1 初始负荷乘对应小区功耗斜率的总和。
- 8 行 `uncontrolled_carrier`：另有 8 个原始物理小区属于仍在决策模型中的 RRU，但不在当前 731 区域表内。仅当父 RRU 处于 WORK 且没有执行方式 4 载波关断时，才追加该载波负荷功耗；父 RRU 休眠或载波关断时不计这项。
- 这 31 个物理小区（18 台 RRU 上 23 个小区 + 8 个遗漏载波）全部有单独审计记录，见 `uncontrolled_load_audit.csv`。
- Overlay 不添加静态功耗，因为新版 Table 2 的静态功耗已经按全站口径配置。

## 计算与验证

- 18 台范围外 RRU 固定工作功耗合计：**3.48202447 kW**。
- 8 个额外载波在父 RRU 全部工作时的额外功耗合计：**0.34695319 kW**。
- 新增代码在 `backup_milp/data.py` 读取可选 CSV；`solver.py` 在功耗重放中计入外部 RRU 固定负载和受父 RRU 状态控制的额外载波；`solver.py` 与 `user_solver.py` 同步更新“工作电源”计数。
- `tests/test_uncontrolled_load_overlay.py` 的 5 项测试通过；数据 Validator 通过；All Work、Greedy、User Solver 的输出均再次通过 Validator。

## 同一新版 Table 2 下的对比

约束保持历史宽松版：15 分钟时间片、覆盖率 85%、至少 6 个工作电源、原始 PRB 超过 100% 时只在功耗计算中封顶 100%（不把 PRB 超限作为不可行条件）。

| 策略 | 不计范围外动态负载 | 加入范围外动态负载 | 变化 |
|---|---:|---:|---:|
| All Work | 5.25 h | 4.75 h | −0.50 h |
| Greedy | 13.50 h | 10.50 h | −3.00 h |
| User Solver | 13.00 h | 10.50 h | −2.50 h |
| Open Nothing | 7.50 h | 7.50 h | 0.00 h |

前三项的正式 Validator 重放通过。Open Nothing 由独立分析器计算，在 7.50 h 因覆盖率低于阈值终止。该实验仍是旧版 PRB 宽松模型；Greedy/User 的原始 PRB 仍有很严重的超限，不可视为满足 PRB 硬约束。

## 仍未解决的校准差异

加入范围外负载后，求解器全工作首片总功率为 **47.63644457 kW**，而新版 Table 2 按初始负荷标定的全站功率为 **57.13890024 kW**，求解器值仍低 **9.50245567 kW（约 16.63%）**。这不是范围外设备遗漏造成的剩余问题，而是当前优化模型使用 Table 3/5 业务流量换算 PRB、Table 2 却按 Table 1 初始负荷标定的两种负载口径差异。**本补丁只修正物理设备范围，不把这个差异伪装成已解决，也不额外加“校准残差”去硬凑四小时。**

## 使用说明

- 本目录保存补充功耗 overlay、逐项审计、结果和对求解器的补丁；正式 `data/current/table_6.csv` 不变。
- `solver_overlay.patch` 针对本次附带的旧版 `backup_milp` 源快照。完整可运行的源码快照、输入表、overlay、测试和重放结果已打包保存在项目 Library：`/HuaweiMILP_client_analysis_current731/HuaweiMILP_物理供电范围补充实验_20261019.zip`。
- 若本地求解器已有其他改动，请先审查补丁再应用；不要直接覆盖本地代码。
- 复现实验使用 2026-10-13 确认的新版 Table 2。该 overlay 仅修正设备范围遗漏，**不会**把 Table 1 初始负荷与 Table 3/5 业务 PRB 的功耗差异伪装成已解决。
