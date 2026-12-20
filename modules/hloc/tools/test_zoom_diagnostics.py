"""Check that recording HLoc focal estimates does not change pose acceptance."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

import numpy as np
import pycolmap

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from live_hloc import Localizer


class ZoomTests(TestCase):
    def setUp(self):
        self.engine = Localizer.__new__(Localizer)
        self.engine.camera = pycolmap.Camera(model='SIMPLE_PINHOLE', width=1280, height=720,
                                             params=[800, 640, 360])
        self.points = np.random.default_rng(3).uniform([-2, -1, 5], [2, 1, 10], (100, 3))
        self.engine.model = SimpleNamespace(points3D={i: SimpleNamespace(xyz=p)
                                                     for i, p in enumerate(self.points)})
        self.matches = {(i, i): 1.0 for i in range(len(self.points))}

    def solve(self, ratio, attempt):
        camera = pycolmap.Camera(self.engine.camera.todict())
        camera.params[0] *= ratio
        xy = camera.img_from_cam(self.points)

        def pose(pixels, points, refined, **kwargs):
            refined.params[0] *= ratio
            return dict(cam_from_world=pycolmap.Rigid3d(), inlier_mask=np.ones(len(points), dtype=bool))

        with patch.object(pycolmap, 'estimate_and_refine_absolute_pose', side_effect=pose):
            return self.engine.estimate(xy, self.matches, attempt)

    def test_out_of_range_is_measured_but_never_returned(self):
        for ratio in (0.7, 1.5):
            sample = {}
            self.assertIsNone(self.solve(ratio, sample))
            self.assertIsNone(self.solve(ratio, None))
            self.assertEqual(sample['reason'], 'focal_out_of_range')
            self.assertEqual(sample['quality'], 'passed')
            self.assertEqual(sample['unique_inliers'], 100)
            self.assertAlmostEqual(sample['ratio'], ratio)
            self.assertAlmostEqual(sample['median_error_px'], 0)
            self.assertGreater(sample['coverage_px2'], 6000)
            json.dumps(sample, allow_nan=False)
        self.assertEqual(self.engine.camera.params[0], 800)

    def test_normal_and_boundary_focal_lengths_return_the_same_pose(self):
        for ratio in (0.8, 1.0, 1.2):
            sample = {}
            observed = self.solve(ratio, sample)
            standard = self.solve(ratio, None)
            np.testing.assert_array_equal(observed.pixels, standard.pixels)
            self.assertEqual(sample['reason'], 'passed')
            self.assertAlmostEqual(sample['focal_px'], 800 * ratio)

    def test_no_focal_measurement_on_insufficient_matches_or_failed_solver(self):
        sample = {}
        self.assertIsNone(self.engine.estimate(None, {}, sample))
        self.assertEqual(sample, {'matches': 0, 'reason': 'few_matches'})
        with patch.object(pycolmap, 'estimate_and_refine_absolute_pose', return_value=None):
            self.assertIsNone(self.engine.estimate(np.zeros((100, 2)), self.matches, sample))
        self.assertEqual(sample, {'matches': 100, 'reason': 'pose_failed'})


if __name__ == '__main__':
    main()
