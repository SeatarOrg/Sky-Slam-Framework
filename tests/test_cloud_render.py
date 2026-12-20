import sys
import unittest
from unittest.mock import Mock

import numpy as np


@unittest.skipUnless(sys.platform == 'win32', 'The HLoc viewer uses Win32')
class CloudRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from modules.hloc.window import load_cloud_view
            cls.viewer = load_cloud_view()
        except ModuleNotFoundError as exc:
            if exc.name not in ('cv2', 'tkinter', 'PIL'):
                raise
            raise unittest.SkipTest('Run in the hloc-sky environment') from exc

    def test_dark_points_remain_visible_and_highlights_avoid_transparency_key(self):
        view = self.viewer.CloudView(Mock())
        colors = np.array([[0, 0, 0], [245, 250, 255], [255, 255, 255]], dtype=np.uint8)
        view.set_cloud(np.eye(3), colors)
        self.assertGreater(int(view.rgb[0].min()), max(self.viewer.CLOUD_RGB) + 60)
        self.assertLess(int(view.rgb.max()), 255)
        self.assertFalse(np.array_equal(view.rgb[1], view.rgb[2]))

    def test_nearest_point_wins_without_overwriting_adjacent_centers(self):
        pixels = np.array([[2, 2], [2, 2], [3, 2]])
        colors = np.array([[230, 180, 110], [110, 120, 190], [105, 220, 160]], dtype=np.uint8)
        image = self.viewer.render_cloud(pixels, np.array([1, 2, 0]), colors, 6, 5)
        np.testing.assert_array_equal(image[2, 2], colors[1])
        np.testing.assert_array_equal(image[2, 1], colors[1])
        np.testing.assert_array_equal(image[2, 3], colors[2])
        np.testing.assert_array_equal(image[1, 1], self.viewer.CLOUD_RGB)

    def test_empty_projection_is_dark(self):
        image = self.viewer.render_cloud(np.empty((0, 2), int), np.array([], int),
                                         np.empty((0, 3), np.uint8), 6, 4)
        self.assertTrue(np.all(image == self.viewer.CLOUD_RGB))
