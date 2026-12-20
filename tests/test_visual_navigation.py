"""Replay camera poses and YOLO events without sending input to a real window."""
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import queue
import tempfile
import unittest

from skyframework.calibration_store import VisualHistory, VisualMotion, VisualPace
from skyframework.navigation import CameraMovement, ForwardHistory, PositionMeasurement, read_destination
from skyframework.visual_navigation import (HANDOFF_RADIUS, Box, approach, associate, correction, movement,
                                            navigation_targets, recover)
from tools.live_navigation import (LocalizationTimeout, ViewCalibration, aim_at_point, finish_visual_navigation,
                                   navigate_forward, project_player, zoom_localized)


def ignore(*args):
    pass


class HandoffTests(unittest.TestCase):
    def test_legacy_default_zoom_and_cloud_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            cloud, path = Path(tmp) / 'cloud', Path(tmp) / 'target.json'
            cloud.write_bytes(b'point')
            item = dict(name='candle', position=[1, 2, 3])
            data = dict(cloud_sha256=hashlib.sha256(b'point').hexdigest(), targets=[item])
            path.write_text(json.dumps(data))
            self.assertEqual(read_destination(path, cloud)[0].condition, 'none')
            item['condition'] = 'zoom'
            path.write_text(json.dumps(data))
            target, _ = read_destination(path, cloud)
            self.assertEqual((target.name, target.condition), ('candle', 'zoom'))
            cloud.write_bytes(b'replaced')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                read_destination(path, cloud)

    def test_cruise_reserves_visual_leg_and_only_learns_measured_movement(self):
        history = ForwardHistory(log=ignore)
        z = 0
        def position():
            return dict(position_measurement=PositionMeasurement((0, 0, z)),
                        camera_right=(1, 0, 0), orbit_up=(0, -1, 0), orbit_revision=1)
        def tap(keys, seconds):
            nonlocal z
            self.assertEqual(keys, 'W')
            z += seconds
            return seconds
        for distance in (5, 1., .1):
            target = (0, 0, z + distance)
            before = z
            navigate_forward(target, CameraMovement(1, 0), position, self.fail, self.fail, self.fail,
                             tap, ignore, ignore, handoff_radius=HANDOFF_RADIUS, history=history)
            if distance <= 1.:
                self.assertEqual(before, z)
            else:
                self.assertTrue(.75 < target[2] - z <= 1.)
        self.assertEqual(len(history.long), 1)
        self.assertFalse(history.short)

    def test_camera_aim_uses_camera_origin_and_player_projection_handles_side(self):
        yaw = pitch = 0
        def turn(counts):
            nonlocal yaw
            yaw += counts * .18
        def tilt(counts):
            nonlocal pitch
            pitch -= counts * .18
        def observe():
            y, p = math.radians(yaw), math.radians(pitch)
            return dict(camera_position=(1, 0, 0), position=(.5, .25, 2), orbit_up=(0, -1, 0),
                        camera_right=(math.cos(y), 0, -math.sin(y)), focal_px=800,
                        direction=(math.sin(y)*math.cos(p), -math.sin(p), math.cos(y)*math.cos(p)))
        self.assertEqual(project_player(observe()), (440, 460))
        aim_at_point((2, 1, 3), observe(), turn, tilt, observe, ignore, ViewCalibration(), ignore)
        self.assertAlmostEqual(yaw, 18.43, delta=3)
        self.assertAlmostEqual(pitch, -17.55, delta=3)


class DetectionTests(unittest.TestCase):
    def test_candle_group_preserves_scale_and_separates_rows_and_depths(self):
        def candle(x, bottom=376, h=16):
            return dict(label='small_red_candle', xyxy=[x-5, bottom-h, x+5, bottom])
        row = [candle(623), candle(627.5, 377, 18), candle(633, 375)]
        others = [candle(625, 390), candle(632, 376, 32), candle(690)]
        detections = row + others
        groups = navigation_targets(detections, 'small_red_candle')
        self.assertEqual(groups, navigation_targets(detections[::-1], 'small_red_candle'))
        self.assertEqual(len(groups), 4)
        anchor, display = groups[0]
        self.assertEqual(anchor, Box(628, 368, 20, 16))
        self.assertEqual(display['xyxy'], [618, 359, 638, 377])
        self.assertEqual(row[0], candle(623))
        self.assertEqual(len(navigation_targets([dict(d, label='door') for d in row], 'door')), 3)

    def test_candle_chain_does_not_merge_distant_ends(self):
        row = [dict(label='small_red_candle', xyxy=[x-5, 360, x+5, 376])
               for x in range(600, 661, 12)]
        groups = navigation_targets(row, 'small_red_candle')
        self.assertEqual(len(groups), 2)
        self.assertEqual([b.x for b, _ in groups], [612, 648])

    def test_angle_boundary_hysteresis_and_wrap(self):
        player = Box(640, 350, 60, 100)
        def direction(angle, active=''):
            r = math.radians(angle)
            target = Box(640+100*math.sin(r), 390-100*math.cos(r), 12, 20)
            return movement(player, target, active)[0]
        for i, key in enumerate(('W', 'WD', 'D', 'SD', 'S', 'SA', 'A', 'WA')):
            self.assertEqual(direction(i*45+22), key)
            self.assertNotEqual(direction(i*45+23), key)
            self.assertEqual(direction(i*45+25, key), key)
            self.assertNotEqual(direction(i*45+28, key), key)
        self.assertEqual(direction(-179, 'S'), 'S')

    def test_safe_area_includes_whole_player_and_target_boxes(self):
        left, right = Box(158, 122, 60, 100), Box(1142, 638, 20, 20)
        self.assertIsNone(correction(left, right, .18, 800))
        self.assertLess(correction(Box(157, 122, 60, 100), right, .18, 800)[1], 0)
        self.assertGreater(correction(left, Box(1143, 638, 20, 20), .18, 800)[1], 0)
        axis, n = correction(Box(158, 121, 60, 100), right, .18, 800)
        self.assertEqual(axis, 'pitch')
        self.assertLess(n, 0)
        axis, n = correction(left, Box(1142, 639, 20, 20), .18, 800)
        self.assertEqual(axis, 'pitch')
        self.assertGreater(n, 0)

    def test_player_hint_and_neighbour_do_not_override_lock(self):
        own = Box(450, 440, 60, 80)
        other = Box(640, 440, 90, 120)
        self.assertEqual(associate([other, own], None, player_hint=(455, 490)), own)
        far = Box(760, 360, 20, 50)
        near = Box(644, 360, 20, 50)
        self.assertEqual(associate([far, near], None), near)
        self.assertEqual(associate([near, far], far), far)
        self.assertIsNone(associate([far], near))

    def test_normalized_distance_and_steering(self):
        for scale in (1, 1.5, 2):
            actor = Box(640, 360, 50*scale, 100*scale)
            for x, y, expected in [(0, -80, 'W'), (0, 100, 'S'), (-120, 40, 'A'), (120, 40, 'D'),
                                   (-140, -20, 'WA'), (140, -20, 'WD'), (-140, 100, 'SA'), (140, 100, 'SD')]:
                target = Box(640+x*scale, 360+y*scale, 10*scale, 20*scale)
                key, seconds, gap = movement(actor, target)
                self.assertEqual(key, expected)
                self.assertAlmostEqual(gap, math.hypot(x, 40-y)/100)
            self.assertLess(movement(actor, Box(640, 360+20*scale, 10*scale, 20*scale))[1], seconds)


