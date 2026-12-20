# 实时定位二次整改复签说明

版本 1.0 · 2026-11-28 · 对应[二次整改设计](live-localization-optimization-resign-design.md)
与[独立复验记录](live-localization-optimization-remediation-acceptance.md)

**问题代码**：`014dc8f`（首轮整改交付，独立复验判定“部分通过”）。**候选**：本轮提交。
本文只回答一件事：复验记录里那些“错误证据也能通过”的路径是否已经关闭，并用同一批负例
重新验过。产品级门槛仍按[原实施方案](live-localization-optimization-plan.md)。

## 1. 结论

| 单元 | 判定 | 依据 |
| --- | --- | --- |
| A5 判定与退出码 | **通过** | 7 条假通过反例现在分别得到 `fail`/`insufficient` 与退出码 1/2；正常详细运行三项 `pass`、退出 0 |
| A1 事件归属 | **通过** | 后台异常分支保留请求的四元身份；伪造代换、时间、序号、缺字段的失锁事件全部判 `fail` |
| A2 回放时钟与报告 | **通过** | 快跑等到片段尾端（3 s 片段实测 3.00 s）、零有效为 0 FPS、离线时长与有效 FPS 取结束摘要的源时长、`capture_ns=0` 合法、保留字段不被分段覆盖成浮点 |
| A6 日志模式 | **通过** | 摘要模式不再写 `frame_captured`/`frame_replaced`；GUI 绘制样本照常聚合；报告读出结束摘要的状态与直方图 |
| A7 预览 | **代码通过，交互待验** | 0/5/10 ms 为 `draw/clear/待绘`，到期无新包也绘出；清屏释放 Tk 图像引用；真实窗口 T9 待目标机 |

自测 **46/46 通过**（首轮 35 项 + 本轮 11 项）。首轮旧 A7 断言“清屏后立即画”与设计相反，
已按 T8 改写，没有为保住 35/35 保留该缺陷。

## 2. T1–T9 矩阵

| 用例 | 内容 | 结果 | 证据 |
| --- | --- | --- | --- |
| T1 对账 | 合法摘要、缺期初/期末、结束计数不符、`complete=false`、逐键或多项明细缺失 | 通过 | `records/2026-11-28/resign/evidence-output.txt` 变异表；`test_judge_rejects_contradictions` |
| T2 身份 | 缺一条有效帧、同键两条、绘制无预览、绘制未处理键、先写绘制 | 通过 | 同上；`test_judge_is_order_independent…` |
| T3 证据可信度 | 缺摘要、`complete=false`、摘要模式、降级、丢条与矛盾并存 | 通过 | 变异表；`degraded.jsonl`；`test_log_modes_and_automatic_degrade` |
| T4 事件 | 正常、改代、改采集时间、改序号、缺字段、引用不存在的键、非键事件缺失 | 通过 | 变异表；`test_backfill_failure_keeps_the_request_key` |
| T5 CLI | 全通过退 0；摘要模式退 2；`--require queue` 退 0；任一已核项失败退 1 | 通过 | `evidence-output.txt`；本文件第 6 节命令 |
| T6 降级与摘要 | 摘要无逐帧记录、业务计数仍可核；降级一次事件带分界帧与序号；GUI 样本不随明细关闭 | 通过 | `degraded.jsonl`；`resign-summary.jsonl`；`test_summary_capture_loop…`、`test_preview_draws_loading_frame…` |
| T7 仓库回归 | 原 35 项保留（旧 A7 反转项按设计改写）；真实入口注入更新异常；两入口 2/1/5 ms 控钟；重复地图 2.0 单位反例 | 通过 | `selftest.txt` 46/46；`test_live_entry_states_carry_only_their_own_segments`（首次更新抛异常 → `state=error`，无上帧诊断、无伪造拒绝）；`test_replay_entry_counts_the_clock_once`；`test_merge_rejects_shifted_duplicate_map` |
| T8 预览本机 | 0/5/10 ms 图→空→恢复、连续空、待绘替换、旧代、缩放、停止 | 通过 | `test_preview_clears_on_empty_and_recovers`、`test_preview_clear_releases_tk_references` |
| T9 目标机 | 真窗口最小化/恢复/缩放/切窗/停止后重启 | **待目标机** | 本机无真实窗口，不做替代性声明 |

## 3. A5：三份证据、三档结论、退出码

`live_report.read_trace` 一次读完文件，分别回答三个问题；`live_verify_trace` 只调用它，
不再自带较弱的布尔条件。复核规则：

1. **先判断证据是否可信**：缺 `run_summary` 或 `complete=false` 时，依赖完整快照的等式
   不下“通过/失败”结论；摘要模式、运行中降级、丢条或写入错误使逐键证明不足，但不否定
   独立完整的业务快照；两条记录直接矛盾仍算失败。
2. **队列只看业务账**：`期初 + offered = dropped + overwritten + delivered + discarded + 期末`，
   且 `delivered = skipped + processed`；槽深只允许 0/1；回放不得声明物理槽或绘制。
3. **身份先合并后分类**：按 `K` 建 `process`/`draw` 索引，全部读完再比较
   `|process|=processed`、`|fresh|=published`、`|draw|=drawn`；绘制键必须有
   `preview_available=true` 的定位记录且每键最多一次；同键两条或状态冲突不被去重掩盖。
4. **日志自身的丢条**写 `trace_summary.trace_dropped`，不再占用业务 `dropped` 这个名字。

