# 实时定位验收整改交付说明

版本 1.0 · 2026-11-28 · 对应《实时定位验收整改设计》v1.0（A1–A7）

**受验基线**：`ac7d8a0`（独立验收记录所列问题版本）。**候选**：`014dc8f`（代码与工具），
本轮记录与文档随后同一提交链。本文按整改设计的复验矩阵逐项给出预期、实测与判定，
不改写历史验收结论。产品级门槛仍按[原实施方案](live-localization-optimization-plan.md)。

> **后续**：独立复验（[记录](live-localization-optimization-remediation-acceptance.md)）在本轮
> 候选上复现了新的假通过（`complete=false` 仍判绿、删一条明细仍判绿、伪造失锁事件仍退出 0、
> 摘要模式仍写逐帧镜像、清屏仍绕过节流等）。A1、A2、A5、A6、A7 的判定已由
> [二次整改复签说明](live-localization-optimization-resign-delivery.md) 取代；A3、A4 维持本文结论。

## 1. 结论摘要

| 编号 | 整改 | 判定 | 证据 |
| --- | --- | --- | --- |
| A1 | 合并、失锁、恢复、后台事件改用采集键 `(generation, frame_id, capture_ns)`，会话序号单列；失锁事件另存 `last_valid_frame_id` | **通过** | 自测 + 4 份真实回放：事件键全部落在已处理帧内，16/16 带序号与采集时间 |
| A2 | 回放分离源时间与执行时间：源时刻 `round(i×10⁹/f)`、固定目标调度、迟到单独记录、有效 FPS 用片段时长、墙钟吞吐单列 | **通过** | 3 s/10 FPS/步长 3：`gap=3`、`dt=300 ms`、片段 3.0 s、有效 0.667＝2/3；慢移/快移/急转各一份记录 |
| A3 | 发布层只在“本帧真的跑过 update”时合入会话分段；`pause()` 清空统计；逐帧镜像事件只对已跟踪帧写 | **通过** | 入口级用例（真实 `localization_loop` + 假 app）：加载/空截图/错宽高帧无 `lk_ms`/`pnp_ms`/`gap`/`tracking_ms`，也无伪造拒绝事件 |
| A4 | `rgb_factory` 只由会话计时一次；入口、会话内部、factory 三段相加一次 | **通过** | 注入 2/1/5 ms：本帧 `preprocess_ms=8.08 ms`（重复计时会得到 13.97 ms）；`resize` 不调用 factory |
| A5 | 队列守恒（`offered/dropped/overwritten/delivered/discarded/queued`）与逐帧身份两条独立判定；“成功采集−覆盖=出槽”作废 | **通过**（无窗口部分） | 加载预览 `published=0, drawn=1` 判 `pass`；人为破坏计数判 `fail`；摘要模式判 `insufficient`；真实日志队列与身份均 `pass` |
| A6 | 日志三模式（关/摘要/详细）；摘要模式不构建、不序列化、不入队逐帧明细；降级一次事件带分界帧；`format=3` 声明时钟域与计数定义 | **通过** | 自测四模式业务计数一致；摘要日志 0 条逐帧记录、队列 `pass`、身份 `insufficient`；旧日志按字段解释 |
| A7 | 同代空帧清屏一次（不受节流、单独计数），恢复帧即使最后一包也绘出，旧代忽略，重绘不计新画面 | **代码通过，交互待验** | 状态机用例覆盖清屏/重复空帧/节流待绘/恢复/旧代/重绘；真实窗口最小化与切窗未执行 |

自测：`tools/live_selftest.py` **35/35 通过**（基线 27 项，本轮新增 8 项，覆盖 A1–A7 与
入口级 A3）。本轮没有改动三条合并一致性阈值，也没有重开“2.0 个地图单位重复场景”的算法设计，
该用例保留为回归测试。

## 2. 与整改设计逐条对应

