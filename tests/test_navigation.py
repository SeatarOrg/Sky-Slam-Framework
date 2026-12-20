import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from modules.control.mouse_curve import move_camera_horizontal
from modules.control.calibration import (OrbitFitError, calibrate_orbit,
                                         measure_orbit_with_pitch_retry)

from modules.hloc.player_localization.geometry import GroundPlane, Ray
from modules.hloc.player_localization.tracker import PlayerTracker
from skyframework.navigation import (CALIBRATION_DURATIONS, MAX_NAVIGATION_HOLD, PULSE,
                                     CameraMovement, ForwardHistory, NavigationFix, PositionMeasurement,
                                     calibrate_movement, measure_movement, navigate,
                                     navigation_speeds, stable_center, stationary_measurement)
from tools.live_navigation import (CameraDistanceChanged, ViewCalibration, align_player_heading,
                                   camera_view_error, prepare_forward_move, rear_side,
                                   calibrate_player_distance, ensure_calibration_direction, ensure_player_distance,
                                   navigate_forward, restore_camera_view, start_hotkey_pressed, stationary_player_result)


class NavigationStartGateTests(unittest.TestCase):
    def test_requires_enabled_focused_idle_fresh_hotkey_press(self):
        eligible = (True, False, True, True, True)
        self.assertTrue(start_hotkey_pressed(*eligible))
        self.assertFalse(start_hotkey_pressed(True, False, False, True, True))
        self.assertFalse(start_hotkey_pressed(True, False, True, False, True))
        self.assertFalse(start_hotkey_pressed(True, False, True, True, False))
        self.assertFalse(start_hotkey_pressed(True, True, True, True, True))
        self.assertFalse(start_hotkey_pressed(False, False, True, True, True))


class CameraRecoveryTests(unittest.TestCase):
    @staticmethod
    def view(yaw, pitch, radius=2):
        yaw, pitch = math.radians(yaw), math.radians(pitch)
        return {'camera_right': (math.cos(yaw), 0, -math.sin(yaw)),
                'direction': (math.sin(yaw) * math.cos(pitch), -math.sin(pitch),
                              math.cos(yaw) * math.cos(pitch)),
                'camera_position': (-radius * math.sin(yaw), -1., -radius * math.cos(yaw))}

    def test_restores_yaw_and_pitch_using_observed_response(self):
        yaw, pitch = 21, -12
        reference = self.view(0, 0)
        up = (0, -1, 0)

        def turn(counts):
            nonlocal yaw
            yaw += .25 * counts

        def tilt(counts):
            nonlocal pitch
            pitch -= .24 * counts

        def observe():
            return self.view(yaw, pitch)

        result = restore_camera_view(observe(), reference, up, turn, tilt, observe, lambda *_: None)
        self.assertLessEqual(max(map(abs, camera_view_error(result, reference, up))), 3)

    def test_player_heading_is_corrected_from_movement_with_a_camera_offset(self):
        player_yaw = 44
        camera_yaw = 107
        turns = []

        def measure():
            angle = math.radians(player_yaw + 90)
            return math.sin(angle), 0, math.cos(angle)

        def turn(counts):
            nonlocal player_yaw, camera_yaw
            turns.append(counts)
            camera_yaw += .33 * counts
            player_yaw += .22 * counts

        corrected = align_player_heading('D', (0, 0, 1), (0, -1, 0),
                                         measure, turn, lambda *_: None)
        self.assertTrue(turns)
        self.assertGreaterEqual(corrected[0], math.cos(math.radians(15)))
        self.assertGreater(abs(camera_yaw), 20)

    def test_aligned_player_does_not_require_camera_input(self):
        speed = (0, 0.2, 0.7)
        corrected = align_player_heading('W', (0, 0, 1), (0, -1, 0),
                                         lambda: speed, lambda _: self.fail('Unexpected turn'), lambda *_: None)
        self.assertEqual(corrected, speed)

    def test_pitch_retry_waits_and_alternates_only_on_fit_failure(self):
        sequence = []
        result = object()

        def measure():
            sequence.append('measure')
            if sequence.count('measure') < 3:
                raise OrbitFitError('bad fit')
            return result

        actual = measure_orbit_with_pitch_retry(measure, sequence.append, lambda: sequence.append('settle'),
                                                lambda *_: None, lambda _: None)
        self.assertIs(actual, result)
        self.assertEqual(sequence, ['measure', 48, 'settle', 'measure', -96, 'settle', 'measure'])
        def interrupted():
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            measure_orbit_with_pitch_retry(interrupted, lambda _: self.fail('Unexpected tilt'),
                                          lambda: None, lambda *_: None)


class ViewCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.view = ViewCalibration()
        self.tracker = PlayerTracker(GroundPlane((0., -1., 0.), 0.))
        self.position = (2., 0., 3.)
        self.yaw = 0.
        self.lateral = -.4
        self.radius = 2.
        self.inputs = []
        self.log = []

    def observe(self):
        pose = CameraRecoveryTests.view(self.yaw, -12, self.radius)
        right = pose['camera_right']
        origin = tuple(p + c + self.lateral * r
                       for p, c, r in zip(self.position, pose['camera_position'], right))
        position = self.tracker.update(Ray(origin, pose['direction']), right)
        return {**pose, 'camera_position': origin, 'position': position,
                'mirror_position': self.tracker.mirror_position,
                'distance': self.tracker.distance, 'orbit_up': self.tracker.orbit_up,
                'rotation_degrees': self.tracker.rotation_degrees, 'orbit_error': self.tracker.error,
                **self.tracker.calibration_status()}

    def measure(self, *rates):
        self.tracker.begin_calibration('test')
        steps = iter(rates)

        def turn(counts):
            self.inputs.append(counts)
            self.yaw = (self.yaw + counts * next(steps, rates[-1]) + 180) % 360 - 180

        return self.view.measure_orbit(self.observe(), self.observe, turn, lambda *_: None, self.log.append)

    def locate(self, reference):
        result = stationary_player_result([self.observe() for _ in range(11)])
        if result['orbit_revision'] != reference['orbit_revision']:
            raise CameraDistanceChanged('版本改变')
        return result

    def turn(self, counts):
        self.inputs.append(counts)
        self.yaw += counts * .2

    def check_distance(self, *, turn=None, measure=None, switch=None, restore_view=True):
        def commit(revision):
            return self.tracker.switch_orbit_side(revision)['orbit_revision']

        with (patch('tools.live_navigation.random.choice', return_value=1),
              patch('tools.live_navigation.random.randint', return_value=80)):
            return ensure_player_distance(
                self.observe, self.locate, measure or (lambda: self.fail('Unexpected full orbit')),
                turn or self.turn, lambda _: self.fail('Unexpected tilt'), lambda *_: None,
                self.log.append, view=self.view, switch_side=switch or commit, restore_view=restore_view)

    def test_navigation_goes_from_probe_to_target_before_w_and_visual_handoff(self):
        self.yaw = -89.6
        self.measure(.2)
        self.inputs.clear()
        direction = (.5, 0., math.cos(math.radians(30)))
        target = tuple(p + 2 * d for p, d in zip(self.position, direction))
        checks = []

        def checked_position():
            result = self.check_distance(restore_view=False)
            checks.append(result['position_measurement'].orbit_revision)
            self.assertAlmostEqual(math.dist(result['position_measurement'].position, self.position), 0.)
            return result

        def walk(key, seconds):
            self.assertEqual(key, 'W')
            self.assertAlmostEqual(self.yaw, 30.)
            self.position = tuple(p + seconds * d for p, d in zip(self.position, direction))
            self.yaw -= 25  # Camera drift and a shoulder change while walking.
            self.lateral *= -1
            return seconds

        with patch('tools.live_navigation.restore_camera_view', side_effect=AssertionError('Unexpected restore')):
            navigate_forward(target, CameraMovement(1., 0.), checked_position, self.observe,
                             self.locate, self.turn, walk, lambda *_: None, self.log.append,
                             view=self.view, handoff_radius=1.)
        self.assertEqual(checks, [1, 2])
        self.assertEqual(self.inputs, [80, 70, 80, 45])
        self.assertAlmostEqual(self.yaw, 30.)

    def test_navigation_uses_last_probe_fix_without_an_extra_turn_or_fix(self):
        self.measure(.2)
        self.inputs.clear()
        with patch.object(self, 'locate', wraps=self.locate) as locate:
            result = self.check_distance(restore_view=False)
        self.assertEqual(self.inputs, [80])
        self.assertEqual(locate.call_count, 2)
        self.assertEqual(result['camera_right'], self.observe()['camera_right'])

    def test_one_fit_tracks_both_shoulders_and_restores_with_selected_rate(self):
        first = self.measure(.2)
        self.view.right = .25
        self.lateral = .4
        self.inputs.clear()
        right = self.check_distance()
        self.assertEqual(self.inputs[:2], [80, -64])
        self.assertAlmostEqual(math.dist(right['position'], self.position), 0.)
        self.assertEqual(rear_side(right), '右后方')
        self.assertEqual(right['orbit_revision'], 2)
        self.assertAlmostEqual(right['distance'], first['distance'])
        self.assertAlmostEqual(self.view.rate(right), .25)
        self.assertEqual(self.check_distance()['orbit_revision'], 2)
        self.lateral = -.4
        left = self.check_distance()
        self.assertEqual(left['orbit_revision'], 3)
        self.assertEqual(rear_side(left), '左后方')
        self.assertAlmostEqual(math.dist(left['position'], self.position), 0.)
        self.assertAlmostEqual(self.view.rate(left), .2)

    def test_ambiguous_small_turn_extends_probe_before_switching(self):
        self.lateral = -.15
        self.measure(.2)
        self.inputs.clear()
        self.lateral = .15
        result = self.check_distance()
        self.assertEqual(self.inputs[:2], [80, 80])
        self.assertEqual(rear_side(result), '右后方')
        self.assertAlmostEqual(math.dist(result['position'], self.position), 0.)

    def test_unresolved_sides_and_changed_radius_require_fresh_orbit(self):
        for lateral, radius in ((.09, 2.), (.4, 3.)):
            with self.subTest(lateral=lateral, radius=radius):
                self.setUp()
                self.lateral = -lateral
                self.measure(.2)
                self.lateral = lateral
                self.inputs.clear()
                self.radius = radius
                result = self.check_distance(measure=lambda: self.measure(.2),
                                             switch=lambda _: self.fail('Unreliable switch'))
                self.assertIn(48, self.inputs)
                self.assertAlmostEqual(math.dist(result['position'], self.position), 0.)

    def test_side_change_during_probe_or_restore_requires_remeasurement(self):
        for stage in (1, 2):
            with self.subTest(stage=stage):
                self.setUp()
                self.measure(.2)
                self.inputs.clear()

                def flip(counts):
                    self.turn(counts)
                    if len(self.inputs) == stage:
                        self.lateral *= -1

                result = self.check_distance(turn=flip, measure=lambda: self.measure(.2),
                                             switch=lambda _: self.fail('Mixed sides'))
                self.assertIn(48, self.inputs)
                self.assertAlmostEqual(math.dist(result['position'], self.position), 0.)

    def test_wrong_revision_ack_does_not_return_a_speculative_position(self):
        self.measure(.2)
        self.lateral = .4
        result = self.check_distance(switch=lambda rev: rev, measure=lambda: self.measure(.2))
        self.assertEqual(result['orbit_revision'], 2)
        self.assertAlmostEqual(math.dist(result['position'], self.position), 0.)

    def test_forward_learning_uses_corrected_endpoint_after_side_change(self):
        self.yaw = -89.6
        self.measure(.2)
        self.assertAlmostEqual(self.yaw, 0.)
        history = ForwardHistory(log=self.log.append)

        def walk(key, seconds):
            self.assertEqual(key, 'W')
            self.position = (2., 0., self.position[2] + seconds)
            self.lateral *= -1
            return seconds

        navigate_forward((2., 0., 3.5), CameraMovement(1., 0.), self.check_distance,
                         self.observe, self.locate, self.turn, walk, lambda *_: None,
                         self.log.append, history=history, view=self.view)
        self.assertEqual(len(history.short), 1)
        self.assertAlmostEqual(history.short[0].displacement, .24)
        self.assertAlmostEqual(history.short[0].speed, 1.)
        self.assertEqual(self.tracker.orbit_revision, 2)

    def test_jitter_on_both_candidates_requires_a_larger_probe(self):
        self.measure(.2)
        self.lateral = .4
        self.inputs.clear()

        def noisy_fix(reference):
            frames = []
            for noise in (-.08, .08, 0, 0, 0, 2., 0, 0, 0, .08, -.08):
                frame = self.observe()
                for key in ('position', 'mirror_position'):
                    x, y, z = frame[key]
                    frame[key] = (x + noise, y, z)
                frames.append(frame)
            return stationary_player_result(frames)

        with patch.object(self, 'locate', noisy_fix):
            result = self.check_distance()
        self.assertEqual(self.inputs[:2], [80, 80])
        self.assertAlmostEqual(result['position_measurement'].jitter, .08)
        self.assertAlmostEqual(math.dist(result['position'], self.position), 0.)

    def test_turn_to_target_and_wsws_restore_recheck_a_stationary_side_change(self):
        self.yaw = -89.6
        self.measure(.2)
        start = self.check_distance()

        def flip_on_turn(counts):
            self.turn(counts)
            self.lateral *= -1

        fix = prepare_forward_move((3., 0., 5.), CameraMovement(1., 0.), self.check_distance,
                                   self.observe, self.locate, flip_on_turn, lambda *_: None,
                                   self.log.append, start=start, view=self.view)
        self.assertEqual(self.tracker.orbit_revision, 2)
        self.assertAlmostEqual(math.dist(fix.position, self.position), 0.)
        current = self.locate(self.observe())
        self.lateral = -.4
        restored = ensure_calibration_direction(
            current, start, self.turn, lambda _: self.fail('Unexpected tilt'), self.observe,
            self.locate, lambda *_: None, self.log.append, view=self.view,
            checked_position=self.check_distance)
        self.assertEqual(self.tracker.orbit_revision, 3)
        self.assertAlmostEqual(math.dist(restored['position'], self.position), 0.)

    def test_one_stationary_orbit_averages_strokes_including_completion(self):
        result = self.measure(.2, .2, .2, .2, .24)
        self.assertEqual(self.inputs, [48, 100, 100, 100, 100])
        self.assertAlmostEqual(math.dist(result['position'], self.position), 0.)
        self.assertAlmostEqual(self.view.left, .208)
        self.assertIsNone(self.view.right)
        self.assertIn('右后方 未测', self.view.summary())
        self.assertEqual(sum('view side=左后方' in line for line in self.log), 5)

    def test_new_orbit_uses_final_center_even_when_old_offset_is_opposite(self):
        self.measure(.2)
        self.lateral = .35
        self.position = (-2., 0., 7.)
        right = self.measure(.12)
        self.assertAlmostEqual(self.view.left, .2)
        self.assertAlmostEqual(self.view.right, .12)
        self.assertAlmostEqual(self.view.rate(right), .12)
        self.assertTrue(all(count > 0 for count in self.inputs))
        self.lateral = -.3
        left = self.measure(.22)
        self.assertAlmostEqual(self.view.rate(left), .22)
        self.assertAlmostEqual(self.view.right, .12)

    def test_negative_turn_rate_across_map_wrap(self):
        self.yaw = -170.
        self.lateral = .4
        result = self.measure(-.2)
        self.assertEqual(rear_side(result), '右后方')
        self.assertAlmostEqual(self.view.right, -.2)
        self.assertIsNone(self.view.left)

    def test_ambiguous_or_front_camera_keeps_distance_without_overwriting_rates(self):
        self.view = ViewCalibration(.2, .12)
        self.lateral = .01
        result = self.measure(.3)
        self.assertEqual(result['calibration_state'], 'complete')
        self.assertIsNone(rear_side(result))
        self.assertEqual(self.view, ViewCalibration(.2, .12))
        self.assertAlmostEqual(self.view.rate(result), .16)
        front = {**result, 'camera_position': tuple(p + d for p, d in zip(self.position, result['direction']))}
        self.assertIsNone(rear_side(front))

    def test_failed_attempt_and_pitch_retry_do_not_mix_turns(self):
        self.tracker.ground = None
        adjustments = []

        def tilt(counts):
            adjustments.append(counts)
            self.assertIsNone(self.view.left)
            self.tracker.ground = GroundPlane((0., -1., 0.), 0.)

        measure_orbit_with_pitch_retry(lambda: self.measure(.2 if adjustments else .32),
                                       tilt, self.observe, lambda *_: None, self.log.append)
        self.assertEqual(adjustments, [48])
        self.assertAlmostEqual(self.view.left, .2)

    def test_stalled_segment_is_excluded_and_reversed_segment_cannot_cancel_mean(self):
        self.measure(0., .2)
        self.assertAlmostEqual(self.view.left, .2)
        self.measure(.25, -.25, .25)
        self.assertAlmostEqual(self.view.left, .2)

    def test_navigation_uses_side_without_prior_w_movement(self):
        self.view = ViewCalibration(.2, .12)
        self.lateral = .4
        self.yaw = -12.
        self.tracker.begin_calibration('test')
        self.yaw -= 75
        self.observe()
        self.yaw += 75

        def locate():
            pose = self.observe()
            return {**pose, 'position_measurement': PositionMeasurement(pose['position'])}

        def turn(counts):
            self.inputs.append(counts)
            self.yaw += counts * .12

        fix = prepare_forward_move((2., 0., 5.), CameraMovement(1., 0.), locate, self.observe,
                                   lambda _: locate(), turn, lambda *_: None, self.log.append, view=self.view)
        self.assertEqual(self.inputs, [100])
        self.assertAlmostEqual(math.dist(fix.position, self.position), 0.)


