# 实时定位优化交付说明

版本 1.0 · 2026-11-28 · 对应《实时定位优化实施与验收方案》v1.0

本文档说明 `docs/live-localization-optimization-plan.md`（下称“方案”）在本轮的落地范围、
代码位置、实测数据、判定与回退方法。发布顺序仍按方案第 2 节的交接顺序：
**补点验收 → 帧身份与计时 → 真实帧差 → 预览与预处理 → 目标机联测**。

> 独立验收提出的七个问题（A1–A7）已整改，帧身份、计时、回放与报告口径以
> [验收整改交付说明](live-localization-optimization-remediation-delivery.md) 为准；
> 本文第 5.3 节的历史数值保留为线索，不再作为当前候选数据。

## 1. 结论摘要

| 工作项 | 交付 | 实测/证据 | 判定 |
| --- | --- | --- | --- |
| 1A 补点验收 | 合并入口重写：先按地图点身份与 1.5 px 像素冲突固定唯一观测数，再用候选位姿统计内点；新增活跃点支持率、中心距离、旋转夹角三条位姿一致性门限；保留 40 点/30%/覆盖/2.5 px 质量门槛与 1.02 改善规则；拒绝时记录首个原因与全部实测值 | 方案反例（50 活跃点 + 140 个 2.0 单位自洽错误点）：改动前**合并成功、相机中心跳动 2.000**，改动后拒绝，原因 `merge_active_support`、支持率 0.000；29/100 与 50/200 两组分母样本按 0.290 / 0.260 如实拒绝 | **采用**。自测 4 项新增，全部通过 |
| 1B 帧身份、计数与时钟 | `live_pipeline.py`：`Capture`/`Packet`/`FrameSlot`/`Counters`；采集端逐帧 `(generation, frame_id, capture_ns)`，覆盖计数与日志开关解耦；会话用采集 ID 差算 `gap`、采集时间差算 `dt`；`tracking_ms`/`frame_total_ms`/`grab_to_publish_ms` 单一写入方；日志格式版本 2 | 对账样例 4 采集 / 2 覆盖 / 2 发布 / 1 绘制，开与关详细日志逐项一致；同一组合键每指标恰一个样本（`duplicate_fields=0`）；改动前关闭日志时覆盖计数恒为 0 | **采用**。自测新增 3 项 |
| 2 真实帧差选档 | 光流 `gap` 改用同会话相邻已处理帧的采集 ID 差，历史仍按连续序号寻址；切会话清空预测基线 | 采集 ID 100→103：历史两槽、`gap=3`、`dt=100.0 ms`、`auto` 选保守档；连续静止帧第 2 帧起选 `21x21x3`；切会话后 `gap=1` | **采用**。自测 1 项覆盖三组输入 |
| 3 预览延迟创建 | 发布改为只读 RGB 视图，Tk 在绘制某帧时才建 PIL 图像；采集侧 DIB 缓冲区不出采集线程 | 定位线程每帧省 1.60 ms（60 Hz 档约 96 ms/s）；Tk 单次绘制 6.52 → 6.49 ms（无变化）；只读视图可直接转换 | **采用（单线程侧）**。真实窗口 A/B 待目标机 |
| 5a 预处理 | 实时入口与回放共用同一计时边界；回放支持 720p/1080p、交替 A/B | 720p 主指标 −6.3%，轮次范围重叠 → 未达 10% 门槛；1080p 主指标 −27.4%，范围不重叠 → 达门槛 | 720p **保留 `resize` 默认**；1080p 候选 `direct` **待目标机确认**后切默认 |
| 5b 设备实验（HAGS） | 触发条件、记录项与判定规则写入第 6 节 | 本机无“定位走 CUDA + 同卡游戏 + 可复现卡顿”的同时观测 | **待目标机验证**，不改变默认设置 |
| 60 Hz 发布与默认档 | — | 缺少真实窗口素材、录屏与独立锚点 | **待目标机验证**，默认档维持 30 Hz |

自测：`tools/live_selftest.py` **27/27 通过**（改动前 19 项；本轮新增 8 项，并修复 1 项
原本就失败的自测——它把测试日志写进仓库内目录，现改为系统临时目录）。
质量门槛（24 内点、30% 内点率、0.45% 覆盖、2.5 px 中位重投影）未改动；本轮新增的三条
合并一致性门限属于方案第 3 节要求的**新门限**，阈值与标定样本见第 5 节。

## 2. 交付物

