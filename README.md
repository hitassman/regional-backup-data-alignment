# 当前输入与规则：2026-11-11（接入版本2.1.0）

当前五表来自Huawei_tables_20261111_RSRP_conservation；Table1 avg_traffic_gb才是真实GB，Table3只提供采样比例。每个小区的真实GB按其已有Grid采样分布拆分，零采样仅在已有关联均分。Grid需求和初始化后权重固定。全零在线权重只允许RSRP严格>-100dBm的最强者接收，精确并列均分；正权重不增加门槛，覆盖仍按>=-100计数。

Table5原始文件为PRB比例。为保持既有搜索策略，data_loader在唯一边界将斜率/截距乘100，内部percent命名、容量参数200/250/300及Viewer均使用百分数；功耗再除100并截断。这是显式兼容适配，不是原Table5重复除100。迁移到全比例API仍未完成。

任务1/2回放、原搜索及独立验证已适配。任务3仅有src/task3.evaluate_task3精确12小时积分审计（ratio·hour），尚无最小化积分的正式求解入口，不能宣称全部任务验收。全部旧outputs/smoke及历史成绩不适用于新数据。新验收只见outputs/alignment_20261111及alignment_tests_20261111_final.log。

命令：`python -B -m unittest discover -s tests -v`；`python main.py solve --task 2 --cap 250 --budget 10`；回放/核验/页面命令的schedule应取本轮新生成CSV，不用历史日程作初解。下面原阅读指南中的数据标定/均分描述及旧日程示例属于20261106历史，不是当前规则；以本段和MODEL_RULES.md为准。

# 区域备电优化器 V2

这是当前唯一维护的正式工程：25个内部电源、173台RRU、260个内部小区、731个Grid。任务1不设PRB容量上限；任务2使用200%、250%、300%。两者都要求85%覆盖和六个实际工作电源，功耗PRB截断100%，最大化连续有效备电时间。

本次仅整理代码，数据、模型、搜索参数和接受规则不变。`outputs/smoke/`是此前迁移实验，并非本轮新成绩。旧工程不参与运行。

## 1. 从目录开始

```text
main.py                         唯一命令入口
data/current/                   唯一正式五表
src/
  data_loader.py                五表解析、数据结构、组合法休眠方式
  traffic.py                    固定Grid业务、初始迁移和动态分配
  rules.py                      任务、单位与约束定义
  event_replay.py                正式精确事件回放
  independent_validator.py      独立复算和核验
  solver.py                     四阶段搜索编排和最终核验
  runtime_utils.py              CSV/JSON读写和墙钟看门狗
  search/
    initial_repair.py            多组初始可行化
    joint_takeover.py            单/双/三组接管和矩阵筛选
    joint_repair.py              后续失效的多组联合修复
    cleanup.py                   动作删除和时刻调整
    state.py                     从正式回放采集状态
    fast_snapshot.py             正式快照缓存
  viewer_payload.py             真实事件到页面数据
  viewer.py                     单文件离线HTML生成
tests/test_v2.py                 25项回归
tools/check_refactor.py          日程、候选和接受顺序对照
tools/check_portability_viewer.py 页面数据与独立复制运行检查
tools/browser_test.py            可选浏览器检查
tools/run_smoke.py               历史八次10s/60s冒烟入口，非普通测试
provenance/                     数据标定、迁移和来源依据
outputs/                        全部运行输出，各次使用新子目录
manifest.json                   数据/当前代码哈希和版本
ALGORITHM_GUIDE.md              搜索逻辑的逐步说明
```

五表用途：Table1为设备、小区、控制能力及初始标定来源；Table2固定电量kWh和静态功耗kW；Table3是数据包已经重新标定的Grid—小区GB和RSRP；Table5把基础小区GB换算为PRB%；Table6给出RRU各状态功耗及工作功耗系数。**正式运行直接使用已核验的V2 Table3，不再次从Table1负荷生成业务。** 非基础系数补全和标定依据在`provenance/`。

`DATA_ADOPTION.md`说明数据采用；`V2_REPORT.md`保留2026-11-06迁移历史，其中旧模块名按`outputs/readability_audit/source_parity.json`映射。本轮不改写历史实验结论。

## 2. 从main.py跟踪

`main.main()`依次调用`parse_arguments()`、`check_data_hashes()`，创建新输出目录。`solve`调用`solver.solve()`，后者通过`runtime_utils.bounded_case()`启动`solver.worker()`。`replay/verify/viewer`统一调用`main.replay_and_verify()`，均执行精确回放和独立验证；viewer额外导出页面。

