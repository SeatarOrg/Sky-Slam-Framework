"""HLoc point-cloud viewer and standalone launcher."""

import argparse
import ctypes
from ctypes import wintypes
import json
import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'modules' / 'hloc'))
from tools.acrylic import apply_tk_acrylic


def load_cloud_view():
    import cv2
    import numpy as np
    from PIL import Image, ImageTk
    from modules.hloc import standalone

    standalone.cv2, standalone.np = cv2, np
    standalone.Image, standalone.ImageTk = Image, ImageTk
    return standalone


def main():
    import tkinter as tk

    parser = argparse.ArgumentParser()
    parser.add_argument('--cloud', type=Path)
    parser.add_argument('--target', type=int, help='Game window handle for live overlays')
    args = parser.parse_args()
    if args.cloud is None:
        from modules.hloc.standalone import start_app
        start_app()
        return
    from tools.game_layer import GameLayer, Layer, client_bounds, inside
    from tools.window_primitives import C, api, monitor_dpi, round_panel
    user32 = ctypes.windll.user32
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    import numpy as np
    from live_hloc import load_display_cloud
    module = load_cloud_view()
    cloud, colors = load_display_cloud(args.cloud)
    root = tk.Tk()
    root.withdraw()
    root.title('追光 · HLoc 点云')
    width, height = 520, 410
    root.geometry(f'{width}x{height}+20+20')
    root.minsize(420, 300)
    root.overrideredirect(True)
    root.configure(bg=module.PANEL)
    if not args.target:
        root.attributes('-topmost', True)
    status = tk.StringVar(value='等待 HLoc 定位')
    surface = tk.Frame(root, bg=module.PANEL, highlightthickness=1, highlightbackground=module.BORDER)
    surface.pack(fill='both', expand=True)
    titlebar = tk.Frame(surface, bg=module.PANEL, height=52)
    titlebar.pack(fill='x')
    titlebar.pack_propagate(False)
    # Color-keyed pixels pass clicks through. Keep the grip and close button solid.
    grip = tk.Label(titlebar, text='追光  ·  HLoc 点云', bg=module.CONTROL, fg=module.TEXT,
                    font=('Microsoft YaHei UI', 11, 'bold'), padx=10, cursor='fleur')
    grip.pack(side='left', padx=(10, 4), pady=10, fill='y')
    close_button = tk.Button(titlebar, text='×', bg=module.CONTROL, fg=module.MUTED,
                             activebackground='#D5E6FF', activeforeground=module.ACCENT,
                             relief='flat', borderwidth=0, font=('Segoe UI', 15),
                             command=lambda: show_map(False), padx=8, pady=0)
    close_button.pack(side='right', padx=(4, 10), pady=10, fill='y')
    tk.Label(titlebar, textvariable=status, bg=module.PANEL, fg=module.ACCENT,
             font=('Microsoft YaHei UI', 10), anchor='e').pack(side='right', padx=6, fill='x', expand=True)
    canvas = tk.Canvas(surface, bg=module.CLOUD_BG, highlightthickness=0)
    canvas.pack(fill='both', expand=True, padx=10, pady=(0, 10))
    view = module.CloudView(canvas)
    view.set_cloud(cloud, colors)
    events = queue.Queue()

    offset = (20, 20)

    def drag_start(event):
        root._drag_offset = (event.x_root - root.winfo_x(), event.y_root - root.winfo_y())

    def drag_move(event):
        nonlocal offset
        if hasattr(root, '_drag_offset'):
            x, y = root._drag_offset
            if layer is None:
                root.geometry(f'+{event.x_root - x}+{event.y_root - y}')
            else:
                bounds = client_bounds(args.target)
                if bounds:
                    offset = (max(0, event.x_root - x - bounds[0]), max(0, event.y_root - y - bounds[1]))
                    sync_map()

    titlebar.bind('<ButtonPress-1>', drag_start)
    titlebar.bind('<B1-Motion>', drag_move)
    for child in titlebar.winfo_children():
        if child is not close_button:
            child.bind('<ButtonPress-1>', drag_start)
            child.bind('<B1-Motion>', drag_move)

    def read_input():
        for line in sys.stdin:
            try:
                events.put(json.loads(line))
            except ValueError:
                continue
        events.put({'event': 'stop'})

    class Pose:
        def __init__(self, result):
            self.result = result

        def inverse(self):
            return type('Inverse', (), {'translation': np.asarray(self.result['position'])})()

        @property
        def rotation(self):
            # CloudView reads row 2 as the world-space viewing direction.
            return type('Rotation', (), {'matrix': lambda _: np.array([[0, 0, 0], [0, 0, 0], self.result['direction']])})()

    threading.Thread(target=read_input, daemon=True).start()
    last_time = 0
    hwnd = apply_tk_acrylic(root, module.PANEL)
    monitor = api.MonitorFromWindow(args.target or hwnd, C.MONITOR_DEFAULTTONEAREST)
    round_panel(hwnd, width, height, monitor_dpi(monitor))
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    layer = GameLayer(hwnd, args.target, Layer.MAP) if args.target else None
    map_visible = False

    def sync_map():
        bounds = client_bounds(args.target)
        layer.place(inside(bounds, width, height, *offset))

    def show_map(visible):
        nonlocal map_visible
        map_visible = visible
        if layer is not None and visible:
            sync_map()
        else:
            # Pair SW_SHOWNA with SW_HIDE since Tk still considers the window withdrawn.
            user32.ShowWindow(hwnd, 8 if visible else 0)

    root.protocol('WM_DELETE_WINDOW', lambda: show_map(False))
    print(json.dumps({'kind': 'map', 'event': 'ready'}), flush=True)

    def tick():
        nonlocal last_time
        try:
            while True:
                event = events.get_nowait()
                if event['event'] == 'stop':
                    root.quit()
                    return
                if event['event'] == 'mode':
                    show_map(event['mode'] == 'hloc')
                elif event['event'] == 'result':
                    result = event['result']
                    last_time = event['timestamp'] if result is not None else 0
                    fresh = result is not None and time.monotonic() - last_time < 1
                    position = result['position'] if fresh else None
                    view.marker(Pose(result) if position is not None else None, True)
                    if not fresh:
                        status.set('正在定位')
                    elif position is None:
                        error = result.get('orbit_error')
                        status.set(f'定位异常 · {error}' if error else
                                   f'等待转镜 · {result["rotation_degrees"]:.1f}/70°')
                    else:
                        status.set(f'已定位 · {result["distance"]:.3f}m · {result["points"]} 点')
        except queue.Empty:
            pass
        if layer is not None and map_visible:
            sync_map()
        if last_time and time.monotonic() - last_time >= 1:
            view.marker(None)
            status.set('正在定位')
            last_time = 0
        root.after(30, tick)
    root.after(30, tick)
    try:
        root.mainloop()
    finally:
        if layer is not None:
            layer.close()
        root.destroy()


if __name__ == '__main__':
    main()