| 类别 | 文件 | 说明 |
| --- | --- | --- |
| 新增 | `live_pipeline.py` | 帧身份、单槽投递与业务计数；采集、会话、回放共用 |
| 新增 | `tools/live_merge_calibration.py` | 合并门限标定：正常轨迹样本范围、阈值扫描、误拒统计、2.0 单位反例 |
| 新增 | `tools/live_merge_baseline_check.py` | 同一反例在改动前副本与当前实现上的对照（合并是否发生、中心跳动） |
| 新增 | `tools/live_report.py` | 离线日志聚合：按帧关联、状态分列、覆盖对账、失锁恢复 |
| 新增 | `tools/live_preproc_ab.py` | 预处理单变量 A/B：交替轮次、P95 中位数与范围、门槛判定 |
| 改造 | `live_hloc.py` | 合并验收（`merge_votes`/`fused_observations`/`assess_merge`）、采集 ID 与 `dt`、`tracking_ms`、状态化的追踪记录 |
| 改造 | `live_metrics.py` | 格式版本 2、字段归属表、每帧每指标单样本守卫、状态计数 |
| 改造 | `hloc_tracking.py` | `stats['gap']` 诊断字段 |
| 改造 | `point_cloud_live.pyw` | 采集/发布/绘制三处计时边界、计数与日志解耦、只读预览、延迟 PIL 转换 |
| 改造 | `tools/live_session_replay.py` | 发布层计时边界、`--height` 1080p、`--frame-step` 主动丢帧、逐轮汇总与 JSON |
| 改造 | `tools/live_bench.py` | 新增预览转换微基准（`[4]`） |
| 改造 | `tools/live_selftest.py` | 27 项自测；新增合并反例/正例/重定位、对账、采集 ID、计时边界、只读预览 |
| 记录 | `docs/records/2026-11-28/` | 本轮全部实测数据、原始 JSONL 与复跑命令（见第 5 节） |
| 回退 | `docs/backups/2026-11-28-live-optimization/` | 改动前源码副本与 `SHA1SUMS.txt`；同一份快照另存为 git 基线提交 |

## 3. 与方案的对应关系

| 方案条目 | 落地情况 |
| --- | --- |
| 3.1 两条入口 | `TrackingSession._accept`：有活跃位姿时只走 `_merge`，`track is None` 时走 `_passes_relocate`。拒绝合并只丢弃候选，位姿、点集、健康度基线不变（自测断言同一 `Track` 对象与中心不变）。 |
| 3.1 固定分母 | `merge_votes()` 先按地图点身份与 1.5 px 网格去重，活跃观测优先，重复观测只占一票；随后用候选相机模型与候选位姿投影，正深度、有限投影、≤4 px 计内点，失败项留在分母。 |
| 3.1 分别记录 | `assess_merge()` 同时给出 `support`（活跃点支持率）与 `ratio`（融合内点率），连同 `votes`/`inliers`/`shift_m`/`angle_deg`/`coverage`/`median_px`/`fused_points` 写入 `session.last_merge` 与 `merge_result` 事件。 |
| 3.2 位姿一致性 | 中心距离与旋转夹角用 `hloc_tracking.pose_delta` 计算；阈值 `MERGE_MIN_ACTIVE_SUPPORT=0.60`、`MERGE_MAX_CENTER_SHIFT_M=0.40`、`MERGE_MAX_ROTATION_DEG=4.0` 由 30 Hz 正常轨迹标定（样本范围见第 5 节），2.0 单位只作反例幅度。 |
| 3.3 质量门槛 | 候选 ≥40 观测、融合 ≥40 点、融合内点率 ≥30%、凸包面积 ≥ `max(6000 px², 0.45%×源图)`、中位重投影 ≤2.5 px，之后才检查“内点数或覆盖 ≥ 活跃轨迹的 1.02 倍”。 |
| 3 必须覆盖的反例 | `test_merge_rejects_shifted_duplicate_map`（2.0 单位）、`test_merge_fixes_denominator_before_inlier_count`（29/100、50/200）、`test_merge_accepts_same_pose_extra_points`（正例）、`test_relocate_entry_accepts_after_lock_loss`（恢复入口）。 |
| 4 帧身份 | `generation`、`frame_id`、`capture_ns` 由采集端产生，组合键贯穿槽、会话、发布、绘制；`(generation, frame_id)` 唯一发布一次新鲜位姿；切窗/切档后旧代帧在定位线程与 Tk 两处都被丢弃（`counters.skipped`、代际比较）。 |
| 4 sequence/gap/dt | 会话维护连续 `sequence` 供历史环寻址；光流 `gap` 用同会话相邻已处理帧的采集 ID 差；运动外推 `dt` 用两次采集的时间差；切会话清空预测基线。 |
| 4 capture_ms/slot_wait_ms | `capture_ms` 在采集线程测截取与必要转换；`slot_wait_ms` 从入槽时间戳到出槽；采集尝试/成功/覆盖/重复画面各自计数，重复画面用内容指纹估计并标注为估计值。 |
| 4 tracking/frame_total/grab_to_publish | `tracking_ms` 会话更新入口到返回；`frame_total_ms` 出槽到发布，只由发布层写；`grab_to_publish_ms` 采集开始到新鲜位姿发布；模型加载帧与无位姿帧按 `state` 单列，不进入端到端百分位。 |
| 4 gui_ms/grab_to_gui_ms | 只在 Tk 真正绘制新帧时记录，携带该帧组合键；重绘只增加 `draw_repeats`，旧位姿复显不增加有效位姿数。 |
| 4 对账样例 | 第 5 节第 2 小节；开/关日志各跑一次，业务计数一致。 |
| 5 预处理 | `--height 720/1080`、`--preproc resize/direct`、交替 `--rounds`；渲染在计时区外，从原始 RGB 就绪开始计时；转灰、缩放、提交用 RGB 转换计入 `preprocess_ms`；记录分辨率、匹配提交次数、预处理 P95、端到端 P95、有效 FPS。 |
| 5 预览 | 发布只读 RGB，Tk 绘制时建 PIL；验证缩放/最小化/停止/切窗/切档的代码判据见记录文件，真实窗口行为待目标机。 |
| 5 判定 | 以健康跟踪段 `grab_to_publish_ms` P95 为主指标、10% 幅度、≥3 轮、先按轮算 P95 再取中位数并给范围；范围重叠时追加同条件对照（720p 已追加到 5 轮），仍重叠则保留基线。 |
| 6 目标机验收 | 30/60 Hz、急转与长跑、60 Hz 发布、HAGS 四类用例的判据写入第 6 节，本轮无目标机素材，全部标记待验证。 |
| 7 复现与回退 | 复跑命令、阈值常量位置、单变量回退点与基线副本见第 7 节。 |

