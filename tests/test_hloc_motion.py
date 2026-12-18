"""No game, device, or GPU is required for the motion diagnostics checks."""
import csv
import ctypes as ct
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.benchmark import BenchmarkRun
from tools.window_mouse import MouseIntervals, RawMouse, WindowMouse
from tests.hloc_motion import angles, measure
from tests.performance import PerformanceRecorder


I = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
RIGHT = [[0, 0, -1], [0, 1, 0], [1, 0, 0]]


class MouseTests(unittest.TestCase):
    def test_preview_ignores_future_events_and_does_not_consume_diagnostics(self):
        samples = MouseIntervals()
        samples.focus(0, True)
        samples.sample(.01)
        samples.move(.10, 3, 4)
        samples.move(.13, -8, 0)
        samples.focus(.15, False)
        self.assertEqual(samples.preview_path(.12), 5.)
        self.assertEqual(samples.preview_path(.14), 13.)
        self.assertIsNone(samples.preview_path(.16))
        self.assertEqual(samples.sample(.12)['dx'], 3)
        self.assertEqual(samples.sample(.14)['dx'], -8)

    def test_capture_boundaries_reversal_and_rolling_window(self):
        samples = MouseIntervals()
        samples.focus(0, True)
        samples.move(.01, 3, 4)
        samples.move(.125, 3, 4)
        samples.move(.13, -3, -4)
        samples.move(.18, 9, 0)
        self.assertNotEqual(samples.sample(.05)['status'], 'ok')
        self.assertEqual(samples.sample(.125)['dx'], 3)
        self.assertEqual(samples.sample(.125), dict(status='clock'))
        self.assertEqual(samples.sample(.15), dict(status='ok', events=1, dx=-3, dy=-4, path=5., path_100ms=10.))
        self.assertEqual(samples.sample(.2)['dx'], 9)
        self.assertEqual(samples.sample(.3)['path'], 0)

    def test_background_and_absolute_mouse_are_missing(self):
        samples = MouseIntervals()
        samples.focus(0, True)
        samples.sample(.01)
        samples.move(.02, 4, -1)
        samples.focus(.03, False)
        samples.move(.04, 1000, 800)
        samples.focus(.08, True)
        self.assertEqual(samples.sample(.06), dict(status='background'))
        self.assertEqual(samples.sample(.09), dict(status='focus_change'))
        self.assertIsNone(samples.sample(.1)['path_100ms'])
        samples.move(.11, None, None)
        self.assertEqual(samples.sample(.12), dict(status='unsupported'))
        self.assertEqual(samples.sample(.13)['dx'], 0)

    def test_raw_packet_signed_counts_and_foreground_filter(self):
        mouse = WindowMouse.__new__(WindowMouse)
        mouse.user = Mock()
        mouse.gui = Mock()
        mouse.samples = MouseIntervals()
        mouse.target = 5
        mouse.focused = None
        mouse.tick = lambda: 5
        mouse.user.GetMessageTime.return_value = -5

        def read(handle, command, output, size, header):
            data = ct.cast(output, ct.POINTER(RawMouse)).contents
            data.dx, data.dy = -18, 9
            return ct.sizeof(data)

        mouse.user.GetRawInputData.side_effect = read
        mouse.gui.GetForegroundWindow.return_value = 5
        mouse._focus(0)
        mouse.sample(.05)
        with patch('tools.window_mouse.time.monotonic', return_value=.11):
            mouse._message(1, 255, 0, 42)
            self.assertEqual(mouse.sample(.105)['dx'], -18)
            mouse.gui.GetForegroundWindow.return_value = 7
            mouse._message(1, 255, 0, 43)
        self.assertEqual(mouse.user.GetRawInputData.call_count, 1)


