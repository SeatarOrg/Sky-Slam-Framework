import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from skyframework.adapters import HlocAdapter
from skyframework.core import Frame
from modules.hloc.player_localization import GroundPlane, PlayerTracker
from tools.live_worker import player_result

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None


@unittest.skipIf(np is None or cv2 is None, 'Requires the hloc-sky environment')
class HlocAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = HlocAdapter.__new__(HlocAdapter)
        self.adapter.localizer = object()
        self.adapter.session = Mock()
        self.camera = SimpleNamespace(width=1280, height=720,
                                      cam_from_img=Mock(return_value=np.zeros(2)))

    def test_world_rotation_and_pitch_reach_player_tracker(self):
        tracker = PlayerTracker(GroundPlane((1, 0, 0), 3))
        player = np.array([3.0, 2.0, 8.0])
        map_rotation = np.array([[0, 1, 0], [0, 0, 1], [1, 0, 0]])
        for sequence, yaw in enumerate((0, 69, 70, 90), 1):
            heading, pitch = np.radians([yaw, 20])
            right = np.array([np.cos(heading), 0.0, -np.sin(heading)])
            forward = np.array([np.sin(heading) * np.cos(pitch), np.sin(pitch),
                                np.cos(heading) * np.cos(pitch)])
            rotation = map_rotation @ np.column_stack((right, np.cross(forward, right), forward))
            center = player - 5 * rotation[:, 2]
            world_from_cam = SimpleNamespace(rotation=SimpleNamespace(matrix=lambda: rotation),
                                             translation=center)
            estimate = SimpleNamespace(pose=SimpleNamespace(inverse=lambda: world_from_cam),
                                       camera=self.camera, pixels=np.zeros((100, 2)))
            estimate.player = tracker.update_estimate(estimate, sequence * 0.1)
            self.adapter.session.update.return_value = estimate
            frame = Frame(sequence, float(sequence), np.zeros((1080, 1920, 3), dtype=np.uint8))
            pose = self.adapter.update(frame)
            np.testing.assert_allclose(pose.ray.origin, center)
            np.testing.assert_allclose(pose.ray.direction, rotation[:, 2])
            np.testing.assert_allclose(pose.right, rotation[:, 0])
            self.assertEqual(pose.points, 100)
            self.camera.cam_from_img.assert_not_called()
            self.assertEqual(self.adapter.session.update.call_args.args[0].shape, (720, 1280, 3))
            self.assertIs(pose.player, estimate.player)
            self.assertEqual(self.adapter.session.update.call_args.kwargs['timestamp'], frame.timestamp)
            result = player_result(pose)
            if yaw < 70:
                self.assertIsNone(result['position'])
            else:
                np.testing.assert_allclose(result['position'], player, atol=1e-12)
                self.assertEqual(result['position_source'], 'orbit' if yaw == 70 else 'distance')

    def test_loss_returns_no_pose(self):
        self.adapter.session.update.return_value = None
        frame = Frame(1, 1.0, np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertIsNone(self.adapter.update(frame))

    def test_calibration_commands_reach_the_hloc_session(self):
        self.adapter.begin_player_calibration('f11')
        self.adapter.session.begin_player_calibration.assert_called_once_with('f11')
        self.adapter.cancel_player_calibration('f11')
        self.adapter.session.cancel_player_calibration.assert_called_once_with('f11')
        self.adapter.begin_player_movement_calibration('move-1')
        self.adapter.session.begin_player_movement_calibration.assert_called_once_with('move-1')
        self.adapter.complete_player_movement_calibration('move-1')
        self.adapter.session.complete_player_movement_calibration.assert_called_once_with('move-1')
        self.adapter.cancel_player_movement_calibration('move-1')
        self.adapter.session.cancel_player_movement_calibration.assert_called_once_with('move-1')

    def test_wrong_aspect_ratio_pauses_tracking(self):
        frame = Frame(1, 1.0, np.zeros((720, 720, 3), dtype=np.uint8))
        self.assertIsNone(self.adapter.update(frame))
        self.adapter.session.pause.assert_called_once()
        self.adapter.session.update.assert_not_called()


if __name__ == '__main__':
    unittest.main()