## 4. 关键实现说明

### 4.1 合并验收为什么先固定分母

改动前的分母取自“通过 4 px 检查并去重之后”的集合，于是内点率恒为 1.0，30% 门槛形同虚设；
同时它没有比较候选位姿与活跃轨迹是否一致，一个自洽但整体平移的错误候选只要点数够多，
就能通过 1.02 改善规则并把位姿带走。现在的顺序是：

1. `merge_votes()` 按地图点身份 + 1.5 px 像素冲突固定“待验证观测数”，活跃观测优先；
2. 用候选相机模型与候选位姿投影，正深度、有限投影、≤4 px 计内点，失败项留在分母；
3. 活跃点支持率、中心距离、旋转夹角三条一致性门限；
4. 候选/融合点数、融合内点率、覆盖、中位重投影；
5. 相对活跃轨迹的 1.02 改善。

每条失败都会写下第一个原因和那次判定的全部实测值，`merge_result` 事件因此可以直接回答
“为什么没合上”，而不是只知道次数。

### 4.2 时钟与计时边界

全链路仍用 `time.perf_counter`（`QueryPerformanceCounter`，100 ns）——本机
`time.monotonic` 是 15.625 ms 的 `GetTickCount64`，不足以描述 16.7 ms 帧周期。
本轮把“谁写哪个字段”固定下来：会话只写 `tracking_ms`，发布层只写 `frame_total_ms` 与
`grab_to_publish_ms`，Tk 只写 `gui_ms`/`grab_to_gui_ms`，`preprocess_ms` 由入口与
会话相加。`Trace.frame()` 对同一 `(generation, frame_id)` 的同一指标做去重并计数，因此
“每个指标每帧最多一个样本”由代码保证，而不是靠约定。

### 4.3 计数为什么和日志解耦

改动前覆盖计数写在 `if trace.enabled:` 分支内，关闭详细日志时永远为 0，正反对账无法成立。
现在 `FrameSlot` 自己数覆盖、丢弃与出槽，`Counters` 在采集/发布/绘制路径上无条件更新；
日志只读取这些数字。对账样例因此可以在“开日志”和“关日志”两种设置下逐项比较。

### 4.4 预览的像素所有权

