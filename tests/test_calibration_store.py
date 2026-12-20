import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules.hloc.player_localization import GroundPlane, PlayerTracker, Ray
from skyframework.calibration_store import CalibrationStore
from skyframework.navigation import CameraMovement, ForwardHistory
from tools.live_navigation import ViewCalibration
from tools.live_worker import apply_hloc_command


class CalibrationStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = CalibrationStore(self.directory, 'first')
        self.movement = CameraMovement(.72, math.radians(-7.48))

    def test_controls_are_shared_and_single_side_recalibration_preserves_other_values(self):
        self.store.save_controls(ViewCalibration(left=.18), self.movement)
        other = CalibrationStore(self.directory, 'second')
        self.assertEqual(other.movement, self.movement)
        other.save_controls(ViewCalibration(right=.21))
        restored = CalibrationStore(self.directory, 'first')
        self.assertEqual(restored.movement, self.movement)
        self.assertEqual(restored.rates, {'left': .18, 'right': .21})

    def test_restart_reprojects_new_pose_and_preserves_confirmed_mirror_switch(self):
        tracker = PlayerTracker(GroundPlane((0, -1, 0), 0))
        tracker.begin_calibration('distance')
        tracker.update(Ray((-.4, -1, -2), (0, 0, 1)), (1, 0, 0))
        tracker.update(Ray((-2, -1, .4), (1, 0, 0)), (0, 0, -1))
        for revision in (1, 2):
            self.store.save_distance({'orbit_revision': revision, 'orbit_model': tracker.export_orbit()})
            if revision == 1:
                tracker.switch_orbit_side(1)
        commands = []
        CalibrationStore(self.directory, 'second').restore_distance(commands.append)
        self.assertEqual(commands, [])
        CalibrationStore(self.directory, 'first').restore_distance(commands.append)
        fresh = PlayerTracker()
        model = SimpleNamespace(session=SimpleNamespace(player_tracker=fresh))
        status = apply_hloc_command(model, json.loads(json.dumps(commands[0])))
        self.assertEqual(status, {'calibration_state': 'idle', 'calibration_id': None, 'orbit_revision': 1})
        self.assertIsNone(fresh.position)
        self.assertEqual(fresh.observations, [])
        position = fresh.update(Ray((10.4, 3, 7), (0, 0, 1)), (1, 0, 0))
        self.assertAlmostEqual(math.dist(position, (10, 4, 9)), 0.)
        self.assertAlmostEqual(math.dist(fresh.mirror_position, position), .8)
        with self.assertRaises(ValueError):
            apply_hloc_command(model, commands[0])

    def test_invalid_orbit_leaves_worker_ready_for_fresh_calibration(self):
        tracker = PlayerTracker()
        model = SimpleNamespace(session=SimpleNamespace(player_tracker=tracker))
        data = dict(camera_offset=[1, 0, 2], mirror_offset=[-1, 0, 2], distance=math.sqrt(5),
                    orbit_radius=2, orbit_up=[0, -1, 0])
        for bad in [dict(distance=True), dict(orbit_up=[0, 0, 0]), dict(orbit_radius=math.nan),
                    dict(camera_offset=[1, 2]), dict(mirror_offset=[-3, 0, 2])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apply_hloc_command(model, dict(action='restore_orbit', request_id='start', orbit={**data, **bad}))
            self.assertIsNone(tracker.distance)
            self.assertEqual(tracker.orbit_revision, 0)
        tracker.begin_calibration('new')
        with self.assertRaises(ValueError):
            tracker.restore_orbit(data)

    def test_bad_controls_are_ignored_individually_and_failed_write_preserves_file(self):
        path = self.store.controls_path
        path.write_text('{')
        self.assertIsNone(CalibrationStore(self.directory, 'first').movement)
        path.write_text(json.dumps(dict(version=1, left=.2, right=True, movement=dict(speed=0, offset=0))))
        restored = CalibrationStore(self.directory, 'first')
        self.assertEqual(restored.rates, {'left': .2})
        self.assertIsNone(restored.movement)
        restored.save_controls(ViewCalibration(left=.2), self.movement)
        with patch.object(Path, 'replace', side_effect=OSError('disk full')):
            restored.save_controls(ViewCalibration(left=.3), CameraMovement(.9, 0))
        self.assertEqual(CalibrationStore(self.directory, 'second').movement, self.movement)
        self.assertEqual(list(self.directory.iterdir()), [path])

    def test_legacy_maps_merge_once_into_one_prediction_history(self):
        for name, held in [('a', .24), ('b', 1.)]:
            path = self.directory / ('forward-' + name * 64 + '.json')
            path.write_text(json.dumps([dict(planned=held, held=held, predicted=.7 * held,
                                             displacement=.8 * held, along=.8 * held)]))
        for _ in range(2):
            history = ForwardHistory.shared(self.directory)
            self.assertAlmostEqual(history.plan(3., .7)[0], .75)
            self.assertEqual((len(history.short), len(history.long)), (1, 1))
        self.assertTrue((self.directory / 'forward.json').exists())
