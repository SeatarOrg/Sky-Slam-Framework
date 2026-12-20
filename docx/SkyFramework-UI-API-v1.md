# SkyFramework 界面与框架 JSON 通信协议 v1.1

> **v1.1 · 本地 JSON Lines 接口**。追光桌面端与第三方客户端使用相同的 25 个接口。新增内容见 [客户端渲染 API](SkyFramework-Rendering-API-v1.1.md)。专用入口为 [tools/ui_api.py](../tools/ui_api.py)。原有 BAT 和 `tools/live.py` 仍提供独立运行模式。示例中的编号与运行数据需要替换为实际响应值。

本协议只定义界面与框架之间的边界。采集、HLoc、YOLO、控制和导航模块沿用现有调用方式。客户端不需要访问工作进程、解析控制台文本或读写校准文件。

[接入与消息格式](#wire) · [生命周期](#lifecycle) · [25 个接口](#methods) · [事件字典](#events) · [错误处理](#errors) · [端到端示例](#flows) · [项目对应关系](#source)

<a id="wire"></a>

## 1. 连接与消息格式

### 1.1 接入步骤

1. 以项目根目录为工作目录，启动 `conda run --no-capture-output -n sky-capture python -X utf8 -u -m tools.ui_api` 并重定向标准流。已激活环境时可以直接运行 `python -X utf8 -u -m tools.ui_api`。第一版一个客户端独占一个进程，每个进程最多一个活动会话。入口继承调用者权限，不自行提权。
2. 持续并行读取 stdout 和 stderr。框架向 stdout 发出首条事件 `system.ready` 后，客户端查询 `system.info` 和 `system.capabilities`。主版本不兼容时停止接入，次版本差异按能力列表处理。
3. 在空闲状态枚举窗口、地图和目标，按需订阅进度。调用 `session.start` 后跟踪会话和模型事件。`system.ready` 仅表示通信可用。
4. 使用 `session.status` 恢复界面状态。需要结束任务、结束会话或退出进程时，分别使用 `task.cancel`、`session.stop` 或 `system.shutdown`。

### 1.2 传输约定

| 项目 | 约定 |
|---|---|
| 通道 | 客户端写入框架 stdin，框架向 stdout 写响应和事件。stderr 和 `logs/` 承载诊断日志，stdout 禁止混入日志、提示符或启动器输出。 |
| 分帧 | UTF-8 无 BOM，每行一个完整 JSON 对象，以 LF 结束，接收端兼容 CRLF。发送后立即刷新。字符串内的换行写成 `\n`。空行忽略。 |
| JSON | 键名和枚举区分大小写，禁止重复键、非有限数字、注释和批量请求。省略 `params` 等价于 `{}`。未声明的请求参数或类型不符返回 `INVALID_PARAMS`。 |
| 兼容 | 客户端忽略未知响应字段、事件名和事件扩展字段。未知状态显示为待确认，重新查询快照，不据此开放控制操作。 |
| 时间 | `timestamp` 为 Unix 毫秒整数，`*_ms` 为持续毫秒。使用 `seq` 判断事件顺序，不依赖系统时钟排序。 |
| 数据 | 位置为当前点云坐标系的三个有限数，距离为地图单位，速度为地图单位/秒，角度为度。未知值用 `null`，空集合用 `[]`。不通过 JSON 传图像帧。 |

### 1.3 三种消息

以下每一行都是独立报文，排列顺序不表示握手流程。接口示例中，第一行由客户端发送，第二行由框架返回。不同示例可独立阅读。

```jsonl
{"type":"request","id":"q1","method":"system.ping","params":{}}
{"type":"response","id":"q1","success":true,"result":{"pong":true}}
{"type":"request","id":"q2","method":"session.start","params":{}}
{"type":"response","id":"q2","success":false,"error":{"code":"INVALID_PARAMS","message":"缺少运行模式","details":{"field":"mode"}}}
{"type":"event","event":"system.ready","session_id":null,"seq":1,"timestamp":1797736800000,"data":{"protocol_version":"1.1"}}
```

| 消息 | 字段与约束 |
|---|---|
| 请求 `request` | `id` 为连接内唯一的非空字符串，`method` 为第 3 节中的完整方法名，`params` 为可选对象。 |
| 响应 `response` | 回显 `id`。`success` 为布尔值。成功时仅带 `result` 对象，失败时仅带 `error` 对象。无法提取有效编号时 `id:null`。 |
| 事件 `event` | `event` 为事件名，`data` 为对象。`session_id` 对进程级事件为 `null`，对会话及其任务事件为对应会话编号。`seq` 从 1 开始在连接内严格递增，跨会话不重置。`timestamp` 为发出时间。 |
| 错误 `error` | `code` 为稳定字符串，`message` 为可展示的说明，`details` 为补充对象，无补充信息时为 `{}`。界面根据 `code` 判断处理方式。 |

同一连接可有多个未完成请求。每个有效请求只返回一次响应，响应可以乱序，事件也可以穿插。按 `id` 配对响应。请求触发的首个状态事件在受理响应之后发出。查询只读，不额外触发事件。格式错误仅拒绝当前行，下一行仍能处理。

**请求、会话与任务编号**

`id` 关联一次请求与响应，`session_id` 关联一轮启动到停止，`task_id` 关联一次校准或导航到终态。三者都是不透明字符串，示例中的 `s1`、`t1` 仅为便于阅读。目标用 `map_id` 与整数 `target_id` 联合标识。同一连接内不要重用请求编号。超时后先查快照，重复提交一个新编号的启动请求可能产生新操作。

<a id="lifecycle"></a>

## 2. 会话、任务与输入焦点

| 对象 | 状态和转换 |
|---|---|
| 框架进程 | `system.ready` 后接受请求，可反复创建会话。`system.shutdown` 受理后拒绝新操作，清理完成后关闭 stdout 并退出。 |
| 会话 | 正常路径为 `idle → starting → loading → warming_up → running → stopping → idle`。`starting` 检查资源，`loading` 加载，`warming_up` 表示仍有模型在预热。启动阶段也允许停止。 |
| 降级与失败 | HLoc 和 YOLO 均就绪且无已知故障才进入 `running`。地图查看器就绪不会触发模型就绪。HLoc 可用但 YOLO 或查看器异常时可进入 `degraded`，保留可用功能。HLoc 退出、采集丢失等致命错误进入 `error → stopping → idle`。 |
| 模型 | 每个模型独立记录 `unloaded / loading / warming_up / ready / error / stopped`。查看器、模型和校准分别判断。 |
| 任务 | `accepted → waiting → running → completed`。无需等焦点时跳过 `waiting`。异常终态为 `failed`，取消路径为 `cancelling → cancelled`。一个任务最多发出一个终态事件。 |

- 会话受理后即分配 `session_id`。所有写入现有会话的请求必须携带该值，过期编号返回 `SESSION_MISMATCH`。只读快照默认查询当前会话，界面应丢弃已过期会话的异步结果。
- 校准和导航共用一个任务槽。等待焦点也占用任务槽。有任务时不排队，返回 `TASK_BUSY`。快捷键与 JSON 请求走相同检查和事件流程，按 Esc 取消当前任务。
- 两种启动任务的请求均支持可选对象 `execution`。`wait_for_focus` 为布尔值，默认 `false`。`timeout_ms` 为正整数，默认 10000，仅允许在等待开启时指定。计时从受理开始，仅限制等待焦点，不限制任务执行时长。
- 若游戏失焦且允许等待，框架发出 `task.waiting`，不抢焦点、不产生输入。回到游戏后重新检查窗口身份、模型、校准、目标及 WASD 状态，条件不满足则任务失败。等待超时返回任务失败 `TIMEOUT`。任务执行中失焦时停止输入并取消，绝不自动续跑。
- `session.stop` 先取消任务并释放输入，再关闭采集、模型和显示资源。发出 `session.stopped` 后方可重新启动。客户端关闭 stdin 或异常断开也触发取消、释放和退出，断线后不保证能收到终态报文。

<a id="methods"></a>

## 3. 接口索引

| 分组 | 接口 | 数量 |
|---|---|---:|
| 系统 | [`system.info`](#m1) · [`system.capabilities`](#m2) · [`system.ping`](#m3) · [`system.shutdown`](#m4) | 4 |
| 会话 | [`session.start`](#m5) · [`session.stop`](#m6) · [`session.status`](#m7) | 3 |
| 窗口 | [`window.list`](#m8) · [`window.detect`](#m9) · [`window.validate`](#m10) | 3 |
| 地图 | [`map.list`](#m11) · [`map.info`](#m12) · [`map.resource`](#m25) | 3 |
| 目标 | [`target.list`](#m13) | 1 |
| 模型 | [`model.status`](#m14) | 1 |
| 校准 | [`calibration.status`](#m15) · [`calibration.start`](#m16) | 2 |
| 导航 | [`navigation.check`](#m17) · [`navigation.start`](#m18) · [`navigation.status`](#m19) | 3 |
| 任务 | [`task.current`](#m20) · [`task.cancel`](#m21) | 2 |
| 显示 | [`display.set_view`](#m22) | 1 |
| 事件 | [`event.subscribe`](#m23) · [`event.unsubscribe`](#m24) | 2 |

下列示例中的请求与响应各占一行。除明确标注可选的请求参数外，其余均为必填。所有需要活动会话的接口在空闲时返回 `SESSION_NOT_RUNNING`。

<a id="m1"></a>

### 3.1 `system.info` 查询框架信息

**请求**　无需参数。连接就绪后随时可查。

**返回**　`name`、`protocol_version` 为字符串。`state` 为当前会话状态。`modes`、`modules` 是支持的模式名和模块名字符串数组。

**事件与边界**　无新事件。模块名表示框架能管理该模块，运行时是否成功加载由 `model.status` 确认。

```jsonl
{"type":"request","id":"r1","method":"system.info","params":{}}
{"type":"response","id":"r1","success":true,"result":{"name":"SkyFramework","protocol_version":"1.1","state":"idle","modes":["observe","navigation"],"modules":["capture","hloc","yolo","control"]}}
```

<a id="m2"></a>

### 3.2 `system.capabilities` 发现可用能力

**请求**　无需参数。建议连接后查询一次。

**返回**　`methods`、`default_events`、`optional_events` 均为完整字符串数组。`target_selection` 为 `first_only` 或 `by_id`，`views` 为可请求的视图枚举数组。v1.1 新增 `renderers` 数组，列出 `builtin`、`client` 和 `none`。

**事件与边界**　无新事件。客户端按返回值启用按钮。`first_only` 只允许目标文件中的第一项。地图、模型和目标的实时可用性还要另查。示例采用当前导航逻辑能支持的范围。

```jsonl
{"type":"request","id":"r2","method":"system.capabilities","params":{}}
{"type":"response","id":"r2","success":true,"result":{"methods":["system.info","system.capabilities","system.ping","system.shutdown","session.start","session.stop","session.status","window.list","window.detect","window.validate","map.list","map.info","target.list","model.status","calibration.status","calibration.start","navigation.check","navigation.start","navigation.status","task.current","task.cancel","display.set_view","event.subscribe","event.unsubscribe","map.resource"],"default_events":["system.ready","system.error","session.state_changed","session.stopped","window.changed","window.lost","window.focus_changed","map.loading","map.ready","model.loading","model.warmup","model.ready","model.error","task.waiting","task.started","task.progress","task.completed","task.failed","task.cancelled","calibration.changed","display.changed"],"optional_events":["navigation.progress","calibration.progress","log.message","hloc.result","yolo.result","window.geometry_changed"],"target_selection":"first_only","views":["hloc","yolo"],"renderers":["builtin","client","none"]}}
```

<a id="m3"></a>

### 3.3 `system.ping` 检查通信

**请求**　无需参数。启动或预热期间也应可用。

**返回**　`pong` 固定为布尔值 `true`。往返耗时由客户端自行计时。

**事件与边界**　无新事件。收到响应仅表明控制通道可用。模型状态和任务进度分别查询。

```jsonl
{"type":"request","id":"r3","method":"system.ping","params":{}}
{"type":"response","id":"r3","success":true,"result":{"pong":true}}
```

<a id="m4"></a>

### 3.4 `system.shutdown` 关闭框架进程

**请求**　无需参数。作用于整个独占连接，包括正在运行的会话。

**返回**　`state` 固定为 `shutting_down`，表示开始退出。

**事件与边界**　有活动会话时先走 `session.stop` 流程。无会话时直接清理。客户端持续读取到 EOF 并等待进程退出，不能将受理响应当作资源已释放。

```jsonl
{"type":"request","id":"r4","method":"system.shutdown","params":{}}
{"type":"response","id":"r4","success":true,"result":{"state":"shutting_down"}}
```

<a id="m5"></a>

### 3.5 `session.start` 启动会话

**请求**　仅 `idle` 时允许。参数如下，嵌套对象省略时用各字段默认值。

| 参数 | 类型 | 要求和默认值 |
|---|---|---|
| `mode` | string | 必填，`observe` 观测或 `navigation` 导航。启动导航模式不会自动移动。 |
| `window_id` | string | 可选，取自窗口接口。省略时按当前模式自动查找，失败返回 `WINDOW_NOT_FOUND`，API 模式不弹出选窗框。 |
| `map_id` | string | 观测必填。导航省略时取 `yu_jing`。只接受 `map.list` 返回的目录标识。 |
| `target_id` | integer | 仅导航可填。省略时使用目标文件第一项，作为 F10 和后续导航请求的默认目标。 |
| `display.renderer` | string | v1.1 可选，`builtin`（默认）创建内置窗口，`client` 由界面绘制，`none` 禁用显示及视图切换。后两种模式均不启动内置查看器。 |
| `display.view` | string | 可选，`hloc`（默认）或 `yolo`，控制初始视图。 |
| `display.acrylic` | boolean | 可选，默认 `true`，仅影响内置窗口，系统不支持时允许回退。 |
| `runtime.gpu_device` | string | 可选，默认 `auto`，或 YOLO 的 NVIDIA DirectML 适配器索引十进制字符串，如 `"1"`。不指定 HLoc CUDA 设备。 |
| `runtime.warmup_frames` | integer | 可选，正整数，默认每个模型 30 帧。 |
| `runtime.yolo_fps` | integer | 可选，正整数，默认 10，仅限制 YOLO 推理频率。 |

**返回**　`session_id` 为新会话编号，`state` 为 `starting`。

**事件与边界**　重复启动返回 `SESSION_ALREADY_RUNNING`。预检发现窗口、地图或目标无效时直接返回错误。受理后通过 `session.state_changed`、窗口、地图和模型事件反馈。异步失败见 `system.error` 或 `model.error`，原请求不再响应。`client` 模式由界面独立管理各个悬浮窗，模型不依赖客户端绘图成功。

```jsonl
{"type":"request","id":"r5","method":"session.start","params":{"mode":"navigation","window_id":"w1","map_id":"yu_jing","target_id":1,"display":{"view":"hloc","acrylic":true},"runtime":{"gpu_device":"auto","warmup_frames":30,"yolo_fps":10}}}
{"type":"response","id":"r5","success":true,"result":{"session_id":"s1","state":"starting"}}
```

<a id="m6"></a>

### 3.6 `session.stop` 停止会话

**请求**　必填 `session_id:string`。启动或运行期间均可调用。

**返回**　返回对应 `session_id` 和 `state:"stopping"`。

**事件与边界**　同一会话正在停止时重复调用返回同样的结果。空闲时返回 `SESSION_NOT_RUNNING`。等待 `session.stopped` 后可再次启动，控制进程和事件订阅保留。

```jsonl
{"type":"request","id":"r6","method":"session.stop","params":{"session_id":"s1"}}
{"type":"response","id":"r6","success":true,"result":{"session_id":"s1","state":"stopping"}}
```

<a id="m7"></a>

### 3.7 `session.status` 获取会话快照

**请求**　无需参数，空闲时也可查询。

**返回**　`session_id`、`mode`、`window_id`、`map_id`、`view`、`renderer` 为字符串或 `null`，`target_id` 是默认目标整数或 `null`。`state` 见第 2 节。`models` 为以模型名作键的状态字符串对象。`task` 为第 3.20 节定义的任务对象或 `null`。`last_error` 为最近会话错误对象或 `null`，下次启动清空。

**事件与边界**　无新事件。空闲时 `state="idle"`，`models={}`，除 `last_error` 外其余会话字段为 `null`。快照适合恢复界面及核实超时请求。

```jsonl
{"type":"request","id":"r7","method":"session.status","params":{}}
{"type":"response","id":"r7","success":true,"result":{"session_id":"s1","state":"running","mode":"navigation","window_id":"w1","map_id":"yu_jing","target_id":1,"view":"hloc","renderer":"builtin","models":{"hloc":"ready","yolo":"ready"},"task":{"task_id":"t2","kind":"navigation","state":"running","source":"api","target_id":1,"stage":"hloc_moving"},"last_error":null}}
```

<a id="m8"></a>

### 3.8 `window.list` 列出候选窗口

**请求**　无需参数，启动前即可调用。

**返回**　`windows` 为窗口对象数组，无候选时为 `[]`。后续窗口接口复用以下字段。

| 字段 | 含义 |
|---|---|
| `window_id` | 当前连接内的窗口引用字符串，窗口关闭或重建后失效。 |
| `title / class_name` | 窗口标题和类名字符串。 |
| `width / height` | 当前客户区宽、高，整数像素，无法读取时为 `null`。 |
| `is_game / foreground` | 布尔值，分别指识别为游戏候选、当前在前台。候选身份不授予输入权限。 |
| `capturable / reason` | 布尔值和原因码。可采集时原因是 `null`，否则为 `MINIMIZED`、`INVALID_RESOLUTION`、`AMBIGUOUS_WINDOW` 或 `WINDOW_NOT_CAPTURABLE`。 |

**事件与边界**　无新事件。列表可含不可采集的可见窗口。当前采集要求客户区 1920×1080，同标题同类名的窗口还需可区分。

```jsonl
{"type":"request","id":"r8","method":"window.list","params":{}}
{"type":"response","id":"r8","success":true,"result":{"windows":[{"window_id":"w1","title":"光·遇","class_name":"TgcMainWindow","width":1920,"height":1080,"is_game":true,"foreground":true,"capturable":true,"reason":null}]}}
```

<a id="m9"></a>

### 3.9 `window.detect` 自动选择候选窗口

**请求**　`mode:string` 可选，默认 `navigation`，可取 `observe`。可选 `title:string` 为非空精确标题，提供时只匹配该标题。

**返回**　`window` 为第 3.8 节的窗口对象。找到候选后仍需查看 `capturable`。

**事件与边界**　无新事件。无标题时导航优先查唯一游戏类名，再查已保存窗口和已知标题。观测使用上次选择。无唯一候选返回 `WINDOW_NOT_FOUND`，客户端可改用 `window.list`。本方法不开始采集。

```jsonl
{"type":"request","id":"r9","method":"window.detect","params":{"mode":"navigation"}}
{"type":"response","id":"r9","success":true,"result":{"window":{"window_id":"w1","title":"光·遇","class_name":"TgcMainWindow","width":1920,"height":1080,"is_game":true,"foreground":true,"capturable":true,"reason":null}}}
```

<a id="m10"></a>

### 3.10 `window.validate` 复查窗口

**请求**　必填 `window_id:string`，由枚举或检测获得。

**返回**　`window` 为刷新后的窗口对象。窗口仍存在但不符合采集要求时成功返回 `capturable:false` 及原因码。

**事件与边界**　无新事件。引用已失效返回 `WINDOW_NOT_FOUND`。启动会话时再次验证，不按旧句柄盲目复用窗口。

```jsonl
{"type":"request","id":"r10","method":"window.validate","params":{"window_id":"w1"}}
{"type":"response","id":"r10","success":true,"result":{"window":{"window_id":"w1","title":"光·遇","class_name":"TgcMainWindow","width":1280,"height":720,"is_game":true,"foreground":true,"capturable":false,"reason":"INVALID_RESOLUTION"}}}
```

<a id="m11"></a>

### 3.11 `map.list` 列出本地地图

**请求**　无需参数。

**返回**　`maps` 为地图摘要数组。`id` 是 `map/` 下的目录名字符串，`name` 为显示名称字符串，无别名时回退到目录名。`cloud_available`、`reference_ready`、`targets_available` 分别表示点云存在、HLoc 缓存就绪、目标文件可读。`target_count` 为目标总数整数，`modes` 为当前候选模式数组。

**事件与边界**　无新事件。可列出尚未就绪的地图，`modes` 允许为空。轻量枚举不保证点云与目标匹配。目录缺失返回 `MAP_NOT_FOUND`，空目录返回空数组。

```jsonl
{"type":"request","id":"r11","method":"map.list","params":{}}
{"type":"response","id":"r11","success":true,"result":{"maps":[{"id":"yu_jing","name":"遇境","cloud_available":true,"reference_ready":true,"targets_available":true,"target_count":6,"modes":["observe","navigation"]}]}}
```

<a id="m12"></a>

### 3.12 `map.info` 验证并查询地图详情

**请求**　必填 `map_id:string`。使用地图标识，禁止文件路径。

**返回**　`map` 为经校验的地图摘要，新增 `digest_match`（布尔值或 `null`） 表示目标文件与点云摘要是否一致，无法比较时为 `null`。`issues` 是错误码字符串数组，`modes` 仅列出验证通过的模式。

**事件与边界**　无新事件。地图不存在返回 `MAP_NOT_FOUND`。已存在但缓存未准备或目标不匹配时，查询成功并列出问题。目标不匹配禁止导航，若点云与缓存可用仍可观测。首版不在 API 中构建缓存。

```jsonl
{"type":"request","id":"r12","method":"map.info","params":{"map_id":"yu_jing"}}
{"type":"response","id":"r12","success":true,"result":{"map":{"id":"yu_jing","name":"遇境","cloud_available":true,"reference_ready":true,"targets_available":true,"target_count":6,"modes":["observe","navigation"],"digest_match":true,"issues":[]}}}
```

<a id="m13"></a>

### 3.13 `target.list` 查询地图目标

**请求**　必填 `map_id:string`。同名目标按整数 ID 区分。

**返回**　`map_id` 和按文件顺序排列的 `targets` 数组。每项包括 `id:integer`、`name:string`（检测类别）、`position:number[3]`、`condition`（省略时规范为 `none`，还可为 `zoom`）及 `supported:boolean`（当前版本支持选择该项）。

**事件与边界**　无新事件。没有目标文件时列表为空。文件与点云不匹配时返回 `MAP_MISMATCH`。`first_only` 下仅第一项可用，不可将其他 ID 静默替换为第一项。示例坐标四舍五入。

```jsonl
{"type":"request","id":"r13","method":"target.list","params":{"map_id":"yu_jing"}}
{"type":"response","id":"r13","success":true,"result":{"map_id":"yu_jing","targets":[{"id":1,"name":"small_red_candle","condition":"zoom","position":[-0.283511,-0.154179,4.134971],"supported":true},{"id":2,"name":"small_red_candle","condition":"none","position":[0.712896,-0.110801,4.084812],"supported":false},{"id":3,"name":"small_red_candle","condition":"none","position":[1.54221,-0.096763,4.017943],"supported":false},{"id":4,"name":"small_red_candle","condition":"none","position":[2.404403,-0.072747,3.701612],"supported":false},{"id":5,"name":"small_red_candle","condition":"none","position":[2.943112,0.068435,3.070982],"supported":false},{"id":6,"name":"small_red_candle","condition":"none","position":[0.736208,0.428472,2.022267],"supported":false}]}}
```

<a id="m14"></a>

### 3.14 `model.status` 查询模型状态

**请求**　可选 `model:string`，取 `hloc` 或 `yolo`。省略返回两个模型。需要活动会话。

**返回**　`session_id` 和 `models` 对象。每个模型包含 `state`、`backend`（`cuda`、`directml` 或 `null`）、`warmup.current` 和 `warmup.total`（非负整数帧数）、`error`（错误对象或 `null`）。

**事件与边界**　只读。变化由 `model.loading`、`model.warmup`、`model.ready`、`model.error` 各事件推送。预热进度允许跳帧，以真正的 `ready` 为准。

```jsonl
{"type":"request","id":"r14","method":"model.status","params":{}}
{"type":"response","id":"r14","success":true,"result":{"session_id":"s1","models":{"hloc":{"state":"ready","backend":"cuda","warmup":{"current":30,"total":30},"error":null},"yolo":{"state":"warming_up","backend":"directml","warmup":{"current":20,"total":30},"error":null}}}}
```

<a id="m15"></a>

### 3.15 `calibration.status` 读取校准可用性

**请求**　无需参数。需要已确定地图的活动会话。

**返回**　返回 `session_id`。`camera_distance.available` 表示当前地图的测距模型可用，`map_id` 标识对应地图。`view` 下左右系数为度/count。`movement.available` 表示移动校准可用，`speed` 为速度，`offset_deg` 为 W 方向相对镜头的角度。未测数值返回 `null`。

**事件与边界**　只读。测距结果按点云摘要关联，视角与移动参数跨地图复用。已有测距数据仍需按现场情况验证。结果变化见 `calibration.changed`。启动早期地图未确定返回 `MAP_NOT_READY`。

```jsonl
{"type":"request","id":"r15","method":"calibration.status","params":{}}
{"type":"response","id":"r15","success":true,"result":{"session_id":"s1","camera_distance":{"available":true,"map_id":"yu_jing"},"view":{"left_deg_per_count":0.186,"right_deg_per_count":0.19},"movement":{"available":true,"speed":0.721,"offset_deg":-7.48}}}
```

<a id="m16"></a>

### 3.16 `calibration.start` 启动一次校准

**请求**　必填 `session_id:string`、`type:string`。可选 `execution` 见第 2 节。

| type | 会话模式 | 与现有行为的对应关系 |
|---|---|---|
| `camera` | `observe` | 游戏窗口内按 F9 或 F11，转动镜头测距。 |
| `distance` | `navigation` | F9 距离校准，同时测水平视角系数。 |
| `movement` | `navigation` | F11 综合校准，按需测距，执行 W、S、W、S 移动并估计速度和偏角。 |

**返回**　`session_id`、`task_id` 和 `state:"accepted"`。

**事件与边界**　要求游戏窗口、HLoc 就绪、任务槽空闲。模式不符返回 `MODE_MISMATCH`。等待和运行情况由任务事件反馈，可订阅 `calibration.progress`。新参数生效时发出 `calibration.changed`。中止不会清除上一次成功的移动参数。

```jsonl
{"type":"request","id":"r16","method":"calibration.start","params":{"session_id":"s1","type":"movement","execution":{"wait_for_focus":true,"timeout_ms":10000}}}
{"type":"response","id":"r16","success":true,"result":{"session_id":"s1","task_id":"t1","state":"accepted"}}
```

<a id="m17"></a>

### 3.17 `navigation.check` 检查导航前提

**请求**　导航会话内调用。`target_id:integer` 可选，省略时用会话默认目标。

**返回**　返回 `session_id`、`target_id`、`available:boolean`、`checks` 和 `reasons:string[]`。所有检查通过时 `available=true` 且原因数组为空。

| 布尔检查项 | 失败时的典型原因码 |
|---|---|
| `window_ready`、`game_foreground`、`movement_idle` | `WINDOW_NOT_CAPTURABLE`、`GAME_NOT_FOREGROUND`、`MOVEMENT_NOT_IDLE` |
| `hloc_ready`、`yolo_ready` | `MODEL_NOT_READY` |
| `movement_calibrated` | `MOVEMENT_NOT_CALIBRATED` |
| `target_valid` | `TARGET_NOT_FOUND`、`NOT_SUPPORTED` 或 `MAP_MISMATCH` |
| `required_labels_available` | YOLO 就绪后仍缺目标类别、`player` 或 `Interaction`，返回 `MODEL_LABEL_MISSING` |
| `task_idle` | `TASK_BUSY` |

**事件与边界**　无新事件，无副作用。前提不满足仍是成功查询，原因码去重。模型未就绪时类别检查为 false，仅报告 `MODEL_NOT_READY`。预检不锁定资源。若唯一障碍是前台焦点，可调用带等待参数的启动请求。

```jsonl
{"type":"request","id":"r17","method":"navigation.check","params":{"target_id":1}}
{"type":"response","id":"r17","success":true,"result":{"session_id":"s1","target_id":1,"available":false,"checks":{"window_ready":true,"game_foreground":true,"movement_idle":true,"hloc_ready":true,"yolo_ready":true,"movement_calibrated":false,"target_valid":true,"required_labels_available":true,"task_idle":true},"reasons":["MOVEMENT_NOT_CALIBRATED"]}}
```

<a id="m18"></a>

### 3.18 `navigation.start` 导航到单个目标

**请求**　必填 `session_id:string`。可选 `target_id:integer` 默认用会话目标，仅本次任务有效。可选 `execution` 见第 2 节。

**返回**　返回 `session_id`、`task_id`、实际 `target_id` 和 `state:"accepted"`。

**事件与边界**　仅在导航模式可用。执行前重新检查第 3.17 节条件，失败时直接返回对应错误，等待期间才出现的失败通过 `task.failed` 报告。订阅 `navigation.progress` 获取具体阶段。相当于 F10，确认交互提示后会按一次 F。`zoom` 目标还要恢复定位。完成由 `task.completed` 确认，距离接近零不能代替完成事件。

```jsonl
{"type":"request","id":"r18","method":"navigation.start","params":{"session_id":"s1","target_id":1,"execution":{"wait_for_focus":true,"timeout_ms":10000}}}
{"type":"response","id":"r18","success":true,"result":{"session_id":"s1","task_id":"t2","target_id":1,"state":"accepted"}}
```

<a id="m19"></a>

### 3.19 `navigation.status` 读取当前导航进度

**请求**　无需参数。需要导航会话。

**返回**　`session_id` 和 `navigation`。无活动导航时后者为 `null`。活动时含 `task_id`、`target_id`、任务 `state`、`stage`、`step`（HLoc 前进步数，整数，从 0 起）和 `remaining_distance`（最近有效地图距离，暂无或视觉阶段不可用时为 `null`）。

**事件与边界**　只读。阶段含义见第 4 节。终态后快照返回 `null`，客户端需保存任务终态事件。

```jsonl
{"type":"request","id":"r19","method":"navigation.status","params":{}}
{"type":"response","id":"r19","success":true,"result":{"session_id":"s1","navigation":{"task_id":"t2","target_id":1,"stage":"hloc_moving","step":3,"remaining_distance":2.35,"state":"running"}}}
```

<a id="m20"></a>

### 3.20 `task.current` 查询当前任务

**请求**　无需参数。可在空闲时查询。

**返回**　`session_id` 无会话时为 `null`。`task` 无活动任务时为 `null`。有任务时含 `task_id`、`kind`（`camera / distance / movement / navigation`）、`state`、`source`（`api / hotkey`）、`target_id`（校准为 `null`）、`stage`（未开始时为 `null`）。

**事件与边界**　无新事件。快捷键启动的任务也有编号，可按编号取消。任务终态后释放任务槽。

```jsonl
{"type":"request","id":"r20","method":"task.current","params":{}}
{"type":"response","id":"r20","success":true,"result":{"session_id":"s1","task":{"task_id":"t2","kind":"navigation","state":"running","source":"api","target_id":1,"stage":"hloc_moving"}}}
```

<a id="m21"></a>

### 3.21 `task.cancel` 取消指定任务

**请求**　必填 `session_id:string`、`task_id:string`，必须同时匹配。等待焦点时也可取消。

**返回**　返回 `session_id`、`task_id` 和 `state:"cancelling"`。

**事件与边界**　取消期间重复请求返回相同状态。任务不存在或已经终结返回 `TASK_NOT_FOUND`，不影响后来的任务。清理输入后发出 `task.cancelled`，会话保持运行。若完成先于取消，以已产生的终态为准。

```jsonl
{"type":"request","id":"r21","method":"task.cancel","params":{"session_id":"s1","task_id":"t2"}}
{"type":"response","id":"r21","success":true,"result":{"session_id":"s1","task_id":"t2","state":"cancelling"}}
```

<a id="m22"></a>

### 3.22 `display.set_view` 指定当前显示视图

**请求**　必填 `session_id:string`、`view:string`。`hloc` 表示点云，`yolo` 表示检测框。

**返回**　返回 `session_id` 和已应用的 `view`。

**事件与边界**　`none` 模式始终返回 `VIEW_UNAVAILABLE`，不处理 F12。其余模式请求相同视图直接成功。`client` 模式切换到另一视图要求对应模型就绪，返回的是逻辑视图，客户端可同时绘制两种结果。视图不可用返回 `VIEW_UNAVAILABLE`。变化时发送 `display.changed`。F12 仍可切换。导航开始记录原视图，HLoc 阶段切点云，视觉阶段切检测框，结束时尽可能恢复原视图。手动选择保持到下一次阶段切换。切换视图不重载模型。

```jsonl
{"type":"request","id":"r22","method":"display.set_view","params":{"session_id":"s1","view":"yolo"}}
{"type":"response","id":"r22","success":true,"result":{"session_id":"s1","view":"yolo"}}
```

<a id="m23"></a>

### 3.23 `event.subscribe` 订阅可选事件

**请求**　必填 `subscriptions:object[]`，非空且事件名不重复。每项含必填 `event:string` 和可选正整数 `max_fps`（每秒最大推送次数，默认值见第 4 节）。

**返回**　`subscriptions` 返回本次操作后全部有效的可选订阅，含实际 `max_fps`。

**事件与边界**　按事件名增量添加或更新，相同设置可重复提交。先验证整批，再一次性生效。未知、默认推送或当前版本不提供的事件返回 `EVENT_NOT_SUPPORTED`。订阅随连接保留，跨会话有效。

```jsonl
{"type":"request","id":"r23","method":"event.subscribe","params":{"subscriptions":[{"event":"navigation.progress","max_fps":5},{"event":"calibration.progress","max_fps":2}]}}
{"type":"response","id":"r23","success":true,"result":{"subscriptions":[{"event":"navigation.progress","max_fps":5},{"event":"calibration.progress","max_fps":2}]}}
```

<a id="m24"></a>

### 3.24 `event.unsubscribe` 取消可选事件订阅

**请求**　必填 `events:string[]`，非空且不重复，每项为可选事件名。

**返回**　`subscriptions` 为剩余的有效订阅数组，清空后返回 `[]`。

**事件与边界**　已知但尚未订阅的事件忽略。未知或默认事件返回 `EVENT_NOT_SUPPORTED`，整批保持原样。成功响应后停止发送相应事件，已收到的数据由界面自行清理。

```jsonl
{"type":"request","id":"r24","method":"event.unsubscribe","params":{"events":["calibration.progress"]}}
{"type":"response","id":"r24","success":true,"result":{"subscriptions":[{"event":"navigation.progress","max_fps":5}]}}
```

<a id="m25"></a>

### 3.25 `map.resource` 获取本地点云资源（v1.1）

**请求**　必填 `map_id:string`，取自 `map.list`。允许在空闲时请求，无需活动会话或已构建的 HLoc 缓存。

**返回**　`map_id` 为请求的地图编号。`format` 固定为 `ply`，`coordinate_system` 为 `map`，`cloud_path` 为相对框架项目根目录的路径，使用 `/` 分隔。仅返回本地文件引用，不传输点云内容。

**事件与边界**　只读，无新事件。未知地图返回 `MAP_NOT_FOUND`。缺少可用点云文件返回 `MAP_NOT_READY`。文件格式由客户端读取时校验。会话启动仍需通过第 3.5 节的缓存检查。

```jsonl
{"type":"request","id":"r25","method":"map.resource","params":{"map_id":"yu_jing"}}
{"type":"response","id":"r25","success":true,"result":{"map_id":"yu_jing","format":"ply","coordinate_system":"map","cloud_path":"map/yu_jing/fused.ply"}}
```

<a id="events"></a>

## 4. 事件字典

下表只列 `data` 内的字段。每个事件都带第 1.3 节的完整外层。除标为可选的字段外均应出现。`Window`、`Task`、`Error` 分别复用第 3.8、3.20、1.3 节的结构。模型名为 `hloc` 或 `yolo`。同一会话启动时不同模型的事件可交错。

### 4.1 默认推送的 21 种事件

| event | data 字段 | 触发条件与处理 |
|---|---|---|
| `system.ready` | `protocol_version:string` | 控制进程准备好接收请求，连接内一次。 |
| `system.error` | `error:Error`、`fatal:boolean` | 框架异步错误。影响特定会话时外层带该会话编号，进程级故障为 `null`。`fatal` 表示对应作用域必须结束。 |
| `session.state_changed` | `previous:string`、`state:string` | 每次状态切换，包括 `idle → starting` 和最终 `stopping → idle`。 |
| `session.stopped` | `reason:string` | 会话最终事件，原因取 `requested / shutdown / error / disconnected`。先发任务终态，清理后再发此事件。 |
| `window.changed` | `window:Window` | 采集窗口确认。v1.1 在 `window` 中增加本地整数 `hwnd`，仅在此事件中给出，生命周期限当前目标窗口。 |
| `window.lost` | `window_id:string`、`error:Error` | 窗口消失、隐藏或尺寸不再符合要求，停止采集。 |
| `window.focus_changed` | `window_id:string`、`foreground:boolean` | 前台状态变化。等待焦点与执行中失焦按第 2 节处理。 |
| `map.loading` | `map_id:string` | 开始读取、校验地图与缓存。 |
| `map.ready` | `map_id:string` | 点云及与之匹配的 HLoc 参考数据已准备好。模型就绪另行判断。 |
| `model.loading` | `model:string` | 启动对应模型。 |
| `model.warmup` | `model:string`、`current:integer`、`total:integer` | 已处理的预热帧数和目标帧数，`0 ≤ current ≤ total`。 |
| `model.ready` | `model:string`、`backend:string` | 单个模型可以推理。需要全部模型时等待会话状态。 |
| `model.error` | `model:string`、`error:Error` | 加载失败、推理失败或工作进程异常退出。 |
| `task.waiting` | `task:Task`、`reason:"GAME_NOT_FOREGROUND"`、`timeout_ms:integer` | 已受理，等待游戏切回前台。等待超时也会产生任务终态。 |
| `task.started` | `task:Task` | 通过检查并实际开始，`task.state` 为 `running`。 |
| `task.progress` | `task_id:string`、`stage:string`、`message:string` | 阶段改变时提供简要提示，不把提示文字当作逻辑判断条件。 |
| `task.completed` | `task_id:string`、`kind:string`、`result:object` | 成功终态，按下表解读结果。 |
| `task.failed` | `task_id:string`、`kind:string`、`error:Error` | 失败终态，含受理后复检不通过、等待超时与执行异常。 |
| `task.cancelled` | `task_id:string`、`kind:string`、`reason:string` | 取消终态，原因取 `requested / escape / focus_lost / session_stop / disconnected`。 |
| `calibration.changed` | `camera_distance`、`view`、`movement` | 返回第 3.15 节快照中除 `session_id` 外的三个对象。恢复或更新有效参数时推送。 |
| `display.changed` | `view:string`、`source:string` | 切换视图成功，来源取 `api / hotkey / navigation / fallback`。 |

| task.completed 的 kind | result 约定 |
|---|---|
| `camera`、`distance` | `distance:number` 为本轮测得的镜头距离，视角系数由校准快照提供。 |
| `movement` | `speed:number`、`offset_deg:number`，与生效的移动校准值一致。 |
| `navigation` | `target_id:integer`、`interaction_sent:boolean`、`localization_recovered`（布尔值或 `null`）。已发送 F 不代表游戏服务器已确认奖励。`none` 无恢复要求时用 `null`，`zoom` 恢复成功才完成。 |

### 4.2 可选订阅的 6 种事件

| event | 默认上限 | data 字段 |
|---|---:|---|
| `navigation.progress` | 5 Hz | 第 3.19 节 `navigation` 对象的全部字段，包含 `task_id`、`target_id`、`state`、`stage`、`step`、`remaining_distance`。 |
| `calibration.progress` | 2 Hz | `task_id:string`、`kind:string`、`stage:string`、`current`、`total`（均为整数或 `null`）、`message:string`。无法估算总量时两个计数均为 `null`。 |
| `log.message` | 10 Hz | `level` 取 `debug / info / warning / error`，`component:string` 表示来源，`message:string` 为诊断内容。完整记录仍在文件中。 |
| `hloc.result` | 15 Hz | `frame_id`、`captured_at_ms`、`localized`、`position`、`camera_position`、`direction`、`camera_right`、`distance`、`points`、`rotation_degrees`、`orbit_error`。无解时坐标可为空。 |
| `yolo.result` | 10 Hz | `frame_id`、`captured_at_ms`、`width`、`height`、`detections` 和可选的 `overlay`。原始检测含 `class_id`、`label`、`score`、`xyxy`。绘制时优先使用同帧的 `overlay` 数组，已合并小红蜡烛组，锁定项额外含 `locked: true`。空数组清除检测框。 |
| `window.geometry_changed` | 30 Hz | `window_id`、`x`、`y`、`width`、`height`、`dpi`、`visible`、`minimized`。订阅后推送一次初值，其后按变化推送。 |

[实时渲染 API](SkyFramework-Rendering-API-v1.1.md) 给出了上述三种事件的类型、坐标变换、空值、有效期和完整报文。三者均独立于当前视图。发送积压时，每类只保留最新一条未写出的消息，`seq` 单调递增，允许跳号。

限频作用于连接上的每个可选事件名。超限时进度只保留最新值，日志可采样，不影响内部推理频率。请求响应、错误和任务终态不可被进度覆盖。终态后丢弃该任务待发送的进度。连接持续阻塞导致无法交付控制消息时，框架按断开处理，避免输入失控。

### 4.3 阶段枚举

| 适用任务 | stage | 含义 |
|---|---|---|
| 通用 | `checking`、`localizing` | 复查启动条件、等待稳定定位。 |
| 校准或导航 | `verifying_distance`、`calibrating` | 验证已有距离与方位，必要时重新校准。 |
| 移动校准 | `measuring_movement` | 测量 W、S、W、S 四段，`current` 是已完成段数，`total` 为 4。 |
| 导航 | `aligning`、`hloc_moving` | 对准目标、按地图定位移动。 |
| 导航 | `visual_searching`、`visual_approaching` | 视觉寻找、精确接近目标。 |
| 导航 | `interacting`、`recovering` | 确认提示后执行交互、按目标条件恢复定位。 |

阶段允许重复、跳过或回退。等待时 `stage` 允许为 `null`。任务完成以终态事件为准。以下示例来自不同事件片段。

```jsonl
{"type":"event","event":"model.warmup","session_id":"s1","seq":8,"timestamp":1797736801010,"data":{"model":"hloc","current":15,"total":30}}
{"type":"event","event":"model.ready","session_id":"s1","seq":9,"timestamp":1797736801510,"data":{"model":"hloc","backend":"cuda"}}
{"type":"event","event":"log.message","session_id":"s1","seq":10,"timestamp":1797736801520,"data":{"level":"info","component":"live","message":"[hloc] ready"}}
{"type":"event","event":"calibration.progress","session_id":"s1","seq":26,"timestamp":1797736820000,"data":{"task_id":"t1","kind":"movement","stage":"measuring_movement","current":2,"total":4,"message":"已完成两段移动测量"}}
{"type":"event","event":"task.completed","session_id":"s1","seq":31,"timestamp":1797736830000,"data":{"task_id":"t1","kind":"movement","result":{"speed":0.721,"offset_deg":-7.48}}}
{"type":"event","event":"display.changed","session_id":"s1","seq":42,"timestamp":1797736840000,"data":{"view":"yolo","source":"navigation"}}
```

<a id="errors"></a>

## 5. 错误处理

**受理前**，框架返回 `success:false`，不会创建任务。**受理后**，框架通过 `task.failed`、`model.error` 或 `system.error` 报告失败。用户主动取消对应 `task.cancelled`。响应超时不代表任务已停止。先查 `session.status`、`task.current` 和对应状态接口，切勿直接重复发送移动命令。v1 不提供历史回放，断线后无法据空闲状态推断上一任务是否成功。

| 错误码 | 触发条件和建议 |
|---|---|
| `INVALID_JSON` | 该行无法解析为合法 JSON，返回 `id:null`。检查编码、行边界和转义。 |
| `INVALID_PARAMS` | 消息结构、字段、类型、必填项或范围无效。可用 `details.field` 指出字段路径。 |
| `METHOD_NOT_FOUND`、`NOT_SUPPORTED` | 接口名未知，或该选项超出实现能力。刷新能力列表，检查目标是否可选。 |
| `EVENT_NOT_SUPPORTED` | 尝试订阅或取消未开放的事件。检查 `optional_events`。 |
| `SESSION_ALREADY_RUNNING`、`SESSION_NOT_RUNNING`、`SESSION_MISMATCH` | 会话冲突、没有会话或传入旧编号。重新获取会话快照。 |
| `MODE_MISMATCH` | 当前模式不提供该操作。需要切换模式时先停止再启动会话。 |
| `WINDOW_NOT_FOUND`、`WINDOW_NOT_CAPTURABLE`、`INVALID_RESOLUTION` | 窗口引用失效、不可采集或客户区尺寸不符。重新枚举并复查。 |
| `GAME_NOT_FOREGROUND`、`MOVEMENT_NOT_IDLE` | 游戏未在前台或 WASD 未松开。提示切回游戏并保持站定。 |
| `MAP_NOT_FOUND`、`MAP_NOT_READY`、`MAP_MISMATCH` | 地图不存在、缺点云或缓存、目标文件与点云不匹配。使用 `map.info` 定位问题。 |
| `TARGET_NOT_FOUND` | 目标 ID 不属于当前地图。重新获取列表。 |
| `MODEL_NOT_READY`、`MODEL_LOAD_FAILED`、`MODEL_EXITED` | 模型尚未就绪、加载失败或工作进程异常退出。检查模型快照和日志。 |
| `GPU_UNAVAILABLE`、`MODEL_LABEL_MISSING` | 设备不可用，或 YOLO 缺必需类别。可用 `details.labels` 列出缺失类别。 |
| `VIEW_UNAVAILABLE` | 视图尚未就绪或显示进程已退出。保留原视图。 |
| `TASK_BUSY`、`TASK_NOT_FOUND` | 任务槽被占用或指定任务不存在。查 `task.current`，不得把旧请求自动改为取消新任务。 |
| `MOVEMENT_NOT_CALIBRATED` | 缺移动参数。先完成 `movement` 校准。 |
| `LOCALIZATION_LOST`、`CALIBRATION_FAILED`、`NAVIGATION_FAILED` | 定位、校准或导航失败。展示原因并等待用户决定是否重试。 |
| `TIMEOUT`、`INTERNAL_ERROR` | 等待超时或未分类异常。结合任务阶段及日志排查。 |

错误示例展示一个过期任务取消请求，以及另一个已受理任务在等待前台时超时的情形。

```jsonl
{"type":"request","id":"e1","method":"task.cancel","params":{"session_id":"s1","task_id":"old"}}
{"type":"response","id":"e1","success":false,"error":{"code":"TASK_NOT_FOUND","message":"该任务已结束或不存在","details":{"task_id":"old"}}}
{"type":"event","event":"task.failed","session_id":"s1","seq":37,"timestamp":1797736850000,"data":{"task_id":"t3","kind":"navigation","error":{"code":"TIMEOUT","message":"等待游戏前台超时","details":{"timeout_ms":10000}}}}
```

<a id="flows"></a>

## 6. 可串联的调用示例

示例按时间顺序混排两个方向。只把 `type=request` 的行写入 stdin，其余行用于理解框架输出。实际使用时从响应提取编号。为突出关键步骤省略部分事件，故 `seq` 可跳号。

### 6.1 接入、订阅与启动

客户端已确认版本，取得可用窗口 `w1` 和地图目标 `yu_jing / 1`。为简洁起见，发现步骤的请求和响应见第 3.1、3.2、3.8 至 3.13 节。

```jsonl
{"type":"event","event":"system.ready","session_id":null,"seq":1,"timestamp":1797736800000,"data":{"protocol_version":"1.1"}}
{"type":"request","id":"a1","method":"event.subscribe","params":{"subscriptions":[{"event":"navigation.progress","max_fps":5}]}}
{"type":"response","id":"a1","success":true,"result":{"subscriptions":[{"event":"navigation.progress","max_fps":5}]}}
{"type":"request","id":"a2","method":"session.start","params":{"mode":"navigation","window_id":"w1","map_id":"yu_jing","target_id":1}}
{"type":"response","id":"a2","success":true,"result":{"session_id":"s1","state":"starting"}}
{"type":"event","event":"session.state_changed","session_id":"s1","seq":2,"timestamp":1797736800100,"data":{"previous":"idle","state":"starting"}}
{"type":"event","event":"map.ready","session_id":"s1","seq":6,"timestamp":1797736800500,"data":{"map_id":"yu_jing"}}
{"type":"event","event":"model.ready","session_id":"s1","seq":16,"timestamp":1797736803200,"data":{"model":"yolo","backend":"directml"}}
{"type":"event","event":"model.ready","session_id":"s1","seq":21,"timestamp":1797736805200,"data":{"model":"hloc","backend":"cuda"}}
{"type":"event","event":"session.state_changed","session_id":"s1","seq":22,"timestamp":1797736805201,"data":{"previous":"warming_up","state":"running"}}
```

若只需观测，使用 `{"mode":"observe","window_id":"w1","map_id":"yu_jing"}` 作为启动参数，省略 `target_id`。观测会话可执行 `camera` 校准，不接受导航请求。

### 6.2 已有移动校准，等待焦点并导航

`navigation.check` 若提示缺移动校准，先按第 3.16 节提交 `movement`，等 `task.completed` 后重新检查。此例中只需切回游戏。

```jsonl
{"type":"request","id":"a3","method":"navigation.check","params":{"target_id":1}}
{"type":"response","id":"a3","success":true,"result":{"session_id":"s1","target_id":1,"available":false,"checks":{"window_ready":true,"game_foreground":false,"movement_idle":true,"hloc_ready":true,"yolo_ready":true,"movement_calibrated":true,"target_valid":true,"required_labels_available":true,"task_idle":true},"reasons":["GAME_NOT_FOREGROUND"]}}
{"type":"request","id":"a4","method":"navigation.start","params":{"session_id":"s1","target_id":1,"execution":{"wait_for_focus":true,"timeout_ms":10000}}}
{"type":"response","id":"a4","success":true,"result":{"session_id":"s1","task_id":"t2","target_id":1,"state":"accepted"}}
{"type":"event","event":"task.waiting","session_id":"s1","seq":23,"timestamp":1797736805800,"data":{"task":{"task_id":"t2","kind":"navigation","state":"waiting","source":"api","target_id":1,"stage":null},"reason":"GAME_NOT_FOREGROUND","timeout_ms":10000}}
{"type":"event","event":"window.focus_changed","session_id":"s1","seq":24,"timestamp":1797736807000,"data":{"window_id":"w1","foreground":true}}
{"type":"event","event":"task.started","session_id":"s1","seq":25,"timestamp":1797736807010,"data":{"task":{"task_id":"t2","kind":"navigation","state":"running","source":"api","target_id":1,"stage":"checking"}}}
{"type":"event","event":"navigation.progress","session_id":"s1","seq":33,"timestamp":1797736811000,"data":{"task_id":"t2","target_id":1,"state":"running","stage":"hloc_moving","step":1,"remaining_distance":2.35}}
{"type":"event","event":"task.completed","session_id":"s1","seq":48,"timestamp":1797736824000,"data":{"task_id":"t2","kind":"navigation","result":{"target_id":1,"interaction_sent":true,"localization_recovered":true}}}
```

### 6.3 另一种分支，在执行中取消

此分支从上一节 `seq=33` 处开始，替代其后的完成事件。任务取消后仍可在同一会话中继续观测或重新发起任务。

```jsonl
{"type":"request","id":"a5","method":"task.cancel","params":{"session_id":"s1","task_id":"t2"}}
{"type":"response","id":"a5","success":true,"result":{"session_id":"s1","task_id":"t2","state":"cancelling"}}
{"type":"event","event":"task.cancelled","session_id":"s1","seq":34,"timestamp":1797736811300,"data":{"task_id":"t2","kind":"navigation","reason":"requested"}}
```

### 6.4 停止会话并退出进程

```jsonl
{"type":"request","id":"a6","method":"session.stop","params":{"session_id":"s1"}}
{"type":"response","id":"a6","success":true,"result":{"session_id":"s1","state":"stopping"}}
{"type":"event","event":"session.state_changed","session_id":"s1","seq":49,"timestamp":1797736825000,"data":{"previous":"running","state":"stopping"}}
{"type":"event","event":"session.state_changed","session_id":"s1","seq":50,"timestamp":1797736825800,"data":{"previous":"stopping","state":"idle"}}
{"type":"event","event":"session.stopped","session_id":"s1","seq":51,"timestamp":1797736825801,"data":{"reason":"requested"}}
{"type":"request","id":"a7","method":"system.shutdown","params":{}}
{"type":"response","id":"a7","success":true,"result":{"state":"shutting_down"}}
```

<a id="source"></a>

## 7. 项目对应关系与版本边界

| 当前项目入口 | v1 协议如何对应 |
|---|---|
| [追光桌面端](../modules/desktop/ViewModels/ShellViewModel.cs) | [框架客户端](../modules/desktop/Services/FrameworkClient.cs) 管理进程与 JSON 收发，[会话服务](../modules/desktop/Services/SessionService.cs) 处理能力协商和结构化事件，视图模型负责命令与界面状态。官方 UI 与第三方使用同一约定。 |
| [实时主流程](../tools/live.py) 与 [模型工作进程](../tools/live_worker.py) | 复用现有参数和模型内部事件，由框架统一管理会话。现有工作进程消息不是公开协议。 |
| [选窗](../tools/window_selection.py) 与 [选图](../tools/map_selection.py) | 对外提供标识与检查结果。API 模式遇到缺失信息返回结构化错误，保留原独立启动方式的交互流程。 |
| [遇境目标](../map_targets/yu_jing.json) 与 [目标读取](../skyframework/navigation.py) | 现有导航固定读取遇境第一项。六个目标同名。`by_id` 需要框架另行实现，支持前只能声明 `first_only`。 |
| [导航与快捷键](../tools/live_navigation.py)、[校准存储](../skyframework/calibration_store.py)、[四类校准说明](四类校准说明.md) | [会话管理](../tools/ui_session.py) 统一 F9、F10、F11、Esc 的任务状态，保留输入检查和校准数据作用范围。 |

本版不包含原始帧传输、任意输入指令、地图写入、路线编排、暂停恢复、运行中切换模式或独立启停模型。`event.subscribe` 只接受能力列表中声明的可选事件。`display.set_view` 只切换点云和检测框。界面动效、主窗口置顶和历史记录展示由客户端自行管理。
