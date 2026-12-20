import importlib.util
import unittest
from unittest.mock import patch

import numpy as np


@unittest.skipUnless(importlib.util.find_spec('win32gui'), 'Run in the sky-capture environment')
class OverlayTextTests(unittest.TestCase):
    def test_lock_uses_its_own_frame_and_expires_to_green_boxes(self):
        from tools.live import overlay_frame

        latest = dict(timestamp=1.1, sequence=2, overlay=[dict(label='player')])
        tracked = dict(timestamp=1., sequence=1, overlay=[dict(label='candle', locked=True)])
        self.assertIs(overlay_frame(1.1, latest, tracked), tracked)
        self.assertIs(overlay_frame(1.36, latest, tracked), latest)
        self.assertIs(overlay_frame(1.1, latest, None), latest)
        self.assertIsNone(overlay_frame(2.2, latest, tracked))

    def test_locked_outline_is_orange_and_repaints_green_without_motion(self):
        from modules.yolo.window import C, PanelSurface, YoloWindow, api, gui

        target = gui.CreateWindowEx(0, 'Static', '', C.WS_POPUP, 0, 0, 1280, 720,
                                    0, 0, api.GetModuleHandle(None), None)
        self.addCleanup(gui.DestroyWindow, target)
        window = YoloWindow(target)
        self.addCleanup(window.close)
        surface = PanelSurface(1280, 720, False)
        self.addCleanup(surface.close)
        player = dict(label='player', score=.9, xyxy=[100, 100, 180, 200])
        candle = dict(label='small_red_candle', score=.8, xyxy=[400, 100, 460, 200])
        bounds = (0, 0, 1280, 720)
        with (patch('modules.yolo.window.client_bounds', return_value=bounds),
              patch.object(window.layer, 'place', return_value=False),
              patch.object(window.badge, 'sync'),
              patch.object(gui, 'InvalidateRect'), patch.object(gui, 'PumpWaitingMessages'),
              patch.object(gui, 'UpdateWindow') as repaint,
              patch.object(gui, 'BeginPaint', return_value=(surface.dc, None)),
              patch.object(gui, 'EndPaint'), patch.object(gui, 'GetClientRect', return_value=bounds)):
            for locked, color in [(True, api.RGB(255, 152, 0)), (False, api.RGB(48, 240, 115))]:
                repaint.reset_mock()
                window.update(True, [player, dict(candle, locked=locked)])
                repaint.assert_called_once_with(window.hwnd)
                window.proc(window.hwnd, C.WM_PAINT, 0, 0)
                self.assertEqual(gui.GetPixel(surface.dc, 400, 150), color)
                self.assertEqual(gui.GetPixel(surface.dc, 100, 150), api.RGB(48, 240, 115))

    def test_rounded_windows_clip_corners_and_keep_center_after_render(self):
        from modules.yolo.window import DetectionBadge
        from tools.overlay import ConsoleDisplay, NavigationStatus
        from tools.window_primitives import C, api, gui, round_panel

        # A hidden target keeps the real layered windows off the desktop.
        target = gui.CreateWindowEx(0, 'Static', '', C.WS_POPUP, 0, 0, 520, 410,
                                    0, 0, api.GetModuleHandle(None), None)
        self.addCleanup(gui.DestroyWindow, target)

        def check_region(hwnd, width, height):
            region = gui.CreateRectRgnIndirect((0, 0, 1, 1))
            gui.GetWindowRgn(hwnd, region)
            self.assertEqual(gui.GetRgnBox(region)[1], (0, 0, width, height))
            for x in (0, width - 1):
                for y in (0, height - 1):
                    self.assertFalse(gui.PtInRegion(region, x, y))
            self.assertTrue(gui.PtInRegion(region, width // 2, 0))
            self.assertTrue(gui.PtInRegion(region, width // 2, height // 2))

        for dpi in (96, 144, 192):
            round_panel(target, 520, 410, dpi)
            check_region(target, 520, 410)
        for cls in (ConsoleDisplay, NavigationStatus, DetectionBadge):
            with self.subTest(panel=cls.__name__):
                panel = cls(target)
                try:
                    if cls is ConsoleDisplay:
                        panel.append('测试')
                    elif cls is NavigationStatus:
                        panel.update('导航', '测试')
                    else:
                        panel.count = 1
                        panel.render()
                    check_region(panel.hwnd, panel.width, panel.height)
                finally:
                    panel.close()

    def test_ink_preserves_glyph_coverage_without_a_light_fringe(self):
        from modules.yolo.window import INK, ink_table

        pixels = ink_table(INK, True)
        np.testing.assert_array_equal(pixels[:, 3], np.arange(256))
        np.testing.assert_array_equal(pixels[0], [0, 0, 0, 0])
        np.testing.assert_array_equal(pixels[128], [34, 22, 15, 128])
        np.testing.assert_array_equal(pixels[255], [67, 44, 29, 255])
        opaque = ink_table(INK, False)
        self.assertTrue(np.all(opaque[:, 3] == 255))
        np.testing.assert_array_equal(opaque[0], [255, 250, 245, 255])
        np.testing.assert_array_equal(opaque[255], pixels[255])

    def test_count_fits_and_repainting_clears_old_text(self):
        from modules.yolo.window import DetectionBadge, PanelSurface, gui

        # Exercise the actual font and bitmap without displaying a window.
        for dpi in (96, 120, 144, 192):
            with self.subTest(dpi=dpi):
                badge = DetectionBadge.__new__(DetectionBadge)
                badge.dpi = dpi
                badge.fonts = {}
                surface = badge.surface = PanelSurface(badge.px(166), badge.px(30), True)
                try:
                    badge.count = 999
                    badge.draw()
                    font, = badge.fonts.values()
                    old = gui.SelectObject(surface.dc, font)
                    try:
                        width, _ = gui.GetTextExtentPoint32(surface.dc, 'YOLO · 999 个目标')
                    finally:
                        gui.SelectObject(surface.dc, old)
                    self.assertLessEqual(width, badge.px(160) - badge.px(20))
                    alpha = surface.pixels[:, badge.px(20):, 3]
                    self.assertEqual(alpha.max(), 255)
                    surface.text('', (badge.px(20), 0, badge.px(166), badge.px(30)), font, 0, 0)
                    self.assertFalse(alpha.any())
                finally:
                    surface.close()
                    for font in badge.fonts.values():
                        gui.DeleteObject(font)
