"""Automated camera calibration driven by HLoc measurements and acknowledgements."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path
import queue
from statistics import median
import threading
import time
import uuid

from modules.hloc.player_localization.geometry import horizontal_angle
from .mouse_curve import load_recording, move_camera_axis, move_camera_horizontal, recorded_segments

PROFILE = Path(__file__).resolve().parent / 'Curve' / '点球录制-01.json'
JITTER = 0.025
PITCH_RETRIES = (48, -96, 144, -192)


def stable_center(samples):
    center = tuple(median(axis) for axis in zip(*samples))
    if all(math.dist(sample, center) <= JITTER for sample in samples):
        return center
    return None


class RecordedCameraTurn:
    def __init__(self, emit, check, profile=PROFILE, *, vertical=False):
        self.emit = emit
        self.check = check
        self.profile = profile
        self.vertical = vertical
        self.segments = None

    def __call__(self, counts):
        self.check()
        if self.segments is None:
            self.segments = list(recorded_segments(load_recording(self.profile)))
            if not self.segments:
                raise ValueError(f'No complete mouse movements in {self.profile}')
        if self.vertical:
            move_camera_axis(counts, self.segments, self.emit, self.check, axis=1)
        else:
            move_camera_horizontal(counts, self.segments, self.emit, self.check)


class OrbitFitError(RuntimeError):
    """HLoc obtained a pose but could not fit the camera orbit."""


def calibrate_orbit(baseline, observe_camera, turn, log=print, *,
                    progress=lambda title, detail: None, fit_failure_limit=None, on_turn=None):
    """Drive recorded turns until HLoc completes this calibration request."""
    previous = baseline
    counts = 48
    unmoved = fit_failures = 0
    request_id = baseline.get('calibration_id')
    if request_id is None:
        raise ValueError('HLoc calibration request must be acknowledged before turning')

    def completed(result):
        return (result.get('calibration_id') == request_id
                and result.get('calibration_state') == 'complete'
                and result.get('position') is not None)

    if completed(baseline):
        return baseline
    for step in range(1, 15):
        title = f'镜头校准  ·  第 {step} 段'
        angle_so_far = previous['rotation_degrees']
        detail = (f"旋转中心拟合未通过：{previous['orbit_error']}" if previous.get('orbit_error') else
                  f'正在水平转动镜头  ·  HLoc 已测 {angle_so_far:.0f}° / 70°')
        progress(title, detail)
        turn(counts)
        progress(title, '正在读取新画面并测量镜头转角')
        current = observe_camera()
        if on_turn is not None:
            on_turn(counts, previous, current)
        angle = horizontal_angle(previous['camera_right'], current['camera_right'])
        log(f'[calibration] camera turn counts={counts} yaw_delta={angle:.1f}° '
            f"tracker_angle={current['rotation_degrees']:.1f}° orbit_error={current['orbit_error']}")
        if completed(current):
            log(f"[calibration] fresh orbit measured, camera distance={current['distance']:.3f}")
            return current
        error = current.get('orbit_error')
        fit_failures = fit_failures + 1 if error else 0
        if fit_failure_limit is not None and fit_failures >= fit_failure_limit:
            raise OrbitFitError(f'Camera calibration failed: {error}')
        if angle < 2:
            unmoved += 1
            if unmoved >= 3:
                raise RuntimeError('Recorded relative mouse input did not turn the game camera')
            counts = min(192, counts * 2)
        else:
            unmoved = 0
            counts = max(8, min(192, round(counts * 20 / angle)))
        previous = current
    error = previous.get('orbit_error')
    if error:
        raise OrbitFitError(f'Camera calibration failed: {error}')
    raise RuntimeError('Camera turn limit reached without a fresh orbit measurement')


def measure_orbit_with_pitch_retry(measure, tilt, wait_for_view, progress, log=print):
    """Try the current view first, then alternate pitch after orbit-fit failures."""
    for attempt, pitch_counts in enumerate((0, *PITCH_RETRIES), 1):
        if pitch_counts:
            direction = '上' if pitch_counts < 0 else '下'
            progress('镜头测距重试', f'向{direction}调整俯仰，准备第 {attempt} 次测距')
            tilt(pitch_counts)
            wait_for_view()
        try:
            return measure()
        except OrbitFitError as error:
            log(f'[calibration] orbit attempt {attempt} failed: {error}')
            if attempt > len(PITCH_RETRIES):
                raise


class CameraCalibration:
    def __init__(self, turn, check_input, send_command, log=print, *, tilt=None):
        self.turn = turn
        self.tilt = tilt
        self.check_input = check_input
        self.send_command = send_command
        self.log = log
        self.events = queue.Queue(maxsize=1)
        self.updates = queue.SimpleQueue()
        self.stop = threading.Event()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='CameraCalibration')
        self.pending = None
        self.pressed = False
        self.request_id = None
        self.status = None

    def hotkey(self, pressed, enabled):
        rising = pressed and not self.pressed
        self.pressed = pressed
        if not rising or not enabled or self.pending is not None and not self.pending.done():
            return False
        self.stop.clear()
        self.request_id = uuid.uuid4().hex
        self.status = None
        while not self.events.empty():
            self.events.get_nowait()
        self.pending = self.executor.submit(self.run)
        return True

    def feed(self, event):
        if (self.pending is None or self.pending.done()
                or event.get('kind') != 'hloc' or event.get('event') not in ('result', 'calibration')):
            return
        if event['event'] == 'calibration':
            if event.get('request_id') == self.request_id:
                self.status = event
            return
        try:
            self.events.get_nowait()
        except queue.Empty:
            pass
        self.events.put_nowait(event)

    def check(self):
        if self.stop.is_set():
            raise InterruptedError('Camera calibration stopped')
        self.check_input()

    def report(self, title, detail):
        self.updates.put((title, detail))

    def observe(self, timeout=8):
        since = time.monotonic() + 0.20
        deadline = since + timeout
        samples = deque(maxlen=5)
        last_timestamp = -math.inf
        while time.monotonic() < deadline:
            self.check()
            if self.status is not None and self.status.get('error'):
                raise RuntimeError(self.status['error'])
            try:
                event = self.events.get(timeout=0.05)
            except queue.Empty:
                continue
            stamp = event['timestamp']
            now = time.monotonic()
            if (not math.isfinite(stamp) or stamp < since or stamp <= last_timestamp
                    or not 0 <= now - stamp <= 0.5):
                continue
            if stamp - last_timestamp > 0.5:
                samples.clear()
            last_timestamp = stamp
            result = event['result'] or {}
            if self.request_id is not None and result.get('calibration_id') != self.request_id:
                samples.clear()
                continue
            point, right = result.get('camera_position'), result.get('camera_right')
            if (point is None or right is None or len(point) != 3 or len(right) != 3
                    or not all(math.isfinite(value) for value in (*point, *right))):
                samples.clear()
                continue
            if (self.request_id is not None and result.get('calibration_state') == 'complete'
                    and result.get('position') is not None):
                return result
            if samples and stamp - samples[-1][0] < 0.025:
                continue
            samples.append((stamp, point, right))
            if len(samples) == 5:
                center = stable_center([sample[1] for sample in samples])
                if center is not None and all(horizontal_angle(right, sample[2]) <= 3 for sample in samples):
                    return {**result, 'camera_position': center}
        raise RuntimeError('等待稳定 HLoc 相机位姿超时')

    def measure_orbit(self):
        request_id = self.request_id
        self.send_command({'action': 'begin_calibration', 'request_id': request_id})
        try:
            baseline = self.observe(timeout=120)
            return calibrate_orbit(baseline, self.observe, self.turn, self.log, progress=self.report,
                                   fit_failure_limit=3 if self.tilt is not None else None)
        finally:
            try:
                self.send_command({'action': 'cancel_calibration', 'request_id': request_id})
            except (OSError, ValueError) as error:
                self.log(f'[calibration] cancel command failed: {error}')

    def run(self):
        try:
            self.check()
            self.report('镜头自动校准', '等待稳定的相机位姿，请让角色保持原地')
            if self.tilt is None:
                result = self.measure_orbit()
            else:
                def tilt_and_restart(counts):
                    self.request_id = None
                    self.status = None
                    self.tilt(counts)

                def measure():
                    if self.request_id is None:
                        self.request_id = uuid.uuid4().hex
                    return self.measure_orbit()

                result = measure_orbit_with_pitch_retry(measure, tilt_and_restart, self.observe,
                                                        self.report, self.log)
            self.report('镜头校准完成', f"相机距离 {result['distance']:.3f}，玩家位置已更新")
            self.log(f"[calibration] complete distance={result['distance']:.3f}")
            return result
        except InterruptedError:
            self.report('镜头校准已停止', '按 F11 可重新开始')
        except Exception as error:
            self.report('镜头校准中断', str(error))
            self.log(f'[calibration] aborted: {error}')
        return None

    def cancel(self):
        self.stop.set()

    def close(self):
        self.cancel()
        self.executor.shutdown(wait=True, cancel_futures=True)
