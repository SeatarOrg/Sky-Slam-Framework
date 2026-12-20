import tempfile
import unittest
from pathlib import Path

from tools.map_selection import available_maps, resolve_map


class MapSelectionTests(unittest.TestCase):
    def test_lists_subdirectories_by_name(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'z_map').mkdir()
            (root / 'a_map').mkdir()
            (root / 'file').touch()
            self.assertEqual([p.name for p in available_maps(root)], ['a_map', 'z_map'])

    def test_missing_map_root(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, 'Map directory does not exist'):
                available_maps(Path(temp) / 'missing')

    def test_resolves_reference_and_reports_missing_data(self):
        with tempfile.TemporaryDirectory() as temp:
            cloud = Path(temp) / 'fused.ply'
            with self.assertRaisesRegex(RuntimeError, 'Point cloud does not exist'):
                resolve_map(cloud, lambda _, **kwargs: (None, Path(temp) / 'cache'), lambda _: None)
            cloud.touch()
            cache = Path(temp) / 'cache'
            map_reference = lambda _, **kwargs: (None, cache)
            with self.assertRaisesRegex(RuntimeError, 'No prepared HLoc reference'):
                resolve_map(cloud, map_reference, lambda _: None)
            self.assertEqual(resolve_map(cloud, map_reference, lambda _: cache),
                             (cloud.resolve(), cache.resolve()))

    def test_incomplete_sparse_model(self):
        with tempfile.TemporaryDirectory() as temp:
            cloud = Path(temp) / 'fused.ply'
            cloud.touch()
            def missing(_, **kwargs):
                raise FileNotFoundError('sparse model')
            with self.assertRaisesRegex(RuntimeError, 'Map files are incomplete'):
                resolve_map(cloud, missing, lambda _: None)

    def test_cache_root_is_passed_to_reference_resolver(self):
        with tempfile.TemporaryDirectory() as temp:
            cloud = Path(temp) / 'region' / 'fused.ply'
            cloud.parent.mkdir()
            cloud.touch()
            expected_root = cloud.parent / '.hloc-cache'
            received = []

            def map_reference(path, cache_root=None):
                received.append(cache_root)
                return None, expected_root / 'cache-id'

            result = resolve_map(cloud, map_reference, lambda _: expected_root / 'cache-id',
                                 cache_root=expected_root)
            self.assertEqual(received, [expected_root])
            self.assertEqual(result[1], (expected_root / 'cache-id').resolve())


if __name__ == '__main__':
    unittest.main()
