import io
import json
import math
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from modules.hloc.player_localization import GroundPlane, PlayerTracker, Ray
from modules.control.calibration import CameraCalibration
from skyframework.adapters import HlocAdapter
from tools.live_worker import apply_hloc_command, read_commands


class HlocCommandTests(unittest.TestCase):
    def test_line_protocol_ignores_invalid_messages(self):
        command = {'action': 'begin_calibration', 'request_id': 'f11'}
        stream = io.StringIO('invalid\n[]\n' + json.dumps(command) + '\n')
        commands = queue.SimpleQueue()
        read_commands(stream, commands)
        self.assertEqual(commands.get_nowait(), command)
        self.assertTrue(commands.empty())

    def test_worker_and_adapter_drive_the_same_hloc_tracker(self):
        tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
        adapter = HlocAdapter.__new__(HlocAdapter)
        adapter.session = SimpleNamespace(player_tracker=tracker,
                                          begin_player_calibration=tracker.begin_calibration,
                                          cancel_player_calibration=tracker.cancel_calibration)
        status = apply_hloc_command(adapter, {'action': 'begin_calibration', 'request_id': 'f11'})
        self.assertEqual(status, {'calibration_id': 'f11', 'calibration_state': 'waiting_for_pose',
                                  'orbit_revision': 0})
        tracker.update(Ray((0, 0, 0), (0, 0, 1)), (1, 0, 0))
        tracker.update(None)
        tracker.update(Ray((-5, 0, 5), (1, 0, 0)), (0, 0, -1))
        status = apply_hloc_command(adapter, {'action': 'cancel_calibration', 'request_id': 'f11'})
        self.assertEqual(status['calibration_state'], 'complete')
        self.assertEqual(status['orbit_revision'], 1)
        for actual, expected in zip(tracker.position, (0, 0, 5)):
            self.assertAlmostEqual(actual, expected)
        status = apply_hloc_command(adapter, {'action': 'begin_calibration', 'request_id': 'again'})
        self.assertEqual(status['calibration_state'], 'waiting_for_pose')
        self.assertAlmostEqual(tracker.distance, 5)
        status = apply_hloc_command(adapter, {'action': 'cancel_calibration', 'request_id': 'f11'})
        self.assertEqual(status['calibration_id'], 'again')
        self.assertEqual(status['calibration_state'], 'waiting_for_pose')

    def test_mirror_switch_rejects_stale_requests_and_preserves_movement_session(self):
        tracker = PlayerTracker(GroundPlane((0, -1, 0), 0))
        model = SimpleNamespace(session=SimpleNamespace(player_tracker=tracker))
        command = {'action': 'switch_orbit_side', 'request_id': 'switch', 'orbit_revision': 1}
        with self.assertRaises(ValueError):
            apply_hloc_command(model, {**command, 'orbit_revision': 0})
        tracker.begin_calibration('distance')
        tracker.update(Ray((-.4, -1, -2), (0, 0, 1)), (1, 0, 0))
        tracker.update(Ray((-2, -1, .4), (1, 0, 0)), (0, 0, -1))
        tracker.begin_movement_calibration('wsws')
        old_offset = tracker.camera_offset
        for invalid in (None, 0, True, '1', 1.0):
            with self.subTest(revision=invalid), self.assertRaises(ValueError):
                apply_hloc_command(model, {**command, 'orbit_revision': invalid})
        self.assertEqual(tracker.camera_offset, old_offset)
        status = apply_hloc_command(model, command)
        self.assertEqual(status['orbit_revision'], 2)
        self.assertEqual(status['calibration_id'], 'distance')
        self.assertEqual(tracker.movement_calibration_state, 'measuring')
        self.assertEqual(tracker.observations, [])
        with self.assertRaises(ValueError):
            apply_hloc_command(model, command)
        result = tracker.update(Ray((-2, -1, -.4), (1, 0, 0)), (0, 0, -1))
        self.assertAlmostEqual(math.dist(result, (0, 0, 0)), 0)
        self.assertAlmostEqual(math.dist(result, tracker.mirror_position), .8)
        tracker.begin_calibration('next')
        with self.assertRaises(ValueError):
            apply_hloc_command(model, {**command, 'orbit_revision': 2})

    def test_movement_calibration_commands_share_hloc_tracker_state(self):
        tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
        adapter = HlocAdapter.__new__(HlocAdapter)
        adapter.session = SimpleNamespace(
            player_tracker=tracker,
            begin_player_movement_calibration=tracker.begin_movement_calibration,
            complete_player_movement_calibration=tracker.complete_movement_calibration,
            cancel_player_movement_calibration=tracker.cancel_movement_calibration)

        status = apply_hloc_command(adapter, {
            'action': 'begin_movement_calibration', 'request_id': 'move-1'})
        self.assertEqual(status, {'movement_calibration_id': 'move-1',
                                  'movement_calibration_state': 'measuring'})
        tracker.cancel_movement_calibration('stale-request')
        self.assertEqual(tracker.movement_calibration_state, 'measuring')
        status = apply_hloc_command(adapter, {
            'action': 'complete_movement_calibration', 'request_id': 'move-1'})
        self.assertEqual(status['movement_calibration_state'], 'complete')
        status = apply_hloc_command(adapter, {
            'action': 'cancel_movement_calibration', 'request_id': 'move-1'})
        self.assertEqual(status['movement_calibration_state'], 'complete')

    def test_position_requests_forward_timestamps_and_reject_invalid_inputs(self):
        model = Mock()
        model.request_player_position = HlocAdapter.request_player_position.__get__(model)
        model.cancel_player_position = HlocAdapter.cancel_player_position.__get__(model)
        command = {'action': 'request_player_position', 'request_id': 'before', 'not_before': 2.5}
        for invalid in (None, True, float('nan'), '2.5'):
            with self.subTest(timestamp=invalid), self.assertRaises(ValueError):
                apply_hloc_command(model, {**command, 'not_before': invalid})
        model.session.request_player_position.assert_not_called()
        apply_hloc_command(model, command)
        model.session.request_player_position.assert_called_once_with('before', 2.5)
        apply_hloc_command(model, {'action': 'cancel_player_position', 'request_id': 'before'})
        model.session.cancel_player_position.assert_called_once_with('before')

    def test_malformed_command_does_not_reach_model(self):
        model = Mock()
        for command in ({'action': 'begin_calibration'},
                        {'action': 'begin_calibration', 'request_id': ''},
                        {'action': 'unknown', 'request_id': 'f11'}):
            with self.subTest(command=command), self.assertRaises(ValueError):
                apply_hloc_command(model, command)
        model.begin_player_calibration.assert_not_called()
        model.cancel_player_calibration.assert_not_called()

    def test_script_calibration_remeasures_hloc_after_prior_success_and_repeated_loss(self):
        tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
        yaw = [0]
        timestamp = [0]

        def observe(timeout=8):
            heading = math.radians(yaw[0])
            direction = (math.sin(heading), 0, math.cos(heading))
            right = (math.cos(heading), 0, -math.sin(heading))
            camera = tuple(center - 5 * forward + 0.8 * side + height
                           for center, forward, side, height in zip((0, 0, 5), direction, right, (0, -2, 0)))
            ray = Ray(camera, direction)
            position = tracker.update(ray, right)
            timestamp[0] += 1
            return {**tracker.calibration_status(), 'camera_position': ray.origin,
                    'camera_right': right, 'position': position, 'distance': tracker.distance,
                    'rotation_degrees': tracker.rotation_degrees, 'orbit_error': tracker.error,
                    'position_source': 'orbit' if tracker.distance_updated else 'distance'}

        observe()
        yaw[0] = 70
        observe()
        self.assertEqual(tracker.orbit_revision, 1)
        tracker.distance = 4
        adapter = HlocAdapter.__new__(HlocAdapter)
        adapter.session = SimpleNamespace(player_tracker=tracker,
                                          begin_player_calibration=tracker.begin_calibration,
                                          cancel_player_calibration=tracker.cancel_calibration)
        turns = []

        def turn(counts):
            turns.append(counts)
            tracker.update(None)
            yaw[0] += 25

        controller = CameraCalibration(turn, lambda: None,
                                       lambda command: apply_hloc_command(adapter, command), log=lambda _: None)
        controller.request_id = 'script-1'
        try:
            controller.observe = observe
            first = controller.run()
            self.assertEqual(first['calibration_state'], 'complete')
            self.assertEqual(first['calibration_id'], 'script-1')
            self.assertEqual(first['orbit_revision'], 2)
            self.assertAlmostEqual(first['distance'], math.sqrt(29.64))
            for actual, expected in zip(first['position'], (0, 0, 5)):
                self.assertAlmostEqual(actual, expected)
            self.assertEqual(len(turns), 3)
            controller.request_id = 'script-2'
            second = controller.run()
            self.assertEqual(second['calibration_id'], 'script-2')
            self.assertEqual(second['orbit_revision'], 3)
            self.assertEqual(len(turns), 6)
        finally:
            controller.close()


if __name__ == '__main__':
    unittest.main()
