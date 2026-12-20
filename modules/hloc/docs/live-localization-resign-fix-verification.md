# 实时定位复签反例修复记录

2026-11-28。本文记录开发侧复测，不覆盖[独立验收记录](live-localization-optimization-resign-acceptance.md)，也不代签目标机。测试只读原归档，变异文件写入临时目录。

| 设计项 | 修复后可复现的行为 |
| --- | --- |
| T2/T4 身份 | 同键 process、draw 的 `capture_ns` 为 0 和 1 时身份失败；v4 事件时间戳 0.5、0.0、false 均不能冒充整数 0。原始加载预览仍通过。 |
| T3 签收 | 缺 `run_summary.complete` 不签，退出 2。失败文件与证据不足文件以任一顺序输入均退出 1。 |
| T5 双时钟 | 最后可信帧 100、确认恢复帧 104，源时长 800 ms、执行时长 1200 ms。归档缺业务源时长时使用头部声明的 8 s，226 个位姿得 28.25 FPS；两处均缺失则时长和有效 FPS 均为空。 |
| T6 日志 | 双线程在入队处争用，实际文件顺序为 process #1、draw #2、唯一降级事件 #2、结束摘要。降级后额外的处理仍进入直方图，高频事件不写。未知格式 99 即使只核队列也不签。 |
| T8 预览 | 当前代 B 排队后，到期轮询即使只见旧包或无包也绘制 B 一次。切换速率解除 Tk 图像绑定、撤销旧包和待绘引用，保留上次绘图时刻。 |

复跑（仓库根目录，PowerShell）：

```powershell
.\.hloc-env\python.exe tools\live_selftest.py -v
.\.hloc-env\python.exe tools\live_merge_baseline_check.py
```

结果：自测 50/50；50/140 点重复地图反例仍以 `merge_active_support` 拒绝 2.0 地图单位的跳变。未测目标机真实窗口交互、10 分钟热跑或 HAGS A/B。本次不改变 30 Hz、`resize` 默认配置，不声明帧率提升。
