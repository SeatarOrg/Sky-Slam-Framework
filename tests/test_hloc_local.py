"""Local map refresh selection, verification and fallback without loading a GPU model."""
from concurrent.futures import Future
import csv
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import hloc_stability
from tests.performance import PerformanceRecorder

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'modules' / 'hloc'))
try:
    import numpy as np
    import live_hloc
    import pycolmap
    import torch
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2', 'h5py', 'pycolmap', 'torch'):
        raise
    live_hloc = None


@unittest.skipIf(live_hloc is None, 'Requires hloc-sky')
class ViewTests(unittest.TestCase):
    def setUp(self):
        self.engine = engine = live_hloc.Localizer.__new__(live_hloc.Localizer)
        engine.centers = np.array([[0., 0, 0], [1., 0, 0], [.5, 0, 0], [2., 0, 0]])
        engine.directions = np.array([[0, 0, -1], [0, 0, 1], [.8, 0, .6], [0, 0, 1]])
        engine.recent_at = -np.inf
        engine.recent_ranks = ()
        self.anchor = SimpleNamespace(pose=pycolmap.Rigid3d(), pixels=np.zeros((70, 2)),
                                      landmarks=np.array([[0., 0., 10.]]))
        engine.torch = torch
        engine.device = 'cpu'
        engine.dense = False
        engine.names = ['a', 'b', 'c', 'd']
        engine.images = {k: k for k in engine.names}
        engine.reference = Path('unused')
        engine.camera = SimpleNamespace(params=[800])
        engine.retrieve = Mock(side_effect=AssertionError('Unexpected full retrieval'))
        engine.match_reference = Mock(return_value={})
        engine.superpoint = Mock(return_value={
            'keypoints': [torch.arange(2400.).reshape(1200, 2)],
            'descriptors': [torch.arange(1200.).reshape(1, 1200)],
            'scores': [torch.arange(1200.)]})
        self.frame = np.zeros((720, 1280, 3), np.uint8)

    def test_rank_by_camera_pose_reject_back_facing_and_prefer_recent_second(self):
        self.assertEqual(self.engine.local_views(self.anchor), (1, 3))
        self.engine.recent_at = live_hloc.monotonic()
        self.engine.recent_ranks = (0, 2)
        self.assertEqual(self.engine.local_views(self.anchor), (1, 2))
        self.engine.recent_at -= 10
        self.assertEqual(self.engine.local_views(self.anchor), (1, 3))
        self.engine.centers *= 100
        self.anchor.landmarks *= 100
        self.assertEqual(self.engine.local_views(self.anchor), (1, 3))

    def test_fast_pan_keeps_first_view_and_looks_ahead_for_second(self):
        forecast = live_hloc.PointLifetime()
        old = live_hloc.Estimate(self.anchor.pose, None, self.anchor.pixels, self.anchor.landmarks)
        pose = pycolmap.Rigid3d(pycolmap.Rotation3d(np.array([0., -.06, 0.])), np.zeros(3))
        new = live_hloc.Estimate(pose, None, self.anchor.pixels, self.anchor.landmarks)
        forecast.observe(1., None, old)
        forecast.observe(1.03, old, new)
        self.assertGreater(forecast.predicted[0], .20)
        self.engine.directions[2] = [.25, 0., np.sqrt(1-.25**2)]
        self.assertEqual(self.engine.local_views(old), (1, 3))
        self.assertEqual(self.engine.local_views(old, forecast.predicted), (1, 2))
        forecast.observe(1.06, new, None)
        self.assertIsNone(forecast.predicted)

    def test_local_replay_keeps_correspondences_and_original_coverage(self):
        rng = np.random.default_rng(1)
        pixels = (rng.random((800, 2)) * [1280, 720]).astype(np.float32)
        landmarks = np.column_stack([pixels, np.arange(len(pixels))])
        estimate = live_hloc.Estimate(self.anchor.pose, self.engine.camera, pixels, landmarks)
        compact = self.engine.local_replay_estimate(estimate)
        self.assertIs(compact.pose, estimate.pose)
        self.assertIs(compact.camera, estimate.camera)
        self.assertEqual(len(compact.pixels), 320)
        self.assertEqual(len(np.unique(compact.landmarks[:, 2])), 320)
        np.testing.assert_array_equal(compact.pixels, compact.landmarks[:, :2])
        hull = live_hloc.cv2.convexHull(pixels, returnPoints=False)
        self.assertTrue(set(hull.ravel()).issubset(compact.landmarks[:, 2]))
        self.assertIs(self.engine.local_replay_estimate(compact), compact)
        self.assertEqual(len(estimate.pixels), 800)

    def test_no_local_view_does_not_launch_old_frame_global(self):
        self.anchor.landmarks[:] = 0
        diag = {}
        self.assertIsNone(self.engine.locate(self.frame, local_anchor=self.anchor, diagnostics=diag))
        self.assertEqual(diag['status'], 'no_local_views')
        self.engine.superpoint.assert_not_called()
        self.engine.retrieve.assert_not_called()

    @patch('live_hloc.h5py.File')
    def test_bounded_local_query_keeps_descriptor_alignment_and_stronger_solution(self, store):
        for sizes, expected in [([80], 80), ([50, 90], 90), ([60, 45], 60), ([None, 51], 51),
                                ([None, None], None)]:
            with self.subTest(sizes=sizes):
                self.engine.match_reference.reset_mock()
                self.engine.estimate = Mock(side_effect=[
                    SimpleNamespace(camera=self.engine.camera, pixels=np.zeros((n, 2))) if n else None
                    for n in sizes])
                diag = {}
                est = self.engine.locate(self.frame, local_anchor=self.anchor, diagnostics=diag)
                self.assertEqual(diag['search'], 'local')
                self.assertEqual(len(diag['attempts']), len(sizes))
                self.assertEqual(self.engine.match_reference.call_count, len(sizes))
                self.assertEqual(len(est.pixels) if est else None, expected)
                query = self.engine.match_reference.call_args.args[-1]
                self.assertEqual(query['keypoints'].shape[1], 1024)
                self.assertEqual(query['descriptors'][0, 0, 0].item(), 1199)
                self.assertAlmostEqual(query['keypoints'][0, 0, 0].item(), (2398.5 * 4/3) - .5, places=3)
                self.engine.retrieve.assert_not_called()