采集线程的 DIB 缓冲区只在 `WindowCapture.grab()` 内部使用，返回的 RGB 是 `cvtColor`
新分配的数组；发布时再包一层只读视图（`live_pipeline.readonly`）。因此 Tk 可以安全地在
任意后续时刻把该帧转成 PIL 图像，而采集端下一次 `BitBlt` 不会改到它。历史环只保存
640×360 灰度，后台候选不持有发布数组。

## 5. 实测与判定

数据目录 `docs/records/2026-11-28/`；以下均为本机（Windows、RTX 3050 Laptop、
Python 3.11.18、OpenCV 5.1.0、pycolmap 4.2.1）合成平面场景实测，随机种子固定。

统一条件：输入为固定种子的合成平面（工作区没有原生录屏，见第 6 节），素材哈希不适用，
源码版本以 git 提交 `c6a8945` 与 `docs/backups/2026-11-28-live-optimization/SHA1SUMS.txt`
为准；每轮按 `--rate/--fps` 的节拍驱动，不做单独预热，片段开头重新定位期间的帧以
`state=no_pose` 单列、不进入 `fresh` 百分位；同一台机器、同一线程配置（采集 4 线程、
Torch ≤4 线程、后台匹配单 worker）交替运行。

**勘误（2026-11-28 整改）**：本节原写“日志设置除对账专项外均关闭”，实际归档的 16 份
A/B 日志头 `LIVE_TRACE` 全为 `LIVE_TRACE=1`，即**全部开启详细日志**。正文数据在这一真实
条件下产生，并非“关闭日志”的性能样本。第 5.3 节的数值随后又因整改 A2（源时钟）与 A4
（单次计时）重算，以
[整改交付说明](live-localization-optimization-remediation-delivery.md) 第 4 节为准；
本节保留为历史记录，不再作为当前候选数据。

### 5.1 补点验收

反例：`Scene(seed=5, points=(30, 20))` 首个慢移位姿，前 50 个观测为活跃轨迹，140 个候选
观测与相机中心同向平移 2.0 个地图单位（像素与旋转不变）。候选自身重投影 140 内点、
中位误差 0.000 px。

| 实现 | 是否合并 | 相机中心跳动 | 首个拒绝原因 |
| --- | --- | --- | --- |
| 改动前 | 是（融合 140 点） | **2.000 地图单位** | — |
| 改动后 | 否 | 0 | `merge_active_support`，支持率 0.000 |

标定（两条 30 Hz 轨迹、92 次申请、61 次通过）：支持率最小 0.943、中心距离最大 0.067、
旋转夹角最大 0.896°；冻结阈值 0.60 / 0.40 / 4.0 在通过样本上误拒 **0**。29/100 与
50/200 两组样本的实测内点率为 0.290 与 0.260，分别因点数下限与比例被拒。
详见 `docs/records/2026-11-28/live-merge-calibration.md`。

### 5.2 计数对账与帧身份

| 计数 | 关闭详细日志 | 开启详细日志 |
| --- | --- | --- |
| 成功采集 | 4 | 4 |
| 覆盖 | 2 | 2 |
| 出槽 | 2 | 2 |
| 有效发布 | 2 | 2 |
| 绘制 | 1 | 1 |

采集 ID 100→103：历史两槽、`gap=3`、`dt=100.0 ms`、`auto` 选 `31x31x4`；连续静止帧
第 2 帧起 `21x21x3`；切会话后 `gap=1` 且预测基线清空。详见
`docs/records/2026-11-28/live-pipeline.md`。

### 5.3 预处理 A/B

| 输入 | 主指标 `grab_to_publish_ms` P95 | 轮次范围 | 预处理 P95 | 有效 FPS | 判定 |
| --- | --- | --- | --- | --- | --- |
| 720p（5 轮） | 18.02 → 16.89 ms（−6.3%） | 16.42–22.21 / 15.36–19.65，**重叠** | 4.25 → 0.97 ms | 56.04 → 56.42 | 未达门槛，**保留 `resize`** |
| 1080p（3 轮） | 25.95 → 18.83 ms（−27.4%） | 25.01–26.85 / 17.83–18.99，**不重叠** | 15.22 → 4.22 ms | 42.58 → 46.11 | 达门槛，`direct` 更优，**待目标机确认** |

