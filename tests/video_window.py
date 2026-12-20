"""Play a video in a fixed-size Windows test window for the capture module."""
import argparse
import ctypes
from ctypes import wintypes
import sys
import time
from pathlib import Path

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

import cv2
import numpy as np
import win32con
import win32gui

TITLE = 'Sky Video Test Window'
WIDTH, HEIGHT = 1920, 1080
DEFAULT_VIDEO = Path.home() / 'Videos' / '6.mp4'


class MinMaxInfo(ctypes.Structure):
    _fields_ = [('reserved', wintypes.POINT), ('max_size', wintypes.POINT),
                ('max_position', wintypes.POINT), ('min_track', wintypes.POINT),
                ('max_track', wintypes.POINT)]


def allow_large_window(hwnd):
    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.CallWindowProcW.argtypes = [ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    previous = None

    @callback_type
    def window_proc(window, message, wparam, lparam):
        if message == win32con.WM_GETMINMAXINFO:
            info = ctypes.cast(lparam, ctypes.POINTER(MinMaxInfo)).contents
            info.max_track.x = max(info.max_track.x, WIDTH + 100)
            info.max_track.y = max(info.max_track.y, HEIGHT + 100)
            return 0
        return user32.CallWindowProcW(previous, window, message, wparam, lparam)

    previous = user32.SetWindowLongPtrW(hwnd, win32con.GWL_WNDPROC, ctypes.cast(window_proc, ctypes.c_void_p))
    if not previous:
        raise ctypes.WinError()
    return window_proc


def fit_frame(frame):
    height, width = frame.shape[:2]
    scale = min(WIDTH / width, HEIGHT / height)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    resized = cv2.resize(frame, size, interpolation=cv2.INTER_LINEAR)
    canvas = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
    x, y = (WIDTH - size[0]) // 2, (HEIGHT - size[1]) // 2
    canvas[y:y + size[1], x:x + size[0]] = resized
    return canvas


def main():
    parser = argparse.ArgumentParser(description='Play a video in a 1920x1080 capture test window.')
    parser.add_argument('video', nargs='?', type=Path, default=DEFAULT_VIDEO)
    args = parser.parse_args()
    if win32gui.FindWindow(None, TITLE):
        parser.error('The test window is already running')
    video = cv2.VideoCapture(str(args.video))
    if not video.isOpened():
        parser.error(f'Cannot open video: {args.video}')
    fps = video.get(cv2.CAP_PROP_FPS)
    if not 1 <= fps <= 240:
        fps = 30.0
    try:
        cv2.namedWindow(TITLE, cv2.WINDOW_NORMAL | cv2.WINDOW_GUI_NORMAL | cv2.WINDOW_FREERATIO)
        hwnd = win32gui.FindWindow(None, TITLE)
        window_proc = allow_large_window(hwnd)
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        # A fixed client area gives the capture module a stable source size.
        style &= ~(win32con.WS_THICKFRAME | win32con.WS_MAXIMIZEBOX)
        win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, style)
        rect = wintypes.RECT(0, 0, WIDTH, HEIGHT)
        if not ctypes.windll.user32.AdjustWindowRect(ctypes.byref(rect), style, False):
            raise ctypes.WinError()
        win32gui.SetWindowPos(hwnd, 0, 0, 0, rect.right - rect.left, rect.bottom - rect.top,
                              win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE | win32con.SWP_FRAMECHANGED)
        paused, image, deadline = False, None, time.monotonic()
        while True:
            if not paused:
                ok, frame = video.read()
                if not ok:
                    video.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = video.read()
                    if not ok:
                        raise RuntimeError('Unable to decode video')
                image = fit_frame(frame)
            if image is not None:
                cv2.imshow(TITLE, image)
            deadline = max(deadline + 1 / fps, time.monotonic()) if not paused else time.monotonic()
            wait = max(1, min(50, round((deadline - time.monotonic()) * 1000)))
            key = cv2.waitKey(wait) & 0xff
            if key in (27, ord('q')) or not win32gui.IsWindow(hwnd):
                break
            if key == ord(' '):
                paused = not paused
                deadline = time.monotonic()
    finally:
        video.release()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, cv2.error) as exc:
        print(f'Video window error: {exc}', file=sys.stderr)
        raise SystemExit(1)
