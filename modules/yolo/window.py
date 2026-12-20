"""YOLO-owned click-through detection window."""
import os

import win32api as api
import win32con as C
import win32gui as gui

from tools.game_layer import GameLayer, Layer, client_bounds
from tools.window_primitives import (
    BLACK, BLUE, INK, WHITE, OVERLAY_STYLE, PanelSurface, AcrylicPanel,
    ink_table, make_font,
)

YOLO_GREEN = api.RGB(48, 240, 115)
YOLO_ORANGE = api.RGB(255, 152, 0)


class DetectionBadge(AcrylicPanel):
    def __init__(self, target):
        self.count = None
        super().__init__('追光检测状态', 166, 30, target, Layer.COUNT, (12, 12))

    def draw(self):
        self.fill((10, 9, 13, 21), BLUE)
        self.text(f'YOLO · {self.count} 个目标', (20, 0, 160, 30), 14, weight=600)


def draw_text(dc, text, rect, font, color, flags=C.DT_SINGLELINE | C.DT_NOPREFIX):
    old_font = gui.SelectObject(dc, font)
    gui.SetTextColor(dc, color)
    gui.SetBkMode(dc, C.TRANSPARENT)
    gui.DrawText(dc, text, -1, rect, flags)
    gui.SelectObject(dc, old_font)


class YoloWindow:
    """Click-through YOLO overlay for the selected game window."""

    def __init__(self, target):
        self.lines = []
        self.monitor = api.MonitorFromWindow(target, C.MONITOR_DEFAULTTONEAREST)
        self.badge = DetectionBadge(target)
        self.box = gui.CreatePen(C.PS_SOLID, 2, YOLO_GREEN)
        self.locked_box = gui.CreatePen(C.PS_SOLID, 2, YOLO_ORANGE)
        self.label_font = make_font(self.badge.px(14), 600)
        wc = gui.WNDCLASS()
        wc.hInstance = api.GetModuleHandle(None)
        wc.lpszClassName = f'SkyYoloOverlay_{os.getpid()}'
        wc.lpfnWndProc = self.proc
        self.atom = gui.RegisterClass(wc)
        self.hwnd = gui.CreateWindowEx(OVERLAY_STYLE, self.atom, '追光检测叠加层', C.WS_POPUP,
                                       0, 0, 0, 0, 0, 0, wc.hInstance, None)
        gui.SetLayeredWindowAttributes(self.hwnd, BLACK, 255, C.LWA_COLORKEY)
        self.bounds = None
        self.layer = GameLayer(self.hwnd, target, Layer.BOXES)

    def proc(self, hwnd, msg, wp, lp):
        if msg == C.WM_NCHITTEST:
            return C.HTTRANSPARENT
        if msg == C.WM_MOUSEACTIVATE:
            return C.MA_NOACTIVATE
        if msg == C.WM_ERASEBKGND:
            return 1
        if msg == C.WM_PAINT:
            dc, ps = gui.BeginPaint(hwnd)
            old_pen = gui.SelectObject(dc, self.box)
            old_brush = gui.SelectObject(dc, gui.GetStockObject(C.NULL_BRUSH))
            try:
                gui.FillRect(dc, gui.GetClientRect(hwnd), gui.GetStockObject(C.BLACK_BRUSH))
                label_height = self.badge.px(21)
                label_width = self.badge.px(250)
                for (x, y, r, b), label, locked in self.lines:
                    diameter = min(self.badge.px(14), r - x, b - y)
                    if diameter > 0:
                        gui.SelectObject(dc, self.locked_box if locked else self.box)
                        gui.RoundRect(dc, x, y, r, b, diameter, diameter)
                    # Outline text without blurring the scene behind moving targets.
                    top = y - label_height if y >= label_height else y + 2
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (0, 0)):
                        rect = (x + 4 + dx, top + dy, x + label_width + dx, top + label_height - 1 + dy)
                        draw_text(dc, label, rect, self.label_font, INK if dx or dy else WHITE,
                                  C.DT_SINGLELINE | C.DT_VCENTER | C.DT_NOPREFIX)
            finally:
                gui.SelectObject(dc, old_brush)
                gui.SelectObject(dc, old_pen)
                gui.EndPaint(hwnd, ps)
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    def update(self, enabled, detections):
        gui.PumpWaitingMessages()
        target = self.layer.target
        bounds = client_bounds(target) if enabled else None
        if not bounds:
            if self.bounds is not None:
                self.layer.place(None)
                self.badge.layer.place(None)
                self.bounds = None
            return
        _, _, w, h = bounds
        lines = [(tuple(round(v * (h / 720 if i % 2 else w / 1280)) for i, v in enumerate(d['xyxy'])),
                  f"{d['label']}  {d['score']:.2f}", d.get('locked', False)) for d in detections]
        lines.sort(key=lambda line: line[2])  # Paint the locked outline last.
        changed = bounds != self.bounds
        redraw = changed or lines != self.lines
        self.bounds, self.lines = bounds, lines
        if changed:
            monitor = api.MonitorFromWindow(target, C.MONITOR_DEFAULTTONEAREST)
            if int(monitor) != int(self.monitor):
                self.monitor = monitor
                self.badge.close()
                self.badge = DetectionBadge(target)
                gui.DeleteObject(self.label_font)
                self.label_font = make_font(self.badge.px(14), 600)
        if self.badge.count != len(lines):
            self.badge.count = len(lines)
            self.badge.render()
        repositioned = self.layer.place(bounds)
        self.badge.sync()
        if redraw or repositioned:
            gui.InvalidateRect(self.hwnd, None, False)
            gui.UpdateWindow(self.hwnd)

    def close(self):
        self.layer.close()
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass(self.atom, api.GetModuleHandle(None))
        self.badge.close()
        gui.DeleteObject(self.box)
        gui.DeleteObject(self.locked_box)
        gui.DeleteObject(self.label_font)


Overlay = YoloWindow

