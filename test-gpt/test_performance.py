import csv
import io
import json
import tempfile
from contextlib import ExitStack, contextmanager, redirect_stdout
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

from tools import live, live_worker
from tests import benchmark
from tests.benchmark_worker import WorkerObserver
from tests.performance import PerformanceRecorder


class PerformanceRecorderTests(unittest.TestCase):
    @staticmethod
    def mark_pipeline_ready(recorder):
        recorder.mark_ready("hloc")
        recorder.mark_ready("yolo")
        return recorder.mark_ready("map")

    def test_starts_after_models_and_map_are_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = PerformanceRecorder(directory, 0.1, map_name="test-map", reference="map/ref")
            try:
                self.assertFalse(recorder.mark_ready("hloc"))
                self.assertFalse(recorder.mark_ready("yolo"))
                self.assertIsNone(recorder.started_at)
                self.assertTrue(recorder.mark_ready("map"))
                self.assertIsNotNone(recorder.started_at)
            finally:
                recorder.finish()

    @patch("tests.performance.time.monotonic", return_value=100.0)
    def test_stops_when_warmup_times_out(self, clock):
        with tempfile.TemporaryDirectory() as directory:
            recorder = PerformanceRecorder(directory, 1, map_name="test", reference="ref",
                                           warmup_timeout=0.01)
            try:
                clock.return_value += 0.02
                self.assertFalse(self.mark_pipeline_ready(recorder))
                self.assertTrue(recorder.warmup_timed_out)
                self.assertTrue(recorder.expired)
                summary_path = recorder.finish("warmup_timeout")
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                self.assertFalse(summary["warmup_complete"])
                self.assertTrue(summary["warmup_timed_out"])
            finally:
                recorder.finish()

    @patch("tests.performance.time.monotonic", return_value=100.0)
    def test_writes_frame_csv_summary_and_html(self, clock):
        with tempfile.TemporaryDirectory() as directory:
            recorder = PerformanceRecorder(directory, 1, map_name="<map>", reference="map/ref")
            try:
                recorder.mark_loaded("hloc", "CUDA device")
                self.assertTrue(self.mark_pipeline_ready(recorder))
                started = recorder.started_at
                clock.return_value += 0.05
                recorder.record("hloc", {
                    "sequence": 10,
                    "timestamp": started,
                    "processed_at": started + 0.02,
                    "processing_ms": 12.5,
                    "result": {"position": [1, 2, 3]},
                })
                recorder.record("yolo", {
                    "sequence": 13,
                    "timestamp": started,
                    "processed_at": started + 0.03,
                    "processing_ms": 25.0,
                    "result": [],
                })
                recorder.record("yolo", {
                    "sequence": 16,
                    "timestamp": started + 0.01,
                    "processed_at": started + 0.03,
                    "processing_ms": 20.0,
                    "result": [{"class": "target"}],
                })
                clock.return_value = started + 1
                summary_path = recorder.finish("complete")
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                self.assertEqual(summary["status"], "complete")
                self.assertEqual(summary["map"], "<map>")
                self.assertEqual(summary["workers"]["yolo"]["result_frames_per_second"], 2)
                self.assertAlmostEqual(summary["workers"]["hloc"]["end_to_end_ms"]["p95"], 50)
                self.assertEqual(summary["workers"]["hloc"]["processed_frames"], 1)
                self.assertEqual(summary["workers"]["hloc"]["compute_ms"]["p95"], 12.5)
                self.assertEqual(summary["workers"]["yolo"]["skipped_sequence_frames"], 2)
                self.assertEqual(summary["workers"]["yolo"]["nonempty_results"], 1)
                with (summary_path.parent / "frames.csv").open(encoding="utf-8", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), 3)
                self.assertTrue((summary_path.parent / "report.html").is_file())
                self.assertIn("&lt;map&gt;", (summary_path.parent / "report.html").read_text(encoding="utf-8"))
            finally:
                recorder.finish()

    @patch("tests.performance.time.monotonic", return_value=100.0)
    def test_ignores_malformed_duplicate_and_out_of_window_events(self, clock):
        with tempfile.TemporaryDirectory() as directory:
            recorder = PerformanceRecorder(directory, 1, map_name="test", reference="ref")
            try:
                self.mark_pipeline_ready(recorder)
                clock.return_value = 100.5
                event = dict(sequence=1, timestamp=100.1, processed_at=100.4, processing_ms=2, result=None)
                for changes in (dict(processing_ms=float("nan")), dict(processing_ms=-1),
                                dict(timestamp=99.9), dict(timestamp=100.45), dict(processed_at=100.6)):
                    recorder.record("hloc", {**event, **changes})
                self.assertEqual(recorder.frame_counts["hloc"], 0)
                recorder.record("hloc", event)
                recorder.record("hloc", event)
                clock.return_value = 101.0
                recorder.record("hloc", {**event, "sequence": 2})
                self.assertEqual(recorder.frame_counts["hloc"], 1)
            finally:
                recorder.finish()

    @patch("tests.performance.time.monotonic", return_value=100.0)
    def test_player_positions_and_freshness_are_separate(self, clock):
        with tempfile.TemporaryDirectory() as directory:
            recorder = PerformanceRecorder(directory, 3, map_name="test", reference="ref")
            self.mark_pipeline_ready(recorder)
            for seq, (received, position) in enumerate([
                    (100.1, None), (100.2, [1, 2, float("nan")]),
                    (100.5, [1, 2, 3]), (100.6, [3, 4, 5])], 1):
                clock.return_value = received
                recorder.record("hloc", dict(sequence=seq, timestamp=100, processed_at=received,
                                              processing_ms=1, result={"position": position}))
            clock.return_value = 103.0
            summary = json.loads(recorder.finish().read_text(encoding="utf-8"))
            hloc = summary["workers"]["hloc"]
            self.assertEqual(hloc["nonempty_results"], 4)
            self.assertEqual(hloc["player_positions"], 2)
            self.assertEqual(hloc["fresh_player_positions"], 1)
            self.assertEqual(hloc["over_500ms"], 1)
            self.assertEqual(hloc["max_fresh_position_gap_seconds"], 2.5)

    @patch("tests.performance.time.monotonic", return_value=100.0)
    def test_no_coordinates_means_gap_spans_whole_partial_run(self, clock):
        with tempfile.TemporaryDirectory() as directory:
            recorder = PerformanceRecorder(directory, 10, map_name="test", reference="ref")
            self.mark_pipeline_ready(recorder)
            clock.return_value = 103.0
            summary = json.loads(recorder.finish().read_text(encoding="utf-8"))
            self.assertEqual(summary["status"], "partial")
            self.assertEqual(summary["workers"]["hloc"]["max_fresh_position_gap_seconds"], 3)


