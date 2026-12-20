"""Synthetic HLoc session and player-output tests; no GPU models required."""
from concurrent.futures import Future
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pycolmap

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_hloc import Estimate, TrackingSession
from player_localization import GroundPlane, MapGround, PlayerTracker


class PlayerSessionTests(unittest.TestCase):
    def setUp(self):
        self.executor = Mock()
        self.executor.submit.side_effect = lambda *args: Future()
        self.session = TrackingSession(self.executor, ground=GroundPlane((1, 0, 0), 3))
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.engine = Mock()
        self.camera = pycolmap.Camera(model='PINHOLE', width=1280, height=720,
                                      params=[800, 800, 640, 360])
        self.player = np.array([3.0, 2.0, 8.0])

    def estimate(self, yaw, pitch=0, lateral=0):
        heading, elevation = np.radians([yaw, pitch])
        right = np.array([np.cos(heading), 0.0, -np.sin(heading)])
        forward = np.array([np.sin(heading) * np.cos(elevation), np.sin(elevation),
                            np.cos(heading) * np.cos(elevation)])
        rotation = np.column_stack((right, np.cross(forward, right), forward))
        map_rotation = np.array([[0, 1, 0], [0, 0, 1], [1, 0, 0]])
        rotation = map_rotation @ rotation
        center = self.player - 5 * rotation[:, 2] + lateral * rotation[:, 0]
        world_from_cam = pycolmap.Rigid3d(pycolmap.Rotation3d(rotation), center)
        return Estimate(world_from_cam.inverse(), self.camera, np.zeros((100, 2)), np.zeros((100, 3)))

    def update(self, yaw, timestamp, pitch=20):
        estimate = self.estimate(yaw, pitch)
        result = self.session._update_player(estimate, timestamp)
        self.assertIs(result, estimate)
        self.assertIsNotNone(result.player)
        return result.player

    def test_current_frame_camera_pose_gets_player_output(self):
        for index, yaw in enumerate((0, 69, 70, 90), 1):
            player = self.update(yaw, index * 0.1)
            if yaw < 70:
                self.assertIsNone(player.position)
                self.assertEqual(player.position_source, 'waiting_for_rotation')
            else:
                np.testing.assert_allclose(player.position, self.player, atol=1e-12)
                self.assertEqual(player.position_source, 'orbit' if yaw == 70 else 'distance')
                self.assertAlmostEqual(player.distance, 5)
                self.assertEqual(player.points, 100)
                self.assertNotEqual(player.to_dict()['camera_position'], player.to_dict()['position'])

    def test_mirrored_position_with_pitch_rotated_map_and_tracking_gap(self):
        def observe(yaw, lateral, timestamp):
            estimate = self.estimate(yaw, 23, lateral=lateral)
            return self.session._update_player(estimate, timestamp).player.to_dict()

        self.assertIsNone(observe(0, -.35, .1)['mirror_position'])
        original = observe(75, -.35, .2)
        np.testing.assert_allclose(original['position'], self.player, atol=1e-12)
        opposite = observe(88, .35, .3)
        np.testing.assert_allclose(opposite['mirror_position'], self.player, atol=1e-12)
        self.assertAlmostEqual(np.linalg.norm(opposite['position'] - self.player), .7)
        self.session.player_tracker.switch_orbit_side(opposite['orbit_revision'])
        self.session._update_player(None, .4)
        corrected = observe(120, .35, .5)
        np.testing.assert_allclose(corrected['position'], self.player, atol=1e-12)
        self.assertAlmostEqual(np.linalg.norm(corrected['mirror_position'] - self.player), .7)
        self.assertEqual(corrected['orbit_revision'], 2)
        self.assertEqual(corrected['distance'], original['distance'])
        self.assertEqual(corrected['orbit_radius'], original['orbit_radius'])

    def test_first_reference_survives_capture_gap(self):
        self.update(0, 0.1)
        reference = self.session.player_tracker.reference_ray
        waiting = self.update(40, 1.1)
        self.assertIsNone(waiting.position)
        self.assertAlmostEqual(waiting.rotation_degrees, 40)
        self.assertIs(self.session.player_tracker.reference_ray, reference)
        player = self.update(70, 5.0)
        np.testing.assert_allclose(player.position, self.player, atol=1e-12)
        self.assertEqual(player.position_source, 'orbit')

    def test_capture_gap_after_calibration_preserves_distance(self):
        self.update(0, 0.1)
        self.update(70, 0.2)
        player = self.update(180, 2.0)
        np.testing.assert_allclose(player.position, self.player, atol=1e-12)
        self.assertEqual(player.position_source, 'distance')
        self.assertAlmostEqual(player.rotation_degrees, 0)

    def test_clock_reversal_and_repeated_timestamp_reset_reference(self):
        self.update(0, 0.1)
        self.assertIsNone(self.update(40, 1.0).position)
        self.assertIsNone(self.update(140, 0.2).position)
        self.assertIsNone(self.update(210, 0.2).position)
        player = self.update(280, 0.3)
        np.testing.assert_allclose(player.position, self.player, atol=1e-12)

    def test_first_reference_survives_pause(self):
        self.update(0, 0.1)
        reference = self.session.player_tracker.reference_ray
        self.session.pause()
        self.assertIs(self.session.player_tracker.reference_ray, reference)
        self.assertIsNone(self.session.player_tracker.position)
        player = self.update(70, 5.0)
        np.testing.assert_allclose(player.position, self.player, atol=1e-12)
        self.assertEqual(player.position_source, 'orbit')

    def test_first_calibration_across_tracking_loss_and_relocalization(self):
        self.update(0, 0.1)
        reference = self.session.player_tracker.reference_ray
        self.session.active = Mock()
        self.session.active.advance.return_value = None
        self.assertIsNone(self.session.update(self.frame, self.engine, timestamp=0.2))
        self.assertIs(self.session.player_tracker.reference_ray, reference)
        self.assertIsNone(self.session.player_tracker.position)
        self.session.pending.set_result((self.session.sequence + 1, self.estimate(70, 20)))
        recovered = self.session.update(self.frame, self.engine, timestamp=5.0)
        np.testing.assert_allclose(recovered.player.position, self.player, atol=1e-12)
        self.assertEqual(recovered.player.position_source, 'orbit')
        self.assertAlmostEqual(recovered.player.distance, 5)

    def test_position_fix_uses_only_a_new_global_match_after_requested_time(self):
        self.session.update(self.frame, self.engine, timestamp=0.1)
        previous = self.session.pending
        self.session.request_player_position('before', not_before=0.4)
        self.assertTrue(previous.cancelled())
        self.session.update(self.frame, self.engine, timestamp=0.3)
        self.assertEqual(self.executor.submit.call_count, 1)
        self.assertIsNone(self.session.position_fix_id)

        self.session.update(self.frame, self.engine, timestamp=0.4)
        self.assertEqual(self.executor.submit.call_args.args[-1], 'global')
        self.session.pending.set_result((self.session.sequence + 1, self.estimate(0)))
        self.session.update(self.frame, self.engine, timestamp=0.5)
        self.assertEqual(self.session.position_fix_id, 'before')

        self.session.request_player_position('after', not_before=1.0)
        self.session.cancel_player_position('before')
        with patch.object(Estimate, 'advance', return_value=self.session.active):
            self.session.update(self.frame, self.engine, timestamp=1.0)
        self.assertIsNone(self.session.position_fix_id)
        current = self.session.pending
        self.session.cancel_player_position('after')
        self.assertTrue(current.cancelled())
        self.assertIsNone(self.session.position_fix_request)

    def test_loss_and_pause_clear_reference_and_preserve_distance(self):
        self.update(0, 0.1)
        self.update(70, 0.2)
        self.assertIsNone(self.session._update_player(None, 0.3))
        self.assertIsNone(self.session.player_tracker.reference_ray)
        self.assertIsNone(self.session.player_tracker.position)
        recovered = self.update(180, 0.4)
        self.assertEqual(recovered.position_source, 'distance')
        self.assertAlmostEqual(recovered.rotation_degrees, 0)
        self.session.pause()
        self.assertIsNone(self.session.player_tracker.reference_ray)
        self.assertAlmostEqual(self.session.player_tracker.distance, 5)

    def test_new_session_does_not_reuse_another_map_distance(self):
        self.update(0, 0.1)
        self.update(70, 0.2)
        self.session = TrackingSession(self.executor)
        self.assertIsNone(self.update(140, 0.3).position)

    def test_explicit_recalibration_preserves_reference_across_loss_with_old_distance(self):
        self.update(0, 0.1)
        self.update(70, 0.2)
        self.assertEqual(self.session.player_tracker.orbit_revision, 1)
        self.session.player_tracker.distance = 4
        self.session.begin_player_calibration('f11-1')
        self.assertEqual(self.session.player_tracker.calibration_state, 'waiting_for_pose')
        baseline = self.update(100, 0.3)
        self.assertAlmostEqual(baseline.distance, 4)
        self.assertEqual(baseline.calibration_state, 'rotating')
        reference = self.session.player_tracker.reference_ray
        for yaw, stamp in ((120, 2.0), (140, 4.0), (160, 6.0)):
            self.assertIsNone(self.session._update_player(None, stamp - 0.1))
            self.session.pause()
            self.assertIs(self.session.player_tracker.reference_ray, reference)
            waiting = self.update(yaw, stamp)
            self.assertEqual(waiting.calibration_state, 'rotating')
            self.assertAlmostEqual(waiting.rotation_degrees, yaw - 100)
        complete = self.update(170, 8.0)
        np.testing.assert_allclose(complete.position, self.player, atol=1e-12)
        self.assertAlmostEqual(complete.distance, 5)
        self.assertEqual(complete.calibration_state, 'complete')
        self.assertEqual(complete.orbit_revision, 2)
        self.session.cancel_player_calibration('f11-1')
        self.session._update_player(None, 8.1)
        latched = self.update(175, 8.2).to_dict()
        self.assertEqual(latched['position_source'], 'distance')
        self.assertEqual(latched['calibration_state'], 'complete')
        self.assertEqual(latched['calibration_id'], 'f11-1')
        self.assertEqual(latched['orbit_revision'], 2)

    def test_new_calibration_ignores_old_cancel_and_retains_distance_on_failure(self):
        self.update(0, 0.1)
        self.update(70, 0.2)
        self.session.begin_player_calibration('first')
        self.update(100, 0.3)
        self.session.begin_player_calibration('second')
        self.session.cancel_player_calibration('first')
        waiting = self.update(100, 0.4)
        self.assertEqual(waiting.calibration_id, 'second')
        self.assertEqual(waiting.calibration_state, 'rotating')
        reference = self.session.player_tracker.reference_ray
        self.player += np.array([4, 0, 0])
        estimate = self.estimate(170, 20)
        failed = self.session._update_player(estimate, 0.5).player
        self.assertIsNotNone(failed.orbit_error)
        self.assertEqual(failed.calibration_state, 'rotating')
        self.assertEqual(failed.orbit_revision, 1)
        self.assertIs(self.session.player_tracker.reference_ray, reference)
        self.assertAlmostEqual(failed.distance, 5)
        self.session.cancel_player_calibration('second')
        self.assertEqual(self.session.player_tracker.calibration_state, 'cancelled')
        self.assertIsNone(self.session.player_tracker.reference_ray)
        self.assertAlmostEqual(self.session.player_tracker.distance, 5)

    def test_movement_calibration_request_tags_hloc_player_estimates(self):
        status = self.session.begin_player_movement_calibration('move-1')
        self.assertEqual(status, {'movement_calibration_id': 'move-1',
                                  'movement_calibration_state': 'measuring'})
        measuring = self.update(0, 0.1).to_dict()
        self.assertEqual(measuring['movement_calibration_id'], 'move-1')
        self.assertEqual(measuring['movement_calibration_state'], 'measuring')

        self.session.cancel_player_movement_calibration('stale-request')
        self.assertEqual(self.session.player_tracker.movement_calibration_state, 'measuring')
        status = self.session.complete_player_movement_calibration('move-1')
        self.assertEqual(status['movement_calibration_state'], 'complete')
        complete = self.update(10, 0.2).to_dict()
        self.assertEqual(complete['movement_calibration_id'], 'move-1')
        self.assertEqual(complete['movement_calibration_state'], 'complete')
        with self.assertRaises(ValueError):
            self.session.complete_player_movement_calibration('stale-request')

    def test_calibration_request_requires_nonempty_string(self):
        for request_id in (None, '', 1):
            with self.subTest(request_id=request_id), self.assertRaises(ValueError):
                self.session.begin_player_calibration(request_id)

    def test_missing_ground_reports_fit_failure_after_threshold(self):
        self.session.player_tracker.ground = None
        self.update(0, 0.1)
        failed = self.update(70, 0.2)
        self.assertIsNone(failed.position)
        self.assertEqual(failed.position_source, 'orbit_failed')
        self.assertIn('Ground height is unknown', failed.orbit_error)

    def test_session_inherits_ground_from_current_map(self):
        self.session = TrackingSession(self.executor)
        ground = MapGround([(3, horizontal, depth) for horizontal in np.linspace(1, 3, 13)
                            for depth in np.linspace(7, 9, 13)])
        self.engine.ground = ground
        self.session.update(self.frame, self.engine, timestamp=0.01)
        self.assertIs(self.session.player_tracker.ground, ground)
        self.update(0, 0.1)
        player = self.update(70, 0.2)
        np.testing.assert_allclose(player.position, self.player, atol=1e-10)

    def test_invalid_ground_and_camera(self):
        for normal, offset in (((0, 0, 0), 0), ((0, 1, 0), float('nan'))):
            with self.subTest(normal=normal, offset=offset), self.assertRaises(ValueError):
                GroundPlane(normal, offset)
        tracker = PlayerTracker()
        with self.assertRaises(ValueError):
            tracker.update_estimate(self.estimate(0), timestamp=float('nan'))
        self.camera = pycolmap.Camera(model='PINHOLE', width=640, height=360,
                                      params=[400, 400, 320, 180])
        with self.assertRaises(ValueError):
            tracker.update_estimate(self.estimate(0), timestamp=1.0)
        estimate = self.estimate(0)
        self.assertIs(self.session._update_player(estimate, 1.0), estimate)
        self.assertIsNone(estimate.player)
        self.assertIsNotNone(self.session.player_tracker.error)

    def test_update_publishes_player_after_current_camera_estimate(self):
        estimate = self.estimate(0)
        self.session._update_player = Mock(return_value=estimate)
        result = self.session.update(self.frame, self.engine, timestamp=0.1)
        self.assertIs(result, estimate)
        self.session._update_player.assert_called_once_with(None, 0.1)


if __name__ == '__main__':
    unittest.main()