`main.resources()`或worker用`data_loader.load_problem()`加载五表，用`traffic.load_raw_traffic()`创建固定Grid需求。路径从本工程文件定位，不依赖启动时的工作目录，不回退查找旧数据。

## 3. 一条日程如何回放和核验

CSV字段为`minute,action,mode,group,rru`。主动操作用整数分钟；方式1/2/3按组合法公共方式一次唤醒，方式4按设备能力重复开关。`ReplayEngine._validate_events()`检查基本合法性；`replay()`在执行时再次检查存活电源及当前状态。

每个事件点：同刻控制（先组唤醒，再方式4）→`_snapshot()`→`traffic.allocate()`重新分配→PRB/功耗→`_failure()`。没有失效则取下一控制与各源E/P耗尽的最早时刻，按kW×小时扣kWh。耗尽不取整；同刻耗尽一起处理，立刻重算约束。没有12小时人工时长上限。

`allocate()`从固定Grid总需求和权重出发：在线正权重归一化；全零权重均分；没有接收者累计`unallocated_gb`。不从上一时刻递推，因此相同在线集合与开关顺序无关。未承载必须报告，目前不是新增的独立硬约束。

`_snapshot()`通过Table5计算原始PRB，只有功耗调用`rules.power_prb_fraction()`截断到0～1；容量判断仍看原始PRB。工作电源必须有电且至少承担一台WORK、未被方式4关闭的RRU，只有静态耗电不算工作。`_failure()`按既有顺序检查覆盖、可选容量、六源。最后事件可以失效，之前必须连续有效。

`independent_validator.validate_trace()`从数据和日程独立恢复业务、PRB、功率、能量及耗尽事件。其`_evaluate_independent()`刻意不调用正式`allocate/_snapshot`，防止同一实现错误双方同时通过；这部分重复不能为减少代码行数而合并。

## 4. 初解、搜索与改善

`worker()`先精确评价全部唤醒的保底日程，随后按原有累计预算比例运行：25%前`initial_repair.repair_initial()`；45%前`joint_takeover.search_joint()`；65%前`joint_repair.extend()`；剩余`cleanup.cleanup()`。比例、候选数、宽度与容差均未调整。

经典方法按单组排序后枚举优选双/三组；多组方法逐层扩展集合，允许暂时不可行的前缀，保留固定宽度的优质且有差异路径，可以超过三组。两者使用同一`GridScreen.screen()`静态筛选，再完整回放比较实际续航。`extend()`确实把多组机制用于后续失效，并非只修初始状态。细节见`ALGORITHM_GUIDE.md`。

`worker`内的`check/audited/keep`统一截止、核验和全局最好提交：只有完整可行、全部动作执行且续航严格增加才更新。父进程不接受超时完成的检查点，再从零回放最终核验。数据加载、搜索和最终审计分开计时。代码不使用随机搜索；墙钟截止仍会受机器运行速度影响。

## 5. 运行命令

在本目录运行，Python3.10及以上：

```powershell
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -v
python main.py solve --task 1 --budget 10
python main.py solve --task 2 --cap 250 --budget 10
python main.py replay --task 1 --schedule outputs/smoke/task1_60/schedule.csv
python main.py verify --task 2 --cap 250 --schedule outputs/smoke/task2_250_60/schedule.csv
python main.py viewer --task 1 --schedule outputs/smoke/task1_60/schedule.csv
python -B tools/check_portability_viewer.py
```

命令打印新输出路径，浏览器打开其中`replay.html`即可离线使用。`--out`可指定尚不存在的目录。`verified_feasible`才是找到完整可行解；`not_feasible_found`不能解读为数学不可行。单独的`independent_pass`也不能替代初始有效和全部动作执行条件。

本轮证据见`outputs/readability_audit/`：前哈希、模块映射、逐事件对照、确定性候选和评价顺序、25项测试日志、清理清单及实际台账。本轮删除量不累计此前清理。不要为重跑审计而重建垃圾目录。

## 6. 以后修改哪里

- 数据：先核对`provenance/`，修改唯一五表和manifest；不能加旧数据备用路径。
- 流量：`traffic.load_raw_traffic/allocate`，并让独立验证器独立复核；补守恒、零权重、开关路径测试。
- 规则/功耗：`rules.py`、`ReplayEngine._snapshot/_failure`及独立验证器。一些既有阈值仍内联，只改一个常量不保证全项目生效。
- 算法：先看`solver.worker()`阶段表，再定位`search/`方法；不要让静态筛选引入回放器没有的硬约束。
- 页面：`viewer_payload.build_payload()`管数值，`viewer.export()`管展示。

建议阅读：main → data_loader → traffic → rules → event_replay → independent_validator → solver → search两种方法 → cleanup → viewer。