退出码：`0` 通过；`1` 任一已核项矛盾（包括摘要模式下的队列不守恒）；`2` 无矛盾但必需
项证据不足。多文件逐个判定后按“失败 > 不足 > 通过”合并。

## 4. A1、A2：事件与时钟

- **A1**：后台任务提交时冻结 `(generation, frame_id, capture_ns, sequence)`；成功、异常、
  过期、被替代都从该快照写事件。异常分支此前只剩 `generation`，现在与正常分支同源
  （`test_backfill_failure_keeps_the_request_key`）。`merge_result` 指向候选实际推进的帧，
  `lock_lost`/`lock_recovered` 指向确认切换的观测帧，最后可信帧另列。
- **A2**：源时长 `D=N/f`、第 `i` 帧源时刻 `round(i×10⁹/f)`；调度目标固定为 `W0+源偏移`，
  迟到只记 `schedule_lag_ms`；最后一帧提前完成时等到 `W0+D`（3 s/10 FPS/步长 30 实测
  墙钟 3.00 s、超程 0.00 s、`teardown_ms` 单列）；有效 FPS = `published/D`，零有效为 0，
  缺少正时长时不可计算；恢复时长同时给源域与执行域，未恢复记为未恢复而不是 0。

## 5. A6、A7

- **A6**：`Trace` 的三种模式在同一个同步边界里分配明细序号、决定是否接受明细；摘要模式
  不构建、不序列化、不入队 `process`/`draw` 记录，也不写 `frame_captured`/`frame_replaced`
  这类逐帧镜像，但在失败原因变化时写一条 `capture_state` 并累计。GUI 每次真实绘制都提交
  样本，由日志层决定是否落盘，因此摘要运行的 `gui_ms` 直方图仍有样本。结束摘要携带
  `trace_dropped`、写入错误、模式、分界帧、状态计数与分组直方图。
- **A7**：状态机保留三个独立事实（上次真实绘制时刻，初值为空而非 0；当前显示键；最新同代
  待绘包）。只有清屏豁免 30 Hz 间隔；恢复图不借清屏或换代重置绕开仍有效的间隔；清屏时解除
  画布绑定并释放 `PhotoImage` 与像素数组；缩放只重绘当前图，停止/切代撤销待绘。

## 6. 复现

```powershell
.\.hloc-env\python.exe tools\live_selftest.py
.\.hloc-env\python.exe docs\records\2026-11-28\resign\evidence.py
.\.hloc-env\python.exe tools\live_verify_trace.py docs\records\2026-11-28\resign\resign-detail.jsonl
.\.hloc-env\python.exe tools\live_verify_trace.py docs\records\2026-11-28\resign\resign-summary.jsonl
.\.hloc-env\python.exe tools\live_verify_trace.py --require queue docs\records\2026-11-28\resign\resign-summary.jsonl
.\.hloc-env\python.exe tools\live_report.py docs\records\2026-11-28\resign\resign-detail.jsonl
```

期望：自测 46/46；详细运行三项 `pass`、退出 0；摘要运行默认退出 2、`--require queue` 退出 0；
变异表与 `evidence-output.txt` 一致。

## 7. 格式 4 与旧日志

逐帧记录按角色分列：`record=process`（每个已处理键恰一条，含 `state`、`preview_available`
与本帧确实执行的分段）与 `record=draw`（实际画出新图才写，带 GUI 分段与同一键）。键与
时间戳走整数保留字段；结束摘要 `run_summary` 是业务计数的唯一来源。读取端兼容 v1–v4：
v3 的 `record=frame` 按状态分派到两个角色，缺新计数的文件只会得到 `insufficient`，不会被
“补齐”成通过；历史 JSONL 不改写。

## 8. 未关闭项

| 项 | 状态 |
| --- | --- |
| T9 真实窗口交互（最小化、恢复、缩放、切窗、停止后重启） | 待目标机 |
| 真实窗口 30/60 Hz、≥10 次急转、10 分钟热跑 | 待目标机 |
| 真实地图合并阈值标定 | 开放（0.60/0.40/4.0 仍为候选） |
| 60 Hz 发布默认档、HAGS | 未授权 |

放行边界：本机可复签 A5、A1、A2、A6 与 A7 的代码部分；真实窗口与真实地图结论不由本文件
授权。上一轮交付说明中与本文冲突的判定，以本文与变异表为准。

## 9. 签收记录（评审人填写）

2026-11-28 独立复验，HEAD `571660e`。§1–8 保留交付方声明，本次签字以[独立复签记录及反例](live-localization-optimization-resign-acceptance.md)为准。

| 项 | 判定（通过 / 未通过 / 待目标机） | 备注 |
| --- | --- | --- |
| A5 判定与退出码 | 未通过 | 同键绘制时间矛盾与缺失完整性标记仍能通过；多文件失败被不足覆盖。 |
| A1 事件归属 | 未通过 | 异常请求键已修，读端仍接受截断后相同的非整数纳秒。 |
| A2 回放时钟与报告 | 未通过 | 尾端等待已修，恢复源域应为 800 ms 却报 0。 |
| A6 日志模式 | 未通过 | 并发降级能发两次且边界后仍有明细，未知格式可签。 |
| A7 预览（T8） | 未通过 | 迟到旧代包阻塞到期的本代待绘图。 |
| A7 预览（T9 目标机） | 待目标机 | 本次未做真实窗口交互。 |
| 工具链复签（T1–T7） | 不签 | 设计 T1、T7 通过，T2–T6 未通过。 |
