"""Place the live GDI and Tk overlays immediately above the same game client."""
import ctypes as ct
from ctypes import wintypes as wt
from enum import IntEnum


class Layer(IntEnum):
    BOXES = 1
    COUNT = 2
    CONSOLE = 3
    MAP = 4
    STATUS = 5


user = ct.WinDLL('user32', use_last_error=True)
user.GetClientRect.argtypes = (wt.HWND, ct.POINTER(wt.RECT))
user.ClientToScreen.argtypes = (wt.HWND, ct.POINTER(wt.POINT))
user.GetWindowRect.argtypes = (wt.HWND, ct.POINTER(wt.RECT))
user.GetWindow.argtypes = (wt.HWND, wt.UINT)
user.GetWindow.restype = wt.HWND
user.GetForegroundWindow.restype = wt.HWND
user.GetWindowLongW.argtypes = (wt.HWND, ct.c_int)
user.SetPropW.argtypes = (wt.HWND, wt.LPCWSTR, wt.HANDLE)
user.GetPropW.argtypes = (wt.HWND, wt.LPCWSTR)
user.GetPropW.restype = wt.HANDLE
user.RemovePropW.argtypes = (wt.HWND, wt.LPCWSTR)
user.SetWindowPos.argtypes = (wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT)
user.ShowWindow.argtypes = (wt.HWND, ct.c_int)
user.IsWindowVisible.argtypes = user.IsIconic.argtypes = (wt.HWND,)
GW_HWNDPREV = 3
GWL_EXSTYLE, WS_EX_TOPMOST = -20, 8
HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2
SWP_NOZORDER, SWP_NOACTIVATE, SWP_SHOWWINDOW, SWP_NOOWNERZORDER = 4, 16, 64, 512


def client_bounds(target):
    if not user.IsWindowVisible(target) or user.IsIconic(target):
        return None
    origin, rect = wt.POINT(), wt.RECT()
    if not user.GetClientRect(target, ct.byref(rect)) or not user.ClientToScreen(target, ct.byref(origin)):
        return None
    if rect.right > 0 and rect.bottom > 0:
        return origin.x, origin.y, rect.right, rect.bottom


def inside(bounds, width, height, dx, dy):
    """Negative offsets anchor from the right or bottom edge."""
    if not bounds:
        return None
    x, y, w, h = bounds
    if width > w or height > h:
        return None
    left = dx if dx >= 0 else w - width + dx
    top = dy if dy >= 0 else h - height + dy
    return (x + max(0, min(left, w - width)), y + max(0, min(top, h - height)), width, height)


def _topmost(hwnd):
    return bool(user.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)


class GameLayer:
    def __init__(self, hwnd, target, layer):
        self.hwnd, self.target, self.layer = hwnd, target, layer
        self._placement_error = None
        self._last_state = None
        # Mark only our own windows. Do not reparent the game or change its Z order.
        self.key = f'Zhuiguang.Layer.{target}'
        if not user.SetPropW(hwnd, self.key, layer):
            raise ct.WinError(ct.get_last_error())

    def close(self):
        user.RemovePropW(self.hwnd, self.key)

    def _above(self, foreground=False):
        # Hidden IME windows owned by the game can reject SetWindowPos with
        # access denied. Keep the first *visible* covering window above us.
        above = self.target
        visited = set()
        while above not in visited:
            visited.add(above)
            above = user.GetWindow(above, GW_HWNDPREV)
            if not above or above == self.hwnd:
                break
            if not user.IsWindowVisible(above):
                continue
            rank = user.GetPropW(above, self.key)
            # During activation our siblings may still be in the normal band.
            # Never demote a foreground overlay by inserting it behind one.
            if foreground and (not rank or not _topmost(above)):
                continue
            if not rank or rank >= self.layer:
                break
        return None if above in visited else above

    def _position(self, above, bounds, flags):
        if user.SetWindowPos(self.hwnd, above, *bounds, flags):
            self._placement_error = None
            return True
        error = ct.get_last_error()
        if error != self._placement_error:
            self._placement_error = error
            print(f'[overlay] {self.layer.name} SetWindowPos failed winerror={error} '
                  f'hwnd={self.hwnd} after={above} bounds={bounds}', flush=True)
        return False

    def place(self, bounds):
        """Return true when a shown or reordered window may need repainting."""
        visible = user.IsWindowVisible(self.hwnd)
        if not bounds:
            if visible:
                user.ShowWindow(self.hwnd, 0)
            self._last_state = None
            return False
        x, y, w, h = bounds
        flags = SWP_NOACTIVATE | SWP_NOOWNERZORDER
        if not visible:
            flags |= SWP_SHOWWINDOW
        foreground = user.GetForegroundWindow() == self.target
        game_top = _topmost(self.target)
        overlay_top = _topmost(self.hwnd)
        # HWND_TOP can leave a background process's normal window behind
        # the newly activated game. Only promote our own nonactivating windows.
        if foreground and not overlay_top:
            if not self._position(HWND_TOPMOST, bounds, flags):
                return False
            overlay_top = _topmost(self.hwnd)
        elif not foreground and not game_top and overlay_top:
            if not self._position(HWND_NOTOPMOST, bounds, flags & ~SWP_SHOWWINDOW):
                return False
            overlay_top = _topmost(self.hwnd)
        above = self._above(foreground)
        ordered = above == self.hwnd and overlay_top == (foreground or game_top)
        state = (foreground, game_top, overlay_top, ordered)
        changed = state != self._last_state
        if changed and self.layer == Layer.BOXES:
            print(f'[overlay] BOXES foreground={foreground} game_top={game_top} '
                  f'overlay_top={overlay_top} ordered={ordered} bounds={bounds}', flush=True)
        self._last_state = state
        if ordered:
            rect = wt.RECT()
            if visible and user.GetWindowRect(self.hwnd, ct.byref(rect)) and (
                    rect.left, rect.top, rect.right, rect.bottom) == (x, y, x + w, y + h):
                return changed
            flags |= SWP_NOZORDER
        elif foreground:
            if not overlay_top or not above or above == self.hwnd:
                above = HWND_TOPMOST
        elif not above or (not game_top and _topmost(above)):
            above = HWND_TOPMOST if game_top else HWND_TOP
        # A covering window can disappear between GetWindow and SetWindowPos.
        # Retry on the next UI tick instead of raising the overlay to the desktop top.
        return self._position(above, bounds, flags)
