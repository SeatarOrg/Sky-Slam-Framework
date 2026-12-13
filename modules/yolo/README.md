# Sky-Yolo

Windows 下的《光·遇》目标检测模块。双击 `start.bat` 可在游戏窗口上显示检测框，也可以从 Python 调用 `detect.py` 处理单帧图像。

## 独立运行

1. 安装 Conda，在仓库根目录打开 Anaconda Prompt，运行 `conda env create -f environment.yml`。已安装 `yolo-sky` 环境时可以跳过这一步。
2. 打开游戏，将窗口客户区设为 **1920 × 1080**。双击 `start.bat`，按提示输入窗口编号。
3. 终端会显示实际使用的 NVIDIA 显卡名称和模型输入尺寸。按 `Ctrl+C` 退出。

独立运行时会按 DXGI 枚举顺序选择第一张 NVIDIA 显卡，通过 ONNX Runtime DirectML 推理。找不到 NVIDIA 显卡或 DirectML 初始化失败时会报错退出。窗口被遮挡时仍可采集，切到后台时隐藏检测框，最小化或客户区尺寸不符时暂停。叠加层支持鼠标点击穿透。

在命令提示符中可以调整检测频率和置信度，或指定完整窗口标题。

```bat
start.bat --list
start.bat --fps 20 --conf 0.30
start.bat --title "完整游戏窗口标题"
```

独立实时检测默认每秒最多推理 30 帧，`--fps` 可设为 1–30。单张图片检测不受限制。置信度阈值为 0.25，按类别执行 NMS，IoU 阈值为 0.50。

## 模型

首次推理时，如果仓库根目录缺少 `sky.onnx`，程序会从 [Sky-yolo-models v1.0.0](https://github.com/24570142158/Sky-yolo-models/releases/tag/v1.0.0) 下载并校验 SHA-256。离线使用时，提前将 [sky.onnx](https://github.com/24570142158/Sky-yolo-models/releases/download/v1.0.0/sky.onnx) 放到 `detect.py` 旁边。已有本地模型会直接使用，不会被替换。

输入为 RGB Float32 `[1, 3, 1280, 1280]`，像素值归一化至 0–1。实时采集先缩放至 1280 × 720，再上下各补 280 像素，填充值为 114。模型输出为 `[1, 10, 33600]`。

| ID | 标签 | 目标 |
| --- | --- | --- |
| 0 | `small_red_candle` | 小红蜡烛 |
| 1 | `big_red_candle` | 大红蜡烛 |
| 2 | `gold_people` | 小金人 |
| 3 | `season_candle` | 季节蜡烛 |
| 4 | `Interaction` | 交互标志 |
| 5 | `fire_candle` | 火焰蜡烛 |

## Python 接口

`detect.py` 提供 `DirectMLDetector`、`Detector`（ONNX Runtime CPU）和 `OpenVINODetector`（OpenVINO CPU）。`predict()` 接收 OpenCV 格式的 BGR 图像，返回按置信度降序排列的检测结果。`xyxy` 使用原图像素坐标。

```python
import cv2
from detect import DirectMLDetector

model = DirectMLDetector('sky.onnx', 'auto')
for box in model.predict(cv2.imread('example.jpg')):
    print(box['label'], box['score'], box['xyxy'])
```

独立入口都在 `apps/`。`start.bat` 调用 `apps/realtime.py`。若要只处理一张图片，可在 `yolo-sky` 环境中运行 `python apps/image.py example.jpg`，标注图和 JSON 结果默认写入当前目录下的 `runs/`。
