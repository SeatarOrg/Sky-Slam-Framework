"""Foreground-only relative mouse movement for live capture and benchmarks."""
from collections import deque
from copy import copy
import ctypes as ct
from ctypes import wintypes as wt
import math
import time


class MouseIntervals:
    """Consume observations by capture timestamp, independent of worker latency."""
    def __init__(self):
        self.pending = deque()
        self.recent = deque()
        self.previous = None
        self.focused = False
        self.since = None

    def focus(self, at, focused):
        self.pending.append((at, 'focus', focused, None))

    def move(self, at, dx, dy):
        self.pending.append((at, 'move', dx, dy))

    def preview_path(self, captured):
        # The benchmark still needs every event when a worker reports a
        # (possibly skipped or delayed) frame. Advance only a snapshot here.
        snapshot = copy(self)
        snapshot.pending = self.pending.copy()
        snapshot.recent = self.recent.copy()
        return snapshot.sample(captured).get('path_100ms')

    def sample(self, captured):
        previous = self.previous
        if previous is not None and captured <= previous:
            return dict(status='clock')
        self.previous = captured
        dx = dy = count = 0
        path = 0.
        status = None
        while self.pending and self.pending[0][0] <= captured:
            at, kind, x, y = self.pending.popleft()
            if kind == 'focus':
                self.focused = x
                self.recent.clear()
                self.since = at if x else None
                status = 'focus_change'
            elif self.focused:
                if x is None:
                    self.recent.clear()
                    self.since = at
                    status = 'unsupported'
                    continue
                distance = math.hypot(x, y)
                self.recent.append((at, distance))
                dx += x
                dy += y
                count += 1
                path += distance
        if not self.focused:
            return dict(status='background')
        if previous is None or status:
            return dict(status='first' if previous is None else status)
        while self.recent and self.recent[0][0] <= captured - .1:
            self.recent.popleft()
        recent = sum(d for _, d in self.recent) if self.since <= captured - .1 else None
        return dict(status='ok', dx=dx, dy=dy, events=count, path=round(path, 3),
                    path_100ms=round(recent, 3) if recent is not None else None)


class Device(ct.Structure):
    _fields_ = [('page', wt.USHORT), ('usage', wt.USHORT), ('flags', wt.DWORD), ('target', wt.HWND)]


class RawMouse(ct.Structure):
    # RAWINPUTHEADER followed by RAWMOUSE. The buttons union is DWORD-aligned.
    _fields_ = [('kind', wt.DWORD), ('size', wt.DWORD), ('device', wt.HANDLE), ('param', wt.WPARAM),
                ('flags', wt.USHORT), ('buttons', wt.DWORD), ('raw_buttons', wt.DWORD),
                ('dx', wt.LONG), ('dy', wt.LONG), ('extra', wt.DWORD)]


class WindowMouse:
    """Message-only window on the capture thread. Never inject or suppress input."""
    def __init__(self, target):
        import win32api
        import win32con
        import win32gui
        self.gui = win32gui
        self.target = target
        self.samples = MouseIntervals()
        self.focused = None
        self.hwnd = None
        self.registered = False
        self.user = ct.WinDLL('user32', use_last_error=True)
        self.user.RegisterRawInputDevices.argtypes = [ct.POINTER(Device), wt.UINT, wt.UINT]
        self.user.GetRawInputData.argtypes = [wt.HANDLE, wt.UINT, ct.c_void_p, ct.POINTER(wt.UINT), wt.UINT]
        self.user.GetRawInputData.restype = wt.UINT
        self.tick = win32api.GetTickCount
        wc = win32gui.WNDCLASS()
        wc.hInstance = self.instance = win32api.GetModuleHandle(None)
        wc.lpszClassName = f'SkyBenchmarkMouse_{id(self)}'
        wc.lpfnWndProc = self._message
        self.atom = win32gui.RegisterClass(wc)
        try:
            self.hwnd = win32gui.CreateWindowEx(0, self.atom, '', 0, 0, 0, 0, 0,
                                                win32con.HWND_MESSAGE, 0, self.instance, None)
            self._register(0x100, self.hwnd)  # RIDEV_INPUTSINK
            self.registered = True
            self.pump()
        except BaseException:
            self.close()
            raise

    def _register(self, flags, hwnd):
        mouse = Device(1, 2, flags, hwnd)
        if not self.user.RegisterRawInputDevices(ct.byref(mouse), 1, ct.sizeof(mouse)):
            raise ct.WinError(ct.get_last_error())

    def _focus(self, at):
        focused = self.gui.GetForegroundWindow() == self.target
        if self.focused != focused:
            self.focused = focused
            self.samples.focus(at, focused)

    def _message(self, hwnd, msg, wp, lp):
        if msg == 0x00FF:  # WM_INPUT
            # Convert the queued message tick to capture's monotonic time base.
            age_ms = ct.c_int32(self.tick() - self.user.GetMessageTime()).value
            at = round(time.monotonic() - max(0, age_ms) / 1000, 9)
            self._focus(at)
            if self.focused:
                raw = RawMouse()
                size = wt.UINT(ct.sizeof(raw))
                n = self.user.GetRawInputData(lp, 0x10000003, ct.byref(raw), ct.byref(size),
                                              RawMouse.flags.offset)
                if n != ct.sizeof(raw) or raw.kind != 0 or raw.flags & 1:
                    self.samples.move(at, None, None)  # absolute devices are not counts
                elif raw.dx or raw.dy:
                    self.samples.move(at, raw.dx, raw.dy)
        return self.gui.DefWindowProc(hwnd, msg, wp, lp)

    def pump(self):
        self.gui.PumpWaitingMessages()
        self._focus(time.monotonic())

    def sample(self, captured):
        # Capture and publication may themselves have queued mouse messages.
        self.pump()
        return self.samples.sample(captured)

    def close(self):
        try:
            if self.registered:
                self._register(1, None)  # RIDEV_REMOVE
                self.registered = False
        finally:
            if self.hwnd:
                self.gui.DestroyWindow(self.hwnd)
                self.hwnd = None
            if self.atom:
                self.gui.UnregisterClass(self.atom, self.instance)
                self.atom = None
