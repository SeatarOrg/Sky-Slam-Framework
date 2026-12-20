import unittest
from math import cos, radians, sin
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from player_localization import (GroundPlane, MapGround, OrbitObservation, PlayerTracker, Ray,
                                 fit_orbit, horizontal_angle)


def orbit_pose(sequence, yaw, *, pitch=0, distance=5, player=(0, 0, 5)):
    heading, elevation = radians(yaw), radians(pitch)
    direction = (sin(heading) * cos(elevation), sin(elevation), cos(heading) * cos(elevation))
    right = (cos(heading), 0.0, -sin(heading))
    camera = tuple(value - distance * component for value, component in zip(player, direction))
    return SimpleNamespace(ray=Ray(camera, direction), right=right)


class GeometryTests(unittest.TestCase):
    def test_equal_orbit_radius(self):
        for angle in (70, 90, 120):
            with self.subTest(angle=angle):
                poses = [orbit_pose(1, yaw) for yaw in (0, angle / 2, angle)]
                fit = fit_orbit([OrbitObservation(pose.ray, pose.right) for pose in poses])
                self.assertAlmostEqual(fit.radius, 5)
                np.testing.assert_allclose(fit.center, (0, 0, 5), atol=1e-12)

    def test_shared_radius_rejects_inconsistent_views(self):
        with self.assertRaises(ValueError):
            poses = [orbit_pose(1, 0), orbit_pose(2, 35), orbit_pose(3, 70, player=(0, 4, 5))]
            fit_orbit([OrbitObservation(pose.ray, pose.right) for pose in poses])
        with self.assertRaises(ValueError):
            poses = [orbit_pose(1, 0), orbit_pose(2, 35), orbit_pose(3, 70, distance=15)]
            fit_orbit([OrbitObservation(pose.ray, pose.right) for pose in poses])

    def test_rejects_rotation_without_translation(self):
        poses = [orbit_pose(1, yaw) for yaw in (0, 35, 70)]
        observations = [OrbitObservation(Ray((0, 0, 0), pose.ray.direction), pose.right) for pose in poses]
        with self.assertRaisesRegex(ValueError, 'did not move'):
            fit_orbit(observations)

    def test_off_center_camera_and_map_ground(self):
        observations = []
        player = np.array([2., 0., 7.])
        for yaw in (0, 20, 45, 70):
            heading = radians(yaw)
            right = np.array([cos(heading), 0, -sin(heading)])
            forward = np.array([sin(heading), 0, cos(heading)])
            center = player + 0.8 * right - 5 * forward + (0, -2, 0)
            observations.append(OrbitObservation(Ray(tuple(center), tuple(forward)), tuple(right)))
        fit = fit_orbit(observations)
        points = [(player[0] + horizontal, 0.1 * horizontal, player[2] + depth)
                  for horizontal in np.linspace(-1, 1, 13) for depth in np.linspace(-1, 1, 13)]
        points.extend((player[0], -height, player[2] + depth)
                      for height in np.linspace(0, 1.5, 5) for depth in np.linspace(-1, 1, 7))
        ground = MapGround(points)(fit)
        np.testing.assert_allclose(ground.intersect(fit.center, fit.up), player, atol=1e-10)
        tracker = PlayerTracker(ground)
        for observation in observations:
            position = tracker.update(observation.camera, observation.right)
        np.testing.assert_allclose(position, player, atol=1e-10)
        self.assertAlmostEqual(tracker.distance, np.sqrt(25 + 4 + 0.64))
        tracker.update(None)
        heading = radians(85)
        right = np.array([cos(heading), 0, -sin(heading)])
        forward = np.array([sin(heading), 0, cos(heading)])
        translated = player + (3, 1, 2)
        camera = translated + 0.8 * right - 5 * forward + (0, -2, 0)
        position = tracker.update(Ray(tuple(camera), tuple(forward)), tuple(right))
        np.testing.assert_allclose(position, translated, atol=1e-10)
        self.assertFalse(tracker.distance_updated)
        rotation = np.array([[0, 1, 0], [0, 0, 1], [1, 0, 0]])
        rotated = [OrbitObservation(Ray(tuple(rotation @ observation.camera.origin),
                                        tuple(rotation @ observation.camera.direction)),
                                    tuple(rotation @ observation.right)) for observation in observations]
        tracker = PlayerTracker(MapGround(np.asarray(points) @ rotation.T))
        for observation in rotated:
            position = tracker.update(observation.camera, observation.right)
        np.testing.assert_allclose(position, rotation @ player, atol=1e-10)

    def test_missing_map_ground_rejected(self):
        poses = [orbit_pose(1, yaw) for yaw in (0, 35, 70)]
        fit = fit_orbit([OrbitObservation(pose.ray, pose.right) for pose in poses])
        with self.assertRaisesRegex(ValueError, 'too few'):
            MapGround([])(fit)
        tracker = PlayerTracker()
        for pose in poses:
            self.assertIsNone(tracker.update(pose.ray, pose.right))
        self.assertIn('Ground height is unknown', tracker.error)

    def test_horizontal_angle_ignores_pitch_and_wraps(self):
        self.assertAlmostEqual(horizontal_angle(orbit_pose(1, 179).right, orbit_pose(2, -179).right), 2)
        self.assertAlmostEqual(horizontal_angle(orbit_pose(1, 10, pitch=-80).right,
                                               orbit_pose(2, 10, pitch=80).right), 0)

    def test_rejects_invalid_values(self):
        for direction in ((0, float('nan'), 1), (0, 0, 0), (1e308, 0, 0)):
            with self.subTest(direction=direction), self.assertRaises(ValueError):
                Ray((0, 0, 0), direction)


class PlayerTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))

    def observe(self, yaw, **kwargs):
        pose = orbit_pose(1, yaw, **kwargs)
        return self.tracker.update(pose.ray, pose.right)

    def assertPosition(self, actual, expected=(0, 0, 5)):
        self.assertIsNotNone(actual)
        for coordinate, target in zip(actual, expected):
            self.assertAlmostEqual(coordinate, target)

    def test_initial_wait_and_exact_threshold(self):
        self.assertIsNone(self.observe(0))
        reference = self.tracker.reference_ray
        self.assertIsNone(self.observe(40))
        self.assertIsNone(self.observe(69.999))
        self.assertIs(self.tracker.reference_ray, reference)
        self.assertPosition(self.observe(70))
        self.assertTrue(self.tracker.distance_updated)
        self.assertAlmostEqual(self.tracker.distance, 5)

    def test_above_threshold_both_directions(self):
        for angle in (75, -75, 120):
            with self.subTest(angle=angle):
                self.tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
                self.observe(0)
                self.assertPosition(self.observe(angle))
                self.assertTrue(self.tracker.distance_updated)

    def test_reference_only_advances_after_successful_update(self):
        self.observe(0)
        self.observe(70)
        reference = self.tracker.reference_ray
        self.assertPosition(self.observe(100))
        self.assertFalse(self.tracker.distance_updated)
        self.assertAlmostEqual(self.tracker.rotation_degrees, 30)
        self.assertIs(self.tracker.reference_ray, reference)
        self.assertPosition(self.observe(140))
        self.assertTrue(self.tracker.distance_updated)
        self.assertIsNot(self.tracker.reference_ray, reference)

    def test_distance_is_recomputed_at_next_threshold(self):
        self.observe(0, distance=6)
        self.observe(70, distance=6)
        self.tracker.distance = 4
        self.assertPosition(self.observe(140, distance=6))
        self.assertAlmostEqual(self.tracker.distance, 6)

    def test_pitch_does_not_trigger_horizontal_rotation(self):
        self.observe(0, pitch=-50)
        self.assertIsNone(self.observe(0, pitch=50))
        self.assertAlmostEqual(self.tracker.rotation_degrees, 0)
        self.assertIsNone(self.tracker.distance)
        self.tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
        self.observe(0, pitch=50)
        self.assertPosition(self.observe(70, pitch=50))

    def test_angle_works_in_a_rotated_map(self):
        poses = (orbit_pose(1, 0), orbit_pose(2, 70))
        self.tracker.ground = GroundPlane((1, 0, 0), 0)
        def rotate(vector):
            return (vector[1], vector[2], vector[0])
        for pose in poses:
            result = self.tracker.update(Ray(rotate(pose.ray.origin), rotate(pose.ray.direction)),
                                         rotate(pose.right))
        self.assertPosition(result, (0, 5, 0))
        self.assertTrue(self.tracker.distance_updated)

    def test_wraparound_and_direction_reversal_use_reference(self):
        self.observe(179)
        self.assertIsNone(self.observe(-179))
        self.assertAlmostEqual(self.tracker.rotation_degrees, 2)
        self.assertPosition(self.observe(-111))
        self.tracker = PlayerTracker(GroundPlane((0, 1, 0), 0))
        self.observe(0)
        self.assertIsNone(self.observe(50))
        self.assertIsNone(self.observe(-20))
        self.assertAlmostEqual(self.tracker.rotation_degrees, 20)

    def test_distance_fallback_tracks_player_translation(self):
        self.observe(0)
        self.observe(70)
        self.assertPosition(self.observe(80, pitch=35, player=(3, 2, 8)), (3, 2, 8))
        self.assertFalse(self.tracker.distance_updated)

    def test_failed_orbit_fit_preserves_distance_and_reference(self):
        self.observe(0)
        self.observe(70)
        reference = self.tracker.reference_ray
        self.assertPosition(self.observe(140, player=(0, 4, 5)), (0, 4, 5))
        self.assertIsNotNone(self.tracker.error)
        self.assertFalse(self.tracker.distance_updated)
        self.assertIs(self.tracker.reference_ray, reference)
        self.assertAlmostEqual(self.tracker.distance, 5)
        self.assertPosition(self.observe(140))
        self.assertTrue(self.tracker.distance_updated)

    def test_failed_first_fit_does_not_publish_position(self):
        self.observe(0)
        self.assertIsNone(self.observe(70, player=(0, 4, 5)))
        self.assertIsNone(self.tracker.distance)
        self.assertIsNotNone(self.tracker.error)

    def test_first_reference_survives_repeated_loss(self):
        self.observe(0)
        reference = self.tracker.reference_ray
        right = self.tracker.reference_right
        for yaw in (30, 60, 69):
            self.assertIsNone(self.tracker.update(None))
            self.assertIsNone(self.tracker.update(None))
            self.assertIs(self.tracker.reference_ray, reference)
            self.assertIs(self.tracker.reference_right, right)
            self.assertIsNone(self.tracker.position)
            self.assertIsNone(self.observe(yaw))
            self.assertAlmostEqual(self.tracker.rotation_degrees, yaw)
        self.assertIsNone(self.tracker.update(None))
        self.assertPosition(self.observe(70))
        self.assertTrue(self.tracker.distance_updated)
        self.assertAlmostEqual(self.tracker.distance, 5)
        self.assertIsNot(self.tracker.reference_ray, reference)

    def test_failed_first_fit_after_loss_keeps_initial_reference(self):
        self.observe(0)
        reference = self.tracker.reference_ray
        self.tracker.update(None)
        self.assertIsNone(self.observe(70, player=(0, 4, 5)))
        self.assertIsNotNone(self.tracker.error)
        self.assertIsNone(self.tracker.distance)
        self.assertIs(self.tracker.reference_ray, reference)
        self.tracker.update(None)
        self.assertPosition(self.observe(80))
        self.assertTrue(self.tracker.distance_updated)

    def test_loss_clears_reference_but_retains_distance(self):
        self.observe(0)
        self.observe(70)
        self.assertIsNone(self.tracker.update(None))
        self.assertIsNone(self.tracker.reference_ray)
        self.assertIsNone(self.tracker.position)
        self.assertPosition(self.observe(160, player=(3, 0, 8)), (3, 0, 8))
        self.assertAlmostEqual(self.tracker.rotation_degrees, 0)
        self.assertFalse(self.tracker.distance_updated)
        self.assertPosition(self.observe(230, player=(3, 0, 8)), (3, 0, 8))
        self.assertTrue(self.tracker.distance_updated)



if __name__ == '__main__':
    unittest.main()
