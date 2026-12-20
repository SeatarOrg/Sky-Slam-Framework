# SkyFramework 客户端渲染 API v1.1

本页适合编写点云地图、目标框、悬浮面板或无界面客户端。完整方法、错误码及生命周期见 [JSON 通信协议 v1.1](SkyFramework-UI-API-v1.md)。本次新增 1 个方法和 3 个可选事件，共计 25 个方法、21 个默认事件和 6 个可选事件。

## 1. 选择渲染方式

在项目根目录启动常驻进程，持续并行读取 stdout 和 stderr。每行发送一个 UTF-8 JSON 对象并刷新。stdout 只读响应和事件。下文省略了无关事件，时间、编号及窗口句柄均为示例。

    conda run --no-capture-output -n sky-capture python -X utf8 -u -m tools.ui_api

收到 `system.ready` 后查询 `system.capabilities`。检查返回的 `renderers`、`methods` 和 `optional_events`。旧框架没有 `renderers` 时，不传新增参数，也不要订阅新增事件。未知事件会导致整批订阅失败。

| session.start 的 display.renderer | 窗口归属 | 视图行为 |
|---|---|---|
| `builtin`（省略时默认） | 框架创建 Python 内置窗口。原 BAT 仍走独立流程。 | F12、导航阶段和 `display.set_view` 切换内置窗口。 |
| `client` | 框架不创建可视化窗口。官方追光使用此模式。 | `display.changed` 表达逻辑视图，界面可以跟随，也可同时显示点云和检测框。 |
| `none` | 不创建可视化窗口，仍需真实可采集的目标窗口。 | 不处理 F12，`display.set_view` 返回 `VIEW_UNAVAILABLE`。快照中的 view 只保留初值。 |

三种模式都可订阅下述事件，均保留原有采集、模型调用、校准和导航检查。选择模式不会自动订阅事件。会话运行期间可通过 `session.status` 查询 `renderer`，空闲时为 `null`。内置窗口的 `display.acrylic` 对第三方界面的画法没有约束。

## 2. 发起一次观测

### 2.1 获取地图

调用 `map.list` 选择地图，再用唯一必填参数 `map_id:string` 获取资源。此方法只读，无事件，空闲时也可用。

```jsonl
{"type":"request","id":"m1","method":"map.resource","params":{"map_id":"yu_jing"}}
{"type":"response","id":"m1","success":true,"result":{"map_id":"yu_jing","format":"ply","coordinate_system":"map","cloud_path":"map/yu_jing/fused.ply"}}
```

| 返回字段 | 用法 |
|---|---|
| `map_id:string` | 与请求一致。异步加载结束时再次核对会话和地图。 |
| `format:string` | 当前为 `ply`。可读取顶点坐标和颜色，按需采样。 |
| `coordinate_system:string` | 当前为 `map`，与定位和 `target.list` 的目标坐标共用地图坐标系。 |
| `cloud_path:string` | 相对启动框架时的项目根目录，使用正斜杠。仅在本机加载一次，避免每帧读取。 |

未知地图返回 `MAP_NOT_FOUND`，文件不可用返回 `MAP_NOT_READY`。成功只表示找到文件。客户端负责解析 PLY，启动会话还需已有 HLoc 缓存。仅绘制目标框的客户端可以跳过资源请求。

### 2.2 订阅并启动

下例让框架自动查找窗口。也可用 `window.list` 获取 `window_id` 后显式指定。收到订阅成功响应再启动，可获得第一批数据。

```jsonl
{"type":"request","id":"m2","method":"event.subscribe","params":{"subscriptions":[{"event":"hloc.result","max_fps":15},{"event":"yolo.result","max_fps":10},{"event":"window.geometry_changed","max_fps":30}]}}
{"type":"response","id":"m2","success":true,"result":{"subscriptions":[{"event":"hloc.result","max_fps":15},{"event":"yolo.result","max_fps":10},{"event":"window.geometry_changed","max_fps":30}]}}
{"type":"request","id":"m3","method":"session.start","params":{"mode":"observe","map_id":"yu_jing","display":{"renderer":"client","view":"hloc"}}}
{"type":"response","id":"m3","success":true,"result":{"session_id":"s1","state":"starting"}}
```

