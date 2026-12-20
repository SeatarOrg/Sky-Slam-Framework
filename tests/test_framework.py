import unittest
from math import cos, radians, sin

from skyframework.core import Coordinator, Frame, Pose, State
from skyframework.demo import RecordingController
from skyframework.geometry import Ray
from modules.hloc.player_localization import GroundPlane, PlayerEstimate, PlayerTracker
from tools.live_worker import player_result


def orbit_pose(sequence, yaw, *, pitch=0, distance=5, player=(0, 0, 5), tracker=None):
    heading, elevation = radians(yaw), radians(pitch)
    direction = (sin(heading) * cos(elevation), sin(elevation), cos(heading) * cos(elevation))
    right = (cos(heading), 0.0, -sin(heading))
    camera = tuple(value - distance * component for value, component in zip(player, direction))
    ray = Ray(camera, direction)
    estimate = None
    if tracker is not None:
        position = tracker.update(ray, right)
        source = ('orbit' if tracker.distance_updated else
                  'distance' if position is not None else 'waiting_for_rotation')
        estimate = PlayerEstimate(ray, right, position, tracker.distance, tracker.rotation_degrees,
                                  source, tracker.error, 100)
    return Pose(sequence, float(sequence), ray, right, points=100, player=estimate)


class LiveResultTests(unittest.TestCase):
    def test_publishes_player_and_camera_separately(self):
        tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
        waiting = player_result(orbit_pose(1, 0, tracker=tracker))
        self.assertIsNone(waiting['position'])
        self.assertEqual(waiting['position_source'], 'waiting_for_rotation')
        pose = orbit_pose(2, 70, tracker=tracker)
        result = player_result(pose)
        self.assertEqual(result['position_source'], 'orbit')
        self.assertAlmostEqual(result['distance'], 5)
        self.assertEqual(result['camera_position'], list(pose.ray.origin))
        for actual, expected in zip(result['position'], (0, 0, 5)):
            self.assertAlmostEqual(actual, expected)
        fallback = player_result(orbit_pose(3, 80, tracker=tracker))
        self.assertEqual(fallback['position_source'], 'distance')
        self.assertIsNone(player_result(None))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.controller = RecordingController()
        self.flow = Coordinator(self.controller)
        self.tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))

    def observe(self, sequence, yaw):
        pose = orbit_pose(sequence, yaw, tracker=self.tracker)
        frame = Frame(sequence, float(sequence), None)
        self.flow.update_pose(frame, pose, frame.timestamp)

    def test_automatically_waits_and_estimates(self):
        self.observe(1, 0)
        self.assertEqual(self.flow.state, State.WAITING_FOR_ROTATION)
        with self.assertRaises(ValueError):
            self.flow.set_target((0, 0, 5))
        self.observe(2, 69)
        self.assertIsNone(self.flow.position)
        self.observe(3, 70)
        self.assertEqual(self.flow.state, State.READY)
        self.assertAlmostEqual(self.tracker.distance, 5)

    def test_navigate_and_stop_on_loss(self):
        self.observe(1, 0)
        self.observe(2, 70)
        self.flow.set_target((10, 0, 5))
        self.observe(3, 80)
        self.assertEqual(self.flow.state, State.NAVIGATING)
        self.assertEqual(self.controller.actions[-1][0], 'move_toward')
        self.tracker.update(None)
        self.flow.update_pose(Frame(4, 4.0, None), None, 4.0)
        self.assertEqual(self.flow.state, State.LOST)
        self.assertIsNone(self.flow.position)
        self.assertIsNone(self.flow.target)
        self.assertEqual(self.controller.actions[-1][0], 'stop')
        self.observe(5, 170)
        self.assertEqual(self.flow.state, State.READY)
        self.assertFalse(self.tracker.distance_updated)
        self.assertEqual(self.controller.actions[-1][0], 'stop')

    def test_rejects_stale_or_mismatched_pose(self):
        self.observe(1, 0)
        frame = Frame(3, 3.0, None)
        self.flow.update_pose(frame, orbit_pose(2, 70), 3.0)
        self.assertEqual(self.flow.state, State.LOST)
        self.assertIsNone(self.flow.position)
        self.flow.update_pose(frame, orbit_pose(3, 70), 4.0)
        self.assertEqual(self.flow.state, State.LOST)

    def test_arrival_stops(self):
        self.observe(1, 0)
        self.observe(2, 70)
        self.flow.set_target((0, 0, 5))
        self.observe(3, 80)
        self.assertEqual(self.flow.state, State.ARRIVED)
        self.assertEqual(self.controller.actions[-1][0], 'stop')


if __name__ == '__main__':
    unittest.main()
