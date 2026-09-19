# 原共享数据 888 分钟离线回放包（历史归档）

本目录用于归档同事提供的 **2026-09-18 原共享数据离线回放包**，用于保留当时的结果、演示页面和最优性证据。

> **重要：本目录是历史结果，不代表当前 `data/current/` 数据与最新会议口径下的结果。**

## 1. 原包适用范围

原包自身说明的范围为：

- 数据集：`shared_2026-09-14`
- 上游数据提交：`54f10dc7ff4926bc9b77132813420fd77d8738b0`
- 不包含 energy overlay
- 一分钟离散检查
- 良好覆盖门限：-100 dBm
- 流量迁移接收门限：-120 dBm
- 至少 6 个工作电源
- PRB 超过 100% 不直接判失败，功耗计算时将 PRB 比例截断到 [0,1]

在该版本口径下，原包给出的结果为：

- 最后可行检查时刻：888 分钟（14 小时 48 分）
- 首次失败检查时刻：889 分钟
- 整数检查时刻上界：888 分钟
- 原包将该结果表述为“当前一分钟模型下的整数最优解”

以上结论仅针对原包冻结的数据和规则。

## 2. 与当前项目口径的差异

2026-09-18 后项目已根据最新会议讨论更新基础数据和规则，因此本目录不能直接作为当前版本的求解结果。

当前已确认的主要变化包括：

- 当前 `data/current/` 已保留区域范围内的内部非基础小区及其原始流量；
- 正式开始备电策略计算前，需要先完成一次基础流量迁移；
- 流量迁移 **不设置额外 RSRP 门限**，而原包使用了 -120 dBm 接收门限；
- table_6 中原负斜率异常已经修正；
- “工作电源”按当前会议口径统一为：电源已被唤醒，且名下至少存在一个未处于方式4载波关断状态的 RRU。

因此，888 分钟结论不应直接移植到当前数据版本。

## 3. 原包文件说明

原包包含：

- `评估器.html`：自包含离线回放页面，内嵌回放数据、脚本和样式；
- `evaluation.json`：详细评估结果；
- `schedule.csv`：888 分钟方案日程；
- `timeline.csv`：逐分钟时间线；
- `validation.json`：数据版本、规则和回放校验信息；
- `manifest.json`：原包文件 SHA-256 清单；
- `讲解稿.md`：演示讲解顺序及技术说明；
- `证据/`：最优性证明、精确上界、高精度回放和搜索记录。

其中 `评估器.html` 可以下载后直接用浏览器打开，无需联网；但原包明确说明，它是**已计算日程的离线回放**，导入新 CSV 后重新评估仍需要配套计算工具。

## 4. 当前仓库归档状态

目前已经归档到 GitHub 的内容包括：

- README 与原包说明；
- `manifest.json`、`validation.json`；
- `讲解稿.md`；
- `证据/888分钟最优性证明.md`；
- `证据/constructor_0.log`；
- `证据/decimal_replay_audit.json`；
- `证据/search_audit.json`；
- `证据/summary.json`。

以下体积较大的原始文件仍需从原 ZIP **原样上传**到本目录：

- `评估器.html`（3,531,858 bytes）
- `evaluation.json`（3,480,276 bytes）
- `schedule.csv`（23,034 bytes）
- `timeline.csv`（80,448 bytes）
- `证据/exact_upper_bound.json`（125,598 bytes）

上传完成后，本目录即可完整还原原离线回放包的核心内容。

## 5. 源代码说明

该压缩包没有包含生成评估器和重新计算新数据所需的完整源码。

`validation.json` 中记录过相关代码文件，例如：

- `scripts/evaluate_schedule.py`
- `src/backup_optimizer/model_engine.py`
- `src/backup_optimizer/independent_replay.py`
- `src/backup_optimizer/evaluator_view.html`
- `src/backup_optimizer/evaluator_presentation.html`

因此如果后续希望把该页面升级成可以适配当前数据的可维护前端，建议另外向原作者取得对应源码，再放入独立的 `tools/viewer/` 或 `frontend/` 目录；本目录只做历史结果归档。

## 6. 原包完整性与哈希说明

已根据原包 `manifest.json` 对**原 ZIP 内的全部文件**重新计算 SHA-256，检查结果全部与 manifest 一致。

几个主要文件的原始 SHA-256：

- `评估器.html`：`80e5a3e61cf86473724cd0fb6dd4fa274c0949fecddf1f9a345be164a8bc79e6`
- `evaluation.json`：`7638343aa6d5128975cfa2d67abbfa58babdc0244437cf99a05888f989031c52`
- `schedule.csv`：`8a95be047291cd36c8c8e58d99e69c4605631e43d0877c3fab5732f3303f1499`
- `timeline.csv`：`4fa991ebfe4bac992fb5ce777b8fc31c38ac91d58a97322d9699d7d457007c87`

注意：当前通过接口写入 GitHub 的部分文本副本可能发生换行符或 JSON 排版规范化，因此 **manifest 中的 SHA-256 用于核对原 ZIP 文件，不应直接拿来要求这些已整理的文本副本逐字节一致**。后续手工上传的上述五个原始大文件应保持原样，不要重新保存或格式化。

## 7. 归档原则

本目录中的原始结果文件原则上不修改其内容。若要基于当前数据重新计算，应生成新的结果目录，而不是覆盖本历史归档。