`max_fps` 为可选正整数，默认上限如上。它限制事件推送，不改变推理频率。调整 `runtime.yolo_fps` 才会改变 YOLO 推理上限。订阅随进程保留，切换视图和取消任务都不会清除定位或检测订阅。

## 3. 窗口跟随

```jsonl
{"type":"event","event":"window.changed","session_id":"s1","seq":4,"timestamp":1797736800200,"data":{"window":{"window_id":"w1","hwnd":197132,"title":"光·遇","class_name":"TgcMainWindow","width":1920,"height":1080,"is_game":true,"foreground":true,"capturable":true,"reason":null}}}
{"type":"event","event":"window.geometry_changed","session_id":"s1","seq":5,"timestamp":1797736800201,"data":{"window_id":"w1","x":-1920,"y":40,"width":1920,"height":1080,"dpi":144,"visible":true,"minimized":false}}
```

- 默认事件 `window.changed` 的 `data.window.hwnd` 为本地 Win32 整数句柄，供跟随窗口和判断层级使用。会话请求仍使用字符串 `window_id`。不要缓存句柄用于下一次会话，也不要改变游戏窗口的父窗口、样式或层级。
- 可选事件 `window.geometry_changed` 在窗口确认后或会话中途订阅后提供初值，之后仅在变化时推送。`window_id:string` 关联窗口，`x / y` 是客户区左上角屏幕物理像素，可为负数。`width / height` 是客户区物理像素尺寸。`dpi` 是显示器有效 DPI。五项均为整数。
- `visible / minimized` 为布尔值。最小化、隐藏、关闭或分辨率不符可直接触发 `window.lost`。收到丢失或停止事件要立即隐藏界面，不要等待最后一次几何更新。使用 `window.focus_changed` 监听前台变化。

## 4. 实时结果

两类结果均携带整数 `frame_id` 和 `captured_at_ms`。前者是当前会话的采集帧编号，后者是根据采集时钟换算的 Unix 毫秒时间。外层 `timestamp` 是发送时间。两个模型独立运行，帧号可以跳跃，无需等待配对。只处理当前 `session_id`，按 `seq` 判断先后。推送限频和管道积压时按事件名保留最新结果，序号可能跳跃。

### 4.1 hloc.result

```jsonl
{"type":"event","event":"hloc.result","session_id":"s1","seq":41,"timestamp":1797736806200,"data":{"frame_id":1256,"captured_at_ms":1797736806140,"localized":true,"position":[12,3,-8],"camera_position":[12,3,-12],"direction":[0,0,1],"camera_right":[1,0,0],"distance":4,"points":156,"rotation_degrees":86.5,"orbit_error":null}}
{"type":"event","event":"hloc.result","session_id":"s1","seq":42,"timestamp":1797736806300,"data":{"frame_id":1260,"captured_at_ms":1797736806240,"localized":false,"position":null,"camera_position":null,"direction":null,"camera_right":null,"distance":null,"points":null,"rotation_degrees":null,"orbit_error":null}}
```

| 字段 | 类型与含义 |
|---|---|
| `localized` | 布尔值，表示该帧有可用玩家位置。为假时清除玩家标记。 |
| `position / camera_position` | 三个数的数组或 null，分别为玩家位置和相机中心。等待测距时可能仅有相机位置。 |
| `direction / camera_right` | 三个数的数组或 null，分别为地图坐标系中的视线方向和相机右方向。 |
| `distance` | 数值或 null，相机到玩家的距离，按地图单位解读。 |
| `points / rotation_degrees` | 整数或 null 的匹配点数，以及数值或 null 的转镜角度（度）。 |
| `orbit_error` | 字符串或 null，测距异常说明。 |

