"""Shared Win32 layered-window primitives for the framework modules."""
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import os
import struct

import numpy as np
import win32api as api
import win32con as C
import win32gui as gui

from tools.acrylic import enable_acrylic
from tools.game_layer import GameLayer, Layer, client_bounds, inside


BLUE = api.RGB(35, 105, 234)
INK = api.RGB(29, 44, 67)
MUTED = api.RGB(44, 61, 86)
PANEL = api.RGB(245, 250, 255)
PANEL_BORDER = api.RGB(202, 219, 239)
WHITE = api.RGB(255, 255, 255)
BLACK = api.RGB(0, 0, 0)
CORNER_RADIUS = 14  # Logical pixels at 96 DPI.
OVERLAY_STYLE = (C.WS_EX_LAYERED | C.WS_EX_TRANSPARENT |
                 C.WS_EX_NOACTIVATE | C.WS_EX_TOOLWINDOW)


def monitor_dpi(monitor):
    x, y = wt.UINT(), wt.UINT()
    # MDT_EFFECTIVE_DPI includes the user's display scaling, even for a DPI-unaware game.
    result = ct.windll.shcore.GetDpiForMonitor(wt.HANDLE(int(monitor)), 0, ct.byref(x), ct.byref(y))
    return x.value if result == 0 else 96


