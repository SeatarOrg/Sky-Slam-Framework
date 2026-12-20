# 实时定位整改 · 独立复验记录

2026-11-28。依据[整改设计 §5–6](live-localization-optimization-remediation-design.md)，核对[交付声明](live-localization-optimization-remediation-delivery.md)。基线 `ac7d8a0`，候选代码 `014dc8f`，受验工作树 `eaf216c`（验收开始时干净）。

**结论：部分通过。签收 A3、A4；不复签 A1–A6 工具链，不签 A7 预览。** 目标机交互不是唯一剩余条件：本机就能复现错误判绿。保持 30 Hz、`resize` 默认，不批准 60 Hz 发布或 HAGS 变更。

## 逐项签收

| 项 | 判定 | 独立实测与复签标准 |
| --- | --- | --- |
| A1 事件归属 | 未通过；正常路径通过 | 在完整详细归档中，339/339 个合并、失锁或恢复事件的代、帧号、采集时间和序号与帧记录一致。向后台 Future 注入异常，`backfill_result(error)` 却只剩 `generation=4`，请求帧 103、采集时间和序号 2 均丢失。把归档失锁事件改为不存在的代 999，验证器仍返回 0。复签需错误/过期分支也保留请求键，并能拒绝错误的锁事件及时间戳。见 `live_hloc.py:911,976`、`tools/live_verify_trace.py:45–73`。 |
| A2 回放时间 | 未通过；源帧选取通过 | 3 s/10 FPS/步长 3 的源 `gap=3`、`dt=300 ms` 正确。改为步长 30、后台延迟和抖动为零，只选首帧：源长仍为 3 s，墙钟 **0.007 s**，超程 −2.993 s。循环结束后未等片段尾端，后台恰好有工作不能替代等待。原步长 3 归档中有效数为 2，运行摘要是 2/3 FPS，离线却将时长、有效 FPS 均报为 `None`。帧写端把整型 `capture_ns` 覆盖成浮点；读端只认整数、把零时刻当缺值，也未使用声明的片段时长。复签需快跑不提前结束、迟到不重排源时刻、零有效为 0，且双时钟在两份报告一致；另列源域/执行域恢复时长。见 `tools/live_session_replay.py:179–190,242–251`、`live_metrics.py:379–384`、`tools/live_report.py:110–113,140–163`。 |
| A3 逐帧分段 | **通过** | 自测覆盖加载、空截图、错误宽高及恢复；独立在真实 `localization_loop` 的第 3 次更新注入异常，`direct`、`resize` 均发布 `error`，没有前帧的 LK、PnP、gap、tracking，也没有该帧的 `pose_rejected`。 |
| A4 预处理计时 | **通过** | 不靠 `sleep` 估时：在实时和回放两个真实入口的转换处注入 2/1/5 ms，保留实际计时与汇总逻辑。两个入口均得到 `direct` 提交帧 **8 ms**、不提交帧 **3 ms**，factory 各调用 1 次；`resize` 两帧均为 3 ms、factory 调用 0 次。此项只签计时归属，不签加速收益。 |
| A5 队列与身份 | 未通过；阻断自动签收 | 合法加载预览不再被误拒；但 `complete=false` 仍得双 `pass`，删掉 1 条 fresh 明细后仍得双 `pass`；同一键 `capture_missing` 却被绘出也通过。GUI 明细先到时，合法 fresh 延迟样本从 2 变 1。`trace_summary.dropped` 还会覆盖业务队列的同名字段，仅丢日志也可误报队列失败。摘要模式制造队列不守恒，报告为 `fail`，验证器退出码却为 0。复签需区分未完成、缺证据和确凿矛盾，分别对账可预览键、位姿键与结束计数，结果与记录顺序无关；任一明确 `fail` 必须反映在退出码。见 `tools/live_report.py:98,117–125,170–235`、`tools/live_verify_trace.py:71–76`。 |
| A6 日志模式 | 未通过；写端部分通过 | 自测确认摘要无 `record=frame`、强制降级边界一次。但在真实 `capture_loop` 上以假抓取器喂 3 次非空截图，摘要仍写出 **3 次 `frame_captured`、2 次 `frame_replaced`**；真实 `App.poll` 画出加载帧，`drawn=1` 却没有 GUI 直方图样本。归档摘要有状态和直方图，离线报告两者均为空。复签需停掉高频镜像而不是停掉 GUI 聚合，并让报告读取结束摘要、明确降级后哪些统计可用。见 `point_cloud_live.pyw:227–240,835–840`、`tools/live_report.py:117–125,150–159`。 |
| A7 预览 | 未通过；目标机另待验 | 连续空帧只清一次、最后一包可恢复、旧代不绘的状态机用例通过。但规定只有**清屏**豁免 30 Hz 节流：以 0/5/10 ms 喂有图/空/恢复，实际是 `draw/clear/draw`，相邻新图仅隔 10 ms；应为 `draw/clear/待绘`，到期无新包也绘恢复图。实际清屏分支隐藏了图，却仍持有旧 `preview_image`。先按原节流保留最新恢复包、清掉 Tk 图像引用，再验真实窗口最小化、恢复、缩放、切窗、停止。见 `live_pipeline.py:230–250`、`point_cloud_live.pyw:817–821,854–861`。 |

## 性能证据可以用到哪里

从候选的 16 份详细 JSONL 独立按 fresh 帧取 `grab_to_publish_ms`，先求各轮 P95，再取轮间中位数；**没有重跑 16 轮采样**。720p（每路径 5 轮）16.21 → 14.19 ms，−12.5%，范围重叠；1080p（每路径 3 轮）23.38 → 15.79 ms，−32.5%，范围分离，与交付表吻合。可以保留后者为目标机试验候选；不能由此证明真实窗口收益或稳定实时吞吐。重复场景回归也独立通过：50 个活跃点、140 个候选点，旧版接受并跳动 2.0 地图单位，候选因 `merge_active_support` 拒绝，支持率 0.0。阈值跨地图标定仍开放。

## 复现与下一次签收

- 仓库 Python 独立复跑：从 Git 导出的基线源文件 **27/27**；当前候选 **35/35**。两次均未使用真实游戏窗口、地图或 GPU 作为放行证据。
- [独立探针](records/2026-11-28/remediation-review/probe.py)及[本次标准输出](records/2026-11-28/remediation-review/probe-output.txt)随记录保留。探针在临时目录复制/变异输入，不改历史 JSONL；其中的 `pass`、退出码 0 是**被测工具的输出**，不是本次的签字。归档输入见[原始记录](records/2026-11-28/remediation)。

```powershell
.\.hloc-env\python.exe tools\live_selftest.py
.\.hloc-env\python.exe tools\live_merge_baseline_check.py
.\.hloc-env\python.exe docs\records\2026-11-28\remediation-review\probe.py
.\.hloc-env\python.exe tools\live_session_replay.py --motion fast --seconds 3 --fps 10 --rate 30 --frame-step 30 --lk-profile auto --latency 0 --jitter 0
```

复签顺序：先修 A5 的假通过与退出码，再补 A1/A2/A6 的写读一致性，用相同负例重验。A7 独立修复、单独签收。上述本机项通过以后，真实窗口 30/60 Hz、至少 10 次急转、10 分钟热跑及真实地图锚点仍须分别留证，不能以合成回放替代。
