"""Window capture extracted from the YOLO project's WGC implementation."""
import ctypes
import time

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

import cv2
import numpy as np
import win32gui
from wgc_python import WindowCapture

SOURCE = (1920, 1080)
OUTPUT = (1280, 720)


def windows():
    found = []

    def visit(hwnd, _):
        title = win32gui.GetWindowText(hwnd)
        if title and win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) != 'Progman':
            found.append((hwnd, title, win32gui.GetClassName(hwnd)))
    win32gui.EnumWindows(visit, None)
    return found


class Capture:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        title, cls = win32gui.GetWindowText(hwnd), win32gui.GetClassName(hwnd)
        if not title or win32gui.FindWindow(cls, title) != hwnd:
            raise ValueError('Window title and class do not uniquely identify the selected window')
        self.capture = WindowCapture(title, cls, client_area_only=True, capture_cursor=False)
        self.capture.resume()
        self.previous = -1
        self.sequence = 0

    def read(self):
        if not win32gui.IsWindow(self.hwnd) or win32gui.IsIconic(self.hwnd) or not win32gui.IsWindowVisible(self.hwnd):
            raise RuntimeError('Window is closed, minimized, or hidden')
        _, _, width, height = win32gui.GetClientRect(self.hwnd)
        if (width, height) != SOURCE:
            raise RuntimeError('Window client area must be 1920x1080')
        count = self.capture.get_frame_count()
        if count == self.previous:
            return None
        mapped = self.capture.get_frame()
        if mapped is None:
            return None
        timestamp = time.monotonic()
        try:
            ptr, width, height, pitch = mapped
            if (abs(width / SOURCE[0] - 1) > 0.02 or abs(height / SOURCE[1] - 1) > 0.02
                    or abs(width / height / (16 / 9) - 1) > 0.01):
                raise RuntimeError('Capture dimensions do not match client area')
            buffer = (ctypes.c_ubyte * (height * pitch)).from_address(ptr)
            bgra = np.ndarray((height, width, 4), np.uint8, buffer=buffer, strides=(pitch, 4, 1))
            rgb = cv2.cvtColor(cv2.resize(bgra, OUTPUT, interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2RGB)
        finally:
            self.capture.release_frame()
        self.previous = count
        self.sequence += 1
        return self.sequence, timestamp, rgb

    def close(self):
        self.capture.close()
