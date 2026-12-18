"""Deterministic tracking, replay, and reporting checks. No GPU or input required."""
from concurrent.futures import Future
import csv
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.benchmark_worker import SessionTrace
from tests.performance import PerformanceRecorder

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'modules' / 'hloc'))
try:
    import numpy as np
    import hloc_tracking
    import live_hloc
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2', 'pycolmap', 'h5py'):
        raise
    live_hloc = None


@unittest.skipIf(live_hloc is None, 'Requires hloc-sky')
class FlowTests(unittest.TestCase):
    def solve(self, diag, forward=100, backward=100, inliers=100, area=50., error=0.):
        gray = np.zeros((100, 100), np.uint8)
        pixels = np.ones((100, 2), np.float32)
        camera = SimpleNamespace(width=100, height=100,
                                 img_from_cam=lambda xyz: xyz[:, :2] + [error, 0.])
        landmarks = np.full((100, 3), 1.5)
        counts = iter([forward, backward])

        def flow(prev, cur, points, *args, **kwargs):
            return points.copy(), np.arange(len(points)) < next(counts), None

        def pose(points, *args, **kwargs):
            if inliers is None:
                return None
            return dict(num_inliers=inliers, inlier_mask=np.arange(len(points)) < inliers,
                        cam_from_world=1)

        with (patch.object(hloc_tracking.cv2, 'calcOpticalFlowPyrLK', side_effect=flow),
              patch.object(hloc_tracking.cv2, 'contourArea', return_value=area),
              patch.object(hloc_tracking.pycolmap, 'estimate_and_refine_absolute_pose', side_effect=pose)):
            return hloc_tracking.track_frame(gray, gray, pixels, landmarks, camera, diagnostics=diag)

    def test_all_failure_paths_preserve_rejection(self):
        for reason, settings, field in [
            ('forward', dict(forward=23), 'forward_points'),
            ('backward', dict(backward=23), 'backward_points'),
            ('pose_failed', dict(inliers=None), 'inliers'),
            ('few_inliers', dict(inliers=29), 'min_inliers'),
            ('few_inliers', dict(forward=50, inliers=23), 'inliers'),
            ('small_coverage', dict(area=44.99), 'coverage_px2'),
            ('reprojection_error', dict(error=2.501), 'median_error_px'),
            ('reprojection_error', dict(error=float('nan')), 'median_error_px'),
        ]:
            with self.subTest(settings=settings):
                diag = {}
                self.assertIsNone(self.solve(None, **settings))
                self.assertIsNone(self.solve(diag, **settings))
                self.assertEqual(diag['reason'], reason)
                self.assertIn(field, diag)
                json.dumps(diag, allow_nan=False)

    def test_boundaries_preserve_pose_and_points(self):
        for count, inliers in [(24, 24), (100, 30)]:
            settings = dict(forward=count, backward=count, inliers=inliers, area=45., error=2.5)
            diag = {}
            observed = self.solve(diag, **settings)
            plain = self.solve(None, **settings)
            self.assertEqual(diag['reason'], 'passed')
            self.assertEqual(diag['output_points'], inliers)
            for a, b in zip(observed, plain):
                np.testing.assert_array_equal(a, b)


@unittest.skipIf(live_hloc is None, 'Requires hloc-sky')
class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.executor = Mock()
        self.executor.submit.side_effect = lambda *args: Future()
        self.session = live_hloc.TrackingSession(self.executor)
        self.session.player_tracker = Mock()
        self.session.trace = SessionTrace(self.session)
        self.localizer = Mock()
        self.frame = np.zeros((360, 640, 3), np.uint8)

    def candidate(self, count=50, reason='passed'):
        estimate = Mock()
        estimate.pixels = np.zeros((count, 2))

        def advance(previous, current, *, diagnostics):
            diagnostics['reason'] = reason
            return estimate if reason == 'passed' else None

        estimate.advance.side_effect = advance
        return estimate

    def step(self):
        self.session.update(self.frame, self.localizer, capture_sequence=10 + self.session.sequence)

    def finish_match(self, estimate):
        self.localizer.locate.return_value = estimate
        fn, *args = self.executor.submit.call_args.args
        self.session.pending.set_result(fn(*args))

    def events(self, name):
        return [e for e in self.session.trace.events if e['event'] == name]

    def test_background_and_foreground_failure_have_same_target_but_distinct_stages(self):
        for stage in ('background', 'foreground'):
            with self.subTest(stage=stage):
                self.setUp()
                self.step()
                if stage == 'background':
                    self.step()
                self.finish_match(self.candidate(reason='backward'))
                self.step()
                event, = self.events('flow')
                self.assertEqual((event['stage'], event['request_id'], event['sequence'], event['reason']),
                                 (stage, 1, 2, 'backward'))
                self.assertIsNone(self.session.active)
                self.assertEqual(self.events('takeover'), [])

    def test_expired_history_in_each_thread(self):
        self.step()
        self.session.history.clear()
        self.finish_match(self.candidate())
        self.step()
        self.session.replay = (1, self.candidate())
        self.session.advance_match()
        self.assertEqual([e['stage'] for e in self.events('expired')], ['background', 'foreground'])
        self.assertIsNone(self.session.active)

    def test_deferral_is_not_failure_and_takeover_requires_enough_points(self):
        self.step()
        self.step()
        self.step()
        self.session.replay = (1, self.candidate(39))
        with patch.object(live_hloc, 'monotonic', side_effect=[1, 1.009]):
            self.session.advance_match()
        self.assertEqual(self.events('deferred')[0]['target'], 3)
        self.assertFalse(self.events('takeover'))
        self.session.advance_match()
        self.assertIsNone(self.session.active)
        self.session.active = self.candidate(200)
        for count in (79, 80):
            self.session.replay = (3, self.candidate(count))
            self.session.advance_match()
        self.assertEqual([(e['minimum'], e['accepted']) for e in self.events('takeover')],
                         [(40, False), (80, False), (80, True)])
        self.assertEqual(len(self.session.active.pixels), 80)

    def test_loss_cancels_refresh_once_and_starts_probe(self):
        self.session.active = self.candidate()
        self.step()
        self.session.active = self.candidate(reason='pose_failed')
        self.step()
        self.assertEqual([e['request_id'] for e in self.events('cancelled')], [1])
        self.assertEqual(self.events('request')[-1]['recovery'], 'probe')
        self.assertEqual(self.events('flow')[-1]['stage'], 'live')


