"""1080p WGC game-window capture, NVIDIA DirectML inference and a click-through Win32 overlay."""
import argparse
import ctypes
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import pywintypes
import win32api as api
import win32con as C
import win32gui as gui
from wgc_python import WindowCapture

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from detect import DirectMLDetector
from window import YoloWindow
from skyframework.visual_navigation import candle_overlay

SOURCE = (1920, 1080)
SMALL = (1280, 720)
MAX_FPS = 30


def windows():
    items = []

    def visit(hwnd, _):
        title = gui.GetWindowText(hwnd)
        if title and gui.IsWindowVisible(hwnd) and gui.GetClassName(hwnd) != 'Progman':
            items.append((hwnd, title, gui.GetClassName(hwnd)))

    gui.EnumWindows(visit, None)
    return items


def state(hwnd):
    if not gui.IsWindow(hwnd):
        return '窗口已关闭', None
    if gui.IsIconic(hwnd) or not gui.IsWindowVisible(hwnd):
        return '窗口不可见，已暂停', None
    _, _, w, h = gui.GetClientRect(hwnd)
    if (w, h) != SOURCE:
        return f'客户区为 {w}×{h}，需要 1920×1080；未采集', None
    return '正在检测', gui.ClientToScreen(hwnd, (0, 0))


def overlay_origin(hwnd, origin):
    # Foreground controls presentation only. Never raise the game to capture it.
    return origin if origin is not None and gui.GetForegroundWindow() == hwnd else None