> **已被整改取代（2026-11-28）**：上面的数值用了墙钟定时的回放（A2）并把 `direct` 的
> RGB 转换计了两次（A4），只能作为历史线索。重算后的数据见
> [`remediation-preproc-ab.md`](records/2026-11-28/remediation/remediation-preproc-ab.md)：
> 720p 主指标 −12.5%（范围仍重叠，保留 `resize`）；1080p −32.5%（范围不重叠，`direct`
> 更优，待真实窗口确认）。结论方向一致，数值与“有效 FPS”口径不同。

720p 首组 3 轮为 −12.3% 但范围重叠，按规则追加到 5 轮后仍重叠，故按方案“保留基线”。
精度无退化（平移 P95 1.52→1.19 cm、转角 0.23→0.15°；1080p 1.13→0.84 cm、0.19→0.09°）。
详见 `docs/records/2026-11-28/live-preproc-ab.md`。

### 5.4 预览

定位线程每帧省 `fromarray` 1.60 ms（P95 2.82 ms），60 Hz 档约 96 ms/s；Tk 单次绘制
6.52 → 6.49 ms，实际成本不变（它本来就要缩放与 `PhotoImage`）。详见
`docs/records/2026-11-28/live-preview.md`。

### 5.5 判定汇总

| 项 | 采用 / 回退 / 待验证 | 依据 |
| --- | --- | --- |
| 验收整改（A1–A7） | 采用 | A1–A6 本机通过、A7 代码通过交互待验，见[整改交付说明](live-localization-optimization-remediation-delivery.md) |
| 合并验收（1A） | 采用 | 强反例由“合并成功”变为“拒绝且保留轨迹”，正常样本误拒 0 |
| 帧身份与计时（1B） | 采用 | 对账样例开/关日志一致；每指标单样本；旧缺陷（覆盖计数、双写 `frame_total_ms`）修复 |
| 真实帧差（2） | 采用 | 三组输入（连续、丢帧、切会话）行为符合方案 |
| 预览（3） | 采用（定位线程侧） | 1.60 ms/帧节省，显示侧成本不变；真实窗口行为待验证 |
| 预处理 `direct`（720p） | 回退（保留 `resize`） | 主指标未达 10%，轮次范围重叠 |
| 预处理 `direct`（1080p） | 待目标机确认 | 合成回放达门槛且范围不重叠，但主指标口径要求真实窗口 |
| 60 Hz 发布 / 默认档 / HAGS | 待目标机验证 | 无真实素材、录屏与同卡负载观测 |

## 6. 未完成项与目标机验证

| 用例 | 状态 | 需要的记录与裁决 |
| --- | --- | --- |
| 真实窗口 30/60 Hz（静止/慢移/快移/急转） | 未做 | 同一原生 60 FPS 录屏、30 Hz 隔帧等长片段；有效 FPS = 新鲜位姿唯一帧数 ÷ 完整片段时长 |
| 急转与 10 分钟长跑 | 未做 | 急转 ≥10 次，报告失锁次数、恢复 P95、最长中断、未恢复数；热态 10 分钟检查队列、工作集、显存与界面响应 |
| 60 Hz 发布门槛 | 未做 | 连续可跟踪段真实采集 ≥59 FPS、有效位姿 ≥57 FPS、健康段 `grab_to_publish_ms` P95 ≤35 ms |
| 预览窗口行为 | 部分 | 代码判据已就位（`gui_ms`、`drawn`、`draw_repeats`、代际过滤）；需真实窗口执行缩放/最小化/停止/切窗/切档并观察撕裂与峰值工作集 |
| HAGS 条件实验 | 未做 | 仅当确认“定位走 CUDA + 游戏与定位共用 GPU + 后台匹配期间可复现卡顿”时启动；开/关各 ≥3 轮，主指标为匹配期间游戏帧耗时 P95，同时检查恢复 P95、有效 FPS 与精度 |
| 1080p 预处理默认档 | 待确认 | 目标机同一素材复跑第 5.3 节命令，主指标超 10% 且范围不重叠才改默认 |

在上述数据补齐前，60 Hz 发布、默认档与 HAGS 结论一律标记为“待目标机验证”；
已交付的正确性与计数修正不依赖这些数据，可独立验收。

## 7. 复现、回退与裁决记录

### 7.1 复跑

