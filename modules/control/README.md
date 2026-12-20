# 脚本与鼠标控制模块

使用 `sky-control` Conda 环境。鼠标运动曲线工具迁自 `D:/mlpok/Documents/sky/Script`，源目录保留。

## 环境与启动

在框架根目录创建或更新环境：

```powershell
conda env update -n sky-control -f modules/control/environment.yml
```

双击 `start-studio.cmd` 打开三球鼠标轨迹工作台；也可以在框架根目录运行：

```powershell
.\modules\control\start-studio.cmd
.\modules\control\start-studio.cmd --check
```

1. 点击「开始 / 继续录制」，用鼠标连续点击不同的球。建议录几段不同距离和方向的移动。
2. 按 Esc 停止，点击「仿照录制轨迹」。白点会抽取一段完整录制，按新的起终点旋转和缩放，保留移动中的节奏和侧向偏移。空点会截断仿照片段，下一段从最后一次空点的位置开始，跳过起步前的原地等待。
3. 点击「保存录制…」导出 JSON，供下次打开或系统鼠标回放使用。

工作台在画布内仿照轨迹。录制需要包含一段实际移动，并以命中结束。当前目标若无法容纳这段轨迹，工作台会尝试其他片段或目标。带有原始鼠标事件的旧录制也可以直接打开。

## 文件与调用

- `aim_curve.py`：录制工作台、片段提取和轨迹投影。
- `mouse_curve.py`：读取工作台录制，让系统鼠标仿照其中的轨迹。
- `control.py`：现有导航命令记录器 `RecordingController`。
- `calibration.py`：镜头自动化校准任务，管理录制轨迹、分段转动、稳定相机观测、HLoc 校准请求、结果确认与取消。

从框架根目录导入后调用：

```python
from modules.control.mouse_curve import move_mouse

# 使用录制的真人轨迹移动系统鼠标到主屏幕绝对坐标，不点击。
move_mouse(800, 450, profile="my-recording.json")
```

调用时传入工作台保存的录制文件。如果所有录制片段投影后都越出屏幕或触及急停角落，调用会报错。导入模块不会打开窗口或移动鼠标。实际回放使用 PyAutoGUI，保留其角落急停检查。

`move_camera_horizontal` 复用相同的轨迹和回放时序，仅发送逐段水平相对位移。实时导航用它原地转动镜头，并从 HLoc 读取实际转角和新的测距结果。

## 自动化校准与 HLoc

自动化校准属于本脚本模块。`calibration.py` 中的 `CameraCalibration` 接收 `turn`、`check_input` 和 `send_command` 回调；框架处理 F11、连接 HLoc 工作进程并把返回事件交给 `feed(event)`，通过 `updates` 显示任务进度。脚本模块不导入框架或 `tools`。

开始时发送带唯一 `request_id` 的 `begin_calibration`，等待 HLoc 返回同编号的相机位姿，再由 `RecordedCameraTurn` 使用本模块 `Curve/点球录制-01.json` 分段水平转动。每段都读取 HLoc 实测转角以调整鼠标位移，直到该请求的 `calibration_state` 为 `complete`。旧玩家位置或旧距离不代表新校准成功；结束或中止时发送同编号的 `cancel_calibration`。

HLoc 负责相机定位、70° 判断、轨迹旋转中心拟合、局部地面高度和玩家脚下坐标，不使用屏幕中心射线测距。校准时站在地面保持静止；已有距离也能显式重新标定，校准中失锁保留本轮基准。脚本负责自动输入与等待结果，F11 和导航入口复用同一个 `calibrate_orbit`；拟合失败显示 HLoc 具体原因。测试位于框架 `tests/test_camera_calibration.py` 和 `tests/test_hloc_commands.py`，使用合成相机观测，不操作真实游戏。