将玩家位置与点云顶点应用同一视图变换。方向向量只做旋转和投影，省略平移。相机朝向不等同于角色移动方向。

### 4.2 yolo.result

```jsonl
{"type":"event","event":"yolo.result","session_id":"s1","seq":43,"timestamp":1797736806310,"data":{"frame_id":1261,"captured_at_ms":1797736806260,"width":1280,"height":720,"detections":[{"class_id":0,"label":"player","score":0.986,"xyxy":[540,310,680,600]}]}}
```

`width / height` 为检测坐标空间的整数宽高。`detections` 是本帧完整数组，空数组立即清除旧框。每项含 `class_id:integer`、`label:string`、`score:number`（置信度）和 `xyxy:number[4]`（左、上、右、下）。左上角为原点，向右和向下为正。类别编号由当前模型定义。

显示和计数优先使用同帧的 `overlay` 数组，缺少此字段时使用 `detections`。两者使用相同的坐标空间和字段。`detections` 保留原始检测，`overlay` 将紧邻且尺度、底部位置相近的小红蜡烛合为一个外框，取组内最高置信度。不要同时绘制两个数组。

导航确认锁定后，`overlay` 中对应项带有 `"locked":true`，框线为橙色 `#FF9800`，其余为绿色 `#30F073`。每帧重新读取锁定状态。失锁、任务结束或距采集时间超过 350 毫秒时取消橙色高亮。

```jsonl
{"type":"event","event":"yolo.result","session_id":"s1","seq":44,"timestamp":1797736806410,"data":{"frame_id":1262,"captured_at_ms":1797736806360,"width":1280,"height":720,"detections":[{"class_id":6,"label":"player","score":0.98,"xyxy":[460,400,540,490]},{"class_id":0,"label":"small_red_candle","score":0.87,"xyxy":[618,361,628,375]},{"class_id":0,"label":"small_red_candle","score":0.91,"xyxy":[628,361,638,375]}],"overlay":[{"class_id":6,"label":"player","score":0.98,"xyxy":[460,400,540,490]},{"class_id":0,"label":"small_red_candle","score":0.91,"xyxy":[618,361,638,375],"locked":true}]}}
```

以示例的 1280×720 检测空间和 1920×1080 客户区为例，横纵各放大 1.5 倍，得到客户区物理像素框 `[810,465,1020,900]`。全屏坐标还需加客户区原点。WPF 在贴合客户区的覆盖层内绘制时，直接乘以 `ActualWidth / width` 和 `ActualHeight / height` 即可，避免重复换算 DPI。

## 5. 停止和资源清理

```jsonl
{"type":"request","id":"m4","method":"event.unsubscribe","params":{"events":["yolo.result"]}}
{"type":"response","id":"m4","success":true,"result":{"subscriptions":[{"event":"hloc.result","max_fps":15},{"event":"window.geometry_changed","max_fps":30}]}}
{"type":"request","id":"m5","method":"session.stop","params":{"session_id":"s1"}}
{"type":"response","id":"m5","success":true,"result":{"session_id":"s1","state":"stopping"}}
{"type":"event","event":"session.stopped","session_id":"s1","seq":53,"timestamp":1797736810200,"data":{"reason":"requested"}}
```

追光按采集时间在 1 秒后清除过期标记。低频客户端可根据订阅间隔调整。取消订阅、模型出错、会话结束或连接断开时应主动清理对应图层。停止会话后可以再次启动。退出客户端时调用 `system.shutdown`。

参考实现见 [JSON 收发](../modules/desktop/Services/FrameworkClient.cs)、[会话事件分发](../modules/desktop/Services/SessionService.cs)、[首页状态](../modules/desktop/ViewModels/HomeViewModel.cs)、[悬浮窗管理](../modules/desktop/Rendering/OverlayController.cs)、[点云视图](../modules/desktop/Rendering/CloudView.cs) 和 [检测框绘制](../modules/desktop/Rendering/DetectionView.cs)。