| 设计条目 | 落地位置 |
| --- | --- |
| 2 A1 | `live_hloc.HistoryEntry` 保存整个 `Capture`；`_trace_merge`、`_update_lock`、`_submit`、`_reap`、`_maybe_supersede` 全部按采集键写事件，`sequence` 单列 |
| 2 A3 | `live_pipeline.publish_frame_stats()` 是唯一组装处；`point_cloud_live.localization_loop` 用 `updated` 标记是否合入；`TrackingSession.pause()` 清空 `last_stats` |
| 2 A4 | `live_pipeline.match_factory()`（不计时）+ 会话 `_submit` 独占计时 + `merge_session_stats()` 相加一次；两个入口的 factory 都不再套 `Span` |
| 3 A2 | `tools/live_session_replay.py` 的 `source_offsets()`、固定目标调度、`schedule_lag_ms`、`effective_source_fps()`、`wall_fps`/`overrun_s` 分栏；`Capture.capture_ns` 改为源时刻 |
| 4 A5 | `live_pipeline.FrameSlot` 的 `offered/discarded/clear()`；`App.close()` 先停生产者再取快照；`tools/live_report.py` 的 `queue_verdict()`/`identity_verdict()` 两条判定 |
| 4 A6 | `live_metrics.Trace` 的 `off/summary/detail`、一次性降级与分界帧、`format=3` 头（`mode`、`clock_domains`、`counters`）；入口的逐帧事件受 `trace.detail` 控制 |
| 4 A7 | `live_pipeline.PreviewState` + `App.poll()` 的 `draw/clear/idle` 分支、`cleared`/`drawn`/`draw_repeats` 计数 |
| 5 复验矩阵 | 见第 1 节与 `docs/records/2026-11-28/remediation/remediation-batch1.md`、`remediation-batch2.md` |

## 3. 计时、日志与兼容性

- **两个时钟域**：`capture_ns` 是采集域（回放喂源时刻），`time` 是执行域（写记录时的单调钟）。
  两者不相减；回放的 `grab_to_publish_ms` 是“原始 RGB 就绪 → 发布”的处理延迟，头里标
  `capture_cost: excluded`。
- **计数定义**写入每个日志头的 `counters` 字段，`offered/dropped/overwritten/delivered/
  discarded/queued` 的含义与守恒式一一对应；`published`、`drawn`、`cleared` 分别回答
  “有效位姿”“新画面”“清屏”三个问题，不能互相替代。
- **三种模式**：关闭日志不写文件；摘要模式保留直方图、状态、生命周期与异常事件，不写
  `record=frame`；详细模式才写逐帧明细。自动降级只发一次 `trace_degraded` 并记录分界帧，
  报告据此把逐帧身份判为 `insufficient`，队列判定仍可用结束摘要验证。
- **旧日志**：v1（无 `format`）按字段推断并提示 `frame_total_ms` 可能双写；v2 按字段解释；
  v3 有模式、时钟域与计数定义。历史 JSONL 不改写。

## 4. 性能数据（A2/A4 修复后重算）

按整改设计第 6 节第 1 条，旧分段数据作废并重跑。完整表格见
`docs/records/2026-11-28/remediation/remediation-preproc-ab.md`。

| 输入 | 主指标 `grab_to_publish_ms` P95 | 轮次范围 | 墙钟时长 / 吞吐 | 调度迟到 P95 | 判定 |
| --- | --- | --- | --- | --- | --- |
| 720p（5 轮） | 16.21 → 14.19 ms（−12.5%） | 14.82–18.53 / 11.49–16.10，重叠 | 12.05–12.25 s，55.3–57.6 fps | 0.9–240 ms | 未达门槛，**保留 `resize`** |
| 1080p（3 轮） | 23.38 → 15.79 ms（−32.5%） | 22.86–24.76 / 15.26–16.11，不重叠 | 13.41–14.81 s vs 12.05–12.22 s；46.6–51.0 vs 55.7–57.3 fps | 1274–2578 ms vs 332–362 ms | 达门槛，`direct` 更优，**待目标机确认** |

720p 下两条路径的有效 FPS（片段时长口径）几乎相同（57.58 vs 57.75），差异体现在逐帧处理和
迟到；1080p 下 resize 每帧约 23 ms 已超出 16.7 ms 节拍，累计落后 1.4–2.8 s，direct 仍能跟上。
默认开关 `LIVE_PREPROC` 本轮仍为 `resize`。

## 5. 未关闭项与放行边界