def downsample(frame):
    if frame.shape != (SOURCE[1], SOURCE[0], 4):
        raise ValueError(f'WGC 实际帧为 {frame.shape[1]}×{frame.shape[0]}，已丢弃')
    return cv2.cvtColor(cv2.resize(frame, SMALL, interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2BGR)


def read_latest(cap):
    mapped = cap.get_frame()
    if mapped is None:
        return None
    try:
        ptr, w, h, pitch = mapped
        buf = (ctypes.c_ubyte * (h * pitch)).from_address(ptr)
        frame = np.ndarray((h, w, 4), np.uint8, buffer=buf, strides=(pitch, 4, 1))
        return downsample(frame)  # owned 720p image; release the full-size mapping before inference
    finally:
        cap.release_frame()


class Live:
    def __init__(self, target, args):
        self.hwnd, self.title, self.cls = target
        self.args = args
        # Single-writer snapshots: a new token invalidates pending results after capture eligibility changes.
        self.token = None
        self.latest = (None, 0, [], 0.)
        self.error = None
        self.stop = threading.Event()

    def worker(self):
        cap = None
        try:
            cv2.setNumThreads(2)
            model = DirectMLDetector('sky.onnx', 'auto')
            print(f'{model.device_name} | sky.onnx {model.input_shape} | 目标 {self.args.fps} FPS', flush=True)
            interval = 1 / self.args.fps
            completed = deque(maxlen=self.args.fps + 1)
            last_token = None
            next_capture = next_prediction = 0.0
            while not self.stop.is_set():
                # Wait before sampling WGC, so a low FPS setting does not age the frame.
                delay = next_capture - time.perf_counter()
                if delay > 0:
                    if delay <= 0.05:
                        time.sleep(delay)
                    else:
                        self.stop.wait(delay)
                    continue
                token = self.token
                if token is None or state(self.hwnd)[1] is None:
                    if cap is not None:
                        cap.close()
                        cap = None
                    self.latest = (None, 0, [], 0.)
                    self.stop.wait(.05)
                    continue
                if cap is None:
                    if gui.FindWindow(self.cls, self.title) != self.hwnd:
                        raise RuntimeError('目标标题变化或不唯一，请重新选择窗口')
                    cap = WindowCapture(self.title, self.cls, client_area_only=True, capture_cursor=False)
                    cap.resume()
                    last_token = None
                if token is not last_token:
                    last_token = token
                    last_frame = -1
                    last_good = time.perf_counter()
                    last_warning = ''
                    completed.clear()
                started = time.perf_counter()
                number = cap.get_frame_count()
                if number != last_frame:
                    try:
                        small = read_latest(cap)
                    except ValueError as exc:
                        self.latest = (None, 0, [], 0.)
                        if str(exc) != last_warning:
                            print(exc, flush=True)
                        last_warning = str(exc)
                        last_frame = number
                        small = None
                    if small is not None and token is self.token:
                        # Capture cost varies. Keep prediction starts at least one interval apart.
                        delay = next_prediction - time.perf_counter()
                        if delay > 0:
                            time.sleep(delay)
                            if self.stop.is_set() or token is not self.token:
                                continue
                        next_capture = started + max(0, delay) + interval
                        next_prediction = time.perf_counter() + interval
                        boxes = candle_overlay(model.predict(small, conf=self.args.conf))
                        last_frame, last_good, last_warning = number, time.perf_counter(), ''
                        completed.append(last_good)
                        fps = (len(completed) - 1) / (last_good - completed[0]) if len(completed) > 1 else 0.
                        if token is self.token:
                            self.latest = (token, last_good, boxes, fps)
                        continue
                if time.perf_counter() - last_good > 1 and not last_warning:
                    print('WGC 暂无可用的新帧', flush=True)
                    last_warning = 'no frame'
                self.stop.wait(.002)
        except Exception as exc:
            self.error = exc
        finally:
            if cap is not None:
                cap.close()

    def run(self):
        overlay = YoloWindow(self.hwnd)
        worker = threading.Thread(target=self.worker)
        worker.start()
        previous = None
        next_report = 0
        try:
            while not gui.PumpWaitingMessages():
                if self.error:
                    raise self.error
                if not gui.IsWindow(self.hwnd):
                    break
                status, origin = state(self.hwnd)
                display_origin = overlay_origin(self.hwnd, origin)
                if origin is None:
                    self.token = None
                elif self.token is None:
                    self.token = object()
                if origin is not None and display_origin is None:
                    status = '后台检测中，叠加层已隐藏'
                if status != previous:
                    print(status, flush=True)
                    previous = status
                token, stamp, boxes, fps = self.latest
                now = time.perf_counter()
                fresh = token is not None and token is self.token and now-stamp < max(1, 2/self.args.fps)
                hud = f'YOLO | 目标: {len(boxes)} | GPU {fps:.1f} FPS' if fresh else 'YOLO | 等待检测帧'
                overlay.update(display_origin is not None, boxes if fresh else [])
                if origin is not None and now >= next_report:
                    print(hud, flush=True)
                    next_report = now + 3
                time.sleep(0.02)
        finally:
            self.stop.set()
            overlay.close()
            worker.join()


def main():
    # Physical client pixels even across monitors with different scaling.
    if not ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        if not ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4)):
            raise RuntimeError('无法启用物理像素 DPI 模式')
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--list', action='store_true', help='list visible windows and exit')
    ap.add_argument('--title', help='exact game window title (otherwise choose by number)')
    ap.add_argument('--fps', type=int, default=MAX_FPS, help=f'inference FPS (1–{MAX_FPS}, default {MAX_FPS})')
    ap.add_argument('--conf', type=float, default=0.25)
    args = ap.parse_args()
    if not (1 <= args.fps <= MAX_FPS and 0 <= args.conf <= 1):
        ap.error(f'fps must be 1–{MAX_FPS} and confidence must be 0–1')
    items = windows()
    if args.list or not args.title:
        for i, (hwnd, title, _) in enumerate(items, 1):
            _, _, w, h = gui.GetClientRect(hwnd)
            print(f'{i:2}. [{w}x{h}] {title}')
        if args.list:
            return
        choice = input('游戏窗口编号: ').strip()
        if not choice.isdecimal() or not 1 <= int(choice) <= len(items):
            ap.error('无效编号')
        target = items[int(choice)-1]
    else:
        matches = [item for item in items if item[1] == args.title]
        if len(matches) != 1:
            ap.error('找不到唯一匹配的窗口，请去掉 --title 按编号选择')
        target = matches[0]
    if sum(item[1:] == target[1:] for item in items) != 1:
        ap.error('多个窗口的标题和类名完全相同，无法安全区分；请先关闭重复窗口')
    print('已选择游戏窗口；遮挡或切到后台仍会检测，最小化时暂停。可在本终端按 Ctrl+C 退出。', flush=True)
    Live(target, args).run()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (RuntimeError, pywintypes.error) as exc:
        sys.exit(str(exc))