class LiveSessionTests(unittest.TestCase):
    @contextmanager
    def session(self):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            cloud = root / "test.ply"
            cloud.touch()
            modules = {name: MagicMock() for name in (
                "capture", "tools.window_selection", "tools.overlay", "win32api", "win32con", "win32gui",
                "modules.yolo.window", "tools.window_mouse",
                "win32job", "run_hloc", "tools.map_selection", "skyframework.calibration_store",
                "skyframework.navigation", "tools.live_navigation", "modules.control.calibration",
            )}
            stack.enter_context(patch.dict(sys.modules, modules))
            capture = MagicMock()
            capture.read.return_value = None
            modules["tools.window_selection"].open_window.return_value = ((1, "test", "test"), capture)
            modules["tools.map_selection"].resolve_map.return_value = (cloud, root)
            modules["win32api"].GetAsyncKeyState.return_value = 0
            stack.enter_context(patch.dict(live.os.environ, COMSPEC="cmd.exe"))
            stack.enter_context(patch.multiple(live, CONFIG=root / "config.json", DATA_DIR=root,
                                               LOG_DIR=root, threading=MagicMock(), shutil=MagicMock(),
                                               subprocess=MagicMock(), mmap=MagicMock()))
            events = live.queue.Queue()
            stack.enter_context(patch.object(live.queue, "Queue", return_value=events))
            yield root, cloud, capture, modules, events

    def test_normal_sessions_never_enable_diagnostics(self):
        for navigate in (False, True):
            with self.subTest(navigate=navigate), self.session() as (root, cloud, _, modules, events):
                args = live.argument_parser().parse_args(["--cloud", str(cloud)])
                args.navigate_first = navigate
                result = dict(position=[1, 2, 3], focal_px=807.5)
                events.put(dict(kind="hloc", event="result", result=result, sequence=1, timestamp=100))
                modules["skyframework.navigation"].read_destination.return_value = ({}, "digest")
                navigation = modules["tools.live_navigation"].run_navigation
                navigation.side_effect = lambda hwnd, update, *a, **kw: update()
                calibration = modules["modules.control.calibration"].CameraCalibration.return_value
                calibration.hotkey.return_value = False
                output = io.StringIO()
                with redirect_stdout(output), patch.object(live, "time") as clock:
                    clock.monotonic.return_value = 100
                    clock.sleep.side_effect = KeyboardInterrupt
                    if navigate:
                        live.main(args)
                        navigation.assert_called_once()
                    else:
                        with self.assertRaises(KeyboardInterrupt):
                            live.main(args)
                        self.assertIn("position", output.getvalue())
                self.assertNotIn("focal_px", output.getvalue())
                self.assertEqual(result["focal_px"], 807.5)
                for call in live.subprocess.Popen.call_args_list[:2]:
                    self.assertIn(live_worker.__file__, call.args[0])
                    self.assertNotIn("--zoom-log", call.args[0])
                self.assertFalse(list(root.rglob("*.zoom.jsonl")))
                self.assertFalse(list(root.rglob("frames.csv")))

    def simulate_exit(self, kind, *, fail_report=False, profile="full", display=True):
        with self.session() as (root, cloud, capture, modules, events), patch("builtins.print"):
            job = modules["win32job"].CreateJobObject.return_value
            workers = (profile,) if profile != "full" else ("hloc", "yolo")
            expect_map = display and "hloc" in workers
            expect_overlay = display and "yolo" in workers
            components = workers + (("map",) if expect_map else ())
            for component in components:
                events.put(dict(kind=component, event="ready"))
            events.put(dict(kind=kind, event="exited"))
            if fail_report:
                failure = patch.object(PerformanceRecorder, "_render_html", side_effect=OSError("disk full"))
                failure.start()
                self.addCleanup(failure.stop)
            with self.assertRaisesRegex(OSError if fail_report else RuntimeError,
                                        "disk full" if fail_report else f"{kind} exited"):
                args = benchmark.argument_parser().parse_args([
                    "--cloud", str(cloud), "--benchmark-dir", str(root), "--duration", "60"])
                args.profile = profile
                args.display = display
                live.main(args, observer=benchmark.BenchmarkRun(args))
            self.assertFalse(live.CONFIG.exists())
            for call in live.subprocess.Popen.call_args_list[:len(workers)]:
                self.assertIn(str(Path(benchmark.__file__).with_name("benchmark_worker.py")), call.args[0])
            summary = json.loads(next(root.glob("*/summary.json")).read_text(encoding="utf8"))
            self.assertEqual(summary["status"], "partial")
            self.assertTrue(summary["warmup_complete"])
            job.Close.assert_called_once()
            self.assertEqual(live.subprocess.Popen.return_value.wait.call_count, len(components))
            self.assertEqual(summary["map_viewer"], expect_map)
            self.assertEqual(summary["yolo_overlay"], expect_overlay)
            self.assertEqual(list(summary["workers"]), list(workers))
            if expect_map:
                live.subprocess.Popen.return_value.stdin.write.assert_any_call(
                    json.dumps({"event": "mode", "mode": "hloc"}) + "\n")
            if profile != "full":
                modules["win32api"].GetAsyncKeyState.assert_not_called()
            capture.close.assert_called_once()
            live.mmap.mmap.return_value.close.assert_called_once()
            if expect_overlay:
                modules["modules.yolo.window"].YoloWindow.assert_called_once_with(1)
                modules["modules.yolo.window"].YoloWindow.return_value.close.assert_called_once()
            else:
                modules["modules.yolo.window"].YoloWindow.assert_not_called()
            modules["win32api"].mouse_event.assert_not_called()

    def test_hloc_display_waits_for_map_only_with_hloc_worker(self):
        self.simulate_exit("map", profile="hloc")

    def test_yolo_display_uses_overlay_without_map(self):
        self.simulate_exit("yolo", profile="yolo")

    def test_comparison_baselines_disable_rendering(self):
        for kind in ("hloc", "yolo"):
            with self.subTest(kind=kind):
                self.simulate_exit(kind, profile=kind, display=False)

    def test_worker_or_map_exits_do_not_report_complete(self):
        for kind in PerformanceRecorder.REQUIRED_READY:
            with self.subTest(kind=kind):
                self.simulate_exit(kind)

    def test_report_error_does_not_skip_cleanup(self):
        self.simulate_exit("map", fail_report=True)


