import ast
import importlib.util
import threading
from unittest.mock import Mock, patch
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def class_names(path):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    return [node.name for node in tree.body if isinstance(node, ast.ClassDef)]


class WindowOwnershipTests(unittest.TestCase):
    def test_framework_owns_console_and_navigation_status(self):
        self.assertCountEqual(class_names(ROOT / 'tools' / 'overlay.py'), ['ConsoleDisplay', 'NavigationStatus'])

    def test_module_windows_are_defined_in_their_modules(self):
        self.assertIn('YoloWindow', class_names(ROOT / 'modules' / 'yolo' / 'window.py'))
        self.assertIn('LocalizationStatus', class_names(ROOT / 'modules' / 'hloc' / 'status.py'))

    def test_live_routes_display_windows_to_modules(self):
        source = (ROOT / 'tools' / 'live.py').read_text(encoding='utf-8')
        self.assertIn('from modules.yolo.window import YoloWindow', source)
        self.assertIn("ROOT / 'modules' / 'hloc' / 'window.py'", source)
        self.assertNotIn("'event': 'status'", source)
        self.assertIn('report_status=navigation_status.update', source)
        self.assertIn('navigation_status.sync()', source)
        viewer = (ROOT / 'modules' / 'hloc' / 'window.py').read_text(encoding='utf-8')
        self.assertNotIn('NavigationStatus', viewer)
        self.assertNotIn("event['event'] == 'status'", viewer)
        code = (ROOT / 'tools' / 'live_navigation.py').read_text(encoding='utf-8')
        self.assertNotIn('NavigationStatus', code)
        self.assertNotIn('request_display', code)

    def test_standalone_yolo_reuses_the_module_window(self):
        source = (ROOT / 'modules' / 'yolo' / 'test' / 'realtime.py').read_text(encoding='utf-8')
        self.assertIn('from window import YoloWindow', source)
        self.assertIn('overlay = YoloWindow(self.hwnd)', source)
        self.assertNotIn('class Overlay:', source)

    def test_standalone_hloc_routes_through_the_module_window(self):
        launcher = (ROOT / 'modules' / 'hloc' / 'run_point_cloud_live.bat').read_text(encoding='utf-8')
        shim = (ROOT / 'modules' / 'hloc' / 'point_cloud_live.pyw').read_text(encoding='utf-8')
        window = (ROOT / 'modules' / 'hloc' / 'window.py').read_text(encoding='utf-8')
        self.assertIn('python window.py', launcher)
        self.assertIn('from window import main', shim)
        self.assertIn('from modules.hloc.standalone import start_app', window)
        self.assertIn('from modules.hloc import standalone', window)
        self.assertNotIn('__getattr__', window)


