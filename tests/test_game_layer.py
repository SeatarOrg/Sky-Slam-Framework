import sys
import unittest
from unittest.mock import patch


@unittest.skipUnless(sys.platform == 'win32', 'The live overlays use Win32')
class GameLayerTests(unittest.TestCase):
    def setUp(self):
        from tools import game_layer as gl

        self.gl = gl
        native = patch.object(gl, 'user')
        self.user = native.start()
        self.addCleanup(native.stop)
        self.user.GetWindowLongW.return_value = 0
        self.user.IsWindowVisible.return_value = True
        self.user.IsIconic.return_value = False
        self.game, self.cover, self.status = 11, 12, 13
        self.user.GetForegroundWindow.return_value = self.cover
        self.layer = gl.GameLayer(self.status, self.game, gl.Layer.STATUS)

    def test_game_relative_offsets_and_drag_limits(self):
        bounds = (-1920, 100, 1920, 1080)
        self.assertEqual(self.gl.inside(bounds, 410, 130, -18, 18), (-428, 118, 410, 130))
        self.assertEqual(self.gl.inside(bounds, 460, 223, 18, -18), (-1902, 939, 460, 223))
        self.assertEqual(self.gl.inside(bounds, 520, 410, 1800, 900), (-520, 770, 520, 410))
        self.assertIsNone(self.gl.inside(bounds, 2000, 200, 0, 0))

    def test_insert_below_cover_and_above_sibling_overlays(self):
        boxes, console = 14, 15
        above = {self.game: boxes, boxes: console, console: self.cover}
        ranks = {boxes: self.gl.Layer.BOXES, console: self.gl.Layer.CONSOLE}
        self.user.GetWindow.side_effect = lambda hwnd, _: above[hwnd]
        self.user.GetPropW.side_effect = lambda hwnd, key: ranks.get(hwnd)
        self.layer.place((400, 20, 410, 130))
        flags = self.gl.SWP_NOACTIVATE | self.gl.SWP_NOOWNERZORDER
        self.user.SetWindowPos.assert_called_once_with(self.status, self.cover, 400, 20, 410, 130, flags)

    def test_show_yolo_below_visible_cover_skipping_hidden_ime_windows(self):
        boxes = 14
        layer = self.gl.GameLayer(boxes, self.game, self.gl.Layer.BOXES)
        hidden = list(range(20, 28))
        order = [self.game, *hidden, self.cover]
        above = dict(zip(order, order[1:]))
        self.user.GetWindow.side_effect = lambda hwnd, _: above[hwnd]
        self.user.IsWindowVisible.side_effect = lambda hwnd: hwnd in (self.game, self.cover)
        self.user.GetPropW.return_value = None
        self.user.SetWindowPos.side_effect = lambda hwnd, after, *args: after not in hidden
        layer.place((0, 0, 1920, 1080))
        flags = self.gl.SWP_NOACTIVATE | self.gl.SWP_NOOWNERZORDER | self.gl.SWP_SHOWWINDOW
        self.user.SetWindowPos.assert_called_once_with(boxes, self.cover, 0, 0, 1920, 1080, flags)

    def test_hidden_windows_above_background_game_do_not_block_show(self):
        self.user.GetWindow.side_effect = [21, 22, None]
        self.user.IsWindowVisible.return_value = False
        self.layer.place((10, 10, 410, 130))
        self.assertEqual(self.user.SetWindowPos.call_args.args[1], self.gl.HWND_TOP)
        self.assertTrue(self.user.SetWindowPos.call_args.args[-1] & self.gl.SWP_SHOWWINDOW)

    def test_focus_round_trip_promotes_then_restores_below_cover_without_activation(self):
        gl = self.gl
        bounds = (0, 0, 1920, 1080)
        top = set()
        def position(hwnd, after, *args):
            if after == gl.HWND_TOPMOST:
                top.add(hwnd)
            elif after == gl.HWND_NOTOPMOST:
                top.discard(hwnd)
            return True

        def rect(hwnd, out):
            out._obj.right, out._obj.bottom = bounds[2:]
            return True

        self.user.SetWindowPos.side_effect = position
        self.user.GetWindowRect.side_effect = rect
        self.user.GetWindowLongW.side_effect = lambda h, _: gl.WS_EX_TOPMOST if h in top else 0
        self.user.GetPropW.return_value = None
        self.user.GetWindow.side_effect = lambda h, _: self.status if top else self.cover
        for _ in range(2):
            self.user.GetForegroundWindow.return_value = self.game
            self.assertTrue(self.layer.place(bounds))
            self.assertFalse(self.layer.place(bounds))
            self.user.GetForegroundWindow.return_value = self.cover
            self.assertTrue(self.layer.place(bounds))
        calls = self.user.SetWindowPos.call_args_list
        self.assertEqual([c.args[1] for c in calls], [gl.HWND_TOPMOST, gl.HWND_NOTOPMOST, self.cover]*2)
        self.assertTrue(all(c.args[0] == self.status and c.args[-1] & gl.SWP_NOACTIVATE for c in calls))

    def test_foreground_skips_normal_siblings_and_ime_but_respects_topmost_status(self):
        gl = self.gl
        boxes, badge, ime = 14, 15, 16
        layer = gl.GameLayer(boxes, self.game, gl.Layer.BOXES)
        self.user.GetForegroundWindow.return_value = self.game
        above = {self.game: ime, ime: badge, badge: self.cover, self.cover: self.status}
        self.user.GetWindow.side_effect = lambda h, _: above[h]
        self.user.IsWindowVisible.side_effect = lambda h: h != ime
        self.user.GetPropW.side_effect = lambda h, _: {badge: gl.Layer.COUNT, self.status: gl.Layer.STATUS}.get(h)
        self.user.GetWindowLongW.side_effect = lambda h, _: gl.WS_EX_TOPMOST if h in (boxes, self.status) else 0
        layer.place((0, 0, 1920, 1080))
        self.assertEqual(self.user.SetWindowPos.call_args.args[:2], (boxes, self.status))

    def test_foreground_retries_after_game_moves_above_already_topmost_overlay(self):
        self.user.GetForegroundWindow.return_value = self.game
        self.user.GetWindowLongW.return_value = self.gl.WS_EX_TOPMOST
        self.user.GetWindow.return_value = None
        self.layer.place((0, 0, 410, 130))
        self.assertEqual(self.user.SetWindowPos.call_args.args[1], self.gl.HWND_TOPMOST)

    def test_placement_denied_retries_below_cover_and_logs_once(self):
        self.user.GetWindow.return_value = self.cover
        self.user.GetPropW.return_value = None
        self.user.SetWindowPos.side_effect = [0, 0, 1, 0]
        with patch.object(self.gl.ct, 'get_last_error', return_value=5), patch('builtins.print') as log:
            for _ in range(4):
                self.layer.place((100, 200, 410, 130))
            self.assertEqual(log.call_count, 2)
            self.assertIn('winerror=5', log.call_args.args[0])
        self.assertEqual([call.args[1] for call in self.user.SetWindowPos.call_args_list], [self.cover]*4)

    def test_no_promotion_when_only_topmost_windows_are_above_game(self):
        self.user.GetWindow.return_value = self.cover
        self.user.GetPropW.return_value = None
        self.user.GetWindowLongW.side_effect = lambda h, _: self.gl.WS_EX_TOPMOST if h == self.cover else 0
        self.layer.place((30, 40, 410, 130))
        self.assertEqual(self.user.SetWindowPos.call_args.args[1], self.gl.HWND_TOP)

    def test_hide_when_minimized_and_avoid_reordering_on_move(self):
        self.user.IsIconic.return_value = True
        self.layer.place(self.gl.client_bounds(self.game))
        self.user.ShowWindow.assert_called_once_with(self.status, 0)
        self.user.SetWindowPos.assert_not_called()
        self.user.GetWindow.return_value = self.status
        self.layer.place((100, 200, 410, 130))
        self.assertTrue(self.user.SetWindowPos.call_args.args[-1] & self.gl.SWP_NOZORDER)
