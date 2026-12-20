from concurrent.futures import Future
import math
import unittest
from unittest.mock import Mock, patch

from modules.control.calibration import CameraCalibration, RecordedCameraTurn


def camera_result(yaw=0, revision=0, position=None):
    angle = math.radians(yaw)
    return {'camera_position': (1, 2, 3),
            'camera_right': (math.cos(angle), 0, math.sin(angle)),
            'rotation_degrees': yaw, 'orbit_revision': revision,
            'position': position, 'distance': 5 if position is not None else None,
            'orbit_error': None, 'calibration_id': 'test',
            'calibration_state': 'complete' if position is not None else 'rotating'}


def frame(timestamp, result):
    return {'kind': 'hloc', 'event': 'result', 'timestamp': timestamp, 'result': result}


class CameraCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.turn = Mock()
        self.check_input = Mock()
        self.send_command = Mock()
        self.calibration = CameraCalibration(self.turn, self.check_input, self.send_command, log=Mock())
        self.calibration.request_id = 'test'

    def tearDown(self):
        self.calibration.close()

    def observe_frames(self, frames):
        snapshots = iter(frames)
        clock = [10.0]

        def receive(timeout):
            event = next(snapshots)
            if math.isfinite(event['timestamp']):
                clock[0] = max(clock[0], event['timestamp'] + 0.01)
            return event

        with (patch('modules.control.calibration.time.monotonic', side_effect=lambda: clock[0]),
              patch.object(self.calibration.events, 'get', side_effect=receive)):
            return self.calibration.observe()

    def test_hotkey_requires_new_press_and_does_not_start_overlapping_runs(self):
        first, second = Future(), Future()
        with patch.object(self.calibration.executor, 'submit', side_effect=[first, second]) as submit:
            self.assertTrue(self.calibration.hotkey(True, True))
            self.assertFalse(self.calibration.hotkey(True, True))
            self.assertFalse(self.calibration.hotkey(False, True))
            self.assertFalse(self.calibration.hotkey(True, True))
            first.set_result(None)
            self.assertFalse(self.calibration.hotkey(True, True))
            self.assertFalse(self.calibration.hotkey(False, True))
            self.assertTrue(self.calibration.hotkey(True, True))
            self.assertEqual(submit.call_count, 2)

    def test_disabled_hotkey_does_not_start_when_key_remains_held(self):
        with patch.object(self.calibration.executor, 'submit', return_value=Future()) as submit:
            self.assertFalse(self.calibration.hotkey(True, False))
            self.assertFalse(self.calibration.hotkey(True, True))
            self.assertFalse(self.calibration.hotkey(False, True))
            self.assertTrue(self.calibration.hotkey(True, True))
            submit.assert_called_once()

    def test_feed_keeps_latest_hloc_frame_without_consuming_other_workers(self):
        self.calibration.pending = Future()
        first, latest = frame(10, None), frame(11, camera_result())
        self.calibration.feed(first)
        self.calibration.feed({'kind': 'yolo', 'event': 'result', 'timestamp': 12, 'result': []})
        self.calibration.feed(latest)
        self.assertEqual(self.calibration.events.qsize(), 1)
        self.assertIs(self.calibration.events.get_nowait(), latest)
        self.calibration.pending.set_result(None)
        self.calibration.feed(first)
        self.assertTrue(self.calibration.events.empty())

    def test_observe_waits_for_fresh_stable_camera_without_player_distance(self):
        frames = [frame(9.9, camera_result()), frame(float('nan'), camera_result())]
        frames.extend(frame(10.21 + index * 0.04, camera_result()) for index in range(5))
        result = self.observe_frames(frames)
        self.assertEqual(result['camera_position'], (1, 2, 3))
        self.assertIsNone(result['position'])
        self.assertIsNone(result['distance'])

    def test_loss_discards_samples_and_waits_for_relocalization(self):
        frames = [frame(10.21, camera_result()), frame(10.25, camera_result()), frame(10.29, None)]
        recovered = {**camera_result(70), 'camera_position': (3, 4, 5)}
        frames.extend(frame(10.33 + index * 0.04, recovered) for index in range(5))
        result = self.observe_frames(frames)
        self.assertEqual(result['camera_position'], (3, 4, 5))
        self.assertAlmostEqual(result['rotation_degrees'], 70)

    def test_capture_gap_discards_old_samples(self):
        frames = [frame(10.21, camera_result()), frame(10.25, camera_result())]
        recovered = {**camera_result(), 'camera_position': (3, 4, 5)}
        frames.extend(frame(11.0 + index * 0.04, recovered) for index in range(5))
        self.assertEqual(self.observe_frames(frames)['camera_position'], (3, 4, 5))

    def test_unstable_camera_must_settle_before_turning_again(self):
        frames = [frame(10.21 + index * 0.04, camera_result(index * 10)) for index in range(5)]
        frames.extend(frame(10.41 + index * 0.04, camera_result(70)) for index in range(5))
        self.assertEqual(self.observe_frames(frames)['rotation_degrees'], 70)

    def test_run_reuses_script_until_fresh_orbit_then_reports_success(self):
        complete = camera_result(80, 2, (0, 0, 5))
        with patch.object(self.calibration, 'observe',
                          side_effect=[camera_result(0, 1), camera_result(20, 1), complete]):
            self.assertIs(self.calibration.run(), complete)
        self.assertEqual(self.turn.call_count, 2)
        updates = []
        while not self.calibration.updates.empty():
            updates.append(self.calibration.updates.get_nowait())
        self.assertEqual(updates[-1][0], '镜头校准完成')
        self.assertIn('5.000', updates[-1][1])
        self.assertEqual([call.args[0] for call in self.send_command.call_args_list],
                         [{'action': 'begin_calibration', 'request_id': 'test'},
                          {'action': 'cancel_calibration', 'request_id': 'test'}])

    def test_completed_request_during_baseline_wait_does_not_turn_again(self):
        complete = camera_result(80, 2, (0, 0, 5))
        with patch.object(self.calibration, 'observe', return_value=complete):
            self.assertIs(self.calibration.run(), complete)
        self.turn.assert_not_called()

    def test_observe_accepts_latched_completion_without_waiting_for_five_frames(self):
        complete = camera_result(0, 2, (0, 0, 5))
        complete['position_source'] = 'distance'
        self.assertEqual(self.observe_frames([frame(10.21, complete)])['calibration_state'], 'complete')

    def test_old_request_completion_is_ignored(self):
        old = {**camera_result(80, 2, (0, 0, 5)), 'calibration_id': 'old'}
        complete = camera_result(0, 3, (0, 0, 5))
        result = self.observe_frames([frame(10.21, old), frame(10.25, complete)])
        self.assertEqual(result['calibration_id'], 'test')
        self.assertEqual(result['orbit_revision'], 3)

    def test_worker_rejection_is_reported_without_turning(self):
        self.calibration.pending = Future()
        self.calibration.feed({'kind': 'hloc', 'event': 'calibration', 'request_id': 'old', 'error': 'old'})
        self.assertIsNone(self.calibration.status)
        self.calibration.feed({'kind': 'hloc', 'event': 'calibration', 'request_id': 'test', 'error': 'rejected'})
        with self.assertRaisesRegex(RuntimeError, 'rejected'):
            self.calibration.observe()
        self.turn.assert_not_called()

    def test_cancel_stops_without_sending_mouse_input(self):
        self.calibration.cancel()
        self.assertIsNone(self.calibration.run())
        self.turn.assert_not_called()
        self.assertEqual(self.calibration.updates.get_nowait()[0], '镜头校准已停止')

    def test_input_check_failure_aborts_without_sending_mouse_input(self):
        self.check_input.side_effect = RuntimeError('游戏已失去前台焦点')
        self.assertIsNone(self.calibration.run())
        self.turn.assert_not_called()
        self.assertEqual(self.calibration.updates.get_nowait(), ('镜头校准中断', '游戏已失去前台焦点'))

    def test_observation_timeout_aborts_calibration(self):
        with patch('modules.control.calibration.time.monotonic', side_effect=[10, 19]):
            with self.assertRaisesRegex(RuntimeError, '超时'):
                self.calibration.observe()
        self.turn.assert_not_called()

    def test_recorded_turn_loads_script_profile_once_and_checks_input(self):
        emit, check = Mock(), Mock()
        segments = [[(0, 0, 0), (0.1, 1, 0)]]
        turn = RecordedCameraTurn(emit, check)
        with (patch('modules.control.calibration.load_recording', return_value='recording') as load,
              patch('modules.control.calibration.recorded_segments', return_value=iter(segments)),
              patch('modules.control.calibration.move_camera_horizontal') as replay):
            turn(48)
            turn(96)
        load.assert_called_once_with(turn.profile)
        self.assertEqual(check.call_count, 2)
        self.assertEqual([call.args[0] for call in replay.call_args_list], [48, 96])
        self.assertEqual(replay.call_args.args[1:], (segments, emit, check))

    def test_recorded_turn_aborts_before_loading_or_sending_input(self):
        check = Mock(side_effect=InterruptedError('stopped'))
        with patch('modules.control.calibration.load_recording') as load:
            with self.assertRaises(InterruptedError):
                RecordedCameraTurn(self.turn, check)(48)
        load.assert_not_called()
        self.turn.assert_not_called()


if __name__ == '__main__':
    unittest.main()
