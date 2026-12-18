# Sky-SLAM Framework

Windows 上的视觉定位与导航框架。主进程采集一次窗口画面，用共享内存将同一帧交给 HLoc 定位和 YOLO 检测进程。框架根据相机位姿估计玩家位置，支持点云显示、镜头校准和目标导航。

**仓库只提供框架和模块源码。** 地图、导航目标、个人校准记录和模型权重需在本地准备。没有地图时可以先运行离线演示。

## 离线演示

在仓库根目录的 Anaconda Prompt 中运行以下命令。演示用模拟观测展示定位、导航和失锁停车，不打开游戏窗口，也不发送键鼠输入。

```bat
conda env update -n sky-framework -f environment.yml
conda run -n sky-framework python -m skyframework.demo
```

正常结束时会显示 `state=lost, action=stop`。

## 实时运行环境

使用 64 位 Windows、Conda、Git 和 NVIDIA 显卡。目标窗口的客户区应为 **1920 × 1080**。请保持窗口可见且未最小化。

1. 在仓库根目录运行 `setup.bat`，为采集、检测、控制和离线演示创建或更新各自的 Conda 环境。
2. 进入 `modules\hloc`，按 [HLoc 部署说明](modules/hloc/docs/conda-deployment.md) 创建 `hloc-sky`，安装匹配驱动的 PyTorch、HLoc 源码、SuperPoint 子模块及 LightGlue，准备权重。运行 `python tools/check_env.py` 检查后返回仓库根目录。
3. [YOLO 模块](modules/yolo/README.md) 首次推理时会下载并校验 `sky.onnx`。离线时可预先将模型放在 `modules\yolo\detect.py` 旁。

## 准备地图并启动观测

每张地图单独建一个子目录。以下以导航默认使用的 `yu_jing` 为例。点云、稀疏重建和原始图片必须对应同一次建图。

```text
map/yu_jing/
  fused.ply
  sparse/0/     # COLMAP 稀疏模型
  images/       # 重建原图，保留模型记录的相对路径
```

运行 `start_observe.bat`，选择窗口和地图。没有参考缓存时，按提示选择原图目录，等待 HLoc 在地图旁生成 `.hloc-cache/`。F12 切换定位与检测显示，Ctrl+C 退出。也可用 `start_observe.bat --maps-dir "D:\maps"` 选择外部地图目录。

## 性能测试

双击 `start_benchmark.bat`，选择 3 单测 HLoc，选择 9 对比历史报告。测试只采集观测数据。窗口测试请保持游戏在前台，以便记录相对鼠标移动。报告保存在 `logs/performance/`，详见[九种测试模式、报告字段及跟踪优化开关](docx/performance.md)。

双击框架和各模块的运行脚本会请求管理员权限。带参数运行沿用当前终端权限。离线复测和回归测试可在仓库根目录运行以下命令。

```bat
start_benchmark.bat --test 3 --video "D:\Videos\sky.mp4" --cloud "map\yu_jing\fused.ply" --duration 60
conda run -n hloc-sky python -X utf8 -m unittest discover -s tests
```

## 运行导航

先用观测模式准备好参考缓存。`start_navigation.bat` 和 `start_live.bat` 默认使用 `map/yu_jing/fused.ply`，读取本地 `map_targets/yu_jing.json`。即使通过 `--cloud` 指定其他已准备的点云，当前版本仍从这个固定的 JSON 路径读取目标。

目标文件使用 UTF-8 JSON。`cloud_sha256` 填写点云文件的 SHA-256，可用 PowerShell 的 `(Get-FileHash .\map\yu_jing\fused.ply).Hash` 获取。`targets` 是非空数组，当前读取第一项。每项需要非空的 `name`、点云坐标系中的三个数值 `position` 和可选的 `condition`（`none` 或 `zoom`）。

**校准和导航会向目标窗口发送键鼠输入。** 请先确认窗口与地图选择正确，再按终端提示校准和启动。按 Esc 中止当前操作，Ctrl+C 退出。运行日志保存在 `logs/`，校准结果保存在 `data/`。

## 模块文档

- [窗口采集](modules/capture/README.md) 与 [目标检测](modules/yolo/README.md)
- [地图与定位](modules/hloc/README.md) 和 [玩家位置估计](modules/hloc/docs/player-localization.md)
- [控制与镜头校准](modules/control/README.md) 和 [移动校准流程](docx/校准移动流程.md)

## 许可

见 [GNU GPL v3](LICENSE)。外部源码、模型和数据遵循各自的许可条款。YOLO 模块保留其[原许可证](modules/yolo/LICENSE)。