class WorkerIsolationTests(unittest.TestCase):
    def test_only_hloc_benchmark_writes_zoom_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = MagicMock()
            observer = WorkerObserver(root)
            observer.on_model("yolo", model)
            observer.before_frame()
            self.assertNotIn("tracking", observer.result_fields())
            self.assertEqual(list(root.iterdir()), [])
            observer.on_model("hloc", model)
            try:
                model.session.zoom_log(dict(frame=42, timestamp=100, status="matched"))
            finally:
                observer.close()
            sample = json.loads((root / "hloc.zoom.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(sample["frame"], 42)

    def test_normal_worker_never_installs_logger_or_times_frames(self):
        model = MagicMock()
        model.session.zoom_log = None
        model.session.trace = None
        model.localizer.device = "cuda"
        model.update.return_value = None
        header = live_worker.HEADER.pack(2, 100, 81.5)
        with (patch.dict(sys.modules, cv2=MagicMock(), numpy=MagicMock()),
              patch("skyframework.adapters.HlocAdapter", return_value=model),
              patch.object(live_worker, "threading"),
              patch.object(live_worker, "mmap") as mapping,
              patch.object(live_worker, "send") as send):
            mapping.mmap.return_value.read.side_effect = [header, b"", header, KeyboardInterrupt]
            with self.assertRaises(KeyboardInterrupt):
                live_worker.main(["hloc", "--reference", ".", "--mapping", "mock", "--warmup", "0"])
            self.assertIsNone(model.session.zoom_log)
            self.assertIsNone(model.session.trace)
            self.assertEqual(model.update.call_args.kwargs['mouse_path_100ms'], 81.5)
            self.assertEqual(send.call_args.kwargs, dict(kind="hloc", event="result",
                                                         sequence=1, timestamp=100, result=None))


if __name__ == "__main__":
    unittest.main()