class AnalysisTests(unittest.TestCase):
    @patch('tests.performance.time.monotonic', return_value=100.)
    def test_ready_refresh_rescues_same_frame_without_relocalization(self, clock):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = PerformanceRecorder(tmp, 3, map_name='test', reference='', workers=('hloc',),
                                           map_viewer=False)
            recorder.mark_ready('hloc')
            session = SimpleNamespace(active=SimpleNamespace(pixels=range(60)), sequence=1)
            trace = SessionTrace(session)
            trace('request', 1, recovery=None, frame=10, tracked_points=100)
            trace('match', 1, status='matched', points=80, search='global')
            trace('caught_up', 1)
            for n in (1, 2):
                session.sequence = n
                if n == 2:
                    trace('flow', 2, stage='live', reason='few_inliers', elapsed_ms=1)
                    trace('flow', 2, stage='foreground', reason='passed', elapsed_ms=2)
                    trace('takeover', 2, accepted=True, points=60, minimum=40, active_points=0)
                clock.return_value += .1
                recorder.record('hloc', dict(sequence=n*10, timestamp=clock.return_value,
                                             processed_at=clock.return_value, processing_ms=3,
                                             result={'position': [1, 2, 3]}, tracking=trace.drain()))
            stats = json.loads(recorder.finish().read_text(encoding='utf8'))['workers']['hloc']['stability']
            self.assertEqual(stats['same_frame'], 1)
            self.assertEqual(stats['time_to_fresh_ms']['mean'], 0)
            self.assertEqual(stats['relocalization']['requests'], 0)
            self.assertEqual(stats['longest_losses'][0]['takeover_id'], 1)
            self.assertEqual(stats['all_requests']['accepted'], 1)

    @patch('tests.performance.time.monotonic', return_value=100.)
    def test_measured_request_outcomes_and_two_recovery_clocks(self, clock):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = PerformanceRecorder(tmp, 3, map_name='test', reference='', workers=('hloc',),
                                           map_viewer=False)
            session = SimpleNamespace(active=None, sequence=0)
            trace = SessionTrace(session)

            def frame(n, points=0, fresh=False):
                session.sequence = n
                session.active = SimpleNamespace(pixels=range(points)) if points else None
                clock.return_value = 100 + n / 10
                recorder.record('hloc', dict(sequence=n*3, timestamp=clock.return_value,
                                             processed_at=clock.return_value, processing_ms=2,
                                             result={'position': [1, 2, 3]} if fresh else None,
                                             tracking=trace.drain()))

            def request(n):
                trace('request', n, recovery='global', frame=n*3, tracked_points=0)

            def match(n):
                trace('match', n, status='matched', points=80, search='global')

            def takeover(n, accepted):
                trace('takeover', n, accepted=accepted, points=50 if accepted else 39,
                      minimum=40, active_points=0)

            request(1)
            frame(1)
            recorder.mark_ready('hloc')
            match(1)
            takeover(2, True)
            frame(2, 50, True)
            trace('flow', 3, stage='live', reason='forward')
            request(3)
            frame(3)
            match(3)
            trace('flow', 4, stage='background', reason='small_coverage', elapsed_ms=1.5)
            request(4)
            frame(4)
            match(4)
            trace('deferred', 4)
            takeover(5, False)
            request(5)
            frame(5)
            match(5)
            takeover(6, True)
            frame(6, 50)
            frame(7, 50, True)
            trace('flow', 8, stage='live', reason='backward')
            request(8)
            trace('cancelled', 8, stage='background')
            match(8)
            frame(8)
            request(9)
            frame(9)
            summary = json.loads(recorder.finish().read_text(encoding='utf8'))
            stats = summary['workers']['hloc']['stability']
            self.assertEqual(stats['inherited_requests'], 1)
            longest = stats['longest_losses']
            self.assertEqual([loss['frame'] for loss in longest], [24, 9])
            self.assertEqual((longest[1]['matched'], longest[1]['replay_failed'], longest[1]['rejected']),
                             (3, 1, 1))
            self.assertEqual((stats['losses'], stats['recovered'], stats['unrecovered']), (2, 1, 1))
            self.assertEqual(stats['time_to_track_ms']['mean'], 300)
            self.assertEqual(stats['time_to_fresh_ms']['p95'], 400)
            self.assertEqual(stats['flow']['background']['reasons']['small_coverage'], 1)
            counts = stats['relocalization']
            self.assertEqual(counts['requests'], 5)
            for key in ('replay_failed', 'accepted', 'cancelled', 'rejected', 'pending', 'deferred'):
                self.assertEqual(counts[key], 1)
            with (recorder.run_dir / 'hloc.requests.csv').open(encoding='utf8') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]['background_flow_ms'], '1.5')
            self.assertEqual((rows[0]['end_frame'], rows[0]['reason']), ('12', 'small_coverage'))
            self.assertIn('回放跟踪失败', recorder.html_path.read_text(encoding='utf8'))
