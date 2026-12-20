"""Select a 1080p window and show a topmost live preview."""
from datetime import datetime
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from capture import Capture, OUTPUT, SOURCE, windows

import cv2
import tkinter as tk
from tkinter import ttk
import win32gui

PREVIEW = 'Sky Capture'


def choose_window():
    root = tk.Tk()
    root.title('Sky Capture · 选择采集窗口')
    root.attributes('-topmost', True)
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=16)
    panel.pack()
    ttk.Label(panel, text='请选择客户区为 1920×1080 的窗口。若未列出，请恢复窗口或调整分辨率后刷新。').pack(anchor='w')
    choices = ttk.Combobox(panel, state='readonly', width=64)
    choices.pack(fill='x', pady=12)
    handles = []
    selected = None

    def refresh():
        handles.clear()
        labels = []
        for hwnd, title, cls in windows():
            try:
                if win32gui.IsIconic(hwnd) or win32gui.GetClientRect(hwnd)[2:] != SOURCE:
                    continue
                if win32gui.FindWindow(cls, title) != hwnd:
                    continue
            except win32gui.error:
                continue  # The window closed during enumeration.
            handles.append(hwnd)
            labels.append(f'{title}  [{cls}]')
        choices.configure(values=labels)
        if labels:
            choices.current(0)
        else:
            choices.set('暂无可采集的窗口')
        start.configure(state='normal' if labels else 'disabled')

    def accept(event=None):
        nonlocal selected
        if choices.current() >= 0:
            selected = handles[choices.current()]
            root.destroy()

    ttk.Button(panel, text='刷新', command=refresh).pack(side='left')
    start = ttk.Button(panel, text='开始预览', command=accept)
    start.pack(side='right')
    root.bind('<Return>', accept)
    root.bind('<Escape>', lambda event: root.destroy())
    refresh()
    root.mainloop()
    return selected


def preview(hwnd):
    cap = Capture(hwnd)
    try:
        cv2.namedWindow(PREVIEW, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(PREVIEW, *OUTPUT)
        cv2.setWindowProperty(PREVIEW, cv2.WND_PROP_TOPMOST, 1)
        image = None
        frames = 0
        since = time.monotonic()
        while cv2.getWindowProperty(PREVIEW, cv2.WND_PROP_VISIBLE) >= 1:
            item = cap.read()
            if item is not None:
                image = cv2.cvtColor(item[2], cv2.COLOR_RGB2BGR)
                cv2.imshow(PREVIEW, image)
                frames += 1
            now = time.monotonic()
            if now - since >= 1:
                fps = frames / (now - since)
                title = f'{PREVIEW}  |  {OUTPUT[0]}x{OUTPUT[1]}  |  {fps:.1f} FPS  |  S: Save  Esc: Exit'
                cv2.setWindowTitle(PREVIEW, title)
                frames = 0
                since = now
            key = cv2.waitKey(1 if item is not None else 5)
            if key == 27:
                break
            if key in (ord('s'), ord('S')) and image is not None:
                folder = ROOT / 'screenshots'
                folder.mkdir(exist_ok=True)
                path = folder / f'{datetime.now():%Y%m%d-%H%M%S-%f}.png'
                cv2.imencode('.png', image)[1].tofile(path)
                print(f'已保存 {path}')
    finally:
        cap.close()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    target = choose_window()
    if target is not None:
        preview(target)
