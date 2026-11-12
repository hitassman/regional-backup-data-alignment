# 区域备电优化 V2 · 2.1.1（2026-11-12）

本工程只读取data/current五表：25电源、173 RRU、260内部小区（202基础+58非基础）、731 Grid。外部小区、Table4与范围外负载不进入模型。最新数据包为Huawei_tables_20261111_RSRP_conservation，源包保持原样；当前用户修订优先于包内旧规则，详见MODEL_RULES.md。

## 数据与流量

- Table1：设备/小区/控制能力；avg_traffic_gb是真实业务GB，avg_prb_utilization是比例。
- Table2：固定初始kWh、静态kW。搜索不重新标定。
- Table3：仅采样量、已有Grid关联和RSRP。每个小区真实Q按它自己的采样比例分给关联Grid；该小区采样全零才在已有Grid之间均分。
- Table5：PRB比例系数，含260个内部小区。loader唯一一次乘100以适配现有percent命名接口；容量参数200/250/300分别代表比例2/2.5/3。全比例API迁移未完成，但不能重复除100。
- Table6：173 RRU各状态功耗和工作线性系数；功耗PRB比例截断[0,1]，容量约束看未截断的原始PRB。

非基础业务仅初始化迁移一次，固定每Grid需求和基础权重。动态按在线集合从头重算：有正权重就仅按正权重归一化，不新增RSRP筛选；全零权重只由RSRP严格>-100dBm的最强者承接，精确并列均分；无接收者计未服务GB。初始化全零迁移同样严格，无特殊豁免。

良好覆盖也严格>-100dBm；覆盖分母固定731，至少622个。覆盖不等于承载，未服务不新增硬约束、不删需求或分母。六工作电源要求有电且至少承担一台WORK、未方式4关闭的RRU；只有静态耗电不算工作。

## 从代码跟读

```text
main.py → solver.solve → runtime_utils.bounded_case → solver.worker
  data_loader.load_problem / traffic.load_raw_traffic
  ReplayEngine.replay → _snapshot → traffic.allocate → rules.power_prb_fraction
  search.initial_repair.repair_initial
  search.joint_takeover.search_joint
  search.joint_repair.extend
  search.cleanup.cleanup
  independent_validator.validate_trace → 保存完整合法改善
  父进程重新回放和独立验证 → 导出
```

search/state.py采集正式事件；fast_snapshot.py仅缓存精确快照。Viewer由viewer_payload.build_payload计算逐帧、逐Grid承载/未服务及能量，viewer.export生成离线HTML。独立验证器自行从Table1/3重建业务和功率，不调用正式分配器/快照计算。

日程主动操作使用整数分钟，方式1/2/3一次组唤醒，方式4合法重复开关，耗尽按连续E/P事件处理。任务1/2不设12小时上限；完整轨迹必须从0分钟开始，按最早事件推进并终止于首次失效，不能用有效截断前缀当完整回放。

## 任务与运行

任务1无PRB容量上限，任务2用200/250/300%，目标均为最大连续有效时长。搜索仍是原有启发式，没有MILP全局最优保证，筛选失败不是数学不可行证明。

```powershell
python -B -m unittest discover -s tests -v
python -B tools/audit_data.py
python -B tools/check_integrity_release.py
python -B tools/check_portability_viewer.py
python main.py solve --task 1 --budget 10
python main.py solve --task 2 --cap 250 --budget 10
python main.py replay --task 1 --schedule outputs/integrity_20261112/task1/schedule.csv
python main.py verify --task 2 --cap 250 --schedule outputs/integrity_20261112/task2_250/schedule.csv
python main.py viewer --task 1 --schedule outputs/integrity_20261112/task1/schedule.csv
```

每次输出目录必须新建，可用--out指定。打开打印路径中的replay.html即可离线查看。页面可展示非零未服务和失败终点，不把信号覆盖标作业务全部承载。

check_integrity_release生成本轮四设置的全唤醒构造基线供回放/Viewer验收，不是优化成绩；复制运行检查需先生成这些日程，保留“必须可行”断言，使用10秒短求解冒烟。全套单元测试不会自动启动长预算优化。

任务3只有src/task3.evaluate_task3审计：闭区间[0,720]检查覆盖/六源及合法控制；720分钟耗尽/动作先处理，之后的动作不参与。积分按区间最大PRB比例×小时，单位ratio·hour，720单点不增加积分面积但必须可行。任务3最小化搜索和CLI未实现，不宣称三任务整体验收。

## 来源与未决权限

本地provenance/model_20261106和既有outputs属于历史模型，不作为当前输入或初解。Git中reports/v2_20261111为严格覆盖修订前结果，必须按当时版本解释。本轮证据在outputs/integrity_20261112。

55个组支持多种公共休眠方式；当前预选1→2→3的原始华为硬约束依据未找到。为避免未经确认扩大权限，本轮保留行为，仅明确这是实现限制。改造依据与未来回归设计见本轮修复报告。原始邮件/题面、完整来源重建包尚未闭环，不用开发文档自证华为原始规则。

以后修改流量看traffic.py，约束看rules.py和event_replay.py并同步独立验证，搜索看solver.worker和search目录，展示看viewer_payload.py。算法细节见ALGORITHM_GUIDE.md。
