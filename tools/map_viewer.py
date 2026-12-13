"""Topmost point-cloud view; receives JSON updates over stdin."""
import argparse
import ctypes
from ctypes import wintypes
import importlib.machinery
import importlib.util
import json
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'modules' / 'hloc'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--cloud', type=Path, required=True)
    args = parser.parse_args()
    user32 = ctypes.windll.user32
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    import cv2
    import numpy as np
    from PIL import Image, ImageTk
    from live_hloc import load_display_cloud
    loader = importlib.machinery.SourceFileLoader('sky_cloud_view', str(ROOT / 'modules' / 'hloc' / 'point_cloud_live.pyw'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    module.cv2, module.np, module.Image, module.ImageTk = cv2, np, Image, ImageTk
    cloud, colors = load_display_cloud(args.cloud)
    root = tk.Tk()
    root.withdraw()
    root.title('Sky HLoc Map')
    root.geometry('460x360+20+20')
    root.attributes('-topmost', True)
    status = tk.StringVar(value='HLoc: waiting for localization')
    tk.Label(root, textvariable=status, bg='#171d1a', fg='white', anchor='w').pack(fill='x')
    canvas = tk.Canvas(root, bg='#111614', highlightthickness=0)
    canvas.pack(fill='both', expand=True)
    view = module.CloudView(canvas)
    view.set_cloud(cloud, colors)
    events = queue.Queue()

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
    root.update_idletasks()
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    hwnd = user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT: Tk's outer window.
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)

    def show_map(visible):
        # Pair SW_SHOWNA with SW_HIDE, since Tk still considers this window withdrawn.
        user32.ShowWindow(hwnd, 8 if visible else 0)

    root.protocol('WM_DELETE_WINDOW', lambda: show_map(False))
    print(json.dumps({'kind': 'map', 'event': 'ready'}), flush=True)

    def tick():
        nonlocal last_time
        try:
            while True:
                event = events.get_nowait()
                if event['event'] == 'stop':
                    root.destroy()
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
                        status.set('HLoc: locating')
                    elif position is None:
                        error = result.get('orbit_error')
                        status.set(f'Player: {error}' if error else
                                   f'Player: waiting for rotation {result["rotation_degrees"]:.1f}/70 deg')
                    else:
                        status.set(f'Player: {result["position_source"]} | distance={result["distance"]:.3f} | {result["points"]} points')
        except queue.Empty:
            pass
        if last_time and time.monotonic() - last_time >= 1:
            view.marker(None)
            status.set('HLoc: locating')
            last_time = 0
        root.after(30, tick)
    root.after(30, tick)
    root.mainloop()


if __name__ == '__main__':
    main()
