# 玩家位置反推

玩家定位由 HLoc 自身管理，不依赖外层框架。`player_localization/geometry.py` 负责水平夹角、轨迹旋转中心和局部地面；`player_localization/tracker.py` 负责 70° 基准、三维偏移复用、相机位姿转换与输出。

`TrackingSession(executor, ground=None)` 创建独立的玩家跟踪器。每次 `update(frame, localizer, timestamp=采集时间)` 在当前帧相机位姿确定后，只计算一次玩家结果并附在 `Estimate.player`。异步匹配与光流追赶产生的中间位姿不更新玩家基准。省略时间戳时使用单调时钟；时间戳以秒为单位。相机位姿仍保留在 `Estimate.pose`。地面可显式传入 `GroundPlane(normal, offset)` 或 `MapGround(points)`；未传入时会话从 `Localizer.ground` 取得当前地图的地面估计器。

框架适配器只读取 `Estimate.player`，不维护第二份测距状态。框架地图显示玩家位置；HLoc 独立点云查看器继续显示相机位置。

## 算法

1. 首次成功定位，保存相机中心 `C0`、相机右方向 `r0`，持续收集朝向相隔至少 3° 的有效相机观测，最多保留 96 个，首个基准始终保留。首次校准前玩家位置为 `None`。
2. 每帧计算 `acos(clamp(dot(r0, r1), -1, 1))`。无横滚时，它只反映水平旋转，不受俯仰影响，也不依赖地图坐标轴方向。相对基准取较小夹角，范围 0°–180°；不是逐帧角度累加。
3. 相对角度达到或超过 70°，由相机向右轴的共同法向估计竖直方向 `n`，投影得到水平右方向 `r_i`，计算水平前方向 `f_i = r_i × n`。最小二乘求偏移 `a,b`，使 `C_i + a*r_i + b*f_i` 在各观测中尽可能重合，得到竖直旋转轴。计算使用相机位置变化与水平朝向，不要求画面中心指向玩家。
4. 检查是否存在共同水平旋转轴、相机是否实际绕中心移动，以及各观测推得的轴上点偏差是否超过水平半径的 10%。用旋转轴附近、相机下方的地图点拟合局部地面，与旋转轴相交得到玩家脚下位置。记录三维距离及相机坐标系中的三维偏移，成功后当前观测成为下一轮基准，清空旧轨迹。
5. 未到阈值或拟合失败时，已有偏移则计算 `P = C + R*offset`；未校准则等待。偏移包含侧向和高度信息，不能只保存距离后沿光轴推算。失败不覆盖基准、距离或偏移，当前失败观测不加入后续拟合。
6. 首次测距成功前，定位丢失、`pause()`、相邻采集间隔达到 1 秒，只清除当前输出，保留首次有效相机观测作为基准。恢复定位后继续与这个基准比较；达到 70° 即可尝试测距，不要求中间连续跟踪。拟合失败仍保留基准，等待后续有效观测。
7. 已有距离时，上述中断清除玩家当前位置与角度基准，保留距离，恢复定位即可计算玩家位置。时间戳倒退或重复仍清除角度基准。新建会话不继承旧基准或距离，应在切换地图时新建会话。

已删除 `screen_point` 和屏幕中心射线测距。`Ray.direction` 仅保留相机光轴用于朝向显示及确定向上符号。校准时玩家必须站在地面；地面高度使用地图中的局部平面，不把某条坐标轴的零高度当作地面。`GroundPlane` 方程为 `dot(normal, point) = offset`。地图地面点不足、覆盖范围太小或平面支持不足时明确报错。局部平台和其他水平表面仍可能误识别，实际窗口需要核对标记是否落在脚下。

校准观测之间要求玩家中心不变，包括丢失定位期间。相机位姿不能可靠分离玩家移动与相机绕转，更多观测用于检验轨迹一致性；精确相差 180° 的两个朝向不能唯一确定竖直轴，需要中间观测。首次只有一个相机位姿还不能确定玩家位置；失锁期间不发布当前位置。校准后的逐帧估算允许玩家移动，假设相机相对玩家的安装关系保持不变；缩放、遮挡和俯仰机构变化需要重新校准。距离使用地图单位，不保证是米。

## 自动化校准联动

`TrackingSession.begin_player_calibration(request_id)` 显式发起新校准，清除旧角度基准和轨迹，保留旧距离及偏移供当前位置估算。首个有效位姿建立新基准，状态从 `waiting_for_pose` 变为 `rotating`；校准期间失锁、暂停或长采集间隔保留本轮基准。达到 70° 且旋转中心与地面拟合通过后，状态变为 `complete`，更新距离、偏移、玩家位置和下一轮基准。

`cancel_player_calibration(request_id)` 只取消同一编号尚未完成的校准，清除本轮基准并保留旧距离；延迟到达的其他请求编号不会取消新校准。已经完成的状态保持至下一次开始请求或新建会话。时间戳倒退或重复仍重置角度基准。

F11 和导航脚本通过 HLoc 工作进程的标准输入发送逐行 JSON：`{"action": "begin_calibration", "request_id": "唯一编号"}`，结束或取消时发送同编号的 `cancel_calibration`。工作进程在处理相机帧的同一线程调用会话接口，再回传 `calibration` 确认事件。自动化只消费匹配本轮编号的 HLoc 结果，以持续的 `complete` 状态判断完成，不依赖短暂的 `position_source=orbit` 帧或脚本自行累计的测距次数。

自动化任务代码位于脚本模块 `modules/control/calibration.py`，负责录制鼠标回放、等待观测与任务取消。HLoc 仅提供校准状态和定位计算；框架负责按键、进程通信和状态显示。

## 输出

`Estimate.player` 是 `PlayerEstimate`，其 `to_dict()` 提供可 JSON 序列化的结果：

| 字段 | 含义 |
| --- | --- |
| `position` | 当前玩家三维坐标，首次测距前为 `None` |
| `camera_position` | HLoc 相机中心，始终与玩家坐标分开 |
| `direction` | 地图系中的相机光轴方向，不用于中心射线测距 |
| `distance` | 最近一次成功测得的相机到玩家距离 |
| `rotation_degrees` | 当前帧相对更新前基准的水平夹角 |
| `position_source` | `waiting_for_rotation`、`orbit_failed`、`orbit` 或 `distance` |
| `orbit_error` | 本帧重新测距失败原因，无错误时为 `None` |
| `points` | 当前相机定位使用的地图点数 |
| `orbit_revision` | HLoc 内部累计的成功测距次数，失锁不清零 |
| `calibration_id` | 最近一次显式校准请求编号，无请求时为 `None` |
| `calibration_state` | `idle`、`waiting_for_pose`、`rotating`、`complete` 或 `cancelled` |

定位失败时 `TrackingSession.update()` 返回 `None`。相机反投影失败时可保留相机 `Estimate`，但其 `player` 为 `None`。

## 测试

在本模块目录运行：

```powershell
conda run --no-capture-output -n hloc-sky python -B -m unittest discover -s tools -p "test_player*.py" -v
```

测试使用 NumPy、OpenCV 与 pycolmap 的合成位姿，覆盖偏心镜头、斜地面、地图杂点、地面缺失、70° 基准与失锁恢复，不加载 GPU 模型，不操作真实游戏。