ACTOR = dict(label='player', xyxy=[610, 410, 670, 490])
CANDLE = dict(label='candle', xyxy=[632, 348, 648, 372])
PAIR = [ACTOR, CANDLE]
PROMPT = [dict(label='Interaction', xyxy=[720, 300, 780, 360])]


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.inputs = []
        self.script = []
        self.sequence = 0

    def get(self, timeout):
        if not self.script or self.now + timeout < self.script[0][0] - 1e-8:
            self.now += timeout
            raise queue.Empty
        self.now, result, *meta = self.script.pop(0)
        if result == 'exit':
            return dict(event='exited')
        self.sequence += 1
        seq, stamp = meta or (self.sequence, self.now)
        return dict(event='result', sequence=seq, timestamp=stamp, result=result)

    @contextmanager
    def hold(self, keys):
        self.inputs.append((keys, self.now))
        try:
            yield
        finally:
            self.inputs.append(('release', self.now))

    def follow(self, check=ignore, history=None, name='candle', **options):
        turn = options.pop('turn', lambda n: self.inputs.append(('yaw', n)))
        return approach(name, self, self.hold, turn, lambda n: self.inputs.append(('pitch', n)),
                        check, ignore,
                        history=history, log=ignore, clock=lambda: self.now, **options)

    def test_group_lock_reappears_after_two_frames_and_clears_on_exit(self):
        candles = [dict(label='small_red_candle', xyxy=[x-5, 361, x+5, 375], score=score)
                   for x, score in [(623, .7), (627.5, .9), (633, .8), (880, .95)]]
        scene = [ACTOR] + candles
        snapshots = []
        self.script = [(.1, scene), (.2, scene), (.3, [ACTOR, candles[-1]]),
                       (.4, scene), (.5, scene), (.6, 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow(name='small_red_candle', on_overlay=snapshots.append)
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('W', .5), ('release', .6)])
        self.assertIsNone(snapshots.pop())
        locked = [[d for d in frame['overlay'] if d.get('locked')] for frame in snapshots]
        expected = dict(candles[1], xyxy=[618, 361, 638, 375], locked=True)
        self.assertEqual(locked, [[], [expected], [], [], [expected]])
        self.assertEqual(len(snapshots[1]['overlay']), 3)
        self.assertEqual(snapshots[1]['sequence'], 2)
        self.assertEqual(snapshots[1]['result'], scene)
        self.assertFalse(any('locked' in d for d in scene))

    def test_cancel_clears_lock_on_single_target(self):
        snapshots = []
        self.script = [(.1, PAIR), (.2, PAIR)]
        def check():
            if self.now >= .25:
                raise InterruptedError()
        with self.assertRaises(InterruptedError):
            self.follow(check, on_overlay=snapshots.append)
        self.assertEqual(snapshots[-2]['overlay'], [ACTOR, dict(CANDLE, locked=True)])
        self.assertIsNone(snapshots[-1])

    def test_learns_once_per_visit_then_brakes_earlier_after_restart(self):
        # At 10 FPS: enters the near zone after .2s, then coasts to contact.
        near = [dict(label='player', xyxy=[610, 370, 670, 450]), CANDLE]
        contact = [dict(label='player', xyxy=[610, 362, 670, 442]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            for n in range(3):
                self.assertIsNone(history.estimate('candle').contact)
                self.now = 0
                self.script = [(.1, PAIR), (.2, PAIR), (.3, PAIR), (.4, near),
                               (.5, contact + PROMPT), (.6, contact + PROMPT)]
                self.follow(history=history)
                self.assertEqual(len(history.visits['candle']), n+1)
            restored = VisualHistory(Path(tmp), ignore)
            self.assertIsNone(restored.estimate('other').contact)
            pace = restored.estimate('candle')
            self.assertAlmostEqual(pace.contact, 70/80)
            vx, vy, count = restored.motion('candle', 'W').total
            self.assertEqual((vx, count), (0, 3))
            self.assertAlmostEqual(vy, .6/.2)
            motion = restored.motion('candle', 'W')
            self.assertAlmostEqual(motion.held[1], .5/.2)
            self.assertAlmostEqual(motion.after_release[1], .1)
            row = restored.visits['candle'][0]
            self.assertEqual((row['foot_px'], row['player_height'], row['dx_px']), (70, 80, 0))
            self.assertNotIn('moves', row)
            self.assertEqual(restored.moves['candle'][0]['keys'], 'W')
            self.now = 0
            self.inputs.clear()
            self.script = [(.1, near), (.2, near), (.3, 'exit')]
            with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                self.follow(history=restored)
            self.assertLess(self.inputs[-1][1] - .2, .1)
            self.assertEqual(len(restored.visits['candle']), 3)

    def test_occlusion_stale_feed_and_false_prompt_do_not_teach(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            for script in [[(.1, PAIR), (.2, PAIR), (.3, PROMPT), (.4, PROMPT)],
                            [(.1, PAIR), (.2, PAIR), (.3, PAIR + PROMPT), (.4, 'exit')],
                            [(.1, PAIR), (.2, PAIR), (.3, PAIR + PROMPT), (.4, PAIR + PROMPT, 3, .3)]]:
                self.now = self.sequence = 0
                self.script = script
                try:
                    self.follow(history=history)
                except RuntimeError as exc:
                    self.assertIn('YOLO', str(exc))
                self.assertFalse(history.path.exists())
                self.assertFalse(history.visits)
                self.assertFalse(history.moves)

    def test_contact_without_any_movement(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, PAIR + PROMPT), (.2, PAIR + PROMPT)]
            self.assertEqual(self.follow(history=history), [])
            self.assertEqual(VisualHistory(Path(tmp), ignore).estimate('candle').count, 1)
            self.assertFalse(history.moves_path.exists())

    def test_every_settled_step_saved_before_failure_and_used_on_next_step(self):
        def pair(px):
            return [dict(label='player', xyxy=[610, 292+px, 670, 372+px]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            # 75ms W. Wait through inertia at .3, settle at .4/.5, repeat, then lose lock.
            self.script = [(.1, pair(30)), (.2, pair(30)), (.3, pair(27)), (.4, pair(22)),
                           (.5, pair(22)), (.6, pair(19)), (.7, pair(14)), (.8, pair(14)),
                           (.9, [CANDLE]), (1., [CANDLE])]
            def check():
                if .51 < self.now < .53:
                    self.assertEqual(len(VisualHistory(Path(tmp), ignore).moves['candle']), 1)
            with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                self.follow(check=check, history=history)
            restored = VisualHistory(Path(tmp), ignore)
            self.assertFalse(restored.path.exists())
            self.assertEqual(len(restored.moves['candle']), 2)
            first, second = restored.moves['candle']
            self.assertAlmostEqual(first['after']['ahead'], 22/80)
            self.assertLess(first['held'], .1)
            self.assertAlmostEqual(second['held'], first['held'])
            self.assertIsNone(restored.estimate('candle').contact)
            self.assertIsNone(restored.motion('candle', 'A'))
            self.assertIsNone(restored.motion('door', 'W'))

    def test_cancel_next_step_keeps_completed_motion(self):
        near = [dict(label='player', xyxy=[610, 320, 670, 400]), CANDLE]
        closer = [dict(label='player', xyxy=[610, 308, 670, 388]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, near), (.2, near), (.3, closer), (.4, closer)]
            def cancel():
                if self.now >= .42:
                    raise InterruptedError()
            with self.assertRaises(InterruptedError):
                self.follow(check=cancel, history=history)
            self.assertEqual(len(VisualHistory(Path(tmp), ignore).moves['candle']), 1)
            self.assertEqual(self.inputs[-1][0], 'release')

    def test_no_training_without_two_fresh_endpoint_frames(self):
        begin = [dict(label='player', xyxy=[610, 320, 670, 400]), CANDLE]
        end = [dict(label='player', xyxy=[610, 310, 670, 390]), CANDLE]
        zoom = [dict(label='player', xyxy=[610, 340, 670, 390]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            for invalid in ([CANDLE], zoom, None):
                self.now = 0
                self.script = [(.1, begin), (.2, begin), (.3, end)]
                if invalid:
                    self.script.append((.4, invalid))
                self.script.extend([(.7, end), (.75, 'exit')])
                with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                    self.follow(history=history)
                self.assertFalse(history.moves_path.exists())

    def test_tap_sized_jitter_does_not_teach_a_speed(self):
        begin = [dict(label='player', xyxy=[610, 320, 670, 400]), CANDLE]
        jitter = [dict(label='player', xyxy=[610, 317, 670, 397]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, begin), (.2, begin), (.3, begin), (.4, jitter), (.5, begin),
                           (.6, jitter), (.7, begin), (.8, jitter), (.9, begin), (1., 'exit')]
            with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                self.follow(history=history)
            self.assertFalse(history.moves_path.exists())

    def test_delayed_prompt_records_first_contact_and_settled_movement_separately(self):
        prompt = [dict(label='player', xyxy=[610, 370, 670, 450]), CANDLE] + PROMPT
        stopped = [dict(label='player', xyxy=[610, 354, 670, 434]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, PAIR), (.2, PAIR), (.35, prompt, 3, .3),
                           (.45, prompt, 4, .4), (.55, stopped, 5, .5), (.65, stopped, 6, .6)]
            self.follow(history=history)
            self.assertEqual(self.inputs, [('W', .2), ('release', .35)])
            self.assertAlmostEqual(history.visits['candle'][0]['gap'], 78/80)
            self.assertAlmostEqual(history.moves['candle'][0]['after']['ahead'], 62/80)

    def test_persistent_138px_offset_does_not_repeat_120ms_taps(self):
        pair = [dict(label='player', xyxy=[822, 394, 882, 500]),
                dict(label='candle', xyxy=[767, 382, 781, 408])]
        self.script = [(i/10, pair) for i in range(1, 7)] + [(.7, PROMPT), (.8, PROMPT)]
        actions = self.follow()
        self.assertEqual([k for k, _ in actions], ['WA'])
        self.assertAlmostEqual(actions[0][1], .45, delta=.011)

    def test_short_loss_and_76px_outlier_recover_settled_endpoint(self):
        def pair(x, h):
            return [dict(label='player', xyxy=[x-30, 450-h, x+30, 450]),
                    dict(label='candle', xyxy=[604, 419, 622, 445])]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, pair(853, 102.5)), (.2, pair(853, 102.5)), (.3, pair(850, 102)),
                           (.4, pair(842, 76)), (.5, pair(830, 98)), (.6, pair(809, 92)),
                           (.7, pair(794, 76)), (.8, []), (.9, pair(781, 101)),
                           (1., pair(776, 101)), (1.1, pair(775, 101)), (1.15, 'exit')]
            with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                self.follow(history=history)
            self.assertEqual(self.inputs[0][0], 'A')
            row, = history.moves['candle']
            self.assertNotIn('observed', row)
            self.assertEqual(row['after']['player_height'], 101)
            self.assertEqual([s['player_height'] for s in row['samples']], [102, 98, 92, 101, 101])
            self.assertAlmostEqual(row['samples'][0]['t'], .1)
            self.assertAlmostEqual(row['samples'][-1]['t'], .9)

    def test_last_session_wa_partial_uses_capture_times_and_lower_weight(self):
        def pair(px, py, h, tx, ty):
            return [dict(label='player', xyxy=[px-30, py-h/2, px+30, py+h/2]),
                    dict(label='candle', xyxy=[tx-7, ty-13, tx+7, ty+13])]
        start = pair(825, 441, 100.5, 696, 406)
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, start), (.2, start), (.3, pair(832, 442, 102, 699, 407)),
                           (.4, pair(834, 442, 99.5, 705, 408)), (.5, pair(820, 439, 94.5, 716, 410)),
                           (.63, pair(805, 433, 91.5, 731, 414), 6, .6)]
            self.script += [(i/10, []) for i in range(7, 42)]
            with self.assertRaisesRegex(RuntimeError, '无法持续锁定'):
                self.follow(history=history)
            self.assertEqual([key for key, _ in self.inputs], ['WA', 'release', 'yaw', 'yaw'])
            restored = VisualHistory(Path(tmp), ignore)
            row, = restored.moves['candle']
            self.assertAlmostEqual(row['observed'], .4)
            self.assertAlmostEqual(row['held'], .43)  # first frame inside one height
            self.assertEqual(len(row['samples']), 4)
            motion = restored.motion('candle', 'WA')
            self.assertIsNone(motion.after_release)
            vx, vy, weight = motion.held
            self.assertAlmostEqual(vx, (-129/100.5 + 74/91.5)/.4)
            self.assertGreater(vy, 0)
            self.assertEqual(weight, .25)
            self.assertFalse(restored.path.exists())
            pace = restored.estimate('candle')
            self.assertEqual(pace.duration(.3, .075, motion, (-.24, .18)), .075)
            actor = Box(640, 350, 60, 100)
            restored.record_move('candle', 'WA', .2, (actor, Box(540, 310, 20, 20)),
                                 (actor, Box(580, 330, 20, 20)))
            mixed = VisualHistory(Path(tmp), ignore).motion('candle', 'WA')
            self.assertEqual(mixed.held, motion.held)
            vx, vy, weight = mixed.total
            self.assertAlmostEqual(vx, -2.)
            self.assertAlmostEqual(vy, 1.)
            self.assertEqual(weight, 1.)

    def test_single_jump_before_loss_is_not_enough_to_learn(self):
        end = [dict(label='player', xyxy=[610, 370, 670, 450]), CANDLE]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            self.script = [(.1, PAIR), (.2, PAIR), (.3, PAIR), (.4, PAIR), (.5, end),
                           (.6, []), (.7, 'exit')]
            with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                self.follow(history=history)
            self.assertFalse(history.moves_path.exists())

    def test_search_before_lock_then_choose_nearest_center(self):
        pair = PAIR + [dict(label='candle', xyxy=[872, 348, 888, 372])]
        self.script = [(i/10, [ACTOR]) for i in range(1, 6)] + [(.6, pair), (.7, pair),
                       (.8, PROMPT), (.9, PROMPT)]
        actions = self.follow()
        self.assertEqual([k for k, _ in actions], ['yaw', 'W'])

    def test_turn_towards_lost_target_ignore_inflight_frames_and_confirm_twice(self):
        left = [ACTOR, dict(label='candle', xyxy=[432, 348, 448, 372])]
        recovered = [ACTOR, dict(label='candle', xyxy=[478, 348, 494, 372])]
        def turn(counts):
            self.assertEqual(self.inputs[-1], ('release', .3))
            self.assertAlmostEqual(self.now, .7)
            self.inputs.append(('yaw', counts))
            self.now += .15
        self.script = [(.1, left), (.2, left)] + [(i/10, [ACTOR]) for i in range(3, 8)]
        self.script += [(.9, recovered, 8, .8), (1., recovered), (1.1, recovered),
                        (1.2, PROMPT), (1.3, PROMPT)]
        actions = self.follow(turn=turn)
        self.assertEqual(self.inputs, [('WA', .2), ('release', .3), ('yaw', -167),
                                       ('WA', 1.1), ('release', 1.2)])
        self.assertEqual([k for k, _ in actions], ['WA', 'yaw', 'WA'])

    def test_search_tracks_neighbour_motion_when_only_other_candles_remain(self):
        def candle(x):
            return dict(label='candle', xyxy=[x-8, 348, x+8, 372])
        start = PAIR + [candle(700), candle(950), candle(1100)]
        others = [ACTOR] + start[2:]
        shifted = [ACTOR, candle(645), candle(895), candle(1045)]
        self.script = [(.1, start), (.2, start)] + [(i/10, others) for i in range(3, 8)]
        self.script += [(.8, shifted), (.9, shifted), (1., shifted + [candle(585)]),
                        (1.1, shifted + [candle(585)]), (1.2, PROMPT), (1.3, PROMPT)]
        self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('yaw', -167),
                                       ('WA', 1.1), ('release', 1.2)])

    def test_wide_search_relocks_after_target_and_player_shift(self):
        recovered = [dict(label='player', xyxy=[740, 410, 800, 490]),
                     dict(label='candle', xyxy=[832, 348, 848, 372])]
        self.script = [(.1, PAIR), (.2, PAIR)] + [(i/10, [ACTOR]) for i in range(3, 8)]
        self.script += [(.8, recovered), (.9, recovered), (1., PROMPT), (1.1, PROMPT)]
        actions = self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('yaw', -167),
                                       ('WD', .9), ('release', 1.)])
        self.assertEqual(actions[1], ('yaw', -167))

    def test_wide_pan_matches_neighbours_past_their_old_positions(self):
        def candle(x):
            return dict(label='candle', xyxy=[x-8, 348, x+8, 372])
        others = [ACTOR, candle(560), candle(440), candle(280)]
        start = others + [CANDLE]
        shifted = [ACTOR, candle(780), candle(660), candle(500)]
        self.script = [(.1, start), (.2, start)] + [(i/10, others) for i in range(3, 8)]
        self.script += [(.8, shifted), (.9, shifted), (1., shifted + [candle(860)]),
                        (1.1, shifted + [candle(860)]), (1.2, PROMPT), (1.3, PROMPT)]
        self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('yaw', -167),
                                       ('WD', 1.1), ('release', 1.2)])

    def test_search_sweeps_straight_to_right_and_relocks_from_original_view(self):
        rate = ViewCalibration(.185, .19).rate()
        right = [ACTOR, dict(label='candle', xyxy=[182, 348, 198, 372])]
        def turn(counts):
            self.inputs.append(('yaw', counts))
            self.now += .2
        self.script = [(.1, PAIR), (.2, PAIR)] + [(i/10, [ACTOR]) for i in range(3, 8)]
        self.script += [(1., [ACTOR]), (1.2, [ACTOR]), (1.3, [ACTOR]),
                        (1.51, PAIR, 11, 1.4), (1.6, right), (1.7, right),
                        (1.8, PROMPT), (1.9, PROMPT)]
        actions = self.follow(turn=turn, rate=rate)
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('yaw', -160),
                                       ('yaw', 320), ('A', 1.7), ('release', 1.8)])
        self.assertEqual(actions[1:3], [('yaw', -160), ('yaw', 320)])

    def test_left_then_right_before_initial_lock_with_inverted_mouse(self):
        self.script = [(i/10, [ACTOR]) for i in range(1, 10)]
        self.script += [(1., PAIR), (1.1, PAIR), (1.2, PROMPT), (1.3, PROMPT)]
        actions = self.follow(rate=-.2)
        self.assertEqual(actions[:2], [('yaw', 150), ('yaw', -300)])
        self.assertEqual(actions[2][0], 'W')

    def test_right_view_uses_original_player_anchor_when_left_view_loses_target(self):
        left_player = dict(label='player', xyxy=[760, 410, 820, 490])
        right_player = dict(label='player', xyxy=[460, 410, 520, 490])
        right = [right_player, dict(label='candle', xyxy=[332, 348, 348, 372])]
        self.script = [(.1, PAIR), (.2, PAIR)] + [(i/10, [ACTOR]) for i in range(3, 8)]
        self.script += [(i/10, [left_player]) for i in range(8, 12)]
        self.script += [(1.2, right), (1.3, right), (1.4, PROMPT), (1.5, PROMPT)]
        actions = self.follow()
        self.assertEqual([key for key, _ in actions], ['W', 'yaw', 'yaw', 'WA'])

    def test_search_is_bounded_and_does_not_extend_original_lock_timeout(self):
        self.script = [(.1, PAIR), (.2, PAIR)] + [(i/10, [ACTOR]) for i in range(3, 40)]
        with self.assertRaisesRegex(RuntimeError, '无法持续锁定'):
            self.follow()
        self.assertEqual(self.inputs[2:], [('yaw', -167), ('yaw', 334)])
        self.assertLess(self.now, 3.25)

    def test_single_neighbour_sliding_into_old_target_location_cannot_take_lock(self):
        neighbour = dict(label='candle', xyxy=[692, 348, 708, 372])
        self.script = [(.1, PAIR + [neighbour]), (.2, PAIR + [neighbour])]
        self.script += [(i/10, [ACTOR, neighbour]) for i in range(3, 8)]
        self.script += [(.8, PAIR), (.9, PAIR), (1., 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('yaw', -167)])

    def test_top_edge_loss_uses_pitch_and_waits_for_new_frames(self):
        top = [ACTOR, dict(label='candle', xyxy=[632, 30, 648, 54])]
        self.script = [(.1, top), (.2, top)] + [(i/10, [ACTOR]) for i in range(3, 8)]
        with self.assertRaisesRegex(RuntimeError, '未返回新画面'):
            self.follow()
        self.assertEqual(self.inputs[0][0], 'pitch')  # Normal boundary correction.
        self.assertEqual(self.inputs[1:], [('pitch', -48)])

    def test_no_search_without_new_frames_or_when_only_player_is_missing(self):
        self.script = [(.1, PAIR), (.2, PAIR)] + [(i/10, [CANDLE]) for i in range(3, 12)]
        with self.assertRaisesRegex(RuntimeError, '未返回新画面'):
            self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3)])

    def test_uncertain_visible_candidates_do_not_trigger_camera_search(self):
        left = dict(label='candle', xyxy=[592, 348, 608, 372])
        right = dict(label='candle', xyxy=[672, 348, 688, 372])
        self.script = [(.1, PAIR), (.2, [ACTOR])]
        self.script += [(i/10, [ACTOR, left, right]) for i in range(3, 10)] + [(1., 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertFalse(self.inputs)

    def test_relock_follows_recent_target_motion_past_static_radius(self):
        def pair(x):
            return [ACTOR, dict(label='candle', xyxy=[x-8, 348, x+8, 372])]
        self.script = [(.1, pair(610)), (.2, pair(640)), (.3, [ACTOR]), (.4, pair(760)),
                       (.5, pair(780)), (.6, 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('WD', .5), ('release', .6)])

    def test_learned_rate_cannot_extend_a_short_step_and_prompt_still_interrupts(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            actor = Box(640, 348, 60, 80)
            target = Box(640, 360, 16, 24)
            for _ in range(3):
                history.record_contact('candle', actor, target)
                history.record_move('candle', 'W', .4, (Box(640, 380, 60, 80), target), (actor, target))
            pair = [dict(label='player', xyxy=[610, 340, 670, 420]), CANDLE]
            self.script = [(.1, pair), (.2, pair), (.3, pair), (.4, pair), (.5, PROMPT), (.6, PROMPT)]
            actions = self.follow(history=history)
            self.assertAlmostEqual(actions[0][1], .16)
            self.assertEqual(len(actions), 1)
            self.now = 0
            self.script = [(.1, pair), (.2, pair), (.3, PROMPT), (.4, PROMPT)]
            self.assertAlmostEqual(self.follow(history=history)[0][1], .1)
            self.assertEqual(self.inputs[-1], ('release', .3))
            self.assertEqual(len(history.visits['candle']), 3)

    def test_holds_across_frames_and_stops_on_first_prompt_even_when_occluded(self):
        self.script = [(.1, PAIR), (.2, PAIR), (.3, PAIR), (.4, PROMPT), (.5, PROMPT)]
        actions = self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .4)])
        self.assertEqual(actions, [('W', .2)])
        self.assertFalse(self.script)

    def test_repeated_and_stale_frames_cannot_confirm_interaction(self):
        self.script = [(.1, PAIR), (.2, PAIR), (.3, PROMPT), (.4, PROMPT, 3, .4),
                       (.8, PROMPT, 5, .31), (.9, 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertEqual(self.inputs[-1], ('release', .3))

    def test_auto_f_once_after_release_and_settling_even_with_persistent_prompt(self):
        stopped = [dict(label='player', xyxy=[610, 370, 670, 450]), CANDLE]
        self.script = [(.1, PAIR), (.2, PAIR), (.3, PAIR + PROMPT), (.4, stopped + PROMPT),
                       (.5, stopped + PROMPT), (.6, stopped + PROMPT)]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            def tap(key, seconds):
                self.assertEqual(len(history.moves['candle']), 1)
                self.inputs.append((key, seconds))
                return seconds
            actions = self.follow(history=history)
            finish_visual_navigation('none', actions, tap, self.fail, self.fail, ignore,
                                     self.fail, self.fail, log=ignore)
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('F', .075)])
        self.assertEqual([k for k, _ in actions], ['W'])

    def test_auto_f_without_movement_before_zoom_check(self):
        self.script = [(.1, PAIR + PROMPT), (.2, PAIR + PROMPT)]
        def tap(key, seconds):
            self.inputs.append(key)
            return seconds
        def observe(**kwargs):
            self.inputs.append('camera')
        def refresh(orbit, timeout):
            self.inputs.append('player')
            return dict(position=(1, 2, 3))
        finish_visual_navigation('zoom', self.follow(), tap, self.fail, self.fail, ignore,
                                 observe, refresh, log=ignore)
        self.assertEqual(self.inputs, ['F', 'camera', 'player'])

    def test_cancel_or_focus_loss_during_auto_f_stops_before_recovery(self):
        for error in (InterruptedError, RuntimeError):
            def tap(key, seconds):
                self.assertEqual(key, 'F')
                with self.hold(key):
                    raise error('stop')
            with self.assertRaisesRegex(error, 'stop'):
                finish_visual_navigation('zoom', [('W', .2)], tap, self.fail, self.fail, ignore,
                                         self.fail, self.fail, log=ignore)
            self.assertEqual(self.inputs[-1][0], 'release')

    def test_lost_target_stops_and_requires_fresh_pair_before_resuming(self):
        self.script = [(.1, PAIR), (.2, PAIR), (.3, [ACTOR]), (.4, PAIR), (.5, PAIR), (.6, 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('W', .5), ('release', .6)])

    def test_expanded_relock_requires_two_fresh_matches_and_does_not_learn_jump(self):
        shifted = [ACTOR, dict(label='candle', xyxy=[742, 348, 758, 372])]
        self.script = [(.1, PAIR), (.2, PAIR), (.3, [ACTOR]), (.4, [ACTOR]),
                       (.5, shifted), (.6, shifted), (.65, shifted, 6, .6), (.7, shifted), (.8, 'exit')]
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            with self.assertRaisesRegex(RuntimeError, 'YOLO'):
                self.follow(history=history)
            self.assertFalse(history.moves)
        self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('WD', .7), ('release', .8)])

    def test_ambiguous_relock_or_known_neighbour_never_restarts_movement(self):
        left = dict(label='candle', xyxy=[592, 348, 608, 372])
        right = dict(label='candle', xyxy=[672, 348, 688, 372])
        for start, other in [(PAIR, [left, right]), (PAIR + [right], [right])]:
            self.inputs.clear()
            self.now = 0.
            self.script = [(.1, start), (.2, start), (.3, [ACTOR])]
            self.script += [(i/10, [ACTOR] + other) for i in range(4, 36)]
            with self.assertRaisesRegex(RuntimeError, '无法持续锁定'):
                self.follow()
            self.assertEqual(self.inputs, [('W', .2), ('release', .3), ('yaw', -167), ('yaw', 334)])

    def test_reversal_after_crossing_is_a_single_short_tap(self):
        def pair(dx):
            return [ACTOR, dict(label='candle', xyxy=[632+dx, 426, 648+dx, 450])]
        self.script = [(.1, pair(30)), (.2, pair(30)), (.3, pair(-30)), (.4, pair(-30)),
                       (.5, PROMPT), (.6, PROMPT)]
        actions = self.follow()
        self.assertEqual([k for k, _ in actions], ['WD', 'WA'])
        self.assertAlmostEqual(actions[0][1], .1)
        self.assertAlmostEqual(actions[1][1], .075, delta=.01)

    def test_cancellation_releases_keys(self):
        self.script = [(.1, PAIR), (.2, PAIR)]
        def check():
            if self.now >= .25:
                raise InterruptedError()
        with self.assertRaises(InterruptedError):
            self.follow(check)
        self.assertEqual([a for a, _ in self.inputs], ['W', 'release'])

    def test_stale_feed_releases_before_timeout(self):
        self.script = [(.1, PAIR), (.2, PAIR)]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertLessEqual(self.inputs[-1][1], .57)

    def test_persistent_small_camera_error_does_not_interrupt_a_long_stride(self):
        # Reproduce the shoulder offset and small pitch error in the 15:23 session.
        pair = [dict(label='player', xyxy=[815, 395, 893, 501]),
                dict(label='candle', xyxy=[662, 371, 679, 405])]
        self.script = [(i / 10, pair) for i in range(1, 7)] + [(.7, PROMPT), (.8, PROMPT)]
        actions = self.follow()
        self.assertEqual([a for a, _ in actions], ['WA'])
        self.assertAlmostEqual(actions[-1][1], .45, delta=.011)
        self.assertLess(self.inputs[-1][1], .7)

    def test_large_drift_within_safe_area_never_turns(self):
        off = [ACTOR, dict(label='candle', xyxy=[717, 348, 733, 372])]
        self.script = [(.1, PAIR), (.2, PAIR), (.3, off), (.4, 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertEqual([k for k, _ in self.inputs], ['W', 'release'])

    def test_boundary_releases_keys_before_turn(self):
        start = [ACTOR, dict(label='candle', xyxy=[1082, 348, 1098, 372])]
        off = [ACTOR, dict(label='candle', xyxy=[1152, 348, 1168, 372])]
        self.script = [(.1, start), (.2, start), (.3, off), (.4, 'exit')]
        with self.assertRaisesRegex(RuntimeError, 'YOLO'):
            self.follow()
        self.assertEqual([k for k, _ in self.inputs], ['D', 'release', 'yaw'])

    def test_aim_before_pressing_and_record_real_duration(self):
        off = [ACTOR, dict(label='candle', xyxy=[1152, 348, 1168, 372])]
        safe = [ACTOR, dict(label='candle', xyxy=[1082, 348, 1098, 372])]
        self.script = [(.1, off), (.2, off), (.3, safe), (.4, PROMPT), (.5, PROMPT)]
        actions = self.follow()
        self.assertEqual([a for a, _ in actions], ['yaw', 'D'])
        self.assertGreater(actions[0][1], 0)
        self.assertAlmostEqual(actions[1][1], .1)


class HistoryTests(unittest.TestCase):
    def test_interpolated_release_is_not_counted_twice_after_reload(self):
        def pair(x):
            return Box(640, 350, 60, 100), Box(640+x, 390, 16, 20)
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            for _ in range(3):
                history.record_move('candle', 'D', .2, pair(150), pair(70),
                                    samples=[(.15, pair(120)), (.25, pair(100)), (.4, pair(70))])
            restored = VisualHistory(Path(tmp), ignore)
            model = restored.motion('candle', 'D')
            self.assertAlmostEqual(model.held[0], 2.)
            self.assertAlmostEqual(model.after_release[0], .4)
            self.assertAlmostEqual(model.total[0], 4.)
            pace = restored.estimate('candle')
            self.assertAlmostEqual(pace.duration(1.25, .45, model, (1.25, 0)), .3)
            self.assertAlmostEqual(pace.duration(.5, .16, model, (.5, 0)), .1)

    def test_partial_coast_needs_progress_and_missing_coast_is_not_zero(self):
        def pair(x):
            return Box(640, 350, 60, 100), Box(640+x, 390, 16, 20)
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            for post in [[], [(.75, pair(-258))], [(.75, pair(-258)), (.86, pair(-320))],
                         [(.75, pair(-258)), (.86, pair(-227)), (.953, pair(-211))]]:
                history.record_move('candle', 'A', .453, pair(-389), pair(-340), observed=.438,
                                    samples=[(.25, pair(-371)), (.438, pair(-340))] + post)
            model = VisualHistory(Path(tmp), ignore).motion('candle', 'A')
            self.assertEqual(model.held[2], 1.)
            self.assertIsNone(model.total)
            self.assertAlmostEqual(model.after_release[0], -1.29)
            self.assertEqual(model.after_release[2], .25)

    def test_all_motion_after_release_and_in_flight_prediction(self):
        model = VisualMotion(held=(0., 0., 3), after_release=(.8, 0., 3), reference_hold=.2)
        pace = VisualPace(0)
        initial = pace.duration(.6, .16, model, (.6, 0))
        self.assertAlmostEqual(initial, .12)
        self.assertAlmostEqual(pace.duration(.6, .16, model, (.6, 0), elapsed=.04), initial - .04)

    def test_large_boundary_gap_only_teaches_total_and_sideways_drift_is_downweighted(self):
        def pair(x, y):
            return Box(640, 350, 60, 100), Box(640+x, 390-y, 16, 20)
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            history.record_move('candle', 'W', .2, pair(23, 83), pair(87, 63),
                                samples=[(.03, pair(24, 83)), (.47, pair(86, 64)), (.57, pair(87, 63))])
            motion = history.motion('candle', 'W')
            self.assertIsNone(motion.held)
            self.assertIsNone(motion.after_release)
            self.assertEqual(motion.total[2], .25)

    def test_near_diagonal_axis_limit_and_last_session_caps(self):
        pace = VisualPace(0)
        for dx, dy, speed in [(-.351, .49, (-.787, 1.025, 1)), (.482, .455, (1.45, .168, 3.25)),
                              (-.305, .503, (-2.17, .587, 2)), (.37, .78, (1.05, .168, 2.25))]:
            gap = math.hypot(dx, dy)
            self.assertLessEqual(pace.duration(gap, .45, VisualMotion(total=speed), (dx, dy)), .16)
        self.assertAlmostEqual(pace.duration(.8, .16, VisualMotion(total=(2., 2., 3)),
                                             (.3, math.sqrt(.55))), .12)
        self.assertEqual(pace.duration(.3, .075, VisualMotion(total=(.1, 0, 3)), (.3, 0)), .075)

    def test_directional_velocities_survive_restart_and_overshoot(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = VisualHistory(Path(tmp), ignore)
            actor = Box(640, 350, 60, 100)
            for keys in ('W', 'S', 'A', 'D', 'WA', 'WD', 'SA', 'SD'):
                x = ('D' in keys) - ('A' in keys)
                y = ('W' in keys) - ('S' in keys)
                before = (actor, Box(640+8*x, 390-5*y, 16, 20))
                after = (actor, Box(640-12*x, 390+7*y, 16, 20))
                history.record_move('candle', keys, .1, before, after)
                history.record_move('candle', keys, .1, after, before)  # reversed
                history.record_move('candle', keys, .1, before, before)  # no movement
            restored = VisualHistory(Path(tmp), ignore)
            self.assertFalse(restored.path.exists())
            self.assertEqual(len(restored.moves['candle']), 8)
            for key in history.KEYS:
                vx, vy, count = restored.motion('candle', key).total
                self.assertEqual(count, 1)
                self.assertAlmostEqual(vx, 2 * (('D' in key) - ('A' in key)))
                self.assertAlmostEqual(vy, 1.2 * (('W' in key) - ('S' in key)))
            pace = restored.estimate('candle')
            predicted = pace.duration(.5, .16, restored.motion('candle', 'D'), (.5, 0))
            self.assertAlmostEqual(predicted, .16)

    def test_motion_limits_are_per_key_and_legacy_contacts_stay_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            legacy = dict(player_height=100, target_width=20, target_height=30,
                          foot_px=50, dx_px=10, gap=.5,
                          moves=[dict(keys='D', held=.2, before=1.5, after=.5)])
            original = json.dumps(dict(version=1, classes=dict(candle=[legacy])))
            (directory / 'visual.json').write_text(original)
            before = dict(dx=.8, ahead=.5, player_height=80, target_height=20)
            row = dict(keys='D', held=.2, before=before, after=dict(before, dx=.6))
            left = dict(row, keys='A', after=dict(before, dx=1.))
            rows = [left] + [row]*34 + [None, {}, dict(row, held=True), dict(row, held=0),
                    dict(row, after=dict(before, dx=float('nan'))), dict(row, keys='bad')]
            (directory / 'visual_moves.json').write_text(json.dumps(dict(version=1, classes=dict(candle=rows))))
            history = VisualHistory(directory, ignore)
            self.assertEqual(history.motion('candle', 'D').total[2], 32)
            self.assertAlmostEqual(history.motion('candle', 'D').total[0], 1.)
            self.assertEqual(history.motion('candle', 'A').total[2], 1)
            self.assertEqual(history.visits['candle'], [legacy])
            actor = Box(640, 350, 60, 100)
            history.record_move('candle', 'W', .2, (actor, Box(640, 345, 16, 20)),
                                (actor, Box(640, 355, 16, 20)))
            self.assertEqual(history.path.read_text(), original)

    def test_class_limits_invalid_rows_and_outlier(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'visual.json'
            def row(gap):
                return dict(player_height=100, target_width=20, target_height=30,
                            foot_px=gap*100, dx_px=1, gap=gap, moves=[])
            path.write_text(json.dumps(dict(version=1, classes=dict(
                candle=[row(.6)]*34 + [row(3), None, {'gap': 2}, dict(row(.4), moves=[{}])],
                door=[row(.4), row(.5), row(2)]))))
            history = VisualHistory(Path(tmp), ignore)
            self.assertEqual(len(history.visits['candle']), 32)
            self.assertAlmostEqual(history.estimate('candle').contact, .6)
            self.assertIsNone(history.estimate('door').contact)
            self.assertEqual(history.estimate('candle').duration(.65, .16), .075)
            self.assertEqual(history.estimate('door').duration(.65, .16), .16)


class ReversalTests(unittest.TestCase):
    def test_last_zoom_sequence_finishes_with_global_fix_even_without_camera_track(self):
        done = []
        def observe(**kwargs):
            raise LocalizationTimeout('no camera')
        def refresh(orbit, timeout):
            done.append(('global', timeout))
            return dict(position=(1, 2, 3))
        def tap(key, duration):
            done.append((key, duration))
            return duration + .003
        def localized(force=False):
            return zoom_localized(observe, refresh, force=force, log=ignore)
        recover([('A', .453), ('W', .313), ('D', .422)], localized, tap, self.fail, self.fail,
                ignore, ignore, global_fix=lambda: localized(True))
        self.assertEqual(done, [('A', .422), ('S', .313), ('D', .453), ('global', 8)])

    def test_global_timeout_stops_without_blind_steps_and_cancel_propagates(self):
        def timeout(*args, **kwargs):
            raise LocalizationTimeout('no fix')
        with self.assertRaisesRegex(RuntimeError, '已确认 Interaction.*HLoc'):
            recover([('W', .016)], lambda: False, self.fail, self.fail, self.fail, ignore, ignore,
                    global_fix=lambda: zoom_localized(self.fail, timeout, force=True, log=ignore))
        def cancel(*args, **kwargs):
            raise InterruptedError()
        with self.assertRaises(InterruptedError):
            zoom_localized(self.fail, cancel, force=True, log=ignore)

    def test_no_action_when_hloc_already_valid(self):
        recover([('W', .1)], lambda: True, self.fail, self.fail, self.fail, ignore, ignore)

    def test_reverse_stops_mid_segment_on_first_fresh_fix(self):
        fixes = iter([False, False, False, False, True])
        done = []
        def tap(key, duration):
            done.append((key, duration))
            return duration
        recover([('W', .5), ('yaw', 7), ('pitch', -3), ('WA', .1)], lambda: next(fixes), tap,
                lambda n: done.append(('yaw', n)), lambda n: done.append(('pitch', n)), ignore, ignore)
        self.assertEqual(done, [('SD', .1), ('pitch', 3), ('yaw', -7), ('S', .25)])

    def test_exhaustion_does_not_continue_blindly(self):
        with self.assertRaisesRegex(RuntimeError, 'HLoc'):
            recover([], lambda: False, self.fail, self.fail, self.fail, ignore, ignore)