@unittest.skipUnless(importlib.util.find_spec('win32gui'), 'Requires Windows and pywin32')
class OverlayWindowTests(unittest.TestCase):
    def test_navigation_logs_blocked_start_and_keeps_progress_in_status(self):
        import win32con
        from tools import live_navigation

        status, log, set_mode = Mock(), Mock(), Mock()
        store = Mock(rates={}, movement=Mock(speed=1.0, offset=0.0))
        ticks = iter([[{'kind': 'hloc', 'event': 'ready'}], [], []])
        press = iter([0, 0x8000, 0])

        def key_state(key):
            return next(press) if key == win32con.VK_F10 else 0

        with patch('win32api.GetAsyncKeyState', side_effect=key_state), \
                patch('win32gui.GetForegroundWindow', return_value=42), \
                patch.object(live_navigation, 'RecordedCameraTurn'), \
                patch.object(live_navigation, 'time') as clock:
            clock.monotonic.side_effect = [0, 1, 2, 3, 4]
            live_navigation.run_navigation(42, lambda: next(ticks), Mock(), 4, Mock(),
                                           history=Mock(short=[], long=[]), store=store,
                                           report_status=status, log_event=log, set_mode=set_mode)
        set_mode.assert_not_called()
        self.assertEqual(status.call_args_list[1].args[0], '等待 YOLO 就绪')
        status.assert_called_with('无法启动视觉导航', '等待 YOLO 就绪后再按 F10')
        log.assert_called_once_with('无法启动视觉导航 · 等待 YOLO 就绪后再按 F10')

    def test_navigation_switches_once_per_stage_and_restores_on_exit(self):
        import win32con
        from tools import live_navigation

        for initial, outcome in [('hloc', 'success'), ('yolo', 'failure'), ('hloc', 'escape'),
                                 ('yolo', 'early failure')]:
            with self.subTest(initial=initial, outcome=outcome):
                ui_thread = threading.get_ident()
                mode = initial
                switches = []
                tick = 0
                manual_tick = None
                finish = threading.Event()
                log = Mock()

                def set_mode(value):
                    nonlocal mode
                    self.assertEqual(threading.get_ident(), ui_thread)
                    previous, mode = mode, value
                    switches.append(value)
                    return previous

                def update_live():
                    nonlocal tick, mode, manual_tick
                    tick += 1
                    if tick == 1:
                        return [dict(kind=kind, event='ready') for kind in ('hloc', 'yolo')]
                    if switches == ['hloc', 'yolo'] and manual_tick is None:
                        # Simulate a manual F12 switch after the automatic handoff.
                        mode = 'hloc'
                        manual_tick = tick
                    if manual_tick is not None and tick == manual_tick + 2:
                        self.assertEqual(mode, 'hloc')
                        if outcome != 'escape':
                            finish.set()
                    return []

                def key_state(key):
                    if key == win32con.VK_F10 and tick == 1:
                        return 0x8000
                    if key == win32con.VK_ESCAPE and outcome == 'escape' and manual_tick is not None:
                        if tick >= manual_tick + 2:
                            return 0x8000
                    return 0

                def cruise(*args, **kwargs):
                    self.assertEqual(mode, 'hloc')
                    if outcome == 'early failure':
                        raise RuntimeError('HLoc failed')

                def approach(name, frames, hold, turn, tilt, check, *args, **kwargs):
                    while not finish.wait(.005):
                        check()
                    if outcome == 'failure':
                        raise RuntimeError('YOLO failed')
                    return []

                with (patch('win32api.GetAsyncKeyState', side_effect=key_state),
                      patch('win32gui.GetForegroundWindow', return_value=42),
                      patch.object(live_navigation, 'RecordedCameraTurn'),
                      patch.object(live_navigation, 'navigate_forward', side_effect=cruise),
                      patch.object(live_navigation, 'approach', side_effect=approach),
                      patch.object(live_navigation, 'finish_visual_navigation') as interact,
                      patch.object(live_navigation, 'time') as clock):
                    # Stop after the start and outcome messages, with a bounded timeout.
                    clock.monotonic.side_effect = lambda: 200 if log.call_count >= 2 else tick
                    clock.sleep.side_effect = threading.Event().wait
                    live_navigation.run_navigation(42, update_live, Mock(), 200, Mock(),
                        history=Mock(short=[], long=[]), store=Mock(rates={}, movement=Mock(speed=1., offset=0.)),
                        report_status=Mock(), set_mode=set_mode, log_event=log)
                expected = {'success': '已确认提示并按 F', 'escape': '导航已停止'}.get(outcome, '导航失败')
                self.assertTrue(log.call_args.args[0].startswith(expected))
                self.assertEqual(switches, ['hloc', initial] if outcome == 'early failure'
                                 else ['hloc', 'yolo', initial])
                self.assertEqual(mode, initial)
                self.assertEqual(interact.called, outcome == 'success')

    def test_status_follows_target_even_without_new_messages(self):
        from tools.overlay import NavigationStatus
        from tools.window_primitives import AcrylicPanel

        with patch.object(AcrylicPanel, '__init__', return_value=None), \
                patch('tools.window_primitives.client_bounds') as bounds:
            panel = NavigationStatus(42)
            panel.layer = Mock(target=42)
            panel.width, panel.height, panel.offset = 328, 104, (-18, 18)
            panel.render = Mock()
            bounds.side_effect = [(0, 0, 1920, 1080), None, (100, 50, 1920, 1080)]
            panel.update('导航', '等待定位')
            panel.layer.place.assert_called_with((1574, 18, 328, 104))
            panel.sync()
            panel.layer.place.assert_called_with(None)
            panel.sync()
            panel.layer.place.assert_called_with((1674, 68, 328, 104))
            panel.render.assert_called_once()
            self.assertEqual((panel.title, panel.detail), ('导航', '等待定位'))

    @unittest.skipUnless(importlib.util.find_spec('tkinter'), 'Requires Tk')
    def test_standalone_prefers_project_map_and_accepts_legacy_cache(self):
        from modules.hloc import standalone

        cloud = ROOT / 'map' / 'sample' / 'fused.ply'
        with patch.object(standalone, 'map_reference', create=True) as locate, \
                patch.object(standalone, 'ready_reference', create=True) as ready:
            locate.side_effect = [(None, 'project'), (None, 'project'), (None, 'legacy')]
            ready.side_effect = ['prepared', None, 'previous']
            self.assertEqual(standalone.prepared_reference(cloud), 'prepared')
            locate.assert_called_once_with(cloud, cache_root=cloud.parent / '.hloc-cache')
            self.assertEqual(standalone.prepared_reference(cloud), 'previous')
            locate.assert_called_with(cloud)
            ready.assert_called_with('legacy')

    @unittest.skipUnless(importlib.util.find_spec('tkinter'), 'Requires Tk')
    def test_standalone_releases_status_on_stop_and_close(self):
        from modules.hloc import standalone

        app = Mock(spec=standalone.App)
        app.close_status = standalone.App.close_status.__get__(app)
        app.root = app.cloud = app.position = app.status = app.speed = Mock()
        app.window_picker = app.stop_button = app.start_button = app.status_label = Mock()
        app.exit = Mock()
        app.choice = Mock()
        app.choice.get.return_value = 'game'
        app.windows = {'game': 42}
        app.generation = 0
        app.reference, app.preparing, app.request = 'reference', None, None
        with patch.object(standalone, 'USER32'), patch.object(standalone, 'LocalizationStatus') as status:
            standalone.App.start(app)
            status.assert_called_once_with(42)
            standalone.App.stop(app)
            status.return_value.close.assert_called_once()
            self.assertIsNone(app.localization_status)
            status.reset_mock()
            standalone.App.start(app)
            standalone.App.close(app)
            status.return_value.close.assert_called_once()
            self.assertIsNone(app.localization_status)


if __name__ == '__main__':
    unittest.main()