def round_panel(hwnd, width, height, dpi):
    """Clip the entire window, including the acrylic backdrop."""
    diameter = min(width, height, (2 * CORNER_RADIUS * dpi + 48) // 96)
    region = gui.CreateRoundRectRgn(0, 0, width + 1, height + 1, diameter, diameter)
    gui.SetWindowRgn(hwnd, region, False)
    region.Detach()  # Windows owns the region after SetWindowRgn.


def make_font(size, weight=400):
    font = gui.LOGFONT()
    font.lfFaceName = 'Microsoft YaHei UI'
    font.lfHeight = -size
    font.lfWeight = weight
    # Subpixel ClearType assumes a solid background and leaves colored fringes.
    font.lfQuality = C.ANTIALIASED_QUALITY
    return gui.CreateFontIndirect(font)


class PanelSurface:
    """32-bit premultiplied BGRA surface for a small layered window."""

    def __init__(self, width, height, acrylic):
        self.acrylic = acrylic
        # A negative height gives the DIB the same top-down layout as the text rects.
        header = struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        create = ct.windll.gdi32.CreateDIBSection
        create.argtypes = (wt.HDC, ct.c_void_p, wt.UINT, ct.POINTER(ct.c_void_p), wt.HANDLE, wt.DWORD)
        create.restype = wt.HBITMAP
        bits = ct.c_void_p()
        self.bitmap = create(None, header, 0, ct.byref(bits), None, 0)
        if not self.bitmap:
            raise ct.WinError()
        self.dc = gui.CreateCompatibleDC(0)
        self.old_bitmap = gui.SelectObject(self.dc, self.bitmap)
        data = (ct.c_ubyte * (width * height * 4)).from_address(bits.value)
        self.pixels = np.frombuffer(data, np.uint8).reshape(height, width, 4)
        gui.SetTextColor(self.dc, WHITE)
        gui.SetBkMode(self.dc, C.TRANSPARENT)

    def close(self):
        # Drop the NumPy view before releasing the memory owned by the DIB.
        self.pixels = None
        gui.SelectObject(self.dc, self.old_bitmap)
        gui.DeleteDC(self.dc)
        gui.DeleteObject(self.bitmap)

    def fill(self, rect, color):
        x, y, right, bottom = rect
        self.pixels[y:bottom, x:right] = ink_table(color, self.acrylic)[255]

    def text(self, text, rect, font, color, flags):
        x, y, right, bottom = rect
        area = self.pixels[y:bottom, x:right]
        area.fill(0)
        old = gui.SelectObject(self.dc, font)
        try:
            gui.DrawText(self.dc, text, -1, rect, flags | C.DT_NOPREFIX)
            ct.windll.gdi32.GdiFlush()
        finally:
            gui.SelectObject(self.dc, old)
        area[:] = ink_table(color, self.acrylic)[area[:, :, 0]]

    def present(self, hwnd):
        h, w = self.pixels.shape[:2]
        gui.UpdateLayeredWindow(hwnd, 0, None, (w, h), self.dc, (0, 0), 0,
                                (C.AC_SRC_OVER, 0, 255, C.AC_SRC_ALPHA), C.ULW_ALPHA)


@lru_cache(maxsize=32)
def ink_table(color, acrylic):
    """Convert white-on-black glyph coverage to premultiplied BGRA pixels."""
    def bgra(rgb):
        return np.array([rgb >> 16, rgb >> 8 & 255, rgb & 255, 255], dtype=np.uint16)

    coverage = np.arange(256, dtype=np.uint16)[:, None]
    pixels = coverage * bgra(color)
    if not acrylic:
        pixels += (255 - coverage) * bgra(PANEL)
    return ((pixels + 127) // 255).astype(np.uint8)


class AcrylicPanel:
    """Draw each glyph once at the monitor's native resolution, over the system blur."""

    def __init__(self, title, width, height, target, layer, offset):
        monitor = api.MonitorFromWindow(target, C.MONITOR_DEFAULTTONEAREST)
        self.offset = offset
        self.dpi = monitor_dpi(monitor)
        self.width, self.height = self.px(width), self.px(height)
        self.fonts = {}
        wc = gui.WNDCLASS()
        wc.hInstance = api.GetModuleHandle(None)
        wc.lpszClassName = f'Sky{type(self).__name__}_{os.getpid()}_{id(self)}'
        wc.lpfnWndProc = self.proc
        self.atom = gui.RegisterClass(wc)
        self.hwnd = gui.CreateWindowEx(OVERLAY_STYLE, self.atom, title, C.WS_POPUP,
                                       0, 0, self.width, self.height, 0, 0, wc.hInstance, None)
        self.layer = GameLayer(self.hwnd, target, layer)
        self.surface = PanelSurface(self.width, self.height, enable_acrylic(self.hwnd))
        round_panel(self.hwnd, self.width, self.height, self.dpi)

    def px(self, value):
        return (value * self.dpi + 48) // 96

    def fill(self, rect, color):
        self.surface.fill(tuple(map(self.px, rect)), color)

    def text(self, text, rect, size, color=INK, weight=400,
             flags=C.DT_SINGLELINE | C.DT_VCENTER | C.DT_END_ELLIPSIS):
        key = (size, weight)
        if key not in self.fonts:
            self.fonts[key] = make_font(self.px(size), weight)
        self.surface.text(text, tuple(map(self.px, rect)), self.fonts[key], color, flags)

    def render(self):
        # A color key would leave opaque pale pixels around antialiased strokes.
        self.surface.pixels[:] = ink_table(PANEL, self.surface.acrylic)[0]
        self.draw()
        self.surface.present(self.hwnd)

    def sync(self):
        bounds = client_bounds(self.layer.target)
        self.layer.place(inside(bounds, self.width, self.height, *self.offset))

    def proc(self, hwnd, msg, wp, lp):
        if msg == C.WM_NCHITTEST:
            return C.HTTRANSPARENT
        if msg == C.WM_MOUSEACTIVATE:
            return C.MA_NOACTIVATE
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    def close(self):
        self.layer.close()
        gui.DestroyWindow(self.hwnd)
        gui.UnregisterClass(self.atom, api.GetModuleHandle(None))
        self.surface.close()
        for font in self.fonts.values():
            gui.DeleteObject(font)


class StatusPanel(AcrylicPanel):
    """Two-line status panel anchored to the upper right of the target."""

    def __init__(self, target, caption):
        self.title = self.detail = None
        super().__init__(caption, 328, 104, target, Layer.STATUS, (-18, 18))

    def draw(self):
        self.fill((0, 16, 4, 88), BLUE)
        self.text(self.title, (18, 10, 312, 38), 16, weight=600)
        self.text(self.detail, (18, 44, 312, 96), 14, MUTED,
                  flags=C.DT_WORDBREAK | C.DT_END_ELLIPSIS)

    def update(self, title, detail):
        if (title, detail) != (self.title, self.detail):
            self.title, self.detail = title, detail
            self.render()
        self.sync()