```powershell
.\.hloc-env\python.exe tools\live_selftest.py
.\.hloc-env\python.exe tools\live_merge_calibration.py --out docs\records\2026-11-28\merge-calibration.json
.\.hloc-env\python.exe tools\live_merge_baseline_check.py --out docs\records\2026-11-28\merge-baseline-counterexample.json
.\.hloc-env\python.exe tools\live_preproc_ab.py --height 720 --rounds 5 --json-out docs\records\2026-11-28\preproc-ab-720-r5.json
.\.hloc-env\python.exe tools\live_preproc_ab.py --height 1080 --rounds 3 --json-out docs\records\2026-11-28\preproc-ab-1080.json
.\.hloc-env\python.exe tools\live_bench.py --frames 120 --motion slow
.\.hloc-env\python.exe tools\live_report.py docs\records\2026-11-28\ab-720-slow-direct-r1.jsonl
```

方案第 7 节给出的两条回放命令同样可用（`--motion slow --seconds 12 --fps 60 --rate 60
--preproc resize|direct --seed 11 --rounds 3`）；`--height 1080` 是本轮新增的 1080p 输入。

### 7.2 回退点

| 范围 | 回退方式 |
| --- | --- |
| 全部改动 | `docs/backups/2026-11-28-live-optimization/`（含 `SHA1SUMS.txt`）或 git 基线提交 `738abd0`（本轮涉及的文件）；实现提交 `c6a8945`，文档与记录提交 `18797ee` |
| 合并验收（1A） | 恢复 `live_hloc.py` 的 `_merge` 与三条门限常量即可；门限另有用例可单独调 |
| 帧身份与计时（1B） | 恢复 `live_pipeline.py`、`live_metrics.py`、`point_cloud_live.pyw`、`live_hloc.py` 的对应提交；日志格式版本随头部一起回退 |
| 预览（3） | 把 `point_cloud_live.pyw` 的发布数组改回 PIL 图像、`Published.stamp_ns` 语义恢复；其余埋点不变 |
| 预处理 / LK / 快速 PnP / 档位 | 环境变量单变量回退：`LIVE_PREPROC=resize`、`LIVE_LK_PROFILE=31x31x4`、`LIVE_FAST_PNP=0`、`LIVE_RATE=30` |

### 7.3 记录格式与旧日志

日志头新增 `format`、`format_note`、`states`、`fields`（指标 → 写入方）。`format=2`
起每帧带 `(generation, frame_id, capture_ns)`，`frame_total_ms` 只有一个写入方。

**2026-11-28 整改后为 `format=3`**：头里另声明 `mode`（off/summary/detail）、
`clock_domains`（采集域与执行域）与 `counters`（队列计数定义）；摘要模式不写逐帧明细，
自动降级只发一次 `trace_degraded` 并记录分界帧。旧日志由 `tools/live_report.py` 按字段
解释并标注 legacy：v1 中会话与发布层都可能写 `frame_total_ms`，其百分位可能重复计数，
报告会显式提示；v3 的队列与逐帧身份判定分列（`queue` 与 `identity`），证据不足时给
`insufficient` 而不是“通过”。详见
[整改交付说明](live-localization-optimization-remediation-delivery.md)。

### 7.4 裁决记录

| 日期 | 项 | 决定 | 责任人 | 复测条件 |
| --- | --- | --- | --- | --- |
| 2026-11-28 | 合并验收门限（0.60 / 0.40 / 4.0） | 采用为候选阈值，待评审冻结 | 定位实施人提交、维护者冻结 | 换地图或换相机时重新标定并记录新版本 |
| 2026-11-28 | 720p `LIVE_PREPROC` | 保留 `resize` | 测试人 | 真实窗口 720p 复跑，主指标超 10% 且范围不重叠 |
| 2026-11-28 | 1080p `LIVE_PREPROC` | `direct` 候选，暂不改默认 | 维护者 | 目标机同一素材复核 |
| 2026-11-28 | 预览延迟创建 | 采用（定位线程侧） | 界面实施人 | 真实窗口观察显示延迟；恶化则回退 |
| 2026-11-28 | 60 Hz 发布、默认档、HAGS | 待目标机验证 | 维护者 | 第 6 节用例数据补齐 |

## 8. 评审与责任

实施人提交：变更范围（第 2 节）、前后数据（第 5 节与 `docs/records/2026-11-28/`）、
反例与日志位置、回退点（第 7 节）。

评审人核对：同一 seed / 同一时长 / 同一开关组合复跑；质量门槛未被改动；新增门限的样本
范围与误拒统计可复现；对账样例在开/关日志下一致；日志 `format=2` 且无重复指标样本。

维护者裁决：合并门限冻结、1080p 预处理默认档、60 Hz 发布与默认档调整、HAGS 结论。
任一门槛改动按方案第 7 节作为新版本处理，并在新口径下重跑基线与候选两侧。
