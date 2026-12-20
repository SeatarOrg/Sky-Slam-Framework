"""Windows acrylic backdrop shared by the small GDI and Tk windows."""
import ctypes as ct
from ctypes import wintypes as wt
import os


class _AccentPolicy(ct.Structure):
    _fields_ = [('state', wt.DWORD), ('flags', wt.DWORD),
                ('tint', wt.DWORD), ('animation', wt.DWORD)]


class _CompositionAttribute(ct.Structure):
    _fields_ = [('attribute', ct.c_int), ('data', ct.POINTER(_AccentPolicy)),
                ('size', ct.c_size_t)]


def enable_acrylic(hwnd):
    if os.environ.get('SKY_ACRYLIC') == '0':
        return False
    try:
        apply = ct.windll.user32.SetWindowCompositionAttribute
    except AttributeError:
        return False
    apply.argtypes = (wt.HWND, ct.POINTER(_CompositionAttribute))
    apply.restype = wt.BOOL
    # WCA_ACCENT_POLICY, ACCENT_ENABLE_ACRYLICBLURBEHIND, AABBGGRR.
    policy = _AccentPolicy(4, 0, 0xBEFFFAF5, 0)
    attribute = _CompositionAttribute(19, ct.pointer(policy), ct.sizeof(policy))
    return bool(apply(hwnd, ct.byref(attribute)))


def apply_tk_acrylic(root, key):
    """Expose the backdrop through panel pixels only, never fade the canvas."""
    root.update_idletasks()
    ancestor = ct.windll.user32.GetAncestor
    ancestor.argtypes = (wt.HWND, wt.UINT)
    ancestor.restype = wt.HWND
    hwnd = ancestor(root.winfo_id(), 2)  # GA_ROOT, Tk's outer window
    root.attributes('-transparentcolor', key)
    if not enable_acrylic(hwnd):
        root.attributes('-transparentcolor', '')
    return hwnd