@unittest.skipIf(live_hloc is None, 'Requires hloc-sky')
class SchedulingTests(unittest.TestCase):
    def setUp(self):
        self.pool = Mock()
        self.pool.submit.side_effect = lambda *args: Future()
        self.s = live_hloc.TrackingSession(self.pool)
        self.s.trace = Mock()
        self.s.player_tracker = Mock()
        self.engine = Mock(local_refresh=True)
        self.frame = np.zeros((360, 640, 3), np.uint8)
        self.s.active = self.candidate(100)
        timer = patch.object(live_hloc, 'monotonic', return_value=1.)
        self.clock = timer.start()
        self.addCleanup(timer.stop)

    def candidate(self, n):
        estimate = Mock(pixels=np.zeros((n, 2)))
        estimate.advance.return_value = estimate
        return estimate

    def step(self):
        self.s.update(self.frame, self.engine, timestamp=self.clock.return_value)

    def resolve(self, estimate):
        self.engine.locate.return_value = estimate
        func, *args = self.pool.submit.call_args.args
        self.s.pending.set_result(func(*args))

    def test_miss_or_replay_failure_or_rejection_retries_global_on_new_frame_once(self):
        for reason in ('miss', 'background', 'foreground', 'rejected'):
            with self.subTest(reason=reason):
                self.s.pause()
                self.s.active = self.candidate(100)
                self.step()
                anchor = self.s.active
                if reason == 'background':
                    self.step()
                estimate = self.candidate(39 if reason == 'rejected' else 100)
                if reason in ('background', 'foreground'):
                    estimate.advance.return_value = None
                self.resolve(None if reason == 'miss' else estimate)
                self.assertIs(self.engine.locate.call_args.kwargs['local_anchor'], anchor)
                first = self.pool.submit.call_args.args[3]
                self.step()
                self.assertIs(self.s.active, anchor)
                self.assertGreater(self.pool.submit.call_args.args[3], first)
                self.assertTrue(self.s.trace.call_args.kwargs['local_fallback'])
                self.resolve(None)
                self.assertNotIn('local_anchor', self.engine.locate.call_args.kwargs)
                self.assertIsNone(self.engine.locate.call_args.kwargs['recovery'])
                self.step()
                self.assertIsNone(self.s.pending)

    def test_success_respects_existing_refresh_interval_and_next_local(self):
        self.step()
        replacement = self.candidate(80)
        self.resolve(replacement)
        self.step()
        self.assertIs(self.s.active, replacement)
        self.assertIsNone(self.s.pending)
        self.clock.return_value += .21
        self.step()
        self.resolve(None)
        self.assertIs(self.engine.locate.call_args.kwargs['local_anchor'], replacement)

    def test_loss_preempts_local_and_explicit_fix_is_always_global(self):
        self.step()
        token = self.s.cancelled
        self.s.active.advance.return_value = None
        self.step()
        self.assertTrue(token.is_set())
        self.assertEqual(self.pool.submit.call_args.args[-1], 'probe')
        self.s.active = self.candidate(100)
        self.s.request_player_position('fix', .5)
        self.step()
        self.resolve(None)
        self.assertEqual(self.engine.locate.call_args.kwargs['recovery'], 'global')
        self.assertNotIn('local_anchor', self.engine.locate.call_args.kwargs)

    def test_deferred_local_replay_does_not_trigger_premature_global_fallback(self):
        self.step()
        self.step()
        self.step()
        candidate = self.candidate(90)
        self.s.pending.set_result((1, candidate))
        with patch.object(live_hloc, 'monotonic', side_effect=[1., 1.01, 1.01]):
            self.step()
        self.assertIsNotNone(self.s.replay)
        self.assertEqual(self.pool.submit.call_count, 1)
        self.step()
        self.assertIsNone(self.s.replay)
        self.assertIs(self.s.active, candidate)
        self.assertEqual(self.pool.submit.call_count, 1)

    def test_pause_drops_anchor_and_restart_uses_initial_search(self):
        self.step()
        self.s.pause()
        self.step()
        self.resolve(None)
        self.assertIsNone(self.engine.locate.call_args.kwargs['recovery'])
        self.assertNotIn('local_anchor', self.engine.locate.call_args.kwargs)
        self.assertFalse(self.s.local_outstanding)

    def test_disabled_follows_original_global_refresh_path(self):
        self.engine.local_refresh = False
        self.step()
        self.resolve(None)
        self.assertNotIn('local_anchor', self.engine.locate.call_args.kwargs)
        self.step()
        self.assertIsNone(self.s.pending)

    def recovery_step(self, at, path):
        self.clock.return_value = at
        self.s.update(self.frame, self.engine, timestamp=at, mouse_path_100ms=path)

    def test_turn_deadline_waits_for_worker_and_bounds_retries(self):
        self.s.last_pose, self.s.active = self.s.active.pose, None
        self.recovery_step(1., 500.)
        for start in (1., 1.35):
            task, token = self.s.pending, self.s.cancelled
            task.set_running_or_notify_cancel()
            self.recovery_step(start + .29, 500.)
            self.assertFalse(token.is_set())
            self.recovery_step(start + .31, 500.)
            self.assertTrue(token.is_set())
            self.assertEqual(self.s.trace.call_args.kwargs['reason'], 'stale_turn')
            self.assertIs(self.s.pending, task)
            task.set_result((self.s.sequence, self.candidate(100)))
            self.recovery_step(start + .35, 500.)
            self.assertIsNone(self.s.active)
            self.assertEqual(self.pool.submit.call_args.args[3], self.s.sequence)
        self.recovery_step(2.2, 500.)
        self.assertFalse(self.s.cancelled.is_set())
        self.assertEqual(self.pool.submit.call_count, 3)

    def test_stop_preempts_global_but_not_missing_input_or_explicit_fix(self):
        self.s.last_pose, self.s.active = self.s.active.pose, None
        self.recovery_step(1., 500.)
        self.recovery_step(1.04, None)
        self.recovery_step(1.08, 0.)
        self.assertFalse(self.s.cancelled.is_set())
        self.recovery_step(1.12, 500.)
        self.recovery_step(1.16, 5.)
        self.assertEqual(self.s.trace.call_args.kwargs['reason'], 'mouse_stop')
        self.recovery_step(1.2, 0.)
        self.assertEqual(self.pool.submit.call_args.args[-1], 'global')
        self.s.request_player_position('fix', 1.21)
        self.recovery_step(1.25, 600.)
        self.recovery_step(1.6, 600.)
        self.recovery_step(1.65, 0.)
        self.assertFalse(self.s.cancelled.is_set())

    def test_mouse_advances_refresh_and_busy_request_survives(self):
        self.s.last_attempt = .93
        self.s.active = self.candidate(164)
        self.step()
        self.assertIsNone(self.s.pending)
        self.clock.return_value += .031
        self.s.update(self.frame, self.engine, timestamp=1.031, mouse_path_100ms=121.75)
        event = self.s.trace.call_args.kwargs
        self.assertTrue(event['early'])
        self.assertEqual(event['signal'], 'mouse')
        self.assertLess(event['lifetime_ms'], event['lead_ms'])
        self.assertTrue(self.s.local_outstanding)
        self.s.update(self.frame, self.engine, timestamp=1.062, mouse_path_100ms=300.)
        self.assertTrue(self.s.forecast['busy'])
        self.assertEqual(self.pool.submit.call_count, 1)
        self.assertFalse(self.s.cancelled.is_set())

    def test_visual_attrition_without_mouse_advances_refresh_and_pause_clears_rate(self):
        self.s.last_attempt = .95
        self.step()
        self.s.active.advance.return_value = self.candidate(60)
        self.clock.return_value += .032
        self.step()
        self.assertTrue(self.s.trace.call_args.kwargs['early'])
        self.assertEqual(self.s.forecast['signal'], 'flow')
        self.s.pause()
        self.assertIsNone(self.s.lifetime.predict(60, None)[0])

    def test_explicit_fix_and_disabled_prediction_ignore_mouse(self):
        self.s.last_attempt = .97
        self.s.adaptive = False
        self.s.update(self.frame, self.engine, timestamp=1., mouse_path_100ms=500.)
        self.assertIsNone(self.s.pending)
        self.s.adaptive = True
        self.s.request_player_position('fresh', 2.)
        self.s.update(self.frame, self.engine, timestamp=1.1, mouse_path_100ms=500.)
        self.assertIsNone(self.s.pending)
        self.s.update(self.frame, self.engine, timestamp=2., mouse_path_100ms=500.)
        self.assertFalse(self.s.local_outstanding)
        self.assertEqual(self.pool.submit.call_args.args[-1], 'global')