class CameraRelativeNavigationTests(unittest.TestCase):
    up = (0, -1, 0)

    def test_selects_all_eight_keys_for_same_target_after_turning_camera(self):
        movement = CameraMovement.from_calibration((0, 0, 2), (1, 0, 0), self.up)
        for yaw, expected in [(0, 'W'), (45, 'WA'), (90, 'A'), (135, 'SA'), (180, 'S'),
                              (-135, 'SD'), (-90, 'D'), (-45, 'WD')]:
            with self.subTest(yaw=yaw):
                right = CameraRecoveryTests.view(yaw, 25)['camera_right']
                taps = []

                def observe():
                    return NavigationFix((0, 0, .48 if taps else 0), right, self.up)

                def tap(keys, duration):
                    taps.append(keys)
                    return duration

                navigate((0, 0, .6), observe, tap, lambda _: None, movement=movement)
                self.assertEqual(taps, [expected])

    def test_replans_after_every_turn_and_learns_speed_on_the_pre_move_axis(self):
        movement = CameraMovement.from_calibration((0, 0, 1), (1, 0, 0), self.up)
        taps = []
        distance = 0.

        def observe():
            right = CameraRecoveryTests.view(90 * len(taps), 0)['camera_right']
            return NavigationFix((0, 0, distance), right, self.up)

        def tap(keys, duration):
            nonlocal distance
            taps.append((keys, duration))
            distance += .8 * duration
            return duration

        navigate((0, 0, 3.7), observe, tap, lambda _: None, movement=movement)
        self.assertEqual([key for key, _ in taps], list('WASDWA'))
        self.assertAlmostEqual(taps[1][1], 1.5)  # (3.7 - 1.6 - .75) / .9
        self.assertLessEqual(abs(distance - 3.7), .30)

    def test_signed_offset_survives_turn_and_new_ground_estimate(self):
        for offset in (-32, 23):
            with self.subTest(offset=offset):
                reference = CameraRecoveryTests.view(170, 0)
                w = CameraRecoveryTests.view(170 + offset, 0)['direction']
                model = CameraMovement.from_calibration(w, reference['camera_right'], self.up)
                self.assertAlmostEqual(math.degrees(model.offset), offset)
                slope = math.sqrt(.5)
                up = (0, -slope, slope)
                fix = NavigationFix((0, 0, 0), (0, -slope, -slope), up)
                axes = model.axes(fix)
                angle = math.radians(offset)
                expected = (math.cos(angle), -slope * math.sin(angle), -slope * math.sin(angle))
                self.assertAlmostEqual(math.dist(axes['W'], expected), 0)
                for axis in axes.values():
                    self.assertAlmostEqual(math.hypot(*axis), 1)
                    self.assertAlmostEqual(axis[1], axis[2])

    def test_invalid_heading_stops_before_pressing_keys(self):
        movement = CameraMovement.from_calibration((0, 0, 1), (1, 0, 0), self.up)
        with self.assertRaises(ValueError):
            navigate((0, 0, 1), lambda: NavigationFix((0, 0, 0), self.up, self.up),
                     lambda *_: self.fail('Invalid heading must not trigger movement'), movement=movement)


