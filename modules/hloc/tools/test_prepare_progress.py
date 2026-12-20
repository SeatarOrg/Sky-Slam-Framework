"""Regression tests for progress from the windowless preparation subprocess."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_progress import PrepareProgress


class ProgressTest(unittest.TestCase):
    def test_incremental_log(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'prepare.log'
            progress = PrepareProgress()
            path.write_bytes(b'Matching reference pairs\r\n\r  0%|   | 0/40 [00:00<?, ?it/s]')
            self.assertEqual(progress.update(path), '匹配图像对  0/40（0%）')
            with path.open('ab') as log:
                log.write(b'\r 50%|###| 20/40 [00:02<')
            self.assertEqual(progress.update(path), '匹配图像对  0/40（0%）')
            with path.open('ab') as log:
                log.write(b'00:02, 10it/s]')
            self.assertEqual(progress.update(path), '匹配图像对  20/40（50%） · 本阶段剩约 00:02')
            with path.open('ab') as log:
                log.write(b'\n[hloc INFO] Running 3D triangulation...\n')
            self.assertEqual(progress.update(path), '三角化')
            self.assertEqual(progress.update(path), '三角化')


if __name__ == '__main__':
    unittest.main()
