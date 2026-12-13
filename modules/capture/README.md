# Window capture module

Standalone Windows Graphics Capture adapter derived from the YOLO project's `realtime.py`. Uses the `sky-capture` Conda environment. `windows()` lists windows; `Capture(hwnd).read()` returns `(sequence, monotonic_timestamp, RGB image)` or `None` for no new frame. Call `close()` when finished. The current capture requires a 1920x1080 client area and produces 1280x720 RGB.

The captured texture may differ by up to 2% from the client size due to Windows scaling or borders; near-16:9 textures are resized to the output dimensions. Larger mismatches are rejected.

## 独立预览

在本目录运行 `conda env update -n sky-capture -f environment.yml`，然后双击 `start.bat`。按编号选择客户区为 1920 × 1080 的可见窗口。预览时保持窗口未最小化，按 Esc 或关闭预览窗口退出。