class ForwardNavigationTests(unittest.TestCase):
    def setUp(self):
        self.yaw = 0.
        self.position = [0., 0., 0.]
        self.revision = 1
        self.taps = []
        self.checks = 0
        self.fixes = 0
        self.movement = CameraMovement(1., 0.)
        self.history = ForwardHistory(log=lambda _: None)

    def camera(self):
        return {**CameraRecoveryTests.view(self.yaw, 15), 'orbit_up': (0, -1, 0),
                'orbit_revision': self.revision}

    def locate(self, reference):
        self.assertEqual(reference['orbit_revision'], self.revision)
        self.fixes += 1
        return {**self.camera(), 'position_measurement': PositionMeasurement(tuple(self.position))}

    def check_position(self):
        self.checks += 1
        return self.locate(self.camera())

    def turn(self, counts):
        self.yaw += counts * .21

    def tap(self, keys, seconds):
        self.assertEqual(keys, 'W')
        self.taps.append(seconds)
        angle = math.radians(self.yaw) + self.movement.offset
        self.position[0] += seconds * math.sin(angle)
        self.position[2] += seconds * math.cos(angle)
        return seconds

    def travel(self, distance):
        target = (0, 0, distance)
        navigate_forward(target, self.movement, self.check_position, self.camera, self.locate,
                         self.turn, self.tap, lambda *_: None, lambda _: None, history=self.history)
        self.assertLessEqual(math.dist(self.position, target), .30)

    def test_faces_forward_after_half_turn_and_rechecks_after_camera_autocorrection(self):
        self.yaw = 180.
        self.movement = CameraMovement(1., math.radians(-12))
        locate = self.locate

        def drift(reference):
            if self.fixes == 1:
                self.yaw += 25
            return locate(reference)

        self.locate = drift
        self.travel(.5)
        self.assertEqual(self.taps, [.24])
        self.assertGreaterEqual(self.fixes, 5)
        self.assertAlmostEqual(self.yaw % 360, 12, delta=3)

    def test_long_path_shares_endpoints_and_realigns_before_next_hold(self):
        tap = self.tap

        def follow(keys, seconds):
            held = tap(keys, seconds)
            self.yaw += 90
            return held

        self.tap = follow
        self.travel(10)
        self.assertAlmostEqual(self.taps[0], 6.)
        self.assertAlmostEqual(self.taps[1], 3.25, delta=.01)
        self.assertTrue(all(t <= .24 for t in self.taps[2:]))
        self.assertEqual(self.checks, len(self.taps) + 2)

    def test_learns_from_actual_hold_after_recalibration_and_reuses_after_restart(self):
        # The first long hold was planned for 6 s, actually lasted 6.1 s, and ran at 0.8.
        def slower(keys, duration):
            self.taps.append(duration)
            held = duration + .1
            self.position[2] += .8 * held
            self.yaw += 90
            self.revision += 1
            return held

        self.tap = slower
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'forward.json'
            self.history = ForwardHistory(path, log=lambda _: None)
            self.travel(9.)
            self.assertAlmostEqual(self.taps[1], (9 - .8 * 6.1 - .75) / .9, delta=.005)
            self.history = ForwardHistory(path, log=lambda _: None)
            self.assertEqual(len(self.history.long) + len(self.history.short), len(self.taps))
            self.assertAlmostEqual(self.history.long[0].predicted, 6.)
            self.assertAlmostEqual(self.history.long[0].along, 4.88)
            self.assertAlmostEqual(self.history.long[0].held, 6.1)
            count = len(self.history.long)
            self.taps.clear()
            self.position[2] = self.yaw = 0.
            self.travel(3.)
            self.assertAlmostEqual(self.taps[0], (3 - .75) / ((1 + .8 * count) / (1 + count)), delta=.005)

    def test_short_taps_learn_separately_and_change_the_next_approach(self):
        self.movement = CameraMovement(1.25, 0.)

        def fast_tap(keys, duration):
            self.taps.append(duration)
            held = duration + .01
            self.position[2] += held * 1.75
            return held

        self.tap = fast_tap
        self.travel(.76)
        self.assertAlmostEqual(self.taps[0], .24)
        self.assertAlmostEqual(self.taps[1], (.76 - .25 * 1.75) / 1.5)
        self.assertEqual(len(self.history.short), 2)
        self.position[2] = 0.
        self.taps.clear()
        self.travel(2.)
        self.assertAlmostEqual(self.taps[0], (2 - .75) / 1.25)

    def test_missing_endpoint_keeps_only_previously_confirmed_moves(self):
        check = self.check_position

        def timeout():
            if len(self.taps) == 2:
                raise RuntimeError('HLoc timeout')
            return check()

        self.check_position = timeout
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'forward.json'
            self.history = ForwardHistory(path, log=lambda _: None)
            with self.assertRaisesRegex(RuntimeError, 'timeout'):
                self.travel(10.)
            saved = ForwardHistory(path, log=lambda _: None)
            self.assertEqual(len(saved.long), 1)
            self.assertFalse(saved.short)

    def test_noisy_endpoint_does_not_teach_short_speed(self):
        check = self.check_position

        def noisy():
            result = check()
            if self.taps:
                result['position_measurement'] = PositionMeasurement(tuple(self.position), jitter=.10)
            return result

        self.check_position = noisy
        self.travel(.5)
        self.assertEqual(self.taps, [.24])
        self.assertFalse(self.history.short)

    def test_sideways_and_implausible_moves_are_not_learned(self):
        for endpoint in [(0.2, 0, .24), (0., 0, .6), (0., 0, 0.)]:
            with self.subTest(endpoint=endpoint):
                self.position[:] = [0., 0., 0.]
                self.taps.clear()

                def bad_move(keys, duration):
                    if self.taps:
                        raise InterruptedError
                    self.taps.append(duration)
                    self.position[:] = endpoint
                    return duration

                self.tap = bad_move
                with self.assertRaises(InterruptedError):
                    self.travel(.95)
                self.assertFalse(self.history.short)
                self.assertFalse(self.history.long)

    def test_bad_history_falls_back_to_f11_and_collects_fresh_samples(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'forward.json'
            path.write_text('[{"held":', encoding='utf-8')
            self.history = ForwardHistory(path, log=lambda _: None)
            self.travel(2.)
            self.assertAlmostEqual(self.taps[0], 1.25)
            self.assertEqual(len(ForwardHistory(path).long), 1)

    def test_refreshes_distance_if_turn_has_changed_orbit(self):
        self.yaw = -100
        turn = self.turn

        def change_orbit(counts):
            turn(counts)
            self.revision = 2

        self.turn = change_orbit
        self.travel(.5)
        self.assertEqual(self.checks, 4)
        self.assertEqual(self.taps, [.24])

    def test_stuck_camera_prevents_any_keypress(self):
        self.yaw = 160
        self.turn = lambda counts: None
        with self.assertRaisesRegex(RuntimeError, '未能对准'):
            self.travel(10)
        self.assertFalse(self.taps)

    def test_arrival_does_not_turn_or_walk(self):
        self.yaw = 180
        self.turn = lambda counts: self.fail('Unexpected turn')
        self.travel(.1)
        self.assertEqual(self.checks, 2)
        self.assertFalse(self.taps)

    def test_visual_handoff_without_horizontal_bearing_skips_turn_and_walk(self):
        navigate_forward((0., .5, 0.), self.movement, self.check_position, self.camera, self.locate,
                         lambda _: self.fail('Undefined bearing'), self.tap, lambda *_: None,
                         lambda _: None, handoff_radius=1.)
        self.assertFalse(self.taps)


class DistanceValidationTests(unittest.TestCase):
    def setUp(self):
        self.yaw = 0.0
        self.player = [0., 0., 0.]
        self.radius = self.stored_radius = 2.0
        self.lateral = 0.0
        self.revision = 1
        self.jitter = 0.0
        self.events = []

    def camera(self):
        self.events.append('camera')
        angle = math.radians(self.yaw)
        sine, cosine = math.sin(angle), math.cos(angle)
        camera = (self.player[0] - self.radius * sine, -1., self.player[2] - self.radius * cosine)
        position = (camera[0] + self.stored_radius * sine + self.lateral * cosine, 0.,
                    camera[2] + self.stored_radius * cosine - self.lateral * sine)
        return {'camera_position': camera, 'camera_right': (cosine, 0., -sine),
                'direction': (sine, 0., cosine), 'position': position,
                'distance': math.hypot(self.stored_radius, 1, self.lateral) if self.revision else None,
                'orbit_up': (0., -1., 0.), 'orbit_revision': self.revision}

    def locate(self, reference):
        self.events.append('position')
        result = self.camera()
        if result['orbit_revision'] != reference['orbit_revision']:
            raise CameraDistanceChanged('HLoc 的测距版本已变化')
        result['position_measurement'] = PositionMeasurement(result['position'], self.jitter, self.revision)
        return result

    def turn(self, counts):
        self.events.append('turn')
        self.yaw += .2 * counts

    def calibrate(self):
        self.events.append('calibrate')
        self.revision += 1
        self.stored_radius = self.radius
        self.lateral = 0.0
        return self.camera()

    def position(self):
        with (patch('tools.live_navigation.random.choice', return_value=-1),
              patch('tools.live_navigation.random.randint', return_value=96)):
            return ensure_player_distance(self.camera, self.locate, self.calibrate, self.turn,
                                          lambda _: self.fail('Unexpected pitch input'),
                                          lambda *_: None, lambda _: None)['position_measurement']

    def test_standalone_distance_always_refreshes_and_confirms_without_moving(self):
        self.radius = 3.5
        result = calibrate_player_distance(self.calibrate, self.locate)
        self.assertEqual(self.events, ['calibrate', 'camera', 'position', 'camera'])
        self.assertEqual(result['position_measurement'].orbit_revision, 2)
        self.assertAlmostEqual(result['distance'], math.hypot(3.5, 1))
        self.assertEqual(result['position_measurement'].position, (0, 0, 0))

    def test_standalone_distance_rejects_missing_orbit(self):
        self.revision = 0
        with self.assertRaisesRegex(RuntimeError, '未取得有效'):
            calibrate_player_distance(self.camera, self.locate)
        self.assertNotIn('position', self.events)

    def test_missing_distance_calibrates_immediately_without_probe(self):
        self.revision = 0
        result = self.position()
        self.assertEqual(self.events[:2], ['camera', 'calibrate'])
        self.assertNotIn('turn', self.events)
        self.assertEqual(result.position, (0, 0, 0))

    def test_existing_distance_is_reused_after_random_probe_and_view_restore(self):
        result = self.position()
        self.assertNotIn('calibrate', self.events)
        self.assertIn('turn', self.events)
        self.assertAlmostEqual(self.yaw, 0, delta=3)
        self.assertEqual(result.orbit_revision, 1)

    def test_zoom_or_bearing_change_recalibrates_from_player_position_shift(self):
        for radius, lateral in ((3.0, 0.0), (2.0, 1.0)):
            with self.subTest(radius=radius, lateral=lateral):
                self.setUp()
                self.radius, self.lateral = radius, lateral
                result = self.position()
                self.assertEqual(self.events.count('calibrate'), 1)
                self.assertEqual(result.orbit_revision, 2)
                self.assertAlmostEqual(math.dist(result.position, self.player), 0)

    def test_position_tolerance_uses_measured_jitter(self):
        self.radius = 2.5
        self.jitter = .08
        self.position()
        self.assertNotIn('calibrate', self.events)

    def test_insufficient_camera_turn_aborts_instead_of_accepting_stationary_position(self):
        self.turn = lambda counts: self.events.append('turn')
        with self.assertRaisesRegex(RuntimeError, '转角不足'):
            self.position()
        self.assertEqual(self.events.count('turn'), 2)
        self.assertNotIn('calibrate', self.events)

    def test_revision_change_during_probe_recalibrates(self):
        turn = self.turn

        def changed(counts):
            turn(counts)
            self.revision += 1

        self.turn = changed
        self.assertEqual(self.position().orbit_revision, 3)
        self.assertEqual(self.events.count('calibrate'), 1)

    def test_interrupted_probe_stops_without_recalibrating(self):
        def interrupted(counts):
            raise InterruptedError

        self.turn = interrupted
        with self.assertRaises(InterruptedError):
            self.position()
        self.assertNotIn('calibrate', self.events)

    def test_wsws_moves_with_independent_before_and_after_distance_checks(self):
        speeds = {'W': (0., 0., 1.), 'S': (0., 0., -1.),
                  'D': (1., 0., 0.), 'A': (-1., 0., 0.)}
        checks = []

        def position():
            checks.append('check')
            return self.position()

        def tap(key, seconds):
            checks.append(key)
            for axis, speed in enumerate(speeds[key]):
                self.player[axis] += seconds * speed
            return seconds

        measured = calibrate_movement(position, tap, lambda _: None, ground_up=lambda: (0, -1, 0))
        self.assertEqual(checks, [item for key in 'WSWS' for item in ('check', key, 'check')])
        self.assertNotIn('calibrate', self.events)
        for key in speeds:
            self.assertAlmostEqual(math.dist(measured[key], speeds[key]), 0)

    def test_wsws_restores_initial_direction_after_orbit_calibration_and_camera_drift(self):
        self.revision = 0
        reference = self.camera()
        taps = []
        calibration = self.calibrate

        def calibrate():
            self.yaw += 75
            return calibration()

        def position_result():
            with (patch('tools.live_navigation.random.choice', return_value=-1),
                  patch('tools.live_navigation.random.randint', return_value=96)):
                return ensure_player_distance(self.camera, self.locate, calibrate, self.turn,
                                              lambda _: self.fail('Unexpected tilt'),
                                              lambda *_: None, lambda _: None)

        def prepare():
            result = ensure_calibration_direction(position_result(), reference, self.turn,
                                                   lambda _: self.fail('Unexpected tilt'),
                                                   self.camera, self.locate, lambda *_: None, lambda _: None)
            return result['position_measurement']

        def tap(key, seconds):
            self.assertLessEqual(max(map(abs, camera_view_error(self.camera(), reference,
                                                                reference['orbit_up']))), 3)
            taps.append(key)
            self.player[2] += seconds * (1 if key == 'W' else -1)
            self.yaw += 19  # Game camera auto-turns after walking.
            self.radius += .6  # Force another complete distance calibration.
            return seconds

        speeds = calibrate_movement(lambda: position_result()['position_measurement'], tap,
                                     lambda _: None, ground_up=lambda: reference['orbit_up'],
                                     observe_before=prepare)
        self.assertEqual(taps, list('WSWS'))
        self.assertGreaterEqual(self.events.count('calibrate'), 2)
        self.assertAlmostEqual(math.hypot(*speeds['W']), 1)

    def test_calibration_direction_already_correct_reuses_latest_position(self):
        current = self.locate(self.camera())
        self.events.clear()
        result = ensure_calibration_direction(current, current, self.turn,
                                               lambda _: self.fail('Unexpected tilt'), self.camera,
                                               self.locate, lambda *_: None, lambda _: None)
        self.assertIs(result, current)
        self.assertEqual(self.events, [])

    def test_unrecoverable_calibration_direction_stops_before_pressing_key(self):
        reference = self.camera()
        self.yaw = 25

        def prepare():
            return ensure_calibration_direction(
                self.locate(self.camera()), reference, lambda _: None, lambda _: None,
                self.camera, self.locate, lambda *_: None, lambda _: None)['position_measurement']

        with self.assertRaisesRegex(RuntimeError, '恢复移动校准方向失败'):
            calibrate_movement(lambda: self.fail('Unexpected post-move observation'),
                                lambda *_: self.fail('Unexpected key press'), lambda _: None,
                                observe_before=prepare)


class NavigationTests(unittest.TestCase):
    def test_wsws_includes_sideways_step_in_speed_and_direction_means(self):
        # Second S goes sideways. Each post-move distance calibration has a new revision.
        velocities = iter(((0, 1.9, 0), (0, -2, 0), (0, 2.1, 0), (3, 0, 0)))
        position = [0., 0., 0.]
        taps, logs = [], []
        revision = 0

        def observe():
            nonlocal revision
            revision += 1
            return PositionMeasurement(tuple(position), orbit_revision=revision)

        def tap(key, seconds):
            taps.append(key)
            for axis, speed in enumerate(next(velocities)):
                position[axis] += speed * seconds
            return seconds

        speeds = calibrate_movement(observe, tap, logs.append)
        self.assertEqual(taps, list('WSWS'))
        self.assertEqual(revision, 8)
        expected = (-2.25 / math.sqrt(5), 4.5 / math.sqrt(5), 0)
        self.assertAlmostEqual(math.dist(speeds['W'], expected), 0)
        for vector in navigation_speeds(speeds).values():
            self.assertAlmostEqual(math.hypot(*vector), 2.25)

    def test_wsws_uses_actual_hold_duration_for_each_average_sample(self):
        position = [0., 0., 0.]
        durations = iter((.81, .83, .82, .85))
        measured_speeds = iter((1.8, 1.9, 2., 2.1))

        def tap(key, planned):
            held = next(durations)
            position[1] += (1 if key == 'W' else -1) * next(measured_speeds) * held
            return held

        speeds = calibrate_movement(lambda: tuple(position), tap, lambda _: None)
        self.assertAlmostEqual(speeds['W'][1], 1.95)

    def test_wsws_averages_split_speeds_and_keeps_large_motion(self):
        for values, expected in [((1, 1, 3, 3), 2), ((2, 2, 2, 20), 6.5), ((0, 1, 3, 0), 2)]:
            with self.subTest(values=values):
                positions = iter(point for key, speed in zip('WSWS', values)
                                 for point in ((0, 0, 0), (0, (.8 if key == 'W' else -.8) * speed, 0)))
                speeds = calibrate_movement(lambda: next(positions), lambda key, held: held, lambda _: None)
                self.assertAlmostEqual(speeds['W'][1], expected)

    def test_wsws_cancelling_directions_cannot_define_forward(self):
        positions = iter(((0, 0, 0), (0, 1, 0)) * 4)
        with self.assertRaisesRegex(RuntimeError, '水平前进方向'):
            calibrate_movement(lambda: next(positions), lambda key, held: held, lambda _: None)

    def test_recalibration_after_moving_keeps_the_measured_displacement(self):
        positions = iter((PositionMeasurement((0, 0, 0), orbit_revision=1),
                          PositionMeasurement((20, 0, 0), orbit_revision=2)))
        holds = []

        def tap(key, seconds):
            holds.append(seconds)
            return seconds

        speed = measure_movement('W', 'test', lambda: next(positions), tap, lambda _: None, lambda *_: None)
        self.assertEqual(holds, [.8])
        self.assertEqual(speed, (25, 0, 0))

    def test_recalibration_keeps_jitter_retry_and_accepts_the_next_displacement(self):
        positions = iter((PositionMeasurement((0, 0, 0), jitter=.08, orbit_revision=1),
                          PositionMeasurement((.16, 0, 0), jitter=.08, orbit_revision=2),
                          PositionMeasurement((.16, 0, 0), jitter=.08, orbit_revision=3),
                          PositionMeasurement((.48, 0, 0), jitter=.08, orbit_revision=4)))
        holds = []

        def tap(key, seconds):
            holds.append(seconds)
            return seconds

        speed = measure_movement('W', 'test', lambda: next(positions), tap, lambda _: None, lambda *_: None)
        self.assertEqual(holds, [.8, 1.6])
        self.assertAlmostEqual(speed[0], .2)

    def test_calibrate_then_reach_target_with_measured_steps(self):
        position = [0., 0., 0.]
        directions = navigation_speeds({'W': (0, 2, 0), 'S': (0, -2, 0),
                                        'D': (2, 0, 0), 'A': (-2, 0, 0)})
        events = []
        tap_lengths = []

        def observe():
            events.append('position')
            return tuple(position)

        def tap(key, seconds):
            self.assertEqual(events[-1], 'position')
            tap_lengths.append(seconds)
            events.append(key)
            for axis, speed in enumerate(directions[key]):
                position[axis] += speed * seconds
            return seconds

        statuses = []
        navigate((-2, 3, 0), observe, tap, lambda _: None,
                 progress=lambda title, detail: statuses.append((title, detail)))
        self.assertEqual(tap_lengths[:4], [CALIBRATION_DURATIONS[0]] * 4)
        self.assertTrue(tap_lengths[4:])
        self.assertTrue(all(seconds <= MAX_NAVIGATION_HOLD for seconds in tap_lengths[4:]))
        self.assertEqual(list(dict.fromkeys(title for title, _ in statuses if title.startswith('移动校准'))),
                         [f'移动校准 {step}/4  ·  {key}' for step, key in enumerate('WSWS', 1)])
        self.assertTrue(any(title.startswith('导航至第一个目标') and '剩余' in detail
                            for title, detail in statuses))
        self.assertEqual(statuses[-1][0], '已到达第一个目标')
        self.assertEqual(events[:12], [item for key in 'WSWS' for item in ('position', key, 'position')])
        for index, e in enumerate(events):
            if e in directions:
                self.assertEqual(events[index + 1], 'position')
        self.assertLessEqual((position[0] + 2)**2 + (position[1] - 3)**2, 0.30**2)

    def test_movement_calibration_infers_cardinal_speeds_from_wsws(self):
        position = [0.0, 0.0, 0.0]
        directions = {'W': (0, 2, 0), 'S': (0, -2, 0),
                      'D': (2, 0, 0), 'A': (-2, 0, 0)}
        events = []

        def observe():
            events.append('position')
            return tuple(position)

        def tap(key, seconds):
            self.assertEqual(events[-1], 'position')
            events.append(key)
            for axis, speed in enumerate(directions[key]):
                position[axis] += speed * seconds
            return seconds

        speeds = calibrate_movement(observe, tap, lambda _: None)
        self.assertEqual(events, [item for key in 'WSWS' for item in ('position', key, 'position')])
        for key in 'WSDA':
            for actual, expected in zip(speeds[key], directions[key]):
                self.assertAlmostEqual(actual, expected)

    def test_inferred_eight_directions_have_equal_speed_on_tilted_ground(self):
        up = (0, -math.sqrt(.5), math.sqrt(.5))
        forward = (0, math.sqrt(.5), math.sqrt(.5))
        positions = iter(((0, 0, 0), tuple(1.6 * value for value in forward),
                          tuple(1.6 * value for value in forward), (0, 0, 0)) * 2)
        taps = []

        def tap(key, seconds):
            taps.append((key, seconds))
            return seconds

        cardinal = calibrate_movement(lambda: next(positions), tap, lambda _: None,
                                      ground_up=lambda: up)
        self.assertEqual(taps, [(key, .8) for key in 'WSWS'])
        self.assertAlmostEqual(math.dist(cardinal['W'], tuple(2 * v for v in forward)), 0)
        self.assertAlmostEqual(math.dist(cardinal['D'], (2, 0, 0)), 0)
        speeds = navigation_speeds(cardinal)
        self.assertEqual(set(speeds), {'W', 'S', 'A', 'D', 'WA', 'WD', 'SA', 'SD'})
        for vector in speeds.values():
            self.assertAlmostEqual(math.hypot(*vector), 2)
            self.assertAlmostEqual(sum(a * b for a, b in zip(vector, up)), 0)

    def test_navigation_reuses_hloc_linked_movement_calibration(self):
        position = [0.0, 0.0, 0.0]
        taps = []
        speeds = {'W': (0, 2, 0), 'S': (0, -2, 0),
                  'D': (2, 0, 0), 'A': (-2, 0, 0)}

        def tap(key, seconds):
            taps.append(key)
            for axis, speed in enumerate(speeds[key]):
                position[axis] += speed * seconds
            return seconds

        navigate((0.6, 0, 0), lambda: tuple(position), tap, lambda _: None,
                 speeds=speeds)
        self.assertEqual(taps, ['D'])
        self.assertAlmostEqual(position[0], 0.48)

    def test_navigates_in_all_eight_directions(self):
        calibration_positions = iter(((0, 0, 0), (0, 1.6, 0), (0, 1.6, 0), (0, 0, 0)) * 2)
        speeds = calibrate_movement(lambda: next(calibration_positions), lambda key, seconds: seconds,
                                    lambda _: None)
        directions = {'W': (0, 1, 0), 'S': (0, -1, 0), 'D': (1, 0, 0), 'A': (-1, 0, 0),
                      'WD': (1, 1, 0), 'WA': (-1, 1, 0), 'SD': (1, -1, 0), 'SA': (-1, -1, 0)}
        for expected, direction in directions.items():
            with self.subTest(direction=expected):
                position = [0., 0., 0.]
                taps = []

                def tap(keys, seconds):
                    taps.append(keys)
                    vector = directions[keys]
                    for axis, value in enumerate(vector):
                        position[axis] += 2 * value * seconds / math.hypot(*vector)
                    return seconds

                target = tuple(5 * value for value in direction)
                navigate(target, lambda: tuple(position), tap, lambda _: None, speeds=speeds)
                self.assertTrue(taps)
                self.assertEqual(set(taps), {expected})
                self.assertLessEqual(math.dist(position, target), 0.30)

    def test_long_navigation_remeasures_and_reduces_hold_near_target(self):
        position = [0., 0., 0.]
        planned = []
        log = []
        measurements = 0
        speeds = {'W': (0, 1, 0), 'S': (0, -1, 0), 'D': (1, 0, 0), 'A': (-1, 0, 0)}

        def observe():
            nonlocal measurements
            measurements += 1
            return tuple(position)

        def tap(keys, seconds):
            self.assertEqual(keys, 'W')
            planned.append((measurements, seconds, 7 - position[1]))
            position[1] += 0.7 * seconds
            return seconds

        navigate((0, 7, 0), observe, tap, log.append, speeds=speeds)
        self.assertEqual(planned[0][1], MAX_NAVIGATION_HOLD)
        self.assertTrue(all(right[0] > left[0] for left, right in zip(planned, planned[1:])))
        self.assertTrue(all(seconds <= MAX_NAVIGATION_HOLD for _, seconds, _ in planned))
        self.assertTrue(all(seconds <= PULSE for _, seconds, remaining in planned if remaining <= .75))
        self.assertLessEqual(planned[-1][1], PULSE)
        self.assertIn('projected=7.000s', log[0])
        self.assertLessEqual(abs(7 - position[1]), 0.30)

    def test_wsws_does_not_accept_displacements_within_measured_jitter(self):
        position = (0.0, 0.0, 0.0)
        directions = {'W': (0, .2, 0), 'S': (0, -.2, 0), 'D': (.2, 0, 0), 'A': (-.2, 0, 0)}
        taps = []

        def observe():
            return PositionMeasurement(position, jitter=.08)

        def tap(key, seconds):
            nonlocal position
            taps.append((key, seconds))
            position = tuple(value + speed * seconds for value, speed in zip(position, directions[key]))
            return seconds

        with self.assertRaisesRegex(RuntimeError, '定位抖动'):
            calibrate_movement(observe, tap, lambda _: None)
        self.assertEqual(taps, [(key, .8) for key in 'WSWS'])

    def test_no_movement_aborts_after_bounded_retry(self):
        taps = []

        def tap(key, seconds):
            taps.append((key, seconds))
            return seconds

        with self.assertRaisesRegex(RuntimeError, '定位抖动'):
            navigate((1, 2, 3), lambda: (0, 0, 0), tap, lambda _: None)
        self.assertEqual(taps, [(key, .8) for key in 'WSWS'])

    def test_stationary_measurement_accepts_jitter_and_one_stray_pose(self):
        points = [(offset, 0, 0) for offset in (-.04, .04, 0, -.05, .05, 2, -.05, .05, 0, -.04, .04)]
        measurement = stationary_measurement(points)
        self.assertAlmostEqual(measurement.position[0], 0)
        self.assertAlmostEqual(measurement.jitter, .05)

    def test_stationary_measurement_rejects_sustained_motion(self):
        self.assertIsNone(stationary_measurement([(step * .05, 0, 0) for step in range(11)]))

    def test_unstable_observations_rejected(self):
        self.assertIsNone(stable_center([(0, 0, 0)] * 4 + [(0.2, 0, 0)]))


class CameraCalibrationTests(unittest.TestCase):
    def test_waits_for_new_orbit_then_stops_turning(self):
        def pose(yaw, revision):
            angle = math.radians(yaw)
            return {'camera_right': (math.cos(angle), 0, math.sin(angle)),
                    'orbit_revision': revision, 'position': (0, 0, 0),
                    'rotation_degrees': yaw, 'orbit_error': None, 'distance': 2.0,
                    'calibration_id': 'navigation',
                    'calibration_state': 'complete' if revision == 2 else 'rotating'}

        snapshots = iter([pose(20, 1), pose(40, 1), pose(60, 1), pose(80, 2)])
        counts = []
        statuses = []
        result = calibrate_orbit(pose(0, 1), lambda: next(snapshots), counts.append, lambda _: None,
                                 progress=lambda title, detail: statuses.append((title, detail)))
        self.assertEqual(result['orbit_revision'], 2)
        self.assertEqual(result['rotation_degrees'], 80)
        self.assertEqual(counts, [48, 48, 48, 48])
        self.assertEqual([title for title, _ in statuses][::2],
                         [f'镜头校准  ·  第 {step} 段' for step in range(1, 5)])

    def test_stops_when_game_does_not_turn(self):
        pose = {'camera_right': (1, 0, 0), 'orbit_revision': 0,
                'position': None, 'rotation_degrees': 0, 'orbit_error': None,
                'calibration_id': 'navigation', 'calibration_state': 'rotating'}
        counts = []
        with self.assertRaisesRegex(RuntimeError, 'did not turn'):
            calibrate_orbit(pose, lambda: pose, counts.append, lambda _: None)
        self.assertEqual(counts, [48, 96, 192])

    def test_old_distance_and_revision_do_not_complete_a_new_request(self):
        pose = {'camera_right': (1, 0, 0), 'orbit_revision': 5, 'distance': 2.0,
                'position': (0, 0, 0), 'rotation_degrees': 0, 'orbit_error': None,
                'calibration_id': 'navigation', 'calibration_state': 'rotating'}
        with self.assertRaisesRegex(RuntimeError, 'did not turn'):
            calibrate_orbit(pose, lambda: pose, lambda counts: None, lambda message: None)

    def test_unacknowledged_calibration_does_not_move_camera(self):
        with self.assertRaisesRegex(ValueError, 'acknowledged'):
            calibrate_orbit({}, lambda: None, lambda counts: self.fail('Camera moved'))

    def test_turn_limit_preserves_hloc_ground_failure_reason(self):
        def pose(yaw):
            angle = math.radians(yaw)
            return {'camera_right': (math.cos(angle), 0, math.sin(angle)),
                    'position': None, 'rotation_degrees': yaw,
                    'orbit_error': 'Ground height is unknown',
                    'calibration_id': 'ground', 'calibration_state': 'rotating'}

        snapshots = iter(pose(yaw) for yaw in range(20, 281, 20))
        with self.assertRaisesRegex(RuntimeError, 'Ground height is unknown'):
            calibrate_orbit(pose(0), lambda: next(snapshots), lambda counts: None, lambda message: None)

    def test_replays_horizontal_delta_only_and_checks_each_sample(self):
        segment = [(0, 0, 0), (0.1, 0.25, 0.2), (0.2, 1, 0)]
        emitted = []
        checked = []
        with patch('modules.control.mouse_curve.playback_points', side_effect=lambda _, path: path):
            move_camera_horizontal(-20, [segment], emitted.append, lambda: checked.append(True))
        self.assertEqual(emitted, [-5, -15])
        self.assertEqual(len(checked), 3)