@unittest.skipIf(live_hloc is None, 'Requires hloc-sky')
class MergeTests(unittest.TestCase):
    def setUp(self):
        self.camera = pycolmap.Camera(model='PINHOLE', width=1280, height=720, params=[800, 800, 640, 360])

    def estimate(self, start, count):
        k = np.arange(start, start + count)
        pixels = np.column_stack([40 + (k % 40) * 25, 60 + (k // 40) * 25]).astype(np.float32)
        points = np.column_stack([(pixels.astype(float) + .5 - [640, 360]) / 800, np.ones(count)])
        return live_hloc.Estimate(pycolmap.Rigid3d(), self.camera, pixels, points)

    def test_only_valid_unique_points_survive_without_changing_pose_or_source(self):
        candidate, old = self.estimate(0, 40), self.estimate(39, 7)
        old.landmarks[1] *= -1
        old.pixels[2, 0] += 3
        old.pixels[3, 0] = -4
        old.landmarks[4] = candidate.landmarks[0] * 2
        old.pixels[4] = candidate.pixels[0]
        old.landmarks[5, 0] = np.nan
        merged = live_hloc.merge_local_points(candidate, old)
        self.assertEqual(len(merged.pixels), 41)
        self.assertIs(merged.pose, candidate.pose)
        self.assertIs(merged.camera, candidate.camera)
        self.assertEqual(len(candidate.pixels), 40)
        np.testing.assert_array_equal(merged.landmarks[-1], old.landmarks[-1])
        np.testing.assert_array_equal(merged.pixels[-1], old.pixels[-1])

    def test_budget_and_full_overlap(self):
        a = self.estimate(0, 310)
        self.assertIs(live_hloc.merge_local_points(a, a), a)
        b = live_hloc.merge_local_points(a, self.estimate(310, 50))
        self.assertEqual(len(b.pixels), 320)
        self.assertIs(live_hloc.merge_local_points(b, a), b)

    def test_candidate_must_pass_before_merge_and_global_is_unchanged(self):
        for size, local, enabled, expected in [(39, True, True, 70), (40, True, True, 110),
                                                (40, False, True, 40), (40, True, False, 40)]:
            s = live_hloc.TrackingSession(Mock())
            s.active = self.estimate(100, 70)
            s.history.append((0, None))
            s.local_outstanding = local
            s.merge_points = enabled
            s.replay = 0, self.estimate(0, size)
            s.trace = Mock()
            s.advance_match()
            self.assertEqual(len(s.active.pixels), expected)
            self.assertEqual(s.trace.call_args.kwargs['accepted'], size >= 40)
            self.assertEqual(s.trace.call_args.kwargs['points'], size)

    def test_camera_turn_and_clock_reset(self):
        a, b = self.estimate(0, 60), self.estimate(0, 60)
        b.pose = pycolmap.Rigid3d(pycolmap.Rotation3d(np.array([.1, 0., 0.])), np.zeros(3))
        lifetime = live_hloc.PointLifetime()
        lifetime.observe(1., None, a)
        lifetime.observe(1.032, a, b)
        self.assertEqual(lifetime.predict(60, None)[2], 'turn')
        lifetime.observe(1., b, a)
        self.assertIsNone(lifetime.predict(60, None)[0])


class ReportTests(unittest.TestCase):
    def test_distinguishes_local_refresh_from_loss_recovery_and_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'hloc.tracking.jsonl'
            frames = []
            for i, search, fallback in [(1, 'local', False), (2, 'global', True), (3, 'global', False)]:
                events = [dict(event='request', request_id=i, sequence=i, at=i, frame=i, recovery=None,
                               tracked_points=51, search=search, local_fallback=fallback),
                          dict(event='match', request_id=i, sequence=i, at=i+.1, search=search,
                               points=88, status='matched'),
                          dict(event='takeover', request_id=i, sequence=i, at=i+.2, accepted=i!=1,
                               points=30 if i==1 else 66, active_points=50, minimum=40)]
                frames.append(dict(frame=i, sequence=i, received=i, captured=i, fresh=True,
                                   active_points=51, events=events))
            path.write_text(''.join(json.dumps(x)+'\n' for x in frames), encoding='utf-8')
            result = hloc_stability.analyze(path, PerformanceRecorder._distribution)
            self.assertEqual(result['relocalization']['requests'], 0)
            self.assertEqual(result['refresh']['local']['rejected'], 1)
            self.assertEqual(result['refresh']['global']['accepted'], 1)
            self.assertEqual(result['refresh']['fallback']['takeover_ms']['p50'], 200.)
            self.assertIn('局部失败后全局回退', hloc_stability.render(result))
            with path.with_name('hloc.motion.csv').open(encoding='utf-8') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]['search'], 'local')
            self.assertEqual(rows[1]['local_fallback'], 'True')
