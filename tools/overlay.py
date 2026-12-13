"""Click-through detection overlay for the selected window."""
import os
import time

import win32api as api
import win32con as C
import win32gui as gui


class Overlay:
    def __init__(self):
        self.lines = []
        self.badge = ''
        self.brush = gui.CreateSolidBrush(api.RGB(48, 240, 115))
        self.panel = gui.CreateSolidBrush(api.RGB(22, 30, 34))
        wc = gui.WNDCLASS()
        wc.hInstance = api.GetModuleHandle(None)
        wc.lpszClassName = f'SkyFrameworkOverlay_{os.getpid()}'
        wc.lpfnWndProc = self.proc
        self.atom = gui.RegisterClass(wc)
        flags = C.WS_EX_TOPMOST | C.WS_EX_LAYERED | C.WS_EX_TRANSPARENT | C.WS_EX_NOACTIVATE | C.WS_EX_TOOLWINDOW
        self.hwnd = gui.CreateWindowEx(flags, self.atom, 'Sky detection overlay', C.WS_POPUP,
                                       0, 0, 0, 0, 0, 0, wc.hInstance, None)
        gui.SetLayeredWindowAttributes(self.hwnd, 0, 255, C.LWA_COLORKEY)
        self.bounds = None
        self.check_order_at = 0.0

    def proc(self, hwnd, msg, wp, lp):
        if msg == C.WM_NCHITTEST:
            return C.HTTRANSPARENT
        if msg == C.WM_MOUSEACTIVATE:
            return C.MA_NOACTIVATE
        if msg == C.WM_ERASEBKGND:
            return 1
        if msg == C.WM_PAINT:
            dc, ps = gui.BeginPaint(hwnd)
            try:
                gui.FillRect(dc, gui.GetClientRect(hwnd), gui.GetStockObject(C.BLACK_BRUSH))
                gui.SetTextColor(dc, api.RGB(255, 255, 255))
                gui.SetBkMode(dc, C.TRANSPARENT)
                for (x, y, r, b), label in self.lines:
                    gui.FrameRect(dc, (x, y, r, b), self.brush)
                    if r - x > 2 and b - y > 2:
                        gui.FrameRect(dc, (x + 1, y + 1, r - 1, b - 1), self.brush)
                    gui.DrawText(dc, label, -1, (x, max(0, y-20), x+250, max(0, y-20)+20), C.DT_SINGLELINE | C.DT_NOPREFIX)
                if self.badge:
                    gui.FillRect(dc, (8, 8, 260, 36), self.panel)
                    gui.DrawText(dc, self.badge, -1, (16, 8, 255, 36), C.DT_SINGLELINE | C.DT_VCENTER)
            finally:
                gui.EndPaint(hwnd, ps)
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    def update(self, target, enabled, detections):
        gui.PumpWaitingMessages()
        if not enabled or gui.GetForegroundWindow() != target:
            if self.bounds is not None:
                gui.ShowWindow(self.hwnd, C.SW_HIDE)
                self.bounds = None
            return
        x, y = gui.ClientToScreen(target, (0, 0))
        _, _, w, h = gui.GetClientRect(target)
        bounds = (x, y, w, h)
        lines = [(tuple(round(v * (h / 720 if i % 2 else w / 1280)) for i, v in enumerate(d['xyxy'])),
                  f"{d['label']} {d['score']:.2f}") for d in detections]
        badge = f'YOLO | {len(lines)} targets'
        changed = bounds != self.bounds
        redraw = changed or lines != self.lines or badge != self.badge
        self.bounds, self.lines, self.badge = bounds, lines, badge
        now = time.monotonic()
        if changed or now >= self.check_order_at:
            # A fullscreen game can move above a visible overlay without resizing it.
            self.check_order_at = now + .25
            if changed or not gui.IsWindowVisible(self.hwnd):
                gui.SetWindowPos(self.hwnd, C.HWND_TOPMOST, *bounds, C.SWP_NOACTIVATE | C.SWP_SHOWWINDOW)
                redraw = True
            if not gui.GetWindowLong(self.hwnd, C.GWL_EXSTYLE) & C.WS_EX_TOPMOST or (
                    gui.GetWindowLong(target, C.GWL_EXSTYLE) & C.WS_EX_TOPMOST):
                gui.SetWindowPos(self.hwnd, C.HWND_TOPMOST, 0, 0, 0, 0,
                                 C.SWP_NOMOVE | C.SWP_NOSIZE | C.SWP_NOACTIVATE)
        if redraw:
            gui.InvalidateRect(self.hwnd, None, False)
            gui.UpdateWindow(self.hwnd)

    def close(self):
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass(self.atom, api.GetModuleHandle(None))
        gui.DeleteObject(self.brush)
        gui.DeleteObject(self.panel)