| 项 | 状态 | 说明 |
| --- | --- | --- |
| A7 真实窗口交互 | 待目标机 | 最小化、恢复、切窗、缩放、停止时的清屏与恢复需人工执行并记录 `cleared`/`drawn`/`draw_repeats` |
| A5 停机留包与加载预览（真实窗口） | 代码通过，交互待验 | `stop()` 清槽计入 `discarded`、`close()` 等待生产者到安全点，需在真实窗口复核 |
| 真实窗口 30/60 Hz、急转与 10 分钟长跑 | 待目标机 | 沿用原方案第 6 节判据 |
| 60 Hz 发布与默认档 | 待目标机 | 本轮不授权；默认 30 Hz、`resize` |
| HAGS | 条件项 | 仅在同卡 CUDA 竞争出现可复现卡顿时启测 |
| 合并阈值跨地图标定 | 待真实地图 | 0.60/0.40/4.0 仍是候选值 |

放行边界：A1–A6 的代码与工具可在本机复签；A7 单独签“代码通过、交互待验”；真实窗口发布
不由本文件授权。

## 6. 复现命令

```powershell
.\.hloc-env\python.exe tools\live_selftest.py
.\.hloc-env\python.exe tools\live_verify_trace.py docs\records\2026-11-28\remediation\ab-1080-slow-direct-r1.jsonl
.\.hloc-env\python.exe tools\live_session_replay.py --motion fast --seconds 3 --fps 10 --rate 30 `
    --frame-step 3 --lk-profile auto --json-out docs\records\2026-11-28\remediation\a2-step3.json
.\.hloc-env\python.exe tools\live_preproc_ab.py --height 720 --rounds 5 --out-dir .work\records `
    --json-out docs\records\2026-11-28\remediation\preproc-ab-720-r5.json
.\.hloc-env\python.exe tools\live_preproc_ab.py --height 1080 --rounds 3 --out-dir .work\records `
    --json-out docs\records\2026-11-28\remediation\preproc-ab-1080.json
```

## 7. 提交与回退

| 范围 | 提交 / 位置 |
| --- | --- |
| 基线（问题版本） | `ac7d8a0` |
| 整改代码与工具 | `014dc8f` |
| 整改记录与本文档 | 紧随其后的文档提交（见 `git log`） |
| 上一轮回退快照 | `docs/backups/2026-11-28-live-optimization/`（含 `SHA1SUMS.txt`） |
| 单变量回退 | `LIVE_PREPROC=resize`、`LIVE_LK_PROFILE=31x31x4`、`LIVE_FAST_PNP=0`、`LIVE_RATE=30`，日志 `LIVE_TRACE=0` |

写端与读端作为一组回退：`live_metrics.Trace`（写）、`tools/live_report.py`（读）、
`tools/live_verify_trace.py`（校验）三者的字段约定必须同版本；历史 JSONL 保留。

## 8. 签收记录（独立复验，2026-11-28）

本节是评审判定；§1 保留交付方原始声明。逐项证据、复签条件和复现命令见[独立复验记录](live-localization-optimization-remediation-acceptance.md)。

| 项 | 判定 | 备注 |
| --- | --- | --- |
| A1 事件帧号 | 未通过 | 正常路径一致，后台异常丢帧键；校验器漏检失锁错键。 |
| A2 丢帧回放时间 | 未通过 | 源 dt 正确；短执行未覆盖片段尾端，离线有效 FPS 缺失。 |
| A3 错帧分段数据 | 通过 | 异常、加载及无效帧不沿用前帧诊断。 |
| A4 预处理重复计时 | 通过 | 实时与回放均精确复现 8/3 ms。 |
| A5 对账与两条判定 | 未通过 | 缺帧和不完整摘要能判绿；明确队列失败也可能退出 0。 |
| A6 日志模式与降级 | 未通过 | 摘要仍逐帧写采集事件、丢 GUI 聚合，离线报告漏读摘要。 |
| A7 预览清屏与恢复 | 未通过；交互待目标机 | 清屏后立即重绘绕开 30 Hz，仍持有旧图引用。 |
| 工具链复签 | 不签 | 维持 30 Hz、`resize` 默认；不授权产品发布。 |

## 9. 勘误

上一轮交付说明 §5 的测试条件写作“日志设置除对账专项外均关闭”，但归档的 16 份 A/B 日志头
`LIVE_TRACE` 全为 `LIVE_TRACE=1`。真实条件是**全部开启详细日志**。第 4 节的数据在本轮
以同一条件（详细日志开启）重跑并记录；上一轮的分段数值仅作历史线索。
