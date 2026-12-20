import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tests.benchmark_comparison import history
from tests.performance import PerformanceRecorder
from tests.video_source import VideoSource
from tests import benchmark


class MenuTests(unittest.TestCase):
    @patch('builtins.print')
    def test_presets_and_invalid_input(self, output):
        for test, profile, duration in [(1, 'full', 60), (2, 'full', 300), (3, 'hloc', 60),
                                        (4, 'yolo', 60), (7, 'full', 1800)]:
            with self.subTest(test=test), patch('builtins.input', side_effect=['', '12', 'x', str(test)]), \
                    patch.object(benchmark.live, 'run_logged', return_value=None) as run:
                benchmark.main([])
                args, = run.call_args.args
                self.assertEqual((args.profile, args.duration), (profile, duration))
                self.assertTrue(args.benchmark)
                self.assertTrue(args.display)
                self.assertFalse(args.navigate_first)

    @patch('builtins.print')
    def test_command_line_skips_menu_and_keeps_duration(self, output):
        with patch('builtins.input', side_effect=AssertionError), \
                patch.object(benchmark.live, 'run_logged', return_value=None) as run:
            benchmark.main(['--duration', '7', '--title', 'Game'])
            args, = run.call_args.args
            self.assertEqual((args.profile, args.duration, args.title), ('full', 7, 'Game'))

    @patch('builtins.print')
    def test_competition_and_sweep(self, output):
        for test, expected in [(5, [('hloc', 10), ('yolo', 10), ('both', 10)]),
                               (6, [('both', n) for n in (5, 10, 15, 30)])]:
            seen = []
            with self.subTest(test=test), tempfile.TemporaryDirectory() as tmp:
                def run(args, *, observer, log_dir):
                    self.assertIsInstance(observer, benchmark.BenchmarkRun)
                    self.assertEqual(log_dir, args.benchmark_dir)
                    if seen:
                        self.assertFalse(args.select_window)
                        self.assertEqual(args.cloud, Path('map.ply'))
                    args.cloud = Path('map.ply')
                    self.assertFalse(args.display)
                    seen.append((args.profile, args.yolo_fps))
                    (Path(tmp) / 'summary.json').write_text('{}', encoding='utf8')
                    return Path(tmp)
                with patch.object(benchmark.live, 'run_logged', side_effect=run), \
                        patch.object(benchmark, 'compare') as compare:
                    benchmark.main(['--test', str(test), '--select-window'])
                    self.assertEqual(seen, expected)
                    self.assertEqual(len(compare.call_args.args[1]), len(expected))

    @patch('builtins.print')
    def test_history_and_cancelled_video_do_not_launch_workers(self, output):
        with patch.object(benchmark, 'choose_video', return_value=None), \
                patch.object(benchmark, 'history') as compare, \
                patch.object(benchmark.live, 'run_logged') as run:
            benchmark.main(['--test', '8'])
            benchmark.main(['--test', '9'])
            compare.assert_called_once()
            run.assert_not_called()

    @patch('builtins.print')
    def test_video_picker(self, output):
        with patch.object(benchmark, 'choose_video', return_value=Path(__file__)), \
                patch.object(benchmark.live, 'run_logged', return_value=None) as run:
            benchmark.main(['--test', '8'])
            args, = run.call_args.args
            self.assertEqual((args.profile, args.video), ('both', Path(__file__)))
            self.assertFalse(args.display)


class ReportTests(unittest.TestCase):
    @patch('tests.performance.time.monotonic', return_value=100)
    def test_single_worker(self, clock):
        for kind in ('hloc', 'yolo'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                recorder = PerformanceRecorder(tmp, 2, map_name='demo', reference='', workers=(kind,),
                                               map_viewer=False, yolo_fps=15, source='<abc>')
                self.assertFalse(recorder.mark_ready('map'))
                self.assertTrue(recorder.mark_ready(kind))
                clock.return_value += 0.01
                event = dict(sequence=1, timestamp=recorder.started_at, processed_at=clock.return_value,
                             processing_ms=2, result=None)
                for model in ('hloc', 'yolo'):
                    recorder.record(model, event)
                summary = json.loads(recorder.finish().read_text(encoding='utf8'))
                self.assertEqual(list(summary['workers']), [kind])
                self.assertEqual(summary['workers'][kind]['processed_frames'], 1)
                self.assertEqual(summary['yolo_fps'], 15 if kind == 'yolo' else None)
                html = recorder.html_path.read_text(encoding='utf8')
                self.assertIn('&lt;abc&gt;', html)
                self.assertEqual('HLoc 有玩家坐标' in html, kind == 'hloc')

    @patch('builtins.print')
    def test_history_skips_partial_and_broken_and_reads_old_reports(self, output):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx in range(4):
                folder = root / str(idx)
                folder.mkdir()
                item = dict(status='complete' if idx != 2 else 'partial', measured_seconds=60,
                            map='<map>', workers={'yolo': dict(result_frames_per_second=8+idx,
                            compute_ms={'mean': 20}, end_to_end_ms={'p95': 50, 'p99': 60})})
                (folder / 'summary.json').write_text(json.dumps(item) if idx < 3 else '{', encoding='utf8')
            with patch('builtins.input', side_effect=['1 1', '']):
                text = history(root).read_text(encoding='utf8')
            self.assertIn('9.00 (+1.00)', text)
            self.assertIn('&lt;map&gt;', text)
            self.assertNotIn('../2/report.html', text)


class VideoTests(unittest.TestCase):
    def test_repeats_first_frame_during_warmup_and_loops_after_eof(self):
        cv2 = MagicMock()
        video = cv2.VideoCapture.return_value
        video.get.return_value = 10
        video.read.side_effect = [(True, 'first'), (True, 'second'), (False, None), (True, 'first')]
        cv2.resize.side_effect = lambda image, *a, **kw: image
        cv2.cvtColor.side_effect = lambda image, *a: image
        with patch.dict(sys.modules, cv2=cv2), patch('tests.video_source.time.perf_counter',
                                                     side_effect=[1, 1.01, 1.04, 2, 2.11, 2.21]):
            source = VideoSource('clip.avi')
            self.assertEqual(source.read()[2], 'first')
            self.assertIsNone(source.read())
            self.assertEqual(source.read()[2], 'first')
            source.start_playback()
            self.assertEqual([source.read()[::2] for _ in range(3)],
                             [(3, 'first'), (4, 'second'), (5, 'first')])
            source.close()
            video.release.assert_called_once()