class NavigationStatus:
    """Topmost, click-through status window for the navigation session."""

    def __init__(self, target):
        monitor = api.MonitorFromWindow(target, C.MONITOR_DEFAULTTONEAREST)
        left, top, right, _ = api.GetMonitorInfo(monitor)['Work']
        self.width, self.height = 352, 104
        self.title, self.detail = '正在启动导航', '等待 HLoc 加载'
        self.panel = gui.CreateSolidBrush(api.RGB(22, 30, 34))
        font = gui.LOGFONT()
        font.lfFaceName = 'Microsoft YaHei UI'
        font.lfHeight, font.lfWeight = -20, 600
        self.heading = gui.CreateFontIndirect(font)
        font.lfHeight, font.lfWeight = -15, 400
        self.body = gui.CreateFontIndirect(font)
        wc = gui.WNDCLASS()
        wc.hInstance = api.GetModuleHandle(None)
        wc.lpszClassName = f'SkyNavigationStatus_{os.getpid()}'
        wc.lpfnWndProc = self.proc
        self.atom = gui.RegisterClass(wc)
        flags = C.WS_EX_TOPMOST | C.WS_EX_LAYERED | C.WS_EX_TRANSPARENT | C.WS_EX_NOACTIVATE | C.WS_EX_TOOLWINDOW
        self.hwnd = gui.CreateWindowEx(flags, self.atom, '光·遇导航状态', C.WS_POPUP,
                                       0, 0, 0, 0, 0, 0, wc.hInstance, None)
        gui.SetLayeredWindowAttributes(self.hwnd, 0, 240, C.LWA_ALPHA)
        gui.SetWindowPos(self.hwnd, C.HWND_TOPMOST, max(left, right - self.width - 16),
                         top + 16, self.width, self.height, C.SWP_NOACTIVATE | C.SWP_SHOWWINDOW)
        gui.UpdateWindow(self.hwnd)

    def proc(self, hwnd, msg, wp, lp):
        if msg == C.WM_NCHITTEST:
            return C.HTTRANSPARENT
        if msg == C.WM_MOUSEACTIVATE:
            return C.MA_NOACTIVATE
        if msg == C.WM_ERASEBKGND:
            return 1
        if msg == C.WM_PAINT:
            dc, ps = gui.BeginPaint(hwnd)
            try:
                gui.FillRect(dc, gui.GetClientRect(hwnd), self.panel)
                gui.SetBkMode(dc, C.TRANSPARENT)
                gui.SetTextColor(dc, api.RGB(248, 250, 252))
                font = gui.SelectObject(dc, self.heading)
                try:
                    gui.DrawText(dc, self.title, -1, (16, 10, self.width - 16, 39),
                                 C.DT_SINGLELINE | C.DT_VCENTER | C.DT_NOPREFIX)
                    gui.SelectObject(dc, self.body)
                    gui.SetTextColor(dc, api.RGB(203, 213, 220))
                    gui.DrawText(dc, self.detail, -1, (16, 43, self.width - 16, self.height - 10),
                                 C.DT_WORDBREAK | C.DT_END_ELLIPSIS | C.DT_NOPREFIX)
                finally:
                    gui.SelectObject(dc, font)
            finally:
                gui.EndPaint(hwnd, ps)
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    def update(self, title, detail):
        if (title, detail) != (self.title, self.detail):
            self.title, self.detail = title, detail
            gui.InvalidateRect(self.hwnd, None, False)
        gui.PumpWaitingMessages()

    def close(self):
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass(self.atom, api.GetModuleHandle(None))
        for handle in (self.panel, self.heading, self.body):
            gui.DeleteObject(handle)