class MotionTests(unittest.TestCase):
    def test_rotation_is_relative_and_signed(self):
        self.assertEqual(angles(I, RIGHT), (90., 90., 0.))
        self.assertEqual(angles(RIGHT, I), (90., -90., 0.))
        self.assertEqual(angles(RIGHT, RIGHT), (0., 0., 0.))
        self.assertEqual(angles(I, [[1, 0, 0], [0, 0, 1], [0, -1, 0]]), (90., 0., 90.))

    def test_missing_poses_inliers_and_invalid_time_do_not_create_rates(self):
        frame = dict(frame=2, sequence=2, active_points=0, captured=5,
                     events=[dict(event='flow', stage='live', reason='forward', input_points=60,
                                  forward_points=10)])
        prev = dict(sequence=1, captured=4, cam_from_world=I)
        row = measure(prev, frame, {})
        self.assertNotIn('turn_deg', row)
        self.assertNotIn('lost_points', row)
        self.assertEqual(row['forward_points'], 10)
        frame.update(cam_from_world=RIGHT, captured=4)
        frame['events'][0].update(reason='few_inliers', inliers=15)
        row = measure(prev, frame, {})
        self.assertNotIn('turn_deg_s', row)
        self.assertNotIn('lost_points_s', row)
        self.assertEqual(row['lost_points'], 45)
        prev.pop('cam_from_world')
        frame.update(captured=5)
        self.assertNotIn('turn_deg', measure(prev, frame, {}))

    @patch('tests.performance.time.monotonic', return_value=100.)
    def test_report_joins_request_source_and_live_points_before_takeover(self, clock):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = PerformanceRecorder(tmp, 3, map_name='test', reference='', workers=('hloc',),
                                           map_viewer=False)
            recorder.mark_ready('hloc')
            samples = MouseIntervals()
            samples.focus(100, True)
            samples.move(100.2, -3, 4)
            samples.move(100.21, 3, -4)
            samples.move(100.3, 50, 0)
            recorder.mouse = Mock(sample=samples.sample)

            def record(n, rotation, events, active):
                clock.return_value = 100.5 + n / 8
                recorder.record('hloc', dict(sequence=n*10, timestamp=100+n/8,
                                             processed_at=clock.return_value, processing_ms=1, result=None,
                                             tracking=dict(sequence=n, active_points=active,
                                                           cam_from_world=rotation, events=events)))
            record(1, I, [dict(event='request', request_id=1, at=1, frame=10, recovery=None,
                               tracked_points=60)], 60)
            record(2, RIGHT, [
                dict(event='flow', stage='live', reason='passed', input_points=60, inliers=42),
                dict(event='match', request_id=1, at=1.125, status='matched', search='global', points=120),
                dict(event='flow', stage='background', request_id=1, at=1.2, elapsed_ms=7,
                     reason='passed', input_points=120, inliers=90),
                dict(event='takeover', request_id=1, sequence=2, at=1.25, accepted=True, points=90,
                     minimum=40, active_points=42)], 90)
            listener = recorder.mouse
            summary = json.loads(recorder.finish().read_text(encoding='utf-8'))
            listener.close.assert_called_once()
            motion = summary['workers']['hloc']['stability']['motion']
            with (recorder.run_dir / summary['files']['motion']).open(encoding='utf-8') as stream:
                a, b = list(csv.DictReader(stream))
            self.assertEqual((a['match_ms'], a['elapsed_ms'], b['match_ms']), ('125.0', '250.0', ''))
            self.assertEqual((b['lost_points'], b['lost_points_s'], b['active_points']), ('18', '144.0', '90'))
            self.assertEqual((b['turn_deg'], b['turn_deg_s']), ('90.0', '720.0'))
            self.assertEqual((b['mouse_dx'], b['mouse_dy'], b['mouse_counts_s']), ('0', '0', '80.0'))
            self.assertEqual(motion['moving_frames'], 1)
            self.assertEqual(motion['metrics']['refresh_ms']['mean'], 250)
            self.assertIn('hloc.motion.csv', recorder.html_path.read_text(encoding='utf-8'))

    @patch('tools.window_mouse.WindowMouse')
    def test_enable_only_on_ready_for_window_hloc(self, mouse):
        for profile, video in [('hloc', True), ('yolo', False), ('hloc', False)]:
            run = BenchmarkRun(SimpleNamespace(profile=profile, display=False))
            run.hwnd = 12
            run.recorder = Mock(mouse=None)
            run.video = Mock() if video else None
            run.recorder.mark_ready.side_effect = [False, True]
            run.on_event(profile, dict(event='ready'))
            mouse.assert_not_called()
            run.on_event(profile, dict(event='ready'))
            if profile == 'hloc' and not video:
                mouse.assert_called_once_with(12)
            else:
                mouse.assert_not_called()
